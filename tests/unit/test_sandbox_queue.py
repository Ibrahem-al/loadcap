"""The sandbox queue (loadcap/sandbox_queue.py): `loadcap run` without a network, and processes that try to abuse it.

The coordinator's side runs in this process. Everything that takes locks is another process: the kernel does not show
a process its own locks. No Codex is needed: the environment says "sandbox" and nothing listens on the port."""
import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time

import psutil
import pytest

pytest.importorskip("fcntl", reason="the sandbox queue is made of POSIX read locks")

from loadcap import cli
from loadcap import sandbox_queue as sq
from loadcap.core import Core
from loadcap.db import DB

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from quick_queue import QUICK_RUN  # noqa: E402

ACTOR = """
import os, subprocess, sys, time
sys.path.insert(0, %r)
from loadcap import sandbox_queue as sq
import fcntl
c = sq.Client(sys.argv[1])
try: c.open()
except OSError: pass            # (another actor has locked everything)
def lock(at, n=1): fcntl.lockf(c.fd, fcntl.LOCK_SH | fcntl.LOCK_NB, n, at)
def send(client, seq, msg):
    for at in sq.encode(client, seq, msg): lock(at)
def child(argv=("sleep", "300"), **kw): return subprocess.Popen(argv, **dict(dict(start_new_session=True), **kw))
def join(cpu=1.0):
    c.call("hello", 20, v=sq.VERSION, n=c.nonce)
    c.call("job", 20, name="n", label="actor", priority=2)
    return c.call("lease", 20, cpu=cpu, ram=0, gpu=False, vram=0, est=1, guessed=[])
def says(*a): print(*a, flush=True)
%s
says("end")
sys.stdin.read()
"""


@pytest.fixture
def world(tmp_path, monkeypatch):
    core = Core(DB(str(tmp_path / "s.db")))
    core.mac = dict(core.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(home))
    w = World(core, str(home), sq.folder())
    yield w
    w.end()


class World:
    def __init__(self, core, home, path):
        self.core, self.home, self.path, self.procs = core, home, path, []
        self.server = sq.Server(core, path)
        assert self.server.ready()

    def end(self):
        for p in self.procs:
            for q in psutil.Process(p.pid).children(recursive=True) if p.poll() is None else []:
                q.kill()
            if p.poll() is None:
                p.kill()
            p.communicate()
        self.server.close()

    def restart(self):
        self.server.close()
        self.server = sq.Server(self.core, self.path)
        self.server.load()

    def round(self):
        if self.server.ready() and not self.server.quiet():
            self.server.step(*self.server.scan())

    def until(self, ok, what="it happens"):
        end = time.monotonic() + 60
        while not ok():
            assert time.monotonic() < end, "waited in vain until " + what
            self.round()
            time.sleep(0.02)

    def popen(self, argv, **env):
        e = dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1", **env)
        p = subprocess.Popen(argv, env=e, cwd=self.home, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        self.procs.append(p)
        return p

    def run(self, *args, **env):
        return self.popen([sys.executable, "-m", "loadcap", "run"] + list(args), **env)

    def quick_run(self, *args, setup=""):
        return self.popen([sys.executable, "-c", setup + QUICK_RUN, "run"] + list(args))

    def actor(self, code):
        """A process that does `code`; -> (process, the lines it said), served meanwhile."""
        p = self.popen([sys.executable, "-c", ACTOR % (ROOT, textwrap.dedent(code)), self.path])
        os.set_blocking(p.stdout.fileno(), False)
        said = [b""]

        def done():
            try:
                said[0] += os.read(p.stdout.fileno(), 65536)
            except BlockingIOError:
                pass
            assert p.poll() is None, p.stderr.read()
            return said[0].endswith(b"end\n")
        self.until(done, "the actor is done")
        return p, said[0].decode().splitlines()[:-1]

    def jobs(self):
        return self.core.db.q("SELECT * FROM jobs ORDER BY created_at")

    def held(self):
        return self.core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')")

    def replies(self):
        return sorted(n for n in os.listdir(self.path) if n != "box")


# ------------------------------------------------------------------------------------------- it works
def test_a_sandboxed_run_is_a_normal_job(world):
    code = "import os,sys; print(os.environ['LOADCAP_JOB_ID'], os.environ['LOADCAP_SESSION_ID']); sys.exit(7)"
    p = world.run("--cpu", "3", "--ram", "1.5", "--label", "my build", "--priority", "1", "--", sys.executable, "-c", code)
    world.until(lambda: p.poll() is not None, "the command has ended")
    out, err = p.communicate()
    assert p.returncode == 7 and err == ""
    j, = world.jobs()
    lease, = world.core.db.q("SELECT * FROM leases")
    s, = world.core.db.q("SELECT * FROM sessions")
    assert out.split() == [j["id"], s["id"]]
    assert (j["label"], j["state"], j["end_reason"], j["resume_cmd"], j["cwd"]) == ("my build", "finished", "failed", None, None)
    assert (lease["job_id"], lease["cpu_cores"], lease["ram_gb"], lease["status"]) == (j["id"], 3, 1.5, "released")
    assert (s["priority"], s["status"], s["cwd"]) == (1, "ended", None)
    world.until(lambda: not world.server.clients, "the client is forgotten")
    assert world.replies() == []


def test_two_that_do_not_fit_run_one_after_the_other(world):
    code = "import time; a=time.time(); time.sleep(0.5); print(a, time.time())"
    ps = [world.quick_run("--cpu", "8", "--ram", "0", "--", sys.executable, "-c", code) for _ in range(2)]
    world.until(lambda: all(p.poll() is not None for p in ps), "both have ended")
    outs = [p.communicate() for p in ps]
    (_, a_end), (b_start, _) = sorted([float(x) for x in o.split()] for o, _ in outs)
    assert a_end <= b_start
    assert sum("number 1 in the queue (waiting for CPU cores" in e for _, e in outs) == 1


def test_a_lease_that_can_never_fit_is_refused(world):
    p = world.run("--cpu", "99", "--", "true")
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 1 and "lease refused: asks for more cores" in p.communicate()[1]
    assert world.held() == [] and world.jobs()[0]["state"] == "finished"


def test_the_coordinator_can_freeze_and_stop_it(world):
    p, _ = world.actor("join(); k = child(); c.call('started', 20, pid=k.pid)")
    j, = world.jobs()
    kid, = psutil.Process(p.pid).children()
    assert world.core._authority(j)[:2] == ("group", kid.pid)
    world.core.request_pause(j["id"])
    world.until(lambda: kid.status() == psutil.STATUS_STOPPED, "it is frozen")
    world.core.request_stop(j["id"])
    world.until(lambda: kid.status() == psutil.STATUS_ZOMBIE, "it is stopped")


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
def test_killed_while_it_waits(world, sig):
    world.actor("join(8)")
    p = world.run("--cpu", "8", "--ram", "0", "--", "true")
    world.until(lambda: len(world.held()) == 2, "it waits")
    if sig == signal.SIGTERM:       # (its handler is set right after the answer)
        world.until(lambda: select_line(p), "it says that it waits")
    p.send_signal(sig)
    world.until(lambda: len(world.server.clients) == 1, "it is cleaned up")
    j = world.jobs()[1]
    assert (j["state"], j["end_reason"]) == ("finished", "cancelled")
    assert len(world.held()) == 1 and len(world.replies()) == 1


def test_reporting_the_command_does_not_wait(world):
    """`loadcap run` passes signals on to its command only once that report has returned; the coordinator may be busy."""
    _, said = world.actor("""
        r = join(); k = child()
        assert c.api("POST", "/jobs/x/progress", {"pid": k.pid}) == {} and c.reply()["ack"] == 3
        says(k.pid, len(c.pending))
        """)
    world.until(lambda: world.core.groups, "it is known")
    assert said == ["%d 1" % world.core.groups[world.jobs()[0]["id"]]["pgid"]]


def select_line(p):
    import select
    return bool(select.select([p.stderr], [], [], 0)[0])


def test_killed_while_its_command_runs_on(world, monkeypatch):
    monkeypatch.setattr(sq, "ORPHAN_S", 0)
    p, said = world.actor("join(); k = child(); c.call('started', 20, pid=k.pid); says(k.pid)")
    p.kill()
    p.wait()
    for _ in range(3):
        world.round()
    assert [x["status"] for x in world.held()] == ["granted"]       # the command still uses the machine
    os.kill(int(said[0]), signal.SIGKILL)
    world.until(lambda: not world.server.clients, "the job has ended")
    assert world.held() == [] and world.jobs()[0]["state"] == "finished"


def test_a_restarted_coordinator_knows_its_clients(world):
    world.actor("join(8)")
    p = world.quick_run("--cpu", "8", "--ram", "0", "--", "true")
    world.until(lambda: len(world.held()) == 2, "it waits")
    first = world.server.clients
    world.restart()
    assert world.server.clients.keys() == first.keys()
    world.procs[0].kill()
    world.until(lambda: p.poll() is not None, "it had its turn")
    assert p.returncode == 0 and len(world.jobs()) == 2


def test_the_folder_is_removed_while_it_is_used(world, monkeypatch):
    monkeypatch.setattr(sq, "CHECK_FILES_S", 0)
    p, _ = world.actor("join()\nsays('in')\ntime.sleep(0)")
    for n in os.listdir(world.path):
        os.unlink(os.path.join(world.path, n))
    os.rmdir(world.path)
    world.round()
    assert len(world.replies()) == 1 and len(world.server.clients) == 1
    q = world.run("--", "true")
    world.until(lambda: q.poll() is not None)
    assert q.returncode == 0 and len(world.jobs()) == 2


# ------------------------------------------------------------------------------------------- sizes, and what it waits for
BUSY = "import time; time.sleep(0.2)"


def teach(world, ram=5.0, cpu=3.0):
    """An earlier run of `python -c BUSY` in the folder where the runs of these tests start."""
    from loadcap import run_sizes
    keys = run_sizes.job_fields([sys.executable, "-c", BUSY], world.home)["size_keys"]
    world.core.db.insert("command_sizes", {"key": keys[0], "name": "python", "updated_at": time.time(),
                                           "data": json.dumps({"full": [[ram, cpu]] * 3, "low": None})}, replace=True)
    return world.core.db.q("SELECT * FROM command_sizes")


def test_learned_sizes_are_used_and_not_changed(world):
    """Anyone can work out the keys of any project's commands, and make a run look as big or as small as they like."""
    before = teach(world)
    p = world.run("--", sys.executable, "-c", BUSY)
    world.until(lambda: world.core.groups, "it runs")
    assert world.core._learning == {}
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0
    assert "leasing 3 cores and 6 GB (learned from 3 earlier runs)" in p.communicate()[1]
    lease, = world.core.db.q("SELECT * FROM leases")
    assert (lease["cpu_cores"], lease["ram_gb"], lease["guessed"]) == (3, 6, "cpu_cores,ram_gb")
    assert world.core.db.q("SELECT * FROM command_sizes") == before


def test_a_guess_is_cut_to_what_fits(world):
    teach(world, ram=200.0)
    p = world.run("--", sys.executable, "-c", BUSY)
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0 and "cut to what fits this machine now" in p.communicate()[1]
    assert world.core.db.q("SELECT * FROM leases")[0]["ram_gb"] <= 64


def test_with_learning_off_there_are_no_sizes(world):
    teach(world)
    world.core.update_settings({"learn_sizes": False})
    p = world.run("--", sys.executable, "-c", BUSY)
    world.until(lambda: p.poll() is not None)
    assert "leasing 2 cores and 2 GB (the default" in p.communicate()[1]


def test_it_says_what_it_waits_for(world):
    """With the longest text too: what the queue says about itself has no limit of 640 bytes."""
    sid = world.core.register_session({"name": "other"})["session_id"]
    for cores, label in ((5, "web \x1b[2Jbuild"), (3, "tests")):
        jid = world.core.create_job({"session_id": sid, "backend": "mac", "label": label})["job_id"]
        last = world.core.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": cores,
                                         "ram_gb": 9 - cores})["lease_id"]
    p = world.quick_run("--cpu", "3", "--ram", "1", "--label", "\"\\" * 400, "--", "true")
    world.until(lambda: len(world.held()) == 3 and select_line(p), "it waits and says so")
    world.core.release_lease(last)
    world.until(lambda: p.poll() is not None)
    err = p.communicate()[1]
    assert "needs 3 cores and 1 GB, free for jobs: 0 cores and" in err and "\x1b" not in err
    assert "held by 'tests' (running" in err and "and 1 more" in err and "number 1 in the queue" in err


def test_ended_by_the_user_while_it_waits(world):
    world.actor("join(8)")
    p = world.quick_run("--cpu", "8", "--ram", "0", "--", "true")
    world.until(lambda: len(world.held()) == 2, "it waits")
    world.core.cancel(world.jobs()[1]["id"])
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 1 and "the job was ended while it waited; the command was not run" in p.communicate()[1]


def test_a_lease_that_was_taken_back_is_asked_for_again(world):
    world.actor("join(8)")
    p = world.quick_run("--cpu", "8", "--ram", "0", "--", "true")
    world.until(lambda: len(world.held()) == 2, "it waits")
    world.core.release_lease(world.held()[1]["id"], why="no heartbeat")
    world.until(lambda: len(world.held()) == 2, "it waits again")
    world.procs[0].kill()
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0 and len(world.jobs()) == 2


def test_a_coordinator_that_comes_back_with_another_database(world, monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHONPATH", ROOT)
    world.actor("join(8)")
    p = world.quick_run("--cpu", "8", "--ram", "0", "--", "true",
                        setup="from loadcap import sandbox_queue as sq; sq.FORGOTTEN_S = 1")
    world.until(lambda: len(world.held()) == 2 and select_line(p), "it waits and says so")
    world.core = Core(DB(str(tmp_path / "new.db")))
    world.core.mac = dict(world.core.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)
    world.restart()
    world.until(lambda: p.poll() is not None, "it had its turn")
    j, = world.jobs()
    assert p.returncode == 0 and (j["state"], j["end_reason"]) == ("finished", "done")


# ------------------------------------------------------------------------------------------- one inside another
INNER = [sys.executable, "-m", "loadcap", "run", "--cpu", "8", "--", "sh", "-c", "exit 5"]


@pytest.mark.parametrize("before", [[], ["env", "-u", "LOADCAP_JOB_ID"], ["sh", "-c", '"$@"; exit $?', "sh"]])
def test_a_run_inside_a_run_does_not_wait_for_it(world, before):
    p = world.run("--cpu", "8", "--ram", "0", "--", *(before + INNER))
    world.until(lambda: p.poll() is not None, "both have ended")
    err = p.communicate()[1]
    assert p.returncode == 5 and "already inside a loadcap job, running in its 8 cores" in err
    assert len(world.jobs()) == len(world.core.db.q("SELECT * FROM leases")) == 1


def test_a_run_inside_one_whose_start_is_not_known_yet(world, monkeypatch):
    """The command can be faster than the message that it has started: then the process that waits for it counts."""
    real = sq.Server._read
    monkeypatch.setattr(sq.Server, "_read", lambda self, n, seq: None if seq > 6 or (
        seq == 6 and len(self.clients) == 1) else real(self, n, seq))
    p = world.quick_run("--cpu", "8", "--ram", "0", "--", *INNER,
                        setup="from loadcap import sandbox_queue as sq; sq.END_WAIT_S = 0.3")
    world.until(lambda: p.poll() is not None, "both have ended")
    assert p.returncode == 5 and "already inside a loadcap job" in p.communicate()[1]


def test_it_is_told_nothing_about_a_job_it_is_not_in(world):
    """Whatever it says: neither its environment nor a request can point to another job."""
    world.actor("join(5); k = child(); c.call('started', 20, pid=k.pid)")
    jid = world.jobs()[0]["id"]
    p = world.run("--cpu", "1", "--ram", "0", "--", "true", LOADCAP_JOB_ID=jid)
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0 and "already inside" not in p.communicate()[1] and len(world.jobs()) == 2
    _, said = world.actor("""
        join()
        for jid in (c.reply()["job_id"], %r):
            try: says(sorted(c.api("GET", "/jobs/" + jid)))
            except OSError as e: says(e.code)
        says(c.outer)
        """ % jid)
    assert said == ["['desired', 'reason', 'state']", "404", "None"]


def test_the_client_is_on_record_as_the_one_that_waits(world):
    from loadcap import process_id
    p, _ = world.actor("join(8)")
    j, = world.jobs()
    assert (j["waiter_pid"], j["waiter_birth"]) == (p.pid, process_id.birth(p.pid))


# ------------------------------------------------------------------------------------------- it ends in running directly
HURRY = ("import sys; from loadcap import cli, sandbox_queue as sq; sq.CALL_WAIT_S = sq.GONE_WAIT_S = 1; "
         "cli.main(sys.argv[1:])")


@pytest.mark.parametrize("after", [1, 2, 3, 4])
def test_messages_that_are_hidden_after_the_hello(world, monkeypatch, after):
    """Somebody else's lock lies over the client's: the session, the sizes, the place or the lease cannot be asked for."""
    real = sq.Server._read
    monkeypatch.setattr(sq.Server, "_read", lambda self, n, seq: None if seq > after else real(self, n, seq))
    p = world.popen([sys.executable, "-c", HURRY, "run", "--cpu", "1", "--", sys.executable, "-c", "raise SystemExit(5)"])
    world.until(lambda: p.poll() is not None, "it has ended")
    out, err = p.communicate()
    assert p.returncode == 5 and err.count("running the command directly") == 1 and "Traceback" not in err
    world.until(lambda: not world.server.clients, "it is cleaned up")
    assert world.held() == [] and [j["state"] for j in world.jobs()] == ["finished"] * (after > 1)


def test_a_late_look_does_not_bring_the_request_back(world, monkeypatch):
    """The command runs without the queue already when the coordinator can read the client's messages again."""
    real = sq.Server._read
    monkeypatch.setattr(sq.Server, "_read", lambda self, n, seq: None if seq > 4 else real(self, n, seq))
    p = world.popen([sys.executable, "-c", HURRY, "run", "--cpu", "8", "--", sys.executable, "-c", "input()"])
    world.until(lambda: select_line(p), "it runs directly")
    monkeypatch.setattr(sq.Server, "_read", real)
    world.until(lambda: world.jobs()[0]["state"] == "finished", "the job is taken back")
    # (not "cancelled": it runs, and nobody out here will hear how it ends)
    assert world.jobs()[0]["end_reason"] == "unknown" and "ran directly" in world.jobs()[0]["reason"]
    assert world.held() == [] and p.poll() is None


def test_a_coordinator_that_stops_while_it_waits(world):
    world.actor("join(8)")
    p = world.popen([sys.executable, "-c", HURRY, "run", "--cpu", "8", "--ram", "0", "--", "sh", "-c", "exit 5"])
    world.until(lambda: len(world.held()) == 2, "it waits")
    world.server.close()
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 5 and "(no answer for a minute), running the command directly" in err


def test_a_refusal_ends_in_running_directly(world, monkeypatch):
    monkeypatch.setattr(world.core, "create_job", lambda b: 1 / 0)
    p = world.run("--", "sh", "-c", "exit 5")
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 5 and "(internal error (see logs/coordinator.log)), running" in p.communicate()[1]


@pytest.mark.parametrize("version, words", [(1, "it is not running, or its sandbox queue is off"),
                                            (2, "another version of loadcap runs outside the sandbox")])
def test_it_says_why_it_runs_directly(world, monkeypatch, version, words):
    if version == 1:
        world.server.close()
    monkeypatch.setattr(sq, "VERSION", version)
    p = world.run("--", "true")
    world.until(lambda: p.poll() is not None)
    assert words in p.communicate()[1] and p.returncode == 0


# ------------------------------------------------------------------------------------------- when it is not used
def test_without_a_coordinator_the_command_runs_directly(world):
    world.server.close()
    p = world.run("--", sys.executable, "-c", "raise SystemExit(3)")
    assert "running the command directly" in p.communicate()[1] and p.returncode == 3
    assert world.jobs() == []


def test_only_in_a_sandbox_and_only_for_its_own_coordinator(world, monkeypatch):
    calls = []
    monkeypatch.setattr(sq, "Client", lambda path: calls.append(path) or pytest.fail("must not be used"))
    monkeypatch.delenv("CODEX_SANDBOX_NETWORK_DISABLED", raising=False)
    monkeypatch.delenv("SANDBOX_RUNTIME", raising=False)
    assert sq.connect() is None
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:7808")
    assert sq.connect() is None and calls == []


def test_each_home_and_port_has_its_own_folder(monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", "/a")
    monkeypatch.setenv("LOADCAP_PORT", "7941")
    assert sq.folder() == "/a/run/sandbox-7941"


def test_the_setting(tmp_path):
    (tmp_path / "config.json").write_text('{"sandbox_queue": false}')
    code = "from loadcap import core; print(core.SANDBOX_QUEUE, core.SANDBOX_DIR)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env=dict(os.environ, LOADCAP_HOME=str(tmp_path), LOADCAP_PORT="7942")).stdout
    assert out.split() == ["False", str(tmp_path / "run" / "sandbox-7942")]


def test_other_calls_are_not_available(world):
    c = sq.Client(world.path)
    for method, path in (("PUT", "/settings"), ("POST", "/jobs/j_1/pause"), ("GET", "/state"), ("POST", "/pause-all"),
                         ("GET", "/sizes"), ("GET", "/jobs")):
        with pytest.raises(OSError):
            c.api(method, path, {})


# ------------------------------------------------------------------------------------------- abuse: messages
OK = {"op": "lease", "q": 3, "cpu": 1, "ram": 2.5, "gpu": False, "vram": 0, "est": 10, "guessed": ["ram_gb"]}


@pytest.mark.parametrize("change", [
    {"op": "settings"}, {"op": ["lease"]}, {"resume_cmd": "sh"}, {"cwd": "/"}, {"cpu": -1}, {"cpu": "4"}, {"cpu": True},
    {"cpu": 10 ** 400}, {"ram": float("nan")}, {"ram": float("inf")}, {"gpu": 1}, {"est": None}, {"q": 0}, {"q": "3"},
    {"guessed": "ram_gb"}, {"guessed": ["vram_gb"]}, {"guessed": [["ram_gb"]]}, {"guessed": ["ram_gb"] * 3}])
def test_only_the_listed_fields_and_types(change):
    assert sq.valid(OK)
    assert not sq.valid(dict(OK, **change))
    assert not sq.valid({k: v for k, v in OK.items() if k != "est"})
    assert not sq.valid([OK])


@pytest.mark.parametrize("keys", [None, "ab" * 16, ["ab" * 16] * 3, [1], ["AB" * 16], ["ab" * 16 + "\n"], ["ab" * 15], [["ab" * 16]]])
def test_only_keys_of_the_right_form(keys):
    assert sq.valid({"op": "sizes", "q": 3, "keys": ["ab" * 16] * 2})
    assert not sq.valid({"op": "sizes", "q": 3, "keys": keys})


def test_messages_that_make_no_sense_change_nothing(world):
    world.actor("""
        for i, m in enumerate(({"op": "job", "q": 1, "name": "x", "label": "x", "priority": 1},        # no hello
                               {"op": "hello", "q": 1, "v": 1, "n": "0123456789abcdef", "url": "http://x"},
                               {"op": "settings", "q": 1, "cpu_cap_pct": 10}, [1], "x", {})):
            send(100 + i, 1, m)
        good = {"op": "hello", "q": 1, "v": 1, "n": "0123456789abcdef"}
        for at in sq.encode(200, 1, good)[:-1]: lock(at)                # no header
        bad = sq.encode(201, 1, good); bad[-1] += 2
        for at in bad: lock(at)                                         # another checksum than its text
        lock(sq.slot_base(202, 1) + (((sq.MAX_BYTES + 1) << 22) << 1))  # says that it is too long
        lock(sq.slot_base(203, 1), 500)                                 # not one byte
        lock(sq.TOP - 1)
        """)
    for _ in range(3):
        world.round()
    assert world.server.clients == {} and world.jobs() == [] and world.replies() == []
    p = world.run("--", "true")
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0 and world.jobs()[0]["end_reason"] == "done"


def test_nobody_speaks_for_another_client(world):
    a, said = world.actor("join(); says(c.id)")
    n = int(said[0])
    world.actor("send(%d, 4, {'op': 'finished', 'q': 4, 'how': 'done'})" % n)
    for _ in range(3):
        world.round()
    assert world.server.clients[n]["pid"] == a.pid and world.server.clients[n]["ack"] == 3
    assert [j["state"] for j in world.jobs()] == ["running"] and len(world.held()) == 1


def test_a_repeated_hello_does_not_take_a_client_over(world):
    """Anyone who can open the file can read a client's hello and say the same under its number. The coordinator may
    then hear the other one; its answer names the process it means, and the client takes another number."""
    from codex_sandbox import HARM
    h = world.popen([sys.executable, "-c", HARM, "hijack"])
    assert h.stdout.readline() == "ready\n"
    for _ in range(3):
        p = world.run("--cpu", "1", "--ram", "0", "--", "sh", "-c", "exit 5")
        world.until(lambda: p.poll() is not None, "it has ended")
        err = p.communicate()[1]
        assert p.returncode == 5 and "refused" not in err and "directly" not in err, err
    assert "hijacked" in [j["label"] for j in world.jobs()]        # (it did get through to the coordinator)


def test_an_answer_for_another_process_is_not_ours(world):
    _, said = world.actor("""
        c.call("hello", 20, v=sq.VERSION, n=c.nonce)
        says(c.reply()["who"] == c.who, c.who["pid"] == os.getpid())
        for k, v in (("pid", 1), ("birth", c.who["birth"] + 0.01), ("ns", 5)):
            c.who = dict(sq.identity(os.getpid()), **{k: v}); says(c.reply())
        """)
    assert said == ["True True", "{}", "{}", "{}"]


def test_nothing_but_a_lease_is_done_twice(world, monkeypatch):
    calls = []
    for name in ("_outer", "_started"):
        real = getattr(sq.Server, name)
        monkeypatch.setattr(sq.Server, name, lambda *a, _r=real, _n=name: calls.append(_n) or _r(*a))
    _, said = world.actor("""
        join()
        for _ in range(3):
            for op, f in (("hello", {"v": sq.VERSION, "n": c.nonce}), ("started", {"pid": 1}), ("sizes", {"keys": ["ab" * 16]})):
                try: c.call(op, 20, **f); says("taken")
                except OSError as e: says(e.code)
        """)
    assert said == ["400", "400", "taken"] + ["400"] * 6 and calls == ["_outer", "_started"]


def test_a_client_that_talks_too_much_is_heard_slowly(world, monkeypatch):
    monkeypatch.setattr(sq, "MSG_BURST", 5)
    monkeypatch.setattr(sq, "MSG_PER_S", 0)
    world.popen([sys.executable, "-c", ACTOR % (ROOT, "join()\nwhile True:\n    try: c.call('sizes', 60, keys=[])\n"
                                                "    except OSError: pass"), world.path])
    world.until(lambda: any(c["ack"] == 5 for c in world.server.clients.values()), "it is heard")
    for _ in range(20):
        world.round()
        time.sleep(0.02)
    assert [c["ack"] for c in world.server.clients.values()] == [5]
    p = world.run("--cpu", "1", "--ram", "0", "--", "true")
    monkeypatch.setattr(sq, "MSG_BURST", 10)
    world.until(lambda: p.poll() is not None, "others are heard")
    assert p.returncode == 0 and "directly" not in p.communicate()[1]


def test_one_round_takes_a_limited_time(world, monkeypatch):
    """What does not fit waits for the next one; those that were heard last come last."""
    world.actor("join()")
    world.actor("join()")
    ids = list(world.server.clients)
    heard = []
    monkeypatch.setattr(sq, "STEP_S", 0)
    monkeypatch.setattr(sq.Server, "_do", lambda self, c, m: heard.append(c["id"]))
    for _ in range(4):
        messages = [(n, world.server.clients[n]["pid"], world.server.clients[n]["started"],
                     {"op": "sizes", "q": world.server.clients[n]["ack"] + 1, "keys": []}) for n in ids]
        world.server.step(messages, [])
    assert len(heard) == 4 and heard[:2] == heard[2:] and set(heard) == set(ids)


def test_a_process_gets_one_job(world):
    _, said = world.actor("""
        join()
        send((c.id + 1) % 1000, 1, {"op": "hello", "q": 1, "v": 1, "n": "0123456789abcdef"})
        for op in ({"op": "job", "name": "n", "label": "again", "priority": 1},
                   {"op": "lease", "cpu": 0, "ram": 0, "gpu": False, "vram": 0, "est": 0, "guessed": []},
                   {"op": "started", "pid": os.getpid()}):
            try: c.call(op.pop("op"), 20, **op); says("taken")
            except OSError as e: says(e.code)
        """)
    assert said == ["400"] * 3
    assert len(world.server.clients) == len(world.jobs()) == len(world.held()) == 1


def test_text_cannot_steer_a_terminal(world):
    p = world.run("--label", "a\x1b[2J\x07\r\nb\u202e", "--", "true")
    world.until(lambda: p.poll() is not None)
    assert world.jobs()[0]["label"] == "a [2J   b"
    world.actor("c.call('hello', 20, v=1, n=c.nonce); c.call('job', 20, name='\\x1b[1m', label='\\x1b]0;x\\x07', priority=2)")
    assert "\x1b" not in json.dumps([world.jobs(), world.core.db.q("SELECT * FROM sessions")], default=str).replace("\\u001b", "\x1b")


def test_the_longest_text_fits(world):
    p = world.run("--label", "\"\\" * 400, "--", "true")
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0 and world.jobs()[0]["label"] == "\"\\" * 100


# ------------------------------------------------------------------------------------------- abuse: processes
def test_only_the_callers_own_children_can_be_signalled(world):
    foreign = subprocess.Popen(["sleep", "300"], start_new_session=True)
    try:
        _, said = world.actor("""
            join()
            same_group = child(start_new_session=False)
            own_group = child(preexec_fn=os.setpgrp, start_new_session=False)      # a group in somebody else's session
            nested = child((sys.executable, "-c", "import subprocess, time; print(subprocess.Popen(['sleep', '300'], "
                            "start_new_session=True).pid, flush=True); time.sleep(300)"), stdout=subprocess.PIPE)
            for pid in (%d, %d, 1, os.getpid(), os.getppid(), same_group.pid, own_group.pid, int(nested.stdout.readline())):
                try: c.call("started", 20, pid=pid); says("taken", pid)
                except OSError as e: says(e.code)
            """ % (foreign.pid, os.getpid()))
        assert said == ["400"] * 8
        j, = world.jobs()
        assert world.core._authority(j) == (None, 0, None) and j["pid"] is None and world.core.groups == {}
        world.core.request_stop(j["id"])
        world.core._stops_tick(True)
        assert foreign.poll() is None
    finally:
        foreign.kill()
        foreign.wait()


def test_a_child_that_changes_under_the_check_gives_no_authority(world, monkeypatch):
    real, n = sq.own_child, []

    def once(holder, claimed):
        n.append(1)
        return real(holder, claimed) if len(n) == 1 else None
    monkeypatch.setattr(sq, "own_child", once)
    _, said = world.actor("""
        join(); k = child()
        try: c.call("started", 20, pid=k.pid); says("taken")
        except OSError as e: says(e.code)
        """)
    j, = world.jobs()
    assert said == ["400"] and world.core._authority(j) == (None, 0, None) and j["launch_pgid"] is None and j["pid"] is None


def test_a_reused_pid_is_not_the_client(world):
    p, said = world.actor("join(); says(c.id)")
    c = world.server.clients[int(said[0])]
    c["started"] -= 5           # the process on record was another one with this pid
    world.round()
    assert world.server.clients == {} and world.held() == [] and p.poll() is None


# ------------------------------------------------------------------------------------------- abuse: how much
def test_a_flood_of_locks_costs_a_fixed_amount(world, monkeypatch):
    p, said = world.actor("join(); says(c.id)")
    world.actor("for i in range(6000): lock(sq.BASE + (i % 500) * sq.CLIENT + (i // 500) * 64 * sq.INDEX + 2 * i)")
    n, real = [], sq.getlk
    monkeypatch.setattr(sq, "getlk", lambda *a: n.append(1) or real(*a))
    monkeypatch.setattr(sq, "SCAN_PROBES", 300)
    messages, gone = world.server.scan()
    assert len(n) <= 300 and gone == [] and messages == []
    assert world.server.flooded and world.server.wait() == sq.FLOOD_TICK_S
    p.kill()
    p.wait()
    world.until(lambda: not world.server.clients, "a known client is still looked after")
    assert world.held() == []


def test_one_lock_over_everything_only_hides(world):
    """The other clients cannot be heard, and must not look for a free number for ever: they run directly."""
    world.actor("lock(sq.BASE, 0)")
    p = world.run("--", sys.executable, "-c", "raise SystemExit(3)")
    world.until(lambda: p.poll() is not None, "it runs without the queue")
    assert p.returncode == 3 and "running the command directly" in p.communicate()[1]
    assert world.server.clients == {} and not world.server.flooded


def test_limits_on_new_clients(world, monkeypatch):
    monkeypatch.setattr(sq, "MAX_CLIENTS", 2)
    world.actor("join()")
    world.actor("join()")
    hello = "send(7, 1, {'op': 'hello', 'q': 1, 'v': 1, 'n': '0123456789abcdef'})"
    world.actor(hello)
    world.round()
    assert len(world.server.clients) == 2
    monkeypatch.setattr(sq, "MAX_CLIENTS", 9)
    monkeypatch.setattr(sq, "NEW_PER_S", 0)
    world.server.tokens = 0
    world.round()
    assert len(world.server.clients) == 2
    world.server.tokens = 1
    world.round()
    assert len(world.server.clients) == 3


# ------------------------------------------------------------------------------------------- abuse: files
# (out of a sandbox's reach as a rule: only one whose workspace is the home folder itself can write there)
def test_planted_replies_are_never_followed(world, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("mine")
    _, said = world.actor("""
        c.call("hello", 20, v=sq.VERSION, n=c.nonce)
        for name in ("%05x.json" % c.id, ".%05x.json" % c.id):
            try: os.unlink(os.path.join(sys.argv[1], name))
            except OSError: pass
            os.symlink(""" + repr(str(victim)) + """, os.path.join(sys.argv[1], name))
        c.call("job", 20, name="n", label="l", priority=2)
        says(c.id)
        """)
    assert victim.read_text() == "mine"
    st = os.lstat(os.path.join(world.path, "%05x.json" % int(said[0])))
    assert stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600


@pytest.mark.parametrize("plant", ["fifo", "symlink", "folder"])
def test_a_planted_box_is_replaced_or_refused(world, tmp_path, plant):
    world.server.close()
    box = os.path.join(world.path, "box")
    os.unlink(box)
    victim = tmp_path / "victim"
    victim.write_text("mine")
    {"fifo": lambda: os.mkfifo(box), "symlink": lambda: os.symlink(victim, box), "folder": lambda: os.mkdir(box)}[plant]()
    world.restart()
    assert world.server.ready() == (plant != "folder")          # (and it did not wait for the FIFO's other end)
    assert victim.read_text() == "mine"
    if plant != "folder":
        assert stat.S_ISREG(os.lstat(box).st_mode)


def test_a_folder_that_is_a_link_is_refused(world, tmp_path):
    world.server.close()
    elsewhere = tmp_path / "elsewhere"
    os.rename(world.path, str(elsewhere))
    os.symlink(str(elsewhere), world.path)
    before = sorted(os.listdir(str(elsewhere)))
    world.restart()
    assert world.server.ready() is False and sorted(os.listdir(str(elsewhere))) == before
    assert world.server.dir is None
    world.server._remove("nothing")         # (without its folder it touches no file, also not in the current one)


def test_a_run_folder_that_is_a_link_is_refused(world, tmp_path):
    """With a loadcap home that a sandbox can write to, the folder above ours can be a link too."""
    world.server.close()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    run = os.path.dirname(world.path)
    os.rename(run, run + ".old")
    os.symlink(str(elsewhere), run)
    world.restart()
    assert world.server.ready() is False and os.listdir(str(elsewhere)) == []


def test_a_failed_start_keeps_no_descriptor(world, monkeypatch):
    world.server.close()
    world.actor("lock(0)")
    real = sq.open_plain

    def no_new_file(name, flags, dir_fd, *mode):
        if name.startswith(".box"):
            raise OSError("disk full")
        return real(name, flags, dir_fd, *mode)
    monkeypatch.setattr(sq, "open_plain", no_new_file)
    world.server.checked = -1e9
    assert world.server.ready() is False and (world.server.fd, world.server.dir) == (None, None)
    monkeypatch.undo()
    world.server.checked = -1e9
    assert world.server.ready() is True


@pytest.mark.parametrize("how", ["reads", "overrides"])
def test_a_new_file_is_not_locked_by_others_first(world, monkeypatch, how):
    """Somebody watches the folder and is faster than the coordinator with the lock on its new file. It cannot open the
    file; and if it could (Linux: a process that is root in a namespace of its own), another file is made at once."""
    world.server.close()
    world.actor("lock(0)")          # so that a new file is needed
    real, beaten = sq.open_plain, []

    def watched(name, flags, dir_fd, *mode):
        fd = real(name, flags, dir_fd, *mode)
        if flags & os.O_CREAT and "json" not in name and not beaten:
            beaten.append(name)
            if how == "overrides":
                os.fchmod(fd, 0o600)
            p = world.popen([sys.executable, "-c", "import fcntl, os, sys; fcntl.lockf(os.open(sys.argv[1], 0), fcntl.LOCK_SH, 1, 0); "
                             "print('ok', flush=True); sys.stdin.read()", os.path.join(world.path, name)])
            assert (p.stdout.readline() == "ok\n") == (how == "overrides") or name == ".box"
        return fd
    monkeypatch.setattr(sq, "open_plain", watched)
    world.server.checked = -1e9
    assert world.server.ready() is True and beaten
    assert os.listdir(world.path) == ["box"] and stat.S_IMODE(os.stat(os.path.join(world.path, "box")).st_mode) == 0o600


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only there a lock can outlive the process it names")
def test_a_lock_that_names_a_process_without_the_file(world, monkeypatch):
    """clone(CLONE_FILES), lock, exit: the lock stays and names a pid that another program may get."""
    other = world.popen(["sleep", "300"])
    p = world.popen([sys.executable, "-c", ACTOR % (ROOT, "send(7, 1, {'op': 'hello', 'q': 1, 'v': 1, 'n': '0123456789abcdef'})"),
                     world.path])
    assert p.stdout.readline() == "end\n"
    real = sq.getlk
    monkeypatch.setattr(sq, "getlk", lambda *a: (lambda r: r and r[:2] + (other.pid,) + r[3:])(real(*a)))
    assert world.server.scan()[0] == []
    monkeypatch.undo()
    assert [m[:2] for m in world.server.scan()[0]] == [(7, p.pid)]


def test_the_folder_is_closed_to_others(world):
    os.chmod(world.path, 0o777)
    world.restart()
    assert world.server.ready() and stat.S_IMODE(os.stat(world.path).st_mode) == 0o700


def test_two_coordinators(world):
    other = """
        s = sq.Server(None, sys.argv[1])
        c.close(); s.open(); says("serves", s.fd is not None)
        """
    world.server.close()
    p, said = world.actor(other)
    assert said == ["serves True"]
    world.server.checked = -1e9
    assert world.server.ready() is False
    p.kill()
    p.wait()
    world.server.checked = -1e9
    assert world.server.ready() is True


def test_a_reader_cannot_keep_the_coordinator_out(world):
    world.server.close()
    world.actor("lock(0)")
    world.server.checked = -1e9
    assert world.server.ready() is True


def test_the_client_waits_for_no_impostor(world):
    """A reader's lock on byte 0 is not a coordinator, and a FIFO in place of a file does not hold the client up."""
    world.server.close()
    world.actor("lock(0)")
    p = world.run("--", "true")
    assert "running the command directly" in p.communicate(timeout=60)[1] and p.returncode == 0
    os.unlink(os.path.join(world.path, "box"))
    os.mkfifo(os.path.join(world.path, "box"))
    p = world.run("--", "true")
    assert "running the command directly" in p.communicate(timeout=60)[1] and p.returncode == 0


def test_a_reader_is_not_taken_for_a_coordinator(world):
    assert world.actor("says(c.alive())")[1] == ["True"]
    world.server.close()
    world.actor("lock(0)")
    _, said = world.actor("says(c.alive(), sq.getlk(c.fd, 0, 1) is not None)")
    assert said == ["False True"]


def test_a_flock_is_not_a_coordinator(world):
    """macOS: flock(LOCK_EX) works on a file that is open for reading only, and F_GETLK shows it as a write lock of
    pid -1. (On Linux the two kinds of locks do not see each other.)"""
    world.server.close()
    world.actor("fcntl.flock(c.fd, fcntl.LOCK_EX)")
    assert world.actor("says(c.alive())")[1] == ["False"]
    p = world.run("--", "true")
    assert "running the command directly" in p.communicate(timeout=60)[1] and p.returncode == 0
    world.restart()
    assert world.server.ready() is True
    assert world.actor("says(c.alive())")[1] == ["True"]


def test_a_waiting_command_moves_away_from_a_locked_file(world, monkeypatch):
    """The coordinator is gone for a moment, and somebody locks the file before the next one starts."""
    world.actor("join(8)")
    p = world.run("--cpu", "8", "--ram", "0", "--", "true")
    world.until(lambda: len(world.held()) == 2, "it waits")
    world.server.close()
    # (on macOS the locks of the waiting clients are in the way of a flock on everything; most of the time they have none)
    world.actor("""
        while True:
            try: fcntl.flock(c.fd, fcntl.LOCK_EX | fcntl.LOCK_NB); break
            except OSError: time.sleep(0.05)
        """)
    world.restart()
    world.procs[0].kill()
    world.until(lambda: p.poll() is not None, "it had its turn")
    assert p.returncode == 0 and len(world.jobs()) == 2


def test_a_number_that_is_in_use_is_not_taken(world):
    """A client that waits holds no locks: only its answer file shows that its number is taken."""
    _, said = world.actor("join(8); says(c.id)")
    code = """
        real = [%s, 12345]
        sq.secrets.randbits = lambda n: real.pop(0)
        c.close(); c = sq.Client(sys.argv[1]); c.open()
        says(c.id)
        """ % said[0]
    assert world.actor(code)[1] == ["12345"]


# ------------------------------------------------------------------------------------------- how a job ends
@pytest.mark.parametrize("paused", [False, True])
def test_a_command_that_runs_on_has_not_ended(world, monkeypatch, paused):
    monkeypatch.setattr(sq, "ORPHAN_S", 0)
    p, said = world.actor("""
        join(); k = child(); c.call("started", 20, pid=k.pid); says(k.pid); says("end")
        sys.stdin.readline(); c.call("finished", 20, how="failed"); says("end")
        """)
    j, kid = world.jobs()[0]["id"], psutil.Process(int(said[0]))
    if paused:
        world.core.request_pause(j)
    line(p)
    world.until(lambda: next(iter(world.server.clients.values()))["ack"] == 5, "it said so")
    for _ in range(3):
        world.round()
    assert world.jobs()[0]["state"] == ("paused" if paused else "running") and len(world.held()) == 1
    world.until(lambda: (kid.status() == psutil.STATUS_STOPPED) == paused, "it is stopped, or not")      # (on a busy Linux a moment later)
    kid.kill()
    world.until(lambda: world.jobs()[0]["state"] == "finished", "it has ended")
    assert world.jobs()[0]["end_reason"] == "failed" and world.held() == [] and p.poll() is None


def test_what_a_command_leaves_running_does_not_hold_loadcap_run_up(world, monkeypatch):
    monkeypatch.setattr(sq, "ORPHAN_S", 0)
    p = world.run("--cpu", "1", "--ram", "0", "--", "sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!; read x; exit 5")
    world.until(lambda: world.core.groups, "its command is known")
    line(p)
    world.until(lambda: p.poll() is not None, "it exits")
    left = int(p.communicate()[0])
    try:
        for _ in range(3):
            world.round()
        assert p.returncode == 5 and len(world.held()) == 1
    finally:
        os.kill(left, signal.SIGKILL)
    world.until(lambda: not world.server.clients, "the rest has ended")
    assert world.held() == [] and world.jobs()[0]["end_reason"] == "failed"


def ends(world):
    """A client that ends its command on a first line from us, and says so on a second one."""
    return world.actor("""
        join(); k = child(); c.call("started", 20, pid=k.pid); says(k.pid); says("end")
        sys.stdin.readline(); k.kill(); k.wait()
        sys.stdin.readline(); c.call("finished", 20, how="done")
        """)


def line(p):
    p.stdin.write("\n")
    p.stdin.flush()


def warnings(world):
    return [e["msg"] for e in world.core.db.q("SELECT msg FROM events WHERE level='warn'")]


def test_a_job_is_not_taken_for_crashed_while_its_end_is_on_the_way(world):
    p, said = ends(world)
    line(p)
    world.until(lambda: not psutil.pid_exists(int(said[0])), "the command has ended")
    world.core.check_jobs()         # (it runs between the end of the command and the message about it)
    line(p)
    world.until(lambda: world.jobs()[0]["state"] != "running", "the end is known")
    j, = world.jobs()
    assert (j["state"], j["end_reason"]) == ("finished", "done") and world.held() == [] and warnings(world) == []


def test_an_end_that_is_reported_too_late_still_counts(world):
    p, said = ends(world)
    line(p)
    world.until(lambda: not psutil.pid_exists(int(said[0])), "the command has ended")
    world.core.check_jobs()
    world.core.sandbox_jobs = {k: v - 60 for k, v in world.core.sandbox_jobs.items()}
    world.core.check_jobs()
    assert world.jobs()[0]["end_reason"] == "unknown" and world.held() == []       # nobody has said anything for long
    line(p)
    world.until(lambda: world.jobs()[0]["end_reason"] != "unknown", "the end is known")
    assert (world.jobs()[0]["state"], world.jobs()[0]["end_reason"]) == ("finished", "done")


def test_a_command_that_ends_while_the_coordinator_is_away(world):
    """From in here nobody can leave a word about how it ended. So it is not known, and it is not to be started again."""
    p = world.quick_run("--cpu", "1", "--ram", "0", "--", "sh", "-c", "read x",
                        setup="from loadcap import sandbox_queue as sq; sq.END_WAIT_S = 0.3")
    world.until(lambda: world.core.groups, "its command is known")
    world.server.close()
    line(p)
    assert p.wait(30) == 0
    world.core = Core(DB(world.core.db.path))
    world.restart()
    world.until(lambda: not world.server.clients, "the client is forgotten")
    j, = world.jobs()
    assert (j["state"], j["end_reason"], j["reason"]) == ("finished", "unknown", "ended while loadcap was away: check the output")
    assert world.held() == [] and world.core.sandbox_jobs == {}


def test_a_command_that_never_ran_or_was_ended_says_why(world):
    world.core.update_settings({"max_cpu_cores": 2})
    big = world.run("--cpu", "3", "--ram", "0", "--label", "big", "--", "true")
    missing = world.run("--cpu", "1", "--ram", "0", "--label", "missing", "--", "/no/such/program")
    runaway = world.run("--cpu", "1", "--max-ram", "0.2", "--label", "runaway", "--", sys.executable, "-c",
                        "import time; x = b'x' * (900 << 20); time.sleep(20)")
    world.until(lambda: all(p.poll() is not None for p in (big, missing, runaway)), "they have ended")
    assert (big.returncode, missing.returncode, runaway.returncode) == (1, 127, 122)
    ends = {j["label"]: (j["state"], j["end_reason"], j["reason"]) for j in world.jobs()}
    assert ends["missing"] == ("finished", "not_started", "command not found: /no/such/program")
    assert ends["runaway"] == ("finished", "failed", "ended at its memory limit of 0.2 GB (--max-ram)")
    assert ends["big"][:2] == ("finished", "refused") and "your cap of 2" in ends["big"][2]


@pytest.mark.parametrize("fields, state", [
    ({"state": "needs_relaunch", "desired": "running", "exited": 1}, "finished"),                    # check_jobs
    ({"state": "needs_relaunch", "desired": "paused", "reason": "guard", "exited": 1}, "finished"),  # the memory guard
    ({"state": "paused", "desired": "paused", "reason": "heat", "exited": 1}, "finished"),
    ({"state": "paused", "desired": "paused", "reason": "user", "exited": 1}, "paused")])            # the user's Stop
@pytest.mark.parametrize("says_so", [True, False])
def test_what_a_client_leaves_behind(world, monkeypatch, fields, state, says_so):
    """No job of a sandboxed client that has gone stays listed: nothing could start it again. Only one that the user
    stopped does, like any other."""
    monkeypatch.setattr(sq, "ORPHAN_S", 0)
    p, said = ends(world)
    os.kill(int(said[0]), signal.SIGKILL)
    line(p)
    world.core.db.update("jobs", "id", world.jobs()[0]["id"], fields)
    if says_so:
        line(p)
        world.until(lambda: next(iter(world.server.clients.values()))["ack"] == 5, "it said so")
    p.kill()
    p.wait()
    world.until(lambda: not world.server.clients, "the client is forgotten")
    j, = world.jobs()
    assert j["state"] == state and world.held() == [] and world.core.sandbox_jobs == {}
    assert world.core.db.one("SELECT status FROM sessions")["status"] == "ended"


def test_nothing_of_it_is_published(world):
    """The label is a way out for data from a sandbox without a network, if the user presses Publish."""
    world.actor("""
        c.call("hello", 20, v=sq.VERSION, n=c.nonce)
        c.call("job", 20, name="SECRETNAME", label="SECRETLABEL", priority=2)
        c.call("lease", 20, cpu=1, ram=0, gpu=False, vram=0, est=1, guessed=[])
        """)
    assert "SECRETLABEL" in json.dumps([world.jobs(), world.core.db.q("SELECT * FROM sessions")], default=str)
    assert "SECRET" not in json.dumps(world.core.public_snapshot(), default=str)
    assert [r["private"] for t in ("sessions", "jobs", "leases") for r in world.core.db.q("SELECT private FROM " + t)] == [1, 1, 1]


# ------------------------------------------------------------------------------------------- with a real coordinator
def test_with_a_running_coordinator():
    """The whole way: a coordinator process, and `loadcap run` whose network is cut off."""
    from instance import Instance
    with Instance() as inst:
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(          # (a machine short of memory would queue it)
            inst.url + "/settings", method="PUT", data=b'{"ram_headroom_gb": 0}', headers={"Content-Type": "application/json"}),
            timeout=10).close()
        blocked = "import sys; from loadcap import cli, service; service.urlopen = None; cli.main(sys.argv[1:])"
        p = subprocess.Popen([sys.executable, "-c", blocked, "run", "--cpu", "1", "--ram", "0", "--label", "cut off", "--", "cat"],
                             env=inst.env(CODEX_SANDBOX_NETWORK_DISABLED="1"), stdin=subprocess.PIPE, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def api(method, path):
            with urllib.request.urlopen(urllib.request.Request(inst.url + path, method=method, data=b"{}" if method == "POST" else None),
                                        timeout=10) as r:
                return json.loads(r.read().decode())

        def wait(ok):
            end = time.monotonic() + 60
            while time.monotonic() < end:
                j = next((x for x in api("GET", "/jobs") if x["label"] == "cut off"), {})
                if ok(j):
                    return j
                time.sleep(0.1)
            pytest.fail("waited in vain; last: %s" % j)
        try:
            j = wait(lambda j: j.get("pid"))
            assert [x["job_id"] for x in api("GET", "/leases")] == [j["id"]]
            assert api("POST", "/jobs/%s/pause" % j["id"])["state"] == "paused"
            wait(lambda _: psutil.Process(j["pid"]).status() == psutil.STATUS_STOPPED)      # (on a busy Linux a moment later)
            api("POST", "/jobs/%s/resume" % j["id"])
            out, err = p.communicate("through\n", timeout=60)
            assert (out, err, p.returncode) == ("through\n", "", 0)
            assert wait(lambda j: j.get("state") == "finished")["end_reason"] == "done"
        finally:
            if p.poll() is None:
                for q in psutil.Process(p.pid).children():      # (one that is still stopped would hold the output open)
                    q.kill()
                p.kill()
            p.communicate()


def test_the_message_after_installing_the_codex_hook(monkeypatch, capsys):
    from loadcap import agent_hooks
    monkeypatch.setattr(agent_hooks, "install", lambda n: None)
    assert cli._agent_hooks(["codex"], "install") == 0
    assert "without a lease" not in capsys.readouterr().out
