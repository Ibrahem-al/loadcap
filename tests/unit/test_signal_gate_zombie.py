"""_throttle_signal may SIGSTOP a group whose leader has exited only while that leader is the coordinator's
own unreaped child (a zombie whose parent is this process): only then can its pid not have gone to anyone
else. The same rule _signal_job applies through its tracked Popen."""
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from loadcap.core import Core, proc_started

LEADER = ["sh", "-c", "sleep 30 & sleep 0.5"]       # the leader exits after 0.5 s; a member stays in the group


def _wait_zombie(pid, timeout=25.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.Error:
            return False
        time.sleep(0.05)
    return False


def _kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX only")
def test_our_own_zombie_leader_with_members_left_may_be_sliced():
    p = subprocess.Popen(LEADER, start_new_session=True)
    try:
        born = proc_started(p.pid)
        assert _wait_zombie(p.pid)
        assert Core._throttle_signal("group", p.pid, born, signal.SIGSTOP) is True
        assert Core._throttle_signal("group", p.pid, born, signal.SIGCONT) is True
    finally:
        _kill_group(p.pid)
        p.wait()


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX only")
def test_someone_elses_zombie_leader_is_never_sliced():
    code = ("import subprocess, sys, time\n"
            "p = subprocess.Popen(%r, start_new_session=True)\n"
            "print(p.pid, flush=True)\n"
            "time.sleep(30)\n" % (LEADER,))
    mid = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    zpid = None
    try:
        zpid = int(mid.stdout.readline())
        born = proc_started(zpid)
        assert _wait_zombie(zpid)
        assert psutil.Process(zpid).ppid() == mid.pid
        assert Core._throttle_signal("group", zpid, born, signal.SIGSTOP) is False
    finally:
        if zpid:
            _kill_group(zpid)
        mid.kill()
        mid.wait()
