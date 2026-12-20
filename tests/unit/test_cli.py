import signal

import pytest

from loadcap import cli, external_cap


def test_run_defaults_are_two_cores_and_two_gb():
    a = cli.build_parser().parse_args(["run", "--", "echo", "hi"])
    assert (a.cpu, a.ram, a.gpu) == (2.0, 2.0, False)
    assert a.cmd[-2:] == ["echo", "hi"]


def test_screen_command_is_gone():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["screen", "shot"])


def test_version_flag(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])
    assert "loadcap " in capsys.readouterr().out


def test_external_cap_reader(tmp_path):
    p = tmp_path / "cap.json"
    assert external_cap.read(str(p)) == (1.0, False)
    p.write_text('{"duty": 0.05, "bg": true, "expires": 9e12}')
    assert external_cap.read(str(p)) == (0.2, True)          # clamped to the floor
    p.write_text("not json")
    assert external_cap.read(str(p)) == (1.0, False)


def test_sysmon_sample_has_the_fields_the_guard_reads():
    from loadcap import sysmon
    s = sysmon.sample()
    for k in ("cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "pressure", "swap_used_mb", "swap_total_mb"):
        assert k in s
    assert s["pressure"] in ("normal", "warn", "critical")


def test_a_command_killed_by_a_signal_exits_128_plus_the_signal(monkeypatch):
    monkeypatch.setattr(cli, "ensure_up", lambda: False)        # (no coordinator: the command runs directly)
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "sh", "-c", "kill -TERM $$"])) == 143
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "sh", "-c", "exit 42"])) == 42
    assert cli.shell_rc(-9) == 137 and cli.shell_rc(0) == 0


@pytest.fixture
def signals_restored():
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    yield
    for s, h in saved.items():
        signal.signal(s, h)


def _fake_coordinator(monkeypatch, lease_status):
    """api() for one `loadcap run`: a session, a job, and a lease in lease_status. -> the calls made."""
    calls = []
    lease = {"id": "l_1", "status": lease_status, "reason": "machine busy"}

    def fake_api(method, path, body=None, timeout=10):
        calls.append((method, path, body))
        if (method, path) == ("POST", "/sessions"):
            return {"session_id": "s_1"}
        if (method, path) == ("POST", "/jobs"):
            return {"job_id": "j_1"}
        if (method, path) == ("POST", "/leases"):
            return {"lease_id": "l_1", "status": lease["status"], "reason": lease["reason"]}
        if (method, path) == ("GET", "/leases"):
            return [dict(lease)] if lease["status"] in ("queued", "granted") else []
        return {}

    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", fake_api)
    return calls, lease


def _job_reports(calls):
    return [b for m, p, b in calls if (m, p) == ("POST", "/jobs/j_1/state")]


def test_run_interrupted_while_queued_finishes_the_job(monkeypatch, signals_restored):
    calls, _lease = _fake_coordinator(monkeypatch, "queued")

    def interrupted(_seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.time, "sleep", interrupted)

    with pytest.raises(KeyboardInterrupt):
        cli.cmd_run(cli.build_parser().parse_args(["run", "--", "echo", "hi"]))

    reports = _job_reports(calls)
    assert reports and reports[-1]["state"] == "finished" and reports[-1]["exited"] is True
    assert reports[-1]["end_reason"] in ("cancelled", "refused")
    assert ("DELETE", "/leases/l_1", None) in calls and ("DELETE", "/sessions/s_1", None) in calls


def test_run_refused_lease_finishes_the_job(monkeypatch, signals_restored):
    calls, _lease = _fake_coordinator(monkeypatch, "refused")

    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "echo", "hi"])) == 1

    reports = _job_reports(calls)
    assert reports and reports[-1] == {"state": "finished", "exited": True, "end_reason": "refused"}


def test_report_state_keeps_a_refused_end_reason(tmp_path):
    from loadcap.core import Core
    from loadcap.db import DB
    c = Core(DB(str(tmp_path / "refused.db")))
    sid = c.register_session({"name": "agent"})["session_id"]
    jid = c.create_job({"session_id": sid, "backend": "mac", "label": "never ran"})["job_id"]
    c.report_state(jid, {"state": "finished", "exited": True, "end_reason": "refused"})
    j = c.job(jid)
    assert (j["state"], j["end_reason"]) == ("finished", "refused")


def test_cancel_is_a_command_and_job_actions_take_json():
    a = cli.build_parser().parse_args(["cancel", "j_1"])
    assert a.job_id == "j_1" and a.json is False
    assert cli.build_parser().parse_args(["stop", "j_1", "--json"]).json is True


def test_job_actions_print_one_line_for_people():
    stopped = {"job_id": "j_1", "state": "pausing", "desired": "paused", "reason": "user"}
    line = cli.job_line("stop", "j_1", stopped)
    assert line.startswith("j_1: stop requested (now pausing)") and "loadcap cancel j_1" in line
    assert cli.job_line("cancel", "j_1", {"job_id": "j_1", "state": "finished", "reason": "old"}) == "j_1: cancelled (now finished)"
    off = cli.job_line("resume", "j_1", {"job_id": "j_1", "state": "needs_relaunch", "reason": "relaunch ... is off"})
    assert "needs_relaunch, relaunch ... is off" in off and "start the command again" in off


def test_bad_cap_and_fan_values_are_usage_errors(capsys):
    for argv in (["cap", "nope"], ["fan", "loud"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2
        err = capsys.readouterr().err
        assert err.startswith("loadcap %s: expected" % argv[0]) and "invalid literal" not in err, err


def test_http_errors_show_the_coordinators_message():
    import io
    import urllib.error
    e = urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(b'{"error":"cpu_cap_pct must be 0 (off)"}'))
    assert cli.http_error_text(e) == "cpu_cap_pct must be 0 (off)"
    e = urllib.error.HTTPError("u", 502, "Bad Gateway", {}, io.BytesIO(b"<html>oops</html>"))
    assert cli.http_error_text(e) == "HTTP 502: <html>oops</html>"


def test_ensure_up_never_starts_a_coordinator_for_someone_elses_url(monkeypatch):
    from loadcap import service
    monkeypatch.setattr(service, "healthy", lambda **k: False)
    monkeypatch.setattr(service, "start", lambda **k: "started")
    monkeypatch.setattr(service, "port", lambda: 7777)
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:77770")
    assert cli.ensure_up() is False
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:7777/")
    assert cli.ensure_up() == "started"


def test_default_ram_headroom_scales_with_the_machine():
    from loadcap.core.config import default_ram_headroom_gb as d
    assert [d(t) for t in (7, 8, 16, 32, 64, 128)] == [1.5, 1.5, 2.4, 4.8, 8.0, 8.0]
    assert d(None) == 8.0 and d(0) == 8.0


def test_the_default_headroom_follows_the_machine_until_the_user_saves_one(tmp_path):
    from loadcap.core import Core
    from loadcap.db import DB
    c = Core(DB(str(tmp_path / "h.db")))
    c.mac = dict(c.mac, ram_total_gb=16.0)
    assert c.settings()["ram_headroom_gb"] == 2.4
    c.mac = dict(c.mac, ram_total_gb=64.0)
    assert c.settings()["ram_headroom_gb"] == 8.0
    c.update_settings({"ram_headroom_gb": 3})
    c.mac = dict(c.mac, ram_total_gb=8.0)
    assert c.settings()["ram_headroom_gb"] == 3
    assert Core(c.db).settings()["ram_headroom_gb"] == 3         # (stored: a restart keeps it)
