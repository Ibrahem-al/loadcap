import os
import socket
import subprocess
import sys
import time

import pytest

from loadcap import service


def test_url_and_port_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("LOADCAP_PORT", "7811")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    assert service.url() == "http://127.0.0.1:7811"


def test_stop_never_signals_a_process_that_is_not_our_coordinator(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setenv("LOADCAP_PORT", "7812")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "run").mkdir()
        (tmp_path / "run" / "coordinator.pid").write_text(str(other.pid))   # a stale pid file naming someone else
        assert service.is_our_coordinator(other.pid) is False
        service.stop(quiet=True)
        time.sleep(0.2)
        assert other.poll() is None, "stop() killed a process that is not a loadcap coordinator"
    finally:
        other.kill()
        other.wait()


def test_healthy_is_false_when_nothing_listens(monkeypatch):
    monkeypatch.setenv("LOADCAP_PORT", "1")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    assert service.healthy(timeout=0.2) is False


def test_start_and_stop_a_detached_coordinator(tmp_path, monkeypatch, capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setenv("LOADCAP_PORT", str(port))
    monkeypatch.setenv("LOADCAP_NO_SLEEPWATCH", "1")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    try:
        assert service.start(wait=20) is True
        said = capsys.readouterr().out
        assert said.startswith("loadcap coordinator started: http://127.0.0.1:%d\n" % port)
        assert all(w in said for w in ("dashboard", "loadcap doctor", "loadcap shutdown"))
        assert service.healthy()
        pid = int((tmp_path / "run" / "coordinator.pid").read_text())
        assert service.is_our_coordinator(pid)
        assert service.start(quiet=True) is True        # idempotent: already up
    finally:
        service.stop(quiet=True)
    assert not service.healthy()
    assert not os.path.exists(tmp_path / "run" / "coordinator.pid")


# ------------------------------------------------------------------------- a start that cannot work says why, at once
@pytest.fixture
def instance(tmp_path, monkeypatch):
    """A free port and a data folder of its own; LOADCAP_* and sandbox variables of the caller are out of the way."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    for k in ("LOADCAP_URL", "LOADCAP_DB", "LOADCAP_ISOLATED", "CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LOADCAP_PORT", str(port))
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))
    yield port
    service.stop(quiet=True)


def failed_start(capsys, wait=30, at_most=15):
    t0 = time.time()
    assert service.start(wait=wait) is False
    assert time.time() - t0 < at_most, "it waited although the outcome was known"
    err = capsys.readouterr().err
    assert service.problem in err
    return err


def test_start_shows_the_reason_when_the_coordinator_exits(instance, tmp_path, monkeypatch, capsys):
    (tmp_path / "lc" / "logs").mkdir(parents=True)
    (tmp_path / "lc" / "logs" / "coordinator.log").write_text("an old line\n")
    monkeypatch.setattr(service, "server_argv", lambda: [sys.executable, "-c", "raise SystemExit('refusing: because')"])
    err = failed_start(capsys)
    assert "refusing: because" in err and "coordinator.log" in err and "old line" not in err


def test_a_port_without_its_own_data_folder_says_to_set_both(instance, home, monkeypatch, capsys):
    monkeypatch.delenv("LOADCAP_HOME")
    err = failed_start(capsys, at_most=5)
    if os.name == "nt":
        assert "setx LOADCAP_PORT %d & setx LOADCAP_HOME" % instance in err
    else:
        assert "export LOADCAP_PORT=%d LOADCAP_HOME=~/.loadcap-%d" % (instance, instance) in err
    assert not (home / ".loadcap").exists()


def test_a_taken_port_is_named(instance, capsys):
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", instance))
        other.listen(16)
        err = failed_start(capsys)
    assert "port %d is in use" % instance in err and ("setx LOADCAP_PORT " if os.name == "nt" else "export LOADCAP_PORT=") in err


def test_an_unusable_data_folder_is_named(instance, tmp_path, monkeypatch, capsys):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "file" / "lc"))
    err = failed_start(capsys, at_most=5)
    assert str(tmp_path / "file" / "lc") in err and "LOADCAP_HOME" in err


def test_a_unit_file_without_a_user_session_does_not_own_the_coordinator(home, monkeypatch):
    """Containers and WSL: systemctl may exist, but `systemctl --user` cannot start anything."""
    monkeypatch.delenv("LOADCAP_HOME")
    monkeypatch.delenv("LOADCAP_PORT")
    monkeypatch.setattr(service, "is_mac", lambda: False)
    monkeypatch.setattr(service.shutil, "which", lambda name: "/bin/" + name)
    os.makedirs(os.path.dirname(service.unit_path()))
    open(service.unit_path(), "w").close()
    monkeypatch.setattr(service, "systemd_available", lambda: False)
    assert service._service_owns_default() is None
    monkeypatch.setattr(service, "systemd_available", lambda: True)
    assert service._service_owns_default() == "systemd"


@pytest.fixture
def systemd(instance, tmp_path, monkeypatch):
    """A unit that has crashed: systemd waits out its RestartSec. -> the systemctl calls made."""
    calls = []

    def run(argv, **_):
        calls.append(argv[2])
        if argv[2] == "restart":        # it starts, fails and waits again
            with open(service.log_path(), "a") as f:
                f.write("ERROR:    Traceback\nsqlite3.OperationalError: disk I/O error\n\n"
                        "ERROR:    Application startup failed. Exiting.\n")
        return subprocess.CompletedProcess(argv, 0, "activating\n", "")
    (tmp_path / "lc" / "logs").mkdir(parents=True)
    monkeypatch.setattr(service, "_service_owns_default", lambda: "systemd")
    monkeypatch.setattr(service.subprocess, "run", run)
    yield calls
    monkeypatch.undo()


def test_a_crashed_unit_is_restarted_and_its_reason_shown_at_once(systemd, capsys):
    err = failed_start(capsys, at_most=5)
    assert "restart" in systemd         # `systemctl start` would do nothing until RestartSec is over
    assert "stopped right after starting: sqlite3.OperationalError: disk I/O error" in err


def test_unloading_waits_until_the_old_coordinator_is_gone(monkeypatch):
    """launchctl bootout returns while it is still shutting down, with the port taken."""
    states = [True, True, False]
    monkeypatch.setattr(service, "_launchctl", lambda *a: None)
    monkeypatch.setattr(service, "launchd_loaded", lambda: states.pop(0))
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    service.launchd_unload()
    assert states == []
