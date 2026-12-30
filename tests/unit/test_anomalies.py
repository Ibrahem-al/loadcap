"""Anomaly flags (core/anomalies.py): which running jobs are said to have saved no checkpoint."""
import pytest

from loadcap import core as core_pkg, process_id
from loadcap.core import Core
from loadcap.db import DB


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1.9e9}
    monkeypatch.setattr(core_pkg, "now", lambda: t["now"])
    return t


@pytest.fixture
def core(tmp_path, clock):
    c = Core(DB(str(tmp_path / "s.db")))
    c.sid = c.register_session({"name": "agent"})["session_id"]
    return c


def running(c, label, **fields):
    jid = c.create_job(dict({"session_id": c.sid, "backend": "mac", "label": label}, **fields))["job_id"]
    c.db.update("jobs", "id", jid, {"state": "running", "running_since": core_pkg.now()})
    return jid


def flags(c, clock, minutes):
    clock["now"] += minutes * 60
    c.periodic_checks()
    return [f["msg"] for f in c.db.q("SELECT msg FROM flags WHERE rule='checkpoint' AND resolved_at IS NULL")]


def test_an_ordinary_command_has_no_checkpoint_to_miss(core, clock):
    running(core, "cargo build", waiter=process_id.myself())
    assert flags(core, clock, 20) == []


@pytest.mark.parametrize("fields", [{}, {"waiter": process_id.myself(), "checkpoint_dir": "/tmp/ckpt"}])
def test_a_job_that_can_save_is_still_flagged(core, clock, fields):
    running(core, "train", **fields)
    assert flags(core, clock, 14) == []
    assert flags(core, clock, 6) == ["'train' has not saved a checkpoint for 20 min (limit 15)"]


def test_a_command_that_has_saved_once_is_flagged_later(core, clock):
    jid = running(core, "train", waiter=process_id.myself())
    core.db.update("jobs", "id", jid, {"last_checkpoint_at": core_pkg.now()})
    assert flags(core, clock, 20) == ["'train' has not saved a checkpoint for 20 min (limit 15)"]
