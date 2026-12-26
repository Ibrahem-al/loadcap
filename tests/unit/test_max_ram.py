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
        self.memory, self.exactly = {}, None

    def pids(self):
        return set(self.procs)

    def info(self, pid):
        return tuple(self.procs[pid]) + ("p%d" % pid,) if pid in self.procs else None

    def own(self, pid):
        return self.memory.get(pid, 0)

    def exact(self, own):
        return self.exactly


@pytest.fixture
def table():
    return Table()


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
    table.memory, table.exactly = {100: 80, 101: 80}, 85
    assert job.used(100)[0] == 85
    table.memory, table.exactly = {100: 90, 101: 80}, None      # (still under it with what the last count found)
    assert job.used(100)[0] == 95
    table.memory, table.exactly = {100: 95, 101: 90}, 101
    assert job.used(100)[0] == 101
    table.memory = {100: 120, 101: 5}                   # one alone is over
    assert job.used(100)[0] == 125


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


@pytest.mark.parametrize("text", ['{"job_max_ram_gb": "8GB"}', '{"job_max_ram_gb": -1}', '{"job_max_ram_gb": true}', '{"job_max_ram_gb": 8,}'])
def test_a_default_that_makes_no_sense_is_said_and_not_ignored(config, text, capsys):
    config.write_text(text)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--", "true"])
    assert e.value.code == 1 and "job_max_ram_gb" in capsys.readouterr().err


def test_bad_options_are_usage_errors(config, capsys):
    for argv in (["--ram", "9", "--max-ram", "8"], ["--max-ram", "-1"], ["--max-ram", "nan"], ["--max-ram", "8GB"]):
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
    words = until(lambda: [c.cmdline() for c in psutil.Process(pid).children(recursive=True) if "sleep" in c.cmdline()[:1]], "sleep")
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
