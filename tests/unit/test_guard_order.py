"""Whom the guard asks to stop first.
All samples and footprints are made up: no test here uses memory."""
import types

import pytest

from loadcap import core as core_pkg
from loadcap.core import Core, over_use, scheduler
from loadcap.db import DB
from test_guard_queued import sample as small_sample

GB = 1073741824


def sample(avail=30.0, swap=0.0, total=64.0):
    return dict(small_sample(avail, swap), ram_total_gb=total, cores=64)


class Jobs(object):
    """Running jobs with made-up memory, each started 10 s after the one before."""

    def __init__(self, core, monkeypatch):
        self.core, self.used = core, {}         # job id -> GB per process, or None: it can't be measured
        self.clock = 1.9e9
        monkeypatch.setattr(core_pkg, "now", lambda: self.clock)
        pids = {}
        monkeypatch.setattr(core, "_alive", lambda j: None if j["id"] not in self.used else True)

        def group_members(jid):
            if self.used[jid] is None:
                raise OSError("not allowed")
            return [pids.setdefault((jid, n), 900000 + len(pids)) for n in range(len(self.used[jid]))]
        monkeypatch.setattr(core_pkg, "group_members", group_members)
        monkeypatch.setattr(core, "_group_state", lambda jid: "alive" if jid in self.used else None)
        monkeypatch.setattr(scheduler.psutil, "Process", lambda pid: types.SimpleNamespace(pid=pid))
        monkeypatch.setattr(core_pkg, "proc_footprint", lambda pid: next(
            int(self.used[jid][n] * GB) for (jid, n), p in pids.items() if p == pid))

    def add(self, label, asked, *used, prio=2, lease=True, **kw):
        c = self.core
        self.clock += 10
        sid = c.register_session({"name": label, "priority": prio})["session_id"]
        jid = c.create_job(dict({"session_id": sid, "backend": "mac", "label": label, "resume_cmd": "true"}, **kw))["job_id"]
        if lease:
            c.db.insert("leases", {"id": "l_" + jid, "session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 1, "ram_gb": asked,
                                   "status": "granted", "granted_at": self.clock, "created_at": self.clock})
        c.db.update("jobs", "id", jid, {"state": "running", "reported": 1, "created_at": self.clock})
        if used:
            self.used[jid] = None if used == (None,) else list(used)
            c.groups[jid] = {"pgid": jid, "started": 0, "child": None, "adopted": True}
        return jid

    def tick(self, avail=1.0, n=1, seconds=10):
        for _ in range(n):
            self.clock += seconds
            self.core.guard_tick(sample(avail))

    def asked(self):
        rows = self.core.db.q("SELECT msg, job_id FROM events WHERE msg LIKE 'Guard asked%' ORDER BY id")
        return [self.core.job(r["job_id"])["label"] for r in rows]

    def end(self, label):
        """The job has stopped, as the guard asked it to."""
        jid = self.core.db.one("SELECT id FROM jobs WHERE label=?", (label,))["id"]
        self.used.pop(jid, None)
        self.core.groups.pop(jid, None)
        self.core.report_state(jid, {"state": "finished", "exited": True, "end_reason": "failed"})

    def order(self):
        """The guard asks one after another, and nothing ever frees enough."""
        while True:
            n = len(self.asked())
            self.tick(n=3)
            if len(self.asked()) == n:
                return self.asked()
            self.end(self.asked()[-1])


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    c = Core(DB(str(tmp_path / "g.db")))
    c.update_settings({"ram_headroom_gb": 8})
    c.guard_tick(sample())
    return Jobs(c, monkeypatch)


def why(jobs):
    """What the guard's last event says after its brackets."""
    return jobs.core.db.one("SELECT msg FROM events WHERE msg LIKE 'Guard asked%' ORDER BY id DESC LIMIT 1")["msg"].partition("headroom): ")[2]


def test_the_job_that_is_the_reason_goes_before_newer_small_ones(jobs):
    """4 GB asked for, 65 GB used, and small test runs that are newer: only the big one is asked."""
    jobs.add("train", 4, 65.0)
    for n in range(4):
        jobs.add("tests %d" % n, 2, 0.5)
    jobs.tick(n=5)
    assert jobs.asked() == ["train"]
    assert why(jobs) == "it asked for 4 GB, uses 65 GB"
    assert "65 GB" not in str(jobs.core.public_snapshot())          # (what a job uses stays on the machine)


def test_two_offenders_the_biggest_excess_first_whatever_the_priority(jobs):
    jobs.add("much over", 4, 30.0, prio=1)
    jobs.add("fair", 25, 20.0, prio=3)
    jobs.add("over", 2, 12.0, prio=3)
    assert jobs.order() == ["much over", "over", "fair"]


@pytest.mark.parametrize("asked, used", [(20, 24.0), (2, 4.5)])
def test_a_little_more_than_asked_for_is_no_reason(jobs, asked, used):
    """Less than half as much again, or less than a sixteenth of the machine's memory: today's order."""
    jobs.add("a little over", asked, used, prio=1)
    jobs.add("low", 10, 9.0, prio=3)
    assert jobs.order() == ["low", "a little over"]
    assert not why(jobs)


def test_what_counts_as_much_goes_by_the_machine():
    assert [over_use.much_gb(t) for t in (None, 8, 16, 64, 128)] == [1, 1, 1, 4, 8]


def test_a_peak_that_is_over_is_no_reason(jobs):
    """Readings are kept for 5 s for the queue. The guard measures again before it asks anybody."""
    a = jobs.add("had a peak", 2, 16.0, prio=1)
    b = jobs.add("low", 4, 2.0, prio=3)
    assert jobs.core._job_rss_gb(jobs.core.job(a)) == 16
    jobs.used.update({a: [0.1], b: [12.0]})
    jobs.tick(n=2, seconds=2)
    assert jobs.asked() == ["low"] and why(jobs) == "it asked for 4 GB, uses 12 GB"


def test_two_leases_of_one_job_count_together(jobs):
    a = jobs.add("two leases", 2, 9.0)
    jobs.core.db.insert("leases", {"id": "l_2", "session_id": jobs.core.job(a)["session_id"], "job_id": a, "backend": "mac", "cpu_cores": 1,
                                   "ram_gb": 10, "status": "granted", "created_at": jobs.clock})
    assert jobs.core._asked_gb(jobs.core.job(a)) == 12 and jobs.core._over_asked(jobs.core.job(a)) is None


def test_nothing_measurable_lowest_priority_then_newest(jobs):
    jobs.add("old", 4, None)
    jobs.add("important", 4, None, prio=1)
    jobs.add("no process", 4)
    jobs.add("new", 4, None)
    jobs.add("low", 4, None, prio=3)
    assert jobs.order() == ["low", "new", "no process", "old", "important"]


def test_a_job_that_cannot_be_measured_keeps_its_place(jobs):
    jobs.add("fair", 30, 28.0)
    jobs.add("no process", 4)
    jobs.add("small", 2, 0.5)
    jobs.add("over", 4, 20.0, prio=1)
    assert jobs.order() == ["over", "small", "no process", "fair"]


def test_a_job_without_a_lease_asked_for_nothing(jobs):
    jobs.add("fair", 30, 28.0)
    a = jobs.add("no lease", 0, 9.0, lease=False)
    jobs.tick(n=2)
    assert jobs.asked() == ["no lease"] and why(jobs) == "it asked for nothing, uses 9 GB"
    # ...unless its session holds one that names no job
    sid = jobs.core.job(a)["session_id"]
    jobs.core.db.insert("leases", {"id": "l_x", "session_id": sid, "backend": "mac", "cpu_cores": 1, "ram_gb": 10, "status": "granted",
                                   "created_at": jobs.clock})
    assert jobs.core._over_asked(jobs.core.job(a)) is None


def test_a_frozen_job_that_nothing_could_start_again_is_not_asked(jobs):
    a = jobs.add("frozen", 4, 40.0, resume_cmd=None)
    jobs.core._frozen[a] = {}
    jobs.add("small", 2, 0.5)
    jobs.tick(n=4)
    assert jobs.asked() == ["small"]                # (a flag asks the user to decide about the other)
    assert [f["rule"] for f in jobs.core.db.q("SELECT rule FROM flags")] == ["frozen_no_resume"]
    jobs.core._frozen.clear()


@pytest.mark.parametrize("platform, first", [("darwin", "low"), ("linux", "workers")])
def test_on_macos_one_process_alone_has_to_be_far_over(jobs, monkeypatch, platform, first):
    """Nine workers that may share their 6 GB: the footprint shows 54 GB, and nobody can tell without looking closer."""
    monkeypatch.setattr(over_use.sys, "platform", platform)
    jobs.add("workers", 8, *[6.0] * 9)
    jobs.add("low", 10, 9.0, prio=3)
    jobs.tick(n=2)
    assert jobs.asked() == [first]


@pytest.mark.parametrize("broken", ["_job_rss_gb", "_asked_gb"])
def test_when_measuring_fails_priority_and_age_decide(jobs, monkeypatch, broken):
    jobs.add("over", 4, 65.0)
    jobs.add("new", 2, 0.5)
    jobs.add("important", 2, 0.5, prio=1)
    monkeypatch.setattr(jobs.core, broken, lambda *_a: 1 / 0)
    assert jobs.order() == ["new", "over", "important"]
