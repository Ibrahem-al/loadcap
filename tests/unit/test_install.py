import os
import plistlib
import subprocess

import pytest

from loadcap import install, service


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


def test_service_is_not_installed_for_a_non_default_instance(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    assert install.install_service(load=False).startswith("skipped")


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
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    out = install.compile_helpers(say=lambda *_: None)
    assert set(out) == set(install.HELPERS) and all(v.startswith("skipped") for v in out.values())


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
    loaded, calls = [True], []

    def launchctl(*args):
        calls.append(args[0])
        if args[0] == "print":
            return subprocess.CompletedProcess(args, 0 if loaded[0] else 113, "", "")
        loaded[0] = args[0] != "bootout"
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(service, "_launchctl", launchctl)
    install.install_service()
    calls.clear()
    assert install.install_service().startswith("launchd agent")        # the file has not changed
    assert [c for c in calls if c != "print"] == ["bootout", "bootstrap"]


def test_install_replaces_a_coordinator_started_without_the_service(home, monkeypatch):
    """One that `loadcap run` started would keep the port, and the service would fail to start for ever."""
    order = []
    monkeypatch.setattr(service, "stop_detached", lambda *a: order.append("stop"))
    monkeypatch.setattr(install, "install_service", lambda *a, **k: order.append("service") or "x")
    monkeypatch.setattr(service, "start", lambda **k: order.append("start") or True)
    assert install.install(say=lambda *_: None, helpers=False) is True
    assert order == ["stop", "service", "start"]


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
    assert "loadcap agents uninstall --all" in said[-1] and "brew uninstall loadcap" in said[-1] and "pipx uninstall loadcap" in said[-1]


def test_a_folder_with_other_files_in_it_is_not_deleted(tmp_path, monkeypatch):
    said = []
    for name in ("logs", "photos"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setattr(service, "stop", lambda **_: True)
    assert install.uninstall(say=said.append, purge=True) is False
    assert (tmp_path / "photos").exists() and (tmp_path / "logs").exists() and "photos" in said[0]


@pytest.mark.parametrize("remaining", ["directory", "dangling-link", "absent", None])
def test_purge_reports_whether_data_folder_was_removed(tmp_path, monkeypatch, remaining):
    data = tmp_path / "loadcap-home"
    monkeypatch.setenv("LOADCAP_HOME", str(data))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.setattr(service, "stop", lambda **_: None)
    if remaining == "dangling-link":
        data.symlink_to(tmp_path / "missing")
    elif remaining != "absent":
        data.mkdir()
        (data / "state.db").touch()
    if remaining == "directory":
        monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)

    messages = []
    removed = remaining in (None, "absent")
    assert install.uninstall(say=messages.append, purge=True) is removed
    if not removed:
        assert os.path.lexists(data)
        assert "could not remove all of %s" % data in messages[0]
        assert "removed %s" % data not in messages
    else:
        assert not data.exists()
        assert "removed %s" % data in messages
    assert any("loadcap agents uninstall --all" in message for message in messages)


def test_purge_reports_error_if_removal_cannot_be_verified(tmp_path, monkeypatch):
    data = tmp_path / "loadcap-home"
    data.mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(data))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.setattr(service, "stop", lambda **_: None)
    monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)
    lstat = os.lstat

    def inaccessible(path, *args, **kwargs):
        if str(path) == str(data):
            raise PermissionError(str(path))
        return lstat(path, *args, **kwargs)

    messages = []
    with monkeypatch.context() as m:
        m.setattr(install.os, "lstat", inaccessible)
        assert install.uninstall(say=messages.append, purge=True) is False
    assert messages[0] == "could not verify removal of %s" % data
    assert any("loadcap agents uninstall --all" in message for message in messages)


@pytest.mark.parametrize("purge,incomplete,expected", [
    (False, False, 0), (True, False, 0), (True, True, 1),
])
def test_uninstall_cli_exit_status(tmp_path, monkeypatch, capsys, purge, incomplete, expected):
    from loadcap import cli

    data = tmp_path / "loadcap-home"
    data.mkdir()
    monkeypatch.setenv("LOADCAP_HOME", str(data))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.setattr(service, "stop", lambda **_: None)
    if incomplete:
        monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)
    args = ["uninstall", "--purge"] if purge else ["uninstall"]
    with pytest.raises(SystemExit) as exited:
        cli.main(args)
    assert exited.value.code == expected
    assert data.exists() is (not purge or incomplete)
    output = capsys.readouterr().out
    assert "loadcap agents uninstall --all" in output
    if not purge:
        assert "kept %s" % data in output
    elif incomplete:
        assert "could not remove all of %s" % data in output
    else:
        assert "removed %s" % data in output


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
