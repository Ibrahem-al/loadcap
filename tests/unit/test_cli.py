import os
import signal

import pytest

from loadcap import cli, external_cap


def test_run_cpu_and_ram_are_not_given_by_default():
    a = cli.build_parser().parse_args(["run", "--", "echo", "hi"])
    # None, not 2.0: "not given" must be told apart from a --cpu 2 the user typed,
    # so the per-command table can fill in only what was left out.
    assert (a.cpu, a.ram, a.gpu) == (None, None, False)
    assert a.cmd[-2:] == ["echo", "hi"]
    assert cli.resolve_run_sizes(a.cpu, a.ram, a.cmd) == (2.0, 2.0)


def test_run_explicit_two_is_given_not_the_default():
    a = cli.build_parser().parse_args(["run", "--cpu", "2", "--ram", "2", "--", "cargo", "build"])
    assert (a.cpu, a.ram) == (2.0, 2.0)
    assert cli.resolve_run_sizes(a.cpu, a.ram, a.cmd) == (2.0, 2.0)       # not the cargo sizes


def test_command_default_sizes_match_on_basename_and_subcommand():
    cases = [
        (["cargo", "build", "--release"], (6.0, 8.0)),
        (["/opt/homebrew/bin/cargo", "test"], (4.0, 4.0)),
        (["next", "build"], (4.0, 6.0)),
        (["xcodebuild", "-scheme", "App"], (6.0, 8.0)),
        (["npm", "run", "build"], (4.0, 4.0)),
        (["./gradlew", "build"], (4.0, 6.0)),
        (["pytest", "-q"], (4.0, 4.0)),
        (["python3", "-m", "pytest", "tests"], (4.0, 4.0)),
        (["py.test", "-q"], (4.0, 4.0)),
        (["npx", "next", "build"], (4.0, 6.0)),
        (["make", "-C", "dir", "build"], (4.0, 4.0)),          # a flag value in the subcommand slot
        (["echo", "hi"], None),
        (["sh", "-c", "true"], None),
    ]
    for cmd, expected in cases:
        assert cli.command_default_sizes(cmd) == expected, cmd
        assert cli.resolve_run_sizes(None, None, cmd) == (expected or (2.0, 2.0)), cmd


def test_parallelism_in_the_command_sets_cpu():
    cases = [
        (["pytest", "-n", "3"], (3.0, 4.0)),
        (["pytest", "-n3"], (3.0, 4.0)),
        (["pytest", "--numprocesses", "5"], (5.0, 4.0)),
        (["pytest", "--numprocesses=2"], (2.0, 4.0)),
        (["pytest", "-n", "auto"], (4.0, 4.0)),                # no number: the table value
        (["make", "-j8"], (8.0, 4.0)),
        (["make", "-j", "8", "build"], (8.0, 4.0)),
        (["make", "--jobs=3"], (3.0, 4.0)),
        (["make", "--jobs", "3"], (3.0, 4.0)),
        (["make", "-j"], (4.0, 4.0)),                          # bare -j is "unlimited": no number
        (["make", "-j", "build"], (4.0, 4.0)),
        (["cargo", "build", "-j2"], (2.0, 8.0)),
        (["cargo", "build", "-j", "2"], (2.0, 8.0)),
        (["ninja", "-j16"], (16.0, 4.0)),
        (["python3", "-m", "pytest", "-n", "6"], (6.0, 4.0)),
        (["py.test", "-n2"], (2.0, 4.0)),
        (["echo", "-j8"], (2.0, 2.0)),                         # not a known parallel program: ignored
    ]
    for cmd, expected in cases:
        assert cli.resolve_run_sizes(None, None, cmd) == expected, cmd


def test_explicit_flags_win_over_parallelism_and_the_table_per_flag():
    assert cli.resolve_run_sizes(1.0, None, ["pytest", "-n", "4"]) == (1.0, 4.0)
    assert cli.resolve_run_sizes(None, 1.0, ["make", "-j8"]) == (8.0, 1.0)
    assert cli.resolve_run_sizes(1.0, 1.0, ["cargo", "build", "--release"]) == (1.0, 1.0)
    assert cli.resolve_run_sizes(1.0, None, ["cargo", "build"]) == (1.0, 8.0)


def _run_with_fake_coordinator(monkeypatch, argv):
    """cmd_run against a fake coordinator: returns (exit code, lease bodies); the command is never run."""
    leases = []

    class FakeProc:
        def __init__(self, *_a, **_k):
            self.pid = 4242

        def poll(self):
            return 0

        def wait(self):
            return 0

    def fake_api(method, path, body=None, timeout=10):
        if method == "POST" and path == "/sessions":
            return {"session_id": "s_1"}
        if method == "POST" and path == "/jobs":
            return {"job_id": "j_1"}
        if method == "POST" and path == "/leases":
            leases.append(body)
            return {"lease_id": "l_1", "status": "granted"}
        if method == "GET" and path == "/leases":
            return []
        return {}

    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", fake_api)
    monkeypatch.setattr(cli.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(signal, "signal", lambda *_a, **_k: None)
    rc = cli.cmd_run(cli.build_parser().parse_args(argv))
    return rc, leases


def test_run_leases_table_sizes_and_says_so(monkeypatch, capsys):
    rc, leases = _run_with_fake_coordinator(monkeypatch, ["run", "--", "cargo", "build", "--release"])
    assert rc == 0
    assert (leases[0]["cpu_cores"], leases[0]["ram_gb"]) == (6.0, 8.0)
    assert "leasing 6 cores and 8 GB RAM" in capsys.readouterr().err


def test_run_quiet_says_nothing_about_the_sizes(monkeypatch, capsys):
    rc, leases = _run_with_fake_coordinator(monkeypatch, ["run", "-q", "--", "cargo", "build", "--release"])
    assert rc == 0 and leases[0]["cpu_cores"] == 6.0
    assert "leasing" not in capsys.readouterr().err


def test_run_plain_command_leases_plain_defaults_without_saying_so(monkeypatch, capsys):
    rc, leases = _run_with_fake_coordinator(monkeypatch, ["run", "--", "echo", "hi"])
    assert rc == 0
    assert (leases[0]["cpu_cores"], leases[0]["ram_gb"]) == (2.0, 2.0)
    assert "leasing" not in capsys.readouterr().err


def test_run_sizes_are_said_even_when_the_command_runs_directly(monkeypatch, capsys, tmp_path):
    fake = tmp_path / "cargo"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(cli, "ensure_up", lambda: False)        # no coordinator: runs directly
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "cargo", "build"])) == 0
    err = capsys.readouterr().err
    assert "leasing 6 cores and 8 GB RAM" in err and "coordinator unavailable" in err


def test_run_explicit_cpu_wins_over_the_commands_parallelism(monkeypatch, capsys):
    rc, leases = _run_with_fake_coordinator(monkeypatch, ["run", "--cpu", "1", "--", "pytest", "-n", "4"])
    assert rc == 0
    assert (leases[0]["cpu_cores"], leases[0]["ram_gb"]) == (1.0, 4.0)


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
