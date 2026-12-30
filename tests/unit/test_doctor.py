import http.server
import json
import os
import sqlite3
import subprocess
import threading

import pytest

from loadcap import check, cli, doctor, install, service, system
from loadcap.check import NOTE, OK, TODO


@pytest.fixture
def relay_home(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(home))
    monkeypatch.delenv("LOADCAP_DB", raising=False)
    monkeypatch.delenv("LOADCAP_RELAY_TOKEN", raising=False)
    return home


def _token(home, mode=0o600):
    p = home / "relay.token"
    p.write_text("secret")
    os.chmod(p, mode)
    return p


def test_doctor_is_a_cli_command():
    assert cli.build_parser().parse_args(["doctor"]).fn is cli.cmd_doctor


@pytest.fixture
def silent(home, monkeypatch):
    """Nothing answers, and nothing was ever set up."""
    monkeypatch.setenv("LOADCAP_HOME", str(home / "lc"))
    for k in ("LOADCAP_DB", "LOADCAP_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    monkeypatch.setattr(service, "sandboxed", lambda: False)
    monkeypatch.setattr(doctor, "_port_busy", lambda port: False)
    return home / "lc"


def test_a_down_coordinator_is_a_problem(silent, monkeypatch):
    assert doctor.check_coordinator() == (TODO, "coordinator", "loadcap is not running: loadcap start (to have it start at every login: loadcap init)")
    silent.mkdir()
    (silent / "state.db").write_text("")
    assert doctor.check_coordinator()[2] == "loadcap is not running: loadcap start"
    monkeypatch.setattr(doctor, "_port_busy", lambda port: True)
    state, _, words = doctor.check_coordinator()
    assert state == TODO and "does not look like loadcap" in words and "`loadcap start` shows how" in words
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:9")
    assert doctor.check_coordinator()[2] == "nothing answers at LOADCAP_URL=http://127.0.0.1:9"
    monkeypatch.setattr(service, "sandboxed", lambda: True)
    assert "in a terminal" in doctor.check_coordinator()[2]


@pytest.mark.parametrize("version, state", [("9.9.9", TODO), (doctor.__version__, OK)])
def test_the_running_version_is_compared(monkeypatch, version, state):
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: version)
    got, _, words = doctor.check_coordinator()
    assert got == state and version in words and doctor.__version__ in words


def test_after_an_upgrade_the_right_restart_is_named(monkeypatch, capsys):
    """`loadcap init` also installs the login service: it is not for those who did without. And `loadcap start` leaves the
    old coordinator running, so it says so."""
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(service, "start", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: "0.0.1")
    monkeypatch.setattr(system, "login_there", None)
    for owner, words in ((None, "loadcap shutdown, then loadcap start"), ("launchd", "loadcap init")):
        monkeypatch.setattr(service, "_service_owns_default", lambda: owner)
        assert doctor.check_coordinator()[2].endswith("is installed: " + words)
        assert cli.cmd_start(None) == 0
        assert capsys.readouterr().out == "  But loadcap 0.0.1 is still running, and %s is installed. To switch: %s\n" % (
            doctor.__version__, words)
    monkeypatch.setattr(doctor, "_server_version", lambda: doctor.__version__)
    assert cli.cmd_start(None) == 0 and not capsys.readouterr().out


@pytest.mark.parametrize("body, state", [
    ("ok", TODO), ("{}", TODO), ('{"server": {"version": null}}', TODO),
    ('{"server": {"version": "%s"}}' % doctor.__version__, OK)])
def test_another_server_that_says_ok_is_not_loadcap(monkeypatch, body, state):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok" if self.path == "/health" else body.encode())

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("LOADCAP_PORT", str(srv.server_port))
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")          # (a proxy cannot reach this machine's own ports)
        got, _, words = doctor.check_coordinator()
        assert service.healthy() and got == state and ("does not look like loadcap" in words) == (state == TODO)
    finally:
        srv.shutdown()
        srv.server_close()


def test_no_relay_is_nothing_to_talk_about(relay_home):
    assert doctor.check_relay({"public_site_url": ""}) is None and doctor.check_relay({}) is None


def test_relay_site_must_be_https(relay_home):
    _token(relay_home)
    (state, _, words), _token_line = doctor.check_relay({"public_site_url": "http://relay.example"})
    assert state == TODO and "not https" in words


@pytest.mark.parametrize("env, content, mode, state, words", [
    ("", None, 0o600, TODO, "is missing"),
    ("", " \n", 0o600, TODO, "is empty"),
    ("  ", None, 0o600, TODO, "is missing"),        # a blank variable is no token, so the file counts
    ("  ", "secret", 0o600, OK, "only you can read it"),
    ("from-env", None, 0o600, NOTE, "in this shell; whether the coordinator has it"),
    ("", "secret", 0o400, OK, "only you can read it"),
    ("", "secret", 0o640, TODO, "mode 640"),
    ("", "secret", 0o604, TODO, "mode 604")])
def test_the_token_counts_as_the_coordinator_counts_it(relay_home, monkeypatch, env, content, mode, state, words):
    monkeypatch.setenv("LOADCAP_RELAY_TOKEN", env)
    if content is not None:
        p = relay_home / "relay.token"
        p.write_text(content)
        p.chmod(mode)
    site, got = doctor.check_relay({"public_site_url": "https://relay.example"})
    assert site[0] == OK and got[0] == state and words in got[2]
    assert "secret" not in got[2] and "from-env" not in got[2]
    assert ("other users" in got[2]) == bool(mode & 0o077)


def test_settings_are_read_from_the_database_when_the_coordinator_is_down(relay_home, monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    con = sqlite3.connect(str(relay_home / "state.db"))
    con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO settings VALUES (?, ?)", ("public_site_url", json.dumps("https://relay.example")))
    con.commit()
    con.close()
    assert doctor._settings() == {"public_site_url": "https://relay.example"}


def test_a_check_that_fails_is_one_note_and_the_rest_is_printed(home, silent, monkeypatch, capsys):
    def fails():
        raise subprocess.TimeoutExpired(["systemctl", "--user", "show-environment"], 10)
    monkeypatch.setattr(system, "login_there", None)            # (as on Linux)
    monkeypatch.setattr(service, "is_mac", lambda: False)
    monkeypatch.setattr(service, "is_default", lambda: True)
    unit = home / "loadcap.service"
    unit.write_text("")
    monkeypatch.setattr(service, "unit_path", lambda: str(unit))
    monkeypatch.setattr(service, "systemd_available", fails)
    (home / ".gemini").mkdir()
    monkeypatch.setattr(check, "agent", lambda name, up: 1 / 0 if name == "claude" else (OK, "fine"))
    assert doctor.run() == 1                # (the coordinator does not run)
    lines = capsys.readouterr().out.splitlines()
    assert [ln[:20].split() for ln in lines if "could not be checked" in ln] == [["note", "login"], ["note", "Claude", "Code"]]
    assert "TimeoutExpired" in "".join(lines) and sum(ln.startswith("ok ") and ln.endswith(" fine") for ln in lines) == 2


def _helper_dirs(tmp_path, monkeypatch):
    src, dst = tmp_path / "src", tmp_path / "bin"
    src.mkdir()
    dst.mkdir()
    for h in install.HELPERS:
        (src / (h + ".swift")).write_text("// source")
    monkeypatch.setattr(install, "SRC", str(src))
    monkeypatch.setattr(install, "bin_dir", lambda: str(dst))
    return src, dst


def test_missing_helpers_are_optional_and_old_ones_are_not(tmp_path, monkeypatch):
    src, dst = _helper_dirs(tmp_path, monkeypatch)
    monkeypatch.setattr(install, "find_swiftc", lambda: None)
    state, _, words = doctor.check_helpers()
    assert state == NOTE and "sleepwatch and fanwatch are not built" in words and "xcode-select --install, then" in words
    monkeypatch.setattr(install, "find_swiftc", lambda: "/usr/bin/swiftc")
    assert "xcode-select" not in doctor.check_helpers()[2]
    for h in install.HELPERS:
        (dst / h).write_text("")
        (dst / h).chmod(0o755)
        os.utime(dst / h, (1, 1))
    state, _, words = doctor.check_helpers()
    assert state == TODO and "left from an older version: loadcap init" in words
    for h in install.HELPERS:
        os.utime(src / (h + ".swift"), (0, 0))
    assert doctor.check_helpers()[0] == OK
    (dst / "fanwatch").chmod(0o644)                 # (cannot be started: as good as not there)
    state, _, words = doctor.check_helpers()
    assert state == NOTE and words.startswith("loadcap can't read the fan speed, as fanwatch is not built.")


def test_what_every_mac_and_linux_has_is_named_only_when_it_is_missing(tmp_path, monkeypatch):
    p = tmp_path / "x"
    for name, look in (("TASKPOLICY", doctor.check_priority), ("PSI_MEMORY", doctor.check_memory_pressure)):
        monkeypatch.setattr(doctor, name, str(p))
        assert look()[0] == NOTE
        p.write_text("some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        assert look() is None
        p.unlink()


@pytest.mark.parametrize("mac", [True, False])
def test_the_start_at_login(home, monkeypatch, mac):
    monkeypatch.setattr(service, "is_mac", lambda: mac)
    f, runs, session = home / "service", [False], [True]
    monkeypatch.setattr(service, "plist_path" if mac else "unit_path", lambda: str(f))
    monkeypatch.setattr(service, "systemd_available", lambda: session[0])
    monkeypatch.setattr(service, "launchd_loaded", lambda: runs[0])
    monkeypatch.setattr(doctor, "_systemd_active", lambda: runs[0])
    monkeypatch.setattr(service, "is_default", lambda: False)
    assert doctor.check_service()[0] == NOTE and "LOADCAP_HOME" in doctor.check_service()[2]
    monkeypatch.setattr(service, "is_default", lambda: True)
    assert doctor.check_service()[0] == NOTE and doctor.check_service()[2].endswith("To change that: loadcap init")
    f.write_text("")
    assert doctor.check_service()[0] == TODO and doctor.check_service()[2].endswith(": loadcap start")
    runs[0] = True
    assert doctor.check_service() == (OK, "login", "loadcap's login service is installed and active")
    if not mac:
        session[0] = False
        assert doctor.check_service()[0] == NOTE and "no systemd session" in doctor.check_service()[2]


def test_the_home_folder_is_not_in_the_report(home):
    assert check.line(TODO, "relay token", "%s is missing" % (home / "relay.token")) == "TO DO  relay token  ~%srelay.token is missing" % os.sep


@pytest.mark.parametrize("state, code", [(OK, 0), (NOTE, 0), (TODO, 1)])
def test_exit_status_is_1_only_when_something_is_left_to_do(monkeypatch, capsys, state, code):
    monkeypatch.setattr(doctor, "installed", lambda: [(state, "x", "words")])
    monkeypatch.setattr(check, "agent_lines", lambda up: [])
    assert doctor.run() == code
    out = capsys.readouterr().out
    assert out.startswith("%-6s x            words\n" % state) and ("left to do" in out) == bool(code)


@pytest.mark.parametrize("leases", ["null", "[]", "7"])
def test_a_queue_that_could_not_be_tried_is_no_all_clear(home, monkeypatch, capsys, leases):
    """The coordinator answers, but not with what doctor needs."""
    answers = {"/health": "ok", "/state": '{"server": {"version": "%s"}}' % doctor.__version__, "/settings": "{}", "/leases": leases}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answers.get(self.path, "null").encode())

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("LOADCAP_PORT", str(srv.server_port))
        assert doctor.run() == 1
        out = capsys.readouterr().out
        assert "TO DO  queue        the coordinator at" in out and "works." not in out
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_last_line_claims_no_more_than_was_tried(monkeypatch, capsys):
    monkeypatch.setattr(check, "agent_lines", lambda up: [])
    for lines, words in (([(OK, "coordinator", "runs")], "Everything that is set up works."),
                         ([(OK, "coordinator", "runs"), (NOTE, "login", check.UNCHECKED + " (x)")], "Everything that could be checked works.")):
        monkeypatch.setattr(doctor, "installed", lambda: lines)
        for queue, more in ((OK, ""), (NOTE, " (the queue was not tried)")):
            monkeypatch.setattr(check, "queue_line", lambda say: (queue, "words"))
            assert doctor.run() == 0 and capsys.readouterr().out.splitlines()[-1] == words[:-1] + more + "."
