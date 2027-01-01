"""How a `loadcap run` job ended, said honestly: also when the coordinator was away, and when the command never ran."""
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error

import pytest

from loadcap import db as db_mod, process_id, run_cmd, run_endings, run_memory, run_retry, system
from loadcap import core as core_mod
from loadcap.core import Core
from loadcap.core.validate import ApiError
from loadcap.db import DB
from quick_queue import FrequentChecks, QUICK_RUN
from made_up import ask as submit, coordinator, lease
from real_runs import ask, gone, until

AWAY = "ended while loadcap was away: check the output"


# --------------------------------------------------------------------------- real processes and a real coordinator
class Real(object):
    def __init__(self, inst):
        self.inst, self.procs = inst, []
        self.settings = self.ask("GET", "/settings")
        self.earlier = {j["id"] for j in self.ask("GET", "/state")["jobs"]}        # (those of other tests)

    def ask(self, method, path, body=None):
        return ask(self.inst, method, path, body)

    def refuses(self, path):
        try:
            self.ask("POST", path, {})
        except urllib.error.HTTPError as e:
            return e.code
        return None

    def run(self, label, *cmd, **kw):
        cpu, env = kw.pop("cpu", "0.5"), dict(self.inst.env(), **kw)
        return self.popen([sys.executable, "-c", QUICK_RUN, "run", "--quiet", "--cpu", cpu, "--ram", "0", "--label", label, "--"] + list(cmd),
                          env=env, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def popen(self, argv, **kw):
        self.procs.append(subprocess.Popen(argv, **kw))
        return self.procs[-1]

    def job(self, label):
        return next((j for j in self.ours("/state") if j["label"] == label), None)

    def ours(self, path):
        """The jobs of this test in the answer to GET /state or GET /jobs."""
        got = self.ask("GET", path)
        return [j for j in (got if isinstance(got, list) else got["jobs"]) if j["id"] not in self.earlier]

    def do(self, what, jid):
        return self.ask("POST", "/jobs/%s/%s" % (jid, what), {})

    def until(self, what, seconds=45):
        return until(what, lambda: [(j["label"], j["state"], j["end_reason"]) for j in self.ours("/state")], seconds)

    def started(self, label):
        """The job, once the coordinator knows its process."""
        try:
            return self.until(lambda: next((j for j in [self.job(label)] if j and j["pid"]), None))
        except AssertionError as e:         # (perhaps the last one runs without the coordinator: it says why)
            self.procs[-1].terminate()
            try:
                said = self.procs[-1].communicate(timeout=20)
            except subprocess.TimeoutExpired as late:
                said = late.output, late.stderr         # (its own words leave them out)
            raise AssertionError("%s\nthe last run said: %s" % (e, said))

    def direct(self, label):
        """The job, once the coordinator knows that its command runs outside the queue."""
        return self.until(lambda: next((j for j in [self.job(label)] if j and "outside the queue" in (j["reason"] or "")), None))

    def waits(self):
        """The id of the job that is in line, once there is one."""
        return self.until(lambda: next((l["job_id"] for l in self.ask("GET", "/leases") if l["status"] == "queued"), None))

    def agent(self):
        """-> (its session, a function: the states of its jobs that it hears of)"""
        sid = self.ask("POST", "/sessions", {"name": "agent"})["session_id"]
        return sid, lambda: [c["state"] for c in self.ask("POST", "/sessions/%s/heartbeat" % sid, {})["job_changes"]]

    def close(self):
        """End what still runs. A kill would leave the command of a `loadcap run` behind, so that is only for one that doesn't end.
        (When the tests themselves are killed, nothing gets here: what waits for a file in them gives up after some minutes.)"""
        left = [p for p in self.procs if p.poll() is None]
        for p in left:
            p.terminate()
        for p in left:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        now = self.ask("GET", "/settings")
        self.ask("PUT", "/settings", {k: self.settings[k] for k in ("max_cpu_cores", "max_mac_jobs") if now[k] != self.settings[k]})
        for j in self.ours("/state"):
            if j["state"] == "paused":
                self.do("cancel", j["id"])
        self.until(lambda: self.ask("GET", "/leases") == [] and all(j["state"] == "finished" for j in self.ours("/state")))


@pytest.fixture(scope="module")
def shared():
    with FrequentChecks(allow_relaunch=True) as inst:
        yield inst


@pytest.fixture
def real(shared):
    r = Real(shared)
    yield r
    r.close()


@pytest.fixture
def own():
    """With a coordinator that no other test uses."""
    with FrequentChecks(allow_relaunch=True) as inst:
        r = Real(inst)
        yield r
        r.close()


def test_a_command_that_ends_while_the_coordinator_is_away(own, tmp_path):
    go, ran = tmp_path / "go", tmp_path / "ran"
    wait = "while [ ! -e '%s' ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done; echo x >> '%s'; " % (go, ran)
    with open(os.path.join(own.inst.home, "config.json"), "w") as f:
        f.write('{"job_max_ram_gb": 0.3}')
    fill = shlex.join([sys.executable, "-c", "import time; x = b'x' * (900 << 20); time.sleep(20)"])
    ps = [own.run("ok", "sh", "-c", wait), own.run("bad", "sh", "-c", wait + "exit 31"),
          own.run("nobody", "sh", "-c", wait, LOADCAP_HOME=str(tmp_path / "not-there")),     # (it cannot write to the home)
          own.run("runaway", "sh", "-c", wait + fill)]
    own.until(lambda: all((own.job(x) or {}).get("pid") for x in ("ok", "bad", "nobody", "runaway")))
    own.inst.proc.kill()
    own.inst.proc.wait()
    go.write_text("")
    assert [p.wait(30) for p in ps] == [0, 31, 0, 122]
    back = time.time()
    own.inst.start()
    ok, bad = own.job("ok"), own.job("bad")                               # known from the first answer on
    assert [(j["state"], j["end_reason"]) for j in (ok, bad)] == [("finished", "done"), ("finished", "failed")]
    assert (ok["reason"], bad["reason"]) == (None, "exit code 31")
    j = own.job("runaway")
    assert (j["end_reason"], j["reason"]) == ("failed", "ended at its memory limit of 0.3 GB (job_max_ram_gb in config.json)")
    assert ok["ended_at"] < back and ok["run_s"] <= ok["ended_at"] - ok["created_at"] + 0.1
    lost = own.until(lambda: next((j for j in [own.job("nobody")] if j["state"] != "running"), None))
    assert (lost["state"], lost["end_reason"], lost["reason"], lost["run_s"]) == ("finished", "unknown", AWAY, None)
    assert [own.refuses("/jobs/%s/resume" % j["id"]) for j in (ok, bad, lost)] == [409] * 3
    assert own.ask("POST", "/resume-all", {}) == {"ok": True, "jobs": 0}
    assert {j["state"] for j in own.ours("/state")} == {"finished"}
    assert own.ask("GET", "/leases") == [] and run_endings.waiting(endings(own.inst)) == []
    assert {s["status"] for s in own.ask("GET", "/state")["sessions"] if s["id"] in (ok["session_id"], bad["session_id"])} == {"ended"}
    assert ran.read_text() == "x\n" * 4                                     # nothing ran a second time


@pytest.mark.parametrize("cmd, coordinator, code", [("exit 0", True, 0), ("exit 7", True, 7), ("kill -9 $$", True, 137), ("exit 7", False, 7)])
def test_loadcap_run_is_gone_before_python_ends_beside_its_threads(shared, tmp_path, cmd, coordinator, code):
    """Python frees at its end what daemon threads still use. One that woke up at that moment crashed `loadcap run`: once in CI, -11 for a
    command that had passed. The race can't be made here, so: Python's end (it begins with threading._shutdown) is never reached."""
    env = shared.env() if coordinator else dict(shared.env(), LOADCAP_URL="http://127.0.0.1:9")
    never = "import os, threading; threading._shutdown = lambda: os._exit(99)\n"
    p = subprocess.run([sys.executable, "-c", never + QUICK_RUN, "run", "--cpu", "0.1", "--ram", "0", "--", "sh", "-c", "echo said; " + cmd],
                       env=env, capture_output=True, text=True, timeout=60)
    assert (p.returncode, p.stdout) == (code, "said\n"), p.stderr
    assert "Traceback" not in p.stderr


@pytest.mark.parametrize("rc, words", [(3, "exit code 3"), (-11, "crashed (SIGSEGV)"), (-9, "ended from outside (SIGKILL)"),
                                       (-2, "interrupted (Ctrl-C)"), (-250, "ended by signal 250"),
                                       (-13, "ended by SIGPIPE"), (0xC0000005, "crashed (0xC0000005)"), (0xC000013A, "interrupted (Ctrl-C)"),
                                       (0xC0000142, "it or a program of it could not start (0xC0000142): mostly its console window is gone")])
def test_the_words_for_how_a_command_failed(rc, words):
    assert run_endings.why_failed(rc) == words


def test_a_run_in_a_container_with_the_network_of_the_host(real, tmp_path):
    """Its process numbers are those of the container. The lease was freed while the command ran, and Stop ended whatever
    program of the user had that number on the host."""
    other = real.popen(["sh", "-c", "while kill -0 %d; do sleep 1; done" % os.getpid()], stderr=subprocess.DEVNULL, start_new_session=True)
    inside = tmp_path / "inside.py"
    inside.write_text("""import sys
from loadcap import cli, process_id
process_id.myself = lambda pid=None: {"pid": 7, "birth": 12345.0}
real = cli.api
def api(method, path, body=None, **k):
    if body and body.get("pid"):
        body = dict(body, pid=%d)
    return real(method, path, body, **k)
cli.api = api
sys.exit(cli.main(sys.argv[1:]))
""" % other.pid)
    go = tmp_path / "go"
    p = real.popen([sys.executable, str(inside), "run", "--cpu", "1", "--ram", "0", "--label", "inside", "--",
                    "sh", "-c", "while [ ! -e '%s' ]; do kill -0 $PPID && kill -0 %d || exit 9; sleep 0.1; done; exit 3" % (go, os.getpid())],
                   env=real.inst.env(), stderr=subprocess.PIPE)       # (it ends with its `loadcap run`, and with this test)
    j = real.until(lambda: next((j for j in [real.job("inside")] if j and j["reported"]), None))
    assert j["pid"] is None and [x["status"] for x in real.ask("GET", "/leases")] == ["granted"]
    real.do("stop", j["id"])
    time.sleep(0.5)                 # (the coordinator looks ten times a second)
    assert other.poll() is None and p.poll() is None
    go.write_text("")
    assert p.wait(30) == 3 and b"doesn't see the command" in p.stderr.read()
    assert real.until(lambda: real.ask("GET", "/leases") == [])


def test_an_estimate_is_only_shown_when_somebody_gave_one(real):
    real.ask("PUT", "/settings", {"max_cpu_cores": 2})
    for label, given in (("no estimate", ()), ("with one", ("--est", "7"))):
        real.popen([sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0", "--label", label, *given, "--", "sleep", "30"],
                   env=real.inst.env())
        j = real.until(lambda: real.job(label))
        lease = real.until(lambda: next((x for x in real.ask("GET", "/leases") if x["job_id"] == j["id"]), None))
        assert lease["est_minutes"] == (7 if given else None)


def endings(inst):
    return os.path.join(inst.home, "run", "endings-%d" % inst.port)


def test_refused_missing_waiting_and_plain(real):
    real.ask("PUT", "/settings", {"max_cpu_cores": 1})      # (below the 2 cores of a small machine, which would refuse it in other words)
    assert real.run("too big", "true", cpu="2").wait(30) == 1
    real.ask("PUT", "/settings", {"max_cpu_cores": 2})
    assert real.run("missing", "/no/such/program").wait(30) == 127
    j = real.job("too big")
    assert (j["state"], j["end_reason"], j["run_s"], j["started_at"]) == ("finished", "refused", None, None)
    assert "more than your cap of 1" in j["reason"]
    j = real.job("missing")
    assert (j["end_reason"], j["reason"], j["run_s"]) == ("not_started", "command not found: /no/such/program", None)
    # what it waited is not what it ran, and a plain command has no save to stop after
    holder = real.run("holder", "cat", cpu="2")
    j = real.started("holder")
    assert j["can_stop_after_save"] is False and real.refuses("/jobs/%s/stop-after-save" % j["id"]) == 409
    instant = real.run("instant", "true")
    real.waits()
    # (Linux says when it was booted in whole seconds, so there the start of a process can be up to a second early)
    early = 1.0 if sys.platform.startswith("linux") else 0.0
    time.sleep(0.5 + early)
    holder.stdin.close()
    assert instant.wait(40) == 0 and holder.wait(30) == 0
    j = real.job("instant")
    # the wait counted as running too would be more than all the time there was, however slow the machine is
    assert j["waited_for"] == "CPU cores" and j["wait_s"] >= 0.5 and j["wait_s"] + j["run_s"] < j["ended_at"] - j["created_at"] + 0.2 and \
        -0.5 < j["ended_at"] - j["started_at"] - j["run_s"] < 0.5 + early, j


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
        self.core = coordinator(path / "e.db")

    def end(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    def restart(self):
        self.core = Core(DB(str(self.path / "e.db")))
        self.core.on_startup()

    def job(self, started=True, waiter=None, command=("sleep", "300"), slots=None, **more):
        """A `loadcap run` (this process, unless another one is given) and its command. -> (job id, command)"""
        c = self.core
        sid = c.register_session({"name": "n"})["session_id"]
        who = process_id.myself() if waiter is None else {"pid": waiter.pid, "birth": process_id.birth(waiter.pid)}
        jid = c.create_job(dict({"session_id": sid, "backend": "mac", "label": "build", "resume_cmd": "make", "cwd": str(self.path),
                                 "waiter": who}, **more))["job_id"]
        self.lease = c.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 1, "ram_gb": 1, "slots": slots})["lease_id"]
        if not started:
            return jid, None
        p = self.sleeper(command)
        c.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
        return jid, p

    def sleeper(self, command=("sleep", "300")):
        p = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True)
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

    def says(self, jid, how, **more):
        """Its `loadcap run` reports the end."""
        self.core.report_state(jid, dict({"state": "finished", "exited": True, "wrapper": True, "end_reason": how}, **more))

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
    world.says(jid, "done", run_s=3)
    j = world.core.job(jid)                                 # ...and now it does
    assert (j["state"], j["end_reason"], j["reason"], j["run_s"]) == ("finished", "done", None, 3)


@pytest.mark.parametrize("reason", ["user", "sleep", "heat"])
@pytest.mark.parametrize("how, code", [("done", 0), ("failed", 1)])
def test_a_pause_that_comes_as_the_command_ends_does_not_change_how_it_ended(world, reason, how, code):
    jid, p = world.job()
    world.kill(p)
    world.core.request_pause(jid, reason)
    world.core.request_resume(jid)                          # (nothing to go on with: it is not run a second time)
    answer = world.core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": how})
    assert run_endings.by_loadcap(answer, code) is None
    assert world.ends(jid) == ("finished", how) and world.lease_status() == "released"


def test_the_place_of_a_killed_loadcap_run_is_free_once_nothing_of_its_command_runs(world, monkeypatch):
    clock = time.time()
    monkeypatch.setattr(core_mod, "now", lambda: clock)
    waiter = world.sleeper()
    jid, p = world.job(waiter=waiter, command=["sh", "-c", "sleep 300 & echo $!; wait"])
    child = int(p.stdout.readline())
    try:
        world.kill(p)
        for _ in range(2):
            world.core.killed_tick()
            clock += 2
        assert world.ends(jid) == ("running", None)         # (its `loadcap run` is there, and says it)
        world.kill(waiter)
        for restart in (False, True):
            if restart:
                world.restart()
                assert world.core._authority(world.core.job(jid))[0] is None  # (no leader to identify the group by)
            world.core.killed_tick()
            clock += 2
            world.core.killed_tick()
            world.core.check_jobs()
            assert world.ends(jid) == ("running", None) and world.lease_status() == "granted"  # (the child holds its memory)
    finally:
        os.kill(child, signal.SIGKILL)
    until(lambda: gone(child))
    world.core.killed_tick()
    assert system.WINDOWS or world.lease_status() == "granted"      # (run_guard.py may be just saying it)
    clock += 2
    world.core.killed_tick()
    assert world.ends(jid)[0] == "finished" and world.lease_status() == "released"


@pytest.mark.parametrize("action, end", [("request_stop", "stopped"), ("cancel", "cancelled")])
def test_stopping_a_group_without_its_leader_after_a_restart_keeps_its_slot(world, monkeypatch, action, end):
    monkeypatch.setattr(core_mod, "ALLOW_RELAUNCH", False)
    waiter = world.sleeper()
    jid, p = world.job(waiter=waiter, command=["sh", "-c", "sleep 300 & echo $!; wait"], slots=["simulator"])
    child = int(p.stdout.readline())
    try:
        _, second = submit(world.core, "next", ram=0, slots=["simulator"])
        assert second["status"] == "queued"
        world.kill(p)
        world.kill(waiter)
        world.restart()
        assert world.core._authority(world.core.job(jid))[0] is None
        getattr(world.core, action)(jid)
        assert world.lease_status() == "granted" and lease(world.core, second["lease_id"])["status"] == "queued"
        world.restart()        # the request survives a second restart, still without authority to signal
        with monkeypatch.context() as m:
            m.setattr(core_mod, "group_members", lambda pgid: None)
            world.core._stops_tick(False)
        world.core.check_jobs()
        assert not gone(child) and world.core._authority(world.core.job(jid))[0] is None
        assert world.lease_status() == "granted" and lease(world.core, second["lease_id"])["status"] == "queued"
    finally:
        if not gone(child):
            os.kill(child, signal.SIGKILL)
    until(lambda: gone(child))
    world.core._stops_tick(False)
    world.core.check_jobs()
    assert world.ends(jid) == ("finished", end) and world.lease_status() == "released"
    assert lease(world.core, second["lease_id"])["status"] == "granted"


def test_a_killed_loadcap_run_that_left_word_of_the_end(world):
    waiter = world.sleeper()
    jid, p = world.job(waiter=waiter)
    world.kill(p)
    world.kill(waiter)
    world.note(jid, pid=p.pid)
    world.core.killed_tick()
    world.core._killed[jid] = 0
    world.core.killed_tick()
    assert world.ends(jid) == ("finished", "done") and world.lease_status() == "released"


def test_a_command_that_is_over_before_we_hear_of_it_has_not_crashed(world):
    jid, _ = world.job(started=False)
    p = world.sleeper()
    world.kill(p)
    world.core.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
    world.core.check_jobs()                                 # just now, before its `loadcap run` says how it ended
    assert world.ends(jid) == ("running", None)
    world.says(jid, "done")
    assert world.ends(jid) == ("finished", "done") and world.lease_status() == "released"


def test_a_paused_command_that_goes_on_and_ends_while_we_are_away(world):
    jid, p = world.job()
    world.core.request_pause(jid)
    world.kill(p)
    world.note(jid, pid=p.pid)
    world.restart()
    assert world.ends(jid) == ("finished", "done")


@pytest.mark.parametrize("end, state", [("done", ("finished", "done")), ("failed", ("finished", "stopped"))])
def test_a_command_the_user_had_stopped(world, end, state):
    """It ended by our SIGTERM: stopped, as always. Unless it had done its work."""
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
    run_retry.PAUSE_S, run_retry.Tidy.SOON_S, run_retry.Tidy.EVERY_S = 0.1, (), 0.1
if fault == "away":
    run_retry.GIVE_UP_S = 0.3


def api(method, path, body=None, timeout=10):
    at = (method, path.rsplit("/", 1)[-1])
    if fault == "polls" and os.path.exists(os.environ["GIVE_UP"]):     # (a minute is over)
        run_retry.GIVE_UP_S = 0.3
        if method == "GET" and path.startswith("/jobs/"):
            print("is it on hold?", flush=True)
    if (fault == "away" or fault == "polls" and at == ("GET", "leases")) and ("POST", "leases") in seen and not os.path.exists(os.environ.get("BACK", "")):
        raise TimeoutError()        # (once it has asked for its place: the first GET /leases looks for a job around it)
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
    return real.popen([sys.executable, "-c", FAULTS, fault, "run", "-q", "--cpu", "0.5", "--ram", "0", "--label", label, "--"] + list(cmd),
                      env=dict(real.inst.env(), **env), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def test_a_queued_job_that_is_stopped_stays_paused_and_one_that_is_cancelled_ends(real):
    real.ask("PUT", "/settings", {"max_cpu_cores": 2})
    real.run("holder", "cat", cpu="2")
    real.started("holder")
    for label, what, state in (("stopped", "stop", ("paused", None, "user")), ("dropped", "cancel", ("finished", "cancelled", None))):
        p = real.run(label, "true", cpu="1")
        real.do(what, real.waits())
        assert p.wait(30) == 1
        j = real.job(label)
        assert (j["state"], j["end_reason"], j["reason"]) == state and j["pid"] is None
    # interrupted by its own terminal: over
    p = real.run("interrupted", "true", cpu="1")
    real.waits()
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == 143 and real.job("interrupted")["end_reason"] == "cancelled"


def guard_asks(real, j):
    """What the memory guard has asked of the job, without a shortage of memory."""
    db = sqlite3.connect(os.path.join(real.inst.home, "test.db"), timeout=10)
    with db:
        db.execute("UPDATE jobs SET state='pausing', desired='paused', reason='guard', exit_after_save=1 WHERE id=?", (j["id"],))
    db.close()


def test_the_guard_ended_a_command_and_the_coordinator_restarts_just_then(own):
    patient = QUICK_RUN.replace("cli.main()", "from loadcap import run_cmd; run_cmd.RESTART_S = 90; cli.main()")
    ends = {}
    for label in ("by the guard", "from outside"):
        ends[label] = own.popen([sys.executable, "-c", patient, "run", "--quiet", "--cpu", "0.5", "--ram", "0", "--label", label, "--", "sleep", "300"],
                                env=own.inst.env(), stderr=subprocess.PIPE)
    job = own.started("by the guard")
    own.started("from outside")
    ends["by the guard"].send_signal(signal.SIGWINCH)       # resizing the terminal did not end the command
    guard_asks(own, job)
    own.inst.proc.kill()
    own.inst.proc.wait()
    ends["from outside"].send_signal(signal.SIGTERM)            # (this one knows who did it, and doesn't wait)
    assert b"loadcap run" not in ends["from outside"].communicate(timeout=60)[1]
    os.kill(job["pid"], signal.SIGTERM)
    until(lambda: run_endings.read(endings(own.inst), job["id"]), "the word it leaves")
    own.inst.start()
    p = ends["by the guard"]
    assert (run_endings.BY_GUARD % 143).encode() in p.communicate(timeout=60)[1] and p.returncode == 143
    assert own.job("by the guard")["reason"] == "guard"


def test_a_command_that_loadcap_ended_says_so(real):
    """Its agent would take the exit code for a failure, and start it again."""
    def guard(j):
        guard_asks(real, j)
        os.kill(j["pid"], signal.SIGTERM)

    def paused_and_killed(j):
        real.do("pause", j["id"])
        os.kill(j["pid"], signal.SIGKILL)
    stop, cancel = (lambda j, what=what: real.do(what, j["id"]) for what in ("stop", "cancel"))
    sleep = "echo up; exec sleep 60"
    # as ninja does, whose compilers can take a moment longer: it has a code of its own, and ends before its children
    ninja = "trap 'exit 2' TERM; (trap '' TERM; exec sleep 60) & echo up; while :; do sleep 0.1; done"
    turbo = "trap 'exit 0' TERM; echo up; while :; do sleep 0.1; done"      # (an agent would take that for a finished build)
    by_guard, by_user = ["the memory guard stopped this command"], ["did not fail by itself", "asks its user"]
    for n, (script, end, code, says) in enumerate((
            (sleep, guard, 143, by_guard), (sleep, lambda j: os.kill(j["pid"], signal.SIGTERM), 143, []), (sleep, paused_and_killed, 137, []),
            (sleep, stop, 143, by_user), (sleep, cancel, 143, by_user), (ninja, stop, 2, by_user), (ninja, cancel, 2, by_user),
            (turbo, stop, 143, by_user), (turbo, cancel, 143, by_user), (turbo, lambda j: os.kill(j["pid"], signal.SIGTERM), 0, []))):
        p = real.popen([sys.executable, "-m", "loadcap", "run", "-q", "--cpu", "0.5", "--ram", "0", "--label", "run %d" % n, "--", "sh", "-c", script],
                       env=real.inst.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert p.stdout.readline() == "up\n"
        j = real.started("run %d" % n)
        end(j)
        assert p.wait(timeout=30) == code
        if script == ninja:
            os.killpg(j["pid"], signal.SIGKILL)
        said = p.communicate(timeout=30)[1]
        assert [w for w in by_guard + by_user if w in said] == says, (n, said)


def test_who_ended_the_command():
    """By what the coordinator says, not by the exit code: make and ninja have one of their own when they are stopped."""
    guard, stopped = {"reason": "guard", "desired": "paused"}, {"reason": "user", "state": "pausing"}
    sandbox = {"job": guard, "reason": "fits"}
    for answer, word in ((guard, "memory guard"), (sandbox, "memory guard"), (stopped, "loadcap stop"), (dict(stopped, state="paused"), "loadcap stop"),
                         ({"state": "finished", "cancel": True}, "loadcap cancel"), ({"job": {"cancel": True}}, "loadcap cancel")):
        assert all(word in run_endings.by_loadcap(answer, code) and "(exit code %d)" % code in run_endings.by_loadcap(answer, code) for code in (143, 137, 2))
    for answer in (dict(guard, end_reason="failed"), dict(guard, state="needs_relaunch"), stopped, {"state": "finished", "cancel": True}):
        assert "(exit code 143)" in run_endings.by_loadcap(answer, 0)
    assert run_endings.by_loadcap(dict(guard, state="finished", end_reason="done"), 0) is None      # (only asked, and it was done before)
    for answer in (None, {}, {"reason": None}, {"job": {"reason": None}, "reason": "guard"}, {"reason": "guard", "desired": "running"},
                   {"reason": "user", "state": "finished"}, {"state": "finished", "reason": "exit code 2"}):
        assert run_endings.by_loadcap(answer, 143) is None and run_endings.by_loadcap(answer, 0) is None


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
    p = with_fault(real, "lease", "direct", "cat")
    j = real.direct("direct")
    assert p.poll() is None and (j["state"], j["exited"], j["end_reason"], j["ended_at"], j["run_s"]) == ("running", False, None, None, None)
    assert j["runs_directly"] is True and real.ask("GET", "/leases") == []       # (so the dashboard shows no buttons for it)
    for what in ("pause", "stop", "cancel"):
        with pytest.raises(urllib.error.HTTPError) as e:
            real.do(what, j["id"])
        assert e.value.code == 409 and "outside the queue: loadcap can't stop it" in e.value.read().decode()
    time.sleep(0.2)                 # (so that its end can't be taken for its start)
    end = time.time()
    p.stdin.close()
    assert p.wait(30) == 0
    j = real.job("direct")
    assert j["runs_directly"] is False and j["end_reason"] == "done" and j["reason"] is None and j["ended_at"] > end - 0.05
    assert with_fault(real, "lease", "gone", "/no/such/program").wait(30) == 127
    j = real.job("gone")
    assert (j["end_reason"], j["reason"], j["run_s"]) == ("not_started", "command not found: /no/such/program", None)
    # killed, so nobody says how it ended
    p = with_fault(real, "lease", "killed", "cat")
    real.direct("killed")
    p.kill()
    p.wait(10)
    p.stdin.close()
    real.until(lambda: real.job("killed")["state"] == "finished")
    j = real.job("killed")
    assert (j["end_reason"], j["reason"]) == ("unknown", run_endings.DIRECT_UNKNOWN)


def test_nobody_hears_of_an_end_before_a_direct_run_has_ended(real):
    """An agent that waits for the job would start its next step too early."""
    sid, beat = real.agent()
    ended = lambda: [e["msg"] for e in real.ask("GET", "/state")["events"]  # noqa: E731
                     if "'heard of'" in e["msg"] and re.search("finished|ended", e["msg"])]
    p = with_fault(real, "lease", "heard of", "cat", LOADCAP_SESSION_ID=sid)
    jid = real.direct("heard of")["id"]
    assert [[j["id"] for j in real.ours("/jobs?state=" + s)] for s in ("running", "finished")] == [[jid], []]
    assert real.ask("GET", "/jobs/%s/control" % jid)["state"] == "running"
    assert real.ask("POST", "/pause-all", {}) == {"ok": True, "jobs": 0, "direct": 1}
    assert real.ask("POST", "/sessions/%s/pause" % sid, {})["ok"] and real.job("heard of")["state"] == "running"
    assert beat() == [] and ended() == [] and p.poll() is None
    p.stdin.close()
    assert p.wait(30) == 0
    assert beat() == ["finished"] and ended() == ["'heard of' finished (done)"]


def test_a_direct_run_keeps_its_own_session_until_it_ends(real):
    p = with_fault(real, "lease", "alone", "cat")
    real.direct("alone")
    own = lambda: next(s for s in real.ask("GET", "/state")["sessions"] if s["id"] == real.job("alone")["session_id"])  # noqa: E731
    assert own()["status"] == "active" and p.poll() is None
    p.stdin.close()
    assert p.wait(30) == 0 and own()["status"] == "ended"


def queued(real, fault, label, *cmd, **env):
    """A run of an agent that waits because all cores are taken. -> its process, the job, the states the agent hears of"""
    real.ask("PUT", "/settings", {"max_cpu_cores": 1})
    real.run("holder", "cat", cpu="1")
    real.started("holder")
    sid, beat = real.agent()
    return with_fault(real, fault, label, *cmd, LOADCAP_SESSION_ID=sid, **env), real.waits(), beat


@pytest.mark.parametrize("what, state", [("cancel", ("finished", "cancelled")), ("stop", ("paused", None))])
def test_a_job_that_was_ended_while_its_polls_failed_never_starts(real, tmp_path, what, state):
    late = tmp_path / "late"
    p, jid, beat = queued(real, "polls", "ended", "touch", str(tmp_path / "ran"), GIVE_UP=str(late))
    real.do(what, jid)
    late.touch()
    assert beat() == [state[0]] and p.wait(30) == 1
    j = real.job("ended")
    assert not (tmp_path / "ran").exists() and (j["state"], j["end_reason"]) == state and beat() == []


def test_a_job_that_was_paused_while_its_polls_failed_can_be_resumed(real, tmp_path):
    ran, back, late = tmp_path / "ran", tmp_path / "back", tmp_path / "late"
    p, jid, beat = queued(real, "polls", "held", "touch", str(ran), BACK=str(back), GIVE_UP=str(late))
    real.do("pause", jid)
    late.touch()
    assert [p.stdout.readline() for _ in range(2)] == ["is it on hold?\n"] * 2        # (after the first answer it went on waiting)
    assert p.poll() is None and real.job("held")["state"] == "paused" and beat() == ["paused"]
    back.touch()
    assert real.do("resume", jid)["state"] == "running" and not ran.exists()
    real.do("cancel", real.job("holder")["id"])
    assert p.wait(30) == 0 and ran.exists() and real.job("held")["end_reason"] == "done"


@pytest.mark.parametrize("what", ["cancel", "stop"])
def test_an_end_that_came_after_the_start_is_taken_back(real, tmp_path, what):
    ran, back, go = (str(tmp_path / n) for n in ("ran", "back", "go"))
    p, jid, beat = queued(real, "away", "late", "sh", "-c", 'touch "$0"; while [ ! -e "$1" ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done', ran, go, BACK=back)
    real.until(lambda: os.path.exists(ran))
    real.do(what, jid)           # it is only a waiting job for the coordinator
    assert beat() == [{"cancel": "finished", "stop": "paused"}[what]]
    open(back, "w").close()
    real.until(lambda: real.job("late")["state"] == "running", 9)
    assert beat() == ["running"] and p.poll() is None and real.refuses("/jobs/%s/cancel" % jid) == 409
    assert any("too late: the command had been started" in e["msg"] for e in real.ask("GET", "/state")["events"])
    open(go, "w").close()
    assert p.wait(30) == 0 and real.job("late")["end_reason"] == "done" and beat() == ["finished"]


def test_nothing_resumes_a_command_that_ends_after_a_stop(world):
    """It had its SIGTERM: a Resume said "running" for a moment, and the end counted as its own failure."""
    jid, p = world.job()
    world.core.db.update("jobs", "id", jid, {"state": "pausing", "desired": "paused", "reason": "user", "exit_after_save": 1, "stop_gen": 1})
    world.core._stops[jid] = {"gen": 1, "stage": "term", "at": time.time(), "asked_at": time.time(), "kind": "group", "pid": p.pid,
                              "started": None, "prev": {"desired": "running"}, "force_now": True}
    with pytest.raises(Exception, match="stopped for good"):
        world.core.request_resume(jid)
    assert world.core.resume_all()["jobs"] == 0 and world.core.job(jid)["desired"] == "paused"


def test_a_stop_for_good_that_came_after_the_start_is_taken_back(world):
    """The same, where relaunching is off (above it is allowed)."""
    jid, _ = world.job(started=False)
    world.core.request_stop(jid)
    world.core.report_state(jid, {"state": "running", "direct": True})
    assert world.ends(jid) == ("finished", "stopped")           # (`loadcap run` hears it and starts nothing)
    world.core.report_state(jid, {"state": "running", "direct": True, "child": process_id.myself()})
    assert world.ends(jid) == ("running", None)


def test_a_command_that_ended_before_it_could_be_said_that_it_ran(world):
    jid, _ = world.job(started=False)
    world.core.cancel(jid)
    child = process_id.myself()
    world.says(jid, "not_started", direct=True)
    assert world.ends(jid) == ("finished", "cancelled")         # (it never ran)
    world.says(jid, "done", direct=True, child=child)
    assert world.ends(jid) == ("finished", "done")
    world.core.report_state(jid, {"state": "running", "direct": True, "child": child})      # (late)
    assert world.ends(jid) == ("finished", "done")


def test_a_direct_command_outlives_its_loadcap_run(real, tmp_path):
    go, (sid, beat) = tmp_path / "go", real.agent()
    p = with_fault(real, "lease", "orphan", "sh", "-c", 'while [ ! -e "$0" ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done', str(go), LOADCAP_SESSION_ID=sid)
    pid = real.started("orphan")["pid"]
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
        if not asked.is_set():
            asked.set()
            time.sleep(1.0)
        world.core.report_state(jid, body)
    t = run_retry.Tidy(api, jid, None, None, runs=True)
    t.in_background()
    assert asked.wait(5)
    t.ran(0, {})
    t.finish()
    j = world.core.job(jid)
    assert j["end_reason"] == "done" and j["run_s"] < 0.9
    world.core.report_state(jid, {"state": "running", "direct": True})      # (one that was still on its way)
    assert world.ends(jid) == ("finished", "done")


def test_the_coordinator_soon_hears_of_a_direct_run_once_it_is_back():
    """Until then it says of a running command that it waits, or was cancelled. (FAULTS above asks far more often.)"""
    pauses, over = [], threading.Event()

    class Stop(object):
        def wait(self, pause):
            pauses.append(pause)
            if len(pauses) == 6:
                over.set()
            return over.is_set()

    def api(*a, **k):
        raise OSError("down")
    t = run_retry.Tidy(api, "j_1", None, None, runs=True)
    t.stop = Stop()
    t.in_background()
    assert over.wait(30)
    assert sum(pauses[:3]) < 9 and max(pauses) <= 10, pauses       # three times in the first seconds, and it never gives up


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
    assert world.core.job(jid)["reason"] == ("ended at its memory limit of 8 GB (--max-ram)" if over else "exit code 3")


def test_the_reason_counts_also_when_the_job_was_unknown_by_then(world):
    jid, _ = world.job(started=False)
    world.core.report_state(jid, {"state": "finished", "exited": True, "end_reason": "unknown"})
    m = run_memory.Limit(8, None, ["x"])
    m.over = True
    world.says(jid, **dict({"how": "failed"}, **m.report()))
    assert world.core.job(jid)["reason"] == "ended at its memory limit of 8 GB (--max-ram)"


@pytest.mark.parametrize("name, hint", [
    ("./build.sh", "loadcap run -- bash ./build.sh)"), (".\\Build.PS1", "loadcap run -- powershell -File .\\Build.PS1)"), ("./x.exe", None)])
def test_a_script_that_windows_does_not_start_gets_the_line_that_works(capsys, name, hint):
    e = OSError(8, "%1 is not a valid Win32 application")
    e.winerror = 193
    assert run_cmd._not_started([name, "a"], e) == 126
    err = capsys.readouterr().err
    assert "cannot run %s: %%1 is not a valid" % name in err and (hint in err if hint else "script" not in err)


def test_run_reports_why_the_command_never_ran():
    assert run_cmd.why_not_started(["x"], FileNotFoundError()) == "command not found: x"
    assert run_cmd.why_not_started(["x"], PermissionError(13, "Permission denied")) == "cannot run x: Permission denied"


@pytest.mark.parametrize("nohup, when, code", [(True, "running", 7), (True, "queued", 7), (True, "direct", 7), (False, "running", 129),
                                               (False, "queued", 129)])
def test_a_hangup_ends_it_unless_it_was_started_with_nohup(real, tmp_path, nohup, when, code):
    """The hangup goes to the whole group, as when a terminal closes. The command sends itself another one: it inherits the nohup."""
    ran, go, free = tmp_path / "ran", tmp_path / "go", tmp_path / "free"
    wait = "while [ ! -e '%s' ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done; "
    if when == "queued":
        real.run("holder", "sh", "-c", wait % free)
        real.started("holder")
        real.ask("PUT", "/settings", {"max_mac_jobs": 1})
    env = real.inst.env(**({"LOADCAP_URL": "http://127.0.0.1:9"} if when == "direct" else {}))
    p = real.popen((["nohup"] if nohup else []) + [
        sys.executable, "-c", QUICK_RUN, "run", "--quiet", "--cpu", "0.5", "--ram", "0", "--label", "hup", "--",
        "sh", "-c", "echo x > '%s'; %s kill -HUP $$; exit 7" % (ran, wait % go)], env=env, start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),        # (the tests themselves may have been started with nohup)
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if when == "queued":
        real.waits()
    else:
        real.until(ran.exists)
        if when == "running":
            real.started("hup")
    os.killpg(p.pid, signal.SIGHUP)
    if nohup:
        time.sleep(0.2)             # (a hangup that ends it does so at once; if later, it isn't exit code 7)
        assert p.poll() is None and (when == "queued") != ran.exists()
        free.touch()
        go.touch()
    assert p.wait(60) == code
    if when != "direct":
        assert real.until(lambda: (lambda j: j["state"] == "finished" and j)(real.job("hup")))["end_reason"] == (
            "cancelled" if when == "queued" and not nohup else "failed")


@pytest.mark.skipif(system.WINDOWS, reason="Windows goes by the name of the file")
@pytest.mark.parametrize("max_ram", [None, 8])
def test_a_script_without_a_first_line_for_its_shell_runs_as_in_a_shell(tmp_path, home, monkeypatch, max_ram):
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    (tmp_path / "check").write_text('echo "$1" "$2" > "%s"; exit 3\n' % (tmp_path / "out"))
    (tmp_path / "other").write_bytes(b"\x07\x00for another computer\n")
    for f in ("check", "other"):
        (tmp_path / f).chmod(0o755)
    for name in (str(tmp_path / "check"), "check"):
        cmd = [name, "a b", "$HOME"]
        assert run_memory.Limit(max_ram, None, cmd).popen(cmd).wait() == 3
        assert (tmp_path / "out").read_text() == "a b $HOME\n"
        (tmp_path / "out").unlink()
    with pytest.raises(OSError, match="Exec format error"):
        run_memory.Limit(max_ram, None, ["other"]).popen(["other"])


def test_the_system_killed_something_for_memory(real):
    """Mostly before the guard's 45 s are over: it has only asked. Without a word an agent sees 137, and runs the same again."""
    short = "from loadcap import run_endings; seen = [1]; run_endings.oom_kills = lambda: seen.append(1) or len(seen); " + QUICK_RUN
    command, part = run_endings.BY_SYSTEM % 137, run_endings.PART_BY_SYSTEM % 1
    for n, (script, asked, code, says, why) in enumerate((
            ("kill -9 $$", False, 137, command, run_endings.RAN_OUT), ("kill -9 $$", True, 137, command, run_endings.RAN_OUT),
            ("(kill -9 $$); exit 137", False, 137, command, run_endings.RAN_OUT), ("exit 1", False, 1, part, "exit code 1"),
            ("exit 143", False, 143, None, "exit code 143"), ("exit 0", False, 0, None, None))):
        p = real.popen([sys.executable, "-c", short, "run", "-q", "--cpu", "0.5", "--ram", "0", "--label", "short %d" % n, "--", "sh", "-c",
                        "echo up; read go; " + script], env=real.inst.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert p.stdout.readline() == b"up\n"
        if asked:
            guard_asks(real, real.started("short %d" % n))
        said = p.communicate(b"\n", timeout=60)[1].decode()
        assert p.returncode == code and [w for w in (command, part) if w in said] == ([says] if says else []), (n, said)
        assert "memory guard" not in said and real.job("short %d" % n)["reason"] == why


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux has it")
@pytest.mark.parametrize("before, after", [(0, 500), (200, 500), (700, 700)])
def test_the_kernel_takes_the_command_first_and_not_loadcap(before, after):
    with open("/proc/self/oom_score_adj") as f:
        ours = f.read()             # (500 on GitHub's machines)
    p = subprocess.Popen(["sh", "-c", "echo %d > /proc/$$/oom_score_adj; echo; read go; cat /proc/self/oom_score_adj" % before],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    p.stdout.readline()
    run_memory.goes_first(p.pid)
    assert int(p.communicate(b"\n", timeout=30)[0]) == after
    with open("/proc/self/oom_score_adj") as f:
        assert f.read() == ours
