"""Which process is it, and is it still there (loadcap/process_id.py)."""
import os
import subprocess
import time

import psutil
import pytest

from loadcap import process_id, run_nested, system
from loadcap.core import procs
from real_runs import until


def test_a_process_is_gone_only_when_it_has_verifiably_ended():
    p = subprocess.Popen(["sleep", "60"])
    born = process_id.birth(p.pid)
    assert process_id.known({"pid": p.pid, "birth": born}) == (p.pid, born) and not process_id.is_gone(p.pid, born)
    assert process_id.is_gone(p.pid, born + 1)          # the pid belongs to another process now
    for wrong in ({"pid": p.pid, "birth": born + 1}, {"pid": p.pid}, None, 7, {"pid": "x", "birth": "nan"}, {"pid": 1, "birth": 0}):
        assert process_id.known(wrong) == (None, None)
    assert process_id.elsewhere({"pid": p.pid, "birth": born}) is None      # (elsewhere: only what says who it is, and is nobody here)
    assert process_id.elsewhere({"pid": p.pid, "birth": born + 1}) == [p.pid, born + 1]
    for wrong in (None, 7, {}, {"pid": p.pid}, {"pid": p.pid, "birth": "nan"}, {"pid": 1, "birth": process_id.birth(1)}):
        assert process_id.elsewhere(wrong) is None
    p.kill()
    end = time.time() + 10
    while not process_id.is_gone(p.pid, born):          # (a zombie: nobody has waited for it yet)
        assert time.time() < end
        time.sleep(0.02)
    p.wait()
    assert process_id.is_gone(p.pid, born)


@pytest.fixture
def table(monkeypatch):
    """Made-up processes: {pid: (parent's pid, birth; None: it can't be told)}"""
    procs = {}

    class Process(object):
        def __init__(self, pid):
            if pid not in procs:
                raise psutil.NoSuchProcess(pid)
            self.pid = pid

        def ppid(self):
            return procs[self.pid][0]
    monkeypatch.setattr(process_id.psutil, "Process", Process)
    monkeypatch.setattr(process_id, "birth", lambda pid: procs.get(pid, (0, None))[1])
    monkeypatch.setattr(process_id.os, "getpid", lambda: 10)
    monkeypatch.setattr(process_id.os, "getppid", lambda: procs[10][0])
    return procs


@pytest.mark.parametrize("of", [None, 10])
def test_the_number_of_an_ended_parent_leads_nowhere_on_windows(table, monkeypatch, of):
    """Windows gives it to somebody else, such as a compiler (40) in a job (50) that this process has nothing to do with."""
    monkeypatch.setattr(system, "WINDOWS", True)
    job = {"pid": 50, "launch_pgid": 50}
    table.update({10: (20, 9.0), 20: (30, 8.0), 30: (40, 8.0), 40: (50, 12.0), 50: (4, 11.0), 4: (0, 1.0)})
    assert process_id.ancestors(of) == [20, 30] and not run_nested.inside(job, process_id.ancestors(of), 0)
    table[40] = (50, 7.0)
    assert process_id.ancestors(of) == [20, 30, 40]     # (and a parent higher up that has ended)
    table[50] = (4, 6.0)
    assert process_id.ancestors(of) == [20, 30, 40, 50, 4] and run_nested.inside(job, process_id.ancestors(of), 0)
    table[10] = (40, 6.5)
    assert process_id.ancestors(of) == []               # (the first one already)
    table.update({10: (20, 9.0), 20: (30, None)})
    assert process_id.ancestors(of) == []
    del table[20]
    assert process_id.ancestors(of) == []


def test_elsewhere_the_chain_is_what_the_system_says(table, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", False)
    monkeypatch.setattr(process_id, "birth", lambda pid: pytest.fail("asked for a birth"))
    table.update({10: (20, 9.0), 20: (30, 12.0), 30: (1, None)})
    assert process_id.ancestors() == process_id.ancestors(10) == [20, 30]
    del table[30]
    assert process_id.ancestors() == [20, 30]


def test_a_real_parent_is_found():
    assert process_id.ancestors()[0] == os.getppid() and process_id.ancestors(os.getpid()) == process_id.ancestors()


@pytest.mark.skipif(system.WINDOWS, reason="no terminals of this kind on Windows")
def test_a_terminal_that_was_opened_since_is_one(monkeypatch):
    """psutil remembers those of its first look, and a training in a newer one was then stopped for moments: its shell took over."""
    import pty
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("sleep", ["sleep", "30"])
    try:
        until(lambda: psutil.Process(pid).name() == "sleep")        # (it takes its terminal itself, a moment after the fork)
        psutil._psposix.get_terminal_map().clear()
        assert psutil.Process(pid).terminal() is None
        monkeypatch.setattr(process_id, "_terminals_at", [float("-inf")])
        assert procs.has_terminal(pid)
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            assert not procs.has_terminal(p.pid)
        finally:
            p.kill()
            p.wait()
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(fd)


def test_a_process_that_has_just_ended_here_is_no_stranger():
    p = subprocess.Popen(["sleep", "60"])
    who = process_id.myself(p.pid)
    p.kill()
    p.wait()
    known = (p.pid, who["birth"])
    end = time.monotonic() + 10                         # (Windows can go on listing it for a moment)
    while process_id.known(who) != (None, None) and time.monotonic() < end:
        time.sleep(0.05)
    assert process_id.known(who) == (None, None)
    if process_id.where() is None:                      # (Windows)
        assert process_id.elsewhere(who) == list(known)
        return
    assert process_id.seen_here(who) == known and process_id.elsewhere(who) is None
    for other in ("another start, or a container", None):
        there = dict(who, where=other)
        assert process_id.seen_here(there) == (None, None) and process_id.elsewhere(there) == list(known)


def test_the_number_of_a_process_in_a_container_is_no_process_here():
    """A sandbox with numbers of its own can have the /proc of outside (`bwrap --unshare-pid` without --proc): what it says about
    itself is then true of the program that has this number out here."""
    p = subprocess.Popen(["sleep", "60"])
    try:
        who = dict(process_id.myself(p.pid), where="the same start, in a container")
        assert process_id.known(who) == process_id.seen_here(who) == (None, None)
        assert process_id.elsewhere(who) == [p.pid, who["birth"]]
    finally:
        p.kill()
        p.wait()


@pytest.mark.skipif(os.name == "nt" or not os.getuid(), reason="everything may be signalled")
def test_whose_number_it_is():
    p = subprocess.Popen(["sleep", "0"])
    p.wait()
    first = psutil.Process(1).uids().real != os.getuid()        # (in a container the first process can be ours)
    assert [system.is_anothers(n) for n in (1, os.getpid(), p.pid, 2 ** 70)] == [first, False, False, False]


def test_a_process_that_is_hidden_from_here_has_not_ended(monkeypatch):
    """Linux, /proc with hidepid=2: another user's process isn't to be seen, but there."""
    monkeypatch.setattr(process_id, "where", lambda: "here")
    who = {"pid": 4242, "birth": 7.0, "where": "here"}
    monkeypatch.setattr(process_id, "birth", lambda pid: None)
    monkeypatch.setattr(system, "is_anothers", lambda pid: True)
    assert process_id.seen_here(who) == (None, None) and process_id.elsewhere(who) == [4242, 7.0]
    monkeypatch.setattr(system, "is_anothers", lambda pid: False)
    assert process_id.seen_here(who) == (4242, 7.0) and process_id.elsewhere(who) is None
