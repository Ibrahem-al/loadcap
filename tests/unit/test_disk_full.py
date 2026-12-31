"""The disk with the loadcap home fills up while loadcap runs. """
import shutil
import sqlite3
import sys
import types

import pytest

from loadcap import cli, db as db_mod, doctor, process_id, service, system
from loadcap.core import Core, guard
from loadcap.db import DB
from test_guard_order import sample


class Full(object):
    """A connection to a file on a full disk: it can only be read."""

    def __init__(self, conn):
        self.real = conn

    def execute(self, sql, args=()):
        if sql.startswith(("INSERT", "UPDATE", "DELETE")):
            raise sqlite3.OperationalError(db_mod.FULL)
        return self.real.execute(sql, args)

    def __getattr__(self, name):
        return getattr(self.real, name)


@pytest.fixture
def full(tmp_path, monkeypatch):
    """A Core whose disk becomes full with fill(); make_room() ends that."""
    core = Core(DB(str(tmp_path / "f.db")))
    core.update_settings({"ram_headroom_gb": 8})
    core.guard_tick(sample())
    space = types.SimpleNamespace(free=0)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: space)

    def fill():
        core.db.conn = Full(core.db.conn)

    def make_room():
        core.db._file = core.db._file.real
        space.free = 1 << 40
    core.fill, core.make_room = fill, make_room
    return core


@pytest.fixture
def job(full):
    """A running job with a real process."""
    p = system.start([sys.executable, "-c", "import time; time.sleep(300)"])
    sid = full.register_session({"name": "s"})["session_id"]
    jid = full.create_job({"session_id": sid, "label": "hog", "backend": "mac"})["job_id"]
    full.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
    yield types.SimpleNamespace(id=jid, proc=p)
    p.kill()
    p.wait()


def test_these_are_the_words_of_sqlite(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "w.db"))
    conn.execute("CREATE TABLE t (a)")
    conn.execute("PRAGMA max_page_count=1")         # (it takes the size that the file has)
    with pytest.raises(sqlite3.OperationalError) as e:
        conn.execute("INSERT INTO t VALUES (?)", ("x" * 100000,))
    assert str(e.value) == db_mod.FULL


def test_the_guard_still_ends_a_job(full, job, monkeypatch):
    monkeypatch.setattr(guard, "GUARD_GRACE_S", 0)
    full.fill()
    for _ in range(10):
        try:
            full.guard_tick(sample(0.3))
        except sqlite3.OperationalError:        # (what was being written when the disk became full: app.loop_fast goes on)
            pass
        if any(r["stage"] != "asked" for r in full._stops.values()):
            break
    job.proc.wait(20)


def test_stop_and_the_queue_go_on(full, job):
    full.mac = dict(full.mac, cores=4)
    ids = [full.request_lease({"backend": "mac", "cpu_cores": 4, "ram_gb": 0, "session_id": full.job(job.id)["session_id"]})["lease_id"]
           for _ in range(2)]
    full.fill()
    full.request_stop(job.id)
    job.proc.wait(20)
    full.release_lease(ids[0])
    full.schedule()
    assert [l["id"] for l in full.build_state()["leases"] if l["status"] == "granted"] == ids[1:]


def test_what_happened_meanwhile_is_stored_when_there_is_room(full):
    full.fill()
    before = full.db.writes()
    full.db.kv_set("a", 1)
    assert full.db.in_memory and full.db.writes() > before
    assert not full.db.back_to_disk()                   # (still full)
    full.make_room()
    full.memory_tick(try_disk=True)
    assert not full.db.in_memory and full.db.writes() > before
    full.db.kv_set("b", 2)
    other = DB(full.db.path)
    assert [other.kv_get(k) for k in "ab"] == [1, 2]
    assert full.rdb.kv_get("b") == 2


def test_a_transaction_is_undone_as_a_whole_and_works_the_next_time(full):
    full.fill()

    def both():
        with full.db.write_tx():
            full.db.kv_set("a", 1)
            full.db.kv_set("b", 1)
    with pytest.raises(sqlite3.OperationalError):
        both()
    assert full.db.kv_get("a") is None
    both()
    assert full.db.kv_get("a") == 1


def test_a_stopped_job_is_over_when_its_end_is_the_first_thing_after_the_disk_is_full(full):
    """What was learned of it is then written before anything else, and in a transaction."""
    p = system.start([sys.executable, "-c", "import time; time.sleep(300)"])
    sid = full.register_session({"name": "s"})["session_id"]
    jid = full.create_job({"session_id": sid, "label": "tests", "backend": "mac", "size_keys": ["a" * 32], "size_name": "pytest",
                           "waiter": process_id.myself()})["job_id"]
    full.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
    full._learning[jid]["n"] = 1                        # (its memory was measured)
    full.request_stop(jid)
    p.wait(20)
    assert full._group_state(jid) == "dead"             # (seen already, so that this writes nothing any more)
    full.fill()
    full.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": "stopped", "cpu_s": 40, "run_s": 40})
    assert (full.job(jid)["state"], full.job(jid)["end_reason"]) == ("finished", "stopped") and full.db.in_memory


@pytest.mark.parametrize("what", ["settings", "sizes"])
def test_a_request_of_the_user_is_done_first_after_the_disk_is_full(full, what):
    full.fill()
    if what == "settings":
        assert full.update_settings({"max_mac_jobs": 3})["max_mac_jobs"] == 3
    else:
        assert full.forget_sizes()["ok"]
    assert full.db.in_memory


def test_a_lease_that_is_asked_for_first_after_the_disk_is_full_is_queued(full, job):
    full.fill()
    lease = full.request_lease({"backend": "mac", "cpu_cores": 1, "ram_gb": 0, "session_id": full.job(job.id)["session_id"], "job_id": job.id})
    assert lease["status"] in ("granted", "queued") and full.db.one("SELECT id FROM leases")["id"] == lease["lease_id"]


def test_the_queue_moves_with_a_clock_that_is_set_back_while_the_disk_is_full(full, job):
    lid = full.request_lease({"backend": "mac", "cpu_cores": 1, "ram_gb": 0, "session_id": full.job(job.id)["session_id"]})["lease_id"]
    at = full.db.one("SELECT created_at FROM leases WHERE id=?", (lid,))["created_at"]
    full.fill()
    full.times_back(3600)
    assert full.db.one("SELECT created_at FROM leases WHERE id=?", (lid,))["created_at"] == at - 3600


def test_a_long_history_is_not_taken_into_memory(full, monkeypatch):
    monkeypatch.setattr(db_mod, "MEMORY_MOST", 1000)
    full.fill()
    with pytest.raises(sqlite3.OperationalError):
        full.db.kv_set("a", 1)
    assert not full.db.in_memory


def test_status_and_doctor_name_the_folder(full, monkeypatch, capsys):
    full.fill()
    full.db.kv_set("a", 1)
    full.memory_tick()
    full.memory_tick()
    assert full.db.one("SELECT COUNT(*) AS n FROM events WHERE msg LIKE 'The disk with%is full%' AND private=1")["n"] == 1
    state = full.build_state()
    monkeypatch.setattr(cli, "api", lambda method, path, *a, **k: state if path == "/state" else {})
    cli.cmd_status(types.SimpleNamespace())
    folder = system.os.path.dirname(full.db.path)
    assert "Disk full: loadcap can't write to %s, so it goes on in memory" % folder in capsys.readouterr().out
    monkeypatch.setattr(service, "healthy", lambda **k: True)
    monkeypatch.setattr(doctor.check, "_get", lambda path, timeout: state)
    got, _, words = doctor.check_coordinator()
    assert got == doctor.TODO and folder in words
    assert "disk_full" not in str(full.public_snapshot())
