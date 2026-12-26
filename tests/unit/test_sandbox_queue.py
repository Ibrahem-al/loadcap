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

from loadcap import cli
from loadcap import sandbox_queue as sq
from loadcap.core import Core
from loadcap.db import DB

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

ACTOR = """
import os, subprocess, sys, time
sys.path.insert(0, %r)
from loadcap import sandbox_queue as sq
import fcntl
c = sq.Client(sys.argv[1]); c.open()
def lock(at, n=1): fcntl.lockf(c.fd, fcntl.LOCK_SH | fcntl.LOCK_NB, n, at)
def send(client, seq, msg):
    for at in sq.encode(client, seq, msg): lock(at)
def child(argv=("sleep", "300"), **kw): return subprocess.Popen(argv, **dict(dict(start_new_session=True), **kw))
def join(cpu=1.0):
    c.call("hello", 20, v=sq.VERSION, n=c.nonce)
    c.call("job", 20, name="n", label="actor", priority=2)
    return c.call("lease", 20, cpu=cpu, ram=0, gpu=False, vram=0, est=1)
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
    w = World(core, str(home), str(home / "run" / "sandbox-7809"))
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
    ps = [world.run("--cpu", "8", "--ram", "0", "--", sys.executable, "-c", code) for _ in range(2)]
    world.until(lambda: all(p.poll() is not None for p in ps), "both have ended")
    outs = [p.communicate() for p in ps]
    (_, a_end), (b_start, _) = sorted([float(x) for x in o.split()] for o, _ in outs)
    assert a_end <= b_start
    assert sum("queued (waiting for CPU cores" in e for _, e in outs) == 1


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
    p = world.run("--cpu", "8", "--ram", "0", "--", "true")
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
    for method, path in (("PUT", "/settings"), ("POST", "/jobs/j_1/pause"), ("GET", "/state"), ("POST", "/pause-all")):
        with pytest.raises(OSError):
            c.api(method, path, {})


# ------------------------------------------------------------------------------------------- abuse: messages
OK = {"op": "lease", "q": 3, "cpu": 1, "ram": 2.5, "gpu": False, "vram": 0, "est": 10}


@pytest.mark.parametrize("change", [
    {"op": "settings"}, {"op": ["lease"]}, {"resume_cmd": "sh"}, {"cwd": "/"}, {"cpu": -1}, {"cpu": "4"}, {"cpu": True},
    {"cpu": 10 ** 400}, {"ram": float("nan")}, {"ram": float("inf")}, {"gpu": 1}, {"est": None}, {"q": 0}, {"q": "3"}])
def test_only_the_listed_fields_and_types(change):
    assert sq.valid(OK)
    assert not sq.valid(dict(OK, **change))
    assert not sq.valid({k: v for k, v in OK.items() if k != "est"})
    assert not sq.valid([OK])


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


def test_a_process_gets_one_job(world):
    _, said = world.actor("""
        join()
        send((c.id + 1) % 1000, 1, {"op": "hello", "q": 1, "v": 1, "n": "0123456789abcdef"})
        for op in ({"op": "job", "name": "n", "label": "again", "priority": 1},
                   {"op": "lease", "cpu": 0, "ram": 0, "gpu": False, "vram": 0, "est": 0}):
            try: c.call(op.pop("op"), 20, **op); says("taken")
            except OSError as e: says(e.code)
        """)
    assert said == ["400", "400"]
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
    hog, _ = world.actor("lock(sq.BASE, 0)")
    p = world.run("--", "true")
    for _ in range(20):
        world.round()
    assert world.server.clients == {} and not world.server.flooded
    hog.kill()
    world.until(lambda: p.poll() is not None)
    assert p.returncode == 0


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


def test_a_failed_start_keeps_no_descriptor(world, monkeypatch):
    world.server.close()
    world.actor("lock(0)")
    real = sq.open_plain

    def no_new_file(name, flags, dir_fd):
        if name == ".box":
            raise OSError("disk full")
        return real(name, flags, dir_fd)
    monkeypatch.setattr(sq, "open_plain", no_new_file)
    world.server.checked = -1e9
    assert world.server.ready() is False and (world.server.fd, world.server.dir) == (None, None)
    monkeypatch.undo()
    world.server.checked = -1e9
    assert world.server.ready() is True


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


# ------------------------------------------------------------------------------------------- with a real coordinator
def test_with_a_running_coordinator():
    """The whole way: a coordinator process, and `loadcap run` whose network is cut off."""
    from instance import Instance
    with Instance() as inst:
        blocked = "import sys; from loadcap import cli, service; service.urlopen = None; cli.main(sys.argv[1:])"
        p = subprocess.Popen([sys.executable, "-c", blocked, "run", "--cpu", "1", "--ram", "0", "--label", "cut off", "--", "cat"],
                             env=inst.env(CODEX_SANDBOX_NETWORK_DISABLED="1"), stdin=subprocess.PIPE, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def api(method, path):
            import urllib.request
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
            assert psutil.Process(j["pid"]).status() == psutil.STATUS_STOPPED
            api("POST", "/jobs/%s/resume" % j["id"])
            out, err = p.communicate("through\n", timeout=60)
            assert (out, err, p.returncode) == ("through\n", "", 0)
            assert wait(lambda j: j.get("state") == "finished")["end_reason"] == "done"
        finally:
            if p.poll() is None:
                p.kill()
            p.communicate()


def test_the_message_after_installing_the_codex_hook(monkeypatch, capsys):
    from loadcap import agent_hooks
    monkeypatch.setattr(agent_hooks, "install", lambda n: None)
    assert cli._agent_hooks(["codex"], "install") == 0
    assert "without a lease" not in capsys.readouterr().out
