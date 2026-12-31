"""Jobs: creation, liveness, signal authority, pause / stop / resume requests, cancel, the job checks."""
import hashlib
import secrets

import psutil

from .. import process_id, run_endings, run_memory, run_wait
from ..process_id import elsewhere, is_gone as waiter_gone, seen_here as waiter_known
from .. import system
from ..system import os
from . import nested
from .base import ENDED
from .config import (CONFIRM_STOPPED, DETACHED_REASON, ENDED_AWAY, ENDED_UNSEEN, ENDED_WAITING, ENDINGS_DIR, GUARD_GRACE_S, KILLED_SAID_S, LINGER_FLAG_S, LOG,
    MAX_CWD, PAUSE_REASONS, PAUSING_FREEZE_S, PID_START_TOLERANCE_S, SANDBOX_END_S, SILENT_S, ON_MAC, ALLOW_RELAUNCH, RELAUNCH_OFF)
from .procs import (group_members, now, proc_started, proc_state, start_time)
from . import job_limits
from .validate import (ApiError, fnum, new_id, src, text)


class JobsMixin(object):
    def create_job(self, b):
        sid = b.get("session_id")
        if sid:
            self.session(sid)
        backend = b.get("backend") or "mac"
        if backend not in ("mac", "colab", "kaggle"):
            raise ApiError(400, "backend must be mac, colab or kaggle")
        waiter = waiter_known(b.get("waiter")) if backend == "mac" else (None, None)
        away = elsewhere(b.get("waiter") or b) if backend == "mac" else None
        # (`loadcap run` without --label. Its resume_cmd can't tell: it is left out in a container, and for a name that isn't UTF-8)
        unnamed = b.get("named") is False
        if away:
            b = self._without_pid(b)
            if b.get("waiter"):         # (its command belongs into the container: Resume must not run it out here)
                b = dict(b, resume_parts=None, resume_cmd=None)
        if waiter[0] and not b.get("pid"):
            # `loadcap run` got no answer and asks again: one command is one job
            j = self.db.one("SELECT * FROM jobs WHERE session_id IS ? AND waiter_pid=? AND waiter_birth=? AND pid IS NULL AND "
                            "(state='running' OR state='paused' AND COALESCE(exited,0)=0 OR state='finished' AND cancel_requested=1) "
                            "AND label=? ORDER BY created_at DESC",
                            (sid, waiter[0], waiter[1], text(b.get("label") or "", 200)))
            if j and j["state"] == "finished":      # (cancelled before it could hear of its job: it must not start)
                return {"job_id": j["id"], "state": "finished"}
            if j:
                return self._job_answer(j["id"], b)
        for k in ("max_cpu", "max_ram"):
            job_limits.clean(k, b.get(k))       # (a 400 before anything is stored)
        # (`loadcap run` says how its command is started again with a memory limit, and without one: relaunch_cmd)
        parts = b.get("resume_parts")
        parts = parts if isinstance(parts, list) and len(parts) == 2 and all(isinstance(p, str) and p for p in parts) else (None, b.get("resume_cmd"))
        jid = new_id("j")
        pid = int(b["pid"]) if fnum(b.get("pid")) else None
        started = proc_started(pid) if pid else None
        # "self_pid": true = client.py (or `loadcap run`) reporting its own process (see _authority).
        # "self_pgid": true = the process called setsid() and owns its own isolated process group.
        is_self = bool(pid) and b.get("self_pid") is True and backend == "mac"
        is_pgid = False
        if is_self and b.get("self_pgid") is True and started is not None:
            try:
                is_pgid = self._leads_a_group(pid)
            except OSError:
                pass
        token = th = None
        if backend != "mac":
            token = secrets.token_urlsafe(24)
            th = hashlib.sha256(token.encode()).hexdigest()
        self.db.insert("jobs", {
            "id": jid, "session_id": sid, "tab_id": b.get("tab_id"), "backend": backend,
            "label": text(b.get("label") or jid, 200), "state": "running", "desired": "running",
            "needs_mac": bool(b.get("needs_mac")) if backend != "mac" else True,
            "resume_run": parts[0], "resume_cmd": parts[1], "checkpoint_dir": b.get("checkpoint_dir"), "cwd": self.clean_cwd(b.get("cwd")),
            "pid": pid, "pid_started": started, "started_at": start_time(started), "pid_self": is_self and not is_pgid,
            "launch_pgid": pid if is_pgid else None, "launch_started": started if is_pgid else None,
            "job_token": token, "token_hash": th, "waiter_pid": waiter[0], "waiter_birth": waiter[1],
            "elsewhere": [away] if away else None, "unnamed": unnamed,
            "claimed": False if b.get("claims") is True else None,
            "total_steps": int(fnum(b.get("total_steps"))) if fnum(b.get("total_steps")) else None,
            "step": 0, "compute_s": 0, "created_at": now(), "updated_at": now(), "running_since": now(),
            "last_progress_at": now(), "source": src(b.get("source")), "private": bool(b.get("private"))})
        if token:
            self.relay_dirty.add(jid)
        if is_pgid:
            self.groups[jid] = self._group_of(pid, started, adopted=True)
        elif is_self and started is not None:
            self._self_pids[jid] = (pid, started)
            self._attached(jid, pid, started)
        # (a local job without a process may still have to wait for its lease: `loadcap run` starts the command after that)
        began = "started" if pid or backend != "mac" else "added"
        self.event("Job '%s' %s on %s" % (text(b.get("label") or jid, 200), began, backend), session_id=sid, tab_id=b.get("tab_id"),
                   private=bool(b.get("private")), job_id=jid)
        out = self._job_answer(jid, b)
        if away:            # (its process numbers mean other processes here, or none)
            out["elsewhere"] = True
        if token:
            out["job_token"] = token
        return out

    def _job_answer(self, jid, b):
        """The answer to POST /jobs, also when `loadcap run` asks again: the job, its limits, and what earlier runs of its command
        taught."""
        limits = self.limits_declared(jid, b) if (b.get("backend") or "mac") == "mac" else {}
        learned = self.learn_start(jid, b)
        return dict({"job_id": jid, "state": "running"}, **limits, **({"learned": learned} if learned else {}), **self.short_answer(b))

    @staticmethod
    def _without_pid(b):
        return {k: v for k, v in b.items() if k not in ("pid", "self_pid", "self_pgid")}

    def _from_elsewhere(self, j, b):
        """client.py in a container that shares the host's network says which process it is in there; here that is another program,
        or none. -> (the job, the report without it). The numbers are kept for a `loadcap run` inside it (run_nested.py)."""
        me = elsewhere(b) if j["backend"] == "mac" and b.get("self_pid") is True else None
        if me is None:
            return j, b
        kept = j.get("elsewhere") or []
        if me not in kept and me[0] != j["pid"] and j["state"] != "finished":       # (not one that was here and has just ended)
            old = {"pid": None, "pid_started": None, "pid_self": 0} if self._proc_stopped(j) else {}
            self.db.update("jobs", "id", j["id"], dict(old, elsewhere=kept[:1] + [me]))
            j = self.job(j["id"])
        return j, self._without_pid(b)

    @staticmethod
    def clean_cwd(v):
        """A job's launch directory as it is recorded: an absolute path, or None for nothing. "": one that is too long to use, so that
        `--disk` doesn't look at the home folder instead (disk.why_not)."""
        if not isinstance(v, str) or not os.path.isabs(v):
            return None
        return v if len(v) <= MAX_CWD else ""

    def control(self, j):
        """What the job's own process reads. expected_step: the last step the coordinator knows of (see _check_resume; fresh_start
        and accept_older are the user's answer). throttle: how far the job is slowed right now (0-5): client.py leaves the time
        it spent slowed out of its step timing."""
        return {"job_id": j["id"], "state": j["state"], "desired": j["desired"] or "running",
                "reason": j["reason"], "exit_after_save": bool(j["exit_after_save"]),
                "stop_after_epoch": bool(j["stop_after_epoch"]), "stop_after_save": bool(j["stop_after_epoch"]),
                "cancel": bool(j["cancel_requested"]), "end_reason": j["end_reason"],
                "expected_step": int(j["step"] or 0), "fresh_start": bool(j.get("fresh_start")),
                "accept_older": bool(j.get("accept_older")), "throttle": self.throttle_of(j["id"]),
                "min_restore_step": self.min_restore_step(j)}

    def _job_update(self, j, fields, note=None, level="info", source="agent", private=False, frees=None):
        """Change the job, tell its session, log `note`. frees: its process has gone, and why its leases go now. -> the job"""
        fields["updated_at"] = now()
        # (for the dashboard: when it finished, and since when its relaunch has been waiting for admission)
        if fields.get("state") == "finished" and j["state"] != "finished":
            fields.setdefault("ended_at", now())
            self.learn_end(j["id"], fields.get("end_reason"))
            self.limits_forget(j["id"])
            if fields.get("end_reason") == "cancelled" and j.get("reason") in PAUSE_REASONS and not (
                    j["reason"] == "guard" and j["exited"] and j["waiter_pid"]):    # (but a command that the guard stopped ended by that)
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
            self.job_event(nj, note, level, source=source, private=private or "heat" in (j.get("reason"), nj.get("reason")))
        if (nj["id"] in self._throttled or nj["id"] in self._limited) and not self._throttle_ok(nj):
            self._throttle_release(nj["id"])    # paused, cancelled, stopped, finished: never left slowed or stopped
            self._limit_release(nj["id"])
        if nj["id"] in self._frozen and (nj["state"] == "finished" or nj["exited"]):
            # it ended while it was frozen (killed from outside): what is left of its group is continued, and the
            # watchdog no longer waits for a process that is gone (it could not be armed for any other job then)
            self._unfreeze_job(nj["id"])
        if nj["state"] != j["state"] and "paused" in (nj["state"], j["state"]):
            self.look_at_paused()
        if frees:
            self.release_job_leases(nj["id"], frees)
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
        """True / False for a Mac job's process. None: no pid on record, or it could not be inspected. Unknown is not dead:
        nothing marks a job as stopped or releases its lease on None."""
        return {"alive": True, "dead": False}.get(self._liveness(j))

    def _adopt_running_jobs(self):
        """Re-adopt live coordinator-launched process groups and client.py self-reported PIDs from state.db
        after a coordinator restart (verified by creation time so reused PIDs are never adopted)."""
        my_pg = os.getpgrp()
        for j in self.db.q("SELECT id, pid, pid_started, pid_self, launch_pgid, launch_started, waiter_pid FROM jobs "
                           "WHERE backend='mac' AND state IN ('running','pausing','resuming','paused') AND COALESCE(exited,0)=0"):
            jid = j["id"]
            lpg, lst = j.get("launch_pgid"), j.get("launch_started")
            if lpg and lst is not None and int(lpg) > 1 and int(lpg) != my_pg:
                lpg = int(lpg)
                st = proc_state(lpg, lst)
                left = group_members(lpg)
                if st == "alive" and left and os.getpid() not in left:
                    self.groups[jid] = self._group_of(lpg, lst, adopted=True)
                    LOG.info("adopted live process group %d for job %s", lpg, jid)
                    continue
                # The leader of a `loadcap run` command may have died while its workers still hold the slot.
                # Keep watching, without authority to signal a group whose leader we could not verify.
                if j["waiter_pid"] and not j["pid_self"] and j["pid"] == lpg and (left is None or left and lpg not in left):
                    g = self.groups[jid] = self._group_of(lpg, lst, revoked=True)
                    if left and g["born"] is None:
                        g["born"] = -1          # (nobody has its number: whoever gets it is another one)
            pid, pst = j.get("pid"), j.get("pid_started")
            if j.get("pid_self") and pid and pst is not None and proc_state(pid, pst) == "alive":
                self._self_pids[jid] = (int(pid), pst)
                LOG.info("adopted live client.py pid %d for job %s", int(pid), jid)
        for j in self.db.q("SELECT * FROM jobs WHERE waiter_pid IS NOT NULL AND state != 'finished' AND COALESCE(exited,0)=0"):
            if self._liveness(j) == "dead" or (not j["pid"] and waiter_gone(j["waiter_pid"], j["waiter_birth"])):
                self._ended_away.add(j["id"])
        self._stops_restore()

    @staticmethod
    def _group_of(pid, started, child=None, **more):
        """What is kept of a job's process group. born: its leader's birth, which no change of the clock moves."""
        return dict(more, pgid=pid, started=started, child=child, born=process_id.birth(pid))

    @staticmethod
    def _given_out_again(g):
        """Does another process have the number of the group's leader? The system gives it to nobody as long as anybody is in the
        group, so the whole group has ended then, and what is in a group of that number now is a stranger's. (Not on Windows: a
        group is a Job Object there, and one of its own workers may get the number.)"""
        if system.WINDOWS or g["child"] is not None or g.get("born") is None:
            return False
        born = process_id.birth(g["pgid"])
        return born is not None and abs(born - g["born"]) > PID_START_TOLERANCE_S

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
        if left and self._given_out_again(g):
            left = []
        # (poll() only once no member is left: it reaps the leader, and the leader's pid is the group id, so
        # reaping it while a worker still runs would let the id be reused and lose the right to signal the group)
        if left or (g["child"] is not None and g["child"].poll() is None):
            return "alive"
        if g["child"] is not None:
            self._codes[jid] = g["child"].returncode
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
        self.job_flag(j, "lingering", "'%s': the job's process is still alive after it reported exiting, e.g. a notebook kernel; its memory "
                                      "stays reserved, and a Resume waits, until that process ends" % j["label"], cooldown=0)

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

    @staticmethod
    def _leads_a_group(pid):
        """Does the process lead a group of its own, that has nothing to do with the coordinator? Only then may the group be
        signalled for the job (see _authority). OSError: it can't be told."""
        return os.getpgid(pid) == pid and pid != os.getpgrp() and pid not in (os.getpid(), os.getppid())

    def _pid_fields(self, j, b):
        """Fields that record the pid in report `b` as the job's process, with that process's creation time. That is read when
        the pid is new for the job (or its process had stopped); with client.py's own reports ("self_pid": true) every time:
        that process is the one reporting, and is remembered in this coordinator's memory (see _authority).
        "self_pgid": true = the process called setsid() and owns its own isolated process group."""
        pid = int(fnum(b.get("pid"), 0) or 0) or None
        is_self = bool(pid) and b.get("self_pid") is True and j["backend"] == "mac"
        is_pgid = over = False
        if is_self and b.get("self_pgid") is True:
            try:
                is_pgid = self._leads_a_group(pid)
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
        if pid != j["pid"] or started != j.get("pid_started"):
            f["started_at"] = start_time(started)
        if is_pgid and started is not None:
            f["launch_pgid"] = pid
            f["launch_started"] = started
            self.groups[j["id"]] = self._group_of(pid, started, adopted=True)
            self._self_pids.pop(j["id"], None)
            if system.limit_cpu is not None and (fnum(b.get("held_cpu")) or 0) > 0:
                self.limit_there(pid, fnum(b["held_cpu"]))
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
        """client.py's own process (pid, creation time) reports for job `jid`: from now on it is this job's and nobody else's.
        (A notebook kernel that calls client.init() again for another job keeps its pid.) Every other job that has the process
        in memory, on record or in its group is detached, so that a stop or the fan limit can never reach this job's
        process through the other job's record."""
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
        self._limit_release(other)
        self._stops.pop(other, None)
        if self._target == other:
            self._target = None         # the guard asks again, this time the job the process belongs to
        j, by = self.job(other, must=False), self.job(jid, must=False)
        if j is None or j["state"] == "finished" or self.runs_directly(j):
            return
        f = {"pid": None, "pid_started": None, "pid_self": 0, "exited": 1, "relaunch_wait": 0, "relaunch_lease": None, "linger_since": None,
             "resume_owed": 0, "exit_after_save": 0}
        label = (by or {}).get("label") or jid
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
                         % (j["label"], pid, label, j["label"]), level="warn", private=self._private_owner(job_id=jid), frees="job stopped")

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
        """What the coordinator may signal for this job, as (kind, pid, start time). There are exactly two cases.
        ("group", pgid, leader's start time): a process group a coordinator created for the job, or that reported itself as one,
        tracked since then or re-adopted on start; once it was frozen or had a SIGTERM also without its leader, while a member
        from that moment is left (_known_members). ("pid", pid, start time): a process that client.py reported as its own
        ("self_pid": true), and that is still the one on record for the job. Anything else (a pid registered by hand, a
        process whose creation time no longer matches) is (None, 0, None): cooperative only, never signalled."""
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
        """No process on record and nothing has ever reported for it: nobody would confirm a pause or resume, so they take
        effect immediately and the owning session is told via its heartbeat (job_changes)."""
        return not j["pid"] and not j.get("reported")

    def _refuse_over(self, j, tip=""):
        """A finished job takes no more requests, and one that runs outside the queue is not ours to pause or end."""
        if self.runs_directly(j):
            raise ApiError(409, "'%s' runs directly, outside the queue: loadcap can't stop it. End it where it was started" % j["label"])
        if j["state"] == "finished":
            raise ApiError(409, "job already finished" + tip)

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
            # (not a Resume kept during a guard trip, where desired is paused: it stays through the guard's own requests)
            self.db.update("jobs", "id", jid, {"resume_owed": 0})
        paused = {"state": "paused", "desired": "paused", "reason": reason, "paused_at": now()}
        gone = dict(paused, exited=1, relaunch_wait=0, relaunch_lease=None)
        # (a `loadcap run` that has its command still to start is there itself, however quiet its session was: after a sleep, say)
        waits = self.reporterless(j) and j["waiter_pid"] is not None and not waiter_gone(j["waiter_pid"], j["waiter_birth"])
        if reason == "user" and j["state"] != "needs_relaunch" and not j["exited"] and not waits and self._nobody_there(j) and \
                (j["state"] != "paused" or (self._stops.get(jid) or {}).get("unconfirmed")):
            if self._run_gone(j):
                # Its `loadcap run` was killed a moment ago: _reap_waiters ends it. Marked paused, it would be spared from that, and
                # a Resume would wait for somebody to relaunch it for good. (Had it started its command, that one is paused)
                began = self._unheard(j)
                if began is False and not self._take_ending(jid):
                    self._end_unknown(j)
                return self.request_pause(jid, reason) if began else self.control(self.job(jid))
            # Nothing would ever confirm this Pause: it completes at once, and the job is taken to be stopped, as check_silent
            # does. If it reports after all, it is asked to pause properly (_heard, progress).
            self._relaunch_why.pop(jid, None)
            return self.control(self._job_update(
                j, dict(gone, presumed_gone=1), "'%s' marked paused (requested by you); it has no process on record and its session "
                "has gone quiet, so it is taken to be stopped" % j["label"], source=src_, frees="job stopped"))
        if j["state"] in ("paused", "needs_relaunch", "pausing"):
            f = {}
            if reason == "user" and j["reason"] != "user":
                f["reason"] = "user"   # a user pause overrides sleep/guard: won't auto-resume
            if reason == "user" and j["desired"] != "paused":
                f["desired"] = "paused"     # (else a job waiting to be relaunched starts again as soon as it reports in)
            if exit_after_save and not j["exit_after_save"]:
                f["exit_after_save"] = 1
            if f:
                j = self._job_update(j, f, "Job '%s' now held paused by %s" % (j["label"], reason), source=src_)
            return self.control(j)
        if self.reporterless(j):
            self.put_back(j)
            j = self._job_update(j, dict(paused, exit_after_save=int(exit_after_save)),
                                 ("'%s' paused while it waits (%s): it keeps its place in the queue" if self._lease_queued(j) else
                                  "'%s' paused (%s) while its command starts: it is frozen as soon as it runs" if self.may_start(j) else
                                  "'%s' marked paused (%s); its session was told to stop it") % (j["label"], self.reason_words(reason)),
                                 source=src_)
            self.schedule()     # (those behind it move up)
            return self.control(j)
        if self.plain_run(j) and not (j["exited"] or j["released"] or jid in self._stops) and self._proc_stopped(j):
            # The command of a `loadcap run` has just ended by itself. How, is told in a moment, or check_jobs sees to it: marked paused,
            # it would be taken for one that somebody stopped, and a Resume would run it a second time.
            return self.control(j)
        if self._proc_stopped(j) or (j["exited"] and not self._lingering(j)) or j["released"]:
            # nothing is running that could confirm (process gone, or a cloud runtime that was released
            # and is only now being relaunched)
            self._relaunch_why.pop(jid, None)
            return self.control(self._job_update(j, gone, "Job '%s' marked paused (%s); its process had already stopped" % (j["label"], reason),
                                                 source=src_, frees="job stopped"))
        # A process group that is not client.py (a shell script, a `loadcap run` command) never confirms a pause: it is frozen in
        # place. No work is lost, its RAM stays held, and Resume continues it at once.
        kind, pid, started = self._authority(j)
        if not exit_after_save and reason in ("user", "heat", "sleep") and kind == "group" and not j.get("pid_self"):
            # (one that somebody else has stopped is left to them; once they continue it, _refreeze holds it)
            if self._freeze_job(j, kind, pid, started) or self._stopped_by_other(kind, pid):
                return self.control(self._job_update(
                    j, dict(paused, exit_after_save=0), "Paused '%s' (%s; frozen in place — 0 work lost, Resume continues instantly)"
                    % (j["label"], self.reason_words(reason)), source=src_))
        j = self._job_update(j, {"state": "pausing", "desired": "paused", "reason": reason, "exit_after_save": int(exit_after_save)},
                             "Pausing '%s' (%s)%s" % (j["label"], self.reason_words(reason),
                                                     ", will save and stop" if exit_after_save else ""),
                             source=src_)
        return self.control(j)

    def request_stop(self, jid, reason="user"):
        """Stop a Mac job cleanly and release its RAM (SIGTERM, then SIGCONT if frozen; SIGKILL after
        STOP_TERM_GRACE_S if it doesn't exit). Distinct from Pause, which freezes non-client.py jobs in place.
        -> the control object, with final: the job is over with it (stop_is_final), so Resume has nothing to go on with."""
        j = self.job(jid)
        if j["state"] == "finished" and self.stopped_for_good(j):       # (asked twice)
            return dict(self.control(j), final=True)
        final = reason == "user" and self.stop_is_final(j)
        return dict(self._stop(jid, reason, final), final=final)

    def stop_is_final(self, j):
        """Does the user's Stop end this job for good? A plain `loadcap run` command has no save to go on from, and unless the user
        allowed relaunching, nobody could even start it again."""
        return self._no_reports(j) and not self.may_relaunch(j)

    @staticmethod
    def may_relaunch(j):
        return bool(ALLOW_RELAUNCH and j["resume_cmd"])

    def stopped_for_good(self, j):
        """...and it has, or its process has had the signal, which nobody can take back. (cancel_requested: a job whose `loadcap run`
        was killed has ended as "stopped" too, but not because somebody asked for it.)"""
        r = self._stops.get(j["id"]) or {}
        return j["end_reason"] == "stopped" and bool(j["cancel_requested"]) if j["state"] == "finished" else \
            bool(r.get("force_now")) and r["stage"] in ("term", "kill") and self.stop_is_final(j)

    def _stop(self, jid, reason, final):
        j = self.job(jid)
        self._refuse_over(j)
        if j["backend"] != "mac":
            return self.request_pause(jid, reason=reason, exit_after_save=True)
        if (j["exited"] and not self._lingering(j)) or j["state"] == "needs_relaunch":
            if final:           # (its command has ended before: the memory guard stopped it, say. Only its entry is left)
                self._land_user_stop(j)
                return self.control(self.job(jid))
            return self.request_pause(jid, reason=reason)
        if self.reporterless(j):
            self.put_back(j)
        if not j["pid"] and not j.get("reported") and not j.get("relaunch_wait") and (self._lease_queued(j) or self.may_start(j)):
            # its command has not started (a `loadcap run` that waits): it gives up its place, and never starts. (If it was
            # about to: command_started)
            self._land_user_stop(j)
            return self.control(self.job(jid))
        asked = self._job_update(j, {"state": "pausing", "desired": "paused", "reason": reason, "exit_after_save": 1, "resume_owed": 0},
                                 "Stopping '%s' (%s; releasing RAM)" % (j["label"], self.reason_words(reason)),
                                 source="user" if reason == "user" else "agent")
        self._stop_open(asked, prev=j, force=True)
        self._stops_tick(False)
        return self.control(self.job(jid))

    @staticmethod
    def reason_words(r):
        return {"user": "requested by you", "sleep": "%s going to sleep" % ("Mac" if ON_MAC else "machine"), "guard": "swap/RAM guard",
                "quota": "out of quota", "heat": "fans over your limit"}.get(r, r or "")

    def request_resume(self, jid, actor="user"):
        j = self.job(jid)
        src_ = "user" if actor == "user" else "agent"
        if self.stopped_for_good(j):
            raise ApiError(409, "it was stopped for good: to repeat it, run the command again")
        self._refuse_over(j, ": to repeat it, run the command again")
        why = "" if actor == "user" else " (%s)" % actor
        r = self._stops.get(jid)
        if r is not None and self.guard["status"] == "tripped" and not j["exited"] and j["exit_after_save"] and \
                j["desired"] == "paused":
            # The guard asked this job to stop and memory is still short: the Resume does not cancel that, or the job would
            # run on through the rest of the trip. It is kept, and carried out when the trip is over (_owed_resumes).
            if not j.get("resume_owed"):
                words = "the swap/RAM guard still needs it stopped; it will resume when memory is free"
                if r["kind"] is not None and r["stage"] != "coop" and self.stop_is_final(j):      # (nothing would start it again)
                    words = "memory is still short, and the swap/RAM guard %s. Once it has ended, run the command again" % (
                        "is ending it" if r["stage"] != "asked" else "ends it in %d s unless memory is free before" % max(
                            1, GUARD_GRACE_S - (now() - r["asked_at"])))
                j = self._job_update(j, {"resume_owed": 1}, "Resume of '%s' noted%s: %s" % (j["label"], why, words), source=src_)
            self._owed = True
            return self.control(j)
        if j["state"] in ("running", "resuming"):
            return self.control(j)
        base = {"desired": "running", "exit_after_save": 0}
        # (held by _check_resume: this Resume is the user's word that it may start from step 0, or from an older checkpoint)
        if j.get("fresh_pending"):
            base.update(fresh_pending=0, fresh_start=1)
        if j.get("older_pending"):
            base.update(older_pending=0, accept_older=1)
            if j.get("older_step") is not None:
                base["step"] = int(j["older_step"])
        if r is not None and r["stage"] in ("term", "kill") and not j["exited"]:
            # The process will save and exit on its SIGTERM whatever is asked now. When it is gone the job is relaunched, once
            # (report_state, check_jobs, _stops_tick).
            base["resume_owed"] = 1
        if j["exited"] or j["released"] or j["state"] == "needs_relaunch":
            return self.control(self._start_again(j, base, why, src_))
        if jid in self._frozen:
            self._unfreeze_job(jid)
            return self.control(self._job_update(j, dict(base, state="running", reason=None, running_since=now()),
                                                 "Resuming '%s' (unfrozen)%s" % (j["label"], why), source=src_))
        # (nothing in a `loadcap run` command, or another plain group, would ever report that it runs again)
        plain = not j.get("pid_self") and self._authority(j)[0] == "group"
        j = self._job_update(j, dict(base, state="running" if plain or self.reporterless(j) else "resuming", reason=None,
                                     running_since=now()),
                             "Resuming '%s'%s" % (j["label"], why), source=src_)
        self.schedule()         # (one that was paused while it waited may start now)
        return self.control(j)

    def _start_again(self, j, base, why, src_):
        """Resume of a job whose process has gone. It is not started from here: it waits (state resuming) for relaunch_tick, which
        admits it like any other. If the coordinator can't or may not relaunch it, its session is asked to. -> the job"""
        # Only taken to be gone (silent, no process on record): nothing proves that its first copy has stopped, and resume_cmd
        # would start a second one beside it. If its session is there, that one looks and relaunches it. With nobody there the
        # first Resume only asks; the second one is the user's word that the old run is gone.
        ghost = j["backend"] == "mac" and bool(j.get("presumed_gone")) and not j["pid"] and self._group_state(j["id"]) is None
        live = not self._session_quiet(j)
        here = j["backend"] == "mac" and bool(j["resume_cmd"]) and ALLOW_RELAUNCH
        if ghost and here and not live and not j.get("relaunch_confirm"):
            return self._job_update(j, {"relaunch_confirm": 1, "reason": CONFIRM_STOPPED},
                                    "'%s' was taken to be gone because it went silent; nothing confirms that it has stopped, "
                                    "and its session is not there to ask. Check that the old run is not still going, then "
                                    "press Resume again to relaunch it" % j["label"], level="warn", source=src_)
        waits = dict(base, state="resuming", relaunch_confirm=0, relaunch_wait=1, relaunch_lease=None, resume_owed=0)
        launch = int(j.get("launch_gen") or 0) + 1      # every Resume is a launch of its own: only the latest one counts
        note = {"actor": why, "src": src_, "key": None}
        if here and not (ghost and live):
            waits["presumed_gone"] = 0
            note["private"] = j["reason"] == "heat"     # (its lines stay on the Mac, also the ones written after it has waited)
        elif j["backend"] == "kaggle" and j["resume_cmd"]:
            waits.update(reason=None, launch_gen=launch)            # (checked again right before the push: kaggle_push)
        else:
            off = j["backend"] == "mac" and bool(j["resume_cmd"]) and not ALLOW_RELAUNCH
            # ("user" is "paused by you", which is over. "guard" stays: `loadcap report` counts how the command ended)
            reason = RELAUNCH_OFF if off else None if j["reason"] == "user" else j["reason"]
            j = self._job_update(j, dict(base, state="needs_relaunch", relaunch_confirm=0, launch_gen=launch,
                                         relaunches=int(j.get("relaunches") or 0) + 1, reason=reason),
                                 "'%s' needs an agent session to relaunch it (%s)" % (
                                     j["label"], "Colab notebook" if j["backend"] == "colab" else
                                     "relaunch from the coordinator is off (LOADCAP_ALLOW_RELAUNCH)" if off else
                                     "it was only taken to be gone: its session has to check that the old run has stopped"
                                     if ghost and j["resume_cmd"] else "no resume command"),
                                 source=src_)
            self.outbox(j["session_id"], "command", {"kind": "relaunch", "job_id": j["id"], "label": j["label"],
                                                     "backend": j["backend"], "launch_gen": launch, "at": now()})
            self.release_job_leases(j["id"], "job stopped")     # nothing runs until a session relaunches it
            return j
        self._job_update(j, waits)
        self._relaunch_why[j["id"]] = note
        self.relaunch_tick(only=j["id"])
        return self.job(j["id"])

    def stop_after_save(self, jid):
        """"Stop after next save" (the column and command kind keep their old name for older clients). client.py acts on it itself;
        any other Mac job is stopped by the coordinator as soon as it reports a newer save (progress)."""
        j = self.job(jid)
        self._refuse_over(j)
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

    def cancel(self, jid):
        j = self.job(jid)
        if j["state"] == "finished":
            return self.control(j)
        self._refuse_over(j)
        self.pending_kaggle.discard(jid)
        quiet = self._silent_for(j, auto=False)
        if j["exited"] or j["released"] or j["state"] == "needs_relaunch" or self._proc_stopped(j) or self.reporterless(j) \
                or (quiet is not None and quiet >= SILENT_S):
            # nothing is there that could confirm: finished at once. Its session is told through the command below (and a cloud
            # job that is there after all gets 410 from the relay)
            if not self._lingering(j):      # (a process that stays after it exited keeps it until it has gone: check_jobs)
                self.release_job_leases(jid, "job cancelled")     # same as a job that reports 'finished'
            j = self._job_update(j, dict(self._ended_before(j), state="finished", end_reason="cancelled", cancel_requested=1,
                                         relaunch_wait=0, relaunch_lease=None, resume_owed=0), "'%s' cancelled" % j["label"], source="user")
            self._relaunch_why.pop(jid, None)
        elif j["backend"] == "mac" and not j.get("pid_self") and (
                self._authority(j)[0] == "group" or self.plain_run(j) and jid in self.groups):
            # A plain command cannot act on the cancel flag. Stop waits for the whole group to exit, even
            # when it can only watch the workers after a restart. _land_user_stop then sees cancel_requested.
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

    @staticmethod
    def _ended_before(j):
        """A command that was stopped before has ended then: its entry can stay for days before somebody removes it."""
        return {"ended_at": j["paused_at"]} if j["state"] == "paused" and j["exited"] and j["paused_at"] and j["waiter_pid"] else {}

    def pause_all(self):
        jobs = self.active_jobs()
        self.refuse_pause([j for j in jobs if j["backend"] == "mac"])
        for j in jobs:
            self.request_pause(j["id"], "user")
        return {"ok": True, "jobs": len(jobs), "direct": sum(map(self.runs_directly, self.db.q("SELECT * FROM jobs WHERE state='running'")))}

    def resume_all(self):
        n = 0
        for j in self.db.q("SELECT * FROM jobs WHERE state IN ('paused','pausing','needs_relaunch')"):
            if not self.stopped_for_good(j):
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

    def nobody_waits(self, l):
        """Has the `loadcap run` that waits for this queued lease verifiably ended? Then _reap_waiters ends its job soon."""
        j = l["job_id"] and self.job(l["job_id"], must=False)
        return bool(j) and self._run_gone(j)

    @staticmethod
    def _run_gone(j):
        """No command is known, and the `loadcap run` that would start it has verifiably ended."""
        return j["waiter_pid"] is not None and not (j["pid"] or j["state"] == "finished" or j["exited"] or j["relaunch_wait"]) and \
            waiter_gone(j["waiter_pid"], j["waiter_birth"])

    def _reap_waiters(self):
        """A `loadcap run` that was killed (kill -9) before it had started its command: nobody will start it, so its job
        ends and its lease goes to the next one. Only when that process has verifiably ended, and at two looks in a row:
        what it said last ("started, pid 123") may still be on its way. If it can't be heard, there is a file (_unheard).
        A command that runs outside the queue goes on without its `loadcap run`: that job ends with the command."""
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
        for j in self.db.q("SELECT * FROM jobs WHERE id IN (SELECT job_id FROM leases WHERE status='granted') AND waiter_pid IS NOT NULL "
                           "AND pid IS NULL AND (state='finished' OR exited=1)"):
            if self.may_start(j) and waiter_gone(j["waiter_pid"], j["waiter_birth"]):       # (cancelled or stopped just before)
                gone.add(j["id"])
        for jid in gone & self._waiters_gone:
            began = self._unheard(self.job(jid))
            if began:
                continue
            j = self.job(jid)
            self.wont_start(j)
            if j["state"] == "finished" or j["exited"] or self._take_ending(jid):
                continue
            if began is False or jid in self._ended_away or self.runs_directly(j):      # (it may have started its command while nobody was there to be told)
                self._end_unknown(j)
                continue
            self._job_update(j, {"state": "finished", "end_reason": "cancelled", "exited": 1, "exit_after_save": 0, "stop_after_epoch": 0},
                             "'%s' was dropped: its `loadcap run` was killed before the command started" % j["label"],
                             frees="its loadcap run was killed")
        self._waiters_gone = gone

    def _unheard(self, j):
        """Its `loadcap run` was killed before we knew the command, but had it started one? It leaves word of that in a file.
        -> None: no. True: that runs, and is known from here on. False: it has ended."""
        who = None if j["pid"] else run_endings.running(ENDINGS_DIR, j["id"])
        if who is None:
            return None
        if waiter_gone(*who):
            run_endings.remove(ENDINGS_DIR, j["id"], run_endings.BEGUN)
            return False
        self._ended_away.discard(j["id"])
        self.progress(j["id"], {"pid": who[0], "self_pid": True, "self_pgid": True, "step": 0})
        return self.job(j["id"])["pid_started"] is not None         # (None: it has ended just now)

    # ------------------------------------------------------------------ how a `loadcap run` command ended
    @staticmethod
    def _run_start(j):
        """When the command of a `loadcap run` was started (unix time), or None: not yet, never, or not known."""
        if j.get("waiter_pid") is None or not j["pid"] or j.get("relaunches"):
            return None
        return j.get("started_at") or j.get("pid_started")      # (the second: a row from before the first was recorded)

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
        end = note["end_reason"]
        newer = j.get("pid_started") is not None and j["pid"] != note["pid"] and \
            (j.get("started_at") or j["pid_started"]) > note["ended_at"]
        owed = end != "done" and j.get("resume_owed") and j["desired"] == "running"
        if j["backend"] != "mac" or newer or owed:
            run_endings.remove(ENDINGS_DIR, jid)        # started again since then, or about to be (Resume after a Stop)
            return False
        if end == "done" or not self._user_stop_over(j):        # (that is why it ended)
            self._stops.pop(jid, None)
            # "wrapper": a job that was stopped stays as it is. Not one that was only taken for crashed
            crashed = j["state"] == "needs_relaunch" and j["desired"] == "running" and self.plain_run(j)
            was = j["state"], j["end_reason"]
            self.report_state(jid, dict(note, state="finished", exited=True, wrapper=j["state"] == "finished" or (
                end in ("done", "failed", "stopped") and not crashed), pid=None))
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
        why = run_endings.DIRECT_UNKNOWN if self.runs_directly(j) else ENDED_UNSEEN if j["id"] not in self._ended_away else \
            ENDED_WAITING if not j["pid"] and self._lease_queued(j) else ENDED_AWAY
        self._job_update(j, dict(ENDED, state="finished", end_reason="unknown", reason=why, resume_owed=0), "'%s' %s" % (j["label"], why), level="warn")
        self._stops.pop(j["id"], None)
        self._missed.pop(j["id"], None)
        self.release_job_leases(j["id"], "job finished")

    def _correct_old_ends(self):
        """At a start: 0.4.0 and older said "needs relaunch" of every `loadcap run` command that had ended unseen."""
        for j in self.db.q("SELECT * FROM jobs WHERE state='needs_relaunch' AND desired='running' AND waiter_pid IS NOT NULL "
                           "AND reason IS NULL AND COALESCE(presumed_gone,0)=0"):
            if self.plain_run(j) and self._liveness(j) == "dead":
                self._end_unknown(j)

    def _relaunch_ended(self, j, code):
        """A `loadcap run` command that Resume had started again has ended by itself. Nobody else can say how: the coordinator is its
        parent. -> False: not such a job, or somebody wanted it to stop."""
        if not self._no_reports(j) or j["desired"] != "running" or j["cancel_requested"] or j["id"] in self._stops or \
                j.get("resume_owed") or j.get("relaunch_wait"):
            return False
        end = {"state": "finished", "exited": True, "end_reason": "failed" if code else "done"}
        if code == run_memory.EXIT and j["max_ram"]:
            end["reason"] = "ended at its memory limit of %s" % run_wait.memory(j["max_ram"])
        self.report_state(j["id"], end)
        return True

    def _ending_expected(self, j):
        """It ran in an agent's sandbox, and how it ended becomes known a moment later than that it did."""
        if j["id"] not in self.sandbox_jobs:
            return False
        self.sandbox_jobs[j["id"]] = self.sandbox_jobs[j["id"]] or now()
        return now() - self.sandbox_jobs[j["id"]] < SANDBOX_END_S

    def _awaits_ending(self, j):
        """Its `loadcap run` is still there: it says in a moment how the command ended."""
        missed = self._missed.setdefault(j["id"], now())
        return now() - missed < SANDBOX_END_S and not waiter_gone(j["waiter_pid"], j["waiter_birth"])

    def _ended_with_its_run(self, j):
        """Was its `loadcap run` killed, and with it the command? Windows ends that itself, so nobody is left who could say it, as
        run_guard.py does elsewhere. Not known of one that ended while we were away, or that had gone on alone (without a Job Object)."""
        return system.WINDOWS and j["id"] not in self._ended_away and j["id"] not in self._unwaited_seen and not self.runs_directly(j) and \
            waiter_gone(j["waiter_pid"], j["waiter_birth"])

    def _freeze_stuck(self, j, group=False):
        """A job that has not confirmed its Pause for PAUSING_FREEZE_S is frozen, so that it stops burning CPU. group: its process
        group is there."""
        if j["state"] != "pausing" or j["desired"] != "paused" or j["id"] in self._frozen or j["exit_after_save"] or \
                now() - (j["updated_at"] or 0) < PAUSING_FREEZE_S:
            return
        kind, pid, started = self._authority(j)
        if kind is not None and self._freeze_job(j, kind, pid, started, beside=self._beside("pid", pid) if kind == "pid" and not group else ()):
            self._job_update(j, {"state": "paused", "paused_at": now()},
                             "'%s' did not confirm pause within %d s; frozen in place (checkpoint pending)" % (j["label"], PAUSING_FREEZE_S), level="warn")

    def _ended_silently(self, j, how, resumed, later="", actor=None, **fields):
        """The job's process has gone without a last report. resumed: when Resume was pressed, if it is owed one (then the job
        is relaunched now); later: what is said instead of "Resume relaunches it"."""
        ck, owed = j["last_checkpoint_at"], j.get("resume_owed") and j["desired"] == "running"
        self._job_update(j, dict(fields, state="needs_relaunch", exited=1), "'%s' %s (process gone); last checkpoint %s. %s" % (
            j["label"], how, "%d min ago" % ((now() - ck) / 60) if ck else "never",
            "It is relaunched: Resume was pressed %s." % resumed if owed else later or "Resume relaunches it."), level="warn", frees="job stopped")
        if owed:
            self.request_resume(j["id"], actor="Resume was pressed %s" % (actor or resumed))

    def killed_tick(self):
        """Twice a second while commands run: has a `loadcap run` been killed, and has all of its command ended too? Its place is for the
        next one then, and check_jobs comes only every 6 seconds. -> does any command run?"""
        seen, t = self._killed, now()
        # (state != 'finished': as in unwaited_tick. pid_exists costs nothing; a number that is still taken is for check_jobs)
        jobs = self.db.q("SELECT * FROM jobs WHERE waiter_pid IS NOT NULL AND pid IS NOT NULL AND state != 'finished' AND "
                         "state != 'needs_relaunch' AND COALESCE(exited,0)=0 AND COALESCE(relaunch_wait,0)=0")
        self._killed = {j["id"]: seen.get(j["id"], t) for j in jobs
                        if not psutil.pid_exists(j["waiter_pid"]) and self.plain_run(j) and not self.runs_directly(j) and
                        j["id"] not in self._stops and j["id"] not in self.sandbox_jobs and not j.get("resume_owed") and self._proc_stopped(j)}
        for jid, since in self._killed.items():
            if system.WINDOWS or not 0 <= t - since < KILLED_SAID_S:
                self._end_untold(self.job(jid))
        return bool(jobs)

    def _end_untold(self, j):
        """The command of a `loadcap run` has ended, and that one is not there to say how."""
        if self._take_ending(j["id"]):
            return
        if self._ended_with_its_run(j):
            self.report_state(j["id"], {"state": "finished", "exited": True, "end_reason": "stopped", "reason": run_endings.KILLED,
                                        "wrapper": True})
        else:
            self._end_unknown(j)

    def check_jobs(self):
        """Detect Mac job processes that died without saying so."""
        self.take_endings()
        groups = {jid: self._group_state(jid) for jid in list(self.groups)}
        self._reap_waiters()
        self._linger_tick()
        nested.tick(self)
        for j in self.active_jobs(cloud=False):
            code = self._codes.pop(j["id"], None)
            if j["exited"] or j["state"] == "needs_relaunch" or code is not None and self._relaunch_ended(j, code):
                continue
            if j["state"] == "resuming" and now() - (j["updated_at"] or 0) < 60 and not j.get("resume_owed"):
                continue
            if groups.get(j["id"]) in ("alive", "unknown"):         # a member of its group still runs (and holds its memory)
                self._refreeze(j)
                self._freeze_stuck(j, group=True)
                continue
            alive = self._alive(j)
            if alive:
                self._freeze_stuck(j)
            if alive is not False or self._user_stop_over(j) or self._ending_expected(j):
                continue                        # (one that cannot be inspected is left alone)
            # (code: one that Resume had started again. None: by the coordinator before this one, so nobody hears its exit code)
            if self._no_reports(j) and code is None and not (j.get("resume_owed") and j["desired"] == "running"):
                if j["id"] in self.sandbox_jobs or not self._awaits_ending(j):
                    self._end_untold(j)
            else:
                self._ended_silently(j, "stopped unexpectedly", "while it was being force-stopped")
        self.unwaited_tick()
        self.check_silent()
