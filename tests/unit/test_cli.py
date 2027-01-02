import io
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error

import pytest

from loadcap import cli, external_cap, job_words, report, run_cmd, run_limits, run_memory, run_retry, sandbox_queue, service, system
from loadcap.core import settings_table


def run_cli(*argv):
    with pytest.raises(SystemExit) as e:
        cli.main(list(argv))
    return e.value.code


def test_run_cpu_and_ram_are_not_given_by_default():
    a = cli.build_parser().parse_args(["run", "--", "echo", "hi"])
    # None, not 2.0: "not given" must be told apart from a --cpu 2 the user typed,
    # so the per-command table can fill in only what was left out.
    assert (a.cpu, a.ram, a.approx_cpu, a.approx_ram, a.gpu) == (None, None, None, None, False)
    assert a.cmd[-2:] == ["echo", "hi"]


@pytest.mark.parametrize("option, value", [("--cpu", "-1"), ("--ram", "nan"),
                                             ("--vram", "inf"), ("--est", "-inf")])
def test_run_rejects_non_finite_or_negative_sizes_before_starting(monkeypatch, option, value):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: pytest.fail("the coordinator must not start"))
    assert run_cli("run", option, value, "--", "echo", "not started") == 2


def test_screen_command_is_gone():
    assert run_cli("screen", "shot") == 2


def test_version_flag(capsys):
    assert run_cli("--version") == 0
    assert "loadcap " in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGPIPE")
@pytest.mark.parametrize("unbuffered, code", [("", 0), ("1", 141)])         # (noticed at the end, or in the middle)
def test_no_complaint_when_nobody_reads_the_rest(tmp_path, unbuffered, code):
    """`loadcap agents show | head -1`"""
    r, w = os.pipe()
    os.close(r)
    p = subprocess.run([sys.executable, "-m", "loadcap", "agents", "show"], stdout=w, stderr=subprocess.PIPE, timeout=60,
                       env=dict(os.environ, HOME=str(tmp_path), PYTHONUNBUFFERED=unbuffered))
    os.close(w)
    assert (p.stderr, p.returncode) == (b"", code)


def test_sizes_on_says_that_it_is_on(monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: {"on": True, "sizes": []})
    assert run_cli("sizes", "on") == 0
    assert capsys.readouterr().out.startswith("learning is on: ")


def test_external_cap_reader(tmp_path):
    p = tmp_path / "cap.json"
    assert external_cap.read(str(p)) == (1.0, False)
    p.write_text('{"duty": 0.05, "bg": true, "expires": 9e12}')
    assert external_cap.read(str(p)) == (0.2, True)          # clamped to the floor
    p.write_text("not json")
    assert external_cap.read(str(p)) == (1.0, False)


def test_the_cpu_use_is_the_same_from_every_thread(monkeypatch):
    """The fast loop reads it in a pool of threads. psutil.cpu_percent says 0 in a new one."""
    from concurrent.futures import ThreadPoolExecutor
    from collections import namedtuple
    from loadcap import sysmon
    times, at = namedtuple("times", "user system idle"), {"busy": 0.0, "idle": 0.0}
    monkeypatch.setattr(sysmon.psutil, "cpu_times", lambda *a, **k: times(at["busy"], 0.0, at["idle"]))
    monkeypatch.setitem(sysmon._cpu, "times", times(0.0, 0.0, 0.0))
    for busy in (30, 60, 90):
        at["busy"], at["idle"] = at["busy"] + busy, at["idle"] + 100 - busy
        with ThreadPoolExecutor(1) as new_thread:
            assert new_thread.submit(sysmon.cpu_pct).result() == busy
    assert sysmon.cpu_pct() == 90           # (no time has passed)


def test_sysmon_sample_has_the_fields_the_guard_reads():
    from loadcap import sysmon
    s = sysmon.sample()
    for k in ("cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "pressure", "swap_used_mb", "swap_total_mb"):
        assert k in s
    assert s["pressure"] in ("normal", "warn", "critical")


def test_a_command_killed_by_a_signal_exits_128_plus_the_signal(monkeypatch):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)        # (no coordinator: the command runs directly)
    assert run_cli("run", "--", "sh", "-c", "kill -TERM $$") == 143
    assert run_cli("run", "--", "sh", "-c", "exit 42") == 42
    assert system.exit_code(-9) == 137 and system.exit_code(0) == 0


@pytest.fixture
def signals_restored():
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, system.SIGHUP)}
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

    monkeypatch.setattr(run_cmd, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", fake_api)
    return calls, lease


def _last_report(calls):
    return [b for m, p, b in calls if (m, p) == ("POST", "/jobs/j_1/state")][-1]


def test_run_interrupted_while_queued_finishes_the_job(monkeypatch, signals_restored):
    calls, _lease = _fake_coordinator(monkeypatch, "queued")

    def interrupted(_seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.time, "sleep", interrupted)

    with pytest.raises(KeyboardInterrupt):
        cli.cmd_run(cli.build_parser().parse_args(["run", "--", "echo", "hi"]))

    report = _last_report(calls)
    assert report["state"] == "finished" and report["exited"] is True and report["end_reason"] in ("cancelled", "refused")
    assert ("DELETE", "/leases/l_1", None) in calls and ("DELETE", "/sessions/s_1", None) in calls


@pytest.mark.parametrize("sig, ends", [(signal.SIGINT, KeyboardInterrupt), (signal.SIGTERM, SystemExit)])
def test_a_signal_that_comes_twice_still_leaves_the_queue(monkeypatch, signals_restored, sig, ends):
    """Under npm one Ctrl-C arrives twice, from the terminal and from npm. The entry stayed in the queue for some 10 s."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    calls, _lease = _fake_coordinator(monkeypatch, "queued")
    monkeypatch.setattr(run_cmd, "AGAIN_S", 600)
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: signal.raise_signal(sig))
    clean_up = run_cmd.Run.clean_up

    def again(self):
        signal.raise_signal(sig)
        clean_up(self)
    monkeypatch.setattr(run_cmd.Run, "clean_up", again)

    with pytest.raises(ends):
        cli.cmd_run(cli.build_parser().parse_args(["run", "--", "echo", "hi"]))

    assert _last_report(calls)["end_reason"] == "cancelled"
    assert ("DELETE", "/leases/l_1", None) in calls and ("DELETE", "/sessions/s_1", None) in calls


def test_run_refused_lease_finishes_the_job(monkeypatch, signals_restored):
    calls, _lease = _fake_coordinator(monkeypatch, "refused")

    assert run_cli("run", "--", "echo", "hi") == 1
    assert _last_report(calls) == {"state": "finished", "exited": True, "end_reason": "refused"}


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
    assert a.job_id == ["j_1"] and a.json is False
    assert cli.build_parser().parse_args(["stop", "j_1", "--json"]).json is True


def test_job_actions_print_one_line_for_people():
    stopped = {"job_id": "j_1", "state": "pausing", "desired": "paused", "reason": "user"}
    line = job_words.answer("stop", "j_1", stopped)
    assert line.startswith("j_1: stop requested (now stopping)") and "loadcap cancel j_1" in line
    assert job_words.answer("cancel", "j_1", {"job_id": "j_1", "state": "finished", "reason": "old"}) == "j_1: cancelled (now finished)"
    ending = {"job_id": "j_1", "state": "pausing", "desired": "paused", "reason": "user"}
    assert job_words.answer("cancel", "j_1", ending) == "j_1: cancel requested (now stopping)"
    off = job_words.answer("resume", "j_1", {"job_id": "j_1", "state": "needs_relaunch", "reason": "relaunch ... is off"})
    assert "needs_relaunch, relaunch ... is off" in off and "start the command again" in off


def test_bad_cap_and_fan_values_are_usage_errors(capsys):
    for argv in (["cap", "nope"], ["fan", "loud"]):
        assert run_cli(*argv) == 2
        err = capsys.readouterr().err
        assert err.startswith("loadcap %s: expected" % argv[0]) and "invalid literal" not in err, err


def test_a_cap_in_cores_is_sent_to_the_right_command(capsys):
    for value, more in (("4", ". For a limit of 4 cores for all jobs together: loadcap limits --cpu 4"), ("4%", ""), ("99", "")):
        assert run_cli("cap", value) == 2
        assert capsys.readouterr().err.endswith("from 10 to 95, or off (got %s)%s\n" % (value, more))


def test_every_command_stands_once_in_the_help_on_one_line_of_a_terminal(capsys):
    assert run_cli("--help") == 0
    out = capsys.readouterr().out
    listed = [l.split()[0] for l in out.split("Every day:")[1].splitlines() if l.startswith("  ")]
    assert sorted(listed) == sorted(cli.build_parser().commands)
    assert max(map(len, out.splitlines())) <= 80


def test_the_help_of_each_command_says_what_it_does_and_where_an_id_comes_from():
    for name, p in cli.build_parser().commands.items():
        text = p.format_help()
        assert p.description, name
        assert "job_id" not in text or "as `loadcap status` shows it" in text, name


def test_a_hook_typed_in_a_terminal_says_how_to_set_it_up_instead_of_waiting(monkeypatch, capsys):
    if system.refuse("hook_command"):       # (Windows: no dead end for somebody with Cursor)
        assert run_cli("hook", "cursor", "--write") == 2
        assert "loadcap agents install --cursor ." in capsys.readouterr().err
        return
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)
    assert run_cli("hook", "cursor") == 2
    assert "loadcap hook cursor --write" in capsys.readouterr().err


@pytest.mark.parametrize("agent, command", [
    ("claude", "loadcap agents install --claude --hooks"),
    ("codex", "loadcap agents install --codex --hooks"),
    ("gemini", "gemini extensions install https://github.com/Ibrahem-al/loadcap"),
    (" Claude ", "loadcap agents install --claude --hooks"),
])
def test_a_hook_for_claude_codex_or_gemini_says_how_to_set_it_up(capsys, agent, command):
    assert run_cli("hook", agent, "--write") == 2
    assert command in capsys.readouterr().err


def test_hook_keeps_its_choices_and_unknown_agent_error(capsys):
    assert run_cli("hook", "vim", "--write") == 2
    assert "invalid choice: 'vim'" in capsys.readouterr().err
    assert run_cli("hook", "--help") == 0
    out = capsys.readouterr().out
    assert not any(name in out for name in ("claude", "codex", "gemini"))


def test_what_zero_means_is_said_once(capsys):
    """And it is true: the parser takes it, and `Limit` and the others treat it as none (their own tests)."""
    args = cli.build_parser().parse_args(["run", "--cpu", "0", "--ram", "0", "--max-cpu", "0", "--max-ram", "0", "--max-wait", "0", "--disk", "0", "x"])
    assert not any((args.cpu, args.ram, args.max_cpu, args.max_ram, args.max_wait, args.disk)) and args.cpu is not None
    assert run_cli("run", "--help") == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "0 means none. --cpu 0 and --ram 0 ask for nothing" in out and "0: no limit" not in out


def test_http_errors_show_the_coordinators_message():
    for code, body, text in ((400, b'{"error":"cpu_cap_pct must be 0 (off)"}', "cpu_cap_pct must be 0 (off)"),
                             (502, b"<html>oops</html>", "HTTP 502: <html>oops</html>")):
        assert run_retry.http_error_text(urllib.error.HTTPError("u", code, "Bad", {}, io.BytesIO(body))) == text


def test_ensure_up_never_starts_a_coordinator_for_someone_elses_url(monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **k: False)
    monkeypatch.setattr(service, "start", lambda **k: "started")
    monkeypatch.setattr(service, "port", lambda: 7777)
    monkeypatch.setattr(service, "port_busy", lambda: False)
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:77770")
    assert run_cmd.ensure_up() is False
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:7777/")
    assert run_cmd.ensure_up() == "started"


def test_default_ram_headroom_scales_with_the_machine():
    from loadcap.core.config import default_ram_headroom_gb as d
    assert [d(t) for t in (7, 8, 16, 32, 64, 128)] == [1.5, 1.5, 2.4, 4.8, 8.0, 8.0]
    assert d(None) == 8.0 and d(0) == 8.0


def test_a_container_or_server_with_little_memory_takes_jobs(tmp_path):
    """With 1.5 GB kept free, all were refused where there is 1 GB, and with 2 GB the first run of a command waited half a minute."""
    from loadcap.core import Core
    from loadcap.core.config import default_ram_headroom_gb as d
    from loadcap.db import DB
    assert [d(t) for t in (0.5, 1, 2, 3, 4, 5)] == [0.2, 0.4, 0.8, 1.2, 1.5, 1.5]
    c = Core(DB(str(tmp_path / "s.db")))
    for total, ram in ((1.0, 0.5), (1.5, 0.5), (2.0, 1.0)):
        c.mac = dict(c.mac, ram_total_gb=total, ram_available_gb=total - 0.06, cores=2, pressure="normal")
        got = c.check_lease({"cpu_cores": 1, "ram_gb": ram})
        assert got["status"] == "granted", got
        guess = {"id": "l", "job_id": None, "backend": "mac", "cpu_cores": 2, "ram_gb": 2, "guessed": "cpu_cores,ram_gb"}
        c.fit_guess(guess, [])          # (the first run of a command: cut to what is free, so that it starts at once)
        assert ram - 0.05 <= guess["ram_gb"] <= total - 0.06 - d(total), (total, guess)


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


@pytest.mark.parametrize("var, value", [("CODEX_SANDBOX_NETWORK_DISABLED", "1"), ("SANDBOX_RUNTIME", "1"), ("SANDBOX", "sandbox-exec")])
def test_no_coordinator_is_started_from_inside_an_agent_sandbox(monkeypatch, var, value):
    monkeypatch.setattr(cli.service, "healthy", lambda **_: False)
    monkeypatch.setattr(cli.service, "start", lambda **_: pytest.fail("must not start one"))
    monkeypatch.setenv(var, value)
    assert run_cmd.ensure_up() is False


def test_a_signal_that_arrives_while_the_command_is_started_ends_the_command(monkeypatch, signals_restored):
    """It used to end only `loadcap run`: the command ran on, with its cores and memory given back already."""
    replies = {"/sessions": {"session_id": "s_1"}, "/jobs": {"job_id": "j_1"}, "/leases": {"lease_id": "l_1", "status": "granted"}}
    procs, calls, real = [], [], subprocess.Popen

    def api(method, path, body=None, **kw):
        calls.append((method, path, [p.poll() for p in procs]))
        return [] if (method, path) == ("GET", "/leases") else replies.get(path, {})

    def popen(*a, **kw):
        p = real(*a, **kw)
        if a[0][0] != "sleep":                          # (the guard: run_guard.py)
            return p
        procs.append(p)
        os.kill(os.getpid(), signal.SIGTERM)            # before cmd_run even knows the process
        return p

    monkeypatch.setattr(run_cmd, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(run_cmd, "_keep_awake_while", lambda pid: None)
    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    try:
        assert run_cli("run", "--", "sleep", "60") == 143
        assert ("DELETE", "/leases/l_1", [-signal.SIGTERM]) in calls        # given back once the command had ended
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()


# ------------------------------------------------------------------------------------------------------------ awake
@pytest.fixture
def held_by(tmp_path, monkeypatch):
    """held_by(command): it takes the place of caffeinate. -> (the file about the hold, the seconds that were asked for)"""
    file, asked = tmp_path / "awake.json", []
    monkeypatch.setattr(cli, "_awake_state", lambda: str(file))

    def f(*command):
        monkeypatch.setattr(cli, "_inhibitor", lambda seconds=None, pid=None: asked.append(seconds) or list(command))
        return file, asked
    return f


@pytest.mark.parametrize("options, said", [(o + ("--",), ["loadcap awake: missing command after --"]) for o in ((), ("--minutes", "5"))] + [
    ((m,), ["loadcap awake: to keep the machine awake for %s minutes: loadcap awake -m %s" % (m, m)]) for m in ("30", "0.5")] + [
    (("--minutes=" + m,) + command, ["--minutes", m]) for m in ("0", "-0", "-5", "nan", "inf", "-inf", "1e400", "soon")
    for command in ((), ("--", "true"))])
def test_awake_asked_wrongly_starts_nothing(monkeypatch, capsys, options, said):
    monkeypatch.setattr(cli, "keep_awake", lambda minutes: pytest.fail("a hold was started"))
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: pytest.fail("unexpected subprocess"))
    assert run_cli("awake", *options) == 2
    err = capsys.readouterr().err
    assert all(s in err for s in said), err


def test_awake_separator_still_runs_numeric_command(monkeypatch):
    calls = []

    class Proc:
        pid = 123

        def wait(self, timeout=None):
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


@pytest.mark.parametrize("minutes,seconds", [("0.01", 1), ("0.5", 30), ("30", 1800)])
def test_awake_holds_for_at_least_one_second(held_by, minutes, seconds):
    """0 seconds is "no limit" for caffeinate, so a very short time must not be rounded down to it."""
    _, asked = held_by("true")
    assert run_cli("awake", "-m", minutes) == 0
    assert list(map(int, asked)) == [seconds]


def test_awake_says_why_a_command_did_not_start(capsys):
    assert run_cli("awake", "--", "no-such-command-here") == 127
    assert capsys.readouterr().err == "loadcap awake: command not found: no-such-command-here\n"


@pytest.mark.parametrize("script,said", [("echo Failed to inhibit: Access denied >&2; exit 1", "Failed to inhibit: Access denied"),
                                         ("exit 3", "sh exited with code 3")])
def test_awake_says_so_when_the_inhibitor_refuses(held_by, capsys, script, said):
    """systemd-inhibit, refused over SSH, used to be reported as "kept awake" anyway."""
    file, _ = held_by("sh", "-c", script)
    assert run_cli("awake", "-m", "30") == 1
    out, err = capsys.readouterr()
    assert out == "" and "not kept awake: " + said in err and not file.exists()
    assert run_cli("awake", "--", "sh", "-c", "sleep 1; exit 3") == 3
    assert "not kept awake: " in capsys.readouterr().err


@pytest.mark.parametrize("seconds, longer", [(3600, True), (303, False), (300, False)])
def test_awake_reports_an_existing_longer_hold(tmp_path, monkeypatch, capsys, seconds, longer):
    path = tmp_path / "awake.json"
    state = {"pid": 1, "until": time.time() + seconds}
    path.write_text(json.dumps(state))
    monkeypatch.setattr(cli, "_awake_state", lambda: str(path))
    monkeypatch.setattr(cli, "_holder", lambda: state)
    monkeypatch.setattr(cli, "_inhibitor", lambda **kwargs: pytest.fail("unexpected new hold"))

    assert run_cli("awake", "-m", "5") == 0
    out = capsys.readouterr().out
    if longer:
        assert "60 min left" in out and "loadcap awake --off" in out
        assert "kept awake for 5 min" not in out
    else:
        assert out.startswith("kept awake for 5 min")
    assert json.loads(path.read_text()) == state


@pytest.mark.parametrize(
    "holder, said",
    [({}, "keep-awake was off already\n"), ({"pid": 1}, "keep-awake released\n")],
)
def test_awake_off_reports_whether_a_hold_existed(tmp_path, monkeypatch, capsys, holder, said):
    path = tmp_path / "awake.json"
    path.write_text("{}")
    ended = []
    monkeypatch.setattr(cli.system, "refuse", lambda feature: None)
    monkeypatch.setattr(cli, "_awake_state", lambda: str(path))
    monkeypatch.setattr(cli, "_holder", lambda: holder)
    monkeypatch.setattr(cli, "_end_holder", lambda state: ended.append(state) or True)

    assert run_cli("awake", "--off") == 0
    assert capsys.readouterr().out == said
    assert ended == [holder] and not path.exists()


def test_a_refused_awake_leaves_an_older_hold_alone(held_by, capsys):
    old = subprocess.Popen(["sleep", "60"])
    try:
        file, _ = held_by("sh", "-c", "echo refused >&2; exit 1")
        state = {"pid": old.pid, "until": time.time() + 60, "since": time.time(), "cmd": "sleep"}
        file.write_text(json.dumps(state))
        assert run_cli("awake", "-m", "30") == 1
        assert "not kept awake" in capsys.readouterr().err
        assert json.loads(file.read_text()) == state and old.poll() is None
    finally:
        old.terminate()
        old.wait()


def test_awake_ends_no_program_that_has_got_the_number_of_an_older_hold():
    """A longer hold ends the older one only after it has started. That one may have run out meanwhile, and its number be another program's."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        cli._end_holder({"pid": other.pid, "cmd": "caffeinate"})
        with pytest.raises(subprocess.TimeoutExpired):
            other.wait(1)
    finally:
        other.kill()
        other.wait()


def test_awake_off_does_not_say_released_when_it_may_not_end_the_hold(tmp_path, monkeypatch, capsys):
    """One that was started as administrator, and --off in an ordinary terminal."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "the hold"])
    file = tmp_path / "awake.json"
    file.write_text(json.dumps({"pid": other.pid, "until": time.time() + 60, "cmd": "the hold"}))
    monkeypatch.setattr(cli, "_awake_state", lambda: str(file))

    def refused(_pid, _signal):
        raise PermissionError(13, "Access is denied")
    try:
        with monkeypatch.context() as m:
            m.setattr(cli.os, "kill", refused)
            assert run_cli("awake", "--off") == 1
        out, err = capsys.readouterr()
        assert out == "" and "still kept awake" in err and file.exists()
        assert run_cli("awake", "--off") == 0 and other.wait(10) is not None
        assert "released" in capsys.readouterr().out and not file.exists()
    finally:
        other.kill()
        other.wait()


def test_awake_hold_goes_on_after_loadcap_ends(held_by, capsys):
    file, _ = held_by("sleep", "30")
    assert run_cli("awake", "-m", "30") == 0
    assert "kept awake for 30 min" in capsys.readouterr().out
    pid = json.loads(file.read_text())["pid"]
    try:
        os.kill(pid, 0)         # still there, holding, after loadcap itself has ended
    finally:
        os.kill(pid, signal.SIGTERM)


# -------------------------------------------------------------------------------------------- what can be in the way
def test_run_still_runs_the_command_when_the_data_folder_is_unusable(tmp_path, monkeypatch, capfd):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "file" / "lc"))
    assert run_cli("run", "--", "sh", "-c", "echo it ran; exit 3") == 3
    out, err = capfd.readouterr()
    assert out == "it ran\n" and "running the command directly" in err and str(tmp_path / "file" / "lc") in err


@pytest.mark.skipif(os.name == "nt", reason="its command is written for sh")
@pytest.mark.parametrize("stderr", ["nobody reads", "full", "closed"])
def test_run_runs_the_command_when_its_own_lines_cannot_be_written(tmp_path, stderr):
    r, w = os.pipe()
    if stderr == "full":
        os.set_blocking(w, False)
        with pytest.raises(BlockingIOError):
            while True:
                os.write(w, b"x" * 4096)
    else:
        os.close(r)
    line = 'exec "$@"' + (" 2>&-" if stderr == "closed" else "")
    p = subprocess.run(["sh", "-c", line, "sh", sys.executable, "-m", "loadcap", "run", "--", "sh", "-c", "echo ran; exit 7"],
                       stdout=subprocess.PIPE, stderr=w, env=dict(os.environ, LOADCAP_NO_START="1", LOADCAP_HOME=str(tmp_path),
                                                                             PYTHONPATH=os.path.dirname(os.path.dirname(cli.__file__))))
    os.close(w)
    if stderr == "full":
        os.close(r)
    assert (p.returncode, p.stdout) == (7, b"ran\n")


def test_cd_behind_run_starts_nothing(capsys):
    """macOS has a program named cd: it did nothing and succeeded, so `loadcap run -- cd web && npm run build` built in the wrong folder."""
    assert run_cli("run", "--", "cd", "web") == 2
    assert "cd web && loadcap run -- <command>" in capsys.readouterr().err


def test_a_file_name_that_is_not_utf8_can_be_told_to_the_coordinator(monkeypatch):
    """It answered 'bad input', and the command was not run."""
    sent = []
    monkeypatch.setattr(service, "urlopen", lambda req, timeout: sent.append(req.data) or io.BytesIO(b"{}"))
    cli.api("POST", "/jobs", {"label": "cat caf\udce9 \U0001f600"})
    assert json.loads(sent[0].decode("utf-8")) == {"label": "cat caf? \U0001f600"}
    limit = run_memory.Limit(None, None, ["cat"], run_limits.Cpu(None, None, None), None)
    assert limit.resume(["cat", "caf\udce9"]) == {} and limit.resume(["cat", "caf\xe9"])["resume_cmd"]
    if os.name != "nt":
        assert sandbox_queue.encode(1, 1, {"label": "caf\udce9"}) == sandbox_queue.encode(1, 1, {"label": "caf?"})


def test_run_still_runs_the_command_when_the_coordinator_cannot_store_it(monkeypatch, capfd):
    """A full disk: /health is fine, every write is a 500."""

    def api(method, path, *a, **k):
        if method == "GET":
            return []
        raise urllib.error.HTTPError("u", 500, "x", {}, None)
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    assert run_cli("run", "--", "echo", "it ran") == 0
    assert capfd.readouterr().out == "it ran\n"


def test_run_says_when_the_command_does_not_exist(monkeypatch, capfd):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(service, "problem", "")         # (another test may have left its words there)
    assert run_cli("run", "--", "no-such-command-here") == 127
    assert "command not found: no-such-command-here" in capfd.readouterr().err
    assert run_cli("run", "--", "NO_SUCH=secret", "true") == 127
    err = capfd.readouterr().err
    assert "(%s)" % system.ENV_HINT.format("NO_SUCH") in err and "secret" not in err.split("(")[1]


@pytest.mark.skipif(system.WINDOWS, reason="Windows keeps a folder that a process is in")
def test_a_deleted_folder_is_named_as_the_reason(tmp_path, monkeypatch, capfd):
    """As when an agent removes the worktree that a terminal is in."""
    _fake_coordinator(monkeypatch, "granted")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "gone").mkdir()
    os.chdir(str(tmp_path / "gone"))
    (tmp_path / "gone").rmdir()
    assert run_cli("project") == 1
    out, err = capfd.readouterr()
    assert out == "" and "the current folder has been deleted: cd to another one" in err and "loadcap start" not in err


def test_a_mistyped_option_shows_the_options_of_the_command(monkeypatch, capsys):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: pytest.fail("the coordinator must not start"))
    assert run_cli("run", "--memory", "4", "--", "echo", "hi") == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: loadcap run ") and "--ram" in err
    assert err.endswith("loadcap run: error: unrecognized arguments: --memory\n")


@pytest.mark.parametrize("words", [("pause", "next build"), ("cancel", "build"), ("priority", "next build", "1")])
def test_a_jobs_name_is_not_taken_for_its_id(monkeypatch, capsys, words):
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("nothing to ask for"))
    assert run_cli(*words) == 2
    assert "expected the id of a job, as `loadcap status` shows it (got '%s')" % words[1] in capsys.readouterr().err
    assert cli.build_parser().parse_args(["pause", " j_12ab "]).job_id == ["j_12ab"]


def test_job_actions_accept_multiple_deduplicated_ids(monkeypatch, capsys):
    import urllib.error
    calls = []

    def fake_act(api_fn, action, jid):
        calls.append((action, jid))
        if jid == "j_deadbeef":
            raise urllib.error.HTTPError("http://x", 404, "not found", {}, io.BytesIO(b'{"error":"unknown job j_deadbeef"}'))
        return "%s: %s ok" % (jid, action)

    monkeypatch.setattr(cli.job_words, "full_job_id", lambda api_fn, jid: jid)
    monkeypatch.setattr(cli.job_words, "act", fake_act)

    assert run_cli("cancel", "j_1", "j_deadbeef", "j_1", "j_2") == 1
    out = capsys.readouterr()
    assert calls == [("cancel", "j_1"), ("cancel", "j_deadbeef"), ("cancel", "j_2")]
    assert out.out.splitlines() == ["j_1: cancel ok", "j_2: cancel ok"]
    assert out.err.startswith("loadcap: unknown job j_deadbeef")

    # --json with multiple ids is a usage error (exit 2).
    calls.clear()
    assert run_cli("cancel", "j_1", "j_2", "--json") == 2
    assert calls == []
    assert "--json takes one job id" in capsys.readouterr().err

    # Coordinator unreachable: stop after printing once.
    def fake_down(api_fn, action, jid):
        calls.append((action, jid))
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cli.job_words, "act", fake_down)
    monkeypatch.setattr(cli.service, "port_busy", lambda: False)
    assert run_cli("pause", "j_1", "j_2") == 1
    err = capsys.readouterr().err
    assert calls == [("pause", "j_1")]
    assert err.count("cannot reach the coordinator") == 1


def test_several_job_ids_mean_what_they_meant_at_the_start(monkeypatch, capsys):
    """A beginning that fits two jobs ends neither, although only one is left after the id before it."""
    import urllib.error
    jobs, asked = {}, []

    def api(method, path, body=None, timeout=10):
        if path == "/state":
            return {"jobs": [{"id": jid, "state": state} for jid, state in jobs.items()]}
        if method == "GET":
            raise urllib.error.URLError("only words the answer")
        jid, action = path.split("/")[2:]
        asked.append((action, jid))
        jobs[jid] = "finished"
        return {"job_id": jid, "state": "finished"}
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(cli.service, "port_busy", lambda: False)
    first, other = "j_ab1111111111", "j_ac2222222222"
    for words, code, err in ((("j_ab", "j_a"), 1, "loadcap: j_a matches several jobs: %s, %s\n" % (first, other)),
                             (("j_ab", "j_ab1", first), 0, "")):        # (one job, written in three ways)
        jobs.update({first: "running", other: "running"})
        del asked[:]
        assert run_cli("cancel", *words) == code
        assert asked == [("cancel", first)] and capsys.readouterr().err == err


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_pause_without_a_job_names_all(action, capsys):
    assert run_cli(action) == 2
    assert "loadcap %s ID, or all of them: loadcap %s --all" % (action, action) in capsys.readouterr().err


def test_pause_and_resume_all(monkeypatch, capsys):
    calls = []
    answers = {}

    def fake_api(method, path, body=None):
        calls.append((method, path))
        return answers[path]

    monkeypatch.setattr(cli, "api", fake_api)

    answers["/pause-all"] = {"ok": True, "jobs": 6, "direct": 0}
    assert run_cli("pause", "--all") == 0
    assert capsys.readouterr().out.splitlines() == ["pause requested for 6 jobs"]

    answers["/pause-all"] = {"ok": True, "jobs": 2, "direct": 1}
    assert run_cli("pause", "--all") == 0
    assert capsys.readouterr().out.splitlines() == [
        "pause requested for 2 jobs",
        "1 job running without the queue: not paused",
    ]

    answers["/pause-all"] = {"ok": True, "jobs": 0, "direct": 0}
    assert run_cli("pause", "--all") == 0
    assert capsys.readouterr().out.splitlines() == ["no job to pause"]

    answers["/resume-all"] = {"ok": True, "jobs": 6}
    assert run_cli("resume", "--all") == 0
    assert capsys.readouterr().out.splitlines() == ["resume requested for 6 jobs"]

    answers["/resume-all"] = {"ok": True, "jobs": 0}
    assert run_cli("resume", "--all") == 0
    assert capsys.readouterr().out.splitlines() == ["no job to resume"]

    answers["/pause-all"] = {"ok": True, "jobs": 3, "direct": 1}
    assert run_cli("pause", "--all", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "jobs": 3, "direct": 1}

    assert calls == [
        ("POST", "/pause-all"),
        ("POST", "/pause-all"),
        ("POST", "/pause-all"),
        ("POST", "/resume-all"),
        ("POST", "/resume-all"),
        ("POST", "/pause-all"),
    ]

    # Usage errors: --all with an id, --json with neither, and --all on destructive actions.
    calls.clear()
    for bad in (["pause", "--all", "j_1"], ["resume", "--all", "j_1"], ["pause", "--json"], ["stop", "--all"]):
        assert run_cli(*bad) == 2
        capsys.readouterr()
    assert calls == []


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


def test_init_rejects_unknown_agents_before_installing(monkeypatch, capsys):
    from loadcap import install
    monkeypatch.setattr(install, "install", lambda **k: pytest.fail("must not install with an unknown agent"))
    assert run_cli("init", "--agents", "codex,cladue") == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err == "loadcap init: unknown agent(s): cladue (choose from codex, claude, gemini)\n"


@pytest.mark.parametrize("refusal", [None, "Hooks are unavailable on Windows."])
def test_init_suggests_hook_commands_before_installing(monkeypatch, capsys, refusal):
    from loadcap import install
    monkeypatch.setattr(install, "install", lambda **k: pytest.fail("must not install with an unknown agent"))
    monkeypatch.setattr(cli.system, "refuse", lambda feature: refusal if feature == "hook_command" else None)
    assert run_cli("init", "--agents", "cursor,cladue,cline,cursor") == 2
    out, err = capsys.readouterr()
    assert out == ""
    expected = "loadcap init: unknown agent(s): cursor, cladue, cline, cursor (choose from codex, claude, gemini)\n"
    if refusal:
        expected += refusal + "\n"
    else:
        expected += "cursor has a command of its own: loadcap hook cursor --write\n"
        expected += "cline has a command of its own: loadcap hook cline --write\n"
    assert err == expected


def test_init_does_not_offer_a_dashboard_that_is_not_there(home, monkeypatch, capsys):
    from loadcap import install
    monkeypatch.setattr(install, "install", lambda **k: False)
    assert run_cli("init") == 1
    out, err = capsys.readouterr()
    assert "Dashboard:" not in out and "not finished" in err
    assert run_cli("init", "--hooks") == 2 and "--agents" in capsys.readouterr().err


def status(monkeypatch, state):
    """`loadcap status` when the coordinator answers this"""
    monkeypatch.setattr(cli, "api", lambda method, path: state)
    return cli.cmd_status(None)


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
    assert status(monkeypatch, state) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines() if line.startswith("  j_")}
    assert "build 1" in lines["j_run"] and "in the queue" not in lines["j_run"]
    assert "build 2 [number 1 in the queue, waiting for memory to free up]" in lines["j_second"]
    assert "build 3 [number 2 in the queue, waiting for the jobs ahead of it]" in lines["j_third"]


def test_status_names_the_folder_where_jobs_share_a_name(monkeypatch, capsys):
    """Four agents build in four worktrees: whose build is to be stopped?"""
    jobs = [("j_1", "go build", "/w/main"), ("j_2", "go build", "/w/agent-b"), ("j_3", "lint", "/w/agent-b")]
    assert status(monkeypatch, {"jobs": [{"id": i, "state": "running", "pid": 1, "label": n, "cwd": d} for i, n, d in jobs]}) == 0
    out = capsys.readouterr().out
    assert "  go build in main\n" in out and "  go build in agent-b\n" in out and "  lint\n" in out
    jobs = [{"id": i, "state": "running", "pid": 1, "label": "npm test", "cwd": "/w/%s/packages/web" % i} for i in ("j_a", "j_b")]
    assert status(monkeypatch, {"jobs": jobs}) == 0
    out = capsys.readouterr().out
    assert "  npm test in j_a/packages/web\n" in out and "  npm test in j_b/packages/web\n" in out


def test_status_says_how_much_a_waiting_job_needs(monkeypatch, capsys):
    """"4 of your cap of 8 asked for" alone looks as if there were room."""
    def line(reason):
        assert status(monkeypatch, {
            "jobs": [{"id": "j_wait", "state": "queued", "pid": None, "label": "cargo test"}],
            "leases": [{"job_id": "j_wait", "status": "queued", "cpu_cores": 8.0, "ram_gb": 4.0}],
            "queue": [{"job_id": "j_wait", "position": 1, "reason": reason}]}) == 0
        return next(x for x in capsys.readouterr().out.splitlines() if "j_wait" in x)
    for reason in ("waiting for CPU cores (4 of your cap of 8 asked for)", "waiting for RAM (3.0 of your cap of 6 GB asked for)",
                   "would leave 3.6 GB free, under the 8 GB headroom"):
        assert line(reason).endswith("cargo test [number 1 in the queue, %s, needs 8 cores and 4 GB]" % reason)
    assert "needs" not in line("waiting for the slot db, held by 'tests'") + line("waiting")


def test_status_keeps_each_job_on_one_line(monkeypatch, capsys):
    long_label = "x" * 200
    state = {
        "jobs": [
            {"id": "j_run", "state": "running", "pid": 123, "label": "build\nstep two", "reason": "a\tb"},
            {"id": "j_wait", "state": "queued", "pid": None, "label": long_label},
        ],
        "queue": [{"job_id": "j_wait", "position": 1, "reason": "waiting\r\nfor CPU"}],
    }
    assert status(monkeypatch, state) == 0
    rows = capsys.readouterr().out.split("Active jobs (2):\n")[1].splitlines()
    assert len(rows) == 3 and rows[2] == "Jobs: 1 running, 1 waiting"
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
            {"id": "j_done", "state": "finished", "pid": 78, "label": "lint", "cwd": "/w", "end_reason": "failed", "reason": "exit code 1", "waiter_pid": 77},
        ],
        "leases": [{"job_id": "j_second", "status": "queued"}, {"job_id": "j_new", "status": "queued"}],
        "queue": [{"job_id": "j_second", "position": 1, "reason": "waiting for CPU cores\t(16 of 18 asked for)"},
                  {"job_id": "j_new", "position": 2, "reason": "waiting"}],
    }
    monkeypatch.setattr(cli, "api", lambda method, path: state)
    monkeypatch.setattr(cli.time, "gmtime", lambda at: time.struct_time((2026, 12, 28, 14, 5, 0, 0, 362, 0)))
    assert status_json(capsys) == (0, {
        "schema": 1, "snapshot_status": "fresh", "observed_at": "2026-12-28T14:05:00Z", "age_seconds": 0,
        "counts": {"running": 1, "queued": 2, "paused": 1},
        "ended": [{"id": "j_done", "label": "lint", "cwd": "/w", "result": "failed", "started": True, "reason": "exit code 1", "ended_at": None}],
        "jobs": [dict(job, cwd=None, max_cpu=None, max_ram=None, unwaited=None, since=None) for job in [
            {"id": "j_run", "label": "build 1", "state": "running", "position": None, "reason": None},
            {"id": "j_paused", "label": "tests", "state": "paused", "position": None, "reason": "user"},
            {"id": "j_second", "label": "build 2", "state": "queued", "position": 1,
             "reason": "waiting for CPU cores (16 of 18 asked for)"},
            {"id": "j_new", "label": "build 3", "state": "queued", "position": 2, "reason": None},
        ]]})


@pytest.mark.parametrize("job, leases, expected_state, expected_since", [
    # running: started_at only
    ({"id": "j_1", "state": "running", "pid": 10, "label": "a", "started_at": 60}, [], "running", "1970-01-01T00:01:00Z"),
    # running: running_since later than started_at (resumed after pause)
    ({"id": "j_1", "state": "running", "pid": 10, "label": "a", "started_at": 60, "running_since": 120}, [],
     "running", "1970-01-01T00:02:00Z"),
    # running: running_since earlier than started_at
    ({"id": "j_1", "state": "running", "pid": 10, "label": "a", "started_at": 120, "running_since": 60}, [],
     "running", "1970-01-01T00:02:00Z"),
    # running: started_at missing or None (running_since alone is set at job creation, not start)
    ({"id": "j_1", "state": "running", "pid": 10, "label": "a", "running_since": 120}, [], "running", None),
    ({"id": "j_1", "state": "running", "pid": 10, "label": "a", "started_at": None, "running_since": None}, [], "running", None),
    # queued: lease waiting_since wins over lease created_at and job created_at
    ({"id": "j_1", "state": "queued", "pid": None, "label": "a", "created_at": 30},
     [{"job_id": "j_1", "status": "queued", "waiting_since": 180, "created_at": 90}], "queued", "1970-01-01T00:03:00Z"),
    # queued: falls back to lease created_at when waiting_since is missing/None
    ({"id": "j_1", "state": "queued", "pid": None, "label": "a", "created_at": 30},
     [{"job_id": "j_1", "status": "queued", "waiting_since": None, "created_at": 90}], "queued", "1970-01-01T00:01:30Z"),
    # queued: falls back to job created_at when lease has neither waiting_since nor created_at
    ({"id": "j_1", "state": "queued", "pid": None, "label": "a", "created_at": 30},
     [{"job_id": "j_1", "status": "queued"}], "queued", "1970-01-01T00:00:30Z"),
    # queued: falls back to job created_at when no queued lease is present
    ({"id": "j_1", "state": "queued", "pid": None, "label": "a", "created_at": 45},
     [{"job_id": "j_1", "status": "granted", "waiting_since": 999, "created_at": 888}], "queued", "1970-01-01T00:00:45Z"),
    # queued via _active_jobs even though job's raw state is "running"
    ({"id": "j_1", "state": "running", "pid": None, "label": "a", "started_at": 500, "running_since": 600, "created_at": 30},
     [{"job_id": "j_1", "status": "queued", "waiting_since": 240, "created_at": 90}], "queued", "1970-01-01T00:04:00Z"),
    # queued: all timestamps missing/None
    ({"id": "j_1", "state": "queued", "pid": None, "label": "a", "created_at": None},
     [{"job_id": "j_1", "status": "queued", "waiting_since": None, "created_at": None}], "queued", None),
    # paused and other states: always None
    ({"id": "j_1", "state": "paused", "pid": 10, "label": "a", "started_at": 60, "running_since": 120, "created_at": 30},
     [{"job_id": "j_1", "status": "queued", "waiting_since": 180, "created_at": 90}], "paused", None),
    ({"id": "j_1", "state": "starting", "pid": None, "label": "a", "started_at": 60, "created_at": 30}, [], "starting", None),
])
def test_status_json_since(monkeypatch, capsys, job, leases, expected_state, expected_since):
    monkeypatch.setattr(cli, "api", lambda method, path: {"jobs": [job], "leases": leases, "queue": []})
    code, out = status_json(capsys)
    assert code == 0 and len(out["jobs"]) == 1
    assert out["jobs"][0]["state"] == expected_state
    assert out["jobs"][0]["since"] == expected_since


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


@pytest.mark.parametrize(("text", "expected"), [
    ("1TB", 1024), ("1T", 1024), ("1tb", 1024), ("0.5 TB", 512), ("10GB", 10), ("512MB", 0.5),
])
def test_disk_flags_accept_space_units(text, expected):
    parser = cli.build_parser()
    assert parser.parse_args(["run", "--disk", text, "--", "x"]).disk == expected
    assert parser.parse_args(["limits", "--keep-disk", text]).keep_disk == expected


@pytest.mark.parametrize("bad", ["TB", "1PB", "-1TB"])
def test_disk_flags_show_tb_example_on_error(bad, capsys):
    assert run_cli("run", "--disk=" + bad, "--", "x") == 2
    assert "1TB" in capsys.readouterr().err.partition("(got")[0]
    assert run_cli("limits", "--keep-disk=" + bad) == 2
    assert "1TB" in capsys.readouterr().err.partition("(got")[0]


@pytest.mark.parametrize("flag", ["--ram", "--vram", "--max-ram"])
@pytest.mark.parametrize("bad", ["4TB", "lots", "-1", "-1GB", "nan", "inf"])
def test_memory_flags_reject_invalid_values(flag, bad, capsys):
    assert run_cli("run", "%s=%s" % (flag, bad), "--", "x") == 2         # "--ram -1GB": argparse takes -1GB for an option
    err = capsys.readouterr().err
    assert "GB" in err and "512M" in err and "_gigabytes" not in err


@pytest.mark.parametrize("bad", ["high", "0", "4", "1.5"])
def test_priority_rejects_invalid_values(bad, capsys):
    for argv, arg in ((("run", "--priority", bad, "--", "x"), "--priority"), (("priority", "j_a1b2c3d4", bad), "priority")):
        assert run_cli(*argv) == 2
        err = capsys.readouterr().err
        assert f"argument {arg}: expected 1 (first), 2 (normal) or 3 (background) (got {bad})" in err


def test_priority_accepts_numbers_and_help_explains_them():
    assert cli.build_parser().parse_args(["run", "--", "x"]).priority == 2
    for n in (1, 2, 3):
        assert cli.build_parser().parse_args(["run", "--priority", str(n), "--", "x"]).priority == n
        assert cli.build_parser().parse_args(["priority", "j_a1b2c3d4", str(n)]).priority == n
    assert "1 (first), 2 (normal) or 3 (background)" in cli.build_parser().commands["priority"].format_help()


@pytest.mark.parametrize("flag", ["--cpu", "--est"])
def test_non_memory_flags_still_reject_units(flag):
    assert run_cli("run", flag, "4GB", "--", "x") == 2


@pytest.mark.parametrize("given, minutes", [("90", 90.0), ("90m", 90.0), ("1.5h", 90.0), ("0", 0.0)])
def test_est_reads_minutes_with_a_unit(given, minutes):
    assert cli.build_parser().parse_args(["run", "--est", given, "--", "true"]).est == minutes


@pytest.mark.parametrize("given", ["h", "2d", "-1h", "infh"])
def test_est_refuses_a_time_it_cannot_read(given, capsys):
    assert run_cli("run", "--est=" + given, "--", "true") == 2
    err = capsys.readouterr().err
    assert "--est" in err and "1.5h" in err


def test_status_shows_a_cap_only_when_one_is_set(monkeypatch, capsys):
    off, no_fan = {"limit_pct": 0, "active": False, "duty": 1.0, "action": ""}, {"limit_rpm": None, "status": "ok", "level": 0}
    for cap, heat, shown in (
            (off, no_fan, []), ({}, {}, []),
            (dict(off, limit_pct=60), no_fan, ["Live CPU target: 60% of the whole computer (set by you)"]),
            (off, dict(no_fan, limit_rpm=2000), ["Fan limit: 2000 RPM. Now: no fan readings, so it does nothing"]),
            # switched off, but jobs are still slowed or held: say so until they aren't
            (dict(off, active=True, duty=0.5), dict(no_fan, status="cooling"),
             ["Live CPU target: off, but jobs are still slowed", "Fan limit: off. Now: the fans are under it again, and the jobs get faster step by step"])):
        assert status(monkeypatch, {"cpu_cap": cap, "heat": heat, "jobs": []}) == 0
        assert capsys.readouterr().out.splitlines()[1:] == shown + ["Active jobs: none", report.NO_JOB]


def test_status_says_what_to_do_when_nothing_was_ever_queued(monkeypatch, capsys):
    """After a day with a hook that Codex skips, "Active jobs: none" looked as if all was well."""
    doctors = {"id": "j_1", "label": job_words.TEST_LABELS[0], "resume_cmd": cli.system.command_line(cli.system.TEST_JOBS[0]), "state": "finished", "end_reason": "done"}
    for doc, said in (({"jobs": []}, True), ({"jobs": [doctors]}, True), ({"jobs": [], "jobs_left_out": 5}, False),
                      ({"jobs": [doctors, dict(doctors, label="train", resume_cmd="python train.py")]}, False)):
        assert status(monkeypatch, doc) == 0
        assert ("`loadcap doctor` says why it wasn't queued" in capsys.readouterr().out) == said, doc


@pytest.mark.parametrize("argv, said", [
    (["npm", "test"], ["npm is not one of its commands", "loadcap run -- npm test"]),        # (`run` was forgotten)
    (["limit", "50%"], ["did you mean `loadcap limits`?", "loadcap --help", "loadcap run -- limit 50%"]),
    (["caps"], ["did you mean `loadcap cap`?"]),
    (["stats"], ["stats is not one of its commands", "loadcap --help"]),
    (["stop"], ["loadcap stop: which job? `loadcap status`", "loadcap stop ID", "To stop loadcap itself: loadcap shutdown"]),
    (["pause"], ["loadcap pause: which job? `loadcap status`", "loadcap pause ID"]),
    (["stop-after-save"], ["loadcap stop-after-save: which job? `loadcap status`", "loadcap stop-after-save ID"]),
    (["priority"], ["loadcap priority: which job? `loadcap status`", "loadcap priority ID 1 (first), 2 or 3 (last)"]),
    (["run"], ["missing command after --", "loadcap run -- npm run build"]),
    (["run", "--cpu", "many", "--", "true"], ["expected a number of cores for --cpu, for example 4, or all (got many)"]),
    (["fan", "100"], ["quiet, balanced, full or a speed from 1500 to 7000 RPM (got '100')"])])
def test_a_wrong_line_is_answered_with_a_right_one(monkeypatch, capsys, argv, said):
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("nothing is asked of the coordinator"))
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: pytest.fail("the coordinator must not start"))
    code, err = run_cli(*argv), capsys.readouterr().err
    assert code == 2 and all(s in err for s in said) and "non-negative" not in err, err


@pytest.mark.parametrize("argv, shown", [(["help"], "Every day:"), (["help", "limits"], "usage: loadcap limits"), (["help", "me"], "Every day:")])
def test_help_is_a_command_too(capsys, argv, shown):
    assert run_cli(*argv) == 0 and shown in capsys.readouterr().out


@pytest.mark.parametrize("value, patch", [
    ("3000rpm", {"fan_limit": "custom", "fan_max_rpm": 3000}),
    ("3000RPM", {"fan_limit": "custom", "fan_max_rpm": 3000}),
    ("3000 rpm", {"fan_limit": "custom", "fan_max_rpm": 3000}),
    ("1500rpm", {"fan_limit": "custom", "fan_max_rpm": 1500}),
    ("7000rpm", {"fan_limit": "custom", "fan_max_rpm": 7000}),
    ("3000", {"fan_limit": "custom", "fan_max_rpm": 3000}),
    ("quiet", {"fan_limit": "quiet"}),
    ("balanced", {"fan_limit": "balanced"}),
    ("full", {"fan_limit": "full"}),
    ("off", {"fan_limit": "full"}),
])
def test_fan_accepts_rpm_units_and_existing_values(monkeypatch, value, patch):
    calls = []

    def api(method, path, body=None):
        calls.append((method, path, body))
        return {"settings": {"fan_limit": "full"}}

    monkeypatch.setattr(cli, "api", api)
    assert run_cli("fan", value) == 0
    assert calls == [("GET", "/state", None), ("PUT", "/settings", patch), ("GET", "/state", None)]


@pytest.mark.parametrize("value", ["100rpm", "1499rpm", "7001RPM", "rpm", "3000rpms", "3krpm"])
def test_fan_rejects_invalid_rpm_units(monkeypatch, capsys, value):
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("nothing is asked of the coordinator"))
    assert run_cli("fan", value) == 2
    assert "expected quiet, balanced, full or a speed from 1500 to 7000 RPM (got %r)" % value in capsys.readouterr().err


def test_the_speeds_that_loadcap_fan_takes_are_those_of_the_setting():
    kind = settings_table.SETTINGS["fan_max_rpm"].kind
    assert [kind.clean(rpm, None) == rpm for rpm in (1499, 1500, 7000, 7001)] == [False, True, True, False]


@pytest.mark.parametrize("line, hint", [("ls -l src", "(leave out the quotes: loadcap run -- ls -l src)"),
                                        ("ls -l && ls", "several commands"), ("no-such-program-here -l", "several commands")])
def test_a_command_in_quotes_is_told_to_leave_them_out(monkeypatch, capsys, line, hint):
    monkeypatch.setattr(run_cmd.shutil, "which", lambda name: name if name == "ls" else None)
    assert run_cmd._not_started([line], FileNotFoundError(2, "No such file or directory")) == 127
    assert hint in capsys.readouterr().err


def test_a_character_that_the_locale_does_not_know_is_no_error():
    """LC_ALL=de_DE.ISO8859-1 on an old server: `loadcap status` ended at the label of the first job with other letters."""
    p = subprocess.run([sys.executable, "-c", "from loadcap import system; system.prepare_output(); print('pr\xf6j \u65e5')"],
                       env=dict(os.environ, PYTHONIOENCODING="latin-1", PYTHONPATH=service.package_parent()), stdout=subprocess.PIPE)
    assert p.returncode == 0 and p.stdout.rstrip() == b"pr\xf6j \\u65e5"


@pytest.mark.skipif(system.WINDOWS, reason="test_windows.py has the encodings of a console")
def test_a_label_that_the_terminal_cannot_show_does_not_end_the_list(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="latin-1", errors="strict")
    jobs = [{"id": "j_%d" % i, "state": "running", "label": label, "pid": i, "reason": None} for i, label in enumerate(("b\xe4u \u2192 \u6784", "next"), 1)]
    monkeypatch.setattr(cli, "api", lambda *a, **k: {"mac": {}, "settings": {}, "jobs": jobs, "leases": [], "queue": []})
    monkeypatch.setattr(sys, "stdout", out)
    code = run_cli("status")
    out.flush()
    said = out.buffer.getvalue().decode("latin-1")
    assert code == 0 and "b\xe4u \\u2192 \\u6784" in said and "j_2" in said, said


@pytest.mark.parametrize(("text", "expected"), [
    ("4", 4.0), ("3.5", 3.5), ("4GB", 4.0), ("512M", 0.5),
])
def test_approx_ram_accepts_the_same_units_as_ram(text, expected):
    args = cli.build_parser().parse_args(["run", "--approx-ram", text, "--", "x"])
    assert args.approx_ram == expected


@pytest.mark.parametrize("bad", ["nan", "inf", "-1", "-1GB", "lots"])
def test_approx_ram_rejects_invalid_values_naming_the_option(bad, capsys):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["run", "--approx-ram=%s" % bad, "--", "x"])
    assert e.value.code == 2
    assert "--approx-ram" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["nan", "inf", "-1", "4GB"])
def test_approx_cpu_rejects_invalid_values_naming_the_option(bad, capsys):
    with pytest.raises(SystemExit) as e:
        cli.build_parser().parse_args(["run", "--approx-cpu=%s" % bad, "--", "x"])
    assert e.value.code == 2
    assert "--approx-cpu" in capsys.readouterr().err


@pytest.mark.parametrize("args", [("status",), ("run", "--", "true")])
def test_coordinator_url_requires_a_scheme(args, monkeypatch, capsys):
    monkeypatch.setenv("LOADCAP_URL", "127.0.0.1:7801")

    assert run_cli(*args) == 1
    assert "LOADCAP_URL must begin with http:// or https://" in capsys.readouterr().err


@pytest.mark.parametrize("typed, meant", [
    ("statsu", "status"), ("repot", "report"), ("sotp", "stop"), ("limts", "limits"), ("doctr", "doctor"),
    ("limit", "limits"), ("caps", "cap"),
    ("make", None), ("bun", None), ("docker", None), ("tox", None), ("npm", None), ("xyzzy", None)])
def test_a_typo_is_answered_with_the_command_it_meant(capsys, typed, meant):
    # a program someone forgot to put behind `loadcap run --` gets no guess, installed or not
    code, err = run_cli(typed), capsys.readouterr().err
    assert code == 2 and "%s is not one of its commands" % typed in err, err
    if meant:
        assert "did you mean `loadcap %s`?" % meant in err, err
    else:
        assert "did you mean" not in err, err


@pytest.mark.parametrize("typed, answer", [
    ("jobs", "did you mean `loadcap status`?"), ("logs", "did you mean `loadcap report`?"), ("restart", "`loadcap shutdown`, then `loadcap start`."),
    ("update", "`uv tool upgrade loadcap`"), ("dashboard", "the dashboard is at http://127.0.0.1:"), ("version", "`loadcap --version`")])
def test_a_name_from_other_tools_is_answered_with_ours(capsys, typed, answer):
    code, err = run_cli(typed), capsys.readouterr().err
    assert code == 2 and "%s is not one of its commands: " % typed in err and answer in err and "into the queue" not in err, err
    run_cli(typed, "x")             # (`loadcap version x`: a program of that name, whose `run --` was forgotten)
    assert "loadcap run -- %s x" % typed in capsys.readouterr().err


@pytest.mark.parametrize("typed, ours", [
    ("kill", "stop"), ("end", "stop"), ("terminate", "stop"),
    ("rm", "cancel"), ("remove", "cancel"), ("delete", "cancel"),
    ("unpause", "resume"), ("continue", "resume"),
    ("suspend", "pause"),
])
@pytest.mark.parametrize("ids", [("j_4aadd5ee960d",), ("j_1a2b", "j_3c4d")])
def test_a_job_command_from_other_tools_names_ours(monkeypatch, capsys, typed, ours, ids):
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("nothing is asked of the coordinator"))
    code, err = run_cli(typed, *ids), capsys.readouterr().err
    expected = "loadcap: %s is not one of its commands: did you mean `loadcap %s %s`?\n" % (typed, ours, " ".join(ids))
    assert (code, err) == (2, expected)


@pytest.mark.parametrize("argv", [
    ("kill",),
    ("kill", "4711"),
    ("kill", "-9", "j_1a2b"),
    ("rm", "-rf", "build"),
    ("rm", "j_1a2b", "dist"),
    ("kill", "j_1a2b\n"),
])
def test_a_job_command_alias_without_only_job_ids_keeps_the_usual_answer(monkeypatch, capsys, argv):
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("nothing is asked of the coordinator"))
    code, err = run_cli(*argv), capsys.readouterr().err
    assert code == 2
    assert "did you mean" not in err and "loadcap --help lists them. To put a command into the queue: loadcap run -- " in err, err


def test_the_upgrade_on_windows_waits_for_the_jobs(monkeypatch):
    monkeypatch.setattr(cli.system, "WINDOWS", True)
    said = cli._other_name("upgrade")
    assert said.index("shows no job") < said.index("`loadcap shutdown`") < said.index("`scoop update loadcap`") and "brew" not in said


def test_no_command_of_ours_is_taken_for_another_name():
    assert not [c for c in cli.build_parser().commands if cli._other_name(c)]


@pytest.mark.parametrize("text,minutes", [("90", 90), ("90m", 90), ("2h", 120), ("1.5h", 90), ("1h30m", 90)])
def test_awake_minutes_or_hours(monkeypatch, text, minutes):
    calls = []
    monkeypatch.setattr(cli, "keep_awake", calls.append)
    assert run_cli("awake", "-m", text) == 0
    assert calls == [minutes]


@pytest.mark.parametrize("text", ["0h", "h", "2d", "infh", "1e308h", "2m30s", "30m1h", "1h1h", "1h30", "1h 30m", "hm", "9" * 400 + "h", "\u0661h\u0663\u0660m"])
def test_awake_refuses_invalid_duration(monkeypatch, capsys, text):
    monkeypatch.setattr(cli, "keep_awake", lambda minutes: pytest.fail("unexpected hold"))
    assert run_cli("awake", "-m", text) == 2
    assert "1.5h" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["cmake", "--build", "--a=b"], ["make", "--max", "3"], ["jest", "--m=3"]])
def test_an_option_of_the_command_is_not_short_for_two_of_ours(command):
    assert cli.build_parser(only_run=True).parse_known_args(["run", "-q"] + command)[0].cmd == command


def test_an_option_that_is_short_for_two_of_ours_is_refused(capsys):
    assert run_cli("run", "--max", "3", "--", "true") == 2
    assert "--max" in capsys.readouterr().err
