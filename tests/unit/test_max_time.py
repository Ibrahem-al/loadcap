"""`loadcap run --max-time`: a command that hangs is ended, counted from its start, and its place is free again."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from loadcap import run_max_time, run_memory, system
from instance import Instance, clean_env
from real_runs import ROOT, ask, gone, until

HANG = "import time; print('begun', flush=True); time.sleep(60)"
# (SIGTERM alone doesn't end it, nor its child, which has a session of its own)
STUBBORN = ("import os, signal, subprocess, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True); "
            "print(os.getpid(), p.pid, flush=True); time.sleep(60)")
QUICK = [sys.executable, "-c", "import sys; sys.path.insert(0, %r); from loadcap import cli, run_max_time as t; "
         "t.LOOK_S = t.PAUSED_S = 0.1; t.GRACE_S = 0.5; cli.main()" % ROOT, "run"]
posix = pytest.mark.skipif(system.WINDOWS, reason="signals")


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    return tmp_path / "config.json"


@pytest.fixture(scope="module")
def inst():
    i = Instance()
    i.start()
    yield i
    i.stop()


def run(env, *words, **how):
    return subprocess.run(QUICK + list(words), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env, timeout=60, **how)


def nobody(tmp_path):
    """The environment of a `loadcap run` that finds no coordinator and starts none."""
    return clean_env(LOADCAP_HOME=str(tmp_path), LOADCAP_PORT="1", LOADCAP_NO_START="1")


# ------------------------------------------------------------------------------------------------------- the option
@pytest.mark.parametrize("text, s", [("90", 90), ("90s", 90), ("40m", 2400), ("1.5h", 5400), ("0", 0)])
def test_it_is_written_like_max_wait(text, s):
    assert run_max_time.seconds(text) == s


@pytest.mark.parametrize("text", ["", "soon", "-5", "nan", "10d"])
def test_something_else_is_no_time_and_max_wait_is_not_named(text):
    with pytest.raises(argparse.ArgumentTypeError) as e:
        run_max_time.seconds(text)
    assert "is not a time such as" in str(e.value) and "MAX_WAIT" not in str(e.value)


@pytest.mark.parametrize("s, text", [(2400, "40 min"), (90, "1.5 min"), (100, "100 s"), (5400, "1.5 h"), (0.5, "0.5 s"), (3600, "1 h")])
def test_the_time_is_said_as_it_was_set(s, text):
    assert run_max_time.words(s) == text


def test_the_default_is_in_config_json_and_off(config):
    limit = lambda flag=None: run_max_time.Limit(flag).s  # noqa: E731
    assert limit() is None
    config.write_text('{"job_max_minutes": 40}')
    assert (limit(), limit(60.0), limit(0.0)) == (2400, 60, None)
    assert run_memory.config_problems() == []
    inner, typed = run_max_time.Limit(), run_max_time.Limit(60.0)
    inner.nested(), typed.nested()
    assert (inner.s, typed.s) == (None, 60)             # (the run around it holds the default)


def test_a_default_that_is_no_number_starts_nothing(config, capsys):
    config.write_text('{"job_max_minutes": "40m"}')
    with pytest.raises(ValueError, match="must be a number of minutes"):
        run_max_time.Limit()
    assert "number of minutes" in run_memory.config_problems()[0]


def test_with_locked_limits_it_can_only_be_shorter(config):
    config.write_text('{"job_max_minutes": 40, "limits_locked": true}')
    assert run_max_time.past_lock(None) is run_max_time.past_lock(2400.0) is run_max_time.past_lock(60.0) is None
    for flag in (0.0, 3600.0):
        assert "job_max_minutes is 40" in run_max_time.past_lock(flag)
    assert run_max_time.past_lock(3600.0).startswith("--max-time 60m:") and run_max_time.past_lock(0.0).startswith("--max-time 0:")
    assert "ask the user to allow more" in run_max_time.Limit().said("x")
    config.write_text('{"job_max_minutes": 40}')
    assert run_max_time.past_lock(0.0) is None and "allow more with --max-time" in run_max_time.Limit().said("x")


# -------------------------------------------------------------------------------------------------------- the clock
class Clock(object):
    """Runs Limit._run with a made-up time. still, paused: from when to when the command stands still, and is paused. jump: at this
    time `loadcap run` itself stands still for an hour."""

    def __init__(self, monkeypatch, s, still=(0, 0), paused=(0, 0), ends=1e9, jump=None):
        self.t, self.ends, self.fired, self.jump = 0.0, ends, None, jump
        monkeypatch.setattr(run_max_time.time, "monotonic", lambda: self.t)
        limit = run_max_time.Limit(float(s))
        limit.child, limit.stop = SimpleNamespace(pid=0, poll=lambda: None), SimpleNamespace(wait=self.wait, is_set=lambda: False)
        limit._stands_still = lambda: still[0] <= self.t < still[1]
        limit.paused = lambda: paused[0] <= self.t < paused[1]
        limit._ask_to_end = lambda: setattr(self, "fired", self.t)
        limit._run()

    def wait(self, s):
        self.t += s
        if self.jump is not None and self.t >= self.jump:
            self.t, self.jump = self.t + 3600, None
        return self.t >= self.ends


def test_it_is_ended_when_the_time_is_over_and_not_before(monkeypatch):
    assert Clock(monkeypatch, 100).fired == pytest.approx(100)
    assert Clock(monkeypatch, 100, ends=99).fired is None


def test_a_pause_does_not_count(monkeypatch):
    assert 3700 <= Clock(monkeypatch, 100, still=(50, 3650), paused=(50, 3650)).fired <= 3700 + 2 * run_max_time.PAUSED_S


def test_a_pause_that_stops_loadcap_run_too_does_not_count(monkeypatch):
    """Inside another job, both are in the group that Pause stops. (Or the computer slept)"""
    assert 3690 <= Clock(monkeypatch, 100, jump=50).fired <= 3700


def test_a_command_that_stands_still_by_itself_or_for_a_cpu_limit_is_not_paused(monkeypatch):
    assert Clock(monkeypatch, 100, still=(50, 3650)).fired == pytest.approx(100)


# ---------------------------------------------------------------------------------------------------- real commands
def test_a_command_that_hangs_gives_its_place_back(inst):
    t = time.monotonic()
    p = run(inst.env(), "--max-time", "1", "--label", "hangs", "--", sys.executable, "-c", HANG)
    assert (p.returncode, p.stdout.split()) == (124, ["begun"]) and time.monotonic() - t < 40
    assert "still ran after 1 s (--max-time), so it was ended with all its processes (exit code 124)" in p.stderr
    assert "loadcap stop" not in p.stderr
    j = next(j for j in ask(inst, "GET", "/jobs?all=1") if j["label"] == "hangs")
    assert (j["state"], j["end_reason"], j["reason"]) == ("finished", "failed", "ended at its time limit of 1 s (--max-time)")
    assert not [x for x in ask(inst, "GET", "/leases") if x.get("status") in ("granted", "queued")]


def test_waiting_in_the_queue_does_not_count(inst):
    holds = subprocess.Popen(QUICK + ["--slot", "one", "--", sys.executable, "-c", "print('has it', flush=True); input()"], env=inst.env(),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, universal_newlines=True)
    try:
        assert holds.stdout.readline() == "has it\n"
        p = subprocess.Popen(QUICK + ["--slot", "one", "--max-time", "20", "--label", "waits", "--", sys.executable, "-c", "print('ran')"],
                             env=inst.env(), stdout=subprocess.PIPE, universal_newlines=True)
        until(lambda: [x for x in ask(inst, "GET", "/leases") if x.get("status") == "queued"], "it to wait")
        holds.communicate("\n", timeout=30)
        assert p.communicate(timeout=30)[0] == "ran\n" and p.returncode == 0
    finally:
        holds.kill()


def test_a_command_that_ends_in_time_keeps_its_exit_code(inst):
    p = run(inst.env(), "-q", "--max-time", "30", "--", sys.executable, "-c", "raise SystemExit(7)")
    # (a test beside this one may let memory run out, and then `loadcap run` says that here too)
    assert p.returncode == 7 and "time limit" not in p.stderr, p.stderr


@posix
def test_what_ignores_sigterm_is_killed_with_all_that_it_started(inst):
    p = run(inst.env(), "--max-time", "2", "--", sys.executable, "-c", STUBBORN)
    pids = [int(x) for x in p.stdout.split()]
    assert p.returncode == 124 and len(pids) == 2 and all(gone(x) for x in pids), p.stderr


@posix
def test_a_server_whose_parent_has_ended_long_before_is_ended_too(inst):
    helper = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True); "
              "print(p.pid, flush=True); time.sleep(2)")
    p = run(inst.env(), "--max-time", "5", "--", sys.executable, "-c",
            "import subprocess, sys, time; subprocess.call([sys.executable, '-c', %r]); print('left', flush=True); time.sleep(60)" % helper)
    pid, left = p.stdout.split()
    assert (p.returncode, left) == (124, "left") and gone(int(pid)), p.stderr


@posix
def test_a_command_that_cleans_up_and_returns_0_was_ended_all_the_same(inst):
    tidy = "import signal, sys, time; signal.signal(signal.SIGTERM, lambda *a: (print('tidy', flush=True), sys.exit(0))); time.sleep(60)"
    p = run(inst.env(), "--max-time", "1", "--label", "tidies", "--", sys.executable, "-c", tidy)
    assert (p.returncode, p.stdout) == (124, "tidy\n")
    assert next(j for j in ask(inst, "GET", "/jobs?all=1") if j["label"] == "tidies")["end_reason"] == "failed"


@posix
def test_a_paused_job_has_time_left_when_it_goes_on(inst):
    p = subprocess.Popen(QUICK + ["--max-time", "4", "--label", "paused", "--", sys.executable, "-c", HANG], env=inst.env(),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    try:
        assert p.stdout.readline() == "begun\n"
        j = until(lambda: next((j for j in ask(inst, "GET", "/jobs?all=1") if j["label"] == "paused" and j.get("pid")), None), "its pid")
        os.killpg(j["pid"], signal.SIGSTOP)         # (first, so that the pause is there at once also where the coordinator may not signal)
        assert ask(inst, "POST", "/jobs/%s/pause" % j["id"], {})["state"] == "paused"
        time.sleep(6)
        assert p.poll() is None
        ask(inst, "POST", "/jobs/%s/resume" % j["id"], {})
        os.killpg(j["pid"], signal.SIGCONT)
        assert p.wait(30) == 124
    finally:
        p.kill()


def test_the_default_holds_without_a_coordinator_too(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"job_max_minutes": 1 / 60.0}))
    p = run(nobody(tmp_path), "--", sys.executable, "-c", HANG)
    assert p.returncode == 124 and "(job_max_minutes in " in p.stderr, p.stderr
    p = run(nobody(tmp_path), "--max-time", "0", "--", sys.executable, "-c", "import time; time.sleep(2)")
    assert p.returncode == 0, p.stderr


@posix
def test_without_a_group_of_its_own_only_the_command_is_ended(tmp_path):
    """No coordinator: the command is in the group of whoever called `loadcap run`."""
    line = "%s; echo after $?" % system.command_line(QUICK + ["--max-time", "1", "--", "sh", "-c", "sleep 60 | sleep 60"])
    p = subprocess.run(["sh", "-c", line], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=nobody(tmp_path),
                       timeout=60, start_new_session=True)
    assert p.stdout == "after 124\n", p.stderr


def test_inside_another_job_a_limit_of_its_own_holds(inst):
    inner = QUICK + ["--max-time", "1", "--", sys.executable, "-c", HANG]
    p = run(inst.env(), "--", sys.executable, "-c", "import subprocess; print(subprocess.call(%r))" % inner)
    assert (p.returncode, p.stdout.split()) == (0, ["begun", "124"]), p.stderr
