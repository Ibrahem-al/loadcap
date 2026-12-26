"""Finding the busy children of agent CLIs, with processes that end while they are read."""
import os
import subprocess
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
