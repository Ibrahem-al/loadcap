"""`loadcap run` inside `loadcap run`, and one that is killed while it waits: real processes on an isolated coordinator."""
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.request

import pytest

from loadcap import run_nested

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from instance import Instance  # noqa: E402

RUN = [sys.executable, "-c", "import sys; sys.path.insert(0, %r); from loadcap.cli import main; main()" % ROOT, "run"]


@pytest.fixture(scope="module")
def coordinator():
    with Instance() as inst:
        inst.api = lambda path, method="GET", body=None: json.loads(urllib.request.urlopen(urllib.request.Request(
            inst.url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"},
            method=method), timeout=10).read().decode())
        # two cores in all, and no headroom: a busy CI runner grants the tiny leases of these tests
        inst.api("/settings", "PUT", {"max_cpu_cores": 2, "ram_headroom_gb": 0, "throttle_agent_children": False})
        yield inst


@pytest.fixture
def start(coordinator):
    """start(cmd, env...) -> a `loadcap run` of its own session; all of them are ended afterwards."""
    procs = []

    def f(*args, **env):
        procs.append(subprocess.Popen(RUN + list(args), env=dict(coordinator.env(), **env), stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, universal_newlines=True, start_new_session=True))
        return procs[-1]
    yield f
    for p in procs:
        if p.poll() is None:
            p.send_signal(signal.SIGCONT)
            p.terminate()
        try:
            p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()


def until(f, what, seconds=45):
    end = time.time() + seconds
    while time.time() < end:
        got = f()
        if got:
            return got
        time.sleep(0.2)
    raise AssertionError("waited %d s for %s" % (seconds, what))


def leases(coordinator, status):
    return [l for l in coordinator.api("/leases") if l["status"] == status]


SMALL = ("--ram", "0.1")


def test_a_nested_run_uses_the_lease_around_it(start):
    inner = shlex.join(RUN + ["--cpu", "8", "--ram", "0.1", "--", "sh", "-c", "echo inner; exit 7"])
    out, err = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", inner + "; exit $?")).communicate(timeout=45)
    assert out == "inner\n"
    assert err == "loadcap run: already inside a loadcap job, running in its 2 cores and 0.1 GB (less than the 8 cores asked for)\n"


def test_a_nested_run_keeps_the_exit_code(start):
    inner = shlex.join(RUN + ["-q", "--", "sh", "-c", "exit 7"])
    p = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", shlex.join(RUN + ["-q", "--", "sh", "-c", inner])))
    assert p.communicate(timeout=45) == ("", "") and p.returncode == 7         # (three deep)


def test_the_variable_alone_does_not_switch_queueing_off_and_a_killed_wait_ends(coordinator, start):
    """On the same queue: a process with a job's variables that is not in the job queues; it keeps its place while it is
    stopped (Ctrl-Z) and loses it when it is killed, although its session lives on."""
    outer = start("--cpu", "2", *SMALL + ("--", "sleep", "300"))
    held = until(lambda: leases(coordinator, "granted"), "the first lease")[0]
    until(lambda: coordinator.api("/jobs/" + held["job_id"])["pid"], "its process")
    env = {"LOADCAP_JOB_ID": held["job_id"], "LOADCAP_SESSION_ID": held["session_id"]}      # as in an old tmux server
    p = start("--cpu", "1", *SMALL + ("--", "true"), **env)
    mine = until(lambda: leases(coordinator, "queued"), "the second lease")[0]
    q = start("--cpu", "1", *SMALL + ("--", "true"), **env)
    other = until(lambda: [l for l in leases(coordinator, "queued") if l["id"] != mine["id"]], "the third lease")[0]
    p.send_signal(signal.SIGSTOP)
    q.send_signal(signal.SIGSTOP)
    q.send_signal(signal.SIGKILL)
    # the coordinator looks at both every 6 s, and it has looked twice when the killed one is gone
    until(lambda: other["id"] not in [l["id"] for l in leases(coordinator, "queued")], "the killed one to lose its place")
    assert [l["id"] for l in leases(coordinator, "queued")] == [mine["id"]]
    assert coordinator.api("/jobs/" + other["job_id"])["state"] == "finished" and p.poll() is None
    assert outer.poll() is None and [l["id"] for l in leases(coordinator, "granted")] == [held["id"]]


@pytest.mark.parametrize("job", [None, {"state": "finished"}, {"exited": True}, {"pid": 1}, {"backend": "colab"}])
def test_not_nested(monkeypatch, job):
    """The job is unknown, over, or not around this process: the command queues."""
    me = {"state": "running", "backend": "mac", "pid": os.getppid(), "exited": False}
    monkeypatch.setenv("LOADCAP_JOB_ID", "j_1")
    lease = {"job_id": "j_1", "status": "granted", "backend": "mac"}

    def ask(method, path, **kw):
        return [lease] if path == "/leases" else job and dict(me, **job)
    assert run_nested.outer_lease(ask) is None
    job = {}
    ask_ok = lambda m, path, **kw: [lease] if path == "/leases" else me      # noqa: E731
    assert run_nested.outer_lease(ask_ok) == lease
    lease["status"] = "queued"
    assert run_nested.outer_lease(ask_ok) is None


def test_what_the_line_says():
    held = {"cpu_cores": 4.0, "ram_gb": 8.0, "gpu": 0}
    say = "loadcap run: already inside a loadcap job, running in its 4 cores and 8 GB"
    assert run_nested.line(held, None, None, False) == run_nested.line(held, 4, 2, False) == say
    assert run_nested.line(held, 6, 16, True) == say + " (less than the 6 cores and 16 GB and the GPU asked for)"
