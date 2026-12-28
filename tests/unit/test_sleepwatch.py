"""The sleep watcher on Linux, with stand-ins for gdbus and systemd-inhibit and for the coordinator."""
import http.server
import os
import queue
import signal
import subprocess
import sys
import threading
import time

import pytest

from loadcap import app

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# what `gdbus monitor` prints: its own two lines, another signal of logind, and the one that counts
SIGNAL = "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (%s,)\n"
HEAD = ("Monitoring signals on object /org/freedesktop/login1 owned by org.freedesktop.login1\n"
        "The name org.freedesktop.login1 is owned by :1.5\n"
        "/org/freedesktop/login1: org.freedesktop.login1.Manager.SessionNew ('7', objectpath '/org/freedesktop/login1/session/_37')\n")
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """-> (say(text) for logind, next_event(), start()). The events: the lock is taken or let go, a request begins or ends."""
    events = queue.Queue()
    for name, script in (("gdbus", 'echo $$ > "{0}/gdbus.pid"; exec cat "{0}/bus"'),
                         ("systemd-inhibit", 'echo "take $*" > "{0}/lock"; for last; do :; done; "$last"; echo "let go" > "{0}/lock"')):
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\n%s\n" % script.format(tmp_path))
        tool.chmod(0o755)
    for name in ("bus", "lock"):
        os.mkfifo(str(tmp_path / name))
    # (opened for both ways: neither end waits for the other, and the pipe outlives its writers)
    bus, lock = (os.fdopen(os.open(str(tmp_path / name), os.O_RDWR), "r+b", buffering=0) for name in ("bus", "lock"))

    def locks():
        for line in os.fdopen(os.dup(lock.fileno()), "r"):
            events.put(line.strip())
            if line == "end\n":
                return

    class Coordinator(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            events.put(self.path)
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            events.put("answered")      # before the answer: the lock may go only after it
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Coordinator)
    threads = [threading.Thread(target=f, daemon=True) for f in (locks, server.serve_forever)]
    for t in threads:
        t.start()
    monkeypatch.setenv("PATH", "%s:%s" % (tmp_path, os.environ["PATH"]))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")      # a proxy is not for this machine
    started = []

    def start(parent=os.getpid(), port=server.server_port):
        command = [sys.executable, "-m", "loadcap.sleepwatch", str(parent), str(port)]
        started.append(subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        return started[-1]

    yield (lambda text: bus.write(text.encode())), (lambda: events.get(timeout=20)), start
    for p in started:
        p.kill()
        p.communicate()
    server.shutdown()
    server.server_close()
    lock.write(b"end\n")
    threads[0].join(timeout=10)
    bus.close()
    lock.close()


def test_the_jobs_pause_before_the_lock_goes_and_resume_after_the_wake(machine):
    say, event, start = machine
    start()
    taken = event()
    assert taken.startswith("take ") and "--what=sleep" in taken and "--mode=delay" in taken
    for _ in range(2):      # the second sleep is delayed as well
        say(HEAD + SIGNAL % "true")
        assert [event() for _ in range(3)] == ["/system/sleep", "answered", "let go"]
        say(SIGNAL % "false")
        after = [event() for _ in range(3)]
        assert sorted(after) == sorted([taken, "/system/wake", "answered"])


def test_a_coordinator_that_does_not_answer_holds_up_no_sleep(machine):
    say, event, start = machine
    watcher = start(port=9)
    taken = event()
    say(SIGNAL % "true")
    assert event() == "let go"
    say(SIGNAL % "false")
    assert event() == taken
    watcher.kill()
    assert "/system/sleep failed: " in watcher.communicate(timeout=20)[0]
    assert event() == "let go"      # and nothing is left behind


def test_nothing_is_left_when_it_ends_and_it_ends_with_gdbus(machine, tmp_path):
    say, event, start = machine
    pid_file = tmp_path / "gdbus.pid"

    def running(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    assert start(parent=1).wait(timeout=20) == 0        # not its parent (any more)
    assert [event()[:5], event()] == ["take ", "let go"]
    watcher = start()
    event()
    say(SIGNAL % "true")
    for _ in range(3):
        event()         # (its gdbus works, so the pid is there)
    pid = int(pid_file.read_text())
    os.kill(pid, signal.SIGTERM)
    assert watcher.wait(timeout=20) == 1 and "gdbus ended" in watcher.stdout.read()
    watcher = start()
    event()
    say(SIGNAL % "true")
    for _ in range(3):
        event()
    pid = int(pid_file.read_text())
    watcher.kill()
    deadline = time.monotonic() + 20
    while running(pid):
        assert time.monotonic() < deadline, "gdbus is left behind"
        time.sleep(0.05)


def test_which_watcher_is_started(monkeypatch, tmp_path):
    helper = tmp_path / "sleepwatch"
    monkeypatch.setattr(app, "SLEEPWATCH", str(helper))
    there = [True]
    monkeypatch.setattr(app.sleepwatch, "present", lambda: there[0])
    assert app.sleep_watcher() == [sys.executable, "-m", "loadcap.sleepwatch"]
    there[0] = False
    assert app.sleep_watcher() is None
    there[0] = True
    monkeypatch.setattr(app.sys, "platform", "darwin")
    assert app.sleep_watcher() is None
    helper.write_text("")
    assert app.sleep_watcher() == [str(helper)]
