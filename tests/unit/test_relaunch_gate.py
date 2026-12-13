"""Relaunching a job from its resume_cmd runs a shell command that came in over the unauthenticated local
API, so it is off unless the user turns it on outside that API (LOADCAP_ALLOW_RELAUNCH or config.json)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))


def _config_in(home, env_value=None, config=None):
    """(ALLOW_RELAUNCH, RELAUNCH_SOURCE) as a fresh coordinator process with this home would read them."""
    if config is not None:
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(config, f)
    env = {k: v for k, v in os.environ.items() if k != "LOADCAP_ALLOW_RELAUNCH"}
    env.update(LOADCAP_HOME=home, LOADCAP_PORT="7811", PYTHONPATH=ROOT)
    if env_value is not None:
        env["LOADCAP_ALLOW_RELAUNCH"] = env_value
    out = subprocess.check_output([sys.executable, "-c", "from loadcap.core import config as c; "
                                   "print(c.ALLOW_RELAUNCH, c.RELAUNCH_SOURCE)"], env=env, cwd=ROOT, text=True)
    allowed, source = out.split()
    return allowed == "True", source


def test_relaunch_is_off_on_a_fresh_install(tmp_path):
    assert _config_in(str(tmp_path)) == (False, "default")


@pytest.mark.parametrize("env_value, config, expected", [
    (None, {"allow_relaunch": True}, (True, "config.json")),
    ("1", None, (True, "LOADCAP_ALLOW_RELAUNCH")),
    ("0", {"allow_relaunch": True}, (False, "LOADCAP_ALLOW_RELAUNCH")),     # the environment wins
    (None, {"allow_relaunch": "yes"}, (False, "config.json")),              # only the JSON value true counts
])
def test_only_config_json_or_the_environment_turn_it_on(tmp_path, env_value, config, expected):
    assert _config_in(str(tmp_path), env_value=env_value, config=config) == expected


@pytest.fixture
def core(tmp_path, monkeypatch):
    import loadcap.core as core_mod
    from loadcap.db import DB
    monkeypatch.setattr(core_mod, "ALLOW_RELAUNCH", False)    # (propagates to every core module)
    return core_mod.Core(DB(str(tmp_path / "gate.db")))


def _exited_job(c, cwd, cmd):
    sid = c.register_session({"name": "agent", "cwd": cwd})["session_id"]
    jid = c.create_job({"session_id": sid, "backend": "mac", "label": "build", "resume_cmd": cmd, "cwd": cwd})["job_id"]
    c.report_state(jid, {"state": "paused", "reason": "user", "exited": True})
    return sid, jid


def test_resume_of_an_exited_job_asks_its_session_instead_of_running_resume_cmd(core, tmp_path):
    import loadcap.core as core_mod
    marker = tmp_path / "ran"
    sid, jid = _exited_job(core, str(tmp_path), "touch %s" % marker)
    ctl = core.request_resume(jid)
    assert ctl["state"] == "needs_relaunch" and ctl["reason"] == core_mod.RELAUNCH_OFF, ctl
    assert core.children == {} and core.groups == {}, "the coordinator started something"
    time.sleep(0.3)
    assert not marker.exists()
    cmds = [json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"]
            for r in core.db.q("SELECT payload FROM outbox WHERE session_id=? AND kind='command'", (sid,))]
    assert any(c.get("kind") == "relaunch" and c.get("job_id") == jid for c in cmds), cmds
    # the backstop: even a relaunch that was queued somehow is refused
    ok, why = core.launch_mac_job(core.job(jid))
    assert not ok and why == core_mod.RELAUNCH_OFF and not marker.exists()


def test_settings_api_cannot_turn_relaunch_on(core):
    from loadcap.core import ApiError
    before = dict(core.settings())
    with pytest.raises(ApiError) as e:
        core.update_settings({"allow_relaunch": True})
    assert e.value.status == 403 and "outside the API" in e.value.msg
    with pytest.raises(ApiError):                          # all or nothing: the rest of the patch is not applied
        core.update_settings({"allow_relaunch": True, "cpu_cap_pct": 50})
    assert core.settings() == before and "allow_relaunch" not in core.settings()


def _http(method, url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_a_fresh_coordinator_refuses_it_over_http_and_never_runs_resume_cmd():
    from instance import Instance
    with Instance() as inst:
        u = inst.url
        assert _http("GET", u + "/state")[1]["server"]["relaunch"] == {"allowed": False, "source": "default"}
        code, doc = _http("PUT", u + "/settings", {"allow_relaunch": True})
        assert code == 403 and "outside the API" in doc["error"], (code, doc)
        assert _http("GET", u + "/state")[1]["server"]["relaunch"]["allowed"] is False
        work = tempfile.mkdtemp(prefix="loadcap-gate-")
        marker = os.path.join(work, "ran")
        sid = _http("POST", u + "/sessions", {"name": "agent", "cwd": work})[1]["session_id"]
        jid = _http("POST", u + "/jobs", {"session_id": sid, "backend": "mac", "label": "x",
                                          "resume_cmd": "touch %s" % marker, "cwd": work})[1]["job_id"]
        _http("POST", u + "/jobs/%s/state" % jid, {"state": "paused", "reason": "user", "exited": True})
        code, ctl = _http("POST", u + "/jobs/%s/resume" % jid)
        assert code == 200 and ctl["state"] == "needs_relaunch" and "LOADCAP_ALLOW_RELAUNCH" in ctl["reason"], ctl
        time.sleep(1.5)
        assert not os.path.exists(marker), "a fresh coordinator ran a resume_cmd"
