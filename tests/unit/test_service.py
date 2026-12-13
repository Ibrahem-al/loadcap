import os
import subprocess
import sys
import time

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


def test_start_and_stop_a_detached_coordinator(tmp_path, monkeypatch):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setenv("LOADCAP_PORT", str(port))
    monkeypatch.setenv("LOADCAP_NO_SLEEPWATCH", "1")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    try:
        assert service.start(quiet=True, wait=20) is True
        assert service.healthy()
        pid = int((tmp_path / "run" / "coordinator.pid").read_text())
        assert service.is_our_coordinator(pid)
        assert service.start(quiet=True) is True        # idempotent: already up
    finally:
        service.stop(quiet=True)
    assert not service.healthy()
    assert not os.path.exists(tmp_path / "run" / "coordinator.pid")
