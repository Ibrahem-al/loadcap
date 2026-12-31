"""tests/instance.py: the port of a test coordinator can be taken in the moment before it starts."""
import os
import socket
import sys
import signal
import subprocess
import time
import urllib.error
import urllib.request
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tests"))
from instance import Instance, PortTaken  # noqa: E402


def test_cleanup_removes_the_temporary_home():
    inst = Instance()
    with inst:
        assert os.path.isfile(os.path.join(inst.home, "coordinator.log"))
    assert not os.path.exists(inst.home)


@pytest.mark.parametrize("dev", [False, True])
def test_only_with_dev_the_development_page_may_change_something(dev):
    with Instance(dev=dev) as inst:
        ask = urllib.request.Request(inst.url + "/settings", b"{}", {"Content-Type": "application/json", "Origin": "http://localhost:5173"},
                                     method="PUT")
        if dev:
            assert urllib.request.urlopen(ask, timeout=10).status == 200
        else:
            with pytest.raises(urllib.error.HTTPError, match="403"):
                urllib.request.urlopen(ask, timeout=10)


@pytest.fixture
def other():
    """Another program that listens on a port."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(5)
        yield s


def test_a_port_that_was_taken_meanwhile_is_replaced(other, monkeypatch):
    monkeypatch.delenv("LOADCAP_TEST_PORT", raising=False)
    inst = Instance()
    taken = inst.port = other.getsockname()[1]
    with inst:
        assert inst.port != taken and inst.url.endswith(":%d" % inst.port)
        assert inst.env()["LOADCAP_PORT"] == str(inst.port)
        assert not inst._own_port                       # (from now on somebody may know the address)


def test_a_port_somebody_asked_for_stays(other):
    inst = Instance(port=other.getsockname()[1])
    try:
        with pytest.raises(PortTaken):
            inst.start()
    finally:
        inst.cleanup()


def test_the_coordinator_itself_finds_it_taken(other, monkeypatch):
    """The race as it happened: free when it was looked at, taken when the coordinator wanted it."""
    monkeypatch.delenv("LOADCAP_TEST_PORT", raising=False)
    inst = Instance()
    taken = inst.port = other.getsockname()[1]
    real, looks = socket.socket.bind, []

    def bind(s, address):
        if address == ("127.0.0.1", taken):
            looks.append(address)
            return None
        return real(s, address)
    monkeypatch.setattr(socket.socket, "bind", bind)
    with inst:
        assert looks and inst.port != taken
        with open(os.path.join(inst.home, "coordinator.log")) as f:
            said = f.read()
        assert "port %d is taken" % taken in said



@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP is unavailable on Windows")
def test_a_test_instance_that_receives_sighup_cleans_up_its_coordinator(tmp_path):
    script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "instance.py",
    )

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ, TMPDIR=str(tmp_path), LOADCAP_PORT=str(port))

    proc = subprocess.Popen(
        [sys.executable, script, "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )

    try:
        line = proc.stdout.readline()
        assert "test instance up:" in line, "Unexpected output: %r" % line

        home = line.rsplit("(home ", 1)[1].strip().rstrip(")")

        proc.send_signal(signal.SIGHUP)

        assert proc.wait(timeout=20) == 129

        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                urllib.request.urlopen(
                    "http://127.0.0.1:%d/health" % port,
                    timeout=0.5,
                )
            except OSError:
                break
            time.sleep(0.1)
        else:
            pytest.fail("Coordinator is still listening on port %d" % port)

        assert not os.path.exists(home), "Temporary coordinator home was not removed: %s" % home

    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
