"""The card "Today" of the dashboard and what it says before the first job (web/src/today.js): the same numbers as `loadcap report`
and as the end of `loadcap init`, on the state of a real core."""
import json

import pytest

from loadcap import first_day, job_words, report, usual_sizes
from loadcap.core import Core, snapshot
from loadcap.db import DB

import test_limits
from test_dashboard_limits import js, pytestmark  # noqa: F401  (skipped without node)

core, there = test_limits.core, test_limits.there


def today(st, since):
    return js("L.todayOf($0, $1)", st, since, module="today.js")


@pytest.fixture
def day(tmp_path):
    """(core, midnight, add): add(minutes after midnight, seconds in the queue, seconds it ran, ...) puts a finished job there."""
    c = Core(DB(str(tmp_path / "t.db")))
    sid = c.register_session({"name": "s"})["session_id"]
    midnight = c.job(c.create_job({"session_id": sid, "backend": "mac", "label": "x"})["job_id"])["created_at"] - 40000

    def add(minute, waited, ran, end="done", label="npm test", **more):
        jid = c.create_job({"session_id": sid, "backend": "mac", "label": label, "resume_cmd": label})["job_id"]
        asked = midnight + 60 * minute
        c.db.update("jobs", "id", jid, dict({
            "waiter_pid": 1, "created_at": asked, "started_at": None if ran is None else asked + waited, "run_s": ran, "state": "finished",
            "end_reason": end, "ended_at": asked + waited + (ran or 0)}, **more))
        return jid
    return c, midnight, add


def test_it_counts_the_jobs_that_the_report_counts(day):
    c, midnight, add = day
    add(-5, 500, 60)                                        # yesterday
    add(1, 0.4, 30), add(2, 2.9, 30)                        # started at once
    add(3, 240, 60), add(4, 61, 12, "failed")
    add(5, 20, None, "cancelled")                           # gave up in the queue
    add(6, 0, 5, "failed")
    add(7, 30, None, state="running", end_reason=None, ended_at=None)       # still waits
    st = c.build_state()
    got = today(st, midnight)
    said = report.waits([j for j in st["jobs"] if j["waiter_pid"] and j["created_at"] > midnight])
    assert {k: got[k] for k in ("jobs", "waited", "still")} == {k: said[k] for k in ("jobs", "waited", "still")} == {"jobs": 7, "waited": 3, "still": 1}
    assert got["wait_s"] == pytest.approx(said["wait_s"], abs=0.1) and got["longest_s"] == pytest.approx(240, abs=0.1)
    assert (got["ran"], got["failed"], got["whole"]) == (5, 2, True)


def test_jobs_of_doctor_and_of_other_programs_are_not_counted(day):
    c, midnight, add = day
    for label in job_words.TEST_LABELS:
        add(1, 0, 3, label=label)
    add(2, 0, 3, waiter_pid=None)
    st = c.build_state()
    assert today(st, midnight)["jobs"] == 0 and js("L.lastOf($0, 5)", st, module="today.js") == []
    assert [js("L.ofDoctor($0)", {"label": x}, module="today.js") for x in job_words.TEST_LABELS + ("npm test",)] == [True, True, False]


def test_it_says_when_the_state_leaves_out_jobs_of_today(day, monkeypatch):
    c, midnight, add = day
    add(-10, 0, 5)
    ids = [add(i, 0, 5) for i in range(1, 7)]
    monkeypatch.setattr(snapshot, "MOST_FINISHED", 4)
    st = c.build_state()
    assert st["jobs_left_out"] and not today(st, midnight)["whole"]
    assert [j["id"] for j in js("L.lastOf($0, 3)", st, module="today.js")] == ids[:-4:-1]
    monkeypatch.setattr(snapshot, "MOST_FINISHED", 7)       # (only one of yesterday is missing now)
    add(-20, 0, 5)
    assert c.build_state()["jobs_left_out"] and today(c.build_state(), midnight)["whole"]


def test_midnight_is_that_of_this_computer():
    got = js("[L.midnight($0), new Date(L.midnight($0) * 1000).toString().slice(16, 24), $0 / 1000 - L.midnight($0)]", 1798739153499, module="today.js")
    assert got[1] == "00:00:00" and 0 <= got[2] < 90000


@pytest.mark.parametrize("settings", [{}, {"max_cpu_cores": 6}, {"max_ram_gb": 13}, {"max_mac_jobs": 2}, {"max_cpu_cores": 3}, {"ram_headroom_gb": 50}])
def test_as_many_builds_fit_as_loadcap_init_says(core, settings):
    core.update_settings(settings)
    st = dict(core.build_state(), free=core.free_view())
    n, cores, ram = first_day._fit(st)
    assert js("L.buildsThatFit($0)", st, module="today.js") == {"n": n, "cores": cores, "ram": ram}
    size = js("L.BUILD", module="today.js")
    assert (size["cpu_cores"], size["ram_gb"]) == tuple(usual_sizes.COMMAND_DEFAULTS[tuple(size["command"].split())]) and size["command"] == first_day.BUILD


def test_it_reads_a_state_of_another_version():
    assert json.dumps(today({"jobs": [None, {}, {"backend": "mac", "waiter_pid": 1, "created_at": 5}]}, 1))
    assert js("L.buildsThatFit($0)", {}, module="today.js") is None
