"""A long history and a long queue must not make every answer slow. Counted, not timed: a busy computer changes no result here."""
import time

import pytest

from loadcap import process_id, report
from loadcap.core import Core, snapshot
from loadcap.db import DB


@pytest.fixture
def core(tmp_path):
    return Core(DB(str(tmp_path / "s.db")))


def plans(core, work):
    """How sqlite carries out each question that work() asks."""
    out = []
    for db in (core.db, core.rdb):
        db.conn.set_trace_callback(lambda sql: out.append(sql))
    try:
        work()
    finally:
        for db in (core.db, core.rdb):
            db.conn.set_trace_callback(None)
    return {sql: [r[3] for r in core.db.conn.execute("EXPLAIN QUERY PLAN " + sql)] for sql in out if sql.lstrip().upper().startswith("SELECT")}


def whole(core, table, work):
    """The questions of work() that read every row of a table."""
    return [sql for sql, plan in plans(core, work).items() if any(step.replace("TABLE ", "") == "SCAN " + table for step in plan)]


def test_rows_come_as_before_whatever_is_in_them(tmp_path):
    db = DB(str(tmp_path / "r.db"))
    db.insert("jobs", {"id": "a", "resources": {"cpu_cores": 2}, "private": True, "exited": None})
    db.x("INSERT INTO jobs (id, resources, private) VALUES ('b', '{broken', 0)")
    a, b = db.q("SELECT * FROM jobs ORDER BY id")
    assert (a["resources"], a["private"], a["exited"], a["label"]) == ({"cpu_cores": 2}, True, None, None)
    assert (b["resources"], b["private"]) == ("{broken", False)
    assert db.one("SELECT id, private AS gpu FROM jobs WHERE id='a'") == {"id": "a", "gpu": True}
    assert db.one("SELECT * FROM jobs WHERE id='c'") is None and db.q("SELECT * FROM jobs WHERE id='c'") == []


def test_what_is_asked_all_the_time_does_not_read_the_whole_history(core):
    sid = core.register_session({"name": "s"})["session_id"]
    core.create_job({"session_id": sid, "backend": "mac", "label": "j"})
    assert not whole(core, "jobs", core.build_state)
    assert not whole(core, "sessions", core.build_state)
    assert not whole(core, "leases", core.build_state)
    assert not whole(core, "jobs", lambda: core.jobs_page("finished", limit=50))
    assert not whole(core, "outbox", lambda: core.heartbeat(sid, {"keepalive": True}))


def test_the_state_has_the_newest_ended_sessions_and_those_of_what_it_lists(core, monkeypatch):
    monkeypatch.setattr(snapshot, "MOST_ENDED", 2)
    ids = [core.register_session({"name": "s%d" % i})["session_id"] for i in range(6)]
    job = core.create_job({"session_id": ids[0], "backend": "mac", "label": "j"})["job_id"]
    core.db.update("jobs", "id", job, {"state": "finished", "ended_at": time.time()})
    core.db.x("DELETE FROM events")             # (they name their sessions, too)
    for i, sid in enumerate(ids[:5]):
        core.db.update("sessions", "id", sid, {"status": "ended", "ended_at": time.time() - 100 + i, "created_at": 1000.0 + i})
    assert [s["name"] for s in core.build_state()["sessions"]] == ["s0", "s3", "s4", "s5"], "oldest first; s0 has a listed job, s5 is open"
    everything = core.sessions_view()
    assert [s["name"] for s in everything] == ["s%d" % i for i in range(6)], "GET /sessions has them all"
    assert everything == core.build_state(all_jobs=True)["sessions"] and everything[0]["jobs"] == [job]
    core.db.update("sessions", "id", ids[0], {"ended_at": time.time() - 90000})
    assert ids[0] not in [s["id"] for s in core.build_state()["sessions"]], "a day later it is left out, as before"


def test_the_sessions_of_a_busy_day_are_asked_for_in_the_same_words(core, monkeypatch):
    """Python keeps the last 128 different questions ready, and one with hundreds of ids takes 80 KB."""
    monkeypatch.setattr(snapshot, "MOST_ENDED", 0)
    ids = [core.register_session({"name": "s%d" % i})["session_id"] for i in range(501)]
    core.db.x("UPDATE sessions SET status='ended', ended_at=?", (time.time(),))
    texts, q = set(), core.db.q
    monkeypatch.setattr(core.db, "q", lambda sql, args=(): texts.add(sql) or q(sql, args))
    for n in (1, 2, 499, 500, 501):
        assert sorted(s["id"] for s in core.recent_sessions(core.db, ids[:n])) == sorted(ids[:n])
    assert len(texts) == 2


def test_the_short_report_counts_what_the_long_one_does(core):
    sid, t = core.register_session({"name": "s"})["session_id"], time.time()
    for i, fields in enumerate((
            {"state": "finished", "end_reason": "done", "pid": 5, "started_at": t - 90, "ended_at": t - 50},        # waited 10 s
            {"state": "finished", "end_reason": "done", "pid": 5, "pid_started": t - 99, "ended_at": t - 50},       # an older row, at once
            {"state": "finished", "end_reason": "done", "run_s": 20.0, "ended_at": t - 60},                         # only its run time is known
            {"state": "finished", "end_reason": "cancelled", "ended_at": t - 40},                                   # never started
            {"state": "finished", "end_reason": "unknown", "pid": 5, "started_at": t - 95, "relaunches": 1},
            {"state": "running"}, {"state": "paused", "released": 1})):
        jid = core.create_job({"session_id": sid, "backend": "mac", "label": "j%d" % i})["job_id"]
        core.db.update("jobs", "id", jid, dict(fields, waiter_pid=1, created_at=t - 100, resume_cmd="make"))
    doc = report.build(core, 7)
    assert report.build(core, 7, short=True) == report.waits(doc["jobs"])
    assert report.build(core, 7, short=True)["waited"] == 3 and len(doc["jobs"]) == 7


def test_an_answer_about_a_long_queue_reads_each_job_about_once(core):
    core.mac = dict(core.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)
    me = process_id.myself()

    def ask(i, cpu):
        sid = core.register_session({"name": "s%d" % i})["session_id"]
        jid = core.create_job({"session_id": sid, "backend": "mac", "label": "npm test", "waiter": me, "claims": True, "cwd": "/w/%d" % (i % 3)})["job_id"]
        return core.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": cpu, "ram_gb": 1, "guessed": ["cpu_cores", "ram_gb"]})
    assert ask(0, 8)["status"] == "granted"
    assert {ask(i, 4)["status"] for i in range(1, 21)} == {"queued"}
    rows = lambda: core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') ORDER BY created_at")  # noqa: E731
    asked = []
    core.db.conn.set_trace_callback(asked.append)
    core.explain_waits(rows())
    core.db.conn.set_trace_callback(None)
    assert sum(sql.startswith("SELECT * FROM jobs WHERE id=") for sql in asked) == 21
    waits = [l for l in core.explain_waits(rows()) if l["status"] == "queued"]
    assert [l["position"] for l in waits] == list(range(1, 21)) and all(l["held_by"][0]["label"] == "npm test" for l in waits)
    core.db.update("jobs", "id", waits[0]["job_id"], {"label": "other"})
    assert core.job(waits[0]["job_id"])["label"] == "other", "nothing is kept once the answer is made"
