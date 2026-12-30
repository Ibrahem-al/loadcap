"""`loadcap run --max-ram`: the rules with a made-up process table, and real throwaway processes that use a few hundred MB."""
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.request

import psutil
import pytest

from loadcap import cli, job_memory, run_memory
from loadcap.job_memory import Job

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from instance import Instance, clean_env  # noqa: E402

RUN = [sys.executable, "-c", "import sys; sys.path.insert(0, %r); from loadcap.cli import main; main()" % ROOT, "run"]
# hold(MB): touches them 4 MB at a time, and stops at 900 whatever happens
HOLD = "import mmap, os, sys, time\ndef hold(mb):\n  m = mmap.mmap(-1, min(mb, 900) << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANON)\n" \
       "  for at in range(0, len(m), 4 << 20): m[at:at + (4 << 20)] = b'1' * (4 << 20)\n  return m\n"
MB = 1 << 20


# ------------------------------------------------------------------------------------------------- which processes
class Table(object):
    """procs: {pid: [parent, group, session, start]}"""

    def __init__(self, **memory):
        self.procs = {1: [0, 1, 1, 0], 50: [1, 50, 50, 1], 100: [50, 100, 100, 5]}
        self.memory, self.exactly, self.counted = {}, [], []

    def pids(self):
        return set(self.procs)

    def info(self, pid):
        return tuple(self.procs[pid]) + ("p%d" % pid,) if pid in self.procs else None

    def own(self, pid):
        return self.memory.get(pid, 0)

    def parts(self, pid):
        return None

    def join(self, own, parts):
        self.counted.append(dict(own))
        return self.exactly.pop(0)


@pytest.fixture
def table(monkeypatch):
    t = Table()
    monkeypatch.setattr(job_memory, "group_exists", lambda g: any(p[1] == g for p in t.procs.values()), raising=False)
    return t


def who(job):
    job.look()
    return sorted(job.members)


def test_children_belong_to_the_job_and_stay_in_it_when_their_parent_ends(table):
    job = Job(table, 100)
    table.procs.update({101: [100, 100, 100, 6], 102: [101, 102, 102, 7], 60: [50, 60, 60, 7]})
    assert who(job) == [100, 101, 102]
    del table.procs[101]
    table.procs[102] = [1, 102, 102, 7]
    assert who(job) == [100, 102]


def test_an_orphan_is_known_by_the_group_or_session_a_process_of_the_job_began(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    who(job)
    # 101 called setsid, started two, and ended before anybody looked again
    del table.procs[101]
    table.procs.update({110: [1, 101, 101, 8], 111: [1, 111, 101, 8], 112: [1, 112, 100, 8], 113: [1, 113, 113, 8]})
    assert who(job) == [100, 110, 111, 112]             # (113 left nothing to know it by)


def test_a_pid_that_is_given_out_again_is_somebody_else(table):
    job = Job(table, 100)
    table.procs[101] = [100, 101, 101, 6]
    who(job)
    del table.procs[101]
    who(job)
    table.procs.update({101: [50, 101, 101, 90], 120: [101, 101, 101, 91]})
    assert who(job) == [100]


def test_a_group_nobody_of_the_job_is_in_any_more_is_not_the_jobs(table):
    """`a | b` in another terminal, long after: a got a pid the job once had, and ended before anybody looked."""
    job = Job(table, 100)
    table.procs[101] = [100, 101, 100, 6]
    who(job)
    del table.procs[101]
    who(job)
    table.procs[120] = [50, 101, 50, 91]
    assert who(job) == [100]


def test_the_coordinator_is_not_part_of_the_job_that_started_it(table):
    job = Job(table, 100, lambda: 105)
    table.procs.update({105: [100, 105, 105, 6], 106: [105, 106, 106, 7]})
    who(job)
    table.procs[107] = [105, 107, 107, 8]
    assert 105 not in who(job) and 107 not in job.members


def test_a_signal_goes_only_to_the_process_that_was_seen(table, monkeypatch):
    sent = []
    monkeypatch.setattr(job_memory.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    job = Job(table, 100)
    job.signal(100, signal.SIGKILL)
    table.procs[100][3] = 99                # another one has the pid now
    job.signal(100, signal.SIGKILL)
    assert sent == [(100, signal.SIGKILL)]


# ---------------------------------------------------------------------------------------------- how much, how often
def test_shared_memory_is_looked_at_only_when_it_decides(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    job.look()
    table.memory = {100: 40, 101: 50}
    assert job.used(100)[0] == 90
    table.memory, table.exactly = {100: 80, 101: 80}, [85]
    assert job.used(100)[0] == 85
    table.memory = {100: 90, 101: 80}                   # (still under it with what the last count found)
    assert job.used(100)[0] == 95
    table.memory, table.exactly = {100: 95, 101: 90}, [101, 102]
    assert job.used(100)[0] == 102
    table.memory = {100: 120, 101: 5}                   # one alone is over
    assert job.used(100)[0] == 125


def test_only_what_a_second_count_finds_too_ends_a_job(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    job.look()
    table.memory, table.exactly = {100: 80, 101: 80}, [130, 85]
    assert job.used(100)[0] == 85 and not table.exactly


def test_what_is_gone_at_the_end_of_a_count_is_left_out(table):
    job = Job(table, 100)
    for pid in (101, 102, 103, 104):
        table.procs[pid] = [100, 100, 100, 6]
    job.look()
    table.memory, table.exactly = dict.fromkeys(range(100, 105), 90), [50]

    def parts(pid):                                     # while the processes are looked at one after another...
        if pid == 104:
            del table.procs[101]                        # one ends,
            table.procs[102] = [1, 102, 102, 99]        # another process gets the pid of one that has ended,
            table.memory[103] = 7                       # and one calls exec
    table.parts = parts
    assert job.used(100)[0] == 50
    assert table.counted == [{100: 90, 103: 7, 104: 90}]


# (pages: changed, compressed; references, mode; pages: own, shared; object, file)
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
@pytest.mark.parametrize("regions, pages", [
    ([[(0, 0, 3, 1, 0, 100, "a", 0)]] * 3, 100),                    # shared and in RAM
    ([[(0, 100, 3, 1, 0, 0, "a", 0)]] * 3, 100),                    # shared and all of it compressed
    ([[(0, 60, 3, 4, 0, 40, "a", 0)]] * 3, 100),                    # partly
    ([[(0, 50, 3, 1, 50, 0, "a", 0)]] * 3, 300),                    # each has written to its copy
    ([[(0, 40, 1, 2, 60, 0, n, 0)] for n in "abc"], 300),           # nothing shared
    ([[(0, 0, 3, 4, 0, 100, ("a", n), 0)] for n in range(3)], 300),  # three parts of one object
])
def test_shared_memory_counts_once_also_when_it_is_compressed(monkeypatch, regions, pages):
    mac = job_memory.Mac()
    monkeypatch.setattr(mac, "_regions", lambda pid: regions[pid])
    page = os.sysconf("SC_PAGE_SIZE")
    assert mac.join({pid: 100 * page for pid in range(3)}, {pid: mac.parts(pid) for pid in range(3)}) == pages * page


def test_it_looks_more_often_near_the_limit():
    gb = 1 << 30
    assert job_memory.rest(0, 64 * gb, 0.0005) == job_memory.LATEST_S
    assert job_memory.rest(7 * gb, 8 * gb, 0.0005) == pytest.approx(1 / 40.0)
    assert job_memory.rest(8 * gb, 8 * gb, 0.0005) == job_memory.SOONEST_S
    assert job_memory.rest(8 * gb, 8 * gb, 0.1) == pytest.approx(0.8)


# ------------------------------------------------------------------------------------------------- option and default
@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    return tmp_path / "config.json"


def test_the_default_limit_comes_from_config_json(config):
    limit = lambda flag=None, ram=None: run_memory.Limit(flag, ram, ["x"]).gb  # noqa: E731
    assert limit() is None                              # off unless asked for
    config.write_text('{"allow_relaunch": true}')
    assert limit() is None
    config.write_text('{"job_max_ram_gb": 8}')
    assert (limit(), limit(2.0), limit(0.0)) == (8, 2, None)
    assert (limit(ram=4), limit(ram=16)) == (8, 16)     # what was declared is not a runaway
    inner = run_memory.Limit(None, None, ["x"])
    inner.nested()
    assert inner.gb is None                             # the run around it has it


@pytest.mark.parametrize("text", ['{"job_max_ram_gb": "8GB"}', '{"job_max_ram_gb": -1}', '{"job_max_ram_gb": true}', '{"job_max_ram_gb": 8,}',
                                  '[{"job_max_ram_gb": 8}]'])
def test_a_default_that_makes_no_sense_is_said_and_not_ignored(config, text, capsys):
    config.write_text(text)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--", "true"])
    assert e.value.code == 1 and "job_max_ram_gb" in capsys.readouterr().err


def test_an_unknown_setting_is_warned_about_and_valid_keys_stay_quiet(config, capsys):
    config.write_text('{"job_max_ram": 8}')
    assert run_memory.default() is None
    err = capsys.readouterr().err
    lines = err.strip().splitlines()
    assert len(lines) == 1
    for part in (str(config), "job_max_ram", "job_max_ram_gb", "allow_relaunch", "sandbox_queue"):
        assert part in lines[0]

    config.write_text('{"job_max_ram_gb": 8, "allow_relaunch": true, "sandbox_queue": false}')
    assert run_memory.default() == 8.0
    assert capsys.readouterr().err == ""


def test_broken_json_reports_location_and_ignores_files_without_the_key(config, capsys):
    config.write_text('{"job_max_ram_gb": 8,}')
    with pytest.raises(ValueError) as e:
        run_memory.default()
    msg = str(e.value)
    assert str(config) in msg and "not valid JSON" in msg and "line 1" in msg and "column" in msg
    assert "job_max_ram_gb" in msg

    config.write_text('{"allow_relaunch": true,}')
    assert run_memory.default() is None
    assert capsys.readouterr().err == ""


def test_bad_options_are_usage_errors(config, capsys):
    for argv in (["--ram", "9", "--max-ram", "8"], ["--max-ram", "-1"], ["--max-ram", "nan"], ["--max-ram", "8TB"]):
        with pytest.raises(SystemExit) as e:
            cli.main(["run"] + argv + ["--", "true"])
        assert e.value.code == 2 and "max-ram" in capsys.readouterr().err


def test_resume_runs_the_command_with_the_same_limit(config):
    assert run_memory.Limit(None, None, ["x"]).again(["x", "a b"]) == ["x", "a b"]
    assert run_memory.Limit(1.5, None, ["x"]).again(["x", "a b"])[-6:] == ["-q", "--max-ram", "1.5", "--", "x", "a b"]


# ------------------------------------------------------------------------------------------------------ for real
@pytest.fixture
def run(tmp_path):
    """run(args..., code=python code) -> the finished `loadcap run` without a coordinator; start=True: the running one."""
    procs = []

    def f(*args, **kw):
        code, start = kw.pop("code", None), kw.pop("start", False)
        cmd = RUN + list(args) + (["--", sys.executable, "-c", HOLD + code] if code else [])
        env = clean_env(LOADCAP_HOME=str(tmp_path / "home"), LOADCAP_URL="http://127.0.0.1:9", **kw)
        procs.append(subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                                      start_new_session=True))
        if start:
            return procs[-1]
        out, err = procs[-1].communicate(timeout=60)
        return procs[-1].returncode, out, err
    yield f
    for p in procs:
        if p.poll() is None:
            p.terminate()
            p.communicate(timeout=20)


def gone(pid, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    return False


def test_a_runaway_is_ended_with_everything_it_started_and_nothing_else(run, tmp_path):
    other = subprocess.Popen(["sleep", "60"])
    try:
        rc, out, err = run("--max-ram", "0.2", code="""
import subprocess
print(subprocess.Popen(["sleep", "60"], start_new_session=True).pid)
print(subprocess.Popen(["sleep", "60"], preexec_fn=lambda: os.setpgid(0, 0)).pid, flush=True)
time.sleep(1)
if os.fork(): time.sleep(60)
hold(900); time.sleep(60)""")
        assert rc == run_memory.EXIT == 122, err
        assert "memory limit" in err and "0.2 GB" in err and "exit code 122" in err and "--max-ram" in err
        assert all(gone(int(p)) for p in out.split()) and len(out.split()) == 2
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_several_processes_count_together(run):
    rc, _, err = run("--max-ram", "0.3", code="[os.fork() for _ in range(2)]\nm = hold(152)\ntime.sleep(30)")
    assert rc == 122, err


def test_memory_the_processes_share_counts_once(run):
    """Five processes that read the same 200 MB, forked and through a shared mapping, are no gigabyte."""
    rc, out, err = run("--max-ram", "0.7", code="""
both = hold(200), mmap.mmap(-1, 200 << 20)
for at in range(0, 200 << 20, 4 << 20): both[1][at:at + (4 << 20)] = b'1' * (4 << 20)
kids = []
for _ in range(4):
    pid = os.fork()
    if not pid:
        sum(m[at] for m in both for at in range(0, 200 << 20, 4096)); time.sleep(2); os._exit(0)
    kids.append(pid)
print([os.waitpid(k, 0)[1] for k in kids])""")
    assert (rc, out) == (0, "[0, 0, 0, 0]\n"), err


# 8 workers at a time that live for some milliseconds: each touches the 100 MB of its parent, and the 40 MB of a mapping that is
# made anew all the time. Then it ends, or becomes another program. Never more than about 220 MB together.
CHURN = """
block = hold(100)
def worker(shared, n):
    for m in (block, shared): sum(m[at] for at in range(0, len(m), 4096))
    if n % 3 == 0: os.execv("/bin/sh", ["sh", "-c", ":"])
    if n % 3 == 1: shared.close(); time.sleep(0.02)
    os._exit(0)
print("ready", flush=True)
kids, n, end = set(), 0, time.time() + 60
while time.time() < end:
    if n % 8 == 0:
        # Fault in every page without allocating and copying another 40 MB between batches.
        # Some workers keep the forked block long enough to overlap the next mapping.
        shared = mmap.mmap(-1, 40 << 20)
        for at in range(0, len(shared), mmap.PAGESIZE): shared[at] = 1
    n += 1
    pid = os.fork()
    if not pid: worker(shared, n)
    kids.add(pid)
    while len(kids) >= 8: kids.discard(os.wait()[0])
"""


def test_a_count_while_processes_come_and_go_is_never_too_high():
    """The job stays far below 400 MB; counted once per process it is about a gigabyte."""
    p = subprocess.Popen([sys.executable, "-c", HOLD + CHURN], stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert p.stdout.readline() == b"ready\n"
        job = Job(job_memory.Mac() if sys.platform == "darwin" else job_memory.Linux(), p.pid)
        rounds, wrong = 0, []
        start = time.time()
        while rounds < 400 and time.time() < start + (30 if rounds > 100 else 55):      # (a slow machine gets longer; the job lives 60 s)
            job.twice = job.again = 0               # count exactly each time the quick sum is over the limit
            job.look()
            used, own = job.used(400 * MB)
            rounds += sum(own.values()) > 400 * MB
            if used > 400 * MB:
                wrong.append(used // MB)
        assert not wrong, "%d of %d counts were wrong: %s MB" % (len(wrong), rounds, wrong)
        assert rounds > 30, "only %d rounds had something to count" % rounds
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()


SEE = "import json, os, signal, sys; print(json.dumps([dict(os.environ), os.getcwd(), os.getpid() == os.getsid(0), " \
      "[str(signal.getsignal(s)) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)], sys.stdin.isatty(), " \
      "sorted(int(f) for f in os.listdir('/dev/fd') if int(f) < 20)]))"


def test_a_command_within_its_limit_runs_as_without_one(run, tmp_path):
    script = tmp_path / "no-interpreter"
    script.write_text("echo hello\n")
    script.chmod(0o755)
    for cmd in (["sh", "-c", "echo out; echo err >&2; exit 7"], ["sh", "-c", "kill -TERM $$"], ["sh", "-c", "kill -KILL $$"],
                ["no-such-command"], [str(tmp_path)], [str(script)], [sys.executable, "-c", SEE],
                ["sh", "-c", "yes | head -1"]):
        assert run("--max-ram", "1", "--", *cmd) == run("--", *cmd), cmd


def test_signals_reach_the_command(run):
    p = run("--max-ram", "1", "--", "sh", "-c", "trap 'echo asked; exit 3' TERM; echo ready; while :; do sleep 0.1; done", start=True)
    assert p.stdout.readline() == "ready\n"
    p.terminate()
    assert p.communicate(timeout=20)[0] == "asked\n" and p.returncode == 3


GROW_LATER = "print(os.getpid(), flush=True); time.sleep(2.5); m = hold(900); time.sleep(60)"


def test_the_limit_outlives_loadcap_run(run):
    p = run("--max-ram", "0.2", code=GROW_LATER, start=True)
    pid = int(p.stdout.readline())
    # On a Mac the watcher hears of the command a moment after it has started; then a thread waits for the watcher's word.
    # (Killed before that, `loadcap run` leaves a command without a limit.)
    end = time.time() + 2
    while sys.platform == "darwin" and psutil.Process(p.pid).num_threads() < 2:
        assert time.time() < end, "the watcher was not told"
        time.sleep(0.01)
    p.kill()
    p.wait()
    assert not gone(pid, 0.5) and gone(pid)


@pytest.mark.skipif(sys.platform != "darwin", reason="with systemd the kernel holds the limit")
def test_a_watcher_that_was_killed_is_replaced(run):
    p = run("--max-ram", "0.2", code=GROW_LATER, start=True)
    p.stdout.readline()
    watcher = [c for c in psutil.Process(p.pid).children() if "job_memory.py" in " ".join(c.cmdline())]
    assert len(watcher) == 1
    watcher[0].kill()
    assert p.wait(timeout=30) == 122


# ------------------------------------------------------------------------------------------------ with a coordinator
@pytest.fixture(scope="module")
def coordinator():
    with Instance(allow_relaunch=True) as inst:
        inst.api = lambda path, method="GET", body=None: json.loads(urllib.request.urlopen(urllib.request.Request(
            inst.url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"},
            method=method), timeout=10).read().decode())
        inst.api("/settings", "PUT", {"ram_headroom_gb": 0, "throttle_agent_children": False})
        yield inst


def in_queue(coordinator, *args, **kw):
    return subprocess.Popen(RUN + ["--cpu", "0.1"] + list(args), env=dict(coordinator.env(), **kw), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True, start_new_session=True)


def job(coordinator, label):
    return next((j for j in coordinator.api("/state")["jobs"] if j["label"] == label), None)


def until(f, what, seconds=45):
    end = time.time() + seconds
    while time.time() < end:
        got = f()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("waited %d s for %s" % (seconds, what))


def test_the_job_says_that_it_was_ended_for_its_memory(coordinator):
    p = in_queue(coordinator, "--max-ram", "0.2", "--label", "runaway", "--", sys.executable, "-c", HOLD + "hold(900)")
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 122 and "leasing 0.1 cores and 0.2 GB" in err, err       # (never more than it may use)
    j = job(coordinator, "runaway")
    assert (j["state"], j["end_reason"], j["reason"]) == ("finished", "failed", "ended at its memory limit of 0.2 GB (--max-ram)")
    assert not [l for l in coordinator.api("/leases") if l["job_id"] == j["id"] and l["status"] == "granted"]


def test_an_inner_run_has_its_own_limit_inside_the_outer_one(coordinator):
    def nested(outer, inner):
        cmd = shlex.join(RUN + ["-q", "--max-ram", inner, "--", sys.executable, "-c", HOLD + "m = hold(900); time.sleep(30)"])
        p = in_queue(coordinator, "-q", "--max-ram", outer, "--", "sh", "-c", cmd + "; echo inner $?")
        return (p.communicate(timeout=60)[0], p.returncode)
    assert nested("0.8", "0.2") == ("inner 122\n", 0)
    assert nested("0.2", "0.8") == ("", 122)


def test_a_paused_job_keeps_its_limit_and_stop_ends_it(coordinator):
    p = in_queue(coordinator, "--max-ram", "0.2", "--label", "paused", "--", sys.executable, "-c", HOLD + GROW_LATER)
    p.stdout.readline()
    jid = until(lambda: (job(coordinator, "paused") or {}).get("pid") and job(coordinator, "paused")["id"], "the job")
    coordinator.api("/jobs/%s/pause" % jid, "POST", {})
    time.sleep(3)
    assert p.poll() is None
    coordinator.api("/jobs/%s/resume" % jid, "POST", {})
    assert p.wait(timeout=30) == 122
    q = in_queue(coordinator, "--max-ram", "0.2", "--label", "stopped", "--", "sleep", "60")
    jid = until(lambda: (job(coordinator, "stopped") or {}).get("pid") and job(coordinator, "stopped")["id"], "the job")
    coordinator.api("/jobs/%s/stop" % jid, "POST", {})
    assert q.wait(timeout=30) == 143 and job(coordinator, "stopped")["state"] == "paused"
    # Resume starts it again, with its limit: nested in its own lease
    coordinator.api("/jobs/%s/resume" % jid, "POST", {})
    pid = until(lambda: job(coordinator, "stopped")["state"] in ("resuming", "running") and job(coordinator, "stopped")["pid"], "the relaunch")

    def sleeping():
        found = []
        for c in psutil.Process(pid).children(recursive=True):
            try:
                found.append(c.cmdline())
            except psutil.Error:            # it has just ended (busctl)
                pass
        return [words for words in found if words[:1] == ["sleep"]]
    words = until(sleeping, "sleep")
    assert words == [["sleep", "60"]] and "--max-ram 0.2" in " ".join(psutil.Process(pid).cmdline())
    coordinator.api("/jobs/%s/cancel" % jid, "POST", {})
    until(lambda: gone(pid, 0.1), "the end of the relaunch")


# -------------------------------------------------------------------------------------------------- Linux, systemd
BUS = "/run/user/%d/bus" % os.getuid()


@pytest.mark.skipif(not sys.platform.startswith("linux") or not os.path.exists(BUS), reason="needs a systemd user session")
def test_with_a_systemd_user_session_the_kernel_holds_the_limit(run):
    where = "/sys/fs/cgroup$(sed s/^0::// /proc/self/cgroup)"
    show = "cd %s && pwd && cat memory.max memory.swap.max memory.oom.group ../pids.max" % where
    rc, out, err = run("--max-ram", "0.25", "--", "sh", "-c", show)
    folder, rest = out.split("\n", 1)
    assert rc == 0 and "/loadcap-run-" in folder and rest == "%d\n0\n1\nmax\n" % (256 * MB), (out, err)
    end = time.time() + 10
    while os.path.exists(folder) and time.time() < end:
        time.sleep(0.1)
    assert not os.path.exists(folder)               # nothing is left of it
    # without the session bus: the watcher
    rc, out, _ = run("--max-ram", "0.25", "--", "cat", "/proc/self/cgroup", DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere")
    assert rc == 0 and "loadcap-run" not in out
    assert run("--max-ram", "0.2", code="hold(900)", DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere")[0] == 122
