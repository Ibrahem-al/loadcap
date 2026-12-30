import json
import signal
import socket
import time
import urllib.error

import pytest

from loadcap import cli, external_cap, system


def test_run_cpu_and_ram_are_not_given_by_default():
    a = cli.build_parser().parse_args(["run", "--", "echo", "hi"])
    # None, not 2.0: "not given" must be told apart from a --cpu 2 the user typed,
    # so the per-command table can fill in only what was left out.
    assert (a.cpu, a.ram, a.gpu) == (None, None, False)
    assert a.cmd[-2:] == ["echo", "hi"]


@pytest.mark.parametrize("option, value", [("--cpu", "-1"), ("--ram", "nan"),
                                             ("--vram", "inf"), ("--est", "-inf")])
def test_run_rejects_non_finite_or_negative_sizes_before_starting(monkeypatch, option, value):
    monkeypatch.setattr(cli, "ensure_up", lambda: pytest.fail("the coordinator must not start"))
    assert run_cli("run", option, value, "--", "echo", "not started") == 2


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
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, system.SIGHUP)}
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


@pytest.mark.parametrize("var", ["CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME"])
def test_no_coordinator_is_started_from_inside_an_agent_sandbox(monkeypatch, var):
    monkeypatch.setattr(cli.service, "healthy", lambda **_: False)
    monkeypatch.setattr(cli.service, "start", lambda **_: pytest.fail("must not start one"))
    monkeypatch.setenv(var, "1")
    assert cli.ensure_up() is False


def test_a_signal_that_arrives_while_the_command_is_started_ends_the_command(monkeypatch):
    """It used to end only `loadcap run`: the command ran on, with its cores and memory given back already."""
    import os
    import signal
    import subprocess
    replies = {"/sessions": {"session_id": "s_1"}, "/jobs": {"job_id": "j_1"}, "/leases": {"lease_id": "l_1", "status": "granted"}}
    procs, calls, real = [], [], subprocess.Popen

    def api(method, path, body=None, **kw):
        calls.append((method, path, [p.poll() for p in procs]))
        return replies.get(path, {})

    def popen(*a, **kw):
        procs.append(real(*a, **kw))
        os.kill(os.getpid(), signal.SIGTERM)            # before cmd_run even knows the process
        return procs[0]

    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(cli, "_keep_awake_while", lambda pid: None)
    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    try:
        assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", "sleep", "60"])) == 143
        assert ("DELETE", "/leases/l_1", [-signal.SIGTERM]) in calls        # given back once the command had ended
    finally:
        for s, h in handlers.items():
            signal.signal(s, h)
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()


def run_cli(*argv):
    with pytest.raises(SystemExit) as e:
        cli.main(list(argv))
    return e.value.code


@pytest.mark.parametrize("options", [(), ("--minutes", "5")])
def test_awake_rejects_a_missing_command_after_separator(monkeypatch, capsys, options):
    calls = []
    monkeypatch.setattr(cli, "keep_awake", lambda minutes: calls.append(("awake", minutes)))
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: calls.append(("popen", a)))
    assert run_cli("awake", *options, "--") == 2
    assert "loadcap awake: missing command after --" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("minutes", ["30", "0.5"])
def test_awake_number_points_to_minutes_flag(monkeypatch, capsys, minutes):
    calls = []
    monkeypatch.setattr(cli, "keep_awake", lambda m: calls.append(("awake", m)))
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: calls.append(("popen", a)))
    assert run_cli("awake", minutes) == 2
    assert "loadcap awake: to keep the machine awake for %s minutes: loadcap awake -m %s" % (minutes, minutes) in capsys.readouterr().err
    assert calls == []


def test_awake_separator_still_runs_numeric_command(monkeypatch):
    calls = []

    class Proc:
        pid = 123

        def wait(self):
            return 0

    monkeypatch.setattr(cli, "keep_awake", lambda m: pytest.fail("unexpected keep_awake"))
    monkeypatch.setattr(cli, "_inhibitor", lambda pid=None: None)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda cmd, **k: calls.append(cmd) or Proc())
    assert run_cli("awake", "--", "30") == 0
    assert calls == [["30"]]


@pytest.mark.parametrize("options,minutes", [((), 60), (("--minutes", "5"), 5)])
def test_awake_without_a_command_keeps_the_requested_hold(monkeypatch, capsys, options, minutes):
    calls = []
    monkeypatch.setattr(cli, "keep_awake", calls.append)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: pytest.fail("unexpected subprocess"))
    assert run_cli("awake", *options) == 0
    assert calls == [minutes]
    assert "kept awake for %g min" % minutes in capsys.readouterr().out


@pytest.mark.parametrize("minutes", ["0", "-0", "-5", "nan", "inf", "-inf", "1e400", "soon"])
@pytest.mark.parametrize("command", [(), ("--", "true")])
def test_awake_rejects_minutes_that_are_not_a_positive_number(monkeypatch, capsys, minutes, command):
    monkeypatch.setattr(cli, "keep_awake", lambda minutes: pytest.fail("a hold was started"))
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: pytest.fail("unexpected subprocess"))
    assert run_cli("awake", "--minutes=" + minutes, *command) == 2
    err = capsys.readouterr().err
    assert "--minutes" in err and minutes in err


@pytest.mark.parametrize("minutes,seconds", [("0.01", 1), ("0.5", 30), ("30", 1800)])
def test_awake_holds_for_at_least_one_second(tmp_path, monkeypatch, minutes, seconds):
    """0 seconds is "no limit" for caffeinate, so a very short time must not be rounded down to it."""
    asked = []
    monkeypatch.setattr(cli, "_awake_state", lambda: str(tmp_path / "awake.json"))
    monkeypatch.setattr(cli, "_inhibitor", lambda seconds=None, pid=None: asked.append(int(seconds)) or ["true"])
    assert run_cli("awake", "-m", minutes) == 0
    assert asked == [seconds]


@pytest.mark.parametrize("script,said", [("echo refused >&2; exit 1", "refused"),
                                           ("exit 3", "exited with code 3")])
def test_awake_says_so_when_the_inhibitor_refuses(tmp_path, monkeypatch, capsys, script, said):
    """systemd-inhibit refused over SSH used to be reported as "kept awake" anyway."""
    monkeypatch.setattr(cli, "_awake_state", lambda: str(tmp_path / "awake.json"))
    monkeypatch.setattr(cli, "_inhibitor", lambda seconds=None, pid=None: ["sh", "-c", script])
    assert run_cli("awake", "-m", "30") == 1
    out, err = capsys.readouterr()
    assert out == "" and "not kept awake" in err and said in err
    assert not (tmp_path / "awake.json").exists()


def test_a_refused_awake_leaves_an_older_hold_alone(tmp_path, monkeypatch, capsys):
    import subprocess
    old = subprocess.Popen(["sleep", "60"])
    try:
        state = {"pid": old.pid, "until": time.time() + 60, "since": time.time(), "cmd": "sleep"}
        (tmp_path / "awake.json").write_text(json.dumps(state))
        monkeypatch.setattr(cli, "_awake_state", lambda: str(tmp_path / "awake.json"))
        monkeypatch.setattr(cli, "_inhibitor",
                            lambda seconds=None, pid=None: ["sh", "-c", "echo refused >&2; exit 1"])
        assert run_cli("awake", "-m", "30") == 1
        assert "not kept awake" in capsys.readouterr().err
        assert json.loads((tmp_path / "awake.json").read_text()) == state
        assert old.poll() is None
    finally:
        old.terminate()
        old.wait()


def test_awake_hold_goes_on_after_loadcap_ends(tmp_path, monkeypatch, capsys):
    import os
    import signal
    monkeypatch.setattr(cli, "_awake_state", lambda: str(tmp_path / "awake.json"))
    monkeypatch.setattr(cli, "_inhibitor", lambda seconds=None, pid=None: ["sleep", "30"])
    assert run_cli("awake", "-m", "30") == 0
    assert "kept awake for 30 min" in capsys.readouterr().out
    pid = json.loads((tmp_path / "awake.json").read_text())["pid"]
    try:
        os.kill(pid, 0)         # still there, holding, after loadcap itself has ended
    finally:
        os.kill(pid, signal.SIGTERM)


def test_run_still_runs_the_command_when_the_data_folder_is_unusable(tmp_path, monkeypatch, capfd):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "file" / "lc"))
    assert run_cli("run", "--", "sh", "-c", "echo it ran; exit 3") == 3
    out, err = capfd.readouterr()
    assert out == "it ran\n" and "running the command directly" in err and str(tmp_path / "file" / "lc") in err


def test_run_still_runs_the_command_when_the_coordinator_cannot_store_it(monkeypatch, capfd):
    """A full disk: /health is fine, every write is a 500."""
    import urllib.error

    def api(method, path, *a, **k):
        raise urllib.error.HTTPError("u", 500, "x", {}, None)
    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    assert run_cli("run", "--", "echo", "it ran") == 0
    assert capfd.readouterr().out == "it ran\n"


def test_run_says_when_the_command_does_not_exist(monkeypatch, capfd):
    monkeypatch.setattr(cli, "ensure_up", lambda: False)
    assert run_cli("run", "--", "no-such-command-here") == 127
    assert "command not found: no-such-command-here" in capfd.readouterr().err


def test_another_program_on_the_port_is_named(monkeypatch, capsys):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Html(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>hello</html>")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Html)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("LOADCAP_PORT", str(srv.server_port))
        assert run_cli("status") == 1
        assert "port %d is in use by something that is not a loadcap" % srv.server_port in capsys.readouterr().err
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_agent_in_a_sandbox_is_told_about_the_sandbox(monkeypatch, capsys):
    monkeypatch.setenv("LOADCAP_PORT", "1")
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    assert run_cli("status") == 1 and "sandbox" in capsys.readouterr().err
    assert run_cli("start") == 1 and "sandbox" in capsys.readouterr().err


def test_a_bad_port_and_a_bare_loadcap_say_what_to_do(monkeypatch, capsys):
    assert run_cli() == 2 and "status" in capsys.readouterr().err
    monkeypatch.setenv("LOADCAP_PORT", "abc")
    assert run_cli("status") == 1 and "LOADCAP_PORT must be a port number" in capsys.readouterr().err


def test_init_does_not_offer_a_dashboard_that_is_not_there(home, monkeypatch, capsys):
    from loadcap import install
    monkeypatch.setattr(install, "install", lambda **k: False)
    assert run_cli("init") == 1
    out, err = capsys.readouterr()
    assert "Dashboard:" not in out and "not finished" in err
    assert run_cli("init", "--hooks") == 2 and "--agents" in capsys.readouterr().err


def test_status_shows_each_waiting_jobs_place_and_reason(monkeypatch, capsys):
    state = {
        "jobs": [
            {"id": "j_run", "state": "running", "pid": 4242, "label": "build 1"},
            {"id": "j_third", "state": "queued", "pid": None, "label": "build 3"},
            {"id": "j_second", "state": "queued", "pid": None, "label": "build 2"},
        ],
        "leases": [{"job_id": "j_third", "status": "queued"}, {"job_id": "j_second", "status": "queued"}],
        "queue": [
            {"job_id": "j_second", "position": 1, "reason": "waiting for memory to free up"},
            {"job_id": "j_third", "position": 2, "reason": "waiting for the jobs ahead of it"},
        ],
    }
    monkeypatch.setattr(cli, "api", lambda method, path: state)
    assert cli.cmd_status(None) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines() if line.startswith("  j_")}
    assert "build 1" in lines["j_run"] and "in the queue" not in lines["j_run"]
    assert "build 2 [number 1 in the queue, waiting for memory to free up]" in lines["j_second"]
    assert "build 3 [number 2 in the queue, waiting for the jobs ahead of it]" in lines["j_third"]


def test_status_keeps_each_job_on_one_line(monkeypatch, capsys):
    long_label = "x" * 200
    state = {
        "jobs": [
            {"id": "j_run", "state": "running", "pid": 123, "label": "build\nstep two", "reason": "a\tb"},
            {"id": "j_wait", "state": "queued", "pid": None, "label": long_label},
        ],
        "queue": [{"job_id": "j_wait", "position": 1, "reason": "waiting\r\nfor CPU"}],
    }
    monkeypatch.setattr(cli, "api", lambda method, path: state)
    assert cli.cmd_status(None) == 0
    rows = capsys.readouterr().out.split("Active jobs (2):\n")[1].splitlines()
    assert len(rows) == 2
    assert rows[0].endswith("build step two [a b]")
    assert rows[1].endswith(long_label + " [number 1 in the queue, waiting for CPU]")
    assert state["jobs"][0]["label"] == "build\nstep two"


def status_json(capsys):
    code = cli.cmd_status(cli.build_parser().parse_args(["status", "--json"]))
    return code, json.loads(capsys.readouterr().out)


def test_status_json_has_each_jobs_place_and_reason(monkeypatch, capsys):
    state = {
        "jobs": [
            {"id": "j_run", "state": "running", "pid": 4242, "label": "build\n1"},
            {"id": "j_second", "state": "starting", "pid": None, "label": "build 2"},
            {"id": "j_new", "state": "queued", "pid": None, "label": "build 3"},
            {"id": "j_paused", "state": "paused", "pid": 77, "label": "tests", "reason": "user"},
            {"id": "j_done", "state": "finished", "pid": None, "label": "lint"},
        ],
        "leases": [{"job_id": "j_second", "status": "queued"}, {"job_id": "j_new", "status": "queued"}],
        "queue": [{"job_id": "j_second", "position": 1, "reason": "waiting for CPU cores\t(16 of 18 in use)"},
                  {"job_id": "j_new", "position": 2, "reason": "waiting"}],
    }
    monkeypatch.setattr(cli, "api", lambda method, path: state)
    monkeypatch.setattr(cli.time, "gmtime", lambda at: time.struct_time((2026, 12, 28, 14, 5, 0, 0, 362, 0)))
    assert status_json(capsys) == (0, {
        "schema": 1, "snapshot_status": "fresh", "observed_at": "2026-12-28T14:05:00Z", "age_seconds": 0,
        "counts": {"running": 1, "queued": 2, "paused": 1},
        "jobs": [
            {"id": "j_run", "label": "build 1", "state": "running", "position": None, "reason": None},
            {"id": "j_second", "label": "build 2", "state": "queued", "position": 1,
             "reason": "waiting for CPU cores (16 of 18 in use)"},
            {"id": "j_new", "label": "build 3", "state": "queued", "position": 2, "reason": None},
            {"id": "j_paused", "label": "tests", "state": "paused", "position": None, "reason": "user"},
        ]})


def test_status_json_of_an_empty_queue(monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda method, path: {"jobs": [], "leases": [], "queue": []})
    code, out = status_json(capsys)
    assert code == 0 and out["snapshot_status"] == "fresh"
    assert out["counts"] == {"running": 0, "queued": 0} and out["jobs"] == []


@pytest.mark.parametrize("answer", [urllib.error.URLError("refused"), ConnectionResetError("reset"), socket.timeout("timed out"),
                                    json.JSONDecodeError("no JSON", "<html>", 0), {"hello": "I am another program"}, []])
def test_status_json_without_an_answer_is_not_an_empty_queue(answer, monkeypatch, capsys):
    def api(method, path):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(cli, "api", api)
    code, out = status_json(capsys)
    assert code == 1 and out.pop("error")
    assert out == {"schema": 1, "snapshot_status": "unavailable", "observed_at": None, "age_seconds": None}


@pytest.mark.parametrize(("text", "expected"), [
    ("4", 4.0), ("4G", 4.0), ("4g", 4.0), ("4GB", 4.0), ("4gb", 4.0),
    ("512M", 0.5), ("512m", 0.5), ("512MB", 0.5), ("512mb", 0.5),
    ("0", 0.0), ("0GB", 0.0),
])
def test_memory_flags_accept_gb_and_mb_units(text, expected):
    args = cli.build_parser().parse_args(["run", "--ram", text, "--vram", text, "--max-ram", text, "--", "x"])
    assert args.ram == expected and args.vram == expected and args.max_ram == expected


@pytest.mark.parametrize("flag", ["--ram", "--vram", "--max-ram"])
@pytest.mark.parametrize("bad", ["4TB", "lots", "-1", "-1GB", "nan", "inf"])
def test_memory_flags_reject_invalid_values(flag, bad, capsys):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["run", "%s=%s" % (flag, bad), "--", "x"])     # "--ram -1GB": argparse takes -1GB for an option
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "GB" in err and "512M" in err and "_gigabytes" not in err


@pytest.mark.parametrize("flag", ["--cpu", "--est"])
def test_non_memory_flags_still_reject_units(flag):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["run", flag, "4GB", "--", "x"])
    assert e.value.code == 2
