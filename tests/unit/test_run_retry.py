"""`loadcap run` when the coordinator goes away before the command has started: wait for it, then run without it, and
in every case start the command once or say why not."""
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request

import pytest

from loadcap import cli, run_cmd, run_endings, run_max_wait, run_retry, service, system
from loadcap.core.validate import ApiError
from quick_queue import FrequentChecks, QUICK_RUN
from made_up import coordinator

DIRECT = "loadcap run: coordinator unavailable (no answer for a minute), running the command directly\n"
TRYING = "trying again for up to a minute"


class World(object):
    """A real Core behind api(), a clock that only sleep() moves, and things that happen at given times."""

    def __init__(self, path):
        self.path, self.t, self.log, self.at, self.fail = path, 0.0, [], [], None
        self.new_core("a")

    def new_core(self, name):
        self.core = coordinator(self.path / (name + ".db"))
        self.block()

    def block(self):
        """Another job has the whole machine."""
        sid = self.core.register_session({"name": "other"})["session_id"]
        self.other = self.core.request_lease({"session_id": sid, "backend": "mac", "cpu_cores": 8, "ram_gb": 1})["lease_id"]

    def free(self):
        self.core.release_lease(self.other)

    def sleep(self, s):
        self.t += s
        assert self.t < 500, "it waits for ever"
        for ev in [e for e in self.at if e[0] <= self.t]:
            self.at.remove(ev)
            ev[1]()

    def down(self, how=None):
        self.fail = lambda method, path: how or urllib.error.URLError(ConnectionRefusedError(61, "refused"))

    def up(self):
        self.fail = None

    def mine(self, table="jobs"):
        return [r for r in self.core.db.q("SELECT * FROM %s" % table) if r["session_id"] and r["id"] != self.other]

    def api(self, method, path, body=None, timeout=10):
        if threading.current_thread() is not threading.main_thread():
            raise OSError("(the threads are tested on their own)")
        self.log.append((method, path))
        e = self.fail and self.fail(method, path)
        if e:
            raise e
        c, p = self.core, path.strip("/").split("/")
        try:
            if (method, path) == ("GET", "/leases"):
                return c.explain_waits(c.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')"))
            if (method, path) == ("GET", "/state"):
                return c.build_state()
            if method == "GET" and p[0] == "jobs":
                return c.job_view(c.job(p[1]))
            while path == "/leases" and c.disk_looking(body):       # (app.disk_known)
                time.sleep(0.001)
            if method == "POST" and path in ("/sessions", "/jobs", "/leases"):
                return {"/sessions": c.register_session, "/jobs": c.create_job, "/leases": c.request_lease}[path](body)
            if method == "POST" and p[-1] == "state":
                return c.report_state(p[1], body)
            if method == "POST" and p[-1] == "claim":
                return c.claim(p[1])
            if method == "POST" and p[-1] == "leave":
                return c.leave_queue(p[1], body)
            if method == "DELETE":
                return (c.release_lease if p[0] == "leases" else c.end_session)(p[1])
            return {}
        except ApiError as err:
            raise http_error(err.status)


def http_error(code):
    return urllib.error.HTTPError("http://x", code, "error", {}, io.BytesIO(b"{}"))


@pytest.fixture
def world(tmp_path, monkeypatch, runs):
    w = World(tmp_path)
    clock = types.SimpleNamespace(sleep=w.sleep, monotonic=lambda: w.t, time=time.time)
    monkeypatch.setattr(run_cmd, "time", clock)
    monkeypatch.setattr(run_retry, "time", clock)
    monkeypatch.setattr(run_max_wait, "time", clock)
    for k in run_max_wait.AGENT_IDS + ("LOADCAP_MAX_WAIT",):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cli, "api", w.api)
    monkeypatch.setattr(run_cmd, "_keep_awake_while", lambda pid: None)
    ups = []
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: ups.append(1) or True)
    monkeypatch.setattr(service, "start", lambda *a, **k: pytest.fail("started a coordinator"))
    monkeypatch.delenv("LOADCAP_SESSION_ID", raising=False)
    before = {s: signal.getsignal(s) for s in system.END_SIGNALS}
    signal.signal(system.SIGHUP, signal.SIG_DFL)        # (the tests themselves may have been started with nohup)
    yield w
    for s, h in before.items():
        signal.signal(s, h)
    assert len(ups) == runs[0]


@pytest.fixture
def runs():
    return [0]


@pytest.fixture
def run(world, tmp_path, capfd, runs):
    out = tmp_path / "ran"

    def go(*options):
        """(exit code, how many times the command ran, stderr); the command exits with 5"""
        runs[0] += 1
        args = ["run"] + list(options) + ["--cpu", "2", "--ram", "1", "--", "sh", "-c", "echo x >> '%s'; exit 5" % out]
        try:
            rc = cli.cmd_run(cli.build_parser().parse_args(args))
        except (SystemExit, KeyboardInterrupt) as e:
            rc = e
        return rc, len(out.read_text().split()) if out.exists() else 0, capfd.readouterr().err
    return go


def test_the_wait_goes_on_in_the_same_lease_after_a_restart(world, run):
    world.at = [(3, world.down), (40, world.up), (50, world.free)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1)
    assert err.count(TRYING) == 1 and "directly" not in err.replace("runs directly", "")
    assert world.log.count(("POST", "/leases")) == 1


def test_one_poll_without_an_answer_is_not_worth_a_line(world, run):
    world.at = [(3, lambda: world.down(TimeoutError("timed out"))), (5, world.up), (9, world.free)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1) and TRYING not in err


def test_gone_for_a_minute_the_command_runs_directly_and_once(world, run):
    world.at = [(3, world.down)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1)
    assert err.count(TRYING) == 1 and err.endswith(DIRECT)
    assert 60 <= world.t <= 70
    world.t = 0.0
    world.up()
    world.at = [(3, world.down)]
    assert run("-q")[2] == DIRECT


@pytest.mark.parametrize("path", ["/sessions", "/jobs", "/leases"])
def test_every_request_before_the_wait_puts_up_with_an_outage(world, run, path):
    world.free()
    refused = urllib.error.URLError(ConnectionRefusedError(61, "refused"))
    world.fail = lambda method, p: refused if (method, p) == ("POST", path) and world.t < 20 else None
    assert run()[:2] == (5, 1)
    assert len([j for j in world.mine() if j["end_reason"] == "failed"]) == 1        # it ran as a job of loadcap
    world.t, world.fail = 0.0, lambda method, p: refused if (method, p) == ("POST", path) else None
    rc, ran, err = run()
    assert (rc, ran) == (5, 2) and err.endswith(DIRECT)
    world.fail = lambda method, p: http_error(500) if (method, p) == ("POST", path) else None     # a full disk
    t = world.t
    rc, ran, err = run()
    assert (rc, ran) == (5, 3) and "(it answers with an error), running the command directly" in err and world.t == t
    assert not [l for l in world.mine("leases") if l["status"] in ("granted", "queued")]


def test_0_5_0_whose_folder_brew_upgrade_has_removed_is_only_older(monkeypatch):
    """It answers what it doesn't know with 500 then. Every command ran without the queue until the restart."""
    from loadcap import doctor

    def no(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "no", {}, io.BytesIO(b'{"error": "internal error"}'))
    monkeypatch.setattr(service, "urlopen", no)
    monkeypatch.setattr(cli.run_retry.time, "sleep", lambda s: pytest.fail("it waits"))
    monkeypatch.setattr(doctor, "_server_version", lambda: "0.0.1")
    ask = run_retry.Patient(cli.api)
    assert ask("POST", "/jobs/j_1/claim", {}, missing_ok=True) is None

    def code(path):
        with pytest.raises(urllib.error.HTTPError) as e:
            cli.api("GET", path)
        return e.value.code
    new = ["/report?days=7", "/slots", "/disk", "/jobs/j_1/limits", "/leases/l_1/nested"]
    assert {code(p) for p in new} == {404}
    assert {code(p) for p in ("/sessions", "/leases", "/jobs/j_1", "/settings")} == {500}       # (what it knows can really fail)
    monkeypatch.setattr(doctor, "_server_version", lambda: cli.__version__)
    assert {code(p) for p in new} == {500}


def test_a_wrong_request_is_still_an_error_and_not_run(world, run):
    rc, ran, err = run("--session", "s_unknown")
    assert (rc, ran) == (1, 0) and "; the command was NOT started" in err
    assert not world.t


def test_a_lease_whose_answer_was_lost_is_not_asked_for_twice(world, run):
    real, lost = world.core.request_lease, []

    def request(body):
        r = real(body)
        if not lost:
            lost.append(r)
            raise TimeoutError("timed out")
        return r
    world.core.request_lease = request
    world.at = [(9, world.free)]
    assert run()[:2] == (5, 1)
    assert [l["id"] for l in world.mine("leases")] == [lost[0]["lease_id"]]


def test_a_lease_that_is_gone_after_a_restart_is_asked_for_again(world, run):
    def lose():
        for l in world.mine("leases"):
            world.core.release_lease(l["id"], "no heartbeat for 2 min")
    world.at = [(3, world.down), (20, lambda: (lose(), world.up())), (30, world.free)]
    assert run()[:2] == (5, 1)
    assert world.log.count(("POST", "/leases")) == 2 and world.log.count(("POST", "/jobs")) == 1


def test_a_coordinator_that_comes_back_with_an_empty_database(world, run):
    world.at = [(3, world.down), (20, lambda: (world.new_core("b"), world.up())), (30, world.free)]
    assert run()[:2] == (5, 1)
    assert [j["end_reason"] for j in world.mine()] == ["failed"]


@pytest.mark.parametrize("path", ["/jobs", "/leases"])
def test_a_coordinator_that_has_forgotten_the_session_before_the_wait(world, run, path):
    """It had it only in memory (a full disk, a locked database), and was started again before the next request."""
    def fail(method, p):
        if (method, p) == ("POST", path):
            world.fail = None
            world.new_core("b")
            world.free()
    world.fail = fail
    assert run()[:2] == (5, 1)
    assert [j["end_reason"] for j in world.mine()] == ["failed"]
    assert [s["status"] for s in world.core.db.q("SELECT * FROM sessions WHERE name<>'other'")] == ["ended"]


def test_a_refusal_is_still_a_refusal(world, run):
    def lower_the_cap():
        world.core.update_settings({"max_cpu_cores": 1})
        world.core.schedule()
    world.at = [(3, lower_the_cap)]
    rc, ran, err = run()
    assert (rc, ran) == (1, 0) and "lease refused: " in err, err
    assert [(j["state"], j["end_reason"]) for j in world.mine()] == [("finished", "refused")]


@pytest.mark.parametrize("asked", ["create_job", "request_lease"])
@pytest.mark.parametrize("sig, code", [(signal.SIGTERM, 143), (system.SIGHUP, 128 + system.SIGHUP), (signal.SIGINT, None)])
def test_a_signal_during_a_request_leaves_nothing_behind(world, run, asked, sig, code):
    real = getattr(world.core, asked)

    def request(body):
        r = real(body)
        os.kill(os.getpid(), sig)       # the job or the lease is there, and its answer never arrives
        return r
    setattr(world.core, asked, request)
    rc, ran, _err = run()
    assert (getattr(rc, "code", None), ran, isinstance(rc, KeyboardInterrupt)) == (code, 0, sig == signal.SIGINT)
    assert [(j["state"], j["end_reason"]) for j in world.mine()] == [("finished", "cancelled")]
    assert not [l for l in world.mine("leases") if l["status"] in ("granted", "queued")]


@pytest.mark.parametrize("again", [False, True])
def test_a_signal_does_not_wait_for_a_coordinator_that_is_away(world, run, again):
    """The first request for the job gets no answer. Nobody waits a minute for the second one, and a second Ctrl-C not even for the first."""
    def fail(method, path):
        if (method, path) != ("POST", "/jobs"):
            return None
        os.kill(os.getpid(), signal.SIGINT)
        if again:
            world.t += 2
            os.kill(os.getpid(), signal.SIGINT)
        world.down()
        return TimeoutError("timed out")
    world.fail = fail
    rc, ran, _err = run()
    assert isinstance(rc, KeyboardInterrupt) and ran == 0 and world.t <= 2 and world.log.count(("POST", "/jobs")) == 1


@pytest.mark.parametrize("how", ["cancel", "end_session"])
def test_a_job_that_was_ended_while_it_waited_does_not_run(world, run, how):
    world.at = [(3, lambda: getattr(world.core, how)(world.mine()[0]["id" if how == "cancel" else "session_id"]))]
    rc, ran, err = run()
    assert (rc, ran) == (1, 0) and "was ended while it waited; the command was not run" in err


@pytest.mark.parametrize("options", [(), ("--strict",)])
@pytest.mark.parametrize("lost", [False, True])
def test_a_job_you_paused_while_it_waited_still_waits_after_a_minute_without_an_answer(world, run, options, lost):
    core, seen = world.core, []

    def polls_fail():
        world.fail = lambda method, path: TimeoutError("timed out") if (method, path) == ("GET", "/leases") else None

    def resume():
        jid = world.mine()[0]["id"]
        seen.append(core.job(jid)["state"])
        seen.append(core.request_resume(jid)["state"])
    world.at = [(3, polls_fail), (4, lambda: core.request_pause(world.mine()[0]["id"])), (150, world.up),
                (200, resume), (210, world.free)]
    if lost:            # (and its place in the queue as well)
        world.at.append((149, lambda: [core.release_lease(x["id"], "no heartbeat for 2 min") for x in world.mine("leases")]))
    rc, ran, err = run(*options)
    assert (rc, ran) == (5, 1), err
    assert seen == ["paused", "running"] and world.t >= 200 and "the job is paused, so it keeps waiting" in err
    assert [(j["end_reason"], j["reason"]) for j in world.mine()] == [("failed", "exit code 5")]       # (run in the queue, not directly)


def test_another_program_on_the_port_does_not_stop_the_command(world, run):
    world.at = [(3, lambda: world.down(http_error(404)))]
    assert run()[:2] == (5, 1)


@pytest.mark.parametrize("sig, code", [(signal.SIGINT, None), (signal.SIGTERM, 143), (system.SIGHUP, 128 + system.SIGHUP)])
def test_interrupted_while_it_tries_again_the_command_does_not_run(world, run, sig, code):
    signal.signal(signal.SIGINT, signal.default_int_handler)
    world.at = [(3, world.down), (20, lambda: signal.raise_signal(sig))]
    rc, ran, err = run()
    assert ran == 0 and "directly\n" not in err.replace("runs directly\n", "")
    assert isinstance(rc, KeyboardInterrupt) if code is None else rc.code == code


@pytest.mark.skipif(os.name == "nt", reason="the current folder can't be deleted there")
@pytest.mark.parametrize("launcher", ["-c", "../loadcap"])
def test_a_current_folder_that_was_deleted_is_no_reason_not_to_run(world, run, tmp_path, monkeypatch, launcher):
    world.free()
    (tmp_path / "loadcap").touch(mode=0o755)
    monkeypatch.setattr(sys, "argv", [launcher])
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    monkeypatch.setenv("PWD", str(gone))
    gone.rmdir()
    rc, ran, err = run()
    assert (rc, ran) == (5, 1) and "Errno" not in err and world.mine()[0]["cwd"] == str(gone)


def test_a_command_that_does_not_exist(world, capfd, runs):
    runs[0] = 1
    world.down(http_error(503))
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "/no/such/program"])) == 127
    assert "command not found: /no/such/program" in capfd.readouterr().err


def test_a_command_that_is_not_installed_does_not_wait_for_its_turn(world, capfd, runs):
    runs[0] = 1
    world.at = [(50, world.free)]
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "golangci-lint-is-missing", "run"])) == 127
    err = capfd.readouterr().err
    assert "command not found: golangci-lint-is-missing" in err and "asks the queue" not in err and "queued" not in err
    assert ("POST", "/leases") not in world.log and world.t < 50


@pytest.mark.parametrize("queued", [False, True])
def test_nobody_answers_at_the_end(world, run, monkeypatch, queued):
    """One request is enough to know that. Three in a row, 10 s each, kept the prompt back for 30 s when the coordinator hung."""
    def hangs(method, path):
        return TimeoutError("timed out") if path.endswith("/state") or method == "DELETE" else None
    world.fail, late = hangs, []
    if queued:
        monkeypatch.setattr(run_max_wait.Limit, "nap", lambda *a: sys.exit(143))       # (as SIGTERM does)
    else:
        world.free()
    monkeypatch.setattr(run_endings, "leave", lambda jid, *a: late.append(jid))
    rc, ran, _err = run()
    assert (rc.code, ran) == (143, 0) if queued else (rc, ran) == (5, 1)
    assert late == [world.mine()[0]["id"]] and [r for r in world.log if hangs(*r)] == [("POST", "/jobs/%s/state" % late[0])]


def test_a_command_run_directly_gets_our_signals_and_keeps_its_exit_code():
    before = signal.getsignal(signal.SIGTERM)
    assert run_retry.call(["sh", "-c", 'trap "exit 7" TERM; kill -TERM $PPID; while :; do sleep 0.05; done']) == 7
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_paused_command_gets_the_signal_that_ends_it(tmp_path, sig):
    """`loadcap pause`, then Ctrl-C in its terminal: nothing happened until somebody resumed it."""
    up = tmp_path / "up"
    p = system.start([sys.executable, "-c", "import signal, sys, time\nsignal.signal(%d, lambda *_: sys.exit(7))\nopen(%r, 'w').close()\n"
                                            "while True: time.sleep(0.05)" % (sig, str(up))])
    try:
        while not up.exists():
            assert p.poll() is None
            time.sleep(0.05)
        os.killpg(p.pid, signal.SIGSTOP)
        assert os.WIFSTOPPED(os.waitpid(p.pid, os.WUNTRACED)[1])
        system.pass_on(p, sig)
        assert p.wait(10) == 7
    finally:
        p.kill()
        p.wait()

# A terminal of its own, and the command started by a process in its foreground or background
KEYS = """import fcntl, os, sys, termios
from loadcap import run_memory
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
if sys.argv[1] == "background" and os.fork():
    sys.exit(os.waitstatus_to_exitcode(os.wait()[1]))
if sys.argv[1] == "background": os.setpgid(0, 0)
cmd = [sys.executable, "-c", "import sys; print('read', repr(sys.stdin.readline()), flush=True)"]
sys.exit(run_memory.Limit(float(sys.argv[2]) or None, None, cmd).popen(cmd).wait())
"""


@pytest.mark.parametrize("max_ram", ["0", "4"])
@pytest.mark.parametrize("where, read", [("foreground", "read 'typed\\n'"), ("background", "read ''")])
def test_a_command_in_the_background_does_not_take_what_is_typed(where, read, max_ram):
    import pty
    import termios
    mine, its = pty.openpty()
    try:
        mode = termios.tcgetattr(its)
        mode[3] &= ~termios.ECHO        # (macOS: the end of the session waits until somebody has read the echo)
        termios.tcsetattr(its, termios.TCSANOW, mode)
        os.write(mine, b"typed\n")
        p = subprocess.run([sys.executable, "-c", KEYS, where, max_ram], stdin=its, stdout=subprocess.PIPE, universal_newlines=True,
                           start_new_session=True, timeout=60)
    finally:
        os.close(mine)
        os.close(its)
    assert p.stdout == read + "\n"


# ------------------------------------------------------------------------------------------------ a refusal is final
def refuse_and_reset(world):
    """`loadcap limits --cpu 1`, and `loadcap limits reset` before `loadcap run` looks again."""
    world.core.update_settings({"max_cpu_cores": 1})
    world.core.update_settings({"max_cpu_cores": 0})
    world.free()


def never_ran(world, result):
    rc, ran, err = result
    j, = world.mine()
    assert (rc, ran) == (1, 0) and "lease refused: asks for 2 CPU cores, more than your cap of 1" in err
    assert (j["state"], j["end_reason"], j["reason"]) == ("finished", "refused", "asks for 2 CPU cores, more than your cap of 1")
    assert [l["status"] for l in world.mine("leases")] == ["refused"]


def older_coordinator(world, monkeypatch):
    """It gives a second lease to a job whose first one was refused."""
    request = world.core.request_lease

    def as_before(body):
        world.core.db.x("UPDATE jobs SET waiter_pid=NULL WHERE id=?", (body["job_id"],))
        return request(body)
    monkeypatch.setattr(world.core, "request_lease", as_before)


@pytest.mark.parametrize("older", [False, True])
@pytest.mark.parametrize("options, at", [((), 3), (("--max-wait", "9"), 3), (("--max-wait", "9"), 9)])
def test_a_command_whose_lease_was_refused_while_it_waited_never_runs(world, run, monkeypatch, options, at, older):
    if older:
        older_coordinator(world, monkeypatch)
    world.at = [(at, lambda: refuse_and_reset(world))]
    never_ran(world, run(*options))
    assert world.log.count(("POST", "/leases")) == 1


def test_an_older_loadcap_run_that_asks_again_gets_the_refusal_again(world, run, monkeypatch):
    monkeypatch.setattr(run_retry, "refused", lambda ask, lid: None)
    world.at = [(3, lambda: refuse_and_reset(world))]
    never_ran(world, run())
    assert world.log.count(("POST", "/leases")) == 2


def test_a_client_that_is_no_loadcap_run_may_ask_for_less_after_a_refusal(world):
    world.free()
    c = world.core
    sid = c.register_session({"name": "training"})["session_id"]
    jid = c.create_job({"session_id": sid, "backend": "mac", "label": "t"})["job_id"]
    ask = {"session_id": sid, "job_id": jid, "backend": "mac", "ram_gb": 1}
    assert [c.request_lease(dict(ask, cpu_cores=n))["status"] for n in (99, 1)] == ["refused", "granted"]


def test_what_is_left_behind_is_cleaned_up_when_it_is_back():
    log, answers = [], [OSError("down"), None, http_error(500), http_error(404), None]

    def api(method, path, body=None, timeout=10):
        log.append((method, path))
        e = answers.pop(0)
        if e:
            raise e
    t = run_retry.Tidy(api, "j1", "l1", "s1")
    assert [t.once(), t.once(), t.once(), t.once()] == [False, False, True, True]
    assert log == [("POST", "/jobs/j1/state")] * 2 + [("DELETE", "/leases/l1")] * 2 + [("DELETE", "/sessions/s1")]
    assert run_retry.Tidy(api, None, None, None).once()


def test_that_the_command_runs_is_said_until_it_is_heard(world, runs, monkeypatch, tmp_path):
    """One report that got lost (a restart at that moment, or an answer after more than 10 s) left a command that Pause, Stop and
    --max-cpu never reached, while the job was shown as paused or ended."""
    world.free()
    heard, tries = tmp_path / "heard", []

    def api(method, path, body=None, timeout=10):
        if not path.endswith("/progress"):
            return world.api(method, path, body, timeout)
        tries.append(body["pid"])
        if len(tries) < 3:
            raise OSError("no answer")
        heard.touch()
        return {}
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(run_retry, "PAUSE_S", 0.01)
    waits = "for i in $(seq 60); do [ -e '%s' ] && exit 7; sleep 0.05; done; exit 1" % heard
    runs[0] += 1
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--cpu", "1", "--ram", "1", "--", "sh", "-c", waits])) == 7
    assert len(tries) == 3 and len(set(tries)) == 1


def test_a_real_coordinator_killed_and_started_again(tmp_path):
    def ask(method, path, body=None):
        req = urllib.request.Request(inst.url + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def until(what):
        end = time.time() + 45
        while time.time() < end:
            got = what()
            if got:
                return got
            time.sleep(0.1)
        pytest.fail("did not happen: " + err.read_text())
    out, err = tmp_path / "ran", tmp_path / "err"
    with FrequentChecks() as inst:
        cores = until(lambda: ask("GET", "/state")["mac"].get("cores"))
        sid = ask("POST", "/sessions", {"name": "other"})["session_id"]
        other = ask("POST", "/leases", {"session_id": sid, "cpu_cores": cores, "ram_gb": 0})["lease_id"]
        with open(str(err), "wb") as f:
            p = subprocess.Popen([sys.executable, "-c", QUICK_RUN, "run", "--cpu", "1", "--ram", "0", "--", "sh", "-c",
                                  "echo x >> '%s'; exit 5" % out], env=inst.env(), stderr=f)
        try:
            mine = until(lambda: [l["id"] for l in ask("GET", "/leases") if l["status"] == "queued"])
            inst.proc.kill()
            inst.proc.wait()
            until(lambda: TRYING in err.read_text())
            assert p.poll() is None and not out.exists()
            inst.start()
            assert [l["id"] for l in ask("GET", "/leases") if l["status"] == "queued"] == mine
            ask("DELETE", "/leases/" + other)
            assert p.wait(45) == 5 and out.read_text() == "x\n"
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()


@pytest.mark.skipif(system.WINDOWS, reason="signals")
def test_a_signal_that_another_thread_gets_is_handled_at_once():
    """macOS does that now and then. The main thread, which runs the handlers, sat in waitpid() until the command had ended by itself."""
    p = subprocess.Popen(["sleep", "30"])
    alive = []

    def on(_signum, _frame):
        alive.append(p.returncode is None)
        p.kill()
    before = signal.signal(signal.SIGTERM, on)
    try:
        threading.Timer(0.3, lambda: signal.pthread_kill(threading.get_ident(), signal.SIGTERM)).start()
        assert system.wait(p) == -signal.SIGKILL and alive == [True]
        assert signal.set_wakeup_fd(-1) == -1
    finally:
        signal.signal(signal.SIGTERM, before)
        p.kill()
        p.wait()
