""""limits_locked" in config.json (core/limits_lock.py): the API makes the user's limits stricter, never looser."""
import json
import os
import subprocess
import sys

import pytest

import loadcap.core as core_mod
from loadcap import cli
from loadcap.core import ApiError, Core, when
from loadcap.db import DB

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

SET = {"max_cpu_cores": 8, "max_ram_gb": 20, "max_mac_jobs": 3, "mac_gpu_slots": 1, "ram_headroom_gb": 6, "cpu_cap_pct": 50,
       "fan_limit": "custom", "fan_max_rpm": 3000, "swap_growth_mb": 64, "guard_mode": "growth", "backends": {"mac": True},
       "throttle_agent_children": True, "throttle_agent_duty": True, "keep_disk_gb": 5, "start_below_pct": 70, "slots": {"simulator": {"places": 2}},
       "limit_rules": {"active": {"max_cpu_cores": 4, "max_ram_gb": 8}, "battery": {"max_mac_jobs": 1, "cpu_cap_pct": 40}}}


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setattr(when, "READ", {"active": lambda: False, "battery": lambda: False})
    c = Core(DB(str(tmp_path / "l.db")))
    c.mac = dict(c.mac, cores=16, ram_total_gb=32.0, ram_available_gb=30.0, pressure="normal", ram_app_gb=None)
    monkeypatch.setattr("loadcap.system.refuse", lambda what: None)       # (the fan limit and strict on Windows)
    c.update_settings(SET)
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", True)
    return c


LOOSER = [({"max_cpu_cores": 9}, "max_cpu_cores"), ({"max_cpu_cores": 0}, "max_cpu_cores"), ({"max_ram_gb": 20.5}, "max_ram_gb"),
          ({"max_ram_gb": 0}, "max_ram_gb"), ({"max_mac_jobs": 4}, "max_mac_jobs"), ({"max_mac_jobs": 0}, "max_mac_jobs"),
          ({"mac_gpu_slots": 2}, "mac_gpu_slots"), ({"ram_headroom_gb": 5}, "ram_headroom_gb"),
          ({"ram_headroom_gb": None}, "ram_headroom_gb"),        # (the default of this machine is 4.8)
          ({"cpu_cap_pct": 60}, "cpu_cap_pct"), ({"cpu_cap_pct": 0}, "cpu_cap_pct"), ({"fan_max_rpm": 3100}, "fan_limit"),
          ({"fan_limit": "balanced"}, "fan_limit"), ({"fan_limit": "full"}, "fan_limit"), ({"swap_growth_mb": 65}, "swap_growth_mb"),
          ({"throttle_agent_children": False}, "throttle_agent_children"), ({"throttle_agent_duty": False}, "throttle_agent_duty"),
          ({"limit_rules": None}, "limit_rules"), ({"limit_rules": {"active": None}}, "limit_rules"),
          ({"limit_rules": {"active": {"max_ram_gb": 0}}}, "limit_rules"), ({"limit_rules": {"active": {"max_cpu_cores": 5}}}, "limit_rules"),
          ({"limit_rules": {"battery": {"max_mac_jobs": None}}}, "limit_rules"), ({"keep_disk_gb": 4}, "keep_disk_gb"),
          ({"limit_rules": {"battery": {"cpu_cap_pct": 50}}}, "limit_rules"),
          ({"limit_rules": {"battery": {"jobs_cap_pct": 40}}}, "limit_rules"),       # (other programs no longer count)
          ({"keep_disk_gb": 0}, "keep_disk_gb"), ({"start_below_pct": 80}, "start_below_pct"), ({"start_below_pct": 0}, "start_below_pct"),
          ({"slots": {"simulator": {"places": 3}}}, "slots"), ({"slots": {"new": {"values": ["a", "b"]}}}, "slots")]


@pytest.mark.parametrize("patch, name", LOOSER, ids=[json.dumps(p) for p, _ in LOOSER])
def test_no_limit_gets_looser(core, monkeypatch, patch, name):
    before = dict(core.settings())
    with pytest.raises(ApiError) as e:
        core.update_settings(dict(patch, stall_steps=7))        # (all or nothing)
    assert e.value.status == 403 and e.value.msg.startswith(name + ": not changed. Your limits are locked") and "\n" not in e.value.msg
    assert 'set "limits_locked" to false in ' + core_mod.USER_CONFIG_PATH in e.value.msg        # (what to do, and where)
    assert core.settings() == before == Core(core.db).settings()
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", False)
    core.update_settings(patch)
    assert core.settings() != before


@pytest.mark.parametrize("patch", [
    {"max_cpu_cores": 7}, {"max_ram_gb": 19.5}, {"max_mac_jobs": 1}, {"mac_gpu_slots": 0}, {"ram_headroom_gb": 7}, {"cpu_cap_pct": 10},
    {"fan_max_rpm": 2500}, {"fan_limit": "quiet"}, {"guard_mode": "strict"}, {"swap_growth_mb": 0}, {"backends": {"mac": False}},
    {"limit_rules": {"active": {"max_cpu_cores": 3, "max_mac_jobs": 2}}}, {"limit_rules": {"battery": {"max_cpu_cores": 12}}},
    {"keep_disk_gb": 6}, {"start_below_pct": 60}, {"slots": {"simulator": {"places": 1}}}, {"slots": {"simulator": None}}, {"slots": {"simulator": {"values": ["A", "B"]}}},
    {"stall_steps": 9, "learn_sizes": False}, {"backends": {"colab": False}}], ids=json.dumps)
def test_stricter_and_other_settings_still_work(core, patch):
    before = dict(core.settings())
    assert core.update_settings(patch) != before


def test_the_same_again_is_no_change(core):
    core.update_settings(SET)


def test_back_from_strict_and_from_off(core):
    core.update_settings({"guard_mode": "strict", "backends": {"mac": False}})
    for patch, name in (({"guard_mode": "growth"}, "guard_mode"), ({"backends": {"mac": True}}, "backends")):
        with pytest.raises(ApiError) as e:
            core.update_settings(patch)
        assert e.value.status == 403 and e.value.msg.startswith(name + ": ")


def test_a_limit_where_there_was_none(core, monkeypatch):
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", False)
    core.update_settings({"max_cpu_cores": 0, "cpu_cap_pct": 0, "fan_limit": "full"})
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", True)
    core.update_settings({"max_cpu_cores": 12, "cpu_cap_pct": 90, "fan_limit": "balanced"})
    assert core.settings()["max_cpu_cores"] == 12


def test_a_wrong_value_is_still_a_400(core):
    with pytest.raises(ApiError) as e:
        core.update_settings({"max_cpu_cores": "many"})
    assert e.value.status == 400


# ------------------------------------------------------------------------------------------------- config.json
def _read(home):
    """(LIMITS_LOCKED, LIMITS_LOCK_PROBLEM, ALLOW_RELAUNCH) of a coordinator that starts with this home."""
    from test_relaunch_gate import config_of
    c = config_of(home)
    return c.LIMITS_LOCKED, c.LIMITS_LOCK_PROBLEM, c.ALLOW_RELAUNCH


@pytest.mark.parametrize("raw, locked, problem", [
    (None, False, ""), (b"{}", False, ""), (b'{"limits_locked": false}', False, ""), (b'{"limits_locked": null}', False, ""),
    (b'{"limits_locked": true}', True, ""), ('{"limits_locked": true}'.encode("utf-16"), True, ""),
    (b'{"limits_locked": "false"}', True, "neither true nor false"), (b'{"limits_locked": 0}', False, ""),
    # broken: locked if it was meant to be, and nobody who never asked for the lock gets it
    (b'{"limits_locked": true,}', True, "not a valid JSON object"), (b'[{"limits_locked": true}]', True, "not a valid JSON object"),
    (b'{"allow_relaunch": true,}', False, ""), (b"", False, "")])
def test_what_locks(tmp_path, raw, locked, problem):
    if raw is not None:
        (tmp_path / "config.json").write_bytes(raw)
    got = _read(tmp_path)
    assert got[0] is locked and problem in got[1] and bool(got[1]) == bool(problem) and got[2] is False


def test_a_file_that_cannot_be_read_locks(tmp_path):
    (tmp_path / "config.json").mkdir()
    assert _read(tmp_path)[0] is True


def test_run_knows_the_name(tmp_path, monkeypatch, capsys):
    from loadcap import run_memory
    (tmp_path / "config.json").write_text('{"limits_locked": true, "job_max_ram_gb": 3}')
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    assert run_memory.default() == 3 and capsys.readouterr().err == ""


def test_it_is_read_at_the_start_and_outlives_restarts():
    from instance import Instance
    from test_relaunch_gate import _http
    inst = Instance()
    try:
        inst.start()
        path = os.path.join(inst.home, "config.json")

        def put(cores):
            return _http("PUT", inst.url + "/settings", {"max_cpu_cores": cores})[0]

        def locked():
            return _http("GET", inst.url + "/state")[1]["limits"]["locked"]
        assert put(2) == 200 and locked() is False
        with open(path, "w") as f:
            f.write('{"limits_locked": true}')
        assert put(3) == 200 and locked() is False          # (like allow_relaunch: not before a restart)
        for _ in range(2):
            inst.stop()
            inst.start()
            assert locked() is True and put(4) == 403 and put(0) == 403
        assert put(1) == 200
        os.unlink(path)
        assert put(4) == 403
        inst.stop()
        inst.start()
        assert locked() is False and put(4) == 200
    finally:
        inst.cleanup()


# ------------------------------------------------------------------------------------------------- the commands
@pytest.fixture
def say(core, monkeypatch, capsys):
    """say(words...) -> what `loadcap words...` prints. The coordinator is `core`; its config.json says the same."""
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: json.loads(json.dumps(
        core.update_settings(body) if method == "PUT" else core.build_state())))

    def run(*words):
        args = cli.build_parser().parse_args(list(words))
        assert args.fn(args) == 0
        return capsys.readouterr().out
    return run


def test_limits_says_it(core, say, monkeypatch):
    assert "Locked in config.json: they can be made stricter, not looser." in say("limits")
    assert json.loads(say("limits", "--json"))["locked"] is True
    out = say("limits", "--cpu", "6")
    assert "CPU cores: 6 now in force" in out and "No undo from here" in out and "Undo:" not in out
    for words in (["limits", "--cpu", "off"], ["limits", "reset"], ["limits", "when", "active", "off"], ["cap", "off"], ["fan", "full"]):
        with pytest.raises(ApiError) as e:
            say(*words)
        assert e.value.status == 403
    monkeypatch.setattr(core_mod, "LIMITS_LOCK_PROBLEM", "the file is not a valid JSON object")
    assert "Locked in config.json (the file is not a valid JSON object): " in say("limits")


def test_turns_are_no_limit_and_can_be_undone(core, say):
    assert "Undo: loadcap limits --turns on" in say("limits", "--turns", "off")
    assert "Undo: loadcap limits --turns off" in say("limits", "--turns", "on")
    assert "No undo from here" in say("limits", "--turns", "off", "--cpu", "6")


def test_reset_promises_no_undo_that_the_lock_would_refuse(core, say, monkeypatch):
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", False)
    say("limits", "reset")
    core.update_settings({"ram_headroom_gb": 2})
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", True)
    out = say("limits", "reset")            # (the default keeps more free, so the lock allows it)
    assert "Memory kept free: 2 GB" in out and "No undo from here" in out and "Undo:" not in out


def test_a_lock_that_waits_for_a_restart_is_said(core, say, monkeypatch):
    real = core.limits_view
    monkeypatch.setattr(core, "limits_view", lambda: dict(real(), locked=False))
    out = say("limits")
    assert "note: config.json says limits_locked; that counts after a restart" in out and "Locked in" not in out


def test_a_relaunch_without_a_known_size_waits_under_a_rule_too(core, monkeypatch):
    """A lease of 0 cores would let it past a rule by situation, as past a cap at all times."""
    monkeypatch.setattr(core_mod, "LIMITS_LOCKED", False)
    monkeypatch.setitem(when.READ, "battery", lambda: True)
    core.situation.forget()
    core.update_settings({"max_cpu_cores": 0, "max_ram_gb": 0, "limit_rules": {"battery": {"max_cpu_cores": 2}}})
    jid = core.create_job({"backend": "mac", "label": "x", "resume_cmd": "true"})["job_id"]
    assert core._relaunch_admit(core.job(jid))[:2] == ("wait", "declare")


def test_the_lease_of_a_running_command_is_not_given_back():
    """...or anybody could make room for more than the limits allow."""
    import time
    from instance import Instance
    from test_relaunch_gate import _http
    with Instance() as inst:
        p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "-q", "--cpu", "1", "--ram", "0", "--", sys.executable, "-c", "input()"],
                             env=inst.env(LOADCAP_URL=inst.url), stdin=subprocess.PIPE)
        try:
            end = time.monotonic() + 60
            while not any(j["pid"] for j in _http("GET", inst.url + "/state")[1]["jobs"]):
                assert time.monotonic() < end and p.poll() is None
                time.sleep(0.1)
            lid = _http("GET", inst.url + "/leases")[1][0]["id"]
            code, doc = _http("DELETE", inst.url + "/leases/" + lid)
            assert code == 409 and "still runs" in doc["error"]
            assert [l["id"] for l in _http("GET", inst.url + "/leases")[1]] == [lid]
        finally:
            p.communicate(b"\n", timeout=60)
        assert p.returncode == 0 and _http("GET", inst.url + "/leases")[1] == []
