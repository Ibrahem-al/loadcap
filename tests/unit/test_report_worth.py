"""`loadcap report`: were the waits worth it? From made-up histories on a computer with 18 cores and 64 GB."""
import json
import time

import pytest

from loadcap import cli, report, report_worth
from loadcap.core import now
from test_report import core, job, learned, made, printed  # noqa: F401

CPU = {"waited_for": "CPU cores"}


def kinds(c):
    worth = made(c)["worth"]
    return {k: worth[k]["jobs"] for k in report_worth.KINDS if worth[k]["jobs"]}


def pair(c, a, b, wait=50.0, **more):
    """`make a` runs for 60 s, `make b` asks 10 s later and waits. a, b: [[GB, cores], ...] of their measured runs, or None"""
    for cmd, runs in (("make a", a), ("make b", b)):
        if runs:
            learned(c, cmd, runs)
    job(c, "make a", ago=3600)
    job(c, "make b", ago=3590, wait=wait, **dict(CPU, **more))


@pytest.mark.parametrize("a, b, kind, words", [
    ([[2, 10]], [[2, 12]], "needed", "up to 22 cores of 18"),
    ([[40, 2]], [[30, 2]], "needed", "up to 70 GB of memory of 64"),
    ([[40, 10]], [[30, 12]], "needed", "up to 22 cores of 18 and 70 GB of memory of 64"),
    ([[1, 2]], [[1, 2]], "in_the_way", "for nothing: all would have fitted at once"),
    ([[1, 2]], None, "unknown", "not known"),
    (None, None, "unknown", "not known"),
    ([[1, 2], [1, 10]], [[1, 2], [1, 12]], "unknown", "not known"),       # (with the least it fits, with the most it doesn't)
    ([[30, 2]], [[30, 2]], "unknown", "not known"),                       # (it fits, but not next to the headroom)
])
def test_what_a_wait_was_worth(core, a, b, kind, words):  # noqa: F811
    pair(core, a, b)
    assert kinds(core) == {kind: 1}
    text = printed(made(core))
    assert "\n  1 of 2 jobs waited, 50s altogether, the longest 50s:\n  - 1 (50s): " in text and words in text
    assert "Nobody measured whether the queue made anything faster." in text and "saved" not in text


def test_only_what_would_have_run_at_the_same_time_counts(core):  # noqa: F811
    """Without the queue, `make a` would have been over before `make b` was asked for: it began late itself."""
    learned(core, "make a", [[1, 12]])
    learned(core, "make b", [[1, 12]])
    job(core, "make a", ago=3600, wait=100, ran=20, waited_for="the slot simulator")
    job(core, "make b", ago=3550, wait=70, ran=20, **CPU)
    assert kinds(core) == {"other": 1, "unknown": 1}


def test_a_run_with_a_pause_in_it_proves_nothing(core):  # noqa: F811
    pair(core, [[1, 12]], [[1, 12]])
    core.db.x("UPDATE jobs SET running_since=pid_started+40 WHERE label='make a'")
    assert kinds(core) == {"unknown": 1}


def test_a_failed_run_shows_only_the_least_and_a_daemon_nothing(core):  # noqa: F811
    learned(core, "make a", [], low=[1, 2, 8])
    learned(core, "docker build .", [[0.1, 0.1]])
    pair(core, None, [[1, 2]])
    assert kinds(core) == {"unknown": 1}
    job(core, "docker build .", ago=1000)
    job(core, "make b", ago=990, wait=40, **CPU)
    assert kinds(core) == {"unknown": 2}


def test_a_job_that_gave_up_counts(core):  # noqa: F811
    pair(core, [[1, 12]], [[1, 12]], ran=None, end="cancelled")
    assert kinds(core) == {"unknown": 1}        # (nobody knows how long it would have run)
    core.db.x("DELETE FROM jobs")
    job(core, "make a", ago=3600)
    learned(core, "make c", [[1, 20]])
    job(core, "make c", ago=3595)
    job(core, "make b", ago=3590, ran=None, wait=30, end="cancelled", **CPU)
    assert kinds(core) == {"needed": 1}


@pytest.mark.parametrize("reason, words", [
    ("the slot secret-project", "a slot"), ("'secret', which was paused", "a paused job"), ("your limit from 9 to 17", "a limit of yours"),
    ("a running job to end, at your limit of jobs at once", "a limit of yours"), ("the memory guard, which was active", "the memory guard"),
    ("disk space", "disk space"), ("secret words", "something else")])
def test_a_wait_for_something_else_says_so_without_names(core, reason, words):  # noqa: F811
    pair(core, [[1, 2]], [[1, 2]], waited_for=reason)
    r = made(core)
    assert kinds(core) == {"other": 1} and "  - 1 (50s): not for room, but for %s" % words in report.lines(r)
    assert "secret" not in "\n".join(report.share_lines(r))


def test_an_older_coordinator_or_row_says_too_little(core):  # noqa: F811
    pair(core, [[1, 2]], [[1, 2]], waited_for=None)
    assert kinds(core) == {"unknown": 1}
    doc = json.loads(json.dumps(report.build(core, 7)))
    del doc["machine"]
    for j in doc["jobs"]:
        del j["running_since"], j["started_at"]
    r = report.summary(doc)
    assert r["worth"]["unknown"]["jobs"] == 1 and report.share_lines(r)[0] == "loadcap, a queue for builds and tests: the last 7 days, 2 jobs"


def test_what_is_shown_to_others_names_nothing(core, monkeypatch, capsys):  # noqa: F811
    pair(core, [[2, 10]], [[2, 12]], label="secret label")
    job(core, "secret.sh", ago=100, end="failed", reason="ended at its memory limit of 8 GB (--max-ram)")
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, timeout=10: report.build(core, int(path.split("=")[1])))
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--share"])
    assert e.value.code == 0
    assert capsys.readouterr().out.splitlines() == [
        "loadcap, a queue for builds and tests: the last 7 days on a computer with 18 cores and 64 GB, 3 jobs",
        "  1 of 3 jobs waited, 50s altogether, the longest 50s:",
        "  - 1 (50s): without the wait, the jobs would have wanted more at once than this computer has: up to 22 cores of 18",
        "  Nobody measured whether the queue made anything faster.", "  1 ended at their memory limit"]
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--share", "--json"])
    assert e.value.code == 2


def test_a_very_busy_week_is_judged_quickly():
    t, at = now(), time.perf_counter()
    jobs = [({"created_at": t - 600000 + n * 17, "running_since": None, "started_at": t - 600000 + n * 17 + 300, "run_s": 40.0,
              "ended_at": t - 600000 + n * 17 + 340, "waited_for": "CPU cores"}, 300.0, {"full": [[1, 4]]}, None) for n in range(35000)]
    r = report_worth.judge(jobs, t, {"cpu_cores": 10, "ram_gb": 32}, {"cpu_cores": 10, "ram_gb": 27}, 3.0)
    assert r["needed"]["jobs"] == 35000 and time.perf_counter() - at < 10


def test_a_wait_for_memory_is_never_called_useless(core):  # noqa: F811
    """It is judged by what is free, and nobody kept what other programs held then. Nor is that of a job behind such a one."""
    pair(core, [[1, 2]], [[1, 2]], waited_for="memory")
    assert kinds(core) == {"unknown": 1}
    learned(core, "make c", [[1, 2]])
    job(core, "make c", ago=3580, wait=40, waited_for="the jobs ahead of it")
    assert kinds(core) == {"unknown": 2} and "for nothing" not in printed(made(core))
    pair(core, [[40, 2]], [[30, 2]], waited_for="memory")
    assert kinds(core)["needed"]


@pytest.mark.parametrize("released, kind", [(3560, "unknown"), (None, "unknown"), (3595, "in_the_way")])
def test_what_else_had_a_lease_counts(core, released, kind):  # noqa: F811
    """A training client, for example: the report doesn't list it, and nobody knows what it used."""
    pair(core, [[1, 2]], [[1, 2]])
    core.db.insert("leases", {"id": "l_x", "backend": "mac", "cpu_cores": 16, "ram_gb": 8, "status": "released" if released else "granted",
                              "created_at": now() - 9 * 86400, "granted_at": now() - 9 * 86400, "released_at": released and now() - released})
    assert kinds(core) == {kind: 1}


@pytest.mark.parametrize("runs, low", [([[1, 2], [50, None]], None), ([[1, 2]], [50, 0, 8])])
def test_a_run_whose_cores_are_not_known_leaves_it_open(core, runs, low):  # noqa: F811
    learned(core, "make a", runs, low=low)
    pair(core, None, [[1, 2]])
    assert kinds(core) == {"unknown": 1}


def test_a_job_that_still_waits_is_not_no_difference(core):  # noqa: F811
    job(core)
    job(core, ran=None, state="running", end=None, exited=0, ended_at=None)
    text = printed(made(core))
    assert "  Not known yet: the only job that started didn't have to wait, but 1 still waits." in text and "no difference" not in text
