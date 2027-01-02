import http.server
import json
import os
import sqlite3
import subprocess
import sys
import threading

import pytest

from loadcap import agents, check, cli, doctor, install, service, shims, system
from loadcap.check import NOTE, OK, TODO
from loadcap.core import settings_table


@pytest.fixture
def relay_home(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(home))
    monkeypatch.delenv("LOADCAP_DB", raising=False)
    monkeypatch.delenv("LOADCAP_RELAY_TOKEN", raising=False)
    return home


def test_doctor_is_a_cli_command():
    assert cli.build_parser().parse_args(["doctor"]).fn is cli.cmd_doctor


@pytest.fixture
def serve(monkeypatch):
    """serve({path: text}): something else answers where the coordinator should be. other: for all other paths."""
    servers = []

    def start(answers, other):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(answers.get(self.path, other).encode())

            def log_message(self, *a):
                pass
        servers.append(http.server.HTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[0].serve_forever, daemon=True).start()
        monkeypatch.setenv("LOADCAP_PORT", str(servers[0].server_port))
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def silent(home, monkeypatch):
    """Nothing answers, and nothing was ever set up."""
    monkeypatch.setenv("LOADCAP_HOME", str(home / "lc"))
    for k in ("LOADCAP_DB", "LOADCAP_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    monkeypatch.setattr(service, "sandboxed", lambda: False)
    monkeypatch.setattr(service, "port_busy", lambda: False)
    return home / "lc"


def test_a_down_coordinator_is_a_problem(silent, monkeypatch):
    assert doctor.check_coordinator() == (TODO, "coordinator", "loadcap is not running: loadcap start (to have it start at every login: loadcap init)")
    silent.mkdir()
    (silent / "state.db").write_text("")
    assert doctor.check_coordinator()[2] == "loadcap is not running: loadcap start"
    monkeypatch.setattr(service, "port_busy", lambda: True)
    state, _, words = doctor.check_coordinator()
    assert state == TODO and "does not look like loadcap" in words and "`loadcap start` shows how" in words
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:9")
    assert doctor.check_coordinator()[2] == "nothing answers at LOADCAP_URL=http://127.0.0.1:9"
    monkeypatch.setattr(service, "sandboxed", lambda: True)
    assert "in a terminal" in doctor.check_coordinator()[2]


@pytest.mark.parametrize("healthy", [False, True])
def test_a_slow_local_coordinator_is_not_mistaken_for_another_program(silent, monkeypatch, healthy):
    def late(*args):
        raise TimeoutError("timed out")
    monkeypatch.setattr(service, "healthy", lambda **kw: healthy)
    monkeypatch.setattr(service, "port_busy", lambda: True)
    monkeypatch.setattr(service, "_detached", lambda: 123)
    monkeypatch.setattr(check, "_get", late)
    state, _, words = doctor.check_coordinator()
    assert state == TODO and "running" in words and "try again" in words
    assert "another program" not in words and "loadcap start" not in words


@pytest.mark.parametrize("unit, detached, there", [
    ("inactive", None, False), ("unknown", None, False), ("active", None, True), ("inactive", 123, True)])
def test_an_installed_unit_alone_does_not_identify_the_server_on_the_port(silent, monkeypatch, unit, detached, there):
    monkeypatch.setattr(service, "port_busy", lambda: True)
    monkeypatch.setattr(service, "_service_owns_default", lambda: "systemd")
    monkeypatch.setattr(service, "_detached", lambda: detached)

    def systemctl(*args, **kw):
        assert args[0] == "is-active"
        return subprocess.CompletedProcess(args, 0 if unit == "active" else 3, unit + "\n", "")
    monkeypatch.setattr(service, "systemctl", systemctl)
    state, _, words = doctor.check_coordinator()
    assert state == TODO
    assert ("try again" in words) == there
    assert ("another program" in words) != there


@pytest.mark.parametrize("version, state", [("9.9.9", TODO), (doctor.__version__, OK)])
def test_the_running_version_is_compared(monkeypatch, version, state):
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: version)
    got, _, words = doctor.check_coordinator()
    assert got == state and version in words and doctor.__version__ in words


@pytest.mark.parametrize("running, words", [
    ("0.9.0", "loadcap 0.9.0 is still running, and 0.10.0 is installed: loadcap init"),
    ("0.11.0", "loadcap 0.11.0 is running, but this command is an older one, 0.10.0 (%s): upgrade or remove it. "
               "To go back to 0.10.0: loadcap init" % os.path.abspath("/old/bin/loadcap")),
    ("0.10.0", None)])
def test_status_and_doctor_say_which_version_is_the_older_one(monkeypatch, capsys, running, words):
    for module in (check, cli, doctor):
        monkeypatch.setattr(module, "__version__", "0.10.0")
    monkeypatch.setattr(check.sys, "argv", ["/old/bin/loadcap", "status"])
    monkeypatch.setattr(cli, "api", lambda method, path: {"server": {"version": running}, "jobs": []})
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(service, "how_to_restart", lambda: "loadcap init")
    monkeypatch.setattr(doctor, "_server_version", lambda: running)
    assert cli.cmd_status(None) == 0
    out = capsys.readouterr().out
    assert ("Version: %s\n" % words in out) if words else "Version" not in out
    assert not words or doctor.check_coordinator() == (TODO, "coordinator", words)


def test_after_an_upgrade_the_right_restart_is_named(monkeypatch, capsys):
    """`loadcap init` also installs the login service: it is not for those who did without. And `loadcap start` leaves the
    old coordinator running, so it says so."""
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: "0.0.1")
    monkeypatch.setattr(system, "login_there", None)
    for owner, words in ((None, "loadcap shutdown, then loadcap start"), ("launchd", "loadcap init")):
        monkeypatch.setattr(service, "_service_owns_default", lambda: owner)
        assert doctor.check_coordinator()[2].endswith("is installed: " + words)
        assert cli.cmd_start(None) == 0
        assert capsys.readouterr().out.endswith("  loadcap 0.0.1 is still running, and %s is installed: %s\n" % (doctor.__version__, words))
    monkeypatch.setattr(doctor, "_server_version", lambda: doctor.__version__)
    assert cli.cmd_start(None) == 0 and "still running" not in capsys.readouterr().out


@pytest.mark.parametrize("body, state", [
    ("ok", TODO), ("{}", TODO), ('{"server": {"version": null}}', TODO),
    ('{"server": {"version": "%s"}}' % doctor.__version__, OK)])
def test_another_server_that_says_ok_is_not_loadcap(serve, monkeypatch, body, state):
    serve({"/health": "ok"}, body)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")          # (a proxy cannot reach this machine's own ports)
    got, _, words = doctor.check_coordinator()
    assert service.healthy() and got == state and ("does not look like loadcap" in words) == (state == TODO)


def test_what_answers_on_the_port_can_not_steer_the_terminal(monkeypatch, capsys):
    """Every program of this computer can take the port while loadcap is off, and change the settings while it runs."""
    evil = "\x1b]0;x\x07\nTO DO"
    job = {"id": "j_1" + evil, "label": "build" + evil, "state": "running" + evil, "backend": "mac", "pid": 1}
    monkeypatch.setattr(cli, "api", lambda method, path: {"server": {"version": "99.0" + evil}, "jobs": [job], "leases": [],
                                                          "heat": {"level": 1, "limit_rpm": 1, "status": "s" + evil, "action": "a" + evil}})
    assert cli.cmd_status(None) == 0
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: "99.0" + evil)
    monkeypatch.setattr(doctor, "_settings", lambda: {"public_site_url": "https://a" + evil})
    said = capsys.readouterr().out + "\n".join(words for _, _, words in [doctor.check_coordinator()] + doctor.check_relay())
    assert "99.0 ]0;x TO DO is running" in said and "https://a ]0;x TO DO" in said and "j_1 ]0;x TO DO" in said
    assert "\x1b" not in said and "\x07" not in said and "\nTO DO" not in said
    with pytest.raises(settings_table.ApiError):
        settings_table.clean("public_site_url", "https://a\x1b]0;x\x07", "")
    assert settings_table.clean("public_site_url", "https://relay.example/", "") == "https://relay.example"


@pytest.mark.parametrize("settings", [{"public_site_url": ""}, {}, None])
def test_no_relay_is_nothing_to_talk_about(relay_home, monkeypatch, settings):
    monkeypatch.setattr(doctor, "_settings", lambda: settings)
    assert doctor.check_relay() is None


def test_relay_site_must_be_https(relay_home, monkeypatch):
    monkeypatch.setattr(doctor, "_settings", lambda: {"public_site_url": "http://relay.example"})
    (relay_home / "relay.token").write_text("secret")
    (state, _, words), _token_line = doctor.check_relay()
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
    monkeypatch.setattr(doctor, "_settings", lambda: {"public_site_url": "https://relay.example"})
    if content is not None:
        p = relay_home / "relay.token"
        p.write_text(content)
        p.chmod(mode)
    site, got = doctor.check_relay()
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


def test_an_old_cursor_rule_of_the_project_here_is_named(home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert doctor.check_cursor() is None
    agents.install([], say=lambda _: None, cursor_dir=".")
    assert doctor.check_cursor() is None
    rule = tmp_path / agents.CURSOR_RULE
    rule.write_text("the rules of 0.4.0")
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    state, _, words = next(ln for ln in doctor.installed() if ln[1] == "Cursor")
    assert state == NOTE and words.endswith(": loadcap agents install --cursor .")
    agents.install([], say=lambda _: None, cursor_dir=".")
    assert doctor.check_cursor() is None


HOOK_HOMES = ("CLINE_DIR", "COPILOT_HOME", "CRUSH_GLOBAL_CONFIG", "KILO_CONFIG_DIR", "OPENCODE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "QWEN_HOME",
              "XDG_CONFIG_HOME")
no_hook_command = pytest.mark.skipif(system.WINDOWS, reason="no `loadcap hook` there")


@pytest.fixture
def project(home, tmp_path, monkeypatch):
    """A folder in a repository, where the test is."""
    for k in HOOK_HOMES:
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "a project"
    (root / ".git").mkdir(parents=True)
    (root / "src").mkdir()
    monkeypatch.chdir(root / "src")
    return root


def save(path, text):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "w", encoding="utf-8") as f:
        f.write(text)


@no_hook_command
@pytest.mark.parametrize("agent", sorted(check.OTHERS))
def test_the_hook_file_of_an_older_loadcap_is_named_with_the_line_that_renews_it(project, agent, capsys):
    other = shims.other_agents()
    path, new, old = other.place(agent), other.text(agent), other.text(agent, older=True)
    assert check.hook_file(agent) == []
    save(path, old)
    (state, name, words), = [ln for ln in check.agent_lines() if ln[1] == check.OTHERS[agent] and "older loadcap" in ln[2]]
    assert (state, words) == (TODO, "the hook in %s is from an older loadcap: loadcap hook %s --write" % (path, agent))
    with pytest.raises(SystemExit) as e:
        cli.main(["hook", agent, "--write"])
    assert e.value.code == 0 and "renewed" in capsys.readouterr().out and check.hook_file(agent) == []
    for text in (new, new + "\n// mine\n", "mine", ""):      # (what somebody has changed, or wrote)
        save(path, text)
        assert check.hook_file(agent) == []
    save(path, old + "\n// mine\n")                          # (--write leaves this one alone, so it says what to replace)
    (state, _, words), = check.hook_file(agent)
    assert state == TODO and path in words and words.endswith("with the one that `loadcap hook %s --file` prints" % agent)
    assert other.write(agent) == 1 and "from an older loadcap" in capsys.readouterr().err and other.remove() == []
    os.unlink(path)
    for place in other.IN_PROJECT[agent]:
        file, here = project / place, os.path.join("..", *place.split("/"))
        save(file, old)
        assert check.hook_file(agent) == [(NOTE, check.OTHERS[agent], "the hook in %s is from an older loadcap: loadcap hook %s --file > %s" % (here, agent, here))]
        with open(here, "w", encoding="utf-8") as f:
            assert subprocess.run([sys.executable, "-m", "loadcap", "hook", agent, "--file"], stdout=f,
                                  env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(cli.__file__)))).returncode == 0
        assert check.hook_file(agent) == [] and file.read_text(encoding="utf-8") == new


@no_hook_command
@pytest.mark.parametrize("agent", ["antigravity", "copilot", "cursor"])
def test_an_old_line_beside_hooks_of_the_users_is_named_until_it_is_replaced(project, agent, capsys):
    """Several programs share such a file. --write never touches it, so without this nobody would hear that the repair of 0.8.0 is missing."""
    other = shims.other_agents()
    path, new, old = other.place(agent), other.text(agent), other.text(agent, older=True)

    def line(text):
        found, = [ln for ln in text.splitlines() if "hook " + agent in ln]
        return found
    mixed = old.replace("{", '{\n  "mine": [{"command": "./mine.sh"}],', 1)
    save(path, mixed)
    (state, name, words), = check.hook_file(agent)
    assert (state, name) == (TODO, check.OTHERS[agent]) and "replace only that part" in words and "--write" not in words
    assert other.write(agent) == 1 and "replace only that part" in capsys.readouterr().err
    save(path, mixed.replace(line(old), line(new)))
    assert check.hook_file(agent) == []
    assert other.write(agent) == 1 and "replace only that part" not in capsys.readouterr().err
    save(path, "\n".join("// " + ln for ln in mixed.splitlines()))         # (switched off)
    assert check.hook_file(agent) == []


@no_hook_command
def test_a_cursor_hook_that_blocks_every_command_is_named(home, project):
    file, text = home / ".cursor" / "hooks.json", shims.other_agents().text("cursor")
    save(file, text.replace("\\u002a", "*"))
    (state, _, words), = check.hook_file("cursor")
    assert state == TODO and str(file) in words and words.endswith(": loadcap hook cursor --write")
    mixed = json.loads(text)
    mixed["hooks"]["stop"] = [{"command": "say done"}]
    save(file, json.dumps(mixed, indent=2))                 # (--write would not touch it)
    (state, _, words), = check.hook_file("cursor")
    assert state == TODO and "replace only that command" in words and "--write" not in words
    save(file, json.dumps(mixed, indent=2).replace("*", "\\u002a").replace("//", "/\\u002f"))
    assert check.hook_file("cursor") == []


@no_hook_command
def test_a_cursor_hook_is_not_blamed_for_comment_signs_of_the_users(home, project, capsys):
    other, file = shims.other_agents(), home / ".cursor" / "hooks.json"
    new = other.text("cursor")
    cut = json.loads(new)
    mine = json.dumps({"stop": [{"command": "curl http://localhost/"}], "x": 1})
    commented = "\n".join("// " + ln for ln in json.dumps(cut, indent=2).splitlines())
    for text in (" ".join(new.split("\n")) + mine,                  # (all on one line)
                 '{"hooks": {"stop": [{"command": "curl http://localhost/hook cursor"}]}}',
                 '{"command": "/opt/homebrew/bin/loadcap hook cursor"} // loadcap', commented):
        save(file, text)
        assert check.hook_file("cursor") == []
    # (changed by hand: Cursor refuses this one too, but --write would take the change away)
    entry = cut["hooks"]["preToolUse"][0]
    entry["command"] = entry["command"].replace("sh -c '", "sh -c 'MINE=1; ")
    save(file, json.dumps(cut))
    (state, _, words), = check.hook_file("cursor")
    assert state == TODO and "replace only that command" in words
    assert other.write("cursor") == 1 and "MINE=1" in file.read_text() and other.remove() == []


@no_hook_command
def test_a_project_file_that_is_there_under_two_names_is_named_once(project):
    other = shims.other_agents()
    save(project / ".opencode" / "plugins" / "loadcap.js", other.text("opencode", older=True))
    (project / ".opencode" / "plugin").symlink_to("plugins")
    assert len(check.hook_file("opencode")) == 1


@no_hook_command
def test_the_home_folder_is_no_project_and_a_deleted_one_is_no_fault(home, project, monkeypatch):
    other = shims.other_agents()
    save(other.place("cursor"), other.text("cursor", older=True))
    monkeypatch.chdir(home)
    assert len(check.hook_file("cursor")) == 1

    def gone():
        raise FileNotFoundError(2, "No such file or directory")
    monkeypatch.setattr(check.os, "getcwd", gone)
    assert len(check.hook_file("cursor")) == 1 and check.hook_file("kilo") == []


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


def test_missing_helpers_are_optional_and_old_ones_are_not(tmp_path, monkeypatch):
    src, dst = tmp_path / "src", tmp_path / "bin"
    src.mkdir()
    dst.mkdir()
    for h in install.HELPERS:
        (src / (h + ".swift")).write_text("// source")
    monkeypatch.setattr(doctor, "ISOLATED", False)
    monkeypatch.setattr(install, "SRC", str(src))
    monkeypatch.setattr(install, "bin_dir", lambda: str(dst))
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


def test_no_helpers_are_advised_where_they_are_not_started(monkeypatch):
    monkeypatch.setattr(doctor, "ISOLATED", True)       # (another port, as the FAQ advises when 7777 is taken)
    state, _, words = doctor.check_helpers()
    assert state == NOTE and "does not prepare jobs for sleep" in words and "loadcap init" not in words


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
    monkeypatch.setattr(service, "_between_restarts", lambda owner: not runs[0])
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


@pytest.mark.parametrize("quick", [False, True])
@pytest.mark.parametrize("has_todo", [False, True])
def test_json_output_matches_report_and_hides_extra_output(home, monkeypatch, capsys, quick, has_todo):
    other = os.path.join(os.path.dirname(str(home)), "other", "file")
    token = home / "relay.token"
    monkeypatch.setattr(doctor, "installed", lambda: [
        (OK, "coordinator", "runs at %s and %s" % (token, other)),
        (NOTE, "login", "does not start at login"),
    ])
    agent_state = TODO if has_todo else OK
    monkeypatch.setattr(check, "agent_lines", lambda up: [(agent_state, "Codex", "agent words")])
    monkeypatch.setattr(check, "new_sessions", lambda found: "start a new session")
    monkeypatch.setattr(check, "first_day", lambda say, tried: say("first day hint"))

    called = []

    def queue_line(say):
        called.append(True)
        say("Two tiny jobs. The first asks for all cores")
        return OK, "works"
    monkeypatch.setattr(check, "queue_line", queue_line)

    options = ["doctor", "--json"] + (["--quick"] if quick else [])
    rc = cli.cmd_doctor(cli.build_parser().parse_args(options))
    raw = capsys.readouterr().out
    doc = json.loads(raw)

    expected = [
        {"name": "coordinator", "state": "ok", "words": "runs at ~%srelay.token and %s" % (os.sep, other)},
        {"name": "login", "state": "note", "words": "does not start at login"},
        {"name": "Codex", "state": "todo" if has_todo else "ok", "words": "agent words"},
    ]
    if not quick:
        expected.append({"name": "queue", "state": "ok", "words": "works"})
    assert called == ([] if quick else [True])
    assert rc == (1 if has_todo else 0)
    assert doc == {
        "schema": 1,
        "version": doctor.__version__,
        "todo": 1 if has_todo else 0,
        "checks": expected,
    }
    assert "Two tiny jobs" not in raw and "start a new session" not in raw and "first day hint" not in raw

    plain_rc = cli.cmd_doctor(cli.build_parser().parse_args(["doctor"] + (["--quick"] if quick else [])))
    plain = capsys.readouterr().out
    assert plain_rc == (1 if has_todo else 0)
    assert ("ok     coordinator  runs at ~%srelay.token and %s" % (os.sep, other)) in plain
    assert ("Two tiny jobs" in plain) == (not quick)
    assert "start a new session" in plain and "first day hint" in plain


@pytest.mark.parametrize("leases", ["null", "[]", "7"])
def test_a_queue_that_could_not_be_tried_is_no_all_clear(home, serve, capsys, leases):
    """The coordinator answers, but not with what doctor needs."""
    serve({"/health": "ok", "/state": '{"server": {"version": "%s"}}' % doctor.__version__, "/settings": "{}", "/leases": leases}, "null")
    assert doctor.run() == 1
    out = capsys.readouterr().out
    assert "TO DO  queue        the coordinator at" in out and "works." not in out


def test_the_last_line_claims_no_more_than_was_tried(monkeypatch, capsys):
    monkeypatch.setattr(check, "agent_lines", lambda up: [])
    for lines, words in (([(OK, "coordinator", "runs")], "Everything that is set up works."),
                         ([(OK, "coordinator", "runs"), (NOTE, "login", check.UNCHECKED + " (x)")], "Everything that could be checked works.")):
        monkeypatch.setattr(doctor, "installed", lambda: lines)
        for queue, more in ((OK, ""), (NOTE, " (the queue was not tried)")):
            monkeypatch.setattr(check, "queue_line", lambda say: (queue, "words"))
            assert doctor.run() == 0 and capsys.readouterr().out.splitlines()[-1] == \
                words[:-1] + more + ". Of the agents, only Codex, Claude Code and Gemini CLI are checked."
