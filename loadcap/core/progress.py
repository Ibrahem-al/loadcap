"""What jobs report: state changes and progress, resume checks, relay drains and silent jobs."""
import math

from ..run_endings import DIRECT_REASON, KILLED, RAN_OUT
from . import nested
from .base import ENDED
from .config import (DRAIN_FRESH_S, END_REASONS, JOB_STATES, KAGGLE_FIRST_REPORT_S, NO_CHECKPOINT, OLDER_CHECKPOINT,
    PAUSE_REASONS, RESUME_LOSS_S, SILENT_S, STALE_EXPIRE_S)
from ..process_id import is_gone as waiter_gone, known
from .procs import (now, proc_started, start_time)
from .validate import (ApiError, fnum, text)


class ProgressMixin(object):
    def release_job_leases(self, jid, why):
        """A job that no longer runs (exited, runtime released, crashed, cancelled) holds nothing. But one whose command may be
        starting at this moment keeps its lease until that is known (held.py), and one that left a `loadcap run` in the
        background until that has ended (nested.py)."""
        j = self.job(jid, must=False)
        keep = j is not None and self.may_start(j)
        for l in self.db.q("SELECT id, status, nested FROM leases WHERE job_id=? AND status IN ('granted','queued')", (jid,)):
            if not (keep and l["status"] == "granted") and not nested.alive(l):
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
        if over and (not child or j["end_reason"] not in (None, "cancelled", "stopped", "unknown")):
            return j
        (pid, _born), f, note = known(child), {}, None
        if not self.runs_directly(j):
            f = {"state": "running", "desired": "running", "reason": DIRECT_REASON, "exited": 0, "exit_after_save": 0,
                 "cancel_requested": 0, "end_reason": None}
            note = "'%s' %s" % (j["label"], DIRECT_REASON)
            if over:
                note += ". It was %s too late: the command had been started" % ("stopped" if j["state"] == "paused" else "ended")
        if pid:
            started = proc_started(pid)
            f.update(pid=pid, pid_started=started, started_at=start_time(started), pid_self=0)
        if f:
            j = self._job_update(j, f, note, level="warn")
        if note:
            self.wont_start(j)          # (not with this lease)
            self.release_job_leases(j["id"], "its command runs outside the queue")
        return j

    @staticmethod
    def _runs_elsewhere(j):
        """The command of a `loadcap run` in a container: no process of it is one here."""
        return bool(j.get("elsewhere")) and not j["pid"] and j["claimed"] is not None

    def _training_over(self, j, b):
        """client.py's finish() in the command of a `loadcap run` that still runs: the training is over, the command is not.
        It may evaluate the model or start the next training, so it keeps its cores, memory and slots, and `loadcap run`
        says when it has ended. Until then the job is a plain command again. -> False: the job is over (also when it was
        cancelled, or is to be paused or stopped)."""
        g = self.groups.get(j["id"])
        away = self._runs_elsewhere(j)
        if b.get("exited") or b.get("end_reason") == "cancelled" or j["cancel_requested"] or j["desired"] != "running" or \
                not away and (g is None or j["waiter_pid"] is None or j.get("relaunches") or waiter_gone(j["waiter_pid"], j["waiter_birth"]) or \
                self._group_state(j["id"]) != "alive"):
            return False
        self._self_pids.pop(j["id"], None)
        its = {} if away else {"pid": g["pgid"], "pid_started": g["started"], "started_at": start_time(g["started"])}
        self.db.update("jobs", "id", j["id"], dict(its, pid_self=0, last_checkpoint_at=None, stop_after_epoch=0, last_progress_at=now()))
        self.resolve_flags(job_id=j["id"], rule="checkpoint")
        self.changed()
        return True

    def _made_private(self, j):
        """A training script in `loadcap run` says private=True: the job is there already, as a public one. The session
        that `loadcap run` made for this one command shows the same label and becomes private too; an agent's own doesn't."""
        self.db.update("jobs", "id", j["id"], {"private": 1})
        self.db.x("UPDATE sessions SET private=1 WHERE id=? AND substr(task,1,200)=? AND NOT EXISTS (SELECT 1 FROM jobs WHERE session_id=? "
                  "AND id != ?)", (j["session_id"], j["label"], j["session_id"], j["id"]))
        return self.job(j["id"])

    def report_state(self, jid, b, via_relay=False):
        """A job says that it is in another state, or its `loadcap run` does ("wrapper"), or the relay passes that on. -> its
        control object"""
        j = self.job(jid)
        if isinstance(b, str):
            b = {"state": b}
        if not isinstance(b, dict):
            raise ApiError(400, "expected a state name or an object with a state")
        st = b.get("state")
        if st not in JOB_STATES:
            raise ApiError(400, "state must be one of %s" % sorted(JOB_STATES))
        j, b = self._from_elsewhere(j, b)
        if b.get("private") is True and not j["private"]:
            j = self._made_private(j)
        self.learn_report(jid, b)
        if b.get("direct") and not via_relay and j.get("waiter_pid") is not None:
            j = self._runs_without_us(j, b.get("child"))
            if st != "finished":
                return self.control(j)
        wrapper = b.get("wrapper") and not via_relay
        gone = bool(b.get("exited") or b.get("released"))
        cloud = j["backend"] != "mac"
        if st == "finished" and not via_relay:
            self.wont_start(j)
        if j["state"] == "finished":
            # Finished is final: a duplicate or late report must not repeat the event or reopen the job. Only a 'running' from
            # here does, for a job of this machine, and not from the very process that had finished it: it was started again.
            again = st == "running" and not via_relay and not cloud and not (
                b.get("pid") and j["pid"] and int(fnum(b["pid"], 0) or 0) == int(j["pid"]) and
                j.get("pid_started") is not None and proc_started(j["pid"]) == j["pid_started"])
            # (or it was taken for one that had not started its command yet: its `loadcap run` was killed at the very moment when it did)
            untold = j["end_reason"] == "unknown" or j["end_reason"] == "cancelled" and not j["pid"] and not j["cancel_requested"] and \
                b.get("reason") == KILLED
            if st == "finished" and b.get("wrapper") and not via_relay and untold and \
                    b.get("end_reason") in ("done", "failed", "stopped", "not_started"):
                # how it ended was not known; now its `loadcap run` has said so after all, right when it ended
                j = self._job_update(j, {"end_reason": b["end_reason"], "reason": text(b.get("reason"), 200) if b.get("reason") else None,
                                         "run_s": self._run_seconds(j, b), "ended_at": self._ended_at(j, b)},
                                     "'%s' finished (%s), as is known now" % (j["label"], b["end_reason"]))
            if not again:
                return self.control(j)
        if st == "finished" and not via_relay and not cloud and j["exited"]:
            if j["state"] == "paused" and b.get("end_reason") == "cancelled" and j["reason"] == "user" and not j["pid"] and \
                    not j["cancel_requested"]:
                # The user stopped it while it waited, so its `loadcap run` ends without having started the command: that is
                # no Cancel. It stays paused, as one that was stopped later does
                return self.control(j)
            if wrapper and j["state"] in ("paused", "needs_relaunch"):
                return self._told_its_run(j)    # (its `loadcap run` says so after client.py in it has, or after _stops_tick)
        if st == "finished" and not via_relay and not wrapper and self._training_over(j, b):
            return self.control(self.job(jid))
        r_stop = self._stops.get(jid) or {}
        if not via_relay and r_stop.get("stage") in ("term", "kill") and (
                st == "finished" and wrapper and j.get("resume_owed") and (j["desired"] == "running" or self.may_relaunch(j)) or
                st in ("finished", "needs_relaunch") and r_stop.get("force_now") and j["reason"] == "user" and
                j["desired"] == "paused" and not j["exited"]):
            # It ends because it was stopped: once its process (every one of its group) has gone, that Stop is completed, or
            # the Resume that was pressed after it
            if self._stop_gone(j, r_stop):
                if not self._user_stop_over(j):
                    self._stops_tick(False)
            else:
                self.db.update("jobs", "id", jid, {"last_progress_at": now()})
            return self._told_its_run(j)
        j = self._heard(j, b, st)
        if st == "paused" and gone and cloud and j["released"] and j["desired"] == "running" and j["state"] in ("resuming", "needs_relaunch"):
            return self.control(j)      # the same release reported again (the relay delivers at least once): its relaunch is under way
        f = {"state": st, "last_progress_at": now(), "reported": 1}
        note = None
        if b.get("pid") and not via_relay:
            f.update(self._pid_fields(j, b))
        if not via_relay and not cloud and self.clean_cwd(b.get("cwd")):
            f["cwd"] = b["cwd"]         # an attaching process says where it was started: a relaunch runs there
        # client.py honouring "Stop after next save" reports paused + exited while desired is still running
        stopped_saved = st == "paused" and bool(j["stop_after_epoch"]) and gone and b.get("reason") in (None, "user")
        # A pause that a Resume has overtaken. (A cloud job that waits to be relaunched may say 'paused' through the relay, because
        # its new runtime started before the Resume had got there: only the end of a runtime takes a Resume back.)
        if st == "paused" and j["desired"] == "running" and not stopped_saved and not j["cancel_requested"] and \
                not (cloud and b.get("reason") == "sleep") and \
                (j["state"] in ("resuming", "running") or
                 (cloud and via_relay and not gone and j["state"] == "needs_relaunch")):
            if gone:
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
            f.update(ENDED, state="finished", end_reason="cancelled")
            self.pending_kaggle.discard(jid)
            if not self._linger_fields(j, b, f).get("linger_since"):
                self.release_job_leases(jid, "job cancelled")
            note = "'%s' cancelled" % j["label"]
            st = "finished"
        elif st == "paused":
            note = self._paused_report(j, b, f, stopped_saved)
        elif st == "running":
            note = self._running_report(j, f)
        elif st == "finished":
            er = b.get("end_reason") if b.get("end_reason") in END_REASONS else "done"
            ended = r_stop.get("stage") in ("term", "kill") and not r_stop.get("force_now")
            if er == "done" and wrapper and ended:
                er = "failed"           # (turbo returns 0 when it is stopped, with nothing built)
            f.update({"end_reason": er, "exited": 1, "resume_owed": 0, "run_s": self._run_seconds(j, b, er)})
            f["ended_at"] = self._ended_at(j, b)
            if er == "failed" and (ended or j["reason"] == "guard" and not self._by_itself(r_stop, b)):
                f["reason"] = "guard"       # (it ended it, also if it was paused: that says more than how the command took it)
            elif isinstance(b.get("reason"), str) and b["reason"].strip():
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
            why = ": " + self.reason_words(f["reason"]) if er in ("failed", "stopped") and f.get("reason") else ""
            note = {"refused": "'%s' was refused and did not run", "not_started": "'%s' could not be started",
                    "unknown": "'%s' ended, and how is not known"}.get(er, "'%%s' finished (%s" % er) % j["label"]
            note += "" if er in ("refused", "not_started", "unknown") else why + ")"
        elif st == "needs_relaunch":
            f["exited"] = 1
            note = "'%s' needs relaunch" % j["label"]
        if (st == "paused" and gone) or st == "finished":
            f["stop_after_epoch"] = 0       # (else it would stop the relaunch at once)
        if st in ("paused", "finished"):
            self.resolve_flags(job_id=jid, rule="checkpoint")
        if st == "running":
            self.resolve_flags(job_id=jid, rule="lingering")
        else:
            f.update(self._linger_fields(j, b, f))
        j = self._job_update(j, f, note)
        if f.get("linger_since") and b.get("process_alive") is True:
            self._linger_flag(j)
        if (st == "needs_relaunch" or (st == "paused" and gone)) and not f.get("linger_since"):
            self.release_job_leases(jid, "job stopped")      # its process or runtime is gone
        if st == "needs_relaunch" and j.get("resume_owed") and j["desired"] == "running" and not cloud:
            # (Resume was pressed after the guard's SIGTERM: one relaunch, through admission, once this process has really exited)
            return self.request_resume(jid, actor="Resume was pressed while it was being force-stopped")
        if st == "paused" and gone and cloud and j["desired"] == "running" and \
                (self.mac_awake or not (j["needs_mac"] or self.settings()["pause_cloud_on_sleep"])):
            # a cloud job that paused itself while the Mac slept has released its runtime, and the Mac is awake again, or it never
            # had to wait for it: nothing will poll for "running" any more, so relaunch it now
            return self.request_resume(jid, actor="its runtime was released while it waited for the Mac")
        return self.control(j)

    @staticmethod
    def _by_itself(r, b):
        """The guard had only asked for this stop request (r) and sent no signal, which a plain command doesn't notice: did it fail for
        a reason of its own, such as a test, or did the system kill it?"""
        why = b.get("reason")
        return why == RAN_OUT or (r.get("stage") == "asked" and not r.get("restored") and isinstance(why, str) and
                                  why.startswith("exit code ") and why not in ("exit code 137", "exit code 143"))

    def _told_its_run(self, j):
        """The answer to a `loadcap run` whose command was stopped. again: Resume was pressed (j: from before that was carried out), and
        loadcap starts the command by itself, so nobody else may."""
        return dict(self.control(self.job(j["id"])), again=bool(j.get("resume_owed") and self.may_relaunch(j)))

    def _paused_report(self, j, b, f, stopped_saved):
        """report_state: it says that it is paused. Fills in f. -> what to log"""
        f["paused_at"] = j["paused_at"] if j["state"] == "paused" else now()
        f["desired"] = "paused"
        if j["backend"] != "mac" and b.get("reason") == "sleep" and j["desired"] != "paused":
            # a cloud job paused itself because the Mac it needs is asleep: it resumes by itself once that is seen again
            f["desired"] = j["desired"] or "running"
        if b.get("reason") in PAUSE_REASONS and j["reason"] != "user":
            f["reason"] = b["reason"]
        elif not j["reason"]:
            f["reason"] = "user"
        if b.get("released"):
            f["released"] = 1
        if b.get("released") or b.get("exited"):
            f["exited"] = 1
        if stopped_saved:
            f.update(reason="user", desired="paused", exit_after_save=0)
        if j["state"] == "paused":
            return None
        if stopped_saved:
            return "'%s' stopped after its save (RAM freed); Resume relaunches it from its last save." % j["label"]
        return "'%s' is paused (%s)%s" % (j["label"], self.reason_words(f.get("reason", j["reason"])), "; runtime released" if b.get("released") else
                                          "; process saved and stopped" if b.get("exited") else "; saved")

    def _running_report(self, j, f):
        """report_state: it says that it runs. Fills in f. -> what to log"""
        restarted = j["state"] == "finished"    # same label + checkpoint dir started again
        f.update({"exited": 0, "released": 0, "running_since": now(), "relaunch_wait": 0, "linger_since": None})
        if j["desired"] == "paused" and not restarted:
            # The pause is still wanted: the report was sent just before the process saw it, or a relaunched process is
            # attaching, which pauses at its next step. A frozen one takes no step: that was sent before, or by somebody else.
            f["state"] = j["state"] if j["id"] in self._frozen and f.get("pid") in (None, j["pid"]) else "pausing"
            if j["reason"] == "user" and self._gone(j):
                f["exit_after_save"] = 0        # (a Stop was for the process before, and that has gone: this one waits for Resume)
            return None
        f.update({"reason": None, "exit_after_save": 0, "desired": "running"})
        if restarted:   # (what was asked of the finished run, and its last step, are not for this one)
            f.update({"cancel_requested": 0, "stop_after_epoch": 0, "end_reason": None, "step": 0,
                      "fresh_pending": 0, "fresh_start": 0, "older_pending": 0, "accept_older": 0})
        elif f.get("pid_self") and self.plain_run(j) or j["state"] == "running" and not j["last_checkpoint_at"] and self._runs_elsewhere(j):
            f["step"] = 0       # the next training of the same command (_training_over)
        return "'%s' is running" % j["label"] if j["state"] != "running" else None

    def progress(self, jid, b, via_relay=False):
        (j, b), asked = self._from_elsewhere(self.job(jid), b), None
        if b.get("pid") and not via_relay and self.may_start(j):
            j, asked = self.started_after_all(j)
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
                # The runtime that waits for the user's word is present, whatever the one before it left on record. Resume then
                # answers it through the control doc instead of launching a second one beside it.
                f.update(exited=0, released=0, relaunch_wait=0, waiting_since=None)
            if hold or (held and f.get("step") is not None and f["step"] < (j["step"] or 0)):
                f.pop("step", None)     # the last known step stays: the job is expected to resume from it, until the user says otherwise
            elif (j.get("fresh_start") or j.get("accept_older")) and f.get("last_checkpoint_at", 0) > (j["last_checkpoint_at"] or 0):
                f.update(fresh_start=0, accept_older=0)     # it has a checkpoint of its own now
            if j["backend"] != "mac" and f.get("step") is not None and f["step"] != j["step"]:
                # (the control doc at the relay carries expected_step: refreshed at most every 10 minutes per job)
                sent = self._doc_step.get(jid)
                if sent is None or now() - sent[1] > 600:
                    self._doc_step[jid] = (f["step"], now())
                    self.relay_dirty.add(jid)
        new_save = f.get("last_checkpoint_at", 0) > (j["last_checkpoint_at"] or 0)      # (client.py repeats the old time in every report)
        if new_save:
            self.resolve_flags(job_id=jid, rule="checkpoint")
        # "Stop after next save": client.py acts on it itself, so only a Mac job that is not client.py is stopped from here
        stop_saved = (not done and not hold and bool(j["stop_after_epoch"]) and new_save and j["backend"] == "mac"
                      and not (j.get("pid_self") or f.get("pid_self")) and j["state"] in ("running", "resuming")
                      and b.get("state") in (None, "running") and not b.get("exited") and not b.get("paused"))
        if stop_saved:
            f["stop_after_epoch"] = 0
        self.db.update("jobs", "id", jid, f)
        if f.get("pid") and f["pid"] != j["pid"]:
            self.command_started(jid, asked)
        if isinstance(b.get("metrics"), dict):
            run = self._relayed_runs(j)(b.get("run")) if via_relay else b.get("run") or j["label"]
            for name, value in b["metrics"].items():
                name = self._relayed_name(name) if via_relay else name
                self.insert_metric({"session_id": j["session_id"], "tab_id": j["tab_id"], "job_id": jid,
                                    "run": run, "step": f.get("step", j["step"]), "name": name, "value": value,
                                    "source": "agent", "private": bool(b.get("private"))})
        if stop_saved:
            if self._authority(self.job(jid))[0] is not None:
                self.request_stop(jid, reason="user")
            else:           # whoever holds it is asked to save and stop
                self.request_pause(jid, reason="user", exit_after_save=True)
        elif not hold and not done:     # (a held job has its state from _check_resume; no progress report changes a finished one)
            if f.get("vram_pct") and f["vram_pct"] > 90:
                self.job_flag(j, "vram", "VRAM above 90%% (%.0f%%) on '%s'" % (f["vram_pct"], j["label"]))
            if j["desired"] == "running" and not b.get("paused") and not b.get("state") and \
                    (j["state"] == "resuming" or (back and j["state"] == "needs_relaunch")):
                return self.report_state(jid, {"state": "running"}, via_relay=via_relay)
            new_flags = (b.get("released") and not j["released"]) or (b.get("exited") and not j["exited"])
            if back and j["state"] == "paused" and j["desired"] == "paused" and not j["exited"] and \
                    b.get("state") in (None, "running") and not b.get("paused"):
                # its pause was completed for it while it was silent, and it is still training: it pauses when it reads that
                self._job_update(j, {"state": "pausing"})
            elif b.get("state") in JOB_STATES and (b.get("state") != j["state"] or new_flags):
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

    @staticmethod
    def _rate(j):
        """Steps per second of compute: the recent speed, else the average over the whole compute time. None: not known"""
        return j.get("step_rate") or (int(j["step"] or 0) / j["compute_s"] if (j["compute_s"] or 0) > 0 else None)

    def _restore_floor(self, j):
        """The lowest step a relaunch may resume from without losing more than RESUME_LOSS_S of work, or None when that is unknown."""
        last, rate = int(j["step"] or 0), self._rate(j)
        return max(0, int(math.ceil(last - rate * RESUME_LOSS_S))) if last > 0 and rate and rate > 0 else None

    def min_restore_step(self, j):
        """The same for the control docs, so that client.py holds before its first step by itself. None also when the user has
        already said yes to an older checkpoint or to a fresh start."""
        return None if j.get("accept_older") or j.get("fresh_start") else self._restore_floor(j)

    def _check_resume(self, j, at, present=True):
        """A job says which step it resumed from. Far behind the last known step, the relaunch did not find the newest checkpoint
        (a Kaggle run that could not see its previous output, say): an error flag, and the job is held until the user's Resume
        says that this is wanted. -> True: held; the last known step stays until then.
        present: the report comes from a runtime or process that is there (not its last word): it is marked present before it
        is held, so that Resume answers it instead of launching another one."""
        last = int(j["step"] or 0)
        if at < 0 or last <= 0 or at >= last:
            return False
        if at == 0 and j.get("fresh_start"):
            return False                # the user said it may start over
        rate, floor = self._rate(j), self._restore_floor(j)
        lost = (last - at) / rate if rate else None
        if at != 0 and (floor is None or at >= floor):
            return False
        self.job_flag(j, "resume", "'%s' resumed from step %d, last known step %d%s" % (
            j["label"], at, last, " (about %d min of work lost)" % (lost / 60) if lost else ""), cooldown=0, level="error")
        held = dict({"exited": 0, "released": 0, "relaunch_wait": 0} if present else {}, state="paused", desired="paused", paused_at=now())
        if at == 0 and not j.get("fresh_pending"):
            self._job_update(j, dict(held, reason=NO_CHECKPOINT, fresh_pending=1),
                             "'%s' found no checkpoint to resume from (last known step %d): it is held instead of training "
                             "from step 0. Press Resume to start it fresh" % (j["label"], last), level="error")
        elif at != 0 and (not j.get("older_pending") or j.get("older_step") != at):
            self._job_update(j, dict(held, reason=OLDER_CHECKPOINT % (at, last, lost / 60), older_pending=1, older_step=at, accept_older=0),
                             "'%s' resumed from an older checkpoint (step %d, last known step %d, about %d min of work "
                             "lost): it is held instead of training on from there. Press Resume to continue from step %d"
                             % (j["label"], at, last, lost / 60, at), level="error")
        return True

    def _heard(self, j, b, st=None):
        """A report from a job that had been taken to be gone because it was silent (check_silent). Unless the report itself says
        that it has stopped, it is evidently there: the marks set for it are taken back."""
        if not j.get("presumed_gone"):
            return j
        gone = bool(b.get("exited") or b.get("released")) or st in ("finished", "needs_relaunch")
        self.db.update("jobs", "id", j["id"], {"presumed_gone": 0} if gone else {"presumed_gone": 0, "exited": 0, "released": 0})
        self.resolve_flags(job_id=j["id"], rule="silent")
        if not gone:
            self.job_event(j, "'%s' is reporting again (it had been silent and was taken to be gone). A lease it held "
                              "was released then: request it again" % j["label"], "warn")
        return self.job(j["id"])

    def final_drained(self, jids):
        """A complete relay drain covered these jobs and found nothing for them: a finished job among them has
        nothing left at the relay and leaves the drain population."""
        for jid in jids:
            self.db.x("UPDATE jobs SET final_drain=0 WHERE id=? AND state='finished' AND final_drain=1", (jid,))

    def drain_pass(self, ok, jobs=None):
        """app.relay_drain: one pass over the relay buffers of the live cloud jobs has ended. ok: every page was fetched and
        applied; jobs: the ids it covered (None: every cloud job that is not finished). A pass that failed or could not run
        clears what there was: old good passes are no evidence for the time since."""
        if not ok:
            self.drains_ok = 0
            return
        self._drains_ok += 1
        t = now()
        for jid in (jobs if jobs is not None else [j["id"] for j in self.active_jobs(cloud=True)]):
            self._drain_seen[jid] = (self._drain_seen.get(jid) or (0, 0))[1:] + (t,)

    def _drained_since(self, j):
        """Have two complete relay drains covered this cloud job since its last report, the newer one recently (they run every
        minute)? Then everything it had sent has arrived."""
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
        if j["state"] == "paused" and (j["backend"] != "mac" or self._runs_elsewhere(j)):
            return True         # client.py in a runtime that is kept warm goes on reporting, and so does a `loadcap run` elsewhere
        return j["state"] in ("running", "resuming", "pausing") or bool(j["cancel_requested"])

    def _silent_for(self, j, auto=True):
        """For how many seconds a job has said nothing, or None when its silence proves nothing:
        - a Mac job with a process on record (check_jobs looks at the process itself), or one whose session is still there (it runs
          the job by hand and may never report). For auto (the coordinator acts by itself) that means not ended; when the user
          cancels, one that has stopped sending heartbeats (stale) no longer counts either;
        - with auto: while the Mac sleeps, and for a cloud job while something it sent may be on its way (_drained_since).
        It counts from the last report, the start or resume of the job, the end of its session (Mac), and, with auto, from the
        coordinator's own start and the last wake (Mac)."""
        last = max(j["last_progress_at"] or 0, j["running_since"] or 0, j["created_at"] or 0)
        if j["backend"] == "mac":
            if j["pid"] or self._group_state(j["id"]) is not None:
                return None
            # (one in a container reports as long as it is there, whatever its session does)
            ses = None if j.get("elsewhere") else self.session(j["session_id"], must=False)
            if ses is not None:
                # (a session that has sent no heartbeat for a day is as good as ended)
                expired = ses["status"] == "stale" and now() - (ses["last_heartbeat"] or 0) > STALE_EXPIRE_S
                if ses["status"] != "ended" and (auto or ses["status"] != "stale") and not expired:
                    return None
                last = max(last, ses["ended_at"] or 0)
        else:
            # A cloud job is started once its lease is granted: before that its session waits, as it should. (A Kaggle re-push
            # counts from the push, see kaggle_push.)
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
        """A cloud job that should be running and has sent nothing for 10 minutes has lost its runtime (Colab disconnected, a
        Kaggle session that ran out or crashed): nothing would ever confirm a Pause, a Resume or a Cancel for it. It is
        marked needs_relaunch and flagged, and its leases are released; a Pause or Cancel that was waiting for it completes.
        The same for a Mac job without a pid whose session has ended. If it reports after all: _heard."""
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
                                 "'%s' cancelled (it %s, so its %s is taken to be gone)" % (j["label"], said, what), frees="job cancelled")
            elif j["state"] == "paused":        # (whoever holds it paused still does)
                self._job_update(j, f, "'%s' is paused and %s: its runtime is taken to be gone. Resume relaunches it"
                                 % (j["label"], said), level="warn", frees="job stopped")
            elif j["desired"] == "paused":
                self._job_update(j, dict(f, state="paused", paused_at=now()),
                                 "'%s' marked paused (%s); it %s, so its %s is taken to be gone"
                                 % (j["label"], self.reason_words(j["reason"]), said, what), frees="job stopped")
            elif j.get("elsewhere") and not j["checkpoint_dir"] and not j["last_checkpoint_at"]:
                self._end_unknown(j)        # a plain command of a `loadcap run`
            else:
                msg = "'%s' %s: its %s seems to be gone. Resume relaunches it" % (j["label"], said, what)
                self._job_update(j, dict(f, state="needs_relaunch"), msg, level="warn")
                self.job_flag(j, "silent", msg, cooldown=0)
                self.release_job_leases(j["id"], "job stopped")
