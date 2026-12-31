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
from .procs import (_is_interactive_tty_child, discover_agent_children, group_members, group_others, has_terminal, job_descendants,
    now, one_look, proc_backgrounded, proc_started, proc_state, ps_lstart, SAME, shared_servers, write_external_cap)


class ThrottleMixin(object):
    @staticmethod
    def _targets(rec):
        """[(kind, pid, start time)] of a record in _throttled or _frozen: its process or group first, then what is _beside it."""
        return [(rec["kind"], rec["pid"], rec["started"])] + [("pid", p, s) for p, s in rec.get("kids" if "kids" in rec else "extra", ())]

    @staticmethod
    def _still(pid, started):
        """Is the pid still this process?"""
        current = proc_started(pid)
        return current is not None and abs(current - started) <= PID_START_TOLERANCE_S

    @staticmethod
    def _beside(kind, pid):
        """[(pid, start time)] of what belongs to a job besides the process or group that _authority names, parents first. Not
        what has a terminal: a shell there would see its command stop, and take the terminal back."""
        return [p for p in (group_others if kind == "group" else job_descendants)(pid) if not has_terminal(p[0])]

    def _freeze_job(self, j, kind, pid, started, beside=()):
        """Freeze a Mac job in place via SIGSTOP (0 work lost, instant CPU drop), guarded by the crash-safe
        watchdog so it can never be left stopped if the coordinator dies. beside: what is frozen with a single process (_beside)."""
        jid = j["id"]
        if jid in self._frozen:
            return True
        if kind is None or started is None or kind == "pid" and has_terminal(pid) or self._guarded(kind, pid) or \
                self._stopped_by_other(kind, pid):      # (ours would be the SIGCONT that undoes their stop)
            return False
        self._throttle_release(jid, sync=False)
        extras = group_others(pid) if kind == "group" else list(beside)
        # Register in _frozen and arm watchdog BEFORE SIGSTOP so a crash mid-freeze still continues it
        self._frozen[jid] = {"kind": kind, "pid": int(pid), "started": started, "extra": extras, "at": now()}
        if not self._watchdog_sync():
            self._frozen.pop(jid, None)
            return False
        with self._throttle_lock:
            stopped = self._stop_one(kind, int(pid), started)
            if stopped:
                self._freeze_others(extras)
        if not stopped:
            self._frozen.pop(jid, None)
            self._watchdog_sync()
            return False
        for _ in range(5):          # (what is left then has its turn with every tick: _continue_leftovers)
            if self._freeze_late(self._frozen[jid]):
                break
        for m in shared_servers(pid) if kind == "group" else ():
            self._throttle_signal("pid", m, None, signal.SIGCONT)
        g = self.groups.get(jid)
        if kind == "group" and g is not None:       # (what is frozen starts nothing: these are all there will be)
            g["known"] = [(m, proc_started(m)) for m in group_members(pid) or []]
        LOG.info("froze job %s (%s %d)", jid, kind, int(pid))
        self.changed()
        return True

    def _freeze_late(self, fr):
        """Stop what still runs of a frozen job: what one of its processes had started before it was stopped itself, and what the SIGSTOP
        missed. macOS loses one that comes while a process is being started, and a group's misses a member that is forked at that
        moment. -> True once all of it has come to a halt. From then on it isn't looked at: if something runs later, somebody has
        continued it."""
        if fr.get("still") or system.group_stopped is not None or self._pid_reused(fr["pid"], fr["started"]):   # (Windows: _hold_late)
            return True
        group, extras = fr["pid"] if fr["kind"] == "group" else None, fr["extra"]
        new = [p for p in group_others(group) if p not in extras] if group else []
        extras += new
        if new and not self._watchdog_sync():
            del extras[-len(new):]              # (so that they are new again with the next look)
            return False
        ours = [(p, proc_started(p)) for p in group_members(group) or []] if group else [(fr["pid"], fr["started"])]
        late = [p for p in ours + [x for x in extras if ("pid", x[0]) in self._stopped_now] if self._runs(p[0])]
        servers = shared_servers(group) if late and group else ()
        late = [p for p in late if p[0] not in servers]
        with self._throttle_lock:
            self._freeze_others(new)
            # On record already: as itself, or with its group. One that can't be stopped (sudo) is not waited for: with every tick the
            # others would be stopped again, also what somebody has continued.
            late = [p for p in late if self._throttle_signal("pid", p[0], p[1], signal.SIGSTOP) or not self._runs(p[0])]
        fr["still"] = not new and not late
        return fr["still"]

    @staticmethod
    def _runs(pid):
        """(Linux, disk sleep: it stops when it comes out of that. A make whose child was stopped before its exec stays there.)"""
        try:
            return psutil.Process(pid).status() not in (psutil.STATUS_STOPPED, psutil.STATUS_TRACING_STOP, psutil.STATUS_ZOMBIE,
                                                        psutil.STATUS_DISK_SLEEP)
        except psutil.Error:
            return False

    def _freeze_others(self, who):
        """Stop these processes of a job that is being frozen, unless somebody else has. Under _throttle_lock."""
        for cp, cs in who:
            if ("pid", cp) not in self._stopped_now and not self._stopped_by_other("pid", cp):
                self._stop_one("pid", cp, cs)

    def _stop_one(self, kind, pid, started):
        """SIGSTOP for one process or group, on record and known to the watchdog before it goes out. Under _throttle_lock."""
        if not self._wd_note("s", kind, pid):
            return False
        self._stopped_now[(kind, pid)] = started
        if kind == "group" and pid not in self._outside:
            self._outside[pid] = {p for p, _s in group_others(pid)}
        if self._throttle_signal(kind, pid, started, signal.SIGSTOP):
            return True
        if not system.still_held(pid):          # (else _continue_leftovers continues the rest)
            self._stopped_now.pop((kind, pid), None)
            if kind == "group":
                self._outside.pop(pid, None)
            self._wd_note("c", kind, pid)
        return False

    def _unfreeze_job(self, jid):
        """Continue a frozen job (SIGCONT via _continue) and update the watchdog."""
        fr = self._frozen.pop(jid, None)
        if fr is None:
            return False
        # (a parent last: a shell in a terminal of its own is not to see its command stopped)
        self._continue([t[:2] for t in reversed(self._targets(fr))])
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
        level = self._effective_throttle()[2]
        return level if rec["duty"] or level == 1 else int(bool(rec["bg"]))

    def _throttle_ok(self, j):
        """May this job be slowed? Also one that is stuck in pausing, but not one that is about to end or frozen."""
        if j["backend"] != "mac" or j["exited"] or j["cancel_requested"] or j["id"] in self._frozen:
            return False
        if j["exit_after_save"]:
            # Give a job that can save time to do so. A plain command runs on through the guard's grace
            # period: keep its CPU limit until _signal_job. The request is recorded just after request_pause.
            if j["state"] != "pausing" or not j.get("max_cpu") or not self._no_reports(j):
                return False
            r = self._stops.get(j["id"])
            return j["reason"] == "guard" if r is None else r["stage"] == "asked" and not r.get("force_now")
        return j["state"] == "pausing" or j["state"] in ("running", "resuming") and j["desired"] == "running"

    def peer_update(self, got):
        """app.py, from a worker thread: what the peer throttler answered (a set of process groups; None: no answer, the list it had
        is kept). A job seen for the first time is sliced only once a newer answer has come."""
        self.peer_failed = got is None
        if got is not None:
            self.peer_pgids = frozenset(got)
            self.peer_seq += 1
            self.peer_at = now()
            self.peer_wanted = False

    def _peer_fresh(self):
        """May anything be stopped in slices as far as the peer throttler is concerned? Its list must be recent, and reading it must
        have worked the last time: a group it took over since could be fought over otherwise."""
        return not self.peer_on or (not self.peer_failed and self.peer_at is not None and now() - self.peer_at <= PEER_STALE_S)

    def _stopped_by_other(self, kind, pid):
        """Is the process, or any member of the group, stopped right now by somebody else (the battery guard, the user, a
        debugger), and not by us (_stopped_now)? Can't tell: yes."""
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
        """Does another throttler on this machine own this process (group)? Two must not fight over one: it is left alone entirely."""
        try:
            if not self.peer_pgids:
                return False
            if kind == "pid":
                return os.getpgid(pid) in self.peer_pgids
            # (also a resume_cmd that runs under the peer's own launcher)
            return pid in self.peer_pgids or any(os.getpgid(k.pid) in self.peer_pgids for m in group_members(pid) or []
                                                 for k in psutil.Process(m).children(recursive=True))
        except (OSError, psutil.Error):
            return False

    def _tier3_sync(self, low, eff_duty, t):
        """Heavy children of agents that are no jobs ("tier 3"): background priority, and with `throttle_agent_duty` also slices with
        a floor of 50 % for those that have used more than 2 cores for 30 s. discover_agent_children leaves out MCP/LSP
        servers and the like."""
        st = self.settings()
        if not (low and st["throttle_agent_children"] and self.heat_live):
            if self._tier3:
                self._tier3_release()
            self.cpu_cap.update(tier3_bg=0, tier3_sliced=0)
            return
        use_duty = st["throttle_agent_duty"] and eff_duty < 0.99
        jobs = [x for rec in list(self._throttled.values()) + list(self._frozen.values()) for x in self._targets(rec)]
        for j in self.active_jobs(cloud=False):
            kind, pid, started = self._authority(j)
            if kind and j["id"] not in self._throttled and j["id"] not in self._frozen:     # (it is let go so that it can save or end)
                jobs += [(kind, pid, started)] + [("pid", p, s) for p, s in self._beside(kind, pid)]
        found = discover_agent_children(exclude_pids={p for kind, p, _s in jobs if kind == "pid"},
                                        exclude_pgids={p for kind, p, _s in jobs if kind == "group"} | self.peer_pgids)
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
                info = self._tier3[key] = {"was_bg": applied is None, "bg": bool(applied), "duty": False, "hot_since": None,
                                           "tty": _is_interactive_tty_child(cached)}
            info["hot_since"] = (info["hot_since"] or t) if cpu >= TIER3_HOT_CPU_PCT else None
            want_duty = (use_duty and not info["tty"] and info["hot_since"] is not None
                         and t - info["hot_since"] >= TIER3_HOT_HOLD_S and not self._stopped_by_other("pid", pid))
            if info["duty"] != want_duty:
                info["duty"] = want_duty
                if not want_duty:
                    self._continue([("pid", pid)])
        self._tier3_release(drop)
        self.cpu_cap["tier3_bg"] = sum(1 for x in self._tier3.values() if x["bg"] or x["was_bg"])
        self.cpu_cap["tier3_sliced"] = sum(1 for x in self._tier3.values() if x["duty"])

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
        bg_on, eff_duty, _level = self._effective_throttle()
        low, machine_duty = self._machine_throttle()
        slicing = eff_duty < 0.99
        if not bg_on and not slicing and not self._throttled and not self._tier3:
            write_external_cap(self.external_cap_path, 1.0, False)
            return
        self._bg_adopt()
        want, handed = {}, set()
        if low or slicing:                      # (low alone: they run freely, but _tier3_sync has to know them as jobs)
            for j in self.active_jobs(cloud=False):
                if not self._throttle_ok(j):
                    continue
                kind, pid, started = self._authority(j)
                if kind is None or started is None:
                    continue
                if self._guarded(kind, pid):
                    handed.add(j["id"])         # another throttler has it: handed over, see below
                else:
                    want[j["id"]] = (kind, pid, started)
        for jid, rec in list(self._throttled.items()):
            if want.get(jid) != (rec["kind"], rec["pid"], rec["started"]):
                # (also: another process has taken the job over.) Handed over to another throttler: our own stop
                # is undone, the background priority stays for it to manage.
                self._throttle_release(jid, sync=False, keep_bg=jid in handed)
        do_desc_scan = abs(t - self._desc_scan_at) >= DESC_SCAN_S        # (abs: the clock was set back)
        if do_desc_scan:
            self._desc_scan_at = t
        peer_ok = self._peer_fresh()
        # (workers are started late too. What a group has started in others is looked for with every tick: a test in a group of its
        # own is often over in 5 s)
        with one_look():
            beside = {jid: self._beside(kind, pid) for jid, (kind, pid, _s) in want.items()
                      if kind == "group" or do_desc_scan or jid not in self._throttled}
        for jid, (kind, pid, started) in want.items():
            rec = self._throttled.get(jid)
            if rec is None:
                rec = self._throttled[jid] = {"job": jid, "kind": kind, "pid": pid, "started": started, "bg": [], "nobg": set(),
                                              "was_bg": set(), "duty": False, "kids": beside[jid],
                                              "tty": kind == "pid" and has_terminal(pid),
                                              # sliced only once the peer throttler's list has been read after this
                                              # first sighting (a group it registered a moment ago is on no older list)
                                              "peer_after": self.peer_seq if self.peer_on else None}
                self.changed()
            elif jid in beside:
                self._continue([("pid", p[0]) for p in rec["kids"] if p not in beside[jid]])
                rec["kids"] = beside[jid]
            fresh = rec["peer_after"] is None or self.peer_seq > rec["peer_after"]
            if not fresh or (slicing and not peer_ok):
                self.peer_wanted = True           # app.py asks the peer throttler at once; until it answers: level 1 at most
            if bg_on or low and rec["tty"]:
                self._bg_apply(rec)
            elif rec["bg"] or rec["nobg"] or rec["was_bg"]:     # (only a CPU target is left)
                self._bg_undo([("job", jid)])
                rec.update(bg=[], nobg=set(), was_bg=set())
            # (never what somebody else has stopped: our SIGCONT at the end of the slice would undo that)
            duty = slicing and not rec["tty"] and fresh and peer_ok and not self._stopped_by_other(kind, pid)
            if rec["duty"] != duty:
                rec["duty"] = duty
                self.changed()
                if not duty:                    # back at level 1: out of the plan first, then continued
                    self._throttle_plan()
                    self._continue([x[:2] for x in self._targets(rec)])
        self._tier3_sync(low, machine_duty, t)
        write_external_cap(self.external_cap_path, machine_duty, bg_on)         # (for cooperating tools)
        # Nothing is sliced unless a watchdog for exactly these processes is armed: a coordinator that dies mid-slice would leave
        # them stopped. It is tried again with the next tick.
        if not self._watchdog_sync():
            for rec in self._throttled.values():
                if rec["duty"]:
                    rec["duty"] = False
                    self.changed()
            for info in self._tier3.values():
                info["duty"] = False
        self._throttle_plan()
        self._continue([x[:2] for r in self._throttled.values() if not r["duty"] and not self.limit_plan(r["job"]) for x in self._targets(r)])

    def _throttle_plan(self):
        _bg_on, eff_duty, _level = self._effective_throttle()
        targets = []
        for rec in self._throttled.values():
            if rec["duty"] and not self.limit_plan(rec["job"]):     # (else its own slices do both: job_limits.py)
                targets += self._targets(rec)
        t3_targets = self._tier3_sliced()
        plan = (eff_duty, tuple(targets))
        if t3_targets:
            plan += (max(TIER3_DUTY_FLOOR, self._machine_throttle()[1]), tuple(t3_targets))
        with self._throttle_lock:
            self.throttle_plan = plan if eff_duty < 0.99 and (targets or t3_targets) else None

    @staticmethod
    def _planned(plan):
        """All targets of a plan, agents' children too."""
        return plan[1] + (plan[3] if len(plan) > 2 else ()) if plan else ()

    def _tier3_sliced(self):
        return [("pid", pid, st) for (pid, st), info in self._tier3.items() if info["duty"]]

    def _frozen_now(self):
        """{(kind, pid)} of everything that is stopped because its job is paused."""
        return {x[:2] for fr in list(self._frozen.values()) for x in self._targets(fr)}

    def _continue(self, who, slice_end=False):
        """SIGCONT to those of `who` [(kind, pid)] that this coordinator has stopped and not continued yet, and to nothing else.
        One stays outstanding until its SIGCONT has gone out or it has verifiably exited (_continue_leftovers tries again).
        slice_end: not a job that was paused during the slice (it would run on, and count as frozen)."""
        with self._throttle_lock:
            paused, groups = self._frozen_now() if slice_end else (), []
            for key in who:
                if key in self._stopped_now and key not in paused:
                    started = self._stopped_now[key]
                    if self._pid_reused(key[1], started) or self._throttle_signal(key[0], key[1], None, signal.SIGCONT) or self._stop_target_gone(key, started):
                        self._stopped_now.pop(key, None)
                        self._wd_note("c", key[0], key[1])
                        if key[0] == "group":
                            groups.append(key[1])
            with one_look():            # (after the last SIGCONT, once for all of them)
                for pgid in groups:
                    self._continue_strays(pgid)

    def _continue_strays(self, pgid):
        """ninja, turbo and others give every command a group of its own, right after the fork. If the SIGSTOP for their group comes at
        that moment, the command takes it along, and the SIGCONT for the group misses it: the build would hang for good. What was
        outside before the SIGSTOP was not hit by it: if it is stopped, somebody else did that. Under _throttle_lock."""
        before = self._outside.pop(pgid, ())
        for pid, _started in group_others(pgid):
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
        """Every tick: what is still stopped by us although it is in no slice and in no paused job (its SIGCONT failed, or the job is
        no longer paused) is continued."""
        for jid in list(self._frozen):
            j = self.job(jid, must=False)
            if j is None or j["state"] != "paused" or j["desired"] != "paused":
                self._unfreeze_job(jid)
        if self._frozen:
            self._watchdog_sync()       # (one that has died is replaced)
            for fr in list(self._frozen.values()):
                self._freeze_late(fr)
        with self._throttle_lock:
            plan = self.throttle_plan
            inplan = self._frozen_now() | {x[:2] for x in self._planned(plan) + tuple(self._limit_targets())}
            left = [key for key in self._stopped_now if key not in inplan]
        if left:
            self._continue(left)

    def _bg_apply(self, rec):
        """Background priority for the job's process or every member of its group, and for its kids (_beside). Each process once."""
        procs = [(rec["pid"], rec["started"])] if rec["kind"] == "pid" else [(p, proc_started(p)) for p in group_members(rec["pid"]) or []]
        procs += rec["kids"]
        for key in ("bg", "nobg", "was_bg"):
            for p in [p for p in rec[key] if proc_state(p[0], p[1]) == "dead"]:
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
        key, since = (pid, started), now()
        if proc_backgrounded(pid) is not False:
            if key not in self._bg_mine:
                self._bg_adopt()                # (it may have been started a moment ago)
            if key not in self._bg_mine:
                return None
            since = self._bg_mine[key][0]
        elif not self._taskpolicy(pid, started, True):
            return False
        self._bg_note(pid, started, owner, since)
        return True

    def _bg_note(self, pid, started, owner, since):
        self._bg_mine[(pid, started)] = (since, owner)
        try:
            self._bg_groups.setdefault(os.getpgid(pid), (since, owner))
        except OSError:
            pass

    def _bg_theirs(self):
        """The processes on record that were at background priority before us."""
        return {key for key, info in self._tier3.items() if info["was_bg"]}.union(
            *(rec["was_bg"] for rec in self._throttled.values())) - set(self._bg_mine)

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
        """taskpolicy -b (background priority) or -B (undo it) for one process, if the pid still is that process."""
        if pid <= 1 or pid in (os.getpid(), os.getppid()) or started is None or not self._still(pid, started):
            return False
        try:
            return subprocess.run([TASKPOLICY, "-b" if on else "-B", "-p", str(int(pid))], capture_output=True,
                                  timeout=5).returncode == 0
        except Exception:
            return False

    def _throttle_release(self, jid, sync=True, keep_bg=False):
        """Stop slowing a job, whatever has become of it: out of the slice plan first, then continued, then back at normal priority
        (keep_bg: not that, another throttler has taken the job over and manages its priority now)."""
        rec = self._throttled.pop(jid, None)
        if rec is None:
            return
        self._throttle_plan()
        self._continue([x[:2] for x in self._targets(rec)])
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
        self.cpu_cap["jobs"] = dict(self.cpu_cap["jobs"], active=False, duty=1.0, action="")
        self._cpu_cap["slowed"] = None
        for jid in list(self._throttled):
            self._throttle_release(jid, sync=False)
        self._limits_release()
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

    def _slice_stop(self, kind, pid, started):
        """Stop one target at the start of a slice, unless somebody else has a hand in it. Under _throttle_lock."""
        if self._peer_fresh() and not self._stopped_by_other(kind, pid):
            self._stop_one(kind, pid, started)

    def throttle_cycle(self, sleep=time.sleep):
        """One slice for the jobs in the plan: stop them, wait, continue them, wait. Agents' children (t3) may run longer."""
        plan = self.throttle_plan
        if not plan:
            return False
        duty, targets = plan[:2]
        t3_duty, t3_targets = plan[2:] or (1.0, ())
        try:
            with one_look():            # (for _outside. What leaves its group after it gets a SIGCONT more than it needs)
                for target in self._planned(plan):
                    with self._throttle_lock:
                        if target in self._planned(self.throttle_plan):         # (else released meanwhile)
                            self._slice_stop(*target)
            if t3_targets and t3_duty > duty:
                sleep(HEAT_SLICE_S * (1.0 - t3_duty))
                self._continue([x[:2] for x in t3_targets], slice_end=True)
                sleep(HEAT_SLICE_S * (t3_duty - duty))
            else:
                sleep(HEAT_SLICE_S * (1.0 - duty))
        finally:
            self._continue([x[:2] for x in targets + t3_targets], slice_end=True)
        sleep(HEAT_SLICE_S * duty)
        return True

    @staticmethod
    def _throttle_signal(kind, pid, started, sig):
        """The second and last place where the coordinator sends a signal, and it sends only SIGSTOP and SIGCONT: to a group as a
        group, to a pid alone. SIGSTOP goes out only if the pid still is that process (for a group: its leader, with members
        left). SIGCONT is not checked that way: it goes to exactly what was stopped (_continue: unless another process has that
        pid by now), whatever has happened to the job since, so that nothing stays stopped. Never signalled: pid <= 1, the
        coordinator, its parent, its own process group. -> sent."""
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
                    # the leader is still that process, or it has exited and is our own unreaped child (its pid cannot have gone
                    # to anyone else)
                    if proc_state(pid, started) != "alive":
                        lead = psutil.Process(pid)
                        if lead.status() != psutil.STATUS_ZOMBIE or lead.ppid() != os.getpid():
                            return False
                    left = group_members(pid)
                    if not left or os.getpid() in left:
                        return False
                elif not ThrottleMixin._still(pid, started):
                    return False
            if kind == "group":
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)               # only that process, never its group
            return True
        except (OSError, psutil.Error, ValueError, TypeError):
            return False

    # If the coordinator dies while a process is stopped (kill -9, a crash), nobody would continue it. So while anything is
    # slowed, a tiny /bin/sh waits on a pipe. Before every SIGSTOP the coordinator writes "s <kind> <pid>" to it, and
    # "c <kind> <pid>" once that process has been continued (or has exited). When the pipe closes without the word "x", the
    # coordinator is gone: the watchdog sends SIGCONT to what is stopped at that moment, and only that, and undoes the
    # background priority. It knows every process by pid AND start time (ps_lstart): a pid that has gone to another process
    # since is not touched.
    def _watchdog_spawn(self, targets, bg=(), stopped=(), extra=(), theirs=()):
        """targets: [(kind, pid, start time)] that may be stopped (a group: its leader); bg: [(pid, start time)] at background
        priority because of us; stopped: [(kind, pid)] stopped by us right now; extra: [(kind, pid, start time)] still stopped
        by us although they are in no slice now (a SIGCONT that failed); theirs: pids that were at background priority before
        (they and their children are left alone). -> the watchdog's Popen. Raises if a target's identity cannot be established
        (then nothing may be sliced); one that has exited meanwhile is left out."""
        if system.watchdog is not None:
            return system.watchdog(stopped, [pid for pid, _started in bg])
        members = {}
        everything = list(targets) + list(extra)
        for kind, pid, _started in everything:
            if kind == "group":         # its members, each by its own identity, for when the leader is gone
                members[int(pid)] = [m for m in group_members(pid) or [] if m != int(pid)]
        seen = ps_lstart([pid for _k, pid, _s in everything] + [m for ms in members.values() for m in ms] + [p for p, _s in bg])
        lines = [SAME]
        for _kind, pid in stopped:
            if int(pid) > 1:
                lines.append("o_%d=1" % int(pid))
        lines += ['while read op k p; do',
                  '  [ "$op" = x ] && exit 0',
                  '  case "$p" in ""|*[!0-9]*) continue ;; esac',
                  '  case "$op" in s) eval "o_$p=1" ;; c) eval "o_$p=" ;; esac',
                  'done']
        for n, (kind, pid, started) in enumerate(everything):
            pid = int(pid)
            # (one that has ended just now needs nobody to continue it. In a big build that happens all the time, and it is no reason
            # to leave the others without: Pause and every CPU limit would fail)
            must = n < len(targets) and pid not in seen and not self._stop_target_gone((kind, pid), started)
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
                if must and not any(m in seen for m in members.get(pid, [])):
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
        """Tell the watchdog that (kind, pid) is about to be stopped ("s") or has been continued ("c"). Under _throttle_lock.
        -> False when it cannot be told: then nothing may be stopped. (Without helpers, heat_live False: nothing to tell.)"""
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
        """One watchdog for exactly what is slowed now: what may be stopped, with the members of the groups, what is at background
        priority, and whatever is still stopped outside the plan. A new one is armed first, then the old one is retired; one
        that has died is replaced. -> False when the new one could not be started: then the old one stays, and the caller
        slices nothing. (heat_live False, a Core without helpers: always True.)"""
        if not self.heat_live and self._wd is None:
            return True
        recs, tlist = [], []
        if self.heat_live:
            recs = list(self._throttled.values())
            tlist = [x for r in [r for r in recs if r["duty"]] + list(self._frozen.values()) for x in self._targets(r)]
            tlist += self._tier3_sliced() + list(self._limit_targets())
        # (one that has exited since needs nobody to continue it. It must not count as a target that cannot be identified either:
        # that switches all slicing off, for every job)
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
