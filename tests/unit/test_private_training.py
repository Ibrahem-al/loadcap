"""private=True of the training client under `loadcap run`, which has registered the job before as a public one."""
import json

import pytest

from loadcap import client, run_memory, system
from loadcap.core import Core
from loadcap.db import DB
from loadcap.sandbox_status import UNNAMED

LABEL = "acme-nightly " + "x" * 200         # (a job keeps 200 characters of it, a session more)


@pytest.fixture
def core(tmp_path, monkeypatch):
    c = Core(DB(str(tmp_path / "t.db")))

    def http(method, url, body=None, **_):
        what = url.split("//", 1)[1].split("/")[1:]
        if method == "POST" and what[0] == "jobs" and what[2] == "state":
            return c.report_state(what[1], body)
        raise OSError("not needed here: %s %s" % (method, url))
    monkeypatch.setattr(client, "_http", http)
    return c


def train(core, tmp_path, session, **kw):
    """`loadcap run` in this session, and in it a script with the client. -> the public snapshot"""
    jid = core.create_job({"session_id": session, "backend": "mac", "label": LABEL})["job_id"]
    core.request_lease({"session_id": session, "job_id": jid, "cpu_cores": 1, "ram_gb": 0})
    core.heartbeat(session, {"keepalive": True, "holding": LABEL})
    ctl = client.Controller(label="acme-model", checkpoint_dir=str(tmp_path / "ck"), url="http://127.0.0.1:1", job_id=jid, **kw)
    ctl._stop.set()
    for i in range(3):
        core.progress(jid, {"step": i, "metrics": {"merger_loss": i}, "run": "acme-model"})
    return core.public_snapshot()


def test_private_covers_the_job_its_metrics_and_the_session_made_for_it(core, tmp_path):
    sid = core.register_session({"name": "project", "task": LABEL})["session_id"]
    snap = train(core, tmp_path, sid, private=True)
    assert "acme" not in json.dumps(snap) and not snap["sessions"]


def test_an_agents_own_session_stays_public_without_the_private_job(core, tmp_path):
    sid = core.register_session({"name": "agent", "task": "the week's work"})["session_id"]
    snap = train(core, tmp_path, sid, private=True)
    assert [s["name"] for s in snap["sessions"]] == ["agent"]
    assert "acme" not in json.dumps(snap)


def test_without_private_it_stays_public(core, tmp_path):
    sid = core.register_session({"name": "project", "task": LABEL})["session_id"]
    snap = train(core, tmp_path, sid)
    assert snap["sessions"] and snap["jobs"] and "acme-model|merger_loss" in snap["metrics"]


@pytest.mark.parametrize("cmd, public", [
    (["mysql", "-pSECRET", "shop"], UNNAMED), (["deploy", "--password", "one SECRET"], UNNAMED),
    (["docker", "build", "--build-arg", "KEY=SECRET", "."], "docker build"),
    (["x", "https://user:" + "SECRET" * 30 + "@host"], UNNAMED)])        # (the label ends before the @)
def test_a_command_is_published_as_its_program(core, cmd, public):
    """As `loadcap run` registers it. Without --label its label is the command line."""
    label = " ".join(cmd)[:120]
    sid = core.register_session({"name": "project", "task": label})["session_id"]
    jid = core.create_job(dict(resume_cmd=system.command_line(run_memory.Limit(None, None, cmd).again(cmd)), session_id=sid, backend="mac", label=label))["job_id"]
    core.heartbeat(sid, {"keepalive": True, "holding": label})
    core.flag("over_ram", "k", "'%s' uses more memory" % label, session_id=sid, job_id=jid)
    snap = core.public_snapshot()
    assert "SECRET" not in json.dumps(snap)
    assert snap["jobs"][0]["label"] == snap["sessions"][0]["task"] == snap["sessions"][0]["holding"] == public
    said = [e["msg"] for e in snap["events"]] + [snap["flags"][0]["msg"]]
    assert "Job '%s' started on mac" % public in said and "Session 'project' joined: " + public in said
    assert "'%s' uses more memory" % public in said
    assert core.build_state()["jobs"][0]["label"] == label      # (your own dashboard shows the command)


def test_lines_about_jobs_that_share_a_name_say_whose_they_are(core):
    """Two different commands are both "a job without a label": the page can't tell by that."""
    ids = [core.create_job({"backend": "mac", "label": c, "resume_cmd": c})["job_id"] for c in ("mysql -pSECRET", "deploy SECRET")]
    snap = core.public_snapshot()
    assert {j["label"] for j in snap["jobs"]} == {UNNAMED}
    assert {e["job_id"] for e in snap["events"] if UNNAMED in e["msg"]} == set(ids)


def test_a_given_label_is_published(core):
    cmd = ["mysql", "-pSECRET"]
    core.create_job(dict(resume_cmd=system.command_line(run_memory.Limit(None, None, cmd).again(cmd)), backend="mac", label="nightly import"))
    assert core.public_snapshot()["jobs"][0]["label"] == "nightly import"
