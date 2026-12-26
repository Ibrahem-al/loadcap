"""Linux background priority (loadcap/core/autogroup.py). The first half runs everywhere, with the kernel's
autogroups faked. The second half runs on Linux, on real ones, on processes of its own only: it changes and
restores real nice values as an ordinary user. (effective() is forced there: CI runners are inside a CPU
cgroup, where the values are written and read back but move no CPU time.)"""
import os
import signal
import subprocess
import sys
import time

import pytest

from loadcap import core as core_mod
from loadcap.core import Core, autogroup
from loadcap.db import DB

# a process that starts a child in its session, and on request one with a session of its own, and can then exit
LEADER = """
import subprocess, sys
kid = subprocess.Popen(["sleep", "60"])
print(kid.pid, flush=True)
for line in sys.stdin:
    if line.strip() == "exit":
        break
    print(subprocess.Popen(["sleep", "60"], start_new_session=True).pid, flush=True)
"""


class Job(object):
    """A session of its own (as `loadcap run` starts a command), with one child in it."""

    def __init__(self, setsid=True):
        self.p = subprocess.Popen([sys.executable, "-c", LEADER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, start_new_session=setsid)
        self.pid = self.p.pid
        self.kid = int(self.p.stdout.readline())
        self.others = []

    def spawn_outside(self):
        self.p.stdin.write("setsid\n")
        self.p.stdin.flush()
        self.others.append(int(self.p.stdout.readline()))
        return self.others[-1]

    def exit_leader(self):
        self.p.stdin.write("exit\n")
        self.p.stdin.flush()
        self.p.wait(timeout=30)

    def kill(self):
        for pid in [self.kid] + self.others:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self.p.kill()
        self.p.wait()
        self.p.stdin.close()
        self.p.stdout.close()


@pytest.fixture
def jobs():
    made = []

    def make(**kw):
        made.append(Job(**kw))
        return made[-1]

    yield make
    for j in made:
        j.kill()


@pytest.fixture
def capped(tmp_path, monkeypatch):
    """-> make(*processes): a coordinator with a CPU cap that throttles, those processes as its jobs."""
    made = []
    monkeypatch.setattr(core_mod, "AUTOGROUP", True)

    def make(*procs, live=False):
        c = Core(DB(str(tmp_path / ("state%d.db" % len(made)))))
        made.append(c)
        c.peer_on = False
        c.heat_live = live                      # True: a real watchdog
        c.external_cap_path = None
        c.update_settings({"cpu_cap_pct": 30, "throttle_agent_children": False})    # (never anyone else's process)
        sid = c.register_session({"name": "s"})["session_id"]
        c.ids = [c.create_job({"session_id": sid, "backend": "mac", "label": "j%d" % n, "pid": p.pid,
                               "self_pid": True, "self_pgid": True})["job_id"] for n, p in enumerate(procs)]
        c.guard_tick({"cpu_pct": 90.0, "cores": 10, "ram_total_gb": 64.0, "ram_available_gb": 40.0, "ram_used_pct": 30.0,
                      "pressure": "normal", "swap_used_mb": 0.0, "swap_total_mb": 0.0, "gpu_pct": 0, "ts": time.time()})
        c.heat_tick(1000.0)
        return c

    yield make
    for c in made:
        c.heat_shutdown()


def _lift(c, t=1001.0):
    c.update_settings({"cpu_cap_pct": 0})
    c.heat_tick(t)


def _until(cond, what, timeout=30.0):
    end = time.time() + timeout
    while not cond():
        assert time.time() < end, what
        time.sleep(0.05)


# ------------------------------------------------------------------ everywhere: faked autogroups
class Kernel(object):
    """One autogroup per session, as the kernel keeps them."""

    def __init__(self, monkeypatch):
        self.nice, self.busy, self.pids = {}, False, []
        monkeypatch.setattr(autogroup, "read", self.read)
        monkeypatch.setattr(autogroup, "write", self.write)
        monkeypatch.setattr(autogroup, "effective", lambda pid: True)
        monkeypatch.setattr(autogroup, "_candidates", lambda pid: [pid] + self.pids)

    def of(self, pid):
        return self.nice.get(os.getsid(pid), 0)

    def read(self, pid):
        try:
            return "/autogroup-%d" % os.getsid(pid), self.of(pid)
        except OSError:
            return None

    def write(self, pid, name, nice):
        got = self.read(pid)
        if got is None or got[0] != name:
            return False
        if self.busy:
            raise BlockingIOError(11, "the 100 ms limit")
        self.nice[os.getsid(pid)] = nice
        return True


@pytest.fixture
def kernel(monkeypatch):
    return Kernel(monkeypatch)


def test_the_cap_lowers_the_jobs_session_and_restores_it(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    assert (kernel.of(j.pid), kernel.of(j.kid)) == (19, 19)
    _lift(c)
    assert (kernel.of(j.pid), kernel.of(j.kid), c._lowered) == (0, 0, {})


def test_a_job_inside_somebody_elses_session_is_left_alone(kernel, capped, jobs):
    j = jobs(setsid=False)                      # (in the test's own session, as a job in an agent's shell is)
    c = capped(j)
    assert c.ids[0] in c._throttled and kernel.of(j.pid) == 0 and not kernel.nice


def test_a_value_set_by_somebody_else_is_not_undone(kernel, capped, jobs):
    j = jobs()
    kernel.nice[j.pid] = 5
    c = capped(j)
    _lift(c)
    assert kernel.of(j.pid) == 5


def test_a_value_changed_while_the_job_was_slowed_is_left_as_it_is(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    kernel.nice[j.pid] = 7
    _lift(c)
    assert (kernel.of(j.pid), c._lowered) == (7, {})


def test_a_restore_that_fails_is_tried_again_with_the_next_tick(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    kernel.busy = True
    _lift(c)
    assert kernel.of(j.pid) == 19 and c._lowered
    kernel.busy = False
    c.heat_tick(1002.0)
    assert (kernel.of(j.pid), c._lowered) == (0, {})


def test_restored_through_a_child_when_the_leader_has_exited(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    kernel.pids = [j.kid]
    j.exit_leader()
    _lift(c)
    assert (kernel.of(j.kid), c._lowered) == (0, {})


def test_a_job_handed_to_another_throttler_is_not_left_lowered(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    c._throttle_release(c.ids[0], keep_bg=True)
    c._continue_leftovers()
    assert (kernel.of(j.pid), c._lowered) == (0, {})


def test_a_stopping_coordinator_restores(kernel, capped, jobs):
    j = jobs()
    c = capped(j)
    c.heat_shutdown()
    assert (kernel.of(j.pid), c._lowered) == (0, {})


@pytest.mark.parametrize("enabled,cgroup,control,expected", [
    ("1", "0::/", "cpu memory", True),
    ("0", "0::/", "cpu memory", False),
    ("1", "0::/user.slice/user-1000.slice/session-2.scope", "cpuset cpu io memory pids", False),
    ("1", "0::/user.slice/user-1000.slice/session-2.scope", "memory pids", True),
    ("1", "0::/user.slice", None, False),                       # cannot be told
    ("1", "4:cpu,cpuacct:/\n0::/user.slice", "cpu", True),      # cgroup v1: its CPU hierarchy decides
    ("1", "4:cpu,cpuacct:/docker/ab\n0::/", None, False),
    ("1", "", "memory", False),
    (None, "0::/", "", False),                                  # a kernel without autogroups
])
def test_effective_only_in_the_root_cpu_cgroup(monkeypatch, enabled, cgroup, control, expected):
    files = {autogroup.ENABLED: enabled and enabled + "\n", "/proc/7/cgroup": cgroup, autogroup.ROOT_CONTROL: control}
    monkeypatch.setattr(autogroup, "_text", files.get)
    assert autogroup.effective(7) is expected


def test_only_an_autogroup_line_is_believed():
    assert autogroup._parse("/autogroup-12 nice 19\n") == ("/autogroup-12", 19)
    for text in (None, "", "/autogroup-12 nice x", "/autogroup-1;rm nice 0", "garbage nice 0"):
        assert autogroup._parse(text) is None, text


# ------------------------------------------------------------------ Linux: real autogroups
linux = pytest.mark.skipif(autogroup.read(os.getpid()) is None, reason="needs Linux autogroups")


def _nice(pid):
    got = autogroup.read(pid)
    return None if got is None else got[1]


@pytest.fixture
def real(monkeypatch):
    monkeypatch.setattr(autogroup, "effective", lambda pid: True)


@linux
def test_linux_lowered_and_restored_without_privileges(real, capped, jobs):
    a, b = jobs(), jobs()                       # two at once: the second write meets the 100 ms limit
    c = capped(a, b)
    assert [_nice(p) for p in (a.pid, a.kid, b.pid, b.kid)] == [19] * 4
    assert _nice(os.getpid()) == 0
    outside = a.spawn_outside()                 # started while its parent was lowered: a new session, at 0
    assert _nice(outside) == 0
    _lift(c)
    c.heat_tick(1002.0)
    assert [_nice(p) for p in (a.pid, a.kid, b.pid, b.kid, outside)] == [0] * 5 and not c._lowered


@linux
def test_linux_restored_after_the_leader_exited(real, capped, jobs):
    j = jobs()
    c = capped(j)
    j.exit_leader()
    assert _nice(j.kid) == 19
    _lift(c)
    assert _nice(j.kid) == 0 and not c._lowered


@linux
def test_linux_the_watchdog_restores_when_the_coordinator_dies(real, capped, jobs):
    a, b = jobs(), jobs()
    c = capped(a, b, live=True)
    assert [_nice(a.kid), _nice(b.kid)] == [19, 19] and c._wd is not None
    a.exit_leader()                             # one of them through a member the watchdog has never heard of
    watchdog = c._wd
    watchdog.stdin.close()                      # the pipe ends without the word "x": the coordinator is gone
    watchdog.wait(timeout=60)
    assert [_nice(a.kid), _nice(b.kid)] == [0, 0]
    c._wd = c._wd_sig = None
