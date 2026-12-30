"""The swap / RAM guard and stop requests: who is asked to save and stop, escalation to SIGTERM and
SIGKILL, and the only place that sends those signals (_signal_job)."""
import time

import psutil

from .. import system
from ..system import os, signal
from .config import (COOP_ONLY, COOP_QUIET_S, GUARD_GRACE_S, GUARD_IDLE_S, GUARD_KILL_WAIT_S, GUARD_TERM_GRACE_S,
    PID_START_TOLERANCE_S, STOP_TERM_GRACE_S)
from .procs import (group_members, now, proc_started, proc_state)
from .validate import ApiError


class GuardMixin(object):
    """The swap / RAM guard and stop requests: who is asked to save and stop, escalation to SIGTERM and
    SIGKILL, and the only place that sends those signals (_signal_job)."""

    # ------------------------------------------------------------------ guard
    def _ram_line(self, headroom):
        """-> (free RAM in GB below which the guard trips, what ends such a trip). The headroom, except while one job
        runs alone below it (alone.py): then half of what was expected to stay free next to it."""
        held = self.db.q("SELECT alone FROM leases WHERE status='granted' AND backend='mac' LIMIT 2")
        if len(held) == 1 and held[0]["alone"] is not None and held[0]["alone"] / 2.0 < headroom:
            return held[0]["alone"] / 2.0, min(held[0]["alone"] * 0.75, headroom + self.guard_clear_margin_gb)
        return headroom, headroom + self.guard_clear_margin_gb

    def _short_for_nothing(self, short):
        """short: free RAM is the only trouble. Has that been so for a while with no job of ours there? Then other
        programs hold the memory and nothing can be stopped: a trip would only keep the queue closed for as long as
        they do, also for a job that fits. Admission looks at the free RAM itself."""
        if not short or self._our_jobs_there():
            self._short_since = None
            return False
        if self._short_since is None:
            self._short_since = time.monotonic()
        return time.monotonic() - self._short_since >= GUARD_IDLE_S and self._guard_rested()

    def guard_tick(self, sample):
        self.mac = sample
        st = self.settings()
        g = self.guard
        g["mode"], g["headroom_gb"] = st["guard_mode"], st["ram_headroom_gb"]
        g["free_gb"] = sample["ram_available_gb"]
        sw = sample["swap_used_mb"]
        if g["swap_baseline_mb"] is None:
            g["swap_baseline_mb"] = self.db.kv_get("swap_baseline_mb", None)
            if g["swap_baseline_mb"] is None or sw < g["swap_baseline_mb"]:
                g["swap_baseline_mb"] = sw
        if sw < g["swap_baseline_mb"]:
            g["swap_baseline_mb"] = sw          # swap shrank: tighten the baseline
            self.db.kv_set("swap_baseline_mb", sw)
        if not system.SWAP_GROWS_WHEN_SHORT:
            g["swap_baseline_mb"] = sw          # Windows: free RAM decides alone, no growth ever counts
        reasons, watch = [], []
        line, enough = self._ram_line(st["ram_headroom_gb"])
        ram_short = sample["ram_available_gb"] < line
        if ram_short:
            reasons.append("only %.1f GB free, under the %g GB headroom" % (sample["ram_available_gb"], st["ram_headroom_gb"]))
        elif sample["ram_available_gb"] < st["ram_headroom_gb"] * 1.25:
            watch.append("free RAM close to the headroom")
        if st["guard_mode"] == "strict" and sw > 0 and system.SWAP_GROWS_WHEN_SHORT:
            reasons.append("swap in use (%.0f MB)" % sw)
        elif st["guard_mode"] == "growth" and sw > g["swap_baseline_mb"] + st["swap_growth_mb"]:
            reasons.append("swap grew by %.0f MB" % (sw - g["swap_baseline_mb"]))
        if sample["pressure"] == "critical":
            reasons.append("memory pressure critical")
        elif sample["pressure"] == "warn":
            watch.append("memory pressure elevated")
        prev = g["status"]
        since = ram_short or self._short_since is not None or (prev == "tripped" and self._guard_ram)
        if self._short_for_nothing(since and sample["ram_available_gb"] < enough and len(reasons) == int(ram_short)):
            watch, reasons, ram_short, self._guard_ram = reasons + watch, [], False, False
        bad = bool(reasons)
        # Hysteresis: one odd sample neither trips the guard nor ends a trip. It trips after
        # guard_trip_samples bad samples in a row. A trip that was about free RAM ends only after
        # guard_clear_samples samples in a row with free RAM >= headroom + margin (otherwise it flaps
        # around the headroom, granting and refusing leases); a swap/pressure trip ends with its cause.
        self._guard_bad = self._guard_bad + 1 if bad else 0
        if prev == "tripped":
            self._guard_ram = self._guard_ram or ram_short
            roomy = sample["ram_available_gb"] >= enough
            self._guard_good = self._guard_good + 1 if (not bad and roomy) else 0
            tripped = bad or (self._guard_ram and self._guard_good < self.guard_clear_samples)
        else:
            tripped = self._guard_bad >= self.guard_trip_samples
            self._guard_ram, self._guard_good = tripped and ram_short, 0
        if tripped and not bad:
            watch = ["waiting for free RAM to stay above %g GB" % round(enough, 2)]
        g["status"] = "tripped" if tripped else ("watch" if (watch or reasons) else "ok")
        g["reason"] = "; ".join(reasons or watch)
        if g["status"] != prev:
            self.event("Swap/RAM guard: %s%s" % (g["status"], (" (%s)" % g["reason"]) if g["reason"] else ""),
                       level="warn" if g["status"] == "tripped" else "info")
            if prev == "tripped":
                self._guard_asked.clear()       # the next trip starts afresh
                self._target = None
                self._owed_resumes()            # Resumes pressed during the trip are carried out now
                self._stops_revoke()            # requests not yet enforced are withdrawn, not forgotten
                self.schedule()
        if self._stops_restored and not bad and not tripped:
            self._stops_restored = False
            self._stops_revoke()                # what the guard asked for before a restart is not needed any more
        if self._owed and not tripped and not bad:
            self._owed_resumes()                # (also the ones a restart found in the database)
        self._stops_tick(tripped and bad)       # every stop request is followed up on every sample
        if tripped and bad:                     # act only on a sample that is itself bad
            self._guard_act(reasons, sw)

    def _owed_resumes(self):
        """Carry out the Resumes that were pressed while the guard needed their job stopped
        (request_resume). The guard is no longer tripped. A job that has stopped meanwhile is relaunched
        through the usual admission; one that has had its SIGTERM and is still exiting is relaunched
        once it is gone (the older meaning of resume_owed, with desired = running)."""
        self._owed = False
        for j in self.db.q("SELECT id FROM jobs WHERE resume_owed=1 AND desired='paused' AND state != 'finished'"):
            self.db.update("jobs", "id", j["id"], {"resume_owed": 0})
            r = self._stops.get(j["id"])
            if r is not None and r["stage"] not in ("term", "kill"):
                self._stops.pop(j["id"], None)      # withdrawn here, by the Resume
            try:
                self.request_resume(j["id"], actor="memory is free again; Resume was pressed during the guard trip")
            except ApiError:
                pass

    def _guard_act(self, reasons, sw):
        g = self.guard
        grew = g["mode"] == "growth" and any(r.startswith("swap grew") for r in reasons)
        if self._target:
            jid = self._target
            r = self._stops.get(jid)
            if r is not None and r["stage"] != "coop":
                # That job has its grace period, or is being force-stopped (_stops_tick). While that is
                # under way it stays the target: the growth is NOT accepted as the new baseline before it
                # is really gone, and no other job is asked.
                return
            # gone, resumed, or a job that may not be force-stopped (it is not asked again during this trip)
            j = self.job(jid, must=False)
            if r is not None and r.get("told") and j is not None and self._coop_running(j) and \
                    now() - r["asked_at"] < GUARD_GRACE_S:
                return      # its session was told only just now: one job at a time here too
            gone = r is None and (j is None or j["state"] == "finished" or self._gone(j))
            self._target = None
            if gone and grew:
                g["swap_baseline_mb"] = sw   # acted on this growth; only new growth trips again
                self.db.kv_set("swap_baseline_mb", sw)
            # one at a time: this tick's sample may predate the memory that job frees when it exits,
            # so pick the next job (if still tripped) from a fresh sample on the next tick
            return
        forcing = [jid for jid, r in self._stops.items() if r["stage"] in ("term", "kill")]
        if forcing:
            # a job from an earlier trip has had its SIGTERM and is still being followed up: it is this
            # trip's target too. It is not asked again (that would restart its deadlines) and nobody
            # else is asked before it is gone.
            self._target = forcing[0]
            self._guard_asked.add(forcing[0])
            return
        # Each job is asked once per trip (a job that ignores the request, e.g. one the user paused that
        # is stuck in a long step, used to be chosen again and again while another job kept running).
        # First kind: jobs with a live process, which can be watched and, if need be, force-stopped.
        # (a job that said it exited while its process stays, a notebook kernel, still holds its memory: _lingering)
        jobs = [j for j in self.active_jobs(cloud=False) if not j["exited"] or self._lingering(j)]
        # ...and so does a group the coordinator started whose leader has exited while a member runs on
        mac = [j for j in jobs if j["state"] in ("running", "resuming", "pausing", "paused") and
               (self._alive(j) is True or self._group_state(j["id"]) == "alive")]
        # A Mac job with no verified process (most jobs a session runs by hand are registered without a
        # pid) can't be watched or signalled, but it holds memory all the same: it is asked too, and its
        # session is told at once to stop it (_stop_tell).
        coop = [j for j in jobs if self._unverified(j)]
        cands = [j for j in mac + coop if j["id"] not in self._guard_asked]
        # A frozen job with no resume_cmd cannot be auto-relaunched after SIGTERM: flag it instead of killing it
        filtered = []
        for j in cands:
            if j["id"] in self._frozen and not j.get("resume_cmd"):
                self._guard_asked.add(j["id"])
                self.flag("frozen_no_resume", "%s|frozen_no_resume" % j["id"],
                          "'%s' is frozen and holds RAM while memory is tight, but has no resume command so the guard "
                          "did not kill it; Stop or Resume it yourself" % j["label"],
                          session_id=j["session_id"], job_id=j["id"], tab_id=j["tab_id"], cooldown=300)
                continue
            filtered.append(j)
        cands = filtered
        if not cands:
            if grew and not mac and not any(self._coop_running(j) for j in jobs):
                # no Mac job (left) to stop, so this growth isn't something the guard can act on.
                # Accept it as the new baseline; otherwise the guard stays tripped until reboot (swap
                # doesn't shrink) and every Mac lease is refused. New growth still trips again. While an
                # asked job is still running the baseline stays: its memory has not been freed. That goes
                # for a job without a pid as well, until its session says it has stopped.
                g["swap_baseline_mb"] = sw
                self.db.kv_set("swap_baseline_mb", sw)
            return
        t, why = self.guard_choice(cands)       # the job that is the reason first (over_use.py)
        self.request_pause(t["id"], "guard", exit_after_save=True)
        j = self.job(t["id"])
        r = self._stop_open(j, prev=self._stops.get(t["id"]) or t)
        self._target = t["id"]
        self._guard_asked.add(t["id"])
        tell = r["kind"] is None and self._alive(j) is not True     # nothing to wait for and nothing to signal
        g["last_action"] = "asked '%s' to save and stop to free memory (%s)%s%s" % (
            t["label"], "; ".join(reasons), why and ": " + why, "; it has no process on record, so its session was told to stop it" if tell else "")
        g["last_action_at"] = now()
        self.event("Guard " + g["last_action"], level="warn", session_id=t["session_id"], tab_id=t["tab_id"],
                   private=bool(t["private"] or why), job_id=t["id"])       # (what a job uses is not for the public page)
        if tell:
            self._stop_tell(j, r, unconfirmed=self.reporterless(t))

    def _unverified(self, j):
        """A Mac job that may be running although no process can be verified for it (no pid on record,
        or one that cannot be inspected): a cooperative candidate for the guard. Not one that waits for
        its relaunch (nothing runs), not a paused one, and not one whose lease is still queued (a waiting
        `loadcap run`: its command has not started, so it holds no memory and nothing could confirm a stop;
        asking it kept a trip about swap growth going for as long as it waited, with nothing running)."""
        return (j["backend"] == "mac" and not j["exited"] and j["state"] in ("running", "resuming", "pausing")
                and not j.get("relaunch_wait") and self._alive(j) is None and self._group_state(j["id"]) is None
                and not self._lease_queued(j))

    def _lease_queued(self, j):
        """The job has asked for a local lease and holds none yet. Also when it never got one: its client went
        away while it waited, and the reaper took the request back (nobody was left to start the command)."""
        rows = self.db.q("SELECT status, granted_at FROM leases WHERE job_id=? AND backend='mac'", (j["id"],))
        got = {r["status"] for r in rows}
        if "granted" in got:
            return False
        return "queued" in got or (got == {"released"} and not j.get("reported") and not any(r["granted_at"] for r in rows))

    def _coop_running(self, j):
        """Does a Mac job without a verified process still count as running? Yes until something says
        it stopped: its state is running/resuming/pausing, or the guard marked it paused itself (a job
        that had never reported, see request_pause) and neither the job nor its session has confirmed."""
        r = self._stops.get(j["id"])
        running = self._unverified(j) or bool(
            r and r.get("unconfirmed") and j["backend"] == "mac" and j["state"] == "paused"
            and not j["exited"] and not j.get("reported") and self._alive(j) is None)
        if not running or not self._session_quiet(j):
            return running
        # Its session sends no heartbeats any more (or has ended): nothing will ever say that the job
        # stopped. It counts only while a stop request for it is under COOP_QUIET_S old (the session may
        # come back and fetch it); after that the guard stops waiting for it (_stops_tick).
        return bool(r and r["stage"] == "coop" and not r.get("given_up") and now() - r["asked_at"] < COOP_QUIET_S)

    def _session_quiet(self, j):
        """Nobody is there who could be told about the job, or confirm anything for it: its session is
        stale (no heartbeats) or ended, or the job has no session at all (it used to count as "not
        quiet", and a job without a pid and without a session kept a tripped guard tripped for good)."""
        s = self.session(j["session_id"], must=False) if j["session_id"] else None
        return s is None or s["status"] != "active"

    def _nobody_there(self, j):
        """A Mac job with no process on record whose session has gone quiet: nothing can confirm a
        Pause, and nothing can be told to stop it."""
        return (j["backend"] == "mac" and not j["pid"] and self._group_state(j["id"]) is None
                and self._session_quiet(j))

    def _guard_note(self, j, action, level="warn"):
        self.guard["last_action"] = action
        self.guard["last_action_at"] = now()
        self.event("Guard " + action, level=level, session_id=j["session_id"], tab_id=j["tab_id"],
                   private=bool(j["private"]) or j.get("reason") == "heat", job_id=j["id"])

    # One stop request per job. The guard asks a job to save and stop (exit_after_save) and opens a
    # record: the job id, a generation (jobs.stop_gen, counted up for every request) and the exact
    # process the coordinator may signal for it at that moment (_authority). Both deadlines belong to
    # that one record: SIGTERM GUARD_GRACE_S after the request (client.py saves at its next step and exits
    # on SIGTERM), SIGKILL GUARD_TERM_GRACE_S after the SIGTERM. A record ends when the process is
    # gone, on Resume or when the job is no longer asked to stop; when another process attaches, a new
    # request with a full grace period replaces it. Every other process is cooperative only.
    # force: the user's Stop (request_stop): no grace period before the SIGTERM, and only the user takes it back.
    # A request that replaces another one (prev) inherits that.
    def _stop_open(self, j, prev=None, force=False):
        gen = int(j.get("stop_gen") or 0) + 1
        force = bool(force or (prev and prev.get("force_now")))
        self.db.update("jobs", "id", j["id"], {"stop_gen": gen, "stop_forced": int(force)})
        kind, pid, started = self._authority(j)
        was = prev["prev"] if prev and "prev" in prev else {"desired": (prev or j)["desired"] or "running"}
        self._stops[j["id"]] = {"gen": gen, "asked_at": now(), "stage": "asked", "at": None, "kind": kind,
                                "pid": pid, "started": started, "prev": was, "force_now": force}
        return self._stops[j["id"]]

    def _stops_restore(self):
        """After a restart: a job that was asked to stop by the coordinator before is still asked to (its row says
        so), but nobody followed that up: a Stop got no SIGKILL any more, and what the guard had asked for was
        never withdrawn. The requests are opened again, each for the process that was re-adopted."""
        for j in self.db.q("SELECT * FROM jobs WHERE backend='mac' AND exit_after_save=1 AND desired='paused' AND "
                           "state IN ('pausing','paused') AND COALESCE(exited,0)=0"):
            forced = bool(j.get("stop_forced")) and j["state"] == "pausing"
            if forced or self._authority(j)[0] is not None:
                self._stop_open(j, prev={"prev": {"desired": "running" if j["reason"] == "guard" else "paused"}}, force=forced)
                self._stops_restored = True

    def _stop_gone(self, j, r):
        """The process this request was made for is verifiably gone."""
        if r["kind"] == "group":        # every member of the group, not just its leader
            return self._group_state(j["id"]) in (None, "dead")
        # (a job that said it exited while its process stays, a notebook kernel, has not stopped: _lingering)
        if r["kind"] == "pid":
            return (bool(j["exited"]) and not self._lingering(j)) or proc_state(r["pid"], r["started"]) == "dead"
        return (bool(j["exited"]) and not self._lingering(j)) or self._liveness(j) == "dead"

    def _stops_tick(self, act):
        """Follow up every stop request on every sample, also when the trip has ended meanwhile (a job
        that has had its SIGTERM is followed to the end). `act`: the guard is tripped and this sample
        is itself bad; only then does a grace period that has run out lead to a SIGTERM."""
        for jid, r in list(self._stops.items()):
            j = self.job(jid, must=False)
            if j is None or j["state"] == "finished":
                self._stops.pop(jid, None)
                continue
            asked = bool(j["exit_after_save"]) and j["desired"] == "paused" and int(j.get("stop_gen") or 0) == r["gen"]
            same = self._authority(j) == (r["kind"], r["pid"], r["started"])
            if self._stop_gone(j, r):
                self._stops.pop(jid, None)
                if asked and not same and not j["exited"] and self._liveness(j) == "alive":
                    self._stop_open(j, prev=r)      # another process has attached meanwhile: see below
                elif r.get("force_now") and not j["exited"] and j["reason"] == "user" and j["desired"] == "paused":
                    self._land_user_stop(j)         # the user's Stop (or Stop after next save): paused, RAM freed
                elif r["stage"] in ("term", "kill") and not j["exited"]:
                    # it went without a last report: as for any Mac job whose process is gone (check_jobs)
                    ck = j["last_checkpoint_at"]
                    age = "%d min ago" % ((now() - ck) / 60) if ck else "never"
                    owed = j.get("resume_owed") and j["desired"] == "running"
                    who_stopped = "stopped" if r.get("force_now") else "was force-stopped by the guard"
                    self._job_update(j, {"state": "needs_relaunch", "exited": 1, "stop_after_epoch": 0},
                                     "'%s' %s (process gone); last checkpoint %s. %s"
                                     % (j["label"], who_stopped, age, "It is relaunched: Resume was pressed meanwhile." if owed
                                        else "It is relaunched when memory is free: Resume was pressed meanwhile."
                                        if j.get("resume_owed") else "Resume relaunches it."), level="warn")
                    self.release_job_leases(jid, "job stopped")
                    if owed:
                        self.request_resume(jid, actor="Resume was pressed while it was stopping")
                continue
            if not asked:
                # Resume, or the job is no longer asked to save and stop: the request and both its
                # deadlines are void. Nothing more is sent.
                self._stops.pop(jid, None)
                continue
            if not same:
                # Another process attached to the job (or the pid on record changed): the deadlines were
                # the old process's. The job is still asked to stop, so this is a new request, with a
                # full grace period, for the process that is there now.
                self._stop_open(j, prev=r)
                continue
            if r["stage"] == "asked":
                grace = 0 if r.get("force_now") else GUARD_GRACE_S
                if (not act and not r.get("force_now")) or now() - r["asked_at"] < grace:
                    continue                    # give it time to save and exit
                if r["kind"] is None:
                    self._stop_coop(j, r, None)
                    continue
                sent, what = self._signal_job(jid, r, signal.SIGTERM)
                if sent:
                    r.update(stage="term", at=now())
                    tgrace = STOP_TERM_GRACE_S if r.get("force_now") else GUARD_TERM_GRACE_S
                    kernel = (" (it had reported exiting, but its process stayed alive, e.g. a notebook kernel: this ends that "
                              "process, the kernel)" if self._lingering(j) else "")
                    if system.STOPS_AT_ONCE:
                        self.event("Ended %s for '%s'" % (what, j["label"]), level="info" if r.get("force_now") else "warn",
                                   session_id=j["session_id"], tab_id=j["tab_id"], private=bool(j["private"]), job_id=jid)
                    elif r.get("force_now"):
                        self.event("Sent SIGTERM to %s for '%s'; SIGKILL follows in %d s if still running"
                                   % (what, j["label"], tgrace), level="info", session_id=j["session_id"],
                                   tab_id=j["tab_id"], private=bool(j["private"]), job_id=jid)
                    else:
                        self._guard_note(j, "force-stopped '%s' (no response to the save request): sent SIGTERM to %s%s; "
                                            "SIGKILL follows if it is still running in %d s" % (j["label"], what, kernel, tgrace))
                else:
                    self._stop_coop(j, r, "still running %d s after being asked (not force-stopped: %s)" % (grace, what))
            elif r["stage"] == "term":
                tgrace = STOP_TERM_GRACE_S if r.get("force_now") else GUARD_TERM_GRACE_S
                if now() - r["at"] < tgrace:
                    continue
                sent, what = self._signal_job(jid, r, signal.SIGKILL)
                if sent:
                    r.update(stage="kill", at=now())
                    self._guard_note(j, "force-stopped '%s' (no response to the save request): still running %d s "
                                        "after SIGTERM, sent SIGKILL to %s" % (j["label"], tgrace, what))
                else:
                    self._stop_coop(j, r, "it is still running (not force-stopped: %s)" % what)
            elif r["stage"] == "kill" and now() - r["at"] >= GUARD_KILL_WAIT_S:
                self._stop_coop(j, r, "it is still running (not force-stopped: it is still there %d s after SIGKILL)"
                                % GUARD_KILL_WAIT_S)
            elif r["stage"] == "coop" and not r.get("given_up") and self._nobody_there(j) and \
                    now() - r["asked_at"] >= COOP_QUIET_S:
                # Its session was told to stop it and has been quiet for 10 minutes since: the job is
                # "unconfirmed". The guard stops counting it as running (_coop_running), so swap growth
                # can be accepted and the trip can end; it used to stay tripped until the job was cancelled.
                r["given_up"] = True
                self.flag("unconfirmed", "%s|unconfirmed" % jid,
                          "'%s' was asked to stop by the swap/RAM guard, but %s and nothing "
                          "confirmed that it stopped; it may still be running" % (
                              j["label"], "its session has gone quiet" if self.session(j["session_id"], must=False)
                              else "it has no session that could be told"),
                          session_id=j["session_id"], job_id=jid, tab_id=j["tab_id"], cooldown=0)

    def _land_user_stop(self, j):
        """A user-initiated Stop (request_stop, also from "Stop after next save") has ended the job's process:
        it is paused (reason user, exited) with its RAM and leases free, and Resume relaunches it from its last
        save. If Cancel was requested meanwhile, Cancel wins and finishes the job."""
        if j["cancel_requested"]:
            self._job_update(j, {"state": "finished", "end_reason": "cancelled", "exited": 1,
                                 "exit_after_save": 0, "stop_after_epoch": 0, "relaunch_wait": 0, "relaunch_lease": None},
                             "'%s' cancelled" % j["label"], source="user")
            self.release_job_leases(j["id"], "job cancelled")
            return
        self._job_update(j, {"state": "paused", "desired": "paused", "reason": "user", "exited": 1, "paused_at": now(),
                             "exit_after_save": 0, "stop_after_epoch": 0, "relaunch_wait": 0, "relaunch_lease": None},
                         "'%s' stopped (RAM freed); Resume relaunches it from its last save." % j["label"], source="user")
        self.release_job_leases(j["id"], "job stopped")

    def _stop_coop(self, j, r, why):
        """Nothing (more) can be sent for this request: stop waiting on signals. Said once;
        the record stays (stage coop) so it is not said again. why=None: the job's process is neither of
        the two kinds that may be signalled, so its session is asked to stop it."""
        r["stage"] = "coop"
        if r.get("force_now"):
            self._unfreeze_job(j["id"])         # (frozen, it could never do what its session asks of it)
        if self._target == j["id"]:
            self._target = None
        if r.get("force_now"):
            msg = ("Could not stop '%s' (%s); asked its session to stop it" % (j["label"], why or COOP_ONLY))
            self.event(msg, level="warn", session_id=j["session_id"], tab_id=j["tab_id"],
                       private=bool(j["private"]), job_id=j["id"])
            if why is None:
                self.outbox(j["session_id"], "command", {
                    "kind": "stop_job", "job_id": j["id"], "label": j["label"], "reason": "user", "stop_gen": r["gen"],
                    "text": "The user asked to stop '%s' and free its RAM, but the coordinator cannot signal it (%s). "
                            "Please stop it yourself and report POST /jobs/%s/state {\"state\": \"paused\", \"exited\": true}."
                            % (j["label"], COOP_ONLY, j["id"]), "at": now()})
            return
        if why is not None:
            self._guard_note(j, "could not stop '%s': %s" % (j["label"], why))
            return
        msg = "can't force-stop '%s': %s; ask its session to stop it" % (j["label"], COOP_ONLY)
        self._guard_note(j, msg)
        self.outbox(j["session_id"], "command", {
            "kind": "stop_job", "job_id": j["id"], "label": j["label"], "reason": "guard", "stop_gen": r["gen"],
            "text": "The swap/RAM guard asked '%s' to save and stop %d s ago and it is still running. The coordinator "
                    "cannot force-stop it (%s). Please stop it yourself." % (j["label"], GUARD_GRACE_S, COOP_ONLY),
            "at": now()})

    def _stop_tell(self, j, r, unconfirmed=False):
        """The job the guard just asked has no process on record: there is nothing to wait for and
        nothing that could be signalled, so its session is told to stop it at once (not 45 s later).
        Said once; the record stays (stage coop) until the job has stopped, is resumed or the trip
        ends. unconfirmed: the job had never reported, so request_pause marked it paused by itself;
        it still counts as running until the job or its session says otherwise (_coop_running)."""
        r.update(stage="coop", told=True, unconfirmed=bool(unconfirmed))
        r["cmd"] = self.outbox(j["session_id"], "command", {
            "kind": "stop_job", "job_id": j["id"], "label": j["label"], "reason": "guard", "stop_gen": r["gen"],
            "text": "The swap/RAM guard needs the memory '%s' holds. The coordinator has no process on record for it "
                    "and cannot stop it. Please stop it now (save first if you can) and report "
                    "POST /jobs/%s/state {\"state\": \"paused\"}." % (j["label"], j["id"]),
            "at": now()})

    def _stops_revoke(self):
        """The trip is over. A request whose job has not had a SIGTERM yet is withdrawn, consistently:
        exit_after_save is cleared and, if the guard was all that held the job, it is set back to
        running. (A job that has had its SIGTERM is followed to the end by _stops_tick.)"""
        for jid, r in list(self._stops.items()):
            if r["stage"] in ("term", "kill") or r.get("force_now"):    # (the user's Stop is not the guard's to withdraw)
                continue
            self._stops.pop(jid, None)
            j = self.job(jid, must=False)
            if j is None or j["state"] == "finished" or j["exited"] or not j["exit_after_save"] or \
                    int(j.get("stop_gen") or 0) != r["gen"] or self._gone(j):
                continue
            if r.get("told") and (self._delivered(r.get("cmd")) or (j["state"] == "paused" and j.get("reported"))):
                # Its session has been told to stop it (or has said that it did): it may be gone, and
                # nothing can tell. It is not set running again from here; Resume does that. (A command
                # no heartbeat has fetched yet is withdrawn instead, see below and _superseded.)
                self._guard_note(j, "has enough memory again; '%s' stays paused (its session was told to stop it): "
                                    "Resume starts it again" % j["label"], level="info")
                continue
            if r["prev"]["desired"] != "paused" and j["reason"] == "guard":
                self._guard_note(j, "no longer needs '%s' to stop (memory recovered before it had stopped): "
                                    "it carries on" % j["label"], level="info")
                self.request_resume(jid, actor="memory recovered")
            else:
                self._job_update(j, {"exit_after_save": 0})
                self._guard_note(j, "no longer needs '%s' to exit (memory recovered); it stays paused (%s)"
                                 % (j["label"], self.reason_words(j["reason"])), level="info")

    def _delivered(self, outbox_id):
        o = self.db.one("SELECT delivered_at FROM outbox WHERE id=?", (outbox_id,)) if outbox_id else None
        return bool(o and o["delivered_at"])

    def _signal_job(self, jid, r, sig):
        """THE one place where the coordinator sends a signal. `r` is the stop request (see _stop_open).
        Everything is read and checked again right before the signal, and nothing is sent unless
        - the job is still asked to save and stop, by this very request (same generation),
        - the coordinator has authority over its process (_authority): a process group it started
          itself for the job, or the pid client.py reported about itself,
        - and that is exactly the process the request was made for (same pid, same creation time).
        A group the coordinator started gets the signal as a group; client.py's own pid gets it alone,
        never its group. Never signalled: pid <= 1, the coordinator, its parent, its own process group.
        Returns (sent, who was signalled / why not)."""
        j = self.job(jid, must=False)
        if j is None or j["backend"] != "mac" or j["state"] == "finished":
            return False, "it has stopped"
        if not (j["exit_after_save"] and j["desired"] == "paused") or int(j.get("stop_gen") or 0) != r["gen"]:
            return False, "it is no longer asked to stop"
        kind, pid, started = self._authority(j)
        if kind is None:
            return False, COOP_ONLY
        if (kind, pid, started) != (r["kind"], r["pid"], r["started"]):
            return False, "another process has taken the job over"
        if pid <= 1 or pid in (os.getpid(), os.getppid(), os.getpgrp()):
            return False, "that is the coordinator itself, its parent or its own process group"
        if started is None:
            return False, "no start time was recorded for its process, so it cannot be verified"
        self._throttle_release(jid)         # (a process stopped for the fan limit would not act on the signal)
        was_frozen = jid in self._frozen
        try:
            if kind == "group":
                g = self.groups.get(jid)
                if g is None or g["pgid"] != pid or (g["child"] is not None and g["child"].returncode is not None):
                    return False, "its process group is no longer tracked"
                # the leader is still alive (or our own unreaped child), or it has gone on our SIGTERM and others stay
                if proc_state(pid, started) == "alive" or self._known_members(g) or (
                        g["child"] is not None and psutil.Process(pid).status() == psutil.STATUS_ZOMBIE):
                    left = group_members(pid)
                    if left is None and system.NO_ACCESS:
                        return False, system.NO_ACCESS
                    if left and os.getpid() not in left:
                        if sig == signal.SIGTERM:
                            g["known"] = [(m, proc_started(m)) for m in left]
                        os.killpg(pid, sig)
                        if was_frozen and sig == signal.SIGTERM:
                            self._unfreeze_job(jid)     # SIGTERM then SIGCONT so the process runs its TERM handler
                        return True, "its process group"
                    return False, "its process group has no process left"
                return False, "pid %d is not the process the coordinator started" % pid
            if j["exited"] and not self._lingering(j):
                return False, "it has stopped"
            current = proc_started(pid)
            if current is None or abs(current - started) > PID_START_TOLERANCE_S:
                return False, "pid %d now belongs to another process" % pid
            if system.refuse("save"):
                return False, system.refuse("save")
            os.kill(pid, sig)                       # only that process, never its group
            if was_frozen and sig == signal.SIGTERM:
                self._unfreeze_job(jid)             # SIGTERM then SIGCONT so the process runs its TERM handler
            return True, "its process"
        except (OSError, psutil.Error) as e:
            return False, "the signal failed: %s" % e
