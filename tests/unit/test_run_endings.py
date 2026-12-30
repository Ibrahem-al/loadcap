"""How a `loadcap run` job ended, said honestly: also when the coordinator was away, and when the command never ran."""
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from loadcap import cli, db as db_mod, process_id, run_endings, run_memory, run_retry
from loadcap import core as core_mod
from loadcap.core import Core
from loadcap.core.validate import ApiError
from loadcap.db import DB

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from quick_queue import FrequentChecks, QUICK_RUN  # noqa: E402

AWAY = "ended while loadcap was away: check the output"


# --------------------------------------------------------------------------- real processes and a real coordinator
class Real(object):
    def __init__(self, inst):
        self.inst, self.procs = inst, []

    def ask(self, method, path, body=None):
        req = urllib.request.Request(self.inst.url + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def refuses(self, path):
        try:
            self.ask("POST", path, {})
        except urllib.error.HTTPError as e:
            return e.code
        return None

    def run(self, label, *cmd, **kw):
        cpu, env = kw.pop("cpu", "0.5"), dict(self.inst.env(), **kw)
        p = subprocess.Popen([sys.executable, "-c", QUICK_RUN, "run", "--quiet", "--cpu", cpu, "--ram", "0", "--label", label,
                              "--"] + list(cmd), env=env, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def job(self, label):
        return next((j for j in self.ask("GET", "/state")["jobs"] if j["label"] == label), None)

    def until(self, what, seconds=45):
        end = time.time() + seconds
        while time.time() < end:
            got = what()
            if got:
                return got
            time.sleep(0.1)
        pytest.fail("did not happen: %s" % [(j["label"], j["state"], j["end_reason"]) for j in self.ask("GET", "/state")["jobs"]])


@pytest.fixture
def real():
    with FrequentChecks(allow_relaunch=True) as inst:
        r = Real(inst)
        yield r
        for p in r.procs:
            if p.stdin and not p.stdin.closed:
                p.stdin.close()
            if p.poll() is None:
                p.kill()
            p.wait()


def test_a_command_that_ends_while_the_coordinator_is_away(real, tmp_path):
    go, ran = tmp_path / "go", tmp_path / "ran"
    wait = "while [ ! -e '%s' ]; do sleep 0.1; done; echo x >> '%s'; " % (go, ran)
    with open(os.path.join(real.inst.home, "config.json"), "w") as f:
        f.write('{"job_max_ram_gb": 0.3}')
    fill = shlex.join([sys.executable, "-c", "import time; x = b'x' * (900 << 20); time.sleep(20)"])
    ps = [real.run("ok", "sh", "-c", wait), real.run("bad", "sh", "-c", wait + "exit 31"),
          real.run("nobody", "sh", "-c", wait, LOADCAP_HOME=str(tmp_path / "not-there")),     # (it cannot write to the home)
          real.run("runaway", "sh", "-c", wait + fill)]
    real.until(lambda: all((real.job(x) or {}).get("pid") for x in ("ok", "bad", "nobody", "runaway")))
    real.inst.proc.kill()
    real.inst.proc.wait()
    go.write_text("")
    assert [p.wait(30) for p in ps] == [0, 31, 0, 122]
    time.sleep(1)
    real.inst.start()
    ok, bad = real.job("ok"), real.job("bad")                               # known from the first answer on
    assert [(j["state"], j["end_reason"]) for j in (ok, bad)] == [("finished", "done"), ("finished", "failed")]
    j = real.job("runaway")
    assert (j["end_reason"], j["reason"]) == ("failed", "ended at its memory limit of 0.3 GB (job_max_ram_gb)")
    assert ok["ended_at"] < time.time() - 0.9 and ok["run_s"] <= ok["ended_at"] - ok["created_at"] + 0.1
    lost = real.until(lambda: next((j for j in [real.job("nobody")] if j["state"] != "running"), None))
    assert (lost["state"], lost["end_reason"], lost["reason"], lost["run_s"]) == ("finished", "unknown", AWAY, None)
    assert [real.refuses("/jobs/%s/resume" % j["id"]) for j in (ok, bad, lost)] == [409] * 3
    real.ask("POST", "/resume-all", {})
    assert real.ask("GET", "/leases") == [] and run_endings.waiting(endings(real.inst)) == []
    assert {s["status"] for s in real.ask("GET", "/state")["sessions"] if s["id"] in (ok["session_id"], bad["session_id"])} == {"ended"}
    time.sleep(1)
    assert ran.read_text() == "x\n" * 4                                     # nothing ran a second time


def endings(inst):
    return os.path.join(inst.home, "run", "endings-%d" % inst.port)


def test_refused_missing_waiting_and_plain(real):
    real.ask("PUT", "/settings", {"max_cpu_cores": 2})
    assert real.run("too big", "true", cpu="3").wait(30) == 1 and real.run("missing", "/no/such/program").wait(30) == 127
    j = real.job("too big")
    assert (j["state"], j["end_reason"], j["run_s"], j["started_at"]) == ("finished", "refused", None, None)
    assert "more than your cap of 2" in j["reason"]
    j = real.job("missing")
    assert (j["end_reason"], j["reason"], j["run_s"]) == ("not_started", "command not found: /no/such/program", None)
    # what it waited is not what it ran, and a plain command has no save to stop after
    holder = real.run("holder", "cat", cpu="2")
    j = real.until(lambda: next((j for j in [real.job("holder")] if j and j["pid"]), None))
    assert j["can_stop_after_save"] is False and real.refuses("/jobs/%s/stop-after-save" % j["id"]) == 409
    instant = real.run("instant", "true")
    real.until(lambda: any(l["status"] == "queued" for l in real.ask("GET", "/leases")))
    time.sleep(2.6)  # The assertion below distinguishes at least 1.5 seconds of waiting from running.
    holder.stdin.close()
    assert instant.wait(40) == 0 and holder.wait(30) == 0
    j = real.job("instant")
    # (Linux says when it was booted in whole seconds, so there the start of a process can be up to a second early)
    early = 1.0 if sys.platform.startswith("linux") else 0.0
    assert j["run_s"] < 1.5 < j["wait_s"] and -0.5 < j["ended_at"] - j["started_at"] - j["run_s"] < 0.5 + early, j


# --------------------------------------------------------------------------- the coordinator's side, step by step
@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core_mod, "ENDINGS_DIR", str(tmp_path / "endings"))
    w = World(tmp_path)
    yield w
    w.end()


class World(object):
    def __init__(self, path):
        self.path, self.procs = path, []
        self.core = Core(DB(str(path / "e.db")))
        self.core.mac = dict(self.core.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)

    def end(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    def restart(self):
        self.core = Core(DB(str(self.path / "e.db")))
        self.core.on_startup()

    def job(self, started=True, waiter=None, **more):
        """A `loadcap run` (this process, unless another one is given) and its command. -> (job id, command)"""
        c = self.core
        sid = c.register_session({"name": "n"})["session_id"]
        who = process_id.myself() if waiter is None else {"pid": waiter.pid, "birth": process_id.birth(waiter.pid)}
        jid = c.create_job(dict({"session_id": sid, "backend": "mac", "label": "build", "resume_cmd": "make", "cwd": str(self.path),
                                 "waiter": who}, **more))["job_id"]
        self.lease = c.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 1, "ram_gb": 1})["lease_id"]
        if not started:
            return jid, None
        p = self.sleeper()
        c.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
        return jid, p

    def sleeper(self):
        p = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.procs.append(p)
        return p

    def kill(self, p):
        p.kill()
        p.wait()

    def note(self, jid, end="done", **more):
        os.makedirs(core_mod.ENDINGS_DIR, exist_ok=True)
        path = os.path.join(core_mod.ENDINGS_DIR, jid + ".json")
        with open(path, "w") as f:
            json.dump(dict({"end_reason": end, "ended_at": time.time(), "pid": None, "run_s": 2.5}, **more), f)
        return path

    def ends(self, jid):
        j = self.core.job(jid)
        return j["state"], j["end_reason"]

    def lease_status(self):
        return self.core.db.one("SELECT status FROM leases WHERE id=?", (self.lease,))["status"]


def test_the_end_is_awaited_while_loadcap_run_is_there(world):
    jid, p = world.job()                                    # (its `loadcap run` is this process)
    world.kill(p)
    world.core.check_jobs()
    assert world.ends(jid) == ("running", None)
    world.core._missed[jid] -= 60
    world.core.check_jobs()                                 # it has said nothing for long
    assert world.ends(jid) == ("finished", "unknown") and world.lease_status() == "released"
    assert world.core.job(jid)["reason"] == "ended, but its loadcap run could not say how: check the output"
    with pytest.raises(ApiError):
        world.core.request_resume(jid)
    world.core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": "done", "run_s": 3})
    j = world.core.job(jid)                                 # ...and now it does
    assert (j["state"], j["end_reason"], j["reason"], j["run_s"]) == ("finished", "done", None, 3)


def test_a_command_that_is_over_before_we_hear_of_it_has_not_crashed(world):
    jid, _ = world.job(started=False)
    p = world.sleeper()
    world.kill(p)
    world.core.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
    world.core.check_jobs()                                 # just now, before its `loadcap run` says how it ended
    assert world.ends(jid) == ("running", None)
    world.core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": "done"})
    assert world.ends(jid) == ("finished", "done") and world.lease_status() == "released"


def test_a_paused_command_that_goes_on_and_ends_while_we_are_away(world):
    jid, p = world.job()
    world.core.request_pause(jid)
    world.kill(p)
    world.note(jid, pid=p.pid)
    world.restart()
    assert world.ends(jid) == ("finished", "done")


@pytest.mark.parametrize("end, state", [("done", ("finished", "done")), ("failed", ("paused", None))])
def test_a_command_the_user_had_stopped(world, end, state):
    """It ended by our SIGTERM: stopped, as always, and Resume may start it again. Unless it had done its work."""
    jid, p = world.job()
    world.core.db.update("jobs", "id", jid, {"state": "pausing", "desired": "paused", "reason": "user", "exit_after_save": 1,
                                             "stop_forced": 1, "stop_gen": 1})
    world.kill(p)
    world.note(jid, end, pid=p.pid)
    world.restart()
    assert world.ends(jid) == state and world.lease_status() == "released"


def test_a_running_command_you_cancel_does_not_end_with_the_reason_of_a_pause(world):
    """Cancel stops it the way Stop does, so its reason is "user" for a moment: the history showed that as its result."""
    jid, p = world.job()
    world.core.db.update("jobs", "id", jid, {"state": "pausing", "desired": "paused", "reason": "user", "cancel_requested": 1})
    world.core._job_update(world.core.job(jid), {"state": "finished", "end_reason": "cancelled"})
    assert world.ends(jid) == ("finished", "cancelled") and world.core.job(jid)["reason"] is None


def test_a_resume_that_was_asked_for_still_counts(world):
    jid, p = world.job()
    world.core.db.update("jobs", "id", jid, {"resume_owed": 1})     # Stop, then Resume, while the command was ending
    world.kill(p)
    world.note(jid, "failed", pid=p.pid)
    world.restart()
    world.core.check_jobs()
    assert world.core.job(jid)["state"] in ("needs_relaunch", "resuming")


def test_the_end_of_an_earlier_launch_does_not_end_the_new_one(world):
    jid, p = world.job()
    path = world.note(jid, pid=p.pid + 1, ended_at=time.time() - 60)
    world.restart()
    assert world.ends(jid) == ("running", None) and not os.path.exists(path)


def test_a_command_that_started_when_nobody_could_be_told(world):
    waiter = world.sleeper()
    known, unknown, here = (world.job(started=False, waiter=waiter)[0] for _ in range(3))
    world.core.db.update("jobs", "id", here, {"waiter_pid": os.getpid(), "waiter_birth": process_id.birth(os.getpid())})
    world.kill(waiter)
    world.restart()
    world.note(known, "failed", pid=4242)
    for _ in range(2):
        world.core.check_jobs()
    assert [world.ends(x) for x in (known, unknown, here)] == [("finished", "failed"), ("finished", "unknown"), ("running", None)]
    assert world.core.job(unknown)["reason"] == AWAY


def test_files_that_are_not_an_ending(world, tmp_path):
    jid, p = world.job()
    folder = core_mod.ENDINGS_DIR
    path = world.note(jid)
    outside = tmp_path / "outside.json"
    os.rename(path, str(outside))
    for plant in (lambda: os.symlink(str(outside), path), lambda: os.mkfifo(path),
                  lambda: world.note(jid, "unknown"), lambda: world.note(jid, ended_at="now"), lambda: world.note(jid, ended_at=float("nan")),
                  lambda: open(path, "w").write("[" * 100000), lambda: open(path, "w").write("[]")):
        plant()
        world.core.take_endings()
        assert world.ends(jid) == ("running", None) and not os.path.lexists(path)
    assert outside.exists()
    other = world.note("j_00000000beef")                    # a job of another database: not ours to remove yet
    open(os.path.join(folder, "notes.txt"), "w").close()
    world.core.take_endings()
    assert os.path.exists(other)
    os.utime(other, (1, 1))
    world.core.take_endings()
    assert os.listdir(folder) == ["notes.txt"]


def test_a_training_job_that_died_is_still_relaunched(world):
    jid, p = world.job()
    world.core.progress(jid, {"pid": p.pid, "self_pid": True, "step": 5, "last_checkpoint_at": time.time()})   # client.py in it
    assert world.core.job_view(world.core.job(jid))["can_stop_after_save"] is True
    world.core.stop_after_save(jid)
    world.kill(p)
    world.restart()
    world.core.check_jobs()
    assert world.ends(jid) == ("needs_relaunch", None)


def test_jobs_of_other_kinds_may_still_report_saves(world):
    sid = world.core.register_session({"name": "n"})["session_id"]
    jid = world.core.create_job({"session_id": sid, "backend": "mac", "label": "by hand"})["job_id"]
    assert world.core.job_view(world.core.job(jid))["can_stop_after_save"] is True
    assert world.core.stop_after_save(jid)["stop_after_save"] is True


def test_why_it_did_not_run_is_not_published(world):
    jid, _ = world.job(started=False)
    world.core.report_state(jid, {"state": "finished", "exited": True, "end_reason": "not_started", "reason": "command not found: secret"})
    snap = world.core.public_snapshot()
    j, = snap["jobs"]
    assert (j["end_reason"], j["reason"]) == ("not_started", None) and "secret" not in json.dumps(snap)


def test_a_database_of_an_older_version(tmp_path, monkeypatch):
    monkeypatch.setattr(core_mod, "ENDINGS_DIR", str(tmp_path / "endings"))
    with monkeypatch.context() as m:
        m.setattr(db_mod, "MIGRATIONS", [x for x in db_mod.MIGRATIONS if "run_s" not in x])
        old = DB(str(tmp_path / "e.db"))
    assert "run_s" not in [r["name"] for r in old.q("PRAGMA table_info(jobs)")]
    t = time.time()
    row = {"backend": "mac", "label": "x", "desired": "running", "exited": 1, "waiter_pid": 1 << 22, "waiter_birth": 1.0,
           "pid": 1 << 22, "pid_started": t - 60, "created_at": t - 100, "updated_at": t - 50}
    old.insert("jobs", dict(row, id="j_a", state="needs_relaunch"))         # what 0.4.0 made of a command that ended unseen
    old.insert("jobs", dict(row, id="j_b", state="needs_relaunch", reason="could not relaunch: x"))
    old.insert("jobs", dict(row, id="j_c", state="finished", end_reason="done", ended_at=t - 50))
    old.insert("jobs", dict(row, id="j_d", state="finished", end_reason="done", ended_at=t - 50, waiter_pid=None))
    old.conn.close()
    core = Core(DB(str(tmp_path / "e.db")))
    core.on_startup()
    assert [core.job(x)["state"] for x in ("j_a", "j_b")] == ["finished", "needs_relaunch"]
    assert core.job("j_a")["end_reason"] == "unknown"
    c, d = (core.job_view(core.job(x)) for x in ("j_c", "j_d"))
    assert (round(c["run_s"]), round(c["wait_s"])) == (10, 40) and (d["run_s"], d["wait_s"]) == (None, None)


# ------------------------------------------------------------------- one run with one thing that goes wrong
FAULTS = """
import os, sys, time, urllib.error
from loadcap import cli, run_retry, system
real, seen, fault = cli.api, [], sys.argv[1]
if fault == "lost":
    run_retry.PAUSE_S = 0.1
if fault == "counts":           # (as on Windows, where the CPU time is known once the job object is closed)
    cpu = [0.0]
    system.ended, system.children_cpu = lambda proc: cpu.insert(0, 1.5), lambda: cpu[0]
if fault in ("polls", "away"):
    run_retry.GIVE_UP_S, run_retry.PAUSE_S = (3.0 if fault == "polls" else 0.3), 0.1


def api(method, path, body=None, timeout=10):
    at = (method, path.rsplit("/", 1)[-1])
    if fault == "polls" and at == ("GET", "leases") or fault == "away" and ("POST", "leases") in seen and not os.path.exists(os.environ["BACK"]):
        raise TimeoutError()
    first = at not in seen
    seen.append(at)
    if fault == "lease" and at == ("POST", "leases"):
        raise urllib.error.HTTPError(path, 503, "", {}, None)
    if fault == "counts" and at == ("POST", "state"):
        print(body["cpu_s"])
    if fault == "slow" and at == ("POST", "progress"):
        time.sleep(1.5)
    r = real(method, path, body, timeout)
    if fault == "lost" and at == ("POST", "jobs") and first:
        raise TimeoutError()
    return r


cli.api = api
cli.main(sys.argv[2:])
"""


def with_fault(real, fault, label, *cmd, **env):
    p = subprocess.Popen([sys.executable, "-c", FAULTS, fault, "run", "-q", "--cpu", "0.5", "--ram", "0", "--label", label, "--"] + list(cmd),
                         env=dict(real.inst.env(), **env), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    real.procs.append(p)
    return p


def test_a_queued_job_that_is_stopped_stays_paused_and_one_that_is_cancelled_ends(real):
    real.ask("PUT", "/settings", {"max_cpu_cores": 2})
    real.run("holder", "cat", cpu="2")
    real.until(lambda: (real.job("holder") or {}).get("pid"))
    for label, what, state in (("stopped", "stop", ("paused", None, "user")), ("dropped", "cancel", ("finished", "cancelled", None))):
        p = real.run(label, "true", cpu="1")
        jid = real.until(lambda: next((l["job_id"] for l in real.ask("GET", "/leases") if l["status"] == "queued"), None))
        real.ask("POST", "/jobs/%s/%s" % (jid, what), {})
        assert p.wait(30) == 1
        j = real.job(label)
        assert (j["state"], j["end_reason"], j["reason"]) == state and j["pid"] is None
    # interrupted by its own terminal: over
    p = real.run("interrupted", "true", cpu="1")
    real.until(lambda: any(l["status"] == "queued" for l in real.ask("GET", "/leases")))
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == 143 and real.job("interrupted")["end_reason"] == "cancelled"


def test_a_lost_answer_to_the_new_job_makes_no_second_one(real):
    p = with_fault(real, "lost", "only once", "echo", "ok")
    assert p.communicate(timeout=30)[0] == "ok\n"
    assert [j["end_reason"] for j in real.ask("GET", "/state")["jobs"] if j["label"] == "only once"] == ["done"]


def test_a_slow_coordinator_is_no_time_the_command_took(real):
    assert with_fault(real, "slow", "quick", "true").wait(30) == 0
    j = real.job("quick")
    assert j["end_reason"] == "done" and j["run_s"] < 1.0 and j["wait_s"] < 1.0


def test_the_cpu_time_is_read_once_it_is_known(real):
    assert with_fault(real, "counts", "counted", "true").communicate(timeout=30)[0] == "1.5\n"


def test_a_run_without_its_lease_ends_when_it_ends(real):
    p = with_fault(real, "lease", "direct", "sleep", "2")
    real.until(lambda: "outside the queue" in ((real.job("direct") or {}).get("reason") or ""))
    j = real.job("direct")
    assert p.poll() is None and (j["state"], j["exited"], j["end_reason"], j["ended_at"], j["run_s"]) == ("running", False, None, None, None)
    assert real.ask("GET", "/leases") == []
    for what in ("pause", "stop", "cancel"):
        with pytest.raises(urllib.error.HTTPError) as e:
            real.ask("POST", "/jobs/%s/%s" % (j["id"], what), {})
        assert e.value.code == 409 and "outside the queue: loadcap can't stop it" in e.value.read().decode()
    assert p.wait(30) == 0
    j = real.job("direct")
    assert j["end_reason"] == "done" and j["reason"] is None and j["ended_at"] - j["created_at"] > 1.9
    assert with_fault(real, "lease", "gone", "/no/such/program").wait(30) == 127
    j = real.job("gone")
    assert (j["end_reason"], j["reason"], j["run_s"]) == ("not_started", "command not found: /no/such/program", None)
    # killed, so nobody says how it ended
    p = with_fault(real, "lease", "killed", "cat")
    real.until(lambda: "outside the queue" in ((real.job("killed") or {}).get("reason") or ""))
    p.kill()
    p.wait(10)
    p.stdin.close()
    real.until(lambda: real.job("killed")["state"] == "finished")
    j = real.job("killed")
    assert (j["end_reason"], j["reason"]) == ("unknown", run_endings.DIRECT_UNKNOWN)


def test_nobody_hears_of_an_end_before_a_direct_run_has_ended(real):
    """An agent that waits for the job would start its next step too early."""
    sid = real.ask("POST", "/sessions", {"name": "agent"})["session_id"]
    ended = lambda: [e["msg"] for e in real.ask("GET", "/state")["events"]  # noqa: E731
                     if "'direct'" in e["msg"] and re.search("finished|ended", e["msg"])]
    beat = lambda: [c["state"] for c in real.ask("POST", "/sessions/%s/heartbeat" % sid, {})["job_changes"]]  # noqa: E731
    p = with_fault(real, "lease", "direct", "cat", LOADCAP_SESSION_ID=sid)
    real.until(lambda: "outside the queue" in ((real.job("direct") or {}).get("reason") or ""))
    jid = real.job("direct")["id"]
    assert [[j["id"] for j in real.ask("GET", "/jobs?state=" + s)] for s in ("running", "finished")] == [[jid], []]
    assert real.ask("GET", "/jobs/%s/control" % jid)["state"] == "running"
    assert real.ask("POST", "/pause-all", {}) == {"ok": True, "jobs": 0, "direct": 1}
    assert real.ask("POST", "/sessions/%s/pause" % sid, {})["ok"] and real.job("direct")["state"] == "running"
    assert beat() == [] and ended() == [] and p.poll() is None
    p.stdin.close()
    assert p.wait(30) == 0
    assert beat() == ["finished"] and ended() == ["'direct' finished (done)"]


def test_a_direct_run_keeps_its_own_session_until_it_ends(real):
    p = with_fault(real, "lease", "alone", "cat")
    real.until(lambda: "outside the queue" in ((real.job("alone") or {}).get("reason") or ""))
    own = lambda: next(s for s in real.ask("GET", "/state")["sessions"] if s["id"] == real.job("alone")["session_id"])  # noqa: E731
    assert own()["status"] == "active" and p.poll() is None
    p.stdin.close()
    assert p.wait(30) == 0 and own()["status"] == "ended"


def queued(real, fault, label, *cmd, **env):
    """A run of an agent that waits because all cores are taken. -> its process, the job, the states the agent hears of"""
    real.ask("PUT", "/settings", {"max_cpu_cores": 1})
    real.run("holder", "cat", cpu="1")
    real.until(lambda: (real.job("holder") or {}).get("pid"))
    sid = real.ask("POST", "/sessions", {"name": "agent"})["session_id"]
    p = with_fault(real, fault, label, *cmd, LOADCAP_SESSION_ID=sid, **env)
    jid = real.until(lambda: next((l["job_id"] for l in real.ask("GET", "/leases") if l["status"] == "queued"), None))
    return p, jid, lambda: [c["state"] for c in real.ask("POST", "/sessions/%s/heartbeat" % sid, {})["job_changes"]]


@pytest.mark.parametrize("what, state", [("cancel", ("finished", "cancelled")), ("stop", ("paused", None))])
def test_a_job_that_was_ended_while_its_polls_failed_never_starts(real, tmp_path, what, state):
    p, jid, beat = queued(real, "polls", "ended", "touch", str(tmp_path / "ran"))
    real.ask("POST", "/jobs/%s/%s" % (jid, what), {})
    assert beat() == [state[0]] and p.wait(30) == 1
    j = real.job("ended")
    assert not (tmp_path / "ran").exists() and (j["state"], j["end_reason"]) == state and beat() == []


@pytest.mark.parametrize("what", ["cancel", "stop"])
def test_an_end_that_came_after_the_start_is_taken_back(real, tmp_path, what):
    ran, back, go = (str(tmp_path / n) for n in ("ran", "back", "go"))
    p, jid, beat = queued(real, "away", "late", "sh", "-c", 'touch "$0"; while [ ! -e "$1" ]; do sleep 0.1; done', ran, go, BACK=back)
    real.until(lambda: os.path.exists(ran))
    real.ask("POST", "/jobs/%s/%s" % (jid, what), {})           # it is only a waiting job for the coordinator
    assert beat() == [{"cancel": "finished", "stop": "paused"}[what]]
    open(back, "w").close()
    real.until(lambda: real.job("late")["state"] == "running", 9)
    assert beat() == ["running"] and p.poll() is None and real.refuses("/jobs/%s/cancel" % jid) == 409
    assert any("too late: the command had been started" in e["msg"] for e in real.ask("GET", "/state")["events"])
    open(go, "w").close()
    assert p.wait(30) == 0 and real.job("late")["end_reason"] == "done" and beat() == ["finished"]


def test_a_command_that_ended_before_it_could_be_said_that_it_ran(world):
    jid, _ = world.job(started=False)
    world.core.cancel(jid)
    child = process_id.myself()
    world.core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "direct": True, "end_reason": "not_started"})
    assert world.ends(jid) == ("finished", "cancelled")         # (it never ran)
    world.core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "direct": True, "end_reason": "done", "child": child})
    assert world.ends(jid) == ("finished", "done")
    world.core.report_state(jid, {"state": "running", "direct": True, "child": child})      # (late)
    assert world.ends(jid) == ("finished", "done")


def test_a_direct_command_outlives_its_loadcap_run(real, tmp_path):
    go, sid = tmp_path / "go", real.ask("POST", "/sessions", {"name": "agent"})["session_id"]
    beat = lambda: [c["state"] for c in real.ask("POST", "/sessions/%s/heartbeat" % sid, {})["job_changes"]]  # noqa: E731
    p = with_fault(real, "lease", "orphan", "sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.1; done', str(go), LOADCAP_SESSION_ID=sid)
    pid = real.until(lambda: (real.job("orphan") or {}).get("pid"))
    p.kill()
    p.wait(10)
    try:
        real.until(lambda: "loadcap run is gone" in (real.job("orphan")["reason"] or ""))
        j = real.job("orphan")
        assert (j["state"], j["exited"], j["pid"]) == ("running", False, pid) and beat() == [] and real.refuses("/jobs/%s/stop" % j["id"]) == 409
    finally:
        go.touch()
    real.until(lambda: real.job("orphan")["state"] == "finished")
    j = real.job("orphan")
    assert (j["end_reason"], j["reason"]) == ("unknown", run_endings.DIRECT_UNKNOWN) and beat() == ["finished"]


def test_a_slow_answer_is_no_time_a_direct_run_took(world):
    jid, _ = world.job(started=False)
    asked = threading.Event()

    def api(method, path, body=None, timeout=10):
        asked.set()
        if body.get("direct"):
            time.sleep(1.0)
        world.core.report_state(jid, body)
    t = run_retry.Tidy(api, jid, None, None, runs=True)
    t.in_background()
    assert asked.wait(5)
    t.ran(0, {})
    t.finish()
    j = world.core.job(jid)
    assert j["end_reason"] == "done" and j["run_s"] < 0.5
    world.core.report_state(jid, {"state": "running", "direct": True})      # (one that was still on its way)
    assert world.ends(jid) == ("finished", "done")


def test_every_ending_gets_its_turn(world):
    """200 and more for the jobs of another database are kept, and must not hide the one that is ours."""
    folder = core_mod.ENDINGS_DIR
    os.makedirs(folder, exist_ok=True)
    jid, p = world.job()
    note = json.dumps({"end_reason": "done", "ended_at": time.time()})
    for i in range(run_endings.AT_ONCE):
        with open(os.path.join(folder, "j_%012x.json" % i), "w") as f:
            f.write(note)
    world.kill(p)
    world.core.db.update("jobs", "id", jid, {"state": "finished", "end_reason": "unknown"})
    world.note(jid, pid=p.pid)
    ours = [jid in run_endings.waiting(folder)]
    world.core.take_endings()
    world.core.take_endings()
    assert world.ends(jid) == ("finished", "done") and not all(ours)


# --------------------------------------------------------------------------- the side of `loadcap run`
def test_an_end_is_left_only_when_nobody_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    folder, body = run_endings.folder(str(tmp_path / "run"), core_mod.PORT), {"end_reason": "failed", "run_s": 1.0, "state": "finished"}

    def api(answer):
        def call(*a, **k):
            if answer:
                raise answer
        return call
    for answer in (None, urllib.error.HTTPError("u", 404, "", {}, None)):
        run_endings.tell(api(answer), "j_1", body)
        assert run_endings.waiting(folder) == []
    for i, answer in enumerate((OSError("refused"), urllib.error.HTTPError("u", 503, "", {}, None), ValueError("no JSON"))):
        run_endings.tell(api(answer), "j_%d" % i, body, 77, "s_1")
    assert run_endings.waiting(folder) == ["j_0", "j_1", "j_2"] and os.stat(folder).st_mode & 0o77 == 0
    note = run_endings.read(folder, "j_1")
    assert (note["end_reason"], note["pid"], note["session"], note["run_s"]) == ("failed", 77, "s_1", 1.0)
    # the time of the end is that of the command, however long it took until nobody had answered
    def slow(*a, **k):
        time.sleep(0.5)
        raise TimeoutError()
    ended = time.time() - 1.5
    run_endings.tell(slow, "j_1", dict(body, ended_s_ago=1.5))
    assert abs(run_endings.read(folder, "j_1")["ended_at"] - ended) < 0.3
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:1")                 # somebody else's coordinator
    assert not run_endings.leave("j_9", body)


@pytest.mark.parametrize("back,over", [(False, False), (True, False), (False, True)])
def test_a_command_that_ran_directly_tells_how_it_ended(world, monkeypatch, back, over):
    """Gone for a minute while the command waited, so it ran without its lease: not "cancelled"."""
    monkeypatch.setenv("LOADCAP_HOME", str(world.path))
    monkeypatch.setattr(core_mod, "ENDINGS_DIR", run_endings.folder(str(world.path / "run"), core_mod.PORT))
    jid, _ = world.job(started=False)
    up = [back]

    def api(method, path, body=None, timeout=10):
        if not up[0]:
            raise OSError("down")
        if method == "POST":
            world.core.report_state(jid, body)
    t = run_retry.Tidy(api, jid, None, None, runs=True)
    assert t.once() == back
    assert world.ends(jid) == ("running", None) and world.core.runs_directly(world.core.job(jid)) == back
    m = run_memory.Limit(8, None, ["x"])
    m.over = over
    assert t.ran(3, m.report()) == 3
    t.finish()
    world.core.take_endings()
    assert world.ends(jid) == ("finished", "failed")
    assert world.core.job(jid)["reason"] == ("ended at its memory limit of 8 GB (--max-ram)" if over else None)


def test_the_reason_counts_also_when_the_job_was_unknown_by_then(world):
    jid, _ = world.job(started=False)
    world.core.report_state(jid, {"state": "finished", "exited": True, "end_reason": "unknown"})
    m = run_memory.Limit(8, None, ["x"])
    m.over = True
    world.core.report_state(jid, dict({"state": "finished", "exited": True, "wrapper": True, "end_reason": "failed"}, **m.report()))
    assert world.core.job(jid)["reason"] == "ended at its memory limit of 8 GB (--max-ram)"


def test_run_reports_why_the_command_never_ran():
    assert cli._why_not_started(["x"], FileNotFoundError()) == "command not found: x"
    assert cli._why_not_started(["x"], PermissionError(13, "Permission denied")) == "cannot run x: Permission denied"


@pytest.mark.parametrize("nohup, when, code", [(True, "running", 7), (True, "queued", 7), (True, "direct", 7), (False, "running", 129),
                                               (False, "queued", 129)])
def test_a_hangup_ends_it_unless_it_was_started_with_nohup(real, tmp_path, nohup, when, code):
    """The hangup goes to the whole group, as when a terminal closes. The command sends itself another one: it inherits the nohup."""
    ran, go = tmp_path / "ran", tmp_path / "go"
    if when == "queued":
        holder = real.run("holder", "cat")
        real.until(lambda: (real.job("holder") or {}).get("pid"))
        real.ask("PUT", "/settings", {"max_mac_jobs": 1})
    env = real.inst.env(**({"LOADCAP_URL": "http://127.0.0.1:9"} if when == "direct" else {}))
    p = subprocess.Popen((["nohup"] if nohup else []) + [
        sys.executable, "-m", "loadcap", "run", "--quiet", "--cpu", "0.5", "--ram", "0", "--label", "hup", "--",
        "sh", "-c", "echo x > '%s'; while [ ! -e '%s' ]; do sleep 0.1; done; kill -HUP $$; exit 7" % (ran, go)], env=env, start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),        # (the tests themselves may have been started with nohup)
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    real.procs.append(p)
    if when == "queued":
        real.until(lambda: [l for l in real.ask("GET", "/leases") if l["status"] == "queued"])
    else:
        real.until(ran.exists)
        if when == "running":
            real.until(lambda: (real.job("hup") or {}).get("pid"))
    os.killpg(p.pid, signal.SIGHUP)
    if nohup:
        time.sleep(0.5)             # (a hangup that ends it does so at once)
        assert p.poll() is None and (when == "queued") != ran.exists()
        go.touch()
        if when == "queued":
            holder.stdin.close()
    assert p.wait(60) == code
    if when != "direct":
        assert real.until(lambda: (lambda j: j["state"] == "finished" and j)(real.job("hup")))["end_reason"] == (
            "cancelled" if when == "queued" and not nohup else "failed")
