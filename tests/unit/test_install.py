import json
import os
import plistlib
import shutil
import subprocess
import sys
import time

import pytest

from loadcap import cli, install, service, shims


def test_plist_is_valid_and_points_at_this_python(home):
    d = plistlib.loads(install.plist_text().encode())
    assert d["Label"] == service.LABEL
    assert d["ProgramArguments"][1:] == ["-m", "loadcap.server"]
    assert d["KeepAlive"] is True and d["RunAtLoad"] is True
    assert d["StandardOutPath"].endswith("coordinator.log")


def test_service_file_survives_a_homebrew_upgrade(home, tmp_path, monkeypatch):
    keg = tmp_path / "Cellar" / "loadcap" / "0.1.0" / "libexec" / "bin"
    keg.mkdir(parents=True)
    (keg / "python").write_text("")
    monkeypatch.setattr(service.sys, "executable", str(keg / "python"))
    assert str(keg / "python") in install.plist_text()              # no opt link: the path as it is
    (tmp_path / "opt").mkdir()
    (tmp_path / "opt" / "loadcap").symlink_to(tmp_path / "Cellar" / "loadcap" / "0.1.0")
    for text in (install.plist_text(), install.unit_text()):
        assert "Cellar" not in text and str(tmp_path / "opt/loadcap/libexec/bin/python") in text


def test_unit_file_runs_the_server(home):
    text = install.unit_text()
    assert "ExecStart=" in text and "-m loadcap.server" in text and "KillMode=process" in text


@pytest.mark.skipif(os.name == "nt", reason="a folder there has a colon, which PATH on Linux divides at")
def test_the_service_finds_the_programs_of_nixos(home, tmp_path, monkeypatch):
    """nvidia-smi, gdbus and systemd-inhibit are in none of the usual folders there."""
    folder = str(tmp_path / "sw" / "bin")
    monkeypatch.setattr(install, "NIXOS", folder)
    assert folder not in install.unit_text()
    os.makedirs(folder)
    path = next(ln for ln in install.unit_text().splitlines() if "PATH=" in ln).split("PATH=")[1].strip('"').split(":")
    assert folder in path and path.index("/usr/bin") < path.index(folder)


def test_service_is_not_installed_for_a_non_default_instance(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    assert install.install_service(load=False).startswith("skipped")


@pytest.mark.skipif(not service.is_mac() and not shutil.which("systemctl"), reason="no launchd or systemd here")
def test_install_without_loading_writes_the_service_file(home, monkeypatch):
    monkeypatch.delenv("LOADCAP_PORT", raising=False)
    monkeypatch.delenv("LOADCAP_HOME", raising=False)
    msg = install.install_service(load=False)
    assert msg.startswith("wrote"), msg
    path = service.plist_path() if service.is_mac() else service.unit_path()
    assert str(home) in path
    first = open(path).read()
    install.install_service(load=False)             # idempotent
    assert open(path).read() == first


def test_compile_helpers_skips_cleanly_without_swiftc(home, monkeypatch):
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    out = install.compile_helpers(say=lambda *_: None)
    assert set(out) == set(install.HELPERS) and all(v.startswith("skipped") for v in out.values())


def test_init_on_linux_does_not_say_that_sleep_is_not_watched(home, monkeypatch):
    """It said `sleepwatch skipped: macOS only`, while sleepwatch.py ran."""
    monkeypatch.setattr(install.platform, "system", lambda: "Linux")
    said = []
    install.install(say=said.append, load=False)
    assert said and not [line for line in said if "sleepwatch" in line or "fanwatch" in line]


def test_service_is_not_loaded_onto_a_port_someone_else_uses(home, monkeypatch):
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        monkeypatch.delenv("LOADCAP_HOME", raising=False)
        monkeypatch.delenv("LOADCAP_PORT", raising=False)
        monkeypatch.setattr(service, "port", lambda: srv.getsockname()[1])
        monkeypatch.setattr(service, "DEFAULT_PORT", srv.getsockname()[1])
        monkeypatch.setattr(service, "healthy", lambda *a, **k: False)
        msg = install.install_service(load=True)
        assert msg.startswith("skipped: port") and "already used" in msg, msg
    finally:
        srv.close()


def test_unit_file_keeps_a_path_with_spaces_as_one_argument(home, monkeypatch):
    import shlex
    monkeypatch.setattr(service, "server_argv", lambda: ["/opt/my venv/bin/python", "-m", "loadcap.server"])
    line = next(ln for ln in install.unit_text().splitlines() if ln.startswith("ExecStart="))
    assert shlex.split(line[len("ExecStart="):]) == ["/opt/my venv/bin/python", "-m", "loadcap.server"]
    assert install._sd_quote("50%") == '"50%%"' and install._sd_quote("a$b") == '"a$$b"'


@pytest.fixture
def default_instance(home, monkeypatch):
    monkeypatch.delenv("LOADCAP_HOME")
    monkeypatch.delenv("LOADCAP_PORT")
    monkeypatch.setattr(service, "healthy", lambda *a, **k: False)
    monkeypatch.setattr(service, "port_busy", lambda: False)


def test_init_after_an_upgrade_restarts_the_running_agent(default_instance, monkeypatch):
    """The launchd file is the same after most upgrades; the old version must not keep running."""
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(service, "is_mac", lambda: True)
    loaded, calls = [True], []

    def launchctl(*args):
        calls.append(args[0])
        if args[0] == "print":
            return subprocess.CompletedProcess(args, 0 if loaded[0] else 113, "state = running" if loaded[0] else "", "")
        loaded[0] = args[0] != "bootout"
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(service, "_launchctl", launchctl)
    install.install_service()
    calls.clear()
    assert install.install_service().startswith("launchd agent")        # the file has not changed
    assert [c for c in calls if c != "print"] == ["bootout", "bootstrap"]
    monkeypatch.setattr(service, "port_busy", lambda: True)             # (ours, too slow to answer: no other program)
    assert install.install_service().startswith("launchd agent")


def test_install_replaces_a_coordinator_started_without_the_service(home, monkeypatch):
    """One that `loadcap run` started would keep the port, and the service would fail to start for ever."""
    order = []
    monkeypatch.setattr(service, "stop_detached", lambda *a: order.append("stop"))
    monkeypatch.setattr(install, "install_service", lambda *a, **k: order.append("service") or "x")
    monkeypatch.setattr(service, "start", lambda **k: order.append("start") or True)
    assert install.install(say=lambda *_: None, helpers=False) is True
    assert order == ["stop", "service", "start"]


def test_a_service_file_that_cannot_be_written_does_not_leave_loadcap_off(home, monkeypatch):
    """~/Library/LaunchAgents of root: init stopped the coordinator that ran and ended with a bare "Permission denied"."""
    def refuse(path, _text):
        raise PermissionError(13, "Permission denied", path)
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setattr(service, "port_busy", lambda: False)
    monkeypatch.setattr(install.system, "login_start", None)
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install, "_write_if_changed", refuse)
    monkeypatch.setattr(service, "start", lambda **_: True)
    said = []
    assert install.install(say=said.append, helpers=False) is True
    assert any("could not write %s: Permission denied" % service.plist_path() in s for s in said) and said[-1].startswith("running:  yes")
    assert install.install(say=said.append, helpers=False, load=False) is False


def test_no_unit_is_written_without_a_user_session(default_instance, monkeypatch):
    monkeypatch.setattr(install.platform, "system", lambda: "Linux")
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(service, "systemd_available", lambda: False)
    msg = install.install_service()
    assert msg.startswith("skipped: no systemd user session") and not os.path.exists(service.unit_path())


def test_uninstall_of_another_instance_leaves_the_service(home, monkeypatch):
    path = service.plist_path() if service.is_mac() else service.unit_path()
    os.makedirs(os.path.dirname(path))
    open(path, "w").close()
    monkeypatch.setattr(service, "launchd_loaded", lambda: pytest.fail("looked at the default instance's service"))
    install.uninstall(say=lambda *_: None)              # LOADCAP_PORT and LOADCAP_HOME are set (conftest.py)
    assert os.path.exists(path)


@pytest.mark.parametrize("ran", [True, False])
def test_uninstall_says_that_it_stopped_the_coordinator_and_what_comes_next(home, monkeypatch, ran):
    up, said = [ran], []
    monkeypatch.setattr(service, "healthy", lambda **_: up[0])
    monkeypatch.setattr(service, "stop", lambda **_: up.__setitem__(0, False))
    assert install.uninstall(say=said.append)
    assert ("stopped the coordinator" in said) is ran
    assert "loadcap agents uninstall --all" in said[-1] and ("scoop" if install.system.WINDOWS else "brew") + " uninstall loadcap" in said[-1] and "pipx uninstall loadcap" in said[-1]
    assert "`pip uninstall loadcap`" in said[-1]
    assert "open sessions" in said[-1]          # (one that ran `loadcap run` now would start it again, and it outlived the package)


def test_uninstall_names_the_files_that_loadcap_hook_saved(home, monkeypatch, capsys):
    monkeypatch.setattr(service, "healthy", lambda **_: False)
    for k in ("CLINE_DIR", "COPILOT_HOME", "CRUSH_GLOBAL_CONFIG", "KILO_CONFIG_DIR", "OPENCODE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "QWEN_HOME"):
        monkeypatch.delenv(k, raising=False)
    others, said = shims.other_agents(), []
    assert others.left() is None
    (home / ".copilot" / "hooks").mkdir(parents=True)
    (home / ".copilot" / "hooks" / "loadcap.json").write_text("{}")        # not loadcap's
    assert others.write("cursor") == 0 and others.write("qwen") == 0
    install.uninstall(say=said.append)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["agents", "uninstall", "--codex"])
    assert "loadcap hook" not in capsys.readouterr().out                    # the user asked about Codex alone
    with pytest.raises(SystemExit):
        cli.main(["agents", "uninstall", "--all"])
    for text in ("\n".join(said), capsys.readouterr().out):
        assert str(home / ".cursor" / "hooks.json") in text and str(home / ".qwen" / "extensions" / "loadcap") in text
        assert ".copilot" not in text


def test_uninstall_all_deletes_what_loadcap_hook_saved_unless_it_was_changed(home, monkeypatch, capsys):
    for k in ("CLINE_DIR", "COPILOT_HOME", "CRUSH_GLOBAL_CONFIG", "KILO_CONFIG_DIR", "OPENCODE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "QWEN_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(k, raising=False)
    others = shims.other_agents()
    (home / ".config").mkdir()
    (home / ".qwen").mkdir()
    (home / ".qwen" / "settings.json").write_text("{}")
    assert [others.write(n) for n in others.FILES] == [0] * len(others.FILES)
    mine = home / ".cursor" / "hooks.json"
    mine.write_text(mine.read_text() + "\n")
    (home / ".cline" / "hooks" / "mine.sh").write_text("")
    with pytest.raises(SystemExit):
        cli.main(["agents", "uninstall", "--all"])
    left = sorted(os.path.relpath(os.path.join(d, n), str(home)).replace(os.sep, "/") for d, dirs, names in os.walk(str(home)) for n in names + [x for x in dirs if not os.listdir(os.path.join(d, x))])
    assert [n for n in left if "loadcap-home" not in n] == [".cline/hooks/mine.sh", ".config", ".cursor/hooks.json", ".qwen/settings.json"]
    assert "Delete what `loadcap hook` saved (if it has hooks of your own, only loadcap's): %s\n" % mine in capsys.readouterr().out


def test_what_a_running_coordinator_uses_is_not_deleted(home, monkeypatch):
    """`loadcap serve` in another terminal: it went on without its database, and later runs hung for a minute."""
    data, said = home / "lc", []
    data.mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(data))
    monkeypatch.setattr(service, "healthy", lambda *_, **__: True)
    assert install.uninstall(say=said.append, purge=True) is False
    assert data.exists() and "loadcap still runs at" in said[0] and "kept %s" % data in said[1]


def test_a_folder_with_other_files_in_it_is_not_deleted(home, monkeypatch):
    said = []
    for name in ("logs", "photos"):
        (home / name).mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(home))
    monkeypatch.setattr(service, "stop", lambda **_: True)
    assert install.uninstall(say=said.append, purge=True) is False
    assert (home / "photos").exists() and (home / "logs").exists() and "photos" in said[0]


@pytest.fixture
def data(tmp_path, monkeypatch):
    """The data folder of an instance that has stopped."""
    folder = tmp_path / "loadcap-home"
    folder.mkdir()
    (folder / "state.db").touch()
    monkeypatch.setenv("LOADCAP_HOME", str(folder))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.setattr(service, "stop", lambda **_: None)
    return folder


@pytest.mark.parametrize("remaining, said", [
    ("directory", "could not remove all of %s"), ("dangling-link", "could not remove all of %s"), ("unknown", "could not verify removal of %s"),
    ("absent", "removed %s"), (None, "removed %s")])
def test_purge_reports_whether_data_folder_was_removed(data, monkeypatch, remaining, said):
    if remaining in ("dangling-link", "absent"):
        shutil.rmtree(str(data))
    if remaining == "dangling-link":
        data.symlink_to(data.parent / "missing")
    if remaining in ("directory", "unknown"):
        monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)
    lstat = os.lstat

    def inaccessible(path, *args, **kwargs):
        if str(path) == str(data):
            raise PermissionError(str(path))
        return lstat(path, *args, **kwargs)

    messages = []
    with monkeypatch.context() as m:
        if remaining == "unknown":
            m.setattr(install.os, "lstat", inaccessible)
        assert install.uninstall(say=messages.append, purge=True) is (said == "removed %s")
    assert os.path.lexists(data) is (said != "removed %s")
    assert any(said % data in message for message in messages) and ("removed %s" % data in messages) is (said == "removed %s")
    assert any("loadcap agents uninstall --all" in message for message in messages)


def test_purge_on_a_disk_where_macos_keeps_files_beside_each_other(data):
    """exFAT, some network disks: ._logs beside logs. They are not the user's, whose own files still keep the folder."""
    for name in ("logs", "run"):
        (data / name).mkdir()
    for name in ("._logs", "._run", "._state.db", "._config.json"):
        (data / name).touch()
    (data / "notes.txt").touch()
    said = []
    assert not install.uninstall(say=said.append, purge=True) and (data / "logs").exists()
    assert any("did not make everything in it (notes.txt)" in m for m in said)
    (data / "notes.txt").unlink()
    assert install.uninstall(say=said.append, purge=True) and not data.exists()


def test_purge_says_that_the_data_folder_is_a_link(data):
    """Moved to another disk, with a link in its place: nothing is removed through it, and that is what is said."""
    there = data.parent / "other disk"
    data.rename(there)
    data.symlink_to(there, target_is_directory=True)
    said = []
    assert not install.uninstall(say=said.append, purge=True)
    assert (there / "state.db").exists() and os.path.islink(str(data))
    assert any("it is a link to %s" % os.path.realpath(str(there)) in m for m in said) and not any("could not" in m for m in said)


@pytest.mark.parametrize("options, incomplete, expected, said", [
    ([], False, 0, "kept %s"), (["--purge"], False, 0, "removed %s"), (["--purge"], True, 1, "could not remove all of %s"),
])
def test_uninstall_cli_exit_status(data, monkeypatch, capsys, options, incomplete, expected, said):
    from loadcap import cli
    if incomplete:
        monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)
    with pytest.raises(SystemExit) as exited:
        cli.main(["uninstall"] + options)
    assert exited.value.code == expected
    assert data.exists() is (said != "removed %s")
    output = capsys.readouterr().out
    assert "loadcap agents uninstall --all" in output and said % data in output


@pytest.mark.parametrize("options", [[], ["--purge"]])
def test_uninstall_ends_the_keep_awake_process(data, capsys, options):
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])      # (Windows alone has no sleep)
    state = cli._awake_state()
    try:
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, "w") as f:
            json.dump({"pid": holder.pid, "cmd": "time.sleep(60)", "until": time.time() + 3600}, f)
        with pytest.raises(SystemExit) as exited:
            cli.main(["uninstall"] + options)
        assert exited.value.code == 0
        holder.wait(timeout=5)
        assert "keep-awake released" in capsys.readouterr().out
    finally:
        if holder.poll() is None:
            holder.terminate()
            holder.wait(timeout=5)


def test_uninstall_does_not_report_releasing_a_missing_keep_awake_process(data, capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["uninstall"])
    assert exited.value.code == 0
    assert "keep-awake released" not in capsys.readouterr().out


@pytest.mark.parametrize("person", [True, False])
def test_uninstall_asks_only_a_person_for_the_reason(data, monkeypatch, capsys, person):
    from loadcap import cli, init_asks, report
    monkeypatch.setattr(init_asks, "person_reads", lambda: person)
    with pytest.raises(SystemExit) as exited:
        cli.main(["uninstall"])
    assert exited.value.code == 0 and (report.TELL in capsys.readouterr().out) is person


def test_an_upgrade_with_the_same_helpers_builds_nothing(home, tmp_path, monkeypatch):
    """Each upgrade writes the Swift sources anew. By their dates, `loadcap doctor` asked for `loadcap init` after every one."""
    from loadcap import doctor
    src = tmp_path / "helpers"
    src.mkdir()
    for h in install.HELPERS:
        (src / (h + ".swift")).write_text("// 1")
    ran = []

    class Swiftc:
        returncode = 0

        def __init__(self, argv, **_):
            ran.append(argv[-1])
            with open(argv[3], "w") as f:
                f.write("built")
            os.chmod(argv[3], 0o755)

        def communicate(self, timeout=None):
            return "", None

    def upgrade(text):
        for h in install.HELPERS:
            (src / (h + ".swift")).write_text(text)
            os.utime(src / (h + ".swift"), (2e9, 2e9))         # (newer than what was built)
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install, "find_swiftc", lambda: "/usr/bin/swiftc")
    monkeypatch.setattr(install.subprocess, "Popen", Swiftc)
    monkeypatch.setattr(install, "SRC", str(src))
    monkeypatch.setattr(doctor, "ISOLATED", False)
    install.make_home()
    assert set(install.compile_helpers().values()) == {"built"}
    upgrade("// 1")
    assert doctor.check_helpers()[0] == doctor.OK
    assert set(install.compile_helpers().values()) == {"up to date"} and len(ran) == 2
    upgrade("// 2")
    assert doctor.check_helpers()[0] == doctor.TODO
    assert set(install.compile_helpers().values()) == {"built"} and len(ran) == 4
    assert doctor.check_helpers()[0] == doctor.OK


def test_the_swiftc_stub_is_not_run(home, monkeypatch):
    """Without the Command Line Tools, /usr/bin/swiftc opens a dialog instead of compiling."""
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 2))
    monkeypatch.setattr(install.subprocess, "Popen", lambda *a, **k: pytest.fail("ran swiftc"))
    out = install.compile_helpers(say=lambda *_: None)
    assert all(v.startswith("skipped") for v in out.values())


@pytest.mark.parametrize("up, words", [(False, "Start it with: loadcap start"), (True, "it is running already")])
def test_init_without_loading_says_whether_loadcap_runs(home, monkeypatch, capsys, up, words):
    from loadcap import cli
    monkeypatch.setattr(install, "install", lambda **_: True)
    monkeypatch.setattr(service, "healthy", lambda **_: up)
    with pytest.raises(SystemExit) as e:
        cli.main(["init", "--no-load"])
    assert e.value.code == 0 and words in capsys.readouterr().out.splitlines()[-1]


@pytest.mark.parametrize("left_by, found, line", [
    ("uv-receipt.toml", False, "`uv tool update-shell`"), ("pipx_metadata.json", False, "`pipx ensurepath`"),
    ("uv-receipt.toml", True, None), (None, False, None)])
def test_init_says_that_only_a_new_terminal_finds_the_command(home, tmp_path, monkeypatch, capsys, left_by, found, line):
    """uv and pipx put `loadcap` in a folder that a new computer doesn't have in PATH: the next thing typed was "command not found"."""
    from loadcap import check
    monkeypatch.setattr(install, "install", lambda **_: True)
    monkeypatch.setattr(check, "show", lambda *_: None)
    monkeypatch.setattr(install.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(install.shutil, "which", lambda name: "/somewhere/" + name if found else None)
    if left_by:
        (tmp_path / left_by).write_text("")
    with pytest.raises(SystemExit) as e:
        cli.main(["init"])
    last = capsys.readouterr().out.splitlines()[-1]
    assert e.value.code == 0 and (line in last and "Open a new one" in last if line else last.startswith("Done in "))
