"""Finding the busy children of agent CLIs, with processes that end while they are read."""
import os
import subprocess
import sys
import time

import psutil
import pytest

from loadcap.core import procs


@pytest.fixture
def agent_child():
    """A process that calls itself codex, and the `sleep` it started. -> pid of the sleep"""
    agent = subprocess.Popen(["codex", "-c", "sleep 60 & wait"], executable="/bin/sh", start_new_session=True)
    try:
        end = time.time() + 10
        # between fork and exec the child still carries its parent's command line, and counts as an agent itself
        while "sleep" not in (names := {k.name(): k.pid for k in psutil.Process(agent.pid).children()}):
            assert time.time() < end, "the shell did not start its child"
            time.sleep(0.02)
        yield names["sleep"]
    finally:
        for p in psutil.Process(agent.pid).children() + [agent]:
            p.kill()
        agent.wait()


@pytest.mark.parametrize("method", ["cmdline", "name"])     # name() reads the command line of long names
def test_a_process_that_ends_while_it_is_read_does_not_hide_the_others(agent_child, monkeypatch, method):
    real = getattr(psutil.Process, method)

    def fails_for_one(self):
        if self.pid == os.getpid():
            raise SystemError("<built-in function proc_cmdline> returned a result with an error set")
        return real(self)

    monkeypatch.setattr(psutil.Process, method, fails_for_one)
    assert agent_child in procs.discover_agent_children()


def test_a_child_that_cannot_be_read_is_left_alone(agent_child, monkeypatch):
    def fails(self):
        if self.pid == agent_child:
            raise SystemError("<built-in function proc_cmdline> returned a result with an error set")
        return ["codex"] if self.pid == psutil.Process(agent_child).ppid() else []

    monkeypatch.setattr(psutil.Process, "cmdline", fails)
    assert agent_child not in procs.discover_agent_children()


def test_a_process_keeps_its_identity_when_the_system_clock_is_set(monkeypatch):
    """psutil (7.1 and later) moves create_time() along when the system clock is set; a job's process, recorded
    before that, must not look like another process afterwards (its lease went, and a second job was let in)."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        started = procs.proc_started(child.pid)
        booted = psutil.boot_time()
        monkeypatch.setattr(psutil._psplatform, "boot_time", lambda: booted + 90.0)
        assert procs.proc_state(child.pid, started) == "alive"
        assert procs.proc_started(child.pid) == started
    finally:
        child.kill()
        child.wait()
