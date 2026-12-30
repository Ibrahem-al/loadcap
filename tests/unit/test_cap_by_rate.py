"""The CPU cap on Windows (core/fans.py, _cap_by_rate) with a pretended Windows, so it runs everywhere."""
import pytest

from loadcap import system
from loadcap.core import Core
from loadcap.db import DB


@pytest.fixture
def cap(tmp_path, monkeypatch):
    core = Core(DB(str(tmp_path / "cap.db")))
    core.mac = dict(core.mac, cores=1, cpu_pct=0.0)
    c = type("Cap", (), {})()
    c.core, c.cpu, c.machine, c.limits, c.calls, c.refuse, c.gone = core, {101: 0.0, 102: 0.0}, 0.0, {}, [], False, set()

    def limit(g, pct):
        c.calls.append((g, pct))
        if c.refuse and g not in c.gone:
            raise OSError(5, "Access is denied")
        c.limits[g] = pct
    monkeypatch.setattr(core, "active_jobs", lambda cloud=False: [{"id": g} for g in c.cpu])
    monkeypatch.setattr(core, "_throttle_ok", lambda j: True)
    monkeypatch.setattr(core, "_authority", lambda j: ("group", j["id"], 1.0))
    monkeypatch.setattr(core, "_watchdog_sync", lambda: True)
    monkeypatch.setattr(system, "cpu_seconds", lambda g: c.cpu.get(g), raising=False)
    monkeypatch.setattr(system, "machine_cpu_seconds", lambda: c.machine, raising=False)
    monkeypatch.setattr(system, "limit_cpu", limit)

    def second(t, pct, each):
        for g in c.cpu:
            c.cpu[g] += each
        c.machine += each * len(c.cpu)
        core._cap_by_rate(t, pct)
    c.second = second
    return c


def test_a_cap_that_is_lowered_a_little_is_lowered_for_every_job(cap):
    cap.second(1000, 50, 0)
    assert cap.limits == {101: 25, 102: 25}
    cap.second(1001, 49, 0.25)
    assert cap.limits == {101: 24.5, 102: 24.5}
    cap.second(1002, 49.4, 0.245)       # (up by less than half a percent each: not worth it)
    assert cap.limits == {101: 24.5, 102: 24.5}


def test_a_limit_that_cannot_be_lifted_is_tried_again_and_shown(cap):
    cap.second(1000, 50, 0)
    cap.refuse, cap.calls[:] = True, []
    for t in (1001, 1002):
        cap.second(t, 0, 0.1)
        assert cap.core.cpu_cap["active"] and "not lifted" in cap.core.cpu_cap["action"] and "Access is denied" in cap.core.cpu_cap["action"]
    assert cap.calls == [(101, None), (102, None)] * 2 and set(cap.core._rates) == {101, 102}
    cap.gone.add(101)                                   # this job has ended meanwhile
    cap.second(1003, 0, 0.1)
    assert set(cap.core._rates) == {102}
    cap.second(1004, 40, 0.1)                           # on again before it worked: both are held as usual
    assert set(cap.core._rates) == {101, 102}
    cap.refuse = False
    cap.second(1005, 40, 0.1)
    assert sum(cap.limits.values()) <= 40.01 and "not lifted" not in cap.core.cpu_cap["action"]
    cap.second(1006, 0, 0.1)
    assert cap.limits == {101: None, 102: None} and not cap.core._rates
    assert (cap.core.cpu_cap["active"], cap.core.cpu_cap["action"]) == (False, "")
