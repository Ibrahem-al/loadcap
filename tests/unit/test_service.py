import errno
import io
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import psutil
import pytest

from loadcap import __version__, cli, db, doctor, install, project_file, run_cmd, run_guard, run_limits, server, service, system

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from instance import Instance  # noqa: E402
from quick_queue import FrequentChecks  # noqa: E402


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


@pytest.mark.parametrize("windows, url, error, waits", [
    (True, "http://127.0.0.1:9", ConnectionRefusedError, 0.1), (True, "http://192.0.2.1:9", socket.timeout, 1),
    (False, "http://127.0.0.1:9", socket.timeout, 1)])
def test_it_is_known_soon_that_nobody_listens(monkeypatch, windows, url, error, waits):
    """Windows needs 2 s to say that of a port of this machine, and every command waited for it."""
    asked = []

    def nobody(_address, timeout, _source=None):
        asked.append(timeout)
        raise socket.timeout("timed out")
    monkeypatch.setattr(service.system, "WINDOWS", windows)
    monkeypatch.setattr(service.socket, "create_connection", nobody)
    monkeypatch.setattr(service, "_listens", lambda port: port != 9)
    monkeypatch.setenv("LOADCAP_URL", url)
    monkeypatch.setenv("no_proxy", "*")
    with pytest.raises(urllib.error.URLError) as e:
        service.urlopen(url + "/health", timeout=1)
    assert type(e.value.reason) is error and asked == [waits]
    assert service.port_busy() is (not windows) and asked == [waits, waits]     # (elsewhere a free port of this machine refuses at once)


def test_a_coordinator_that_is_out_of_breath_is_there(monkeypatch):
    """The short limit is for the connection alone: Windows takes that, whatever the coordinator does. The answer may take long."""
    monkeypatch.setattr(service.system, "WINDOWS", True)
    with socket.socket() as slow:
        slow.bind(("127.0.0.1", 0))
        slow.listen(5)
        monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:%d" % slow.getsockname()[1])
        assert service.port_busy() and not service.healthy(timeout=0.1)

        def answer():
            time.sleep(10 * service.CONNECT_S)
            for _ in range(3):              # (the two that have given up are still in the line)
                s = slow.accept()[0]
                with s:
                    try:
                        s.recv(1000)
                        s.sendall(b"HTTP/1.0 200 OK\r\n\r\nok")
                    except OSError:
                        pass
        t = threading.Thread(target=answer, daemon=True)
        t.start()
        assert service.healthy(timeout=30)
        t.join(30)


@pytest.mark.skipif(os.name != "nt", reason="Windows' own line of waiting connections, and its list of ports")
def test_a_coordinator_with_a_full_line_is_there(monkeypatch):
    """Windows then answers as if nobody listened. The command must not run past the queue for that: it asks again."""
    with socket.socket() as full:
        full.bind(("127.0.0.1", 0))
        full.listen(1)
        monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:%d" % full.getsockname()[1])
        waiting = []
        try:
            with pytest.raises(socket.timeout):
                while len(waiting) < 50:
                    waiting.append(socket.create_connection(full.getsockname(), 0.3))
            assert service.port_busy() is True

            def answer():
                for s in waiting:           # (they say nothing)
                    s.close()
                while True:
                    try:
                        s = full.accept()[0]
                    except OSError:         # (the end of the test)
                        return
                    with s:
                        try:
                            s.recv(1000)
                            s.sendall(b"HTTP/1.0 200 OK\r\n\r\nok")
                        except OSError:
                            pass
            look = service._listens

            def room_now(port):
                there = look(port)
                threading.Thread(target=answer, daemon=True).start()
                return there
            monkeypatch.setattr(service, "_listens", room_now)
            assert service.healthy(timeout=30)
        finally:
            for s in waiting:
                s.close()
    assert service.port_busy() is False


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
        if os.name != "nt":     # an app that ends all that descends from a terminal must not find it there
            assert psutil.Process(pid).ppid() != os.getpid()
        assert service.start(quiet=True) is True        # idempotent: already up
        assert service.start() is True and capsys.readouterr().out == "loadcap coordinator is running: http://127.0.0.1:%d\n" % port
        monkeypatch.setattr("loadcap.check.__version__", "99.0")      # (upgraded, and the old one still runs)
        assert service.start(quiet=True) is True and capsys.readouterr().out == ""
        assert service.start() is True
        assert "loadcap %s is still running, and 99.0 is installed: loadcap shutdown, then loadcap start\n" % __version__ in capsys.readouterr().out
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
    for k in ("LOADCAP_URL", "LOADCAP_DB", "LOADCAP_ISOLATED", "CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME", "SANDBOX"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LOADCAP_PORT", str(port))
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))
    yield port
    service.stop(quiet=True)


class Clock(object):
    """In the place of `time` in service.py: its pauses take no time, and all that it says is as if they had."""
    now = 1.8e9

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds


def test_a_clock_that_is_set_back_does_not_make_it_wait_longer(monkeypatch):
    clock, asked = Clock(), []
    monkeypatch.setattr(service, "time", clock)
    monkeypatch.setattr(clock, "time", lambda: -3600.0 * len(asked))
    monkeypatch.setattr(service, "healthy", lambda: asked.append(1) or len(asked) > 1000)
    assert service.wait_healthy(5) is False and len(asked) < 50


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
    err = failed_start(capsys)
    if os.name == "nt":
        # (lines that both cmd and PowerShell take)
        lines = [x.strip() for x in err.splitlines()]
        assert "setx LOADCAP_PORT %d" % instance in lines and 'setx LOADCAP_HOME "%s"' % (home / (".loadcap-%d" % instance)) in lines
        assert "open a new terminal" in err
    else:
        assert "export LOADCAP_PORT=%d LOADCAP_HOME=~/.loadcap-%d" % (instance, instance) in err
    assert not (home / ".loadcap").exists()


def test_a_coordinator_gets_no_folder_of_the_project_in_its_paths(home, tmp_path, monkeypatch):
    """`loadcap start` in a terminal with the project's .venv: the coordinator goes on for days, for all projects."""
    monkeypatch.setattr(service, "TEMPORARY", ())           # (this test is in a temporary folder)
    for k in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(k, str(tmp_path / "t"))
    project, conda = home / "w" / "project", str(home / "miniconda3" / "bin")
    venv = str(project / ".venv" / "bin")
    system = "/usr/bin" if os.name != "nt" else os.path.join(os.environ["SYSTEMROOT"], "System32")
    for d in (venv, conda, project / "web", project / ".git", tmp_path / "t" / "bin"):
        os.makedirs(str(d))
    others = [venv.upper(), venv.replace("\\", "/"), "\\\\?\\" + venv] if os.name == "nt" else [str(project / "link")]
    if os.name != "nt":
        (project / "link").symlink_to(conda)
        (home / "to-project").symlink_to(project)
        others.append(str(home / "to-project" / ".venv" / "bin"))
        if os.path.exists(str(project).upper()):            # (macOS: capitals make no difference)
            others.append(str(project).upper() + "/.venv/bin")
    monkeypatch.setenv("PATH", os.pathsep.join([venv, "node_modules/.bin", "", str(tmp_path / "t" / "bin")] + others + [conda, system]))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(project), conda]))
    for cwd in (project, project / "web"):
        monkeypatch.chdir(cwd)
        env = service.server_env()
        assert env["PATH"].split(os.pathsep) == [conda, system]
        assert env["PYTHONPATH"].split(os.pathsep) == [service.package_parent(), conda]
    if os.name != "nt":                     # (git worktree remove, in another terminal)
        (project / "gone").mkdir()
        monkeypatch.chdir(project / "gone")
        monkeypatch.setenv("PWD", str(project / "gone"))
        (project / "gone").rmdir()
        assert service.server_env()["PATH"].split(os.pathsep) == [conda, system]
    else:
        monkeypatch.chdir(system)
        assert system in service.server_env()["PATH"].split(os.pathsep)
    monkeypatch.setenv("PATH", os.pathsep.join([venv, conda, system]))
    for cwd in (home, os.path.abspath(os.sep)):             # (then pyenv and conda are in "the project")
        monkeypatch.chdir(cwd)
        assert service.server_env()["PATH"].split(os.pathsep) == [conda, system]
    (home / "w" / "other" / "src").mkdir(parents=True)      # (its .venv is still active in another folder, or above this one)
    os.makedirs(str(home / "w" / "other" / "node_modules" / ".bin"))
    monkeypatch.setenv("PATH", os.pathsep.join([venv, str(home / "w" / "other" / "node_modules" / ".bin"), conda, system]))
    monkeypatch.chdir(home / "w" / "other" / "src")
    assert service.server_env()["PATH"].split(os.pathsep) == [conda, system]
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", venv)
    assert service.server_env()["PATH"] == (os.defpath if os.name != "nt" else "")


def test_a_relative_data_folder_is_the_same_one_for_the_coordinator(tmp_path, monkeypatch):
    """It starts in its data folder, and made another one in there."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOADCAP_HOME", "lc")
    assert service.server_env()["LOADCAP_HOME"] == service.home() == os.path.join(os.getcwd(), "lc")


def test_a_taken_port_is_named(instance, monkeypatch, capsys):
    healthy = service.healthy
    clock = Clock()
    monkeypatch.setattr(service, "healthy", lambda *a, **k: healthy(timeout=0.05))      # (it never answers)
    monkeypatch.setattr(service, "time", clock)
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", instance))
        other.listen(64)
        err = failed_start(capsys)
    assert clock.now - Clock.now < 5, "it waited although the outcome was known"
    assert "port %d is in use" % instance in err and ("setx LOADCAP_PORT " if os.name == "nt" else "export LOADCAP_PORT=") in err


def test_a_second_coordinator_changes_nothing(instance, tmp_path):
    """Its port is taken: it has to go before it opens the database that the first one uses."""
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "stopped").touch()
    env = {k: v for k, v in os.environ.items() if k != "LOADCAP_DB"}
    with socket.socket() as first:
        first.bind(("127.0.0.1", 0))
        first.listen(1)
        env.update(LOADCAP_HOME=str(tmp_path), LOADCAP_PORT=str(first.getsockname()[1]))
        r = subprocess.run([sys.executable, "-m", "loadcap.server"], env=env, capture_output=True, text=True, timeout=60)
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()] == ["run/stopped"]
    assert r.returncode == 1 and "is taken" in r.stderr, r.stderr


@pytest.mark.skipif(os.name == "nt", reason="stops a process with SIGSTOP")
@pytest.mark.parametrize("answers_again", (True, False))
def test_a_coordinator_that_is_only_slow_is_waited_for(instance, monkeypatch, capsys, answers_again):
    """Another one was started next to it, whose number replaced its own in the pid file: `loadcap shutdown` could not end it any
    more. And after 5 s it was taken for some other program, so commands ran outside the queue."""
    assert service.start(quiet=True, wait=60)
    with open(service.pid_file()) as f:
        pid = int(f.read())
    monkeypatch.setattr(service, "server_argv", lambda: pytest.fail("a second one was started"))
    asked, healthy = [], service.healthy

    def slow(*a, **k):
        asked.append(1)
        if len(asked) == 12 and answers_again:      # (it would have been given up after about 8)
            os.kill(pid, signal.SIGCONT)
        return healthy(timeout=5 if len(asked) >= 12 and answers_again else 0.05, **{k_: v for k_, v in k.items() if k_ != "timeout"})
    os.kill(pid, signal.SIGSTOP)
    try:
        monkeypatch.setattr(service, "healthy", slow)
        monkeypatch.setattr(service, "time", Clock())
        assert service.start(quiet=True, wait=60 if answers_again else 2) is answers_again
        assert answers_again or "it runs, but has not answered" in service.problem
        assert answers_again or "the coordinator runs, but does not answer" in cli.connection_error_text(ConnectionResetError())
        with open(service.pid_file()) as f:
            assert int(f.read()) == pid
    finally:
        os.kill(pid, signal.SIGCONT)
        monkeypatch.setattr(service, "time", time)
    monkeypatch.setattr(service, "healthy", healthy)
    service.stop(quiet=True)
    assert not service.is_our_coordinator(pid)


def test_shutdown_ends_a_coordinator_that_the_pid_file_does_not_name(instance, monkeypatch, tmp_path):
    """0.4.0 and 0.5.0 left the pid of a second one there, which had ended at once. After an upgrade the old version could then not be
    stopped, although `loadcap doctor` said to."""
    assert service.start(quiet=True, wait=60)
    with open(service.pid_file()) as f:
        pid = int(f.read())
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    with open(service.pid_file(), "w") as f:
        f.write(str(gone.pid))
    with monkeypatch.context() as m:        # (one that works in another data folder is not ours to stop)
        m.setenv("LOADCAP_HOME", str(tmp_path))
        assert service.stop(quiet=True) is False and service.is_our_coordinator(pid)
    assert service.stop(quiet=True)
    until = time.monotonic() + 10           # (Windows, in a virtual environment: pid is a starter that ends a moment after the coordinator)
    while service.is_our_coordinator(pid) and time.monotonic() < until:
        time.sleep(0.05)
    assert not service.is_our_coordinator(pid)


@pytest.mark.parametrize("moment", ["lock without a pid", "lock already gone"])
def test_starts_at_the_same_moment_start_one_coordinator(instance, monkeypatch, moment):
    """The second one only ended again, but the pid file named it: `loadcap shutdown` could not end the first one any more."""
    assert service.start(quiet=True, wait=60)
    with open(service.pid_file()) as f:
        pid = f.read()
    monkeypatch.setattr(service.system, "spawn_detached", lambda *a, **k: pytest.fail("a second one was started"))
    if moment == "lock without a pid":              # (its owner writes that right after it has made the folder)
        os.mkdir(os.path.join(os.path.dirname(service.pid_file()), "start.lock"))
        monkeypatch.setattr(service, "port_busy", lambda: False)
    assert service._spawn_detached(60)[0]
    with open(service.pid_file()) as f:
        assert f.read() == pid


def test_the_coordinator_that_has_the_port_names_itself(instance, monkeypatch):
    """Killed twice within a second, it was started by two waiting commands at once, and the pid file kept the number of the one that found
    the port taken: `tests/chaos.py` found no coordinator any more."""
    real = service._detached
    monkeypatch.setattr(service, "_detached", lambda: 1)     # (as if the other caller had written its own there)
    assert service.start(quiet=True, wait=60)
    monkeypatch.setattr(service, "_detached", real)
    pid = service._detached()
    assert pid and pid == service._unnamed() or os.name == "nt"
    first = open(service.pid_file()).read()
    env = dict(service.server_env(), **{service.DETACHED: "1"})
    assert subprocess.run(service.server_argv(), cwd=service.home(), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60).returncode == 1
    with open(service.pid_file()) as f:
        assert f.read() == first


def test_a_lock_that_was_left_without_a_pid_is_not_waited_for(instance):
    lock = os.path.join(service.home(), "run", "start.lock")
    os.makedirs(lock)
    os.utime(lock, (1, 1))
    assert service.start(quiet=True, wait=60) and not os.path.exists(lock)


@pytest.fixture
def stopped_one(instance, monkeypatch):
    """A real coordinator that has its port and gives no answer. -> its pid"""
    assert service.start(quiet=True, wait=60)
    with open(service.pid_file()) as f:
        pid = int(f.read())
    os.kill(pid, signal.SIGSTOP)
    with monkeypatch.context() as m:
        m.setattr(service, "healthy", lambda *a, **k: False)      # (as it would say after its time is up)
        m.setattr(service, "server_argv", lambda: pytest.fail("a second one was started"))
        yield pid
    os.kill(pid, signal.SIGCONT)


@pytest.mark.skipif(os.name == "nt", reason="stops a process with SIGSTOP")
@pytest.mark.parametrize("named", (False, True))
def test_loadcap_run_waits_for_a_coordinator_that_is_only_slow(stopped_one, instance, monkeypatch, named):
    """It was taken for some other program, and every command ran outside the queue at once. named: inside a command of `loadcap run`,
    which sets LOADCAP_URL."""
    if named:
        monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:%d" % instance)
    assert run_cmd.ensure_up() is True        # (from here on run_retry.Patient waits)
    assert service.start(quiet=True, wait=0) is False
    assert "it runs, but has not answered" in service.problem
    for words in (cli.connection_error_text(ConnectionResetError()), doctor.check_coordinator()[2]):
        assert "run" in words and "again" in words and "not a loadcap" not in words and "does not look like" not in words, words
    with open(service.pid_file()) as f:
        assert int(f.read()) == stopped_one
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:1")
    assert run_cmd.ensure_up() is False       # (another one than ours)


@pytest.mark.parametrize("owner", ("launchd", "systemd"))
def test_a_login_service_that_cannot_be_asked_in_time_counts_as_slow(instance, monkeypatch, owner):
    """launchctl gave no answer for 20 s: `loadcap status` ended with a traceback, and `loadcap start` said only that."""
    def late(*a, **k):
        raise subprocess.TimeoutExpired(a, 20)
    with monkeypatch.context() as m:
        m.setattr(service, "_service_owns_default", lambda: owner)
        m.setattr(service.subprocess, "run", late)
        m.setattr(service, "healthy", lambda *a, **k: False)
        m.setattr(service, "sandboxed", lambda: False)
        m.setattr(service, "port_busy", lambda: True)
        assert run_cmd.ensure_up() is True
        assert service.start(quiet=True, wait=0) is False and "it runs, but has not answered" in service.problem
        for words in (cli.connection_error_text(ConnectionResetError()), doctor.check_coordinator()[2]):
            assert "again in a few seconds" in words, words


def test_a_start_that_took_too_long_is_still_waited_for(monkeypatch):
    slow = iter((False, True))
    monkeypatch.setattr(service, "healthy", lambda **k: False)
    monkeypatch.setattr(service, "start", lambda **k: False)
    monkeypatch.setattr(service, "only_slow", lambda **k: next(slow))
    assert run_cmd.ensure_up() is True


def test_one_that_is_still_starting_is_waited_for(instance, monkeypatch):
    """No port yet when the time was up: every command ran at once, and the next one started a second coordinator."""
    code = "import time; time.sleep(120)"
    monkeypatch.setattr(service, "server_argv", lambda: [sys.executable, "-c", code, "-m", "loadcap.server"])
    monkeypatch.setattr(service, "healthy", lambda *a, **k: False)
    start = service.start
    monkeypatch.setattr(service, "start", lambda **k: start(quiet=True, wait=0.5))
    try:
        assert run_cmd.ensure_up() is True
        with open(service.pid_file()) as f:
            pid = int(f.read())
        assert run_cmd.ensure_up() is True
        with open(service.pid_file()) as f:
            assert int(f.read()) == pid
    finally:
        service.stop_detached()
    monkeypatch.setattr(service, "server_argv", lambda: [sys.executable, "-c", "raise SystemExit(1)"])
    assert run_cmd.ensure_up() is False       # (this one has ended)


@pytest.mark.parametrize("error", (ConnectionResetError, socket.timeout))
def test_a_port_where_too_many_wait_is_taken(instance, monkeypatch, error):
    def full(*a, **k):
        raise error()
    with monkeypatch.context() as m:        # (`instance` waits for a free port at the end)
        m.setattr(service, "connect", full)
        assert service.port_busy() is True
        m.setenv("LOADCAP_URL", "http://192.0.2.1:7777")
        assert service.port_busy() is False


def test_an_unusable_data_folder_is_named(instance, tmp_path, monkeypatch, capsys):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "file" / "lc"))
    err = failed_start(capsys)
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


@pytest.mark.skipif(os.name == "nt", reason="no systemd there")
@pytest.mark.parametrize("runtime, bus", [(None, None), ("", None), ("/custom", None), (None, "unix:path=/custom/bus")])
def test_a_user_session_is_found_after_su(monkeypatch, runtime, bus):
    """Find the session for both the probe and the unit command, without changing the environment of the next job."""
    own, isdir = "/run/user/%d" % os.getuid(), os.path.isdir
    for key, value in (("XDG_RUNTIME_DIR", runtime), ("DBUS_SESSION_BUS_ADDRESS", bus)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(service, "is_mac", lambda: False)
    monkeypatch.setattr(service.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(service.os.path, "isdir", lambda p: p == own or isdir(p))

    def run(argv, **kwargs):
        env = kwargs.get("env", os.environ)
        assert env.get("XDG_RUNTIME_DIR") == (runtime if bus else runtime or own)
        assert env.get("DBUS_SESSION_BUS_ADDRESS") == bus
        return subprocess.CompletedProcess(argv, 0, "active\n", "")
    monkeypatch.setattr(service.subprocess, "run", run)
    assert service.systemd_available()
    assert not service._between_restarts("systemd")
    assert os.environ.get("XDG_RUNTIME_DIR") == runtime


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
    monkeypatch.setattr(service, "missing_python", lambda: None)
    monkeypatch.setattr(service.subprocess, "run", run)
    yield calls
    monkeypatch.undo()


def test_a_crashed_unit_is_restarted_and_its_reason_shown_at_once(systemd, capsys):
    err = failed_start(capsys)
    assert "restart" in systemd         # `systemctl start` would do nothing until RestartSec is over
    assert "stopped right after starting: sqlite3.OperationalError: disk I/O error" in err


def test_a_unit_gets_its_deleted_folder_back(systemd, capsys):
    """Somebody has removed ~/.loadcap to begin anew. systemd starts nothing without the folder and the log in it."""
    shutil.rmtree(service.home())
    assert "disk I/O error" in failed_start(capsys) and "restart" in systemd     # (it could be tried)


def test_a_unit_that_cannot_write_its_log_is_not_tried(systemd, capsys):
    """~/.loadcap belongs to root after a `sudo loadcap`: systemd only says that the unit has failed."""
    os.mkdir(service.log_path())        # (as good as one of root's, and also when root runs the tests)
    assert "cannot write to loadcap's data folder" in failed_start(capsys) and "restart" not in systemd


def test_an_unusable_data_folder_is_named_with_what_is_wrong_in_it(instance):
    """The folder itself is often fine: one file in it belongs to root, or the disk that it links to is not connected."""
    lc, denied = service.home(), "Permission denied"
    assert "%s: %s. Fix" % (lc, denied) in service.home_unusable(PermissionError(13, denied, lc))
    log = os.path.join(lc, "logs", "coordinator.log")
    assert "%s: %s (%s). Fix" % (lc, denied, log) in service.home_unusable(PermissionError(13, denied, log))
    said = service.home_unusable(OSError(errno.EROFS, "Read-only file system", lc))
    assert "sandbox" in said and "LOADCAP_HOME" not in said      # (an agent that followed that would queue alone)
    os.symlink(os.path.join(os.path.dirname(lc), "gone"), lc)
    with pytest.raises(OSError) as e:
        service.make_home()
    said = service.home_unusable(e.value)
    assert "it is a link to" in said and "gone, which is not there" in said and "exists" not in said


@pytest.fixture
def launchd(instance, home, monkeypatch):
    """An instance that has a login service; launchctl's answers are the test's."""
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setenv("LOADCAP_NO_SLEEPWATCH", "1")
    if sys.pycache_prefix:              # (Apple's Python keeps it below the home folder: a new one is empty)
        monkeypatch.setenv("PYTHONPYCACHEPREFIX", sys.pycache_prefix)
    monkeypatch.setattr(service, "is_mac", lambda: True)
    answers = {}

    def launchctl(*a):
        code, out = answers.get(a[0], (0, ""))
        return subprocess.CompletedProcess(a, code, out, "")
    monkeypatch.setattr(service, "_launchctl", launchctl)
    os.makedirs(os.path.dirname(service.plist_path()))
    with open(service.plist_path(), "w") as f:
        f.write(install.plist_text())
    return answers


def test_without_launchd_it_starts_all_the_same(launchd):
    """Over SSH, with nobody logged in at the screen, there is no domain for the login service."""
    launchd.update(print=(112, ""), bootstrap=(125, ""))
    assert service.start(quiet=True, wait=60), service.problem
    assert doctor.check_service()[0] == doctor.NOTE
    assert service.stop(quiet=True) and not service.healthy()


def test_a_service_whose_python_is_gone_is_not_waited_for(launchd, tmp_path):
    """loadcap was moved from one installer to another: launchd keeps the old job and tries it again for good."""
    launchd.update(print=(0, "state = spawn scheduled"))
    assert service.missing_python() is None
    gone = str(tmp_path / "gone & away" / "python")
    with open(service.plist_path()) as f:
        text = f.read()
    with open(service.plist_path(), "w") as f:
        f.write(text.replace(service.server_argv()[0], gone.replace("&", "&amp;")))
    state, _, words = doctor.check_service()
    assert state == doctor.TODO and gone in words and words.endswith(": loadcap init")
    assert service.start(quiet=True, wait=60), service.problem
    launchd.update(print=(113, ""))         # (else the end of this test waits for launchd to let go of it)


def test_a_service_whose_python_has_no_loadcap_any_more_is_done_without(launchd, monkeypatch):
    """`pip uninstall loadcap`, then pipx: the Python of the login service is still there, and says this at each try."""
    launchd.update(print=(0, "state = spawn scheduled"))
    launchctl = service._launchctl

    def tries(*a):
        if a[0] == "kickstart":
            with open(service.log_path(), "a") as f:
                f.write("/usr/local/bin/python3: No module named loadcap\n")
        return launchctl(*a)
    monkeypatch.setattr(service, "_launchctl", tries)
    assert service.start(quiet=True, wait=60), service.problem
    state, _, words = doctor.check_service()
    assert state == doctor.NOTE and words.endswith(": loadcap init")
    launchd.update(print=(113, ""))         # (as above)


@pytest.mark.parametrize("name", ["python3", 'a b $HOME 100% "x" \\ y'])
def test_the_python_of_a_unit_file_is_found(home, tmp_path, monkeypatch, name):
    path = tmp_path / name
    monkeypatch.setattr(service, "is_mac", lambda: False)
    monkeypatch.setattr(service, "server_argv", lambda: [str(path), "-m", "loadcap.server"])
    assert service.missing_python() is None         # (no unit file)
    os.makedirs(os.path.dirname(service.unit_path()))
    with open(service.unit_path(), "w") as f:
        f.write(install.unit_text())
    assert service.missing_python() == str(path)
    path.touch()
    assert service.missing_python() is None


def test_unloading_waits_until_the_old_coordinator_is_gone(monkeypatch):
    """launchctl bootout returns while it is still shutting down, with the port taken."""
    states = [True, True, False]
    monkeypatch.setattr(service, "_launchctl", lambda *a: None)
    monkeypatch.setattr(service, "launchd_loaded", lambda: states.pop(0))
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    service.launchd_unload()
    assert states == []


def test_after_shutdown_it_stays_off_until_it_is_started(tmp_path):
    """`loadcap shutdown` leaves a mark that keeps the agents' hook from starting it; any start takes it away."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from instance import Instance, clean_env, free_port
    home, mark = tmp_path / "h", tmp_path / "h" / "run" / "stopped"
    mark.parent.mkdir(parents=True)
    env = clean_env(LOADCAP_HOME=str(home), LOADCAP_PORT=str(free_port()))
    p = subprocess.run([sys.executable, "-m", "loadcap", "shutdown"], env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and mark.exists(), p.stderr
    with Instance(home=str(home)):
        assert not mark.exists()


def test_shutdown_names_the_way_out_of_loadcap_serve(monkeypatch, capsys):
    for name, value in (("_service_owns_default", None), ("stop_detached", False), ("healthy", True)):
        monkeypatch.setattr(service, name, lambda *a, value=value, **k: value)
    assert service.stop() is False
    assert capsys.readouterr().out.endswith("left it alone. If it is `loadcap serve`, press Ctrl-C in its terminal\n")


@pytest.mark.parametrize("unit, stopped", [("inactive", False), ("failed", False), ("active", True), ("activating", True)])
def test_shutdown_says_that_it_stopped_the_unit_only_when_it_ran(monkeypatch, capsys, unit, stopped):
    """`loadcap serve` in a terminal went on, and shutdown said "stopped"."""
    for name, value in (("_service_owns_default", "systemd"), ("stop_detached", False), ("healthy", True)):
        monkeypatch.setattr(service, name, lambda *a, value=value, **k: value)
    monkeypatch.setattr(service, "systemctl", lambda *a, **k: subprocess.CompletedProcess(a, 0, unit + "\n", ""))
    assert service.stop() is stopped
    assert ("stopped (systemd user unit)" in capsys.readouterr().out) is stopped


@pytest.mark.parametrize("ours", [True, False])
def test_serve_says_that_loadcap_has_the_port(monkeypatch, ours):
    """The system's own words on Windows are about "each socket address (protocol/network address/port)"."""
    monkeypatch.setattr(service, "healthy", lambda: ours)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        with pytest.raises(SystemExit, match="is taken, so this coordinator has done nothing: ") as e:
            server.listen(other.getsockname()[1])
    assert str(e.value).endswith(": loadcap is running already") is ours


def test_a_shutdown_that_stops_nothing_leaves_no_mark(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setattr(service, "stop", lambda quiet=False: False)     # (something else answers there)
    (tmp_path / "run").mkdir()
    assert service.stay_off() is False and not os.path.exists(service.stopped_mark())


@pytest.mark.skipif(os.name == "nt", reason="open files can't be deleted there")
def test_a_coordinator_whose_folder_was_deleted_makes_way_for_a_new_one():
    """It answered every request with an error, so commands waited a minute each, and `loadcap start` said that it runs."""
    with FrequentChecks() as inst:
        shutil.rmtree(inst.home)
        assert inst.proc.wait(20) == 0
        os.mkdir(inst.home)
        inst.start()
        with urllib.request.urlopen(inst.url + "/leases", timeout=10) as r:
            assert r.read() == b"[]"


def test_shutdown_works_when_nothing_can_be_written(tmp_path, monkeypatch):
    """(a full disk; here the mark can't be made because there is a folder in its place)"""
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setattr(service, "stop", lambda quiet=False: True)
    os.makedirs(service.stopped_mark())
    assert service.stay_off() is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_data_folder_is_for_this_user_alone(home, monkeypatch, tmp_path):
    def mode(p):
        return oct(os.stat(str(p)).st_mode & 0o777)
    monkeypatch.delenv("LOADCAP_HOME", raising=False)
    old = home / ".loadcap"
    old.mkdir(exist_ok=True)
    old.chmod(0o755)
    service.make_home()
    assert mode(old) == "0o700"                     # as versions before 0.6.0 made it
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "new"))
    service.make_home()
    assert mode(tmp_path / "new") == "0o700"
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared").chmod(0o755)
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "shared"))
    service.make_home()
    assert mode(tmp_path / "shared") == "0o755"     # somebody else's choice


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_a_folder_of_logs_that_was_open_is_closed_at_the_next_start(instance, tmp_path, monkeypatch):
    logs = tmp_path / "lc" / "logs"
    logs.mkdir(parents=True)
    logs.chmod(0o755)
    monkeypatch.setattr(service, "server_argv", lambda: [sys.executable, "-c", "raise SystemExit(1)"])
    assert service.start(quiet=True, wait=30) is False
    assert oct(logs.stat().st_mode & 0o777) == "0o700"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("older", [False, True])
def test_the_database_in_an_open_folder_is_for_this_user_alone(monkeypatch, tmp_path, older):
    """The folder keeps its rights (see above), but whole command lines are in the file, and who can read it can lock it."""
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    monkeypatch.setenv("LOADCAP_HOME", str(shared))
    monkeypatch.delenv("LOADCAP_DB", raising=False)
    names = ["state.db", "state.db-shm", "state.db-wal", "state.db.in-use"]
    if older:                                       # (as versions before this one left them)
        con = sqlite3.connect(str(shared / "state.db"))
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE old (x)")
        (shared / "state.db.in-use").touch()
        names.append("state.db.damaged-20261220-101010")      # (kept by an older version, see _put_aside_damaged in db.py)
        (shared / names[-1]).touch()
        for n in names:
            (shared / n).chmod(0o644)
    assert service.home_taken() is None
    d = db.DB(str(shared / "state.db"))
    try:
        d.kv_set("k", 1)
        modes = {n: oct((shared / n).stat().st_mode & 0o777) for n in names}
        assert d.kv_get("k") == 1 and (not older or d.q("SELECT * FROM old") == [])
    finally:
        d.conn.close()
        if older:
            con.close()
    assert modes == {n: "0o600" for n in names}


def test_on_windows_no_folder_is_closed_to_its_own_user(monkeypatch, tmp_path):
    """0o700 is special there since Python 3.12.4: only the owner gets in, and what an administrator's terminal makes belongs to the
    group of administrators. (python/cpython#157876)"""
    made, mkdir, data = {}, os.mkdir, str(tmp_path / "data")

    def look(path, mode=0o777, **kw):
        made[os.path.relpath(path, data)] = mode
        mkdir(path, 0o777, **kw)
    monkeypatch.setenv("LOADCAP_HOME", data)
    hook = project_file.hook_part("pre_tool_use")
    with monkeypatch.context() as m:
        m.setattr(os, "mkdir", look)
        m.setattr(os, "name", "nt")
        m.setattr(system, "WINDOWS", True)
        m.setattr(hook, "WINDOWS", True)
        service.make_home()
        os.mkdir(os.path.join(data, "run"))
        run_limits.leave(os.path.join(data, "run", "limits"), "j_1", 2)
        assert run_guard.put(os.path.join(data, "run", "endings"), "j_1.json", {})
        assert hook.first_time("rule", "x")
        project_file._note("x")
    assert set(made) == {".", "run", "trusted-projects"} | {os.path.join("run", n) for n in ("limits", "endings", "hook")}
    assert set(made.values()) == {0o777}


# ------------------------------------------------------------------------- a sandbox that says nothing in the environment
@pytest.mark.parametrize("mac, code, inside", [
    (True, errno.EPERM, True), (True, errno.ECONNREFUSED, False), (True, None, False), (False, errno.EPERM, True), (False, errno.ECONNREFUSED, False)])
def test_a_refused_connection_shows_a_sandbox(monkeypatch, mac, code, inside):
    def connect(address, timeout):
        assert address == ("127.0.0.1", 7941)
        if code is not None:
            raise OSError(code, os.strerror(code))
        return socket.socket()
    for k in ("CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME", "SANDBOX"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LOADCAP_PORT", "7941")
    monkeypatch.setattr(service, "is_mac", lambda: mac)
    monkeypatch.setattr(service.system, "WINDOWS", False)       # (there it never looks)
    monkeypatch.setattr(service.socket, "create_connection", connect)
    assert service.sandboxed() is inside


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS")
def test_a_real_sandbox_without_network_is_noticed():
    env = {k: v for k, v in os.environ.items() if k not in ("CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME", "SANDBOX")}
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    argv = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", sys.executable, "-c",
            "from loadcap import service; print(service.sandboxed())"]
    p = subprocess.run(argv, env=dict(env, PYTHONPATH=root, LOADCAP_PORT="7941"), capture_output=True, text=True)
    if "sandbox_apply" in p.stderr:
        pytest.skip("already inside a sandbox")
    assert p.stdout.strip() == "True", p.stderr


def without_network(proc):
    """How to start a program in a network, a user and process ids of its own, as `bwrap --unshare-net --unshare-pid` does. proc: with
    a /proc of its own."""
    argv = ["unshare", "--user", "--map-current-user", "--net", "--pid", "--fork"] + (["--mount-proc"] if proc else [])
    if not sys.platform.startswith("linux") or subprocess.run(argv + ["true"], capture_output=True).returncode:
        pytest.skip("needs Linux that lets users make namespaces")
    return argv


@pytest.mark.parametrize("config, proc", [({}, True), ({}, False), ({"sandbox_queue": False}, True)])
def test_a_sandbox_with_a_network_of_its_own_is_known_at_once(tmp_path, config, proc):
    """Kilo and Gemini CLI on Linux say nothing in the environment. Each heavy command lost 10 s there, and then ran without the queue."""
    import json
    argv = without_network(proc)
    (tmp_path / "config.json").write_text(json.dumps(config))
    with Instance(home=str(tmp_path)) as inst:
        code = "import time; from loadcap import service; t = time.time(); print(service.sandboxed(), service.start(quiet=True), time.time() - t < 10)"

        def said(prefix=()):
            return subprocess.run(list(prefix) + [sys.executable, "-c", code], env=inst.env(), capture_output=True, text=True, timeout=60).stdout.split()
        assert said() == ["False", "True", "True"]
        assert said(argv) == ["True", "False", "True"]
        t = time.time()
        p = subprocess.run(argv + [sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0", "--label", "boxed", "--",
                                   sys.executable, "-c", "print('it ran')"], env=inst.env(), capture_output=True, text=True, timeout=60)
        assert p.stdout == "it ran\n" and time.time() - t < 10, p.stderr
        assert ("running the command directly" in p.stderr) is bool(config)
        with service.urlopen(inst.url + "/jobs", timeout=10) as r:
            assert [j["label"] for j in json.loads(r.read().decode())] == ([] if config else ["boxed"])


def test_a_coordinator_inside_a_sandbox_is_not_ours(tmp_path, monkeypatch):
    """Seen from outside its network is another one too, but it sees nobody out here, and `loadcap start` is not to speak of a sandbox."""
    fcntl = pytest.importorskip("fcntl")
    from loadcap import sandbox_queue as sq
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    (tmp_path / "run").mkdir()          # (nothing else is there: a container is shown only this folder)
    monkeypatch.setattr(sq, "network", lambda: 5)
    monkeypatch.setattr(sq, "_network", None)
    sq.say_network()
    monkeypatch.setattr(sq, "getlk", lambda *a: pytest.fail("the coordinator would lose its lock"))
    monkeypatch.setattr(sq, "network", lambda: 6)
    assert not sq.other_network()
    monkeypatch.setattr(sq, "_network", None)           # (from here on another process than the coordinator)
    monkeypatch.setattr(sq, "network", lambda: 5)
    assert not sq.other_network()
    monkeypatch.setattr(sq, "network", lambda: 6)
    for lock, inner, other in ((None, 0, False), ((0, 1, 0, fcntl.F_WRLCK), 0, True), ((0, 1, 40, fcntl.F_WRLCK), 40, True),
                               ((0, 1, 40, fcntl.F_WRLCK), 3, False), ((0, 1, 40, fcntl.F_RDLCK), 40, False)):
        monkeypatch.setattr(sq, "getlk", lambda *a: lock)
        monkeypatch.setattr(sq, "inner_pid", lambda pid: inner)
        assert sq.other_network() is other
    (tmp_path / "run" / "network").write_text("?")
    assert not sq.other_network()


def test_a_sandboxed_command_cannot_keep_the_network_file_from_the_coordinator(tmp_path, monkeypatch):
    """It may read the file, so it may lock it too. The next coordinator then didn't get its lock, and nobody in a container found it."""
    fcntl = pytest.importorskip("fcntl")
    from loadcap import sandbox_queue as sq
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.setattr(sq, "network", lambda: 5)
    monkeypatch.setattr(sq, "_network", None)
    (tmp_path / "run").mkdir()
    name = tmp_path / "run" / "network"
    name.write_text("4")
    code = "import fcntl, sys; f = open(sys.argv[1]); fcntl.lockf(f, fcntl.LOCK_SH); print('locked', flush=True); sys.stdin.read()"
    p = subprocess.Popen([sys.executable, "-c", code, str(name)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "locked\n"
        sq.say_network()
        look = "import sys; from loadcap import sandbox_queue as sq; f = open(sys.argv[1], 'rb'); print(f.read(), sq.getlk(f.fileno(), 0, 1)[2:])"
        seen = subprocess.run([sys.executable, "-c", look, str(name)], capture_output=True, text=True,
                              env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(sq.__file__))))
        assert seen.stdout == "b'5' (%d, %d)\n" % (os.getpid(), fcntl.F_WRLCK), seen.stderr
        assert [x.name for x in (tmp_path / "run").iterdir()] == ["network"]
    finally:
        p.communicate()


def test_the_network_file_says_whether_the_coordinator_runs(tmp_path):
    """Locked as long as it runs, and never the number of an earlier one."""
    pytest.importorskip("fcntl")
    from loadcap import sandbox_queue as sq
    if sq.network() is None:
        pytest.skip("Linux only")
    name = tmp_path / "run" / "network"

    def lock():
        with open(str(name), "rb") as f:
            return sq.getlk(f.fileno(), 0, 1)
    for _ in range(2):
        with Instance(home=str(tmp_path)) as inst:
            assert name.read_text() == str(sq.network()) and lock()[2] == inst.proc.pid
        assert lock() is None
        name.write_text("123456789012345")


def test_one_data_folder_has_one_coordinator_whatever_its_port(tmp_path, monkeypatch, capsys):
    """Only ~/.loadcap was kept for one port. In any other folder a second coordinator used the database of the first."""
    from instance import clean_env, free_port
    with Instance(home=str(tmp_path)):
        env = clean_env(LOADCAP_HOME=str(tmp_path), LOADCAP_PORT=str(free_port()), LOADCAP_DB=str(tmp_path / "test.db"))
        p = subprocess.run([sys.executable, "-c", "from loadcap import server, service; service.LOCK_S = 0.1; server.main()"],
                           env=env, capture_output=True, text=True, timeout=60)
        assert p.returncode == 1 and "its own data folder" in p.stderr
        for k in ("LOADCAP_HOME", "LOADCAP_PORT", "LOADCAP_DB"):
            monkeypatch.setenv(k, env[k])
        monkeypatch.setattr(service, "LOCK_S", 0.1)
        monkeypatch.setattr(service, "sandboxed", lambda: False)
        monkeypatch.setattr(service, "_start", lambda wait: pytest.fail("the pid file would name the second one"))
        assert service.start() is False and "its own data folder" in capsys.readouterr().err
    assert service.home_taken() is None


def test_a_coordinator_that_came_up_meanwhile_is_no_other_one(monkeypatch):
    """Two agents start it at the same moment: the second one found the port free, and then the folder in use."""
    busy = iter([False, True])
    monkeypatch.setattr(service, "healthy", lambda *a, **k: False)
    monkeypatch.setattr(service, "_cannot_start", lambda: None)
    monkeypatch.setattr(service, "port_busy", lambda: next(busy))
    monkeypatch.setattr(service, "home_taken", lambda: "another one")
    monkeypatch.setattr(service, "_await_answer", lambda wait: None)
    assert service.start(quiet=True) is True


@pytest.mark.skipif(os.name == "nt", reason="SQLite makes lock files on Unix only")
def test_a_disk_without_locks_keeps_no_coordinator_from_starting(tmp_path, monkeypatch):
    """SQLite then makes a file beside the locked one, and after a crash it is still there."""
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda p, **k: connect("file:%s?vfs=unix-dotfile" % p, uri=True, **k))
    monkeypatch.setattr(service, "LOCK_S", 0.1)
    monkeypatch.setattr(service, "_lock", None)
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    monkeypatch.delenv("LOADCAP_DB", raising=False)
    assert service.home_taken(keep=True) is None
    crashed = service._lock         # (never closed: what it left stays)
    db = sqlite3.connect(str(tmp_path / "state.db"), timeout=0.1)
    db.execute("CREATE TABLE t (a)")
    db.close()
    assert service.home_taken() is None
    crashed.close()


@pytest.mark.skipif(os.name == "nt", reason="there is no SIGTERM to catch there")
def test_a_test_instance_that_is_ended_takes_its_coordinator_along():
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "instance.py")
    with subprocess.Popen([sys.executable, script], stdout=subprocess.PIPE, text=True) as p:
        url = p.stdout.readline().split("up: ")[1].split()[0]
        p.terminate()
        assert p.wait(30) == 143
    with pytest.raises(OSError):
        urllib.request.urlopen(url + "/health", timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="no signal ends it there the way one does here")
def test_an_idle_coordinator_is_not_woken_ten_times_a_second_and_ends_at_once(tmp_path):
    from instance import Instance

    class Counted(Instance):
        server_args = ["-c", "import uvicorn\nfrom loadcap import server\nserver.TICK_S = 1000\nreal = uvicorn.Server.on_tick\n"
                       "async def on_tick(self, counter):\n    print('tick', flush=True)\n    return await real(self, counter)\n"
                       "uvicorn.Server.on_tick = on_tick\nserver.main()"]
    with Counted(home=str(tmp_path)) as c:
        time.sleep(1)
        assert (tmp_path / "coordinator.log").read_text().count("tick") == 1
        c.proc.send_signal(signal.SIGTERM)
        c.proc.wait(60)             # (not after 1000 s)
        assert (tmp_path / "coordinator.log").read_text().count("tick") == 2


def test_a_client_that_ends_in_the_middle_of_its_request_is_no_error(tmp_path):
    """A `loadcap run` that is killed, say: 40 lines of traceback in the log looked like a fault of loadcap."""
    with Instance(home=str(tmp_path)) as i:
        with socket.create_connection(("127.0.0.1", i.port)) as s:
            s.sendall(b"POST /jobs HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: 40\r\n\r\n{\"la" % i.port)
            time.sleep(0.3)
        time.sleep(0.5)
        with urllib.request.urlopen(i.url + "/jobs", timeout=10) as r:
            assert r.read() == b"[]"
    assert "Traceback" not in "".join(p.read_text(errors="replace") for p in tmp_path.rglob("*.log"))


@pytest.mark.parametrize("states, said", [
    (["running", "queued"], "1 running job goes on; 1 waiting command starts in about a minute, without the queue (not with --strict). `loadcap start` before that keeps the queue"),
    (["running", "running"], "2 running jobs go on"), ([], None)])
def test_shutdown_says_what_becomes_of_the_jobs(monkeypatch, states, said):
    # (a job that waits is "running" to the coordinator: only its lease says "queued")
    jobs = [{"id": str(i), "state": "running", "pid": 1 if s == "running" else None} for i, s in enumerate(states)]
    leases = [{"job_id": str(i), "status": "queued" if s == "queued" else "granted"} for i, s in enumerate(states)]
    answer = io.BytesIO(json.dumps({"jobs": jobs, "leases": leases}).encode())
    monkeypatch.setattr(service, "urlopen", lambda *a, **k: answer)
    assert service._jobs_left() == said
