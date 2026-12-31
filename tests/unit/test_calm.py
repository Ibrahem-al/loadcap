"""`loadcap limits --start-below`: jobs wait while other programs keep the computer busy (core/calm.py). Clock and readings are made up."""
import json

import pytest

from loadcap import run_wait
from loadcap.core import ApiError, calm
from test_limits import limits  # noqa: F401 (a fixture)
from test_real_use import Machine, m  # noqa: F401 (a fixture)

assert Machine      # (16 cores; m.other: how many of them other programs want)


@pytest.fixture
def core(m):  # noqa: F811 (for the fixture `limits`)
    return m.core


def add(m, cpu=2, rate=2.0, priority=None):  # noqa: F811
    if priority:
        m.core.sid = m.core.register_session({"name": "p%d" % priority, "priority": priority})["session_id"]
    return m.add(cpu, rate)


def reason(m, jid):  # noqa: F811
    return m.lease(jid)["reason"]


def busy(m, cores=14.0, below=70):  # noqa: F811
    m.core.update_settings({"start_below_pct": below})
    m.other = cores
    m.run(40)


def test_off_by_default(m):  # noqa: F811
    assert m.core.settings()["start_below_pct"] == 0
    m.other = 16.0
    m.run(40)
    assert m.granted(add(m))


def test_it_waits_says_why_and_starts_when_the_others_are_done(m):  # noqa: F811
    busy(m)
    a, b = add(m), add(m)
    assert reason(m, a) == reason(m, b) == (
        "waiting for a less busy computer: other programs use 88% of the CPU, your limit is 70%; if it stays so, one job starts every 5 min")
    m.run(60)
    assert not m.granted(a) and not m.granted(b)
    m.other = 2.0
    m.run(30)
    assert m.granted(a) and m.granted(b)


def test_a_short_burst_holds_nobody_up(m):  # noqa: F811
    busy(m, 1.0)
    m.other = 16.0
    m.run(10)
    assert m.granted(add(m))


def test_loadcaps_own_jobs_are_no_reason_to_wait(m):  # noqa: F811
    busy(m, 1.0, below=20)
    add(m, 2, 15.0)
    m.run(60)
    assert m.core.mac["cpu_pct"] > 95
    assert m.granted(add(m))


def test_a_load_that_stays_lets_one_job_start_every_five_minutes(m):  # noqa: F811
    busy(m)
    jobs = [add(m) for _ in range(4)]
    m.run(calm.CALM_WAIT_S - 10)
    assert [m.granted(j) for j in jobs] == [False] * 4
    m.run(20)
    assert [m.granted(j) for j in jobs] == [True, False, False, False]         # (all have waited long enough by now)
    m.run(calm.CALM_WAIT_S - 30)
    assert not m.granted(jobs[1])
    m.run(30)
    assert [m.granted(j) for j in jobs] == [True, True, False, False]


def test_the_next_one_starts_when_the_one_before_has_ended(m):  # noqa: F811
    busy(m)
    a, b = add(m), add(m)
    m.run(calm.CALM_WAIT_S + 10)
    assert m.granted(a) and not m.granted(b)
    end(m, a)
    assert m.granted(b)


def test_a_job_that_takes_cores_from_the_others_opens_no_door(m):  # noqa: F811
    """They want all 16 cores and get 8 once a job wants 16 too: 50%, under the limit, on a computer that is as full as before."""
    busy(m, 16.0)
    a = add(m, 8, 16.0)
    b = add(m)
    m.run(calm.CALM_WAIT_S + 60)
    assert m.granted(a) and m.core.cpu_cap["others_pct"] == pytest.approx(50, abs=3)
    assert not m.granted(b) and "all cores are in use, 50% by other programs" in reason(m, b)


@pytest.mark.parametrize("seconds", [2, 4, 6])
def test_jobs_too_short_to_be_measured_still_start_one_at_a_time(m, seconds):  # noqa: F811
    busy(m)
    jobs = [add(m) for _ in range(40)]
    m.run(calm.CALM_WAIT_S - 10)
    done = 0
    for _ in range(20):
        m.run(seconds)
        running = [j for j in jobs if j in m.core.groups]
        assert len(running) <= 1
        for j in running:
            end(m, j)
            done += 1
    assert done > 10


def end(m, jid):  # noqa: F811
    m.core.groups.pop(jid)
    m.core.release_lease(m.lease(jid)["id"])
    m.settle()


def test_a_younger_one_in_front_doesnt_make_it_longer(m):  # noqa: F811
    """An urgent job is first in the queue and waits its own five minutes: the old job behind it doesn't wait for that."""
    busy(m)
    old = add(m, priority=2)
    m.run(200)
    urgent = add(m, priority=1)
    m.run(110)
    assert m.core.queue()[0]["job_id"] == urgent and m.granted(old)


def test_it_holds_nobody_up_while_the_load_isnt_known(m):  # noqa: F811
    busy(m)
    m.core._others_known = None
    assert m.granted(add(m))


def test_a_clock_that_is_set_back_doesnt_make_it_longer(m):  # noqa: F811
    busy(m)
    a = add(m)
    m.clock["now"] -= 3600
    m.core.schedule()
    assert m.granted(a)


def test_the_dry_run_says_it_too(m):  # noqa: F811
    busy(m)
    assert m.core.check_lease({"cpu_cores": 1, "ram_gb": 1})["reason"].startswith(run_wait.BUSY)
    ahead = m.core.wait_ahead({"cpu_cores": 1, "ram_gb": 1, "guessed": "1"})
    assert ahead["waits"] and ahead["reason"].startswith(run_wait.BUSY) and ahead["holder"] is None


def test_the_lines_of_the_run_and_the_report(m):  # noqa: F811
    busy(m)
    other = add(m)
    m.run(calm.CALM_WAIT_S + 10)
    a = add(m)
    assert m.granted(other)
    row = next(l for l in json.loads(m.core.leases_answer(json.dumps)) if l["job_id"] == a)
    assert "held_by" not in row and "free" not in row           # (no job of ours is the reason)
    assert run_wait.describe(row, m.clock["now"]) == "loadcap run: queued, number 1 in the queue (%s)" % reason(m, a)
    assert run_wait.what_for(reason(m, a)) == "a less busy computer"


def test_it_is_never_published(m):  # noqa: F811
    busy(m)
    add(m)
    assert "less busy" not in str(m.core.public_snapshot())


def test_the_command(m, limits):  # noqa: F811
    row = next(line for line in limits("--all").splitlines() if "New jobs start below" in line)
    assert "off" in row and "not set" in row
    m.other = 14.0
    m.run(40)
    out = limits("--start-below", "70")
    assert "New jobs start below: 70% now in force (set by you), was off" in out and "Undo: loadcap limits --start-below off" in out
    a = add(m)
    row = next(r for r in json.loads(limits("--json"))["limits"] if r["key"] == "start_below_pct")
    assert (row["limit"], row["unit"], row["used"], row["used_words"]) == (70, "%", 88, None)
    out = limits("reset")
    assert m.granted(a) and "Undo: loadcap limits --start-below 70" in out and m.core.settings()["start_below_pct"] == 0


@pytest.mark.parametrize("bad", [5, 96, "70", True])
def test_wrong_values(core, bad):
    with pytest.raises(ApiError):
        core.update_settings({"start_below_pct": bad})
