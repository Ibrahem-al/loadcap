"""The line `loadcap run` prints while its lease is queued, and the fields GET /leases has for it."""
import io

from loadcap import run_wait
from loadcap.core import Core
from loadcap.db import DB

LEASE = {"id": "l", "status": "queued", "reason": "would leave 2.9 GB free, under the 8 GB headroom", "position": 2,
         "waiting_since": 1000.0, "cpu_cores": 2.0, "ram_gb": 9.0, "free": {"cpu_cores": 3, "ram_gb": 4.2},
         "held_by": [{"job_id": "j", "label": "cargo\nbuild\x1b[31m", "since": 400.0}, {"job_id": "k", "label": "b", "since": 1.0}]}


def test_the_line_says_where_what_and_who_in_one_line():
    assert run_wait.describe(LEASE, 1065.0) == (
        "loadcap run: queued for 1 min, number 2 in the queue (would leave 2.9 GB free, under the 8 GB headroom); "
        "needs 2 cores and 9 GB, free for jobs: 3 cores and 4.2 GB; held by 'cargo build [31m' (running 11 min) and 1 more")
    assert run_wait.describe(dict(LEASE, held_by=[]), 1000.0).endswith("; no loadcap job is running")
    old = {"reason": "waiting for CPU cores (18 of 18 in use)", "cpu_cores": 2.0, "ram_gb": 2.0}       # an older coordinator
    assert run_wait.describe(old, 5.0) == "loadcap run: queued (waiting for CPU cores (18 of 18 in use)); needs 2 cores and 2 GB"


def test_a_line_at_once_every_30_s_and_when_the_reason_changes():
    t, out = [0.0], io.StringIO()
    w = run_wait.Waiting(out=out, clock=lambda: t[0])
    lines = lambda: len(out.getvalue().splitlines())  # noqa: E731
    w.update(LEASE)
    assert lines() == 1
    for t[0] in range(2, 30, 2):        # only a number moves
        w.update(dict(LEASE, reason="would leave 3.%d GB free, under the 8 GB headroom" % (t[0] % 10)))
    assert lines() == 1
    t[0] = 30.0
    w.update(LEASE)
    assert lines() == 2
    t[0] = 33.0
    w.update(dict(LEASE, position=1))   # changed, but too soon after the last line
    assert lines() == 2
    t[0] = 36.0
    w.update(dict(LEASE, position=1))
    assert lines() == 3
    quiet = run_wait.Waiting(quiet=True, out=out, clock=lambda: t[0])
    quiet.update(LEASE)
    assert lines() == 3


def test_the_line_for_a_job_that_starts_below_the_headroom():
    assert run_wait.alone({"alone": None}) is run_wait.alone({}) is run_wait.alone(None) is None
    assert run_wait.alone({"alone": 0.42}).startswith("loadcap run: runs below the RAM headroom") and "about 0.4 GB" in run_wait.alone({"alone": 0.42})


def test_get_leases_names_the_place_the_free_room_and_the_holder(tmp_path):
    c = Core(DB(str(tmp_path / "w.db")))
    c.mac = dict(c.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)
    sid = c.register_session({"name": "a"})["session_id"]
    jid = c.create_job({"session_id": sid, "label": "big build"})["job_id"]
    size = {"session_id": sid, "backend": "mac", "cpu_cores": 7, "ram_gb": 20}
    c.request_lease(dict(size, job_id=jid))
    waiting = [c.request_lease(size)["lease_id"] for _ in range(2)]
    rows = {l["id"]: l for l in c.explain_waits(c.db.q("SELECT * FROM leases ORDER BY created_at"))}
    assert [rows[i]["position"] for i in waiting] == [1, 2]
    assert rows[waiting[0]]["free"] == {"ram_gb": 12.0, "cpu_cores": 1}
    held = rows[waiting[0]]["held_by"]
    assert len(held) == 1 and held[0]["label"] == "big build" and held[0]["since"] and held[0]["ram_gb"] == 20
    assert all("free" not in l for l in rows.values() if l["status"] == "granted")
