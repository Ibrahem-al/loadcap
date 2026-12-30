"""Slowing processes down: freezing, background priority, SIGSTOP/SIGCONT slices (the only place
that sends those, _throttle_signal), agent children, and the watchdog that undoes it all if the
coordinator dies."""
import subprocess
import time

import psutil

from .. import system
from ..system import os, signal
from .config import (DESC_SCAN_S, HEAT_SLICE_S, LOG, PEER_STALE_S, PID_START_TOLERANCE_S, PS, TASKPOLICY,
    TIER3_BG_CPU_PCT, TIER3_DUTY_FLOOR, TIER3_HOT_CPU_PCT, TIER3_HOT_HOLD_S)
from .procs import (_is_interactive_tty_child, discover_agent_children, group_members, group_others, has_terminal,
    job_descendants, now, proc_backgrounded, proc_started, proc_state, ps_lstart, write_external_cap)


class ThrottleMixin(object):
    """Slowing processes down: freezing, background priority, SIGSTOP/SIGCONT slices (the only place that
    sends those, _throttle_signal), agent children, and the watchdog that undoes it all if the coordinator
    dies."""

    def _freeze_job(self, j, kind, pid, started, extra_pids=()):
        """Freeze a Mac job in place via SIGSTOP (0 work lost, instant CPU drop), guarded by the crash-safe
        watchdog so it can never be left stopped if the coordinator dies."""
        jid = j["id"]
        if jid in self._frozen:
            return True
        if kind not in ("group", "pid") or started is None:
            return False
        if kind == "pid" and has_terminal(pid):
            return False
        if self._guarded(kind, pid) is True:
            return False
        if self._stopped_by_other(kind, pid):
            return False        # (ours would be the SIGCONT that undoes their stop)
        self._throttle_release(jid, sync=False)
        extras = [(int(cp), cs) for cp, cs in extra_pids if cp and cs is not None and not has_terminal(cp)]
        # Register in _frozen and arm watchdog BEFORE SIGSTOP so a crash mid-freeze still continues it
        self._frozen[jid] = {"kind": kind, "pid": int(pid), "started": started, "extra": extras, "at": now()}
        if not self._watchdog_sync():
            self._frozen.pop(jid, None)
            return False
        stopped_ok = False
        with self._throttle_lock:
            if self._wd_note("s", kind, int(pid)):
                self._stopped_now[(kind, int(pid))] = started
                self._note_outside(kind, int(pid))
                if self._throttle_signal(kind, int(pid), started, signal.SIGSTOP):
                    stopped_ok = True
                elif not system.still_held(int(pid)):       # (else _continue_leftovers continues the rest)
                    self._stopped_now.pop((kind, int(pid)), None)
                    self._outside.pop(int(pid), None)
                    self._wd_note("c", kind, int(pid))
            if stopped_ok:
                for cp, cs in extras:
                    if self._wd_note("s", "pid", cp):
                        self._stopped_now[("pid", cp)] = cs
                        if not self._throttle_signal("pid", cp, cs, signal.SIGSTOP):
                            self._stopped_now.pop(("pid", cp), None)
                            self._wd_note("c", "pid", cp)
        if not stopped_ok:
            self._frozen.pop(jid, None)
            self._watchdog_sync()
            return False
        g = self.groups.get(jid)
        if kind == "group" and g is not None:       # (what is frozen starts nothing: these are all there will be)
            g["known"] = [(m, proc_started(m)) for m in group_members(pid) or []]
        LOG.info("froze job %s (%s %d)", jid, kind, int(pid))
        self.changed()
        return True

    def _unfreeze_job(self, jid):
        """Continue a frozen job (SIGCONT via _continue) and update the watchdog."""
        fr = self._frozen.pop(jid, None)
        if fr is None:
            return False
        who = [(fr["kind"], fr["pid"])] + [("pid", cp) for cp, _cs in fr.get("extra", ())]
        self._continue(who)
        self._watchdog_sync()
        if system.still_held(fr["pid"]):
            self.event("Windows has not let the job run on yet; loadcap keeps trying", level="warn", job_id=jid)
        LOG.info("unfroze job %s (%s %d)", jid, fr["kind"], fr["pid"])
        self.changed()
        return True

    def throttle_of(self, jid):
        """How far the fan limit or CPU cap slows this job right now, 0-5 (0: not at all). Local state only.
        A job that is never stopped (started in a terminal) stays at 1: background priority."""
        rec = self._throttled.get(jid)
        if rec is None:
            return 0
        _bg, _duty, level = self._effective_throttle()
        return level if rec["duty"] or level < 2 else 1

    def _throttle_ok(self, j):
        """May this job be slowed? Running, resuming, or pausing (any reason — a job stuck in pausing must
        still be slowed instead of burning 940% CPU unthrottled). Excludes already-frozen, exited, cancelled,
        or force-stopping jobs."""
        if j["backend"] != "mac" or j["exited"] or j["cancel_requested"] or j["exit_after_save"]:
            return False
        if j["id"] in self._frozen:
            return False
        if j["state"] in ("running", "resuming"):
            return j["desired"] == "running"
        return j["state"] == "pausing"

    def peer_update(self, got):
        """app.py, from a worker thread: what the peer throttler answered (a set of process groups; None: no answer,
        the list it had is kept). Every answer is counted: a job seen for the first time is sliced only once an
        answer newer than it has come."""
        self.peer_failed = got is None
        if got is not None:
            self.peer_pgids = frozenset(got)
            self.peer_seq += 1
            self.peer_at = now()
            self.peer_wanted = False

    def _peer_fresh(self):
        """May anything be stopped in slices as far as the peer throttler is concerned? Its list
        must be recent and the last attempt to read it must have worked: a group it took over since could
        be fought over otherwise. Always yes on an instance that does not ask it (peer_on False)."""
        return not self.peer_on or (not self.peer_failed and self.peer_at is not None and now() - self.peer_at <= PEER_STALE_S)

    def _stopped_by_other(self, kind, pid):
        """Is the process, or any member of the group, stopped right now by somebody else (the battery guard,
        the user, a debugger)? A stop that is this coordinator's own (_stopped_now, recorded before the
        SIGSTOP goes out) does not count. Can't tell (the process table cannot be read): yes."""
        with self._throttle_lock:
            if (kind, pid) in self._stopped_now:
                return False
        pids = [pid] if kind == "pid" else group_members(pid)
        if pids is None:
            return True
        if system.group_stopped is not None:
            return system.group_stopped(pids)
        for m in pids:
            try:
                if psutil.Process(m).status() == psutil.STATUS_STOPPED:
                    return True
            except psutil.NoSuchProcess:
                continue
            except Exception:
                return True
        return False

    def _guarded(self, kind, pid):
        """Does another throttler on this machine own this process (group)? Two must not fight over one
        process. True: the peer throttler lists its group: it is left alone entirely. False: nobody else."""
        try:
            if kind == "pid":
                if self.peer_pgids and os.getpgid(pid) in self.peer_pgids:
                    return True
            else:
                if pid in self.peer_pgids:
                    return True
                if self.peer_pgids:
                    for m in group_members(pid) or []:   # (a resume_cmd that runs under the peer's own launcher)
                        for k in psutil.Process(m).children(recursive=True):
                            if os.getpgid(k.pid) in self.peer_pgids:
                                return True
        except (OSError, psutil.Error):
            pass
        return False

    def _peer_guarded(self, kind, pid):
        return self._guarded(kind, pid) is True

    def _tier3_sync(self, bg_on, eff_duty, t):
        """Tier 3 safety net for unregistered heavy agent children. Default: taskpolicy -b only (zero SIGSTOP
        risk). Opt-in (`throttle_agent_duty`): duty cycling with a 50% floor only for processes >200% CPU
        sustained for >30 s, excluding MCP/LSP servers, interactive TTY shells, and lock-sensitive binaries."""
        st = self.settings()
        use_bg = bg_on and bool(st.get("throttle_agent_children", True)) and (self.heat_live or getattr(self, "_tier3_force", False))
        use_duty = use_bg and bool(st.get("throttle_agent_duty", False)) and eff_duty < 0.99
        if not use_bg:
            if self._tier3:
                self._tier3_release()
            self.cpu_cap["tier3_bg"] = 0
            self.cpu_cap["tier3_sliced"] = 0
            return
        # Exclude Tier 1 PIDs and pgids so Tier 3 never duplicates or fights Tier 1
        ex_pids = set()
        ex_pgids = set(self.peer_pgids)
        for rec in self._throttled.values():
            if rec["kind"] == "group":
                ex_pgids.add(rec["pid"])
            else:
                ex_pids.add(rec["pid"])
                for cp, _cs in rec.get("kids", ()):
                    ex_pids.add(cp)
        for fr in self._frozen.values():
            if fr["kind"] == "group":
                ex_pgids.add(fr["pid"])
            else:
                ex_pids.add(fr["pid"])
        found = discover_agent_children(exclude_pids=ex_pids, exclude_pgids=ex_pgids)
        # Drop dead or no-longer-matching Tier 3 entries
        drop = []
        for key in list(self._tier3):
            pid, started = key
            if pid not in found or abs(found[pid][1] - started) > PID_START_TOLERANCE_S:
                drop.append(key)
                self._tier3_procs.pop(pid, None)
                self._tier3_seen.pop(pid, None)
        for pid, (proc, started) in found.items():
            cached = self._tier3_procs.get(pid)
            try:
                if cached is None:
                    cached = self._tier3_procs[pid] = proc
                    cached.cpu_percent(None)
                    cpu = 0.0
                else:
                    cpu = float(cached.cpu_percent(None) or 0.0)
            except (psutil.Error, OSError):
                self._tier3_procs.pop(pid, None)
                continue
            if cpu >= TIER3_BG_CPU_PCT:
                self._tier3_seen[pid] = t
            key = (pid, started)
            if t - self._tier3_seen.get(pid, 0.0) > 30.0:
                if key in self._tier3:
                    drop.append(key)
                continue
            info = self._tier3.get(key)
            if info is None:
                applied = self._bg_put(pid, started, ("tier3", key))    # (None: somebody else had it there before)
                was_bg = applied is None
                info = self._tier3[key] = {"was_bg": was_bg, "bg": bool(applied), "duty": False, "hot_since": None,
                                           "tty": _is_interactive_tty_child(cached)}
            if cpu >= TIER3_HOT_CPU_PCT:
                info["hot_since"] = info["hot_since"] or t
            else:
                info["hot_since"] = None
            want_duty = (use_duty and not info["tty"] and info["hot_since"] is not None
                         and t - info["hot_since"] >= TIER3_HOT_HOLD_S and not self._stopped_by_other("pid", pid))
            if info["duty"] != want_duty:
                info["duty"] = want_duty
                if not want_duty:
                    self._continue([("pid", pid)])
        self._tier3_release(drop)
        self.cpu_cap["tier3_bg"] = sum(1 for x in self._tier3.values() if x.get("bg") or x.get("was_bg"))
        self.cpu_cap["tier3_sliced"] = sum(1 for x in self._tier3.values() if x.get("duty"))

    def _tier3_release(self, keys=None):
        """These agent children (None: all of them) run at full speed and normal priority again, with whatever
        inherited the background priority from them."""
        all_of_them = keys is None
        keys = list(self._tier3 if all_of_them else keys)
        gone = {key: self._tier3.pop(key) for key in keys if key in self._tier3}
        self._continue([("pid", key[0]) for key, info in gone.items() if info.get("duty")])
        self._bg_undo([("tier3", key) for key, info in gone.items() if info.get("bg")])
        if all_of_them:                 # (else those not hot yet lose their CPU measurement, and never count as hot)
            self._tier3_procs.clear()
            self._tier3_seen.clear()

    def _throttle_sync(self, t=None):
        """Bring what is being slowed in line with the combined fan limit + CPU cap and active jobs."""
        t = now() if t is None else t
        bg_on, eff_duty, level = self._effective_throttle()
        if not bg_on and not self._throttled and not self._tier3:
            write_external_cap(self.external_cap_path, 1.0, False)
            return
        self._bg_adopt()
        want, handed = {}, set()
        if bg_on:
            for j in self.active_jobs(cloud=False):
                if not self._throttle_ok(j):
                    continue
                kind, pid, started = self._authority(j)
                if kind is None or started is None:
                    continue
                other = self._guarded(kind, pid)
                if other is True:
                    handed.add(j["id"])         # another throttler has it: handed over, see below
                    continue
                want[j["id"]] = (kind, pid, started, other is None)
        for jid, rec in list(self._throttled.items()):
            if (want.get(jid) or ())[:3] != (rec["kind"], rec["pid"], rec["started"]):
                # (also: another process has taken the job over.) Handed over to another throttler: our own stop
                # is undone, the background priority stays for it to manage.
                self._throttle_release(jid, sync=False, keep_bg=jid in handed)
        do_desc_scan = (t - self._desc_scan_at >= DESC_SCAN_S)
        if do_desc_scan:
            self._desc_scan_at = t
        slicing = eff_duty < 0.99
        for jid, (kind, pid, started, unsure) in want.items():
            rec = self._throttled.get(jid)
            if rec is None:
                rec = self._throttled[jid] = {"job": jid, "kind": kind, "pid": pid, "started": started, "bg": [], "nobg": set(),
                                              "was_bg": set(), "duty": False, "stopped": False, "kids": [],
                                              "tty": kind == "pid" and has_terminal(pid),
                                              # sliced only once the peer throttler's list has been read after this
                                              # first sighting (a group it registered a moment ago is on no older list)
                                              "peer_after": self.peer_seq if self.peer_on else None}
                if kind == "pid":
                    rec["kids"] = [p for p in job_descendants(pid) if not has_terminal(p[0])]
                self.changed()
            elif kind == "pid" and do_desc_scan:
                # Rescan descendants every 5 s so late-forked DataLoader / multiprocessing workers are caught
                old_kids = set(rec.get("kids", ()))
                new_kids = [p for p in job_descendants(pid) if not has_terminal(p[0])]
                gone_kids = [p for p in old_kids if p not in set(new_kids)]
                if gone_kids:
                    self._continue([("pid", cp) for cp, _cs in gone_kids])
                rec["kids"] = new_kids
            fresh = rec["peer_after"] is None or self.peer_seq > rec["peer_after"]
            peer_ok = self._peer_fresh()
            if not fresh or (slicing and not peer_ok):
                self.peer_wanted = True           # app.py asks the peer throttler at once; until it answers: level 1 at most
            self._bg_apply(rec)
            # (never a process, or a group with a member, that somebody else has stopped: our SIGCONT at the end
            # of the slice would undo their stop)
            duty = slicing and not rec["tty"] and fresh and peer_ok and not unsure and \
                not self._stopped_by_other(kind, pid)
            if rec["duty"] != duty:
                rec["duty"] = duty
                self.changed()
                if not duty:                    # back at level 1: out of the plan first, then continued
                    self._throttle_plan()
                    who = [(kind, pid)] + [("pid", cp) for cp, _cs in rec.get("kids", ())]
                    self._continue(who)
        self._tier3_sync(bg_on, eff_duty, t)
        # Publish the Tier 2 external cap (run/external_cap.json) for cooperating tools
        write_external_cap(self.external_cap_path, eff_duty if bg_on else 1.0, bg_on)
        # The plan is enabled only once a watchdog for exactly these processes is armed (the real coordinator):
        # without one, a coordinator that dies mid-slice would leave them stopped. If it cannot be armed,
        # nothing is sliced (background priority stays); it is tried again with the next tick.
        if not self._watchdog_sync():
            for rec in self._throttled.values():
                if rec["duty"]:
                    rec["duty"] = False
                    self.changed()
            for info in self._tier3.values():
                info["duty"] = False
        self._throttle_plan()
        who_cont = []
        for r in self._throttled.values():
            if not r["duty"]:
                who_cont.append((r["kind"], r["pid"]))
                for cp, _cs in r.get("kids", ()):
                    who_cont.append(("pid", cp))
        self._continue(who_cont)

    def _throttle_plan(self):
        bg_on, eff_duty, _level = self._effective_throttle()
        targets = []
        for rec in self._throttled.values():
            if rec["duty"]:
                rec["stopped"] = True
                targets.append((rec["kind"], rec["pid"], rec["started"]))
                if rec["kind"] == "pid":
                    for cp, cs in rec.get("kids", ()):
                        targets.append(("pid", cp, cs))
        t3_targets = [("pid", pid, st) for (pid, st), info in self._tier3.items() if info.get("duty")]
        with self._throttle_lock:
            if bg_on and eff_duty < 0.99 and (targets or t3_targets):
                if t3_targets:
                    self.throttle_plan = (eff_duty, tuple(targets), max(TIER3_DUTY_FLOOR, eff_duty), tuple(t3_targets))
                else:
                    self.throttle_plan = (eff_duty, tuple(targets))
            else:
                self.throttle_plan = None

    def _frozen_now(self):
        """[(kind, pid)] of everything that is stopped because its job is paused."""
        return {key for fr in list(self._frozen.values())
                for key in [(fr["kind"], fr["pid"])] + [("pid", cp) for cp, _cs in fr.get("extra", ())]}

    def _continue(self, who, slice_end=False):
        """SIGCONT to those of `who` [(kind, pid)] that this coordinator has stopped and not continued
        yet, and to nothing else: a process somebody else stopped (a peer throttler, the user) stays
        as they left it. One stays outstanding until its SIGCONT has gone out or it has verifiably exited
        (it is tried again with every tick, _continue_leftovers); the watchdog is told when it is done.
        slice_end: not a job that was paused during the slice (it would run on, and count as frozen)."""
        with self._throttle_lock:
            if slice_end:
                paused = self._frozen_now()
                who = [key for key in who if key not in paused]
            for key in who:
                if key in self._stopped_now:
                    started = self._stopped_now[key]
                    if self._pid_reused(key[1], started) or self._throttle_signal(key[0], key[1], None, signal.SIGCONT) or self._stop_target_gone(key, started):
                        self._stopped_now.pop(key, None)
                        self._wd_note("c", key[0], key[1])
                        if key[0] == "group":
                            self._continue_strays(key[1])

    def _note_outside(self, kind, pid):
        """Right before the SIGSTOP for a group (see _continue_strays)."""
        if kind == "group" and pid not in self._outside:
            self._outside[pid] = group_others(pid)

    def _continue_strays(self, pgid):
        """ninja, turbo and others give every command a group of its own, right after the fork. If the SIGSTOP for their group comes at
        that moment, the command takes it along, and the SIGCONT for the group misses it: the build would hang for good. What was
        outside before the SIGSTOP was not hit by it: if it is stopped, somebody else did that. Under _throttle_lock."""
        before = self._outside.pop(pgid, ())
        for pid in group_others(pgid):
            try:
                if pid not in before and not {("pid", pid), ("group", os.getpgid(pid))} & set(self._stopped_now):
                    self._throttle_signal("pid", pid, None, signal.SIGCONT)
            except OSError:         # (it has ended)
                pass

    @staticmethod
    def _pid_reused(pid, started):
        """The pid belongs to another process by now. For a group too: no process gets the id of a group that still has a
        member, so the group we stopped has gone."""
        current = proc_started(pid) if started is not None else None
        return current is not None and abs(current - started) > PID_START_TOLERANCE_S

    @staticmethod
    def _stop_target_gone(key, started):
        """The process (group) stopped as `key` has verifiably exited: nothing is left to continue."""
        kind, pid = key
        if kind == "group":
            return group_members(pid) == []
        return started is not None and proc_state(pid, started) == "dead"

    def _continue_leftovers(self):
        """Every tick: a process that is still stopped by this coordinator although it is in no slice
        and not intentionally frozen (its SIGCONT failed) is continued again. Frozen is only what a paused job
        holds: otherwise (it was asked to stop, another process reports for it) no Resume would continue it."""
        for jid in list(self._frozen):
            j = self.job(jid, must=False)
            if j is None or j["state"] != "paused" or j["desired"] != "paused":
                self._unfreeze_job(jid)
        if self._frozen:
            self._watchdog_sync()       # (one that has died is replaced)
        with self._throttle_lock:
            plan = self.throttle_plan
            inplan = {(k, p) for k, p, _s in plan[1]} if plan else set()
            if plan and len(plan) >= 4:
                inplan |= {(k, p) for k, p, _s in plan[3]}
            inplan |= self._frozen_now()
            left = [key for key in self._stopped_now if key not in inplan]
        if left:
            self._continue(left)

    def _bg_apply(self, rec):
        """Background priority for the job's process (and descendants), or for every member of its group.
        Each process once. A process that is at background priority already inherited that from one we put there
        (_bg_adopt: ours to undo), or somebody else did it (a peer throttler, the user): then it is left as it is,
        now and when the job is let go."""
        if rec["kind"] == "pid":
            procs = [(rec["pid"], rec["started"])] + list(rec.get("kids", ()))
        else:
            procs = [(p, proc_started(p)) for p in group_members(rec["pid"]) or []]
        for key in ("bg", "nobg", "was_bg"):
            gone = [p for p in rec[key] if proc_state(p[0], p[1]) == "dead"]
            for p in gone:
                rec[key].remove(p)
        for p in procs:
            if p[1] is None or p in rec["bg"] or p in rec["nobg"] or p in rec["was_bg"]:
                continue
            ours = self._bg_put(p[0], p[1], ("job", rec["job"]))
            if ours is None:            # backgrounded by somebody else, or it cannot be told
                rec["was_bg"].add(p)
            elif ours:
                rec["bg"].append(p)
            else:
                rec["nobg"].add(p)              # (not tried again every 2 s)

    # On macOS a process that is started while its parent is at background priority starts there too, and stays when
    # the parent is put back: `taskpolicy -B` undoes one process, never its children. So whatever such a process
    # started since is this coordinator's to undo as well, and is looked for: with every tick, and on release until
    # nothing new turns up. (One started before our -b, or by a parent somebody else had put there, is theirs.)
    def _bg_put(self, pid, started, owner):
        """Put a process at background priority for `owner`. -> True: it is there because of us (also: it had
        inherited it from us). None: somebody else had put it there, or it cannot be told. False: it failed."""
        key, t = (pid, started), now()
        if proc_backgrounded(pid) is not False:
            if key not in self._bg_mine:
                self._bg_adopt()                # (it may have been started a moment ago)
            if key not in self._bg_mine:
                return None
            self._bg_note(pid, started, owner, self._bg_mine[key][0])
            return True
        if not self._taskpolicy(pid, started, True):
            return False
        self._bg_note(pid, started, owner, t)
        return True

    def _bg_note(self, pid, started, owner, since):
        self._bg_mine[(pid, started)] = (since, owner)
        try:
            self._bg_groups.setdefault(os.getpgid(pid), (since, owner))
        except OSError:
            pass

    def _bg_theirs(self):
        """The processes on record that were at background priority before us."""
        out = {key for key, info in self._tier3.items() if info.get("was_bg")}
        for rec in self._throttled.values():
            out |= rec["was_bg"]
        return out - set(self._bg_mine)

    def _bg_adopt(self, full=False):
        """Find the processes that inherited the background priority from one we put there: at background priority,
        and started since then by such a process, or, when its parent has exited, in the same process group (unless
        somebody else has a process in the background there too). full: also look again at the pids that belonged
        to older processes with the last tick."""
        if not self._bg_mine:
            self._bg_old.clear()
            return
        first = min(since for since, _o in self._bg_mine.values())
        try:
            pids = psutil.pids()
        except Exception:
            return
        old = set() if full else self._bg_old.intersection(pids)
        born = []
        for pid in pids:
            if pid not in old:
                started = proc_started(pid)
                if started is not None and started >= first:
                    born.append((started, pid))
                else:
                    old.add(pid)
        self._bg_old = old
        born.sort()
        theirs, groups = self._bg_theirs(), None
        for started, pid in born:               # (oldest first: a parent before its children)
            if (pid, started) in self._bg_mine or (pid, started) in theirs or proc_backgrounded(pid) is not True:
                continue
            try:
                up, pgid = psutil.Process(pid).ppid(), os.getpgid(pid)
            except (psutil.Error, OSError):
                continue
            hit = self._bg_mine.get((up, proc_started(up)))
            if hit is None and up <= 1:
                if groups is None:
                    groups = set()
                    for p, _st in theirs:
                        try:
                            groups.add(os.getpgid(p))
                        except OSError:
                            pass
                hit = None if pgid in groups else self._bg_groups.get(pgid)
            if hit is not None and started >= hit[0]:
                self._bg_note(pid, started, hit[1], started)
        there = set(pids)
        for key in [k for k in self._bg_mine if k[0] not in there]:     # (after its children have been recognised)
            del self._bg_mine[key]

    def _bg_undo(self, owners, keep=False):
        """What is at background priority for these goes back to normal, with all that inherited it from them; one
        may be started while this runs, so it looks again until there is none. keep: they stay where they are
        (another throttler manages them now), we only forget about them."""
        owners, done = set(owners), set()
        for _ in range(10):
            if not owners:
                return
            if not keep:
                self._bg_adopt(full=True)
            due = [key for key, (_s, owner) in self._bg_mine.items() if owner in owners and key not in done]
            if not due:
                break
            for pid, started in due:
                if not keep:
                    self._taskpolicy(pid, started, False)
                done.add((pid, started))
        for key in done:                        # (only now: a child is recognised by its parent)
            self._bg_mine.pop(key, None)
        self._bg_groups = {pgid: hit for pgid, hit in self._bg_groups.items() if hit[1] not in owners}
        for (pid, started), (since, owner) in list(self._bg_mine.items()):
            self._bg_note(pid, started, owner, since)       # (those that stay may be in one of these groups)

    def _taskpolicy(self, pid, started, on):
        """taskpolicy -b (background priority) or -B (undo it) for one process of a job being slowed,
        and only if the pid still is that process (same creation time)."""
        if pid <= 1 or pid in (os.getpid(), os.getppid()) or started is None:
            return False
        current = proc_started(pid)
        if current is None or abs(current - started) > PID_START_TOLERANCE_S:
            return False
        try:
            return subprocess.run([TASKPOLICY, "-b" if on else "-B", "-p", str(int(pid))], capture_output=True,
                                  timeout=5).returncode == 0
        except Exception:
            return False

    def _throttle_release(self, jid, sync=True, keep_bg=False):
        """Stop slowing a job: out of the slice plan first, then SIGCONT if (and only if) this
        coordinator has it stopped at this moment, whatever has become of the job; then the background
        priority undone for exactly the processes this coordinator moved there (keep_bg: not even
        those: another throttler has taken the job over and manages its priority now)."""
        rec = self._throttled.pop(jid, None)
        if rec is None:
            return
        self._throttle_plan()
        who = [(rec["kind"], rec["pid"])] + [("pid", cp) for cp, _cs in rec.get("kids", ())]
        self._continue(who)
        self._bg_undo([("job", jid)], keep=keep_bg)
        if sync:
            self._watchdog_sync()
        self.changed()

    def heat_release_all(self, why="", including_frozen=False):
        """Level 0 at once, everything slowed continued and back at normal priority (sleep, shutdown).
        On shutdown (`including_frozen=True`), frozen jobs are continued too so nothing is ever left stopped."""
        if self.heat["level"]:
            self._heat_level(0, now(), why)
        self._heat.update(above=None, below=None, atlimit=None)
        self.cpu_cap.update(active=False, duty=1.0, unreachable=False, action="", tier3_bg=0, tier3_sliced=0)
        for jid in list(self._throttled):
            self._throttle_release(jid, sync=False)
        self._tier3_release()
        self._bg_undo([owner for _s, owner in self._bg_mine.values()])
        self._rates_lift()
        write_external_cap(self.external_cap_path, 1.0, False)
        with self._throttle_lock:
            self.throttle_plan = None
        if including_frozen:
            for jid in list(self._frozen):
                self._unfreeze_job(jid)
            self._continue(list(self._stopped_now))
        else:
            self._continue_leftovers()
        self._watchdog_sync()

    def heat_shutdown(self):
        self.heat_release_all("the coordinator is stopping", including_frozen=True)

    def throttle_cycle(self, sleep=time.sleep):
        """One slice for the jobs in the plan: stop them, wait, continue them, wait. Supports optional
        Tier 3 opt-in targets with a higher duty floor (e.g. 50%) in the same slice."""
        plan = self.throttle_plan
        if not plan:
            return False
        duty = plan[0]
        targets = plan[1]
        t3_duty = plan[2] if len(plan) >= 4 else 1.0
        t3_targets = plan[3] if len(plan) >= 4 else ()
        all_targets = targets + t3_targets
        try:
            for kind, pid, started in all_targets:
                with self._throttle_lock:
                    current = self.throttle_plan
                    if current is None:
                        continue
                    cur_all = current[1] + (current[3] if len(current) >= 4 else ())
                    if (kind, pid, started) not in cur_all:
                        continue                # released meanwhile
                    if not self._peer_fresh() or self._stopped_by_other(kind, pid) or not self._wd_note("s", kind, pid):
                        continue
                    self._stopped_now[(kind, pid)] = started
                    self._note_outside(kind, pid)
                    if not self._throttle_signal(kind, pid, started, signal.SIGSTOP):
                        self._stopped_now.pop((kind, pid), None)
                        self._outside.pop(pid, None)
                        self._wd_note("c", kind, pid)
            if t3_targets and t3_duty > duty:
                t3_stop = HEAT_SLICE_S * (1.0 - t3_duty)
                rem_stop = HEAT_SLICE_S * (t3_duty - duty)
                sleep(t3_stop)
                self._continue([(kind, pid) for kind, pid, _ in t3_targets], slice_end=True)
                sleep(rem_stop)
            else:
                sleep(HEAT_SLICE_S * (1.0 - duty))
        finally:
            self._continue([(kind, pid) for kind, pid, _ in all_targets], slice_end=True)
        sleep(HEAT_SLICE_S * duty)
        return True

    @staticmethod
    def _throttle_signal(kind, pid, started, sig):
        """The second and last place where the coordinator sends a signal, and it sends only SIGSTOP and
        SIGCONT, for the fan limit. `kind`/`pid`/`started` come from _authority: a process group this
        coordinator started ("group": signalled as a group) or the pid client.py reported as its own
        ("pid": that process alone). SIGSTOP goes out only if the pid still is that process (same
        creation time; for a group: its leader, still our own child, with members left). SIGCONT is not
        checked that way: it goes to exactly the pid or group that was stopped (_continue: unless another process
        has that pid by now), whatever has happened to the job since, so that nothing stays stopped. Never signalled: pid <= 1, the coordinator, its
        parent, its own process group. -> sent."""
        if sig not in (signal.SIGSTOP, signal.SIGCONT) or kind not in ("group", "pid"):
            return False
        try:
            pid = int(pid)
            if pid <= 1 or pid in (os.getpid(), os.getppid(), os.getpgrp()):
                return False
            if sig == signal.SIGSTOP:
                if started is None:
                    return False
                if kind == "group":
                    # the leader is still that process, or it has exited and is our own unreaped child (a
                    # zombie whose parent is this process: its pid cannot have gone to anyone else), as in
                    # _signal_job, which asks the same of its tracked Popen
                    if proc_state(pid, started) != "alive":
                        lead = psutil.Process(pid)
                        if lead.status() != psutil.STATUS_ZOMBIE or lead.ppid() != os.getpid():
                            return False
                    left = group_members(pid)
                    if not left or os.getpid() in left:
                        return False
                else:
                    current = proc_started(pid)
                    if current is None or abs(current - started) > PID_START_TOLERANCE_S:
                        return False
            if kind == "group":
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)               # only that process, never its group
            return True
        except (OSError, psutil.Error, ValueError, TypeError):
            return False

    # If the coordinator dies while a process is stopped (kill -9, a crash), nobody would continue it:
    # signal authority lives in this process only. So while anything is slowed, a tiny /bin/sh waits on a
    # pipe from the coordinator. Before every SIGSTOP the coordinator writes "s <kind> <pid>" to it, and
    # "c <kind> <pid>" once that process has been continued (or has exited): the watchdog knows at every
    # moment what is stopped by a slice. The pipe closing without the word "x" means the coordinator is gone:
    # it then sends SIGCONT to what is stopped at that moment, and only that (a process somebody else stopped
    # meanwhile is left as it is), and undoes the background priority. Retired the ordinary way ("x"), it
    # does nothing. It knows every process by pid AND start time (as `ps -o lstart=` prints it): a pid that
    # has gone to another process since is not touched.
    def _watchdog_spawn(self, targets, bg=(), stopped=(), extra=(), theirs=()):
        """targets: [(kind, pid, start time)] being stopped in slices (a group: its leader); bg: [(pid,
        start time)] moved to background priority by this coordinator; stopped: [(kind, pid)] stopped by
        this coordinator right now (the new watchdog starts out knowing them); extra: [(kind, pid, start
        time)] still stopped by this coordinator although they are in no slice now (a SIGCONT that failed);
        theirs: pids that were at background priority before (their children are left alone, and so are they).
        -> the watchdog's Popen. Raises if a target's identity cannot be established (then nothing may be
        sliced, see _throttle_sync); an extra one that has exited meanwhile needs nothing and is left out."""
        if system.watchdog is not None:
            return system.watchdog(stopped, [pid for pid, _started in bg])
        members = {}
        everything = list(targets) + list(extra)
        for kind, pid, _started in everything:
            if kind == "group":         # its members, each by its own identity, for when the leader is gone
                members[int(pid)] = [m for m in group_members(pid) or [] if m != int(pid)]
        seen = ps_lstart([pid for _k, pid, _s in everything] + [m for ms in members.values() for m in ms] + [p for p, _s in bg])
        lines = ['same() { [ "$(echo $(TZ=UTC LC_ALL=C %s -o lstart= -p "$1" 2>/dev/null))" = "$2" ]; }' % PS]
        for _kind, pid in stopped:
            if int(pid) > 1:
                lines.append("o_%d=1" % int(pid))
        lines += ['while read op k p; do',
                  '  [ "$op" = x ] && exit 0',
                  '  case "$p" in ""|*[!0-9]*) continue ;; esac',
                  '  case "$op" in s) eval "o_$p=1" ;; c) eval "o_$p=" ;; esac',
                  'done']
        for n, (kind, pid, _started) in enumerate(everything):
            pid = int(pid)
            must = n < len(targets)
            if pid <= 1:
                continue
            if kind == "group":
                # the leader still there and still the same process: the group id is this job's group, and
                # every member is continued at once; otherwise each member known by its identity
                if pid in seen:
                    lines.append('[ -n "$o_%d" ] && same %d \'%s\' && kill -s CONT -- -%d 2>/dev/null' % (pid, pid, seen[pid], pid))
                for m in members.get(pid, []):
                    if m in seen and m > 1:
                        lines.append('[ -n "$o_%d" ] && same %d \'%s\' && kill -s CONT -- %d 2>/dev/null' % (pid, m, seen[m], m))
                if must and pid not in seen and not any(m in seen for m in members.get(pid, [])):
                    raise OSError("no process of group %d could be identified" % pid)
            else:
                if pid not in seen:
                    if must:
                        raise OSError("process %d could not be identified" % pid)
                    continue
                lines.append('[ -n "$o_%d" ] && same %d \'%s\' && kill -s CONT -- %d 2>/dev/null' % (pid, pid, seen[pid], pid))
        for pid, _started in bg:
            pid = int(pid)
            if pid > 1 and pid in seen:         # (one that has exited needs nothing undone)
                lines.append("same %d '%s' && ours=\"${ours}%d \" && %s -B -p %d 2>/dev/null" % (
                    pid, seen[pid], pid, TASKPOLICY, pid))
        if bg:
            # what they have started since this list was made is at background priority too (see _bg_put); macOS
            # shows that as a priority of 4 or less
            lines.insert(0, 'ours=" "; theirs=" %s "' % " ".join(str(int(p)) for p in theirs))
            lines += ['for round in 1 2 3 4 5; do',
                      '  new=$(%s -axo pid=,ppid=,pri= | while read p up pri; do' % PS,
                      '    [ "$pri" -le 4 ] 2>/dev/null || continue',
                      '    case "$ours" in (*" $up "*) ;; (*) continue ;; esac',     # ("(": bash 3.2, in $())
                      '    case "$ours$theirs" in (*" $p "*) ;; (*) echo "$p" ;; esac',
                      '  done)',
                      '  [ -n "$new" ] || break',
                      '  for p in $new; do ours="$ours$p "; %s -B -p "$p" 2>/dev/null; done' % TASKPOLICY,
                      'done']
        lines.append("exit 0")
        return subprocess.Popen(["/bin/sh", "-c", "\n".join(lines)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)

    def _wd_note(self, op, kind, pid):
        """Tell the watchdog that (kind, pid) is about to be stopped ("s") or has been continued ("c").
        Called under _throttle_lock. -> False when it cannot be told: the real coordinator then stops
        nothing (an in-process Core without helpers, heat_live False and no watchdog: nothing to tell)."""
        wd = self._wd
        if wd is None:
            return not self.heat_live
        if wd.poll() is not None:
            return False
        try:
            wd.stdin.write(("%s %s %d\n" % (op, kind, int(pid))).encode())
            wd.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def _watchdog_retire(p):
        if p is None:
            return
        try:
            p.stdin.write(b"x\n")
            p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    def _watchdog_sync(self):
        """One watchdog for exactly what is slowed now: the processes about to be sliced, with the
        members of their groups, the processes moved to background priority, each with its start time,
        and whatever is still stopped by this coordinator outside the plan. A new one is armed first (it
        starts out knowing what is stopped at that moment), then the old one is retired. A watchdog counts
        only while its process lives: one that has died is replaced. -> True when what is to be sliced is
        covered (always, for an in-process Core without helpers: heat_live is False); False when the new
        watchdog could not be started: then the old one stays, and the caller slices nothing."""
        if not self.heat_live and self._wd is None:
            return True
        recs = list(self._throttled.values()) if self.heat_live else []
        tlist = []
        for r in recs:
            if r["duty"]:
                tlist.append((r["kind"], r["pid"], r["started"]))
                if r["kind"] == "pid":
                    for cp, cs in r.get("kids", ()):
                        tlist.append(("pid", cp, cs))
        if self.heat_live:
            for (pid, st), info in self._tier3.items():
                if info.get("duty"):
                    tlist.append(("pid", pid, st))
            for fr in self._frozen.values():
                tlist.append((fr["kind"], fr["pid"], fr["started"]))
                for cp, cs in fr.get("extra", ()):
                    tlist.append(("pid", cp, cs))
        # (one that has exited since it was listed needs nobody to continue it. It must not count as a target that
        # cannot be identified either: that switches all slicing off, for every job)
        targets = tuple(sorted(x for x in set(tlist) if not self._stop_target_gone(x[:2], x[2])))
        groups = tuple(sorted((pid, tuple(sorted(group_members(pid) or []))) for kind, pid, _s in targets if kind == "group"))
        bg_list = [p for r in recs for p in r["bg"]]
        if self.heat_live:
            bg_list.extend(key for key in self._bg_mine if proc_started(key[0]) == key[1])
        bg_list.extend((pgid, None) for pgid in self._rates)        # (Windows: a CPU limit in place of that priority)
        bg = tuple(sorted(set(bg_list)))
        theirs = tuple(sorted(pid for pid, _st in self._bg_theirs())) if bg else ()
        with self._throttle_lock:
            planned = {(k, p) for k, p, _s in targets}
            extra = tuple(sorted((k, p, st) for (k, p), st in self._stopped_now.items() if (k, p) not in planned)) \
                if self.heat_live else ()
            sig = (targets, groups, bg, extra) + ((theirs,) if theirs else ())
            alive = self._wd is not None and self._wd.poll() is None
            if sig == self._wd_sig and (alive or self._wd is None):
                return True
            new = None
            if targets or bg or extra:
                try:
                    new = self._watchdog_spawn(targets, bg, stopped=list(self._stopped_now), extra=extra, theirs=theirs)
                except Exception:
                    LOG.exception("fan limit watchdog")
                    return False
            old, self._wd, self._wd_sig = self._wd, new, sig
        self._watchdog_retire(old)
        return True
