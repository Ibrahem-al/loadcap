"""Background priority with real processes: macOS hands it on to every process that is started by one that has it,
and `taskpolicy -B` on the parent does not take it back from the child."""
import os
import signal
import subprocess
import sys
import time

import pytest

from loadcap.core import Core, proc_started
from loadcap.core.procs import proc_backgrounded
from loadcap.db import DB

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="taskpolicy is macOS only")

PARENT = """import subprocess, sys
print("up", flush=True)
for line in sys.stdin:
    print(subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL).pid, flush=True)
"""


@pytest.fixture
def parent():
    """A process that starts a child for every line it is sent: parent.child() -> its pid"""
    p = subprocess.Popen([sys.executable, "-c", PARENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         universal_newlines=True, bufsize=1, start_new_session=True)

    def child():
        p.stdin.write("\n")
        return int(p.stdout.readline())

    try:
        assert p.stdout.readline() == "up\n"
        p.child = child
        yield p
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        p.stdin.close()
        p.stdout.close()


def _becomes(pid, background):
    end = time.time() + 10
    while proc_backgrounded(pid) is not background and time.time() < end:
        time.sleep(0.02)
    return proc_backgrounded(pid) is background


def test_release_also_brings_back_what_inherited_it(tmp_path, parent):
    core = Core(DB(str(tmp_path / "state.db")))
    older = parent.child()
    assert _becomes(older, False)
    assert core._bg_put(parent.pid, proc_started(parent.pid), ("job", "a")) is True and _becomes(parent.pid, True)
    child = parent.child()
    assert _becomes(child, True)
    core._bg_undo([("job", "a")])
    assert _becomes(parent.pid, False) and _becomes(child, False) and proc_backgrounded(older) is False
    assert not core._bg_mine


def test_the_watchdog_also_brings_back_what_inherited_it(tmp_path, parent):
    core = Core(DB(str(tmp_path / "state.db")))
    started = proc_started(parent.pid)
    assert core._bg_put(parent.pid, started, ("job", "a")) and _becomes(parent.pid, True)
    theirs = parent.child()
    assert _becomes(theirs, True)
    wd = core._watchdog_spawn([], [(parent.pid, started)], theirs=[theirs])
    child = parent.child()                              # after the watchdog's list was made
    assert _becomes(child, True)
    wd.stdin.close()                                    # the coordinator is gone
    assert wd.wait(timeout=30) == 0
    assert _becomes(parent.pid, False) and _becomes(child, False) and proc_backgrounded(theirs) is True
