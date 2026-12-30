"""Jobs: creation, liveness, signal authority, pause / stop / resume requests, cancel, the job checks."""
import hashlib
import secrets

from .. import run_endings
from ..process_id import is_gone as waiter_gone, known as waiter_known
from .. import system
from ..system import os
from .config import (CONFIRM_STOPPED, DETACHED_REASON, ENDED_AWAY, ENDED_UNSEEN, ENDINGS_DIR, LINGER_FLAG_S, LOG, MAX_CWD, PAUSE_REASONS,
    PAUSING_FREEZE_S, PID_START_TOLERANCE_S, SANDBOX_END_S, SILENT_S, ON_MAC, ALLOW_RELAUNCH, RELAUNCH_OFF)
from .procs import (group_members, job_descendants, now, proc_started, proc_state)
from .validate import (ApiError, fnum, new_id, src, text)


class JobsMixin(object):
    """Jobs: creation, liveness, signal authority, pause / stop / resume requests, cancel, the job checks."""

    # ------------------------------------------------------------------ jobs
    def create_job(self, b):
        sid = b.get("session_id")
        if sid:
            self.session(sid)
        backend = b.get("backend") or "mac"
        if backend not in ("mac", "colab", "kaggle"):
            raise ApiError(400, "backend must be mac, colab or kaggle")
        waiter = waiter_known(b.get("waiter")) if backend == "mac" else (None, None)
        if waiter[0] and not b.get("pid"):
            # `loadcap run` got no answer and asks again: one command is one job
            j = self.db.one("SELECT * FROM jobs WHERE session_id IS ? AND waiter_pid=? AND waiter_birth=? AND pid IS NULL AND "
                            "(state='running' OR state='finished' AND cancel_requested=1) AND label=? ORDER BY created_at DESC",
                            (sid, waiter[0], waiter[1], text(b.get("label") or "", 200)))
            if j and j["state"] == "finished":      # (cancelled before it could hear of its job: it must not start)
                return {"job_id": j["id"], "state": "finished"}
            if j:
                learned = self.learn_start(j["id"], b)
                return dict({"job_id": j["id"], "state": "running"}, **({"learned": learned} if learned else {}))
        jid = new_id("j")
        pid = int(b["pid"]) if fnum(b.get("pid")) else None
        started = proc_started(pid) if pid else None
        # "self_pid": true = client.py (or `loadcap run`) reporting its own process (see _authority).
        # "self_pgid": true = the process called setsid() and owns its own isolated process group.
        is_self = bool(pid) and b.get("self_pid") is True and backend == "mac"
        is_pgid = False
        if is_self and b.get("self_pgid") is True and started is not None:
            try:
                is_pgid = (os.getpgid(pid) == pid and pid != os.getpgrp() and pid not in (os.getpid(), os.getppid()))
            except OSError:
                is_pgid = False
        token = th = None
        if backend != "mac":
            token = secrets.token_urlsafe(24)
            th = hashlib.sha256(token.encode()).hexdigest()
        self.db.insert("jobs", {
            "id": jid, "session_id": sid, "tab_id": b.get("tab_id"), "backend": backend,
            "label": text(b.get("label") or jid, 200), "state": "running", "desired": "running",
            "needs_mac": bool(b.get("needs_mac")) if backend != "mac" else True,
            "resume_cmd": b.get("resume_cmd"), "checkpoint_dir": b.get("checkpoint_dir"), "cwd": self.clean_cwd(b.get("cwd")),
            "pid": pid, "pid_started": started, "pid_self": is_self and not is_pgid,
            "launch_pgid": pid if is_pgid else None, "launch_started": started if is_pgid else None,
            "job_token": token, "token_hash": th, "waiter_pid": waiter[0], "waiter_birth": waiter[1],
            "total_steps": int(fnum(b.get("total_steps"))) if fnum(b.get("total_steps")) else None,
            "step": 0, "compute_s": 0, "created_at": now(), "updated_at": now(), "running_since": now(),
            "last_progress_at": now(), "source": src(b.get("source")), "private": bool(b.get("private"))})
        if token:
            self.relay_dirty.add(jid)
        if is_pgid:
            self.groups[jid] = {"pgid": pid, "started": started, "child": None, "adopted": True}
        elif is_self and started is not None:
            self._self_pids[jid] = (pid, started)
            self._attached(jid, pid, started)
        self.event("Job '%s' started on %s" % (text(b.get("label") or jid, 200), backend), session_id=sid, tab_id=b.get("tab_id"),
                   private=bool(b.get("private")), job_id=jid)
        out = {"job_id": jid, "state": "running"}
        learned = self.learn_start(jid, b)
        if learned:
            out["learned"] = learned
        if token:
            out["job_token"] = token
        return out

    @staticmethod
    def clean_cwd(v):
        """A job's launch directory as it is recorded: an absolute path, or nothing."""
        return v if isinstance(v, str) and 0 < len(v) <= MAX_CWD and os.path.isabs(v) else None

    def control(self, j):
        # expected_step: the last step the coordinator knows of. A process that starts and finds no
        # checkpoint although this is above 0 reports resumed_from_step 0 and waits (progress holds the
        # job) until the user's Resume sets fresh_start. One that resumes from a checkpoint far behind it
        # is held the same way until Resume sets accept_older (_check_resume).
        # throttle: how far the fan limit slows the job right now (0-5): client.py leaves the time it spent
        # slowed out of its step timing.
        return {"job_id": j["id"], "state": j["state"], "desired": j["desired"] or "running",
                "reason": j["reason"], "exit_after_save": bool(j["exit_after_save"]),
                "stop_after_epoch": bool(j["stop_after_epoch"]), "stop_after_save": bool(j["stop_after_epoch"]),
                "cancel": bool(j["cancel_requested"]),
                "expected_step": int(j["step"] or 0), "fresh_start": bool(j.get("fresh_start")),
                "accept_older": bool(j.get("accept_older")), "throttle": self.throttle_of(j["id"]),
                "min_restore_step": self.min_restore_step(j)}

    def _job_update(self, j, fields, note=None, level="info", source="agent", private=False):
        fields["updated_at"] = now()
        # (for the dashboard: when it finished, and since when its relaunch has been waiting for admission)
        if fields.get("state") == "finished" and j["state"] != "finished":
            fields.setdefault("ended_at", now())
            self.learn_end(j["id"], fields.get("end_reason"))
            if fields.get("end_reason") == "cancelled" and j.get("reason") in PAUSE_REASONS:
                fields.setdefault("reason", None)       # (that was why it was paused, not how it ended)
            if j["backend"] != "mac":
                # what the relay still holds for it (reports it accepted before the end) is collected and applied
                # until a drain finds its lists empty (app.cloud_jobs_live, final_drained)
                fields["final_drain"] = 1
        elif fields.get("state", "finished") != "finished" and j["state"] == "finished":
            fields["ended_at"] = None
        if "relaunch_wait" in fields:
            if not fields["relaunch_wait"]:
                fields["waiting_since"] = None
            elif not j.get("relaunch_wait") or not j.get("waiting_since"):
                fields["waiting_since"] = now()
        self.db.update("jobs", "id", j["id"], fields)
        nj = self.job(j["id"])
        if nj["backend"] != "mac":
            self.relay_dirty.add(nj["id"])
        if ("state" in fields and fields["state"] != j["state"]) or \
           ("desired" in fields and fields["desired"] != j["desired"]):
            self.outbox(nj["session_id"], "job_change", {
                "job_id": nj["id"], "label": nj["label"], "backend": nj["backend"], "state": nj["state"],
                "desired": nj["desired"], "reason": nj["reason"], "at": now()})
        if note:
            # (a line about a pause for the fan limit says so: it stays on the Mac, like everything about the limit)
            self.event(note, level=level, source=source, session_id=nj["session_id"], tab_id=nj["tab_id"],
                       private=bool(nj["private"]) or bool(private) or "heat" in (j.get("reason"), nj.get("reason")),
                       job_id=nj["id"])
        if nj["id"] in self._throttled and not self._throttle_ok(nj):
            self._throttle_release(nj["id"])    # paused, cancelled, stopped, finished: never left slowed or stopped
        if nj["id"] in self._frozen and (nj["state"] == "finished" or nj["exited"]):
            # it ended while it was frozen (killed from outside): what is left of its group is continued, and the
            # watchdog no longer waits for a process that is gone (it could not be armed for any other job then)
            self._unfreeze_job(nj["id"])
        self.changed()
        return nj

    def _liveness(self, j):
        """"alive" / "dead" / "unknown" for the process on record for a Mac job (see proc_state), or
        None when there is none. The same pid with another creation time is another process: the
        job's own is gone and the pid was given out again."""
        if j["backend"] != "mac" or not j["pid"]:
            return None
        return proc_state(j["pid"], j.get("pid_started"))

    def _alive(self, j):
        """True / False for a Mac job's process. None: no pid on record, or the process could not be
        inspected. Unknown is not dead: nothing marks a job as stopped or releases its lease on None."""
        return {"alive": True, "dead": False}.get(self._liveness(j))

    def _adopt_running_jobs(self):
        """Re-adopt live coordinator-launched process groups and client.py self-reported PIDs from state.db
        after a coordinator restart (verified by creation time so reused PIDs are never adopted)."""
        my_pg = os.getpgrp()
        for j in self.db.q("SELECT id, pid, pid_started, pid_self, launch_pgid, launch_started FROM jobs "
                           "WHERE backend='mac' AND state IN ('running','pausing','resuming','paused') AND COALESCE(exited,0)=0"):
            jid = j["id"]
            lpg, lst = j.get("launch_pgid"), j.get("launch_started")
            if lpg and lst is not None and int(lpg) > 1 and int(lpg) != my_pg:
                lpg = int(lpg)
                st = proc_state(lpg, lst)
                left = group_members(lpg)
                if st == "alive" and left and os.getpid() not in left:
                    self.groups[jid] = {"pgid": lpg, "started": lst, "child": None, "adopted": True}
                    LOG.info("adopted live process group %d for job %s", lpg, jid)
                    continue
            pid, pst = j.get("pid"), j.get("pid_started")
            if j.get("pid_self") and pid and pst is not None and proc_state(pid, pst) == "alive":
                self._self_pids[jid] = (int(pid), pst)
                LOG.info("adopted live client.py pid %d for job %s", int(pid), jid)
        for j in self.db.q("SELECT * FROM jobs WHERE waiter_pid IS NOT NULL AND state != 'finished' AND COALESCE(exited,0)=0"):
            if self._liveness(j) == "dead" or (not j["pid"] and waiter_gone(j["waiter_pid"], j["waiter_birth"])):
                self._ended_away.add(j["id"])
        self._stops_restore()

    def _group_state(self, jid):
        """The process group this coordinator started (or adopted via setsid/restart) for the job:
        "alive" while any member still runs, "unknown" if the process table cannot be read, "dead" when
        no member is left, None if there is no such group."""
        g = self.groups.get(jid)
        if g is None:
            return None
        left = group_members(g["pgid"])
        if left is None:
            return "unknown"
        # (poll() only once no member is left: it reaps the leader, and the leader's pid is the group id, so
        # reaping it while a worker still runs would let the id be reused and lose the right to signal the group)
        if left or (g["child"] is not None and g["child"].poll() is None):
            return "alive"
        self.groups.pop(jid, None)
        self.children.pop(g["pgid"], None)
        self.db.x("UPDATE jobs SET launch_pgid=NULL, launch_started=NULL WHERE id=? AND launch_pgid=?", (jid, g["pgid"]))
        return "dead"

    def _gone(self, j):
        """The job's process is verifiably gone. For a group the coordinator started: no member is left
        (not just its leader). Otherwise: the job said it exited, or its process is dead. Unknown is
        not gone."""
        gs = self._group_state(j["id"])
        if gs is not None:
            return gs == "dead"
        return (bool(j["exited"]) and not self._lingering(j)) or self._liveness(j) == "dead"

    def _lingering(self, j):
        """The job said that it exited (its training loop has stopped) while its process, the one on record
        by pid and start time, was still there: in a notebook the kernel is that process, and it keeps the
        model in memory after the cell has ended. Until that process has gone (check_jobs) the job's lease
        stays, a stop request for it is not complete, and a Resume waits."""
        return bool(j.get("linger_since")) and j["backend"] == "mac" and bool(j["pid"]) and self._liveness(j) != "dead"

    def _linger_fields(self, j, b, f):
        """Fields for a report that says the job exited (`exited`): is its process verifiably gone? Looked at
        when the coordinator can tell: the pid on record is client.py's own ("self_pid"), or the report says
        itself that the process stays ("process_alive": true, a notebook kernel). A pid registered by hand
        may be anything (a shell that runs on): an exit report about it is taken as it is."""
        if j["backend"] != "mac" or not b.get("exited"):
            return {}
        pid, started = f.get("pid", j["pid"]), f.get("pid_started", j.get("pid_started"))
        own = f.get("pid_self", j.get("pid_self"))
        if not pid or started is None or not (own or b.get("process_alive") is True):
            return {}
        if proc_state(pid, started) == "dead":
            return {"linger_since": None}
        return {"linger_since": j.get("linger_since") or now()}

    def _linger_flag(self, j):
        self.flag("lingering", "%s|lingering" % j["id"],
                  "'%s': the job's process is still alive after it reported exiting, e.g. a notebook kernel; its memory "
                  "stays reserved, and a Resume waits, until that process ends" % j["label"],
                  session_id=j["session_id"], job_id=j["id"], tab_id=j["tab_id"], cooldown=0)

    def _linger_tick(self):
        """check_jobs: a job whose process stayed after it said it exited. Gone now: the lease goes and the
        flag is resolved. Still there LINGER_FLAG_S later: flagged (at once when the job said so itself)."""
        for j in self.db.q("SELECT * FROM jobs WHERE linger_since IS NOT NULL"):
            if j["backend"] == "mac" and j["pid"] and self._liveness(j) != "dead":
                if now() - (j["linger_since"] or 0) >= LINGER_FLAG_S:
                    self._linger_flag(j)
                continue
            self.db.update("jobs", "id", j["id"], {"linger_since": None})
            self.resolve_flags(job_id=j["id"], rule="lingering")
            if j["exited"] or j["state"] in ("finished", "needs_relaunch"):
                self.release_job_leases(j["id"], "job stopped")
            self.changed()

    def _proc_stopped(self, j):
        """The job's process is verifiably gone and no group the coordinator started for it still runs (a
        wrapper that started its worker in its group and exited: the worker holds the job's memory)."""
        return self._alive(j) is False and self._group_state(j["id"]) not in ("alive", "unknown")

    def _pid_fields(self, j, b):
        """Fields that record the pid in report `b` as the job's process, with that process's creation
        time. The time is read when the pid is first recorded for the job: a new pid, a process
        attaching to a job whose process had stopped, or a row from before the column existed. Later
        reports with the same pid leave it alone, unless the report is client.py's own ("self_pid": true):
        that process is the one reporting, so its creation time is read every time and remembered in
        this coordinator's memory (see _authority)."""
        pid = int(fnum(b.get("pid"), 0) or 0) or None
        is_self = bool(pid) and b.get("self_pid") is True and j["backend"] == "mac"
        is_pgid = over = False
        if is_self and b.get("self_pgid") is True:
            try:
                is_pgid = (os.getpgid(pid) == pid and pid != os.getpgrp() and pid not in (os.getpid(), os.getppid()))
            except ProcessLookupError:
                over = True         # a command of `loadcap run` that has ended already: no process that reports by itself (plain_run)
            except OSError:
                pass
        f = {"pid": pid, "pid_self": is_self and not is_pgid and not over}
        if pid is None:
            f["pid_started"] = None
        elif is_self or pid != j["pid"] or j.get("pid_started") is None or j["exited"]:
            f["pid_started"] = proc_started(pid)
        started = f.get("pid_started", j.get("pid_started"))
        if is_pgid and started is not None:
            f["launch_pgid"] = pid
            f["launch_started"] = started
            self.groups[j["id"]] = {"pgid": pid, "started": started, "child": None, "adopted": True}
            self._self_pids.pop(j["id"], None)
        elif is_self and started is not None:
            new = self._self_pids.get(j["id"]) != (pid, started)
            self._self_pids[j["id"]] = (pid, started)
            if new:
                self._attached(j["id"], pid, started)
        else:
            self._self_pids.pop(j["id"], None)
        if j.get("resume_owed") and j["desired"] == "running" and (pid != j["pid"] or started != j.get("pid_started")):
            f["resume_owed"] = 0        # another process: the relaunch owed to the one that got the SIGTERM is void
        return f

    def _attached(self, jid, pid, started):
        """client.py's own process (pid, creation time) reports for job `jid`: from now on that process is
        this job's and nobody else's. A notebook kernel that calls client.init() again for another job keeps
        its pid, and the first job's poller is gone: every other job that still holds that identity (it
        reported the same process as its own, has it on record, or was launched as the group the process
        is in) is detached, so that a guard stop or the fan limit can never reach this job's process
        through the other job's record."""
        try:
            pg = os.getpgid(pid)
        except OSError:
            pg = None
        same = lambda p, s: p == pid and s is not None and abs(s - started) <= PID_START_TOLERANCE_S  # noqa
        others = {o for o, me in self._self_pids.items() if o != jid and same(me[0], me[1])}
        others.update(o for o, g in self.groups.items() if o != jid and pg is not None and g["pgid"] == pg)
        others.update(r["id"] for r in self.db.q("SELECT id, pid_started FROM jobs WHERE id != ? AND backend='mac' AND pid=?",
                                                 (jid, pid)) if same(pid, r["pid_started"]))
        for other in sorted(others):
            self._detach(other, jid, pid)

    def _detach(self, other, jid, pid):
        """Job `other` no longer has the process that now runs job `jid`: its signal and throttle
        authority go, what the fan limit did to the process under its record is undone, a stop request
        bound to the process through it is void, and the job is marked as what it is: stopped (its leases
        released), to be relaunched by Resume. A finished job only loses the authority."""
        self._self_pids.pop(other, None)
        g = self.groups.get(other)
        if g is not None:
            g["revoked"] = True         # (still tracked until its last member is gone, see _group_state)
        self._throttle_release(other)
        self._stops.pop(other, None)
        if self._target == other:
            self._target = None         # the guard asks again, this time the job the process belongs to
        j, by = self.job(other, must=False), self.job(jid, must=False)
        if j is None or j["state"] == "finished" or self.runs_directly(j):
            return
        f = {"pid": None, "pid_started": None, "pid_self": 0, "exited": 1, "relaunch_wait": 0, "relaunch_lease": None, "linger_since": None,
             "resume_owed": 0, "exit_after_save": 0}
        if j["desired"] == "paused" and j["reason"] == "user":
            # held by the user: it stays held (and is not relaunched by anything but the user's Resume)
            f.update(state="paused", paused_at=j["paused_at"] if j["state"] == "paused" else now())
        else:
            # running, or paused by the coordinator (sleep, guard, fan limit), which would resume it by itself
            # later: nothing starts it again but Resume
            f.update(state="needs_relaunch", desired="running", reason=DETACHED_REASON)
        self._relaunch_why.pop(other, None)
        self._job_update(j, f, "'%s' detached: the process that ran it (pid %d) now reports as '%s'. Nothing is signalled or "
                               "slowed for '%s' through that process any more; Resume relaunches it"
                         % (j["label"], pid, (by or {}).get("label") or jid, j["label"]), level="warn",
                         private=bool((by or {}).get("private")) or self._private_owner(job_id=jid))
        self.release_job_leases(other, "job stopped")

    @staticmethod
    def _known_members(g):
        """Is a process that was in the group when it was frozen or got its SIGTERM (_freeze_job and _signal_job note
        them) still in it, by pid and creation time? Then the group has had members ever since, and its id cannot have
        gone to another one: it is still the job's group, also when its leader has gone."""
        for pid, started in g.get("known", ()):
            try:
                if started is not None and os.getpgid(pid) == g["pgid"] and proc_state(pid, started) == "alive":
                    return True
            except OSError:
                continue
        return False

    def _authority(self, j):
        """What the coordinator may signal for this job, as (kind, pid, start time). There are exactly
        two cases. ("group", pgid, leader's start time): a process group a coordinator created for the
        job in launch_mac_job, tracked since then or re-adopted on start (_adopt_running_jobs); once it was frozen
        or had a SIGTERM also without its leader, while a member from that moment is left (_known_members). ("pid",
        pid, start time): a process that client.py reported as its own ("self_pid": true), and that is
        still the pid and creation time on record for the job. Anything else (a pid registered by hand
        or reported by a session, a process on record whose creation time no longer matches) is
        (None, 0, None): cooperative only, never signalled."""
        me = self._self_pids.get(j["id"])
        if not (me and j["pid"] and j.get("pid_self") and me == (int(j["pid"]), j.get("pid_started"))):
            me = None
        g = self.groups.get(j["id"])
        if g is not None and (g["child"] is None or g["child"].returncode is None) and not g.get("revoked"):
            try:
                moved = me is not None and os.getpgid(me[0]) != g["pgid"]
            except OSError:
                moved = False
            if not moved:       # (client.py started somewhere else has taken the job over: then only that process)
                if g["child"] is not None or proc_state(g["pgid"], g["started"]) == "alive" or self._known_members(g):
                    return ("group", g["pgid"], g["started"])
        return ("pid", me[0], me[1]) if me else (None, 0, None)

    @staticmethod
    def reporterless(j):
        """No client.py process (no pid) and nothing has ever reported progress/state for it: the
        coordinator can't wait for a confirmation, so pause/resume take effect immediately and the
        owning session is told via its heartbeat (job_changes)."""
        return not j["pid"] and not j.get("reported")

    def _refuse_over(self, j):
        """A finished job takes no more requests, and one that runs outside the queue is not ours to pause or end."""
        if self.runs_directly(j):
            raise ApiError(409, "'%s' runs directly, outside the queue: loadcap can't stop it. End it where it was started" % j["label"])
        if j["state"] == "finished":
            raise ApiError(409, "job already finished")

    def refuse_pause(self, jobs):
        """Windows: a command that was started as administrator is out of the coordinator's reach. Asking to pause one is
        an error, before anything is changed, for all of `jobs` or none."""
        for j in jobs if system.NO_ACCESS else ():
            kind, pid, _started = self._authority(j)
            if kind == "group" and j["state"] in ("running", "resuming", "pausing") and group_members(pid) is None:
                raise ApiError(409, "'%s' cannot be paused: %s" % (j["label"], system.NO_ACCESS))

    def request_pause(self, jid, reason="user", exit_after_save=False):
        j = self.job(jid)
        reason = reason if reason in PAUSE_REASONS else "user"
        if reason == "user" and not exit_after_save:
            self.refuse_pause([j])
        src_ = "user" if reason == "user" else "agent"
        self._refuse_over(j)
        self.pending_kaggle.discard(jid)       # a queued Kaggle re-push must not start it again
        if j.get("resume_owed") and (reason == "user" or j["desired"] != "paused"):
            # the user wants it stopped after all; or a relaunch owed after a SIGTERM (desired was
            # running) is overtaken by a new pause. A Resume kept during a guard trip (desired is
            # paused) stays through the guard's own requests.
            self.db.update("jobs", "id", jid, {"resume_owed": 0})
        if reason == "user" and j["state"] != "needs_relaunch" and not j["exited"] and self._nobody_there(j) and \
                (j["state"] != "paused" or (self._stops.get(jid) or {}).get("unconfirmed")):
            # No process on record and a session that has gone quiet or ended: nothing would ever confirm
            # this Pause (it used to hang in 'pausing', and a job the guard had asked kept the guard
            # tripped). It completes at once; the job is taken to be stopped, as check_silent does. If it
            # reports after all, it is asked to pause properly (_heard, progress).
            j = self._job_update(j, {"state": "paused", "desired": "paused", "reason": "user", "paused_at": now(),
                                     "exited": 1, "presumed_gone": 1, "relaunch_wait": 0, "relaunch_lease": None},
                                 "'%s' marked paused (requested by you); it has no process on record and its session has "
                                 "gone quiet, so it is taken to be stopped" % j["label"], source=src_)
            self._relaunch_why.pop(jid, None)
            self.release_job_leases(jid, "job stopped")
            return self.control(j)
        if j["state"] in ("paused", "needs_relaunch", "pausing"):
            f = {}
            if reason == "user" and j["reason"] != "user":
                f["reason"] = "user"   # a user pause overrides sleep/guard: won't auto-resume
            if reason == "user" and j["desired"] != "paused":
                # e.g. a Colab job waiting to be relaunched, or a cloud job that paused itself for
                # sleep: without this it starts again as soon as it reports in
                f["desired"] = "paused"
            if exit_after_save and not j["exit_after_save"]:
                f["exit_after_save"] = 1
            if f:
                j = self._job_update(j, f, "Job '%s' now held paused by %s" % (j["label"], reason), source=src_)
            return self.control(j)
        if self.reporterless(j):
            j = self._job_update(j, {"state": "paused", "desired": "paused", "reason": reason, "paused_at": now(),
                                     "exit_after_save": 1 if exit_after_save else 0},
                                 "'%s' marked paused (%s); its session was told to stop it" % (j["label"], self.reason_words(reason)),
                                 source=src_)
            return self.control(j)
        if self._proc_stopped(j) or (j["exited"] and not self._lingering(j)) or j["released"]:
            # nothing is running that could confirm (process gone, or a cloud runtime that was released
            # and is only now being relaunched)
            j = self._job_update(j, {"state": "paused", "desired": "paused", "reason": reason,
                                     "exited": 1, "paused_at": now(), "relaunch_wait": 0, "relaunch_lease": None},
                                 "Job '%s' marked paused (%s); its process had already stopped" % (j["label"], reason),
                                 source=src_)
            self._relaunch_why.pop(jid, None)
            self.release_job_leases(jid, "job stopped")
            return self.control(j)
        # Coordinator-owned non-client.py process groups (e.g. a shell script or a `loadcap run` command): freeze in place
        # with SIGSTOP on Pause so CPU drops to 0 immediately with 0 work lost (RAM stays held; Resume
        # continues instantly with SIGCONT; Stop or memory guard escalates to SIGTERM + SIGCONT). Before sleep too: such a
        # command never confirms a pause, and would run on while the machine waits for it.
        kind, pid, started = self._authority(j)
        if not exit_after_save and reason in ("user", "heat", "sleep") and kind == "group" and not j.get("pid_self"):
            # (one that somebody else has stopped is left to them; once they continue it, _refreeze holds it)
            if self._freeze_job(j, kind, pid, started) or self._stopped_by_other(kind, pid):
                j = self._job_update(j, {"state": "paused", "desired": "paused", "reason": reason,
                                         "paused_at": now(), "exit_after_save": 0},
                                     "Paused '%s' (%s; frozen in place — 0 work lost, Resume continues instantly)"
                                     % (j["label"], self.reason_words(reason)), source=src_)
                return self.control(j)
        j = self._job_update(j, {"state": "pausing", "desired": "paused", "reason": reason,
                                 "exit_after_save": 1 if exit_after_save else 0},
                             "Pausing '%s' (%s)%s" % (j["label"], self.reason_words(reason),
                                                     ", will save and stop" if exit_after_save else ""),
                             source=src_)
        return self.control(j)

    def request_stop(self, jid, reason="user"):
        """Stop a Mac job cleanly and release its RAM (SIGTERM, then SIGCONT if frozen; SIGKILL after
        STOP_TERM_GRACE_S if it doesn't exit). Distinct from Pause, which freezes non-client.py jobs in place."""
        j = self.job(jid)
        self._refuse_over(j)
        if j["backend"] != "mac":
            return self.request_pause(jid, reason=reason, exit_after_save=True)
        if (j["exited"] and not self._lingering(j)) or j["state"] == "needs_relaunch":
            return self.request_pause(jid, reason=reason)
        if not j["pid"] and not j.get("reported") and not j.get("relaunch_wait") and self._lease_queued(j):
            # its command has not started (a `loadcap run` that waits): it gives up its place, and never starts
            self._land_user_stop(j)
            return self.control(self.job(jid))
        prev = dict(j)
        j = self._job_update(j, {"state": "pausing", "desired": "paused", "reason": reason,
                                 "exit_after_save": 1},
                             "Stopping '%s' (%s; releasing RAM)" % (j["label"], self.reason_words(reason)),
                             source="user" if reason == "user" else "agent")
        self._stop_open(j, prev=prev, force=True)
        self._stops_tick(False)
        return self.control(self.job(jid))

    @staticmethod
    def reason_words(r):
        return {"user": "requested by you", "sleep": "%s going to sleep" % ("Mac" if ON_MAC else "machine"), "guard": "swap/RAM guard",
                "quota": "out of quota", "heat": "fans over your limit"}.get(r, r or "")

    def request_resume(self, jid, actor="user"):
        j = self.job(jid)
        src_ = "user" if actor == "user" else "agent"
        self._refuse_over(j)
        why = "" if actor == "user" else " (%s)" % actor
        r = self._stops.get(jid)
        if r is not None and self.guard["status"] == "tripped" and not j["exited"] and j["exit_after_save"] and \
                j["desired"] == "paused":
            # The guard asked this job to stop and memory is still short: the Resume does not cancel
            # that (it used to, and the job then ran on through the rest of the trip, never asked again).
            # It is kept and carried out when the trip is over (_owed_resumes). The job stays the
            # guard's target, with its deadlines.
            if not j.get("resume_owed"):
                j = self._job_update(j, {"resume_owed": 1},
                                     "Resume of '%s' noted%s: the swap/RAM guard still needs it stopped; it will resume "
                                     "when memory is free" % (j["label"], why), source=src_)
            self._owed = True
            return self.control(j)
        if j["state"] in ("running", "resuming"):
            return self.control(j)
        base = {"desired": "running", "exit_after_save": 0}
        if j.get("fresh_pending"):
            # held because its relaunch found no checkpoint (progress): this Resume is the user's word
            # that it may start from step 0. fresh_start goes out with the control doc.
            base.update(fresh_pending=0, fresh_start=1)
        if j.get("older_pending"):
            # held because its relaunch resumed from a checkpoint far behind the last known step: this
            # Resume is the user's word that it may go on from there. accept_older goes out with the
            # control doc, and only now does the older step replace the last known one.
            base.update(older_pending=0, accept_older=1)
            if j.get("older_step") is not None:
                base["step"] = int(j["older_step"])
        if r is not None and r["stage"] in ("term", "kill") and not j["exited"]:
            # The process has already had its SIGTERM and client.py will save and exit on it whatever is
            # asked now. The Resume is not lost: when that process is gone the job is relaunched, once
            # (report_state, check_jobs, _stops_tick).
            base["resume_owed"] = 1
        if j["exited"] or j["released"] or j["state"] == "needs_relaunch":
            # A Mac job that was only taken to be gone (silent, no process on record): nothing proves
            # that its first copy has stopped, and resume_cmd would start a second one beside it. With
            # its session there, the session is asked to relaunch it (it can look). With nobody there,
            # the first Resume only asks; the second one is the user's word that the old run is gone.
            ghost = j["backend"] == "mac" and bool(j.get("presumed_gone")) and not j["pid"] and self._group_state(jid) is None
            ses = self.session(j["session_id"], must=False) if j["session_id"] else None
            live = ses is not None and ses["status"] == "active"
            # (relaunch from here is off unless the user turned it on outside the API: see ALLOW_RELAUNCH)
            here = j["backend"] == "mac" and bool(j["resume_cmd"]) and ALLOW_RELAUNCH
            if ghost and here and not live and not j.get("relaunch_confirm"):
                j = self._job_update(j, {"relaunch_confirm": 1, "reason": CONFIRM_STOPPED},
                                     "'%s' was taken to be gone because it went silent; nothing confirms that it has stopped, "
                                     "and its session is not there to ask. Check that the old run is not still going, then "
                                     "press Resume again to relaunch it" % j["label"], level="warn", source=src_)
                return self.control(j)
            base.update(relaunch_confirm=0)
            if here and not (ghost and live):
                # Never started from here: the relaunch waits (state resuming) until relaunch_tick
                # admits it, which it tries at once.
                base.update(presumed_gone=0)
                heat = j["reason"] == "heat"    # (its lines stay on the Mac, also the ones written after it has waited)
                j = self._job_update(j, dict(base, state="resuming", relaunch_wait=1, relaunch_lease=None, resume_owed=0))
                self._relaunch_why[jid] = {"actor": why, "src": src_, "key": None, "private": heat}
                self.relaunch_tick(only=jid)
                j = self.job(jid)
            elif j["backend"] == "kaggle" and j["resume_cmd"]:
                # every Resume that queues a push is a launch of its own (durable): the push checks, right
                # before it goes out, that it still is the latest one (kaggle_push). It is queued by
                # relaunch_tick, once the Kaggle backend is on and (if the job had a GPU lease) a lease
                # of the same size is granted again.
                j = self._job_update(j, dict(base, state="resuming", reason=None, relaunch_wait=1, relaunch_lease=None,
                                             resume_owed=0, launch_gen=int(j.get("launch_gen") or 0) + 1))
                self._relaunch_why[jid] = {"actor": why, "src": src_, "key": None}
                self.relaunch_tick(only=jid)
                j = self.job(jid)
            else:
                # (every such Resume is a launch of its own, as for Kaggle: a command that an older one
                # left in the outbox is not delivered any more, see _superseded)
                off = j["backend"] == "mac" and bool(j["resume_cmd"]) and not ALLOW_RELAUNCH
                extra = {"reason": RELAUNCH_OFF} if off else {}
                j = self._job_update(j, dict(base, state="needs_relaunch", launch_gen=int(j.get("launch_gen") or 0) + 1,
                                             relaunches=int(j.get("relaunches") or 0) + 1, **extra),
                                     "'%s' needs an agent session to relaunch it (%s)" % (
                                         j["label"], "Colab notebook" if j["backend"] == "colab" else
                                         "relaunch from the coordinator is off (LOADCAP_ALLOW_RELAUNCH)" if off else
                                         "it was only taken to be gone: its session has to check that the old run has stopped"
                                         if ghost and j["resume_cmd"] else "no resume command"),
                                     source=src_)
                self.outbox(j["session_id"], "command", {"kind": "relaunch", "job_id": j["id"], "label": j["label"],
                                                         "backend": j["backend"], "launch_gen": j["launch_gen"], "at": now()})
                self.release_job_leases(jid, "job stopped")     # nothing runs until a session relaunches it
            return self.control(j)
        if jid in self._frozen:
            self._unfreeze_job(jid)
            j = self._job_update(j, dict(base, state="running", reason=None, running_since=now()),
                                 "Resuming '%s' (unfrozen)%s" % (j["label"], why), source=src_)
            return self.control(j)
        # (nothing in a `loadcap run` command, or another plain group, would ever report that it runs again)
        plain = not j.get("pid_self") and self._authority(j)[0] == "group"
        j = self._job_update(j, dict(base, state="running" if plain or self.reporterless(j) else "resuming", reason=None,
                                     running_since=now()),
                             "Resuming '%s'%s" % (j["label"], why), source=src_)
        return self.control(j)

    def stop_after_epoch(self, jid):
        """"Stop after next save" (the stop_after_epoch column and command kind keep their old name for older
        clients). client.py pauses itself right after its next checkpoint lands and exits (state paused, reason user,
        exited: RAM freed, Resume relaunches it); any other Mac job is stopped by the coordinator as soon as it
        reports a newer last_checkpoint_at (progress)."""
        j = self.job(jid)
        if not self.can_stop_after_save(j):
            raise ApiError(409, "'%s' is a plain command and reports no saves: use Pause or Stop" % j["label"])
        j = self._job_update(j, {"stop_after_epoch": 1}, "'%s' will stop after its next save" % j["label"], source="user")
        self.outbox(j["session_id"], "command", {"kind": "stop_after_epoch", "job_id": jid, "at": now()})
        return self.control(j)

    @staticmethod
    def plain_run(j):
        """The command of a `loadcap run` that has never reported by itself (no client.py, no checkpoint) and that the
        coordinator has not started again: only its `loadcap run` can say how it ended."""
        return JobsMixin._no_reports(j) and not j.get("relaunches")

    @staticmethod
    def _no_reports(j):
        return j["backend"] == "mac" and j.get("waiter_pid") is not None and not j.get("pid_self") and \
            not j["last_checkpoint_at"] and not j["checkpoint_dir"]

    def can_stop_after_save(self, j):
        """"Stop after next save" needs a job that reports its saves. (One that is not from `loadcap run` may do so later.)"""
        return j["state"] != "finished" and not self._no_reports(j)

    def stop_after_save(self, jid):
        return self.stop_after_epoch(jid)

    def cancel(self, jid):
        j = self.job(jid)
        if j["state"] == "finished":
            return self.control(j)
        self._refuse_over(j)
        self.pending_kaggle.discard(jid)
        quiet = self._silent_for(j, auto=False)
        if j["exited"] or j["released"] or j["state"] == "needs_relaunch" or self._proc_stopped(j) or self.reporterless(j) \
                or (quiet is not None and quiet >= SILENT_S):
            # no process (or nothing that ever reported, or nothing that has said a word for 10 minutes)
            # that could confirm: finished at once, as pause/resume do for such jobs; its session is told
            # through the command below (and a cloud job that is there after all gets 410 from the relay)
            if not self._lingering(j):      # (a process that stays after it exited keeps it until it has gone: check_jobs)
                self.release_job_leases(jid, "job cancelled")     # same as a job that reports 'finished'
            j = self._job_update(j, {"state": "finished", "end_reason": "cancelled", "cancel_requested": 1,
                                     "relaunch_wait": 0, "relaunch_lease": None, "resume_owed": 0},
                                 "'%s' cancelled" % j["label"], source="user")
            self._relaunch_why.pop(jid, None)
        elif j["backend"] == "mac" and not j.get("pid_self") and self._authority(j)[0] == "group":
            # a process group this coordinator launched that does not cooperate (e.g. a `loadcap run`
            # command, possibly frozen): nothing would act on the cancel flag, so stop it like Stop does
            # (SIGTERM + SIGCONT, SIGKILL after the grace period); _land_user_stop sees cancel_requested
            # and finishes the job as cancelled once the whole group has exited.
            self._job_update(j, {"cancel_requested": 1, "resume_owed": 0},
                             "Cancelling '%s' (stopping it first)" % j["label"], source="user")
            self.request_stop(jid)
            j = self.job(jid)
        else:
            j = self._job_update(j, {"cancel_requested": 1, "desired": "running" if j["state"] == "running" else j["desired"],
                                     "resume_owed": 0},
                                 "Cancelling '%s' (it will save and stop)" % j["label"], source="user")
            self._unfreeze_job(jid)     # (frozen because it did not confirm a Pause: it could never act on the Cancel)
        self.outbox(j["session_id"], "command", {"kind": "cancel", "job_id": jid, "at": now()})
        return self.control(j)

    def pause_all(self):
        n = 0
        if system.NO_ACCESS:
            self.refuse_pause(self.active_jobs(cloud=False))
        for j in self.active_jobs():
            self.request_pause(j["id"], "user")
            n += 1
        return {"ok": True, "jobs": n, "direct": sum(map(self.runs_directly, self.db.q("SELECT * FROM jobs WHERE state='running'")))}

    def resume_all(self):
        n = 0
        for j in self.db.q("SELECT id FROM jobs WHERE state IN ('paused','pausing','needs_relaunch')"):
            self.request_resume(j["id"])
            n += 1
        return {"ok": True, "jobs": n}

    def _refreeze(self, j):
        """A job that is paused by being frozen, and whose processes run: the coordinator was restarted (it continues
        everything when it goes), or it was paused before `loadcap run` had started its command. It is frozen
        (again); otherwise it would run on for good, neither held back nor slowed, while it is shown as paused."""
        if j["state"] != "paused" or j["desired"] != "paused" or j["reason"] not in ("user", "heat") or j["exit_after_save"] or \
                j.get("pid_self") or j["id"] in self._frozen or j["id"] in self._stops:
            return
        kind, pid, started = self._authority(j)
        if kind == "group" and self._freeze_job(j, kind, pid, started):
            self._job_update(j, {}, "'%s' is paused, but its processes were running: frozen in place" % j["label"])

    def _reap_waiters(self):
        """A `loadcap run` that was killed (kill -9) before it had started its command: nobody will start it, so its job
        ends and its lease goes to the next one. Only when that process has verifiably ended, and at two looks in a row:
        what it said last ("started, pid 123") may still be on its way. A command that runs outside the queue goes on
        without its `loadcap run`: that job ends with the command."""
        gone = set()
        for j in self.db.q("SELECT * FROM jobs WHERE waiter_pid IS NOT NULL AND state != 'finished' "
                           "AND COALESCE(exited,0)=0 AND COALESCE(relaunch_wait,0)=0"):
            direct = self.runs_directly(j)
            if (j["pid"] and not direct) or not waiter_gone(j["waiter_pid"], j["waiter_birth"]):
                continue
            if not direct or self._liveness(j) not in ("alive", "unknown"):
                gone.add(j["id"])
            elif j["reason"] != run_endings.DIRECT_ORPHAN:
                self._job_update(j, {"reason": run_endings.DIRECT_ORPHAN}, "'%s' %s" % (j["label"], run_endings.DIRECT_ORPHAN), level="warn")
        for jid in gone & self._waiters_gone:
            j = self.job(jid)
            if self._take_ending(jid):
                continue
            if jid in self._ended_away or self.runs_directly(j):        # (it may have started its command while nobody was there to be told)
                self._end_unknown(j)
                continue
            self._job_update(j, {"state": "finished", "end_reason": "cancelled", "exited": 1, "exit_after_save": 0,
                                 "stop_after_epoch": 0},
                             "'%s' was dropped: its `loadcap run` was killed before the command started" % j["label"])
            self.release_job_leases(jid, "its loadcap run was killed")
        self._waiters_gone = gone

    # ------------------------------------------------------------------ how a `loadcap run` command ended
    @staticmethod
    def _run_start(j):
        """When the command of a `loadcap run` was started (unix time), or None: not yet, never, or not known."""
        if j.get("waiter_pid") is None or not j["pid"] or j.get("relaunches"):
            return None
        return j.get("pid_started")

    def _run_seconds(self, j, b, end_reason=None):
        """How long the command of a `loadcap run` ran, without its time in the queue: as it says itself, or else from
        its start (or the grant of its lease) to its end. None: not known, or not such a job."""
        s = fnum(b.get("run_s"))
        if s is not None and s >= 0:
            return s
        if j.get("waiter_pid") is None or j.get("relaunches") or end_reason not in ("done", "failed", "stopped"):
            return None
        start = self._run_start(j)
        if start is None:
            l = self.db.one("SELECT MAX(granted_at) AS at FROM leases WHERE job_id=?", (j["id"],))
            start = l and l["at"]
        return None if start is None else max(0.0, now() - start)

    _endings_after = ""

    def take_endings(self):
        """Read what `loadcap run` left for us while we were away (run_endings.py)."""
        ids = run_endings.waiting(ENDINGS_DIR, self._endings_after)
        self._endings_after = ids[-1] if ids else ""        # (many are left there for other databases: each gets its turn)
        for jid in ids:
            if run_endings.read(ENDINGS_DIR, jid) is None:
                run_endings.remove(ENDINGS_DIR, jid)        # nothing that makes sense
            else:
                self._take_ending(jid)

    def _take_ending(self, jid):
        """-> the job has the end that was left for it (and is not to be looked at any further)."""
        j, note = self.job(jid, must=False), run_endings.read(ENDINGS_DIR, jid)
        if note is None:            # (not removed here: it may be written at this moment)
            return False
        if j is None:
            run_endings.remove(ENDINGS_DIR, jid, older_than=run_endings.KEEP_S)
            return False
        end, r = note["end_reason"], self._stops.get(jid) or {}
        newer = j.get("pid_started") is not None and j["pid"] != note["pid"] and j["pid_started"] > note["ended_at"]
        owed = end != "done" and j.get("resume_owed") and j["desired"] == "running"
        if j["backend"] != "mac" or newer or owed:
            run_endings.remove(ENDINGS_DIR, jid)        # started again since then, or about to be (Resume after a Stop)
            return False
        if end != "done" and r.get("force_now") and j["reason"] == "user" and j["desired"] == "paused" and not j["exited"]:
            self._stops.pop(jid, None)              # it ended because the user had stopped or cancelled it
            self._land_user_stop(j)
        else:
            self._stops.pop(jid, None)
            # "wrapper": a job that was stopped stays as it is. Not one that was only taken for crashed
            crashed = j["state"] == "needs_relaunch" and j["desired"] == "running" and self.plain_run(j)
            was = j["state"], j["end_reason"]
            self.report_state(jid, dict(note, state="finished", exited=True, wrapper=j["state"] == "finished" or (
                end in ("done", "failed") and not crashed), pid=None))
            j = self.job(jid)
            if j["state"] == "finished" and was != (j["state"], j["end_reason"]):
                self.db.update("jobs", "id", jid, {"resume_owed": 0, "ended_at": max(j["created_at"], min(note["ended_at"], now()))})
            self._missed.pop(jid, None)
        run_endings.remove(ENDINGS_DIR, jid)
        s = self.session(note["session"], must=False) if note.get("session") else None
        if s is not None and s["id"] == j["session_id"] and s["status"] != "ended":
            self.end_session(s["id"])
        return True

    def _end_unknown(self, j):
        """The command of a `loadcap run` has ended and nobody can say how. It may have done all its work: the job is over,
        and neither Resume nor a relaunch runs it a second time. If its end is told after all, it counts (report_state)."""
        why = run_endings.DIRECT_UNKNOWN if self.runs_directly(j) else ENDED_AWAY if j["id"] in self._ended_away else ENDED_UNSEEN
        self._job_update(j, {"state": "finished", "end_reason": "unknown", "reason": why,
                             "exited": 1, "exit_after_save": 0, "stop_after_epoch": 0, "relaunch_wait": 0,
                             "relaunch_lease": None, "resume_owed": 0},
                         "'%s' %s" % (j["label"], why), level="warn")
        self._stops.pop(j["id"], None)
        self._missed.pop(j["id"], None)
        self.release_job_leases(j["id"], "job finished")

    def _correct_old_ends(self):
        """At a start: 0.4.0 and older said "needs relaunch" of every `loadcap run` command that had ended unseen."""
        for j in self.db.q("SELECT * FROM jobs WHERE state='needs_relaunch' AND desired='running' AND waiter_pid IS NOT NULL "
                           "AND reason IS NULL AND COALESCE(presumed_gone,0)=0"):
            if self.plain_run(j) and self._liveness(j) == "dead":
                self._end_unknown(j)

    def _awaits_ending(self, j):
        """Its `loadcap run` is still there: it says in a moment how the command ended."""
        missed = self._missed.setdefault(j["id"], now())
        return now() - missed < SANDBOX_END_S and not waiter_gone(j["waiter_pid"], j["waiter_birth"])

    def check_jobs(self):
        """Detect Mac job processes that died without saying so."""
        self.take_endings()
        # The leader of a group this coordinator started is reaped here, once no member of the group is
        # left (see _group_state): not before, or its pid could be reused while the group lives.
        groups = {jid: self._group_state(jid) for jid in list(self.groups)}
        self._reap_waiters()
        self._linger_tick()
        for j in self.active_jobs(cloud=False):
            if j["exited"] or j["state"] in ("needs_relaunch",):
                continue
            if j["state"] == "resuming" and now() - (j["updated_at"] or 0) < 60 and not j.get("resume_owed"):
                continue
            if groups.get(j["id"]) in ("alive", "unknown"):
                self._refreeze(j)
                # 90 s fallback: if a job is still stuck in 'pausing' without confirming, freeze it so it stops burning CPU
                if j["state"] == "pausing" and j["desired"] == "paused" and j["id"] not in self._frozen and \
                        not j["exit_after_save"] and now() - (j["updated_at"] or 0) >= PAUSING_FREEZE_S:
                    kind, pid, started = self._authority(j)
                    if kind is not None and self._freeze_job(j, kind, pid, started):
                        self._job_update(j, {"state": "paused", "paused_at": now()},
                                         "'%s' did not confirm pause within %d s; frozen in place (checkpoint pending)"
                                         % (j["label"], PAUSING_FREEZE_S), level="warn")
                continue                    # a member of its group still runs (and holds its memory)
            if j["state"] == "pausing" and j["desired"] == "paused" and j["id"] not in self._frozen and \
                    not j["exit_after_save"] and self._alive(j) is True and now() - (j["updated_at"] or 0) >= PAUSING_FREEZE_S:
                kind, pid, started = self._authority(j)
                if kind is not None and self._freeze_job(j, kind, pid, started, extra_pids=job_descendants(pid) if kind == "pid" else ()):
                    self._job_update(j, {"state": "paused", "paused_at": now()},
                                     "'%s' did not confirm pause within %d s; frozen in place (checkpoint pending)"
                                     % (j["label"], PAUSING_FREEZE_S), level="warn")
                    continue
            if self._alive(j) is False:     # verifiably gone; a process that cannot be inspected is left alone
                if (self._stops.get(j["id"]) or {}).get("force_now") and j["reason"] == "user" and j["desired"] == "paused":
                    self._stops.pop(j["id"], None)      # the user's Stop, seen here before _stops_tick saw it
                    self._land_user_stop(j)
                    continue
                if j["id"] in self.sandbox_jobs:
                    self.sandbox_jobs[j["id"]] = self.sandbox_jobs[j["id"]] or now()
                    if now() - self.sandbox_jobs[j["id"]] < SANDBOX_END_S:
                        continue
                owed = j.get("resume_owed") and j["desired"] == "running"
                if self.plain_run(j) and not owed:
                    if (j["id"] in self.sandbox_jobs or not self._awaits_ending(j)) and not self._take_ending(j["id"]):
                        self._end_unknown(j)
                    continue
                ck = j["last_checkpoint_at"]
                age = "%d min ago" % ((now() - ck) / 60) if ck else "never"
                self._job_update(j, {"state": "needs_relaunch", "exited": 1},
                                 "'%s' stopped unexpectedly (process gone); last checkpoint %s. %s"
                                 % (j["label"], age, "It is relaunched: Resume was pressed while it was being force-stopped."
                                    if owed else "Resume relaunches it."), level="warn")
                self.release_job_leases(j["id"], "job stopped")
                if owed:
                    self.request_resume(j["id"], actor="Resume was pressed while it was being force-stopped")
        self.check_silent()
