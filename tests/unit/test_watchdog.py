"""Slowing and pausing jobs: what the coordinator stops, it continues."""
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from loadcap.core import Core
from loadcap.core.procs import proc_started
from loadcap.db import DB


@pytest.mark.skipif(os.name == "nt", reason="process groups")
def test_a_command_that_leaves_its_group_with_the_stop_runs_on(tmp_path):
    """ninja gives every compiler a group of its own. Stopped at that moment, one was never continued, and the build hung."""
    core = Core(DB(str(tmp_path / "w.db")))
    code = """import os, time
if os.fork() == 0:
    while not os.path.exists("go"): time.sleep(0.01)
    os.setsid()
    open("left", "w").close()
time.sleep(60)"""
    job = subprocess.Popen([sys.executable, "-c", code], start_new_session=True, cwd=str(tmp_path))
    until = time.time() + 20

    def wait_for(what, words):
        while not what():
            assert time.time() < until, words
            time.sleep(0.01)
    try:
        wait_for(psutil.Process(job.pid).children, "the job starts its command")
        child = psutil.Process(job.pid).children()[0]
        signal_ = core._throttle_signal

        def stop(kind, pid, started, sig):          # it leaves right before the stop, which it takes along
            if sig == signal.SIGSTOP:
                (tmp_path / "go").touch()
                wait_for((tmp_path / "left").exists, "the command leaves the group")
                child.suspend()
            return signal_(kind, pid, started, sig)
        core._throttle_signal = stop
        core._wd_note = lambda *a: True             # (the watchdog is not what this is about)
        core.throttle_plan = (0.5, (("group", job.pid, proc_started(job.pid)),))
        sleeps = []

        def sleep(seconds):                         # (first with the group stopped, then with it running)
            if not sleeps:
                wait_for(lambda: child.status() == psutil.STATUS_STOPPED, "the command is stopped")
            sleeps.append(seconds)
        assert core.throttle_cycle(sleep) and len(sleeps) == 2
        wait_for(lambda: child.status() != psutil.STATUS_STOPPED, "it was never continued")
        assert not core._outside and not core._stopped_now
    finally:
        for p in psutil.Process(job.pid).children() + [job]:
            p.kill()
        job.wait()
