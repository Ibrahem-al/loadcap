"""What jobs report: state changes and progress, resume checks, relay drains and silent jobs."""
import math

from ..run_endings import DIRECT_REASON
from .config import (DRAIN_FRESH_S, END_REASONS, JOB_STATES, KAGGLE_FIRST_REPORT_S, NO_CHECKPOINT, OLDER_CHECKPOINT,
    PAUSE_REASONS, RESUME_LOSS_S, SILENT_S, STALE_EXPIRE_S)
from ..process_id import known
from .procs import (now, proc_started)
from .validate import (ApiError, fnum, text)


class ProgressMixin(object):
    """What jobs report: state changes and progress, resume checks, relay drains and silent jobs."""

    def release_job_leases(self, jid, why):
        """A job that no longer runs (exited, runtime released, crashed, cancelled) holds nothing."""
        for l in self.db.q("SELECT id FROM leases WHERE job_id=? AND status IN ('granted','queued')", (jid,)):
            self.release_lease(l["id"], why=why)

    @staticmethod
    def _ended_at(j, b):
        """When a command ended whose `loadcap run` reports it now: its report may have had to wait for an answer."""
        ago = fnum(b.get("ended_s_ago")) if b.get("wrapper") else None
        return max(j["created_at"], now() - ago) if ago and ago > 0 else now()

    def _runs_without_us(self, j, child):
        """`loadcap run` got no answer and runs its command (child: which process) directly, or is about to (None). The job
        goes on and holds nothing. One that the user has ended meanwhile stays ended if the command has not been started:
        `loadcap run` reads that in the answer. If it has, the job was never over."""
        over = j["state"] == "finished" or (j["desired"] == "paused" and j["reason"] == "user")
        if over and (not child or j["end_reason"] not in (None, "cancelled", "unknown")):
            return j
        (pid, _born), f, note = known(child), {}, None
        if not self.runs_directly(j):
            f = {"state": "running", "desired": "running", "reason": DIRECT_REASON, "exited": 0, "exit_after_save": 0,
                 "cancel_requested": 0, "end_reason": None}
            note = "'%s' %s" % (j["label"], DIRECT_REASON)
            if over:
                note += ". It was %s too late: the command had been started" % ("stopped" if j["state"] == "paused" else "ended")
        if pid:
            f.update(pid=pid, pid_started=proc_started(pid), pid_self=0)
        if f:
            j = self._job_update(j, f, note, level="warn")
        if note:
            self.release_job_leases(j["id"], "its command runs outside the queue")
        return j

    def _made_private(self, j):
        """A training script in `loadcap run` says private=True: the job is there already, as a public one. The session
        that `loadcap run` made for this one command shows the same label and becomes private too; an agent's own doesn't."""
        self.db.update("jobs", "id", j["id"], {"private": 1})
        self.db.x("UPDATE sessions SET private=1 WHERE id=? AND substr(task,1,200)=? AND NOT EXISTS (SELECT 1 FROM jobs WHERE session_id=? "
                  "AND id != ?)", (j["session_id"], j["label"], j["session_id"], j["id"]))
        return self.job(j["id"])

    def report_state(self, jid, b, via_relay=False):
        j = self.job(jid)
        if isinstance(b, str):
            b = {"state": b}
        if not isinstance(b, dict):
            raise ApiError(400, "expected a state name or an object with a state")
        st = b.get("state")
        if st not in JOB_STATES:
            raise ApiError(400, "state must be one of %s" % sorted(JOB_STATES))
        if b.get("private") is True and not j["private"]:
            j = self._made_private(j)
        self.learn_report(jid, b)
        if b.get("direct") and not via_relay and j.get("waiter_pid") is not None:
            j = self._runs_without_us(j, b.get("child"))
            if st != "finished":
                return self.control(j)
        if j["state"] == "finished":
            # finished is final: a duplicate 'finished' (client.py sends it twice) or a late report must
            # not repeat the event or reopen the job. A 'running' report reopens it only when it means
            # that the job was started again on this Mac: a local report (nothing the relay had
            # buffered), for a Mac job, and not from the very process that had finished it.
            again = st == "running" and not via_relay and j["backend"] == "mac"
            if again and b.get("pid") and j["pid"] and int(fnum(b["pid"], 0) or 0) == int(j["pid"]) and \
                    j.get("pid_started") is not None and proc_started(j["pid"]) == j["pid_started"]:
                again = False
            if st == "finished" and b.get("wrapper") and not via_relay and j["end_reason"] == "unknown" and \
                    b.get("end_reason") in ("done", "failed", "not_started"):
                # how it ended was not known; now its `loadcap run` has said so after all, right when it ended
                j = self._job_update(j, {"end_reason": b["end_reason"], "reason": text(b.get("reason"), 200) if b.get("reason") else None,
                                         "run_s": self._run_seconds(j, b), "ended_at": self._ended_at(j, b)},
                                     "'%s' finished (%s), as is known now" % (j["label"], b["end_reason"]))
            if not again:
                return self.control(j)
        if st == "finished" and not via_relay and b.get("end_reason") == "cancelled" and j["backend"] == "mac" and j["exited"] and \
                j["state"] == "paused" and j["reason"] == "user" and not j["pid"] and not j["cancel_requested"]:
            # The user stopped it while it waited, so its `loadcap run` ends without having started the command: that is
            # no Cancel. It stays paused, as one that was stopped later does
            return self.control(j)
        if st == "finished" and not via_relay and b.get("wrapper") and j["backend"] == "mac" and \
                j["exited"] and j["state"] in ("paused", "needs_relaunch"):
            # `loadcap run` wrapper reporting command exit after the job already landed paused/needs_relaunch
            # (e.g. hybrid `loadcap run -- python train.py` using client.py, or wrapper POST arriving after _stops_tick)
            return self.control(j)
        r_stop = self._stops.get(jid)
        if st == "finished" and not via_relay and b.get("wrapper") and r_stop is not None and \
                r_stop["stage"] in ("term", "kill") and j.get("resume_owed") and j["desired"] == "running":
            # Stop then Resume on an `loadcap run` job: wrapper's exit report must trigger the owed relaunch, not finish it
            if self._stop_gone(j, r_stop):
                self._stops_tick(False)
            else:
                self.db.update("jobs", "id", jid, {"last_progress_at": now()})
            return self.control(self.job(jid))
        if st in ("finished", "needs_relaunch") and not via_relay and r_stop is not None and r_stop.get("force_now") and \
                r_stop["stage"] in ("term", "kill") and j["reason"] == "user" and \
                j["desired"] == "paused" and not j["exited"]:
            # Wrapper (`loadcap run`) saying "finished", or plain client.py saying "needs_relaunch" on immediate SIGTERM
            # during a user Stop / Stop after next save: land paused with RAM freed once the process/group is gone.
            if self._stop_gone(j, r_stop):
                self._stops.pop(jid, None)
                self._land_user_stop(j)
            else:
                self.db.update("jobs", "id", jid, {"last_progress_at": now()})
            return self.control(self.job(jid))
        j = self._heard(j, b, st)
        gone = bool(b.get("exited") or b.get("released"))
        if st == "paused" and gone and j["backend"] != "mac" and j["released"] and j["desired"] == "running" \
                and j["state"] in ("resuming", "needs_relaunch"):
            # the same release reported again (the relay delivers at least once): its relaunch is
            # already under way, a second one must not be started
            return self.control(j)
        f = {"state": st, "last_progress_at": now(), "reported": 1}
        note = None
        if b.get("pid") and not via_relay:
            f.update(self._pid_fields(j, b))
        if not via_relay and j["backend"] == "mac" and self.clean_cwd(b.get("cwd")):
            f["cwd"] = b["cwd"]         # an attaching process says where it was started: a relaunch runs there
        cloud = j["backend"] != "mac"
        # (a cloud job waiting to be relaunched: its new runtime read the control doc before the Resume
        # had reached the relay, holds at start and says 'paused' through the relay. That report used to
        # count as a new pause: desired went back to paused, was pushed to the relay, and the relaunched
        # job stopped again. A relayed report that is not the end of a runtime never takes a Resume back.)
        # (stopped_saved: client.py honouring "Stop after next save" reports paused + exited while desired is still
        # running: that is the user's own stop, not a pause overtaken by a Resume)
        stopped_saved = st == "paused" and bool(j["stop_after_epoch"]) and gone and b.get("reason") in (None, "user")
        if st == "paused" and j["desired"] == "running" and not stopped_saved and not j["cancel_requested"] and \
                not (cloud and b.get("reason") == "sleep") and \
                (j["state"] in ("resuming", "running") or
                 (cloud and via_relay and not gone and j["state"] == "needs_relaunch")):
            # stale: the job paused, but a resume arrived meanwhile; it will see desired=running next poll
            if b.get("exited") or b.get("released"):
                lf = self._linger_fields(j, b, f)
                self.db.update("jobs", "id", jid, dict(lf, exited=1, released=1 if b.get("released") else j["released"],
                                                       state="paused", paused_at=now()))
                if lf.get("linger_since") and b.get("process_alive") is True:
                    self._linger_flag(j)
                return self.request_resume(jid, actor="resume requested while it was stopping")
            self.db.update("jobs", "id", jid, {"last_progress_at": now()})
            return self.control(j)
        if st == "paused" and gone and j["cancel_requested"]:
            # Cancel wins over a paused+exited report (e.g. Cancel pressed right as Stop after next save fired)
            f.update({"state": "finished", "end_reason": "cancelled", "exited": 1,
                      "exit_after_save": 0, "stop_after_epoch": 0, "relaunch_wait": 0, "relaunch_lease": None})
            self.pending_kaggle.discard(jid)
            if not self._linger_fields(j, b, f).get("linger_since"):
                self.release_job_leases(jid, "job cancelled")
            note = "'%s' cancelled" % j["label"]
            st = "finished"
        elif st == "paused":
            f["paused_at"] = j["paused_at"] if j["state"] == "paused" else now()
            f["desired"] = "paused"
            if j["backend"] != "mac" and b.get("reason") == "sleep" and j["desired"] != "paused":
                # a cloud job paused itself because the Mac it needs is asleep/unseen: it resumes
                # by itself once the Mac is seen again, so don't turn this into a held pause
                f["desired"] = j["desired"] or "running"
            if b.get("reason") in PAUSE_REASONS and not (j["reason"] == "user"):
                f["reason"] = b["reason"]
            elif not j["reason"]:
                f["reason"] = "user"
            if b.get("exited"):
                f["exited"] = 1
            if b.get("released"):
                f["released"] = 1
                f["exited"] = 1
            if stopped_saved:
                f.update(reason="user", desired="paused", exit_after_save=0)
            if j["state"] != "paused":
                note = "'%s' is paused (%s)%s" % (j["label"], self.reason_words(f.get("reason", j["reason"])),
                                                  "; runtime released" if b.get("released") else
                                                  "; process saved and stopped" if b.get("exited") else "; saved")
                if stopped_saved:
                    note = "'%s' stopped after its save (RAM freed); Resume relaunches it from its last save." % j["label"]
        elif st == "running":
            restarted = j["state"] == "finished"    # same label + checkpoint dir started again
            f.update({"exited": 0, "released": 0, "running_since": now(), "relaunch_wait": 0, "linger_since": None})
            if j["desired"] == "paused" and not restarted:
                # a pause is still requested (the report was sent just before the process saw it, or a
                # relaunched process is attaching): keep the request, its reason and exit_after_save.
                # The process pauses at its next step and then reports 'paused'. A frozen one is paused: it takes no
                # step, so this was sent before it was frozen, or by somebody else.
                f["state"] = j["state"] if jid in self._frozen and f.get("pid") in (None, j["pid"]) else "pausing"
            else:
                f.update({"reason": None, "exit_after_save": 0, "desired": "running"})
                if restarted:   # otherwise the old cancel/stop request would end the new run at once
                    # (and the finished run's last step is not what this one is expected to resume from)
                    f.update({"cancel_requested": 0, "stop_after_epoch": 0, "end_reason": None, "step": 0,
                              "fresh_pending": 0, "fresh_start": 0, "older_pending": 0, "accept_older": 0})
                if j["state"] != "running":
                    note = "'%s' is running" % j["label"]
        elif st == "finished":
            er = b.get("end_reason") if b.get("end_reason") in END_REASONS else "done"
            f.update({"end_reason": er, "exited": 1, "run_s": self._run_seconds(j, b, er)})
            f["ended_at"] = self._ended_at(j, b)
            if isinstance(b.get("reason"), str) and b["reason"].strip():
                f["reason"] = text(b["reason"].strip(), 300)
            elif self.runs_directly(j):
                f["reason"] = None
            elif er == "refused":
                refused = self.db.one("SELECT reason FROM leases WHERE job_id=? AND status='refused' "
                                      "ORDER BY created_at DESC, rowid DESC LIMIT 1", (jid,))
                f["reason"] = (refused or {}).get("reason")
            self.pending_kaggle.discard(jid)
            if not self._linger_fields(j, b, f).get("linger_since"):
                self.release_job_leases(jid, "job finished")
            why = ": " + f["reason"] if er == "failed" and f.get("reason") else ""
            note = {"refused": "'%s' was refused and did not run", "not_started": "'%s' could not be started",
                    "unknown": "'%s' ended, and how is not known"}.get(er, "'%%s' finished (%s" % er) % j["label"]
            note += "" if er in ("refused", "not_started", "unknown") else why + ")"
        elif st == "needs_relaunch":
            f["exited"] = 1
            note = "'%s' needs relaunch" % j["label"]
        if (st == "paused" and gone) or st == "finished":
            # its process has ended: a "Stop after next save" still on record must not stop the relaunch at once
            f["stop_after_epoch"] = 0
        self.resolve_flags(job_id=jid, rule="checkpoint") if st in ("paused", "finished") else None
        if st == "running":
            self.resolve_flags(job_id=jid, rule="lingering")
        else:
            f.update(self._linger_fields(j, b, f))
        j = self._job_update(j, f, note)
        if f.get("linger_since") and b.get("process_alive") is True:
            self._linger_flag(j)
        if (st == "needs_relaunch" or (st == "paused" and gone)) and not f.get("linger_since"):
            self.release_job_leases(jid, "job stopped")      # its process or runtime is gone
        if st == "needs_relaunch" and j.get("resume_owed") and j["desired"] == "running" and j["backend"] == "mac":
            # the user pressed Resume after the guard's SIGTERM had been delivered: that Resume is
            # honoured now, with one relaunch (through admission, once this process has really exited)
            return self.request_resume(jid, actor="Resume was pressed while it was being force-stopped")
        if st == "paused" and gone and j["backend"] != "mac" and j["desired"] == "running" and \
                (self.mac_awake or not (j["needs_mac"] or self.settings()["pause_cloud_on_sleep"])):
            # a cloud job that paused itself while the Mac slept has now released its runtime, but the
            # Mac is awake again (the report was still in the relay's buffer when it woke) or the job
            # never had to wait for it: nothing will poll for "running" any more, so relaunch it now
            return self.request_resume(jid, actor="its runtime was released while it waited for the Mac")
        return self.control(j)

    def progress(self, jid, b, via_relay=False):
        j = self.job(jid)
        done = j["state"] == "finished"     # a late report: its numbers are kept, nothing else changes
        back = bool(j.get("presumed_gone")) and not done
        if back:
            j = self._heard(j, b, b.get("state"))
        f = {"last_progress_at": now(), "reported": 1}
        for k in ("step", "total_steps"):
            if fnum(b.get(k)) is not None:
                f[k] = int(fnum(b[k]))
        for k in ("epoch", "last_checkpoint_at", "compute_s", "vram_pct"):
            if fnum(b.get(k)) is not None:
                f[k] = fnum(b[k])
        if b.get("pid") and not via_relay and not done:
            f.update(self._pid_fields(j, b))
        hold = False
        if not done:
            rate = self._step_rate(j, f, via_relay)
            if rate:
                f["step_rate"] = rate
            here = not (b.get("exited") or b.get("released"))       # the reporting runtime or process is there
            if fnum(b.get("resumed_from_step")) is not None:
                hold = self._check_resume(j, int(fnum(b["resumed_from_step"])), present=here)
            held = hold or j.get("fresh_pending") or j.get("older_pending")
            if held and here and (j["exited"] or j["released"]) and b.get("state") not in ("finished", "needs_relaunch"):
                # A runtime that reports while its job is held is the one waiting for the user's word: it is
                # present, whatever the runtime before it left on record. Resume then answers it through the
                # control doc (fresh_start / accept_older) instead of launching a second one beside it.
                f.update(exited=0, released=0, relaunch_wait=0, waiting_since=None)
            if hold or (held and f.get("step") is not None and f["step"] < (j["step"] or 0)):
                # the last known step stays, also through the held process's own reports: it is what the
                # job is expected to resume from, until the user says that a fresh start (or the older
                # checkpoint) is wanted
                f.pop("step", None)
            elif (j.get("fresh_start") or j.get("accept_older")) and f.get("last_checkpoint_at", 0) > (j["last_checkpoint_at"] or 0):
                f.update(fresh_start=0, accept_older=0)     # it has a checkpoint of its own now
            if j["backend"] != "mac" and f.get("step") is not None and f["step"] != j["step"]:
                # the control doc at the relay carries expected_step, which a relaunched runtime reads:
                # refreshed when the step moves, at most every 10 minutes per job
                sent = self._doc_step.get(jid)
                if sent is None or now() - sent[1] > 600:
                    self._doc_step[jid] = (f["step"], now())
                    self.relay_dirty.add(jid)
        if f.get("last_checkpoint_at", 0) > (j["last_checkpoint_at"] or 0):
            # only a NEW checkpoint clears the "no checkpoint for 15 min" flag: client.py repeats the old
            # time in every report, which used to clear the flag 3 s after it was raised
            self.resolve_flags(job_id=jid, rule="checkpoint")
        # "Stop after next save" (stop_after_epoch): a genuinely NEW save has landed. client.py acts on it itself
        # (it reports paused + exited right after its save; report_state clears the request then; an older
        # client.py still stops at its epoch end), so only a Mac job that is not client.py is stopped from here.
        new_save = f.get("last_checkpoint_at") is not None and f["last_checkpoint_at"] > (j["last_checkpoint_at"] or 0)
        stop_saved = (not done and not hold and bool(j["stop_after_epoch"]) and new_save and j["backend"] == "mac"
                      and not (j.get("pid_self") or f.get("pid_self")) and j["state"] in ("running", "resuming")
                      and b.get("state") in (None, "running") and not b.get("exited") and not b.get("paused"))
        if stop_saved:
            f["stop_after_epoch"] = 0
        self.db.update("jobs", "id", jid, f)
        if isinstance(b.get("metrics"), dict):
            run = b.get("run") or j["label"]
            for name, value in b["metrics"].items():
                self.insert_metric({"session_id": j["session_id"], "tab_id": j["tab_id"], "job_id": jid,
                                    "run": run, "step": f.get("step", j["step"]), "name": name, "value": value,
                                    "source": "agent", "private": bool(b.get("private"))})
        if hold:
            # (its state was set by _check_resume; whatever this report says about running is void)
            self.changed()
            return self.control(self.job(jid))
        if stop_saved:
            # right after the save: a process group/pid the coordinator may signal is stopped cleanly (SIGTERM +
            # SIGCONT, RAM freed) and lands in paused (reason user, exited: _land_user_stop); a cooperative job
            # (a peer throttler, a bridge script) is asked to save and stop by whoever holds it
            if self._authority(self.job(jid))[0] is not None:
                self.request_stop(jid, reason="user")
            else:
                self.request_pause(jid, reason="user", exit_after_save=True)
            self.changed()
            return self.control(self.job(jid))
        if done:
            # No progress report changes a finished job: not its state, not the process on record. (A late
            # 'running' report from the process that had just been cancelled used to reopen the job here,
            # because the pid was dropped on the way to report_state.) Only POST /jobs/{id}/state running
            # from a new attachment starts a finished job again.
            self.changed()
            return self.control(self.job(jid))
        if f.get("vram_pct") and f["vram_pct"] > 90:
            self.flag("vram", "%s|vram" % jid, "VRAM above 90%% (%.0f%%) on '%s'" % (f["vram_pct"], j["label"]),
                      session_id=j["session_id"], job_id=jid, tab_id=j["tab_id"])
        if j["desired"] == "running" and not b.get("paused") and not b.get("state") and \
                (j["state"] == "resuming" or (back and j["state"] == "needs_relaunch")):
            return self.report_state(jid, {"state": "running"}, via_relay=via_relay)
        if back and j["state"] == "paused" and j["desired"] == "paused" and not j["exited"] and \
                b.get("state") in (None, "running") and not b.get("paused"):
            # its pause was completed for it while it was silent, and it is still training: it pauses
            # when it reads its control state, and says so then
            self._job_update(j, {"state": "pausing"})
            return self.control(self.job(jid))
        new_flags = (b.get("released") and not j["released"]) or (b.get("exited") and not j["exited"])
        if b.get("state") in JOB_STATES and (b.get("state") != j["state"] or new_flags):
            # (the pid goes along: report_state needs it to tell which process is reporting)
            return self.report_state(jid, {k: b[k] for k in ("state", "reason", "exited", "released", "end_reason",
                                                             "pid", "self_pid", "process_alive") if k in b}, via_relay=via_relay)
        self.changed()
        return self.control(self.job(jid))

    def _step_rate(self, j, f, via_relay):
        """The job's recent speed in steps per second, from this report and the one before (a moving
        average), or None when the two say nothing about it. Seconds of compute when the job counts
        them (client.py does); else the time between two local reports (relayed ones arrive in batches)."""
        new, old = f.get("step"), j["step"]
        if new is None or old is None or new <= old:
            return None
        dt = None
        if f.get("compute_s") is not None and j["compute_s"] is not None and f["compute_s"] > j["compute_s"]:
            dt = f["compute_s"] - j["compute_s"]
        elif not via_relay and j["state"] == "running" and j["last_progress_at"]:
            dt = now() - j["last_progress_at"]
        if not dt or not 0.2 <= dt <= 900:
            return None
        inst = (new - old) / dt
        return inst if not j.get("step_rate") else 0.7 * j["step_rate"] + 0.3 * inst

    def _restore_floor(self, j):
        """The lowest step a relaunch may resume from without losing more than RESUME_LOSS_S of work at the
        job's recent rate (steps per second of compute, else the average over its whole compute time), or
        None when that is unknown. _check_resume holds a job below it; the control docs carry it as
        min_restore_step (min_restore_step), so that client.py holds before its first step by itself."""
        last = int(j["step"] or 0)
        if last <= 0:
            return None
        rate = j.get("step_rate") or (last / j["compute_s"] if (j["compute_s"] or 0) > 0 else None)
        if not rate or rate <= 0:
            return None
        return max(0, int(math.ceil(last - rate * RESUME_LOSS_S)))

    def min_restore_step(self, j):
        """The lowest checkpoint step the job may resume from without the user's OK (15 minutes of work
        at its rate, below the last known step), or None: unknown, or the user has already said yes to an
        older checkpoint (accept_older) or to a fresh start (fresh_start)."""
        if j.get("accept_older") or j.get("fresh_start"):
            return None
        return self._restore_floor(j)

    def _check_resume(self, j, at, present=True):
        """A job says which step it resumed from (client.py, in its first report after a restore). If that
        is far behind the last step the coordinator knew, the relaunch did not find the newest
        checkpoint (a Kaggle run that could not see its previous output starts at 0, or picks up an old
        file): an error flag, and the job is held until the user's Resume says that this is wanted.
        -> True: held; the report's step is not taken over (the last known step stays until then).
        present: the report comes from a runtime or process that is there (not its last word): it is
        marked present before it is held, so that Resume answers it instead of launching another one."""
        last = int(j["step"] or 0)
        if at < 0 or last <= 0 or at >= last:
            return False
        if at == 0 and j.get("fresh_start"):
            return False                # the user said it may start over
        rate = j.get("step_rate") or (last / j["compute_s"] if (j["compute_s"] or 0) > 0 else None)
        lost = (last - at) / rate if rate else None
        floor = self._restore_floor(j)  # (the same line as the control docs' min_restore_step, so both sides agree)
        if at != 0 and (floor is None or at >= floor):
            return False
        self.flag("resume", "%s|resume" % j["id"], "'%s' resumed from step %d, last known step %d%s" % (
            j["label"], at, last, " (about %d min of work lost)" % (lost / 60) if lost else ""),
            session_id=j["session_id"], job_id=j["id"], tab_id=j["tab_id"], cooldown=0, level="error")
        there = {"exited": 0, "released": 0, "relaunch_wait": 0} if present else {}
        if at != 0:
            # An older checkpoint than the one the job should have: held like the one below, until Resume
            # accepts it (request_resume sets accept_older and takes the older step over).
            if not j.get("older_pending") or j.get("older_step") != at:
                self._job_update(j, dict(there, state="paused", desired="paused", reason=OLDER_CHECKPOINT % (at, last, lost / 60),
                                         older_pending=1, older_step=at, accept_older=0, paused_at=now()),
                                 "'%s' resumed from an older checkpoint (step %d, last known step %d, about %d min of work "
                                 "lost): it is held instead of training on from there. Press Resume to continue from step %d"
                                 % (j["label"], at, last, lost / 60, at), level="error")
            return True
        # Nothing to resume from at all: the job is held (a current client.py waits by itself before its first
        # step; an older one pauses when it reads this) until Resume says that a fresh start is wanted.
        if not j.get("fresh_pending"):
            self._job_update(j, dict(there, state="paused", desired="paused", reason=NO_CHECKPOINT, fresh_pending=1,
                                     paused_at=now()),
                             "'%s' found no checkpoint to resume from (last known step %d): it is held instead of training "
                             "from step 0. Press Resume to start it fresh" % (j["label"], last), level="error")
        return True

    def _heard(self, j, b, st=None):
        """A report from a job whose runtime or process had been taken to be gone because it was silent
        (check_silent). Unless the report itself says that it has stopped, it is evidently there: the
        'exited'/'released' marks set for it are taken back."""
        if not j.get("presumed_gone"):
            return j
        gone = bool(b.get("exited") or b.get("released")) or st in ("finished", "needs_relaunch")
        f = {"presumed_gone": 0}
        if not gone:
            f.update(exited=0, released=0)
        self.db.update("jobs", "id", j["id"], f)
        self.resolve_flags(job_id=j["id"], rule="silent")
        if not gone:
            self.event("'%s' is reporting again (it had been silent and was taken to be gone). A lease it held "
                       "was released then: request it again" % j["label"], level="warn", session_id=j["session_id"], tab_id=j["tab_id"],
                       private=bool(j["private"]), job_id=j["id"])
        return self.job(j["id"])

    def final_drained(self, jids):
        """A complete relay drain covered these jobs and found nothing for them: a finished job among them has
        nothing left at the relay and leaves the drain population."""
        for jid in jids:
            self.db.x("UPDATE jobs SET final_drain=0 WHERE id=? AND state='finished' AND final_drain=1", (jid,))

    def drain_pass(self, ok, jobs=None):
        """app.relay_drain: one pass over the relay buffers of the live cloud jobs has ended. ok: every
        page was fetched and applied; jobs: the ids it covered (None: every cloud job that is not
        finished). Two good ones in a row that covered a job, both after its last report, mean that
        everything it had sent has arrived (_silent_for). A pass that failed, or that could not run at
        all (no relay address, no publish token), proves nothing and clears what there was: old good
        passes are no evidence for the time since."""
        if not ok:
            self.drains_ok = 0
            return
        self._drains_ok += 1
        t = now()
        for jid in (jobs if jobs is not None else [j["id"] for j in self.active_jobs(cloud=True)]):
            self._drain_seen[jid] = (self._drain_seen.get(jid) or (0, 0))[1:] + (t,)

    def _drained_since(self, j):
        """Have two complete relay drains covered this cloud job since its last report, the newer one
        recently (drains run every minute)?"""
        seen = self._drain_seen.get(j["id"])
        return bool(self._drains_ok >= 2 and seen and seen[0] > (j["last_progress_at"] or 0)
                    and now() - seen[1] <= DRAIN_FRESH_S)

    def _expected(self, j):
        """Should something be reporting for this job right now?"""
        if j["state"] == "finished" or j.get("relaunch_wait"):
            return False
        if j["exited"] or j["released"]:
            # ...a Kaggle notebook that was pushed for the current launch should come up and report
            return (j["backend"] == "kaggle" and j["state"] == "resuming" and j["desired"] == "running"
                    and int(j.get("launch_gen") or 0) > 0 and j["id"] not in self.pending_kaggle
                    and int(j.get("dispatched_gen") or 0) == int(j.get("launch_gen") or 0))
        if j["state"] == "paused" and j["backend"] != "mac":
            return True         # paused with its runtime kept warm: client.py goes on polling (and reporting) every minute
        return j["state"] in ("running", "resuming", "pausing") or bool(j["cancel_requested"])

    def _silent_for(self, j, auto=True):
        """For how many seconds a job has said nothing, or None when its silence proves nothing:
        - a Mac job with a process on record (check_jobs looks at the process itself), and a Mac job
          without one while its session is still there (it runs the job by hand and may never report).
          "Still there" means not ended for what the coordinator does by itself; when the user cancels
          (auto=False), a session that has stopped sending heartbeats (stale) no longer counts either;
        - with auto (the coordinator acts by itself): while the Mac sleeps, and for a cloud job until
          two complete relay drains in a row have covered it since the last wake and since its last
          report (_drained_since), so that nothing it sent is still on its way. No relay, no drains:
          then nothing happens by itself.
        The silence counts from the last report, from the start or resume of the job, from the end of
        its session (Mac), and, with auto, from the coordinator's own start and the last wake (Mac)."""
        last = max(j["last_progress_at"] or 0, j["running_since"] or 0, j["created_at"] or 0)
        if j["backend"] == "mac":
            if j["pid"] or self._group_state(j["id"]) is not None:
                return None
            ses = self.session(j["session_id"], must=False) if j["session_id"] else None
            # (a session that has sent no heartbeat for a day is as good as ended: its job used to be
            # "running" for good, and to keep a tripped guard tripped)
            expired = ses is not None and ses["status"] == "stale" and now() - (ses["last_heartbeat"] or 0) > STALE_EXPIRE_S
            if ses is not None and ses["status"] != "ended" and (auto or ses["status"] != "stale") and not expired:
                return None
            if ses is not None:
                last = max(last, ses["ended_at"] or 0)
        else:
            # A cloud job is started once its lease is granted: while it only has a queued one, its
            # session is doing what it should (waiting), and its silence means nothing. With a granted
            # one the silence counts from the grant. (A Kaggle re-push counts from the push, see kaggle_push.)
            held = self.db.q("SELECT status, granted_at FROM leases WHERE job_id=? AND status IN ('granted','queued')", (j["id"],))
            granted = [l["granted_at"] or 0 for l in held if l["status"] == "granted"]
            if held and not granted:
                return None
            last = max([last] + granted)
        if auto:
            if not self.mac_awake or (j["backend"] != "mac" and not self._drained_since(j)):
                return None
            last = max(last, self.started_at, (self.last_wake_at or 0) if j["backend"] == "mac" else 0)
        return now() - last

    def check_silent(self):
        """A cloud job that should be running and has sent nothing for 10 minutes has lost its runtime
        (Colab disconnected, a Kaggle session that ran out or crashed): nothing would ever confirm a
        Pause, a Resume or a Cancel for it, and it would hold its lease for good. It is marked
        needs_relaunch (exited, released), flagged, and its leases are released; Resume then relaunches
        it. A Pause that was waiting for it completes (paused, released), a Cancel finishes. The same
        for a Mac job without a pid whose session has ended. If such a job reports after all, the
        marks are taken back (_heard)."""
        for j in self.active_jobs():
            if not self._expected(j):
                continue
            quiet = self._silent_for(j)
            # (a notebook that was just pushed has to be queued, started and set up by Kaggle first)
            pushed = j["backend"] == "kaggle" and j["state"] == "resuming" and (j["exited"] or j["released"])
            if quiet is None or quiet < (KAGGLE_FIRST_REPORT_S if pushed else SILENT_S):
                continue
            cloud = j["backend"] != "mac"
            what = "runtime" if cloud else "process"
            said = "has sent nothing for %d min" % (quiet / 60)
            f = {"exited": 1, "presumed_gone": 1, "relaunch_wait": 0, "relaunch_lease": None}
            if cloud:
                f["released"] = 1
            self.pending_kaggle.discard(j["id"])
            self._relaunch_why.pop(j["id"], None)
            if j["cancel_requested"]:
                self._job_update(j, dict(f, state="finished", end_reason="cancelled", resume_owed=0),
                                 "'%s' cancelled (it %s, so its %s is taken to be gone)" % (j["label"], said, what))
                self.release_job_leases(j["id"], "job cancelled")
            elif j["state"] == "paused":
                # paused with its runtime kept warm, and the runtime has died meanwhile: whoever holds it
                # paused still does; the next Resume relaunches it, and its lease is free for others
                self._job_update(j, f, "'%s' is paused and %s: its runtime is taken to be gone. Resume relaunches it"
                                 % (j["label"], said), level="warn")
                self.release_job_leases(j["id"], "job stopped")
            elif j["desired"] == "paused":
                self._job_update(j, dict(f, state="paused", paused_at=now()),
                                 "'%s' marked paused (%s); it %s, so its %s is taken to be gone"
                                 % (j["label"], self.reason_words(j["reason"]), said, what))
                self.release_job_leases(j["id"], "job stopped")
            else:
                msg = "'%s' %s: its %s seems to be gone. Resume relaunches it" % (j["label"], said, what)
                self._job_update(j, dict(f, state="needs_relaunch"), msg, level="warn")
                self.flag("silent", "%s|silent" % j["id"], msg, session_id=j["session_id"], job_id=j["id"],
                          tab_id=j["tab_id"], cooldown=0)
                self.release_job_leases(j["id"], "job stopped")
