"""What the API answers when a request isn't what it expects: an error that says so, never a silent "ok"."""
import asyncio
import json
import math
import os
import socket
import sys
import urllib.request

import pytest

from loadcap import app
from loadcap.core import ApiError, Core
from loadcap.db import DB

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from instance import Instance  # noqa: E402


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "a.db")))
    c.sid = c.register_session({"name": "agent", "priority": 3})["session_id"]
    return c


@pytest.fixture(scope="module")
def api():
    """api(method, path, body) -> the answer of a real coordinator"""
    with Instance() as inst:
        def f(method, path, body=None):
            req = urllib.request.Request(inst.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode())
        f.port = inst.port
        yield f


def refused(status, f, *args):
    with pytest.raises(ApiError) as e:
        f(*args)
    assert e.value.status == status
    return e.value.msg


@pytest.mark.parametrize("path, status", [("/jobs/j_none/claim", 404), ("/jobs/j_none/resume", 404), ("/jobs/j_none/state", 404),
                                          ("/pause-all", 200), ("/no/such/path", 405)])
def test_the_answer_waits_for_the_whole_request(api, path, status):
    """One that came before the body was lost on Windows, as the connection was closed with the body still on its way."""
    with socket.create_connection(("127.0.0.1", api.port), timeout=0.5) as s:
        s.sendall(("POST %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: 2\r\nConnection: close\r\n\r\n" % (path, api.port)).encode())
        with pytest.raises(socket.timeout):
            s.recv(1)
        s.settimeout(30)
        s.sendall(b"{}")
        with s.makefile("rb") as f:
            assert f.readline().split()[1] == b"%d" % status and f.read().partition(b"\r\n\r\n")[2]


@pytest.mark.parametrize("field, other, one", [("plan", "steps", {"step": "evaluate"}), ("health", "rows", {"metric": "loss"}),
                                               ("facts", None, {"label": "rows"})])
def test_a_list_is_not_deleted_by_an_object_that_holds_none(core, field, other, one):
    tid = core.create_tab({"session_id": core.sid, "title": "t"})["tab_id"]
    put = getattr(core, "set_" + field)
    put(tid, [one, one])
    for wrong in (one, {"items": [one]}, {"private": True}, {}):
        assert '{"%s": [...]}' % field in refused(400, put, tid, wrong)
        assert len(core.tab(tid)[field]) == 2
    for key in filter(None, (field, other)):
        put(tid, {key: [one]})
        assert len(core.tab(tid)[field]) == 1
        put(tid, {key: []})             # an empty list does clear it
        assert core.tab(tid)[field] == []


def test_a_priority_that_is_no_number_changes_nothing(core):
    for wrong in (None, "background", {"a": 1}):
        assert refused(400, core.set_priority, core.sid, wrong) == "priority must be 1, 2 or 3"
    refused(400, core.add_command, core.sid, {"kind": "set_priority", "priority": 1})       # (the field is `value`)
    assert core.session(core.sid)["priority"] == 3 and core.inbox(core.sid)["commands"] == []
    assert core.set_priority(core.sid, "1")["priority"] == 1
    assert core.set_priority(core.sid, 9)["priority"] == 3


def test_metrics_without_a_name_are_an_error(core):
    for wrong in ({"run": "r", "step": 1, "metrics": {"loss": 0.5}}, {"run": "r", "value": 0.5}, [{"value": 1}, {"value": 2}]):
        assert "needs a name" in refused(400, core.add_metrics, wrong)
    assert core.add_metrics([]) == core.add_metrics({"metrics": []}) == {"ok": True, "count": 0}
    assert core.add_metrics([{"name": "loss", "value": 0.5}, {"value": 2}])["count"] == 1


def test_stop_after_save_of_a_finished_job_says_that_it_has_finished(core):
    jid = core.create_job({"session_id": core.sid, "backend": "mac", "label": "train"})["job_id"]
    core.report_state(jid, {"state": "finished"})
    assert refused(409, core.stop_after_save, jid) == refused(409, core.request_pause, jid) == "job already finished"
    assert refused(409, core.request_resume, jid) == "job already finished: to repeat it, run the command again"


def test_an_unknown_job_is_answered_with_where_the_jobs_are_listed(core):
    assert refused(404, core.request_stop, "j_0123456789ab") == \
        "unknown job j_0123456789ab (`loadcap status` lists the jobs that run or wait)"


@pytest.mark.parametrize("path", ["loss/val", "loss%2Fval"])
def test_a_panel_with_a_slash_in_its_id_can_be_deleted(api, path):
    api("POST", "/panels", {"panel_id": "loss/val", "title": "Loss", "kind": "stat", "spec": {"value": 1}})
    assert "loss/val" in [p["panel_id"] for p in api("GET", "/state")["panels"]]
    api("DELETE", "/panels/" + path)
    assert "loss/val" not in [p["panel_id"] for p in api("GET", "/state")["panels"]]


def test_a_lease_request_names_the_fields_that_were_not_read(api):
    sid = api("POST", "/sessions", {"name": "s"})["session_id"]
    ask = {"session_id": sid, "backend": "mac", "gpu": False, "vram_gb": 0, "est_minutes": 1, "disk_gb": 0, "private": False,
           "guessed": [], "place": None, "agent": None, "slots": []}
    assert api("POST", "/leases", dict(ask, cores=1, ram=1))["ignored"] == ["cores", "ram"]
    assert "ignored" not in api("POST", "/leases", dict(ask, cpu_cores=0.1, ram_gb=0.1))
    assert api("GET", "/leases/check?cpu=1&ram=1")["ignored"] == ["cpu", "ram"]
    assert "ignored" not in api("GET", "/leases/check?cpu_cores=1&ram_gb=1&gpu=false&slots=a")


def test_jobs_cursor_keeps_ties_newest_first(core, monkeypatch):
    monkeypatch.setitem(vars(app), "core", core)
    t = 1798500000.1234567
    # Newest insertion first within a tie, even for a job from before ended_at was recorded.
    for jid, end in [("old", math.nextafter(t, 0)), ("z", t), ("a", None), ("live", t), ("m", t), ("new", math.nextafter(t, math.inf))]:
        core.db.insert("jobs", dict(id=jid, session_id=core.sid, state="running" if jid == "live" else "finished",
                                    created_at=t - 1, updated_at=t, ended_at=None if jid == "live" else end))

    def page(*args, **kwargs):
        return json.loads(asyncio.run(app.r_jobs_list("finished", *args, **kwargs)).body)

    first = page(None, 2)
    assert [j["id"] for j in first] == ["new", "m"]
    assert [j["id"] for j in page(t, 2)] == ["old"]  # before alone stays strict
    second = page(first[-1]["ended_at"], 2, before_id=first[-1]["id"])
    assert [j["id"] for j in second] == ["a", "z"]
    assert [j["id"] for j in page(second[-1]["ended_at"], 2, before_id="z")] == ["old"]
    assert [j["id"] for j in page(t, 2, before_id="gone")] == ["old"]
    assert refused(400, lambda: asyncio.run(app.r_jobs_list(before_id="m"))) == "before_id requires before"


def test_a_note_with_half_an_emoji_reaches_the_agent(api):
    sid = api("POST", "/sessions", {"name": "cut \ud83d"})["session_id"]
    api("POST", "/sessions/%s/notes" % sid, {"text": "look at \ud83d, then \U0001f600"})      # (JavaScript cuts a text there)
    assert [n["text"] for n in api("GET", "/sessions/%s/inbox" % sid)["notes"]] == ["look at ?, then \U0001f600"]
    assert [n["text"] for n in api("POST", "/sessions/%s/heartbeat" % sid, {})["notes"]] == ["look at ?, then \U0001f600"]


@pytest.mark.parametrize("field", ["cpu_cores", "ram_gb", "vram_gb", "est_minutes", "disk_gb"])
def test_a_lease_that_is_too_large_to_calculate_with_does_not_stop_the_queue(core, field):
    assert "must be a number from 0 to 1000000000" in refused(400, core.request_lease, {"session_id": core.sid, field: 1e308})
    core.request_lease({"session_id": core.sid, "disk_gb": 1e9})
    core.schedule()


def test_a_number_with_thousands_of_digits_is_not_calculated():
    class Request(object):
        headers = {}

        async def stream(self):
            yield b'{"step": ' + b"9" * 5000 + b"}"
    with pytest.raises(ApiError):
        app.obj(asyncio.run(app.body(Request())))
