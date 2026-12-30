"""The guard and jobs that still wait for their lease: such a job (a queued `loadcap run`) is registered, but
its command has not started. It holds no memory, so stopping it frees none, and nothing can confirm a stop."""
import os
import subprocess
import sys

import pytest

from loadcap import system


def sample(avail, swap=0.0):
    return {"cpu_pct": 10.0, "cores": 4, "ram_total_gb": 16.0, "ram_available_gb": avail, "ram_used_pct": 50.0,
            "pressure": "normal", "swap_used_mb": swap, "swap_total_mb": 3072.0, "gpu_pct": None, "ts": 0.0}


@pytest.fixture
def core(tmp_path):
    import loadcap.core as core_mod
    from loadcap.db import DB
    c = core_mod.Core(DB(str(tmp_path / "guard.db")))
    c.update_settings({"ram_headroom_gb": 2.4})
    c.guard_tick(sample(14.0))
    return c


def _wrapped_job(c, label):
    """What `loadcap run` does before it starts the command: a session, a job, a lease."""
    sid = c.register_session({"name": label, "cwd": os.getcwd()})["session_id"]
    jid = c.create_job({"session_id": sid, "backend": "mac", "label": label, "resume_cmd": "true"})["job_id"]
    return jid, c.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 2, "ram_gb": 2})


def test_the_guard_asks_the_running_job_and_not_a_queued_one(core):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        running, lease = _wrapped_job(core, "running")
        assert lease["status"] == "granted"
        core.progress(running, {"pid": proc.pid, "self_pid": True, "self_pgid": True, "step": 0})
        _, second = _wrapped_job(core, "running too")
        queued, waiting = _wrapped_job(core, "queued")          # 4 of 4 cores are leased
        assert second["status"] == "granted" and waiting["status"] == "queued"
        for _ in range(4):
            core.guard_tick(sample(1.0))
        assert core.guard["status"] == "tripped"
        assert core.job(queued)["desired"] == "running" and not core.job(queued)["exit_after_save"]
    finally:
        proc.kill()
        proc.wait()


def test_swap_growth_does_not_block_a_queue_with_nothing_running(core):
    core.guard_tick(sample(1.0))
    core.guard_tick(sample(1.0))                                 # tripped: what asks now has to wait
    _, a = _wrapped_job(core, "a")
    _, b = _wrapped_job(core, "b")
    assert a["status"] == b["status"] == "queued"
    for _ in range(10):                                          # memory is free again; the swap that was used stays used
        core.guard_tick(sample(14.0, swap=120.0))
        core.schedule()
    assert core.guard["status"] != "tripped", core.guard
    got = {r["status"] for r in core.db.q("SELECT status FROM leases")}
    assert got == {"granted"}, got


@pytest.mark.parametrize("grows_when_short", [True, False])
def test_a_growing_page_file_alone_stops_nothing_on_windows(core, monkeypatch, grows_when_short):
    """Windows writes idle programs to the page file with plenty of RAM free."""
    monkeypatch.setattr(system, "SWAP_GROWS_WHEN_SHORT", grows_when_short)
    seen = set()
    for swap in (60.0, 500.0, 500.0, 900.0, 900.0):
        core.guard_tick(sample(14.0, swap=swap))
        seen.add(core.guard["status"])
    assert ("tripped" in seen) == grows_when_short, seen
    core.guard_tick(sample(1.0, swap=900.0))
    core.guard_tick(sample(1.0, swap=900.0))
    assert core.guard["status"] == "tripped"        # short of RAM: everywhere


def test_strict_is_refused_where_swap_is_always_in_use(core, monkeypatch):
    from loadcap.core.validate import ApiError
    monkeypatch.setitem(system.UNSUPPORTED, "strict", "not here")
    with pytest.raises(ApiError, match="not here"):
        core.update_settings({"guard_mode": "strict"})
    assert core.settings()["guard_mode"] == "growth"
