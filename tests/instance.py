"""An isolated coordinator for tests: a temporary LOADCAP_HOME and database on a port that is never 7777.

    python tests/instance.py [--port N]      # start one in the foreground (Ctrl-C or SIGTERM stops it)
    python tests/instance.py --dev           # one that also answers the dashboard of `npm run dev`

From Python:

    from instance import Instance
    with Instance() as inst:
        requests.get(inst.url + "/health")

A test instance never reads the relay token, never calls the kaggle CLI, never runs the sleep watcher or
the fan monitor and never asks a peer throttler (see ISOLATED in loadcap/core/config.py). It does measure the
real machine's memory, so its guard is set not to trip when other programs use that up (see CALM).
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from loadcap import run_ci, system  # noqa: E402

LIVE_PORT = 7777
# variables a parent `loadcap run` sets for its child: inherited by a test, they would make the training
# client attach to a job that does not exist on the test instance
WRAPPER_VARS = ("LOADCAP_JOB_ID", "LOADCAP_RUN", "LOADCAP_SESSION_ID", "LOADCAP_URL")
# `loadcap run` behaves differently in a CI step (loadcap/run_ci.py). The tests of that say so themselves; all others run in
# GitHub Actions as they do at home.
CI_VARS = tuple(k for k, _ in run_ci.NAMES)
# With the usual limits, another program that takes memory on a busy machine trips the instance's guard, which then
# stops the test's jobs: a test waiting for one to run on waits for nothing. A suite that needs a trip forces one
# itself, by raising the headroom.
CALM = {"ram_headroom_gb": 0, "swap_growth_mb": 1000000}


class PortTaken(RuntimeError):
    pass


def free_port():
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port != LIVE_PORT:
            return port


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in WRAPPER_VARS + CI_VARS}
    for k in ("LOADCAP_ALLOW_RELAY_TOKEN", "LOADCAP_ALLOW_KAGGLE", "LOADCAP_DEV", "LOADCAP_ISOLATED", "LOADCAP_ALLOW_RELAUNCH"):
        env.pop(k, None)
    env["PYTHONPATH"] = ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.update(extra)
    return env


class Instance(object):
    server_args = ["-m", "loadcap.server"]

    def __init__(self, port=None, home=None, python=None, allow_relaunch=False, dev=False):
        port = port or os.environ.get("LOADCAP_TEST_PORT")
        self._own_port = not port
        self.port = int(port or free_port())
        if self.port == LIVE_PORT:
            raise SystemExit("refusing: 7777 is the default (live) coordinator port")
        self._own_home = home is None
        self.home = home or tempfile.mkdtemp(prefix="loadcap-test-")
        self.python = python or sys.executable
        self.url = "http://127.0.0.1:%d" % self.port
        self.proc = None
        self.log = None
        # off by default, as in a fresh install; suites that exercise the coordinator's relaunches turn it on
        self.allow_relaunch = allow_relaunch
        self.dev = dev

    def env(self, **extra):
        if self.allow_relaunch:
            extra.setdefault("LOADCAP_ALLOW_RELAUNCH", "1")
        if self.dev:
            extra.setdefault("LOADCAP_DEV", "1")
        return clean_env(LOADCAP_PORT=str(self.port), LOADCAP_HOME=self.home,
                         LOADCAP_DB=os.path.join(self.home, "test.db"), LOADCAP_NO_SLEEPWATCH="1", **extra)

    def start(self, timeout=60):        # (3 s on a quiet Windows computer, over 20 s on a busy one)
        for _ in range(4):
            try:
                return self._start(timeout)
            except PortTaken:
                # Another program took it between free_port() and the coordinator's start. Only a port nobody asked for
                # may change, and only before the first start: later on somebody may know the address already.
                if not self._own_port:
                    raise
                self.port = free_port()
                self.url = "http://127.0.0.1:%d" % self.port
        return self._start(timeout)

    def _start(self, timeout):
        address = ("127.0.0.1", self.port)
        # Windows can spend two seconds connecting to an unused loopback port.
        # A successful bind proves it is free. After a restart TIME_WAIT may
        # prevent a bind even without a listener, so still check in that case.
        try:
            with socket.socket() as probe:
                probe.bind(address)
        except OSError:
            with socket.socket() as probe:
                if probe.connect_ex(address) == 0:
                    raise PortTaken("port %d is already in use" % self.port)
        self.log = open(os.path.join(self.home, "coordinator.log"), "ab")
        self.proc = subprocess.Popen([self.python] + self.server_args, cwd=ROOT, env=self.env(),
                                     stdout=self.log, stderr=subprocess.STDOUT)
        # As `loadcap start` does: without it a `loadcap run` that gets no answer for some seconds takes the coordinator for
        # another program, and runs its command outside the queue.
        os.makedirs(os.path.join(self.home, "run"), exist_ok=True)
        with open(os.path.join(self.home, "run", "coordinator.pid"), "w") as f:
            f.write(str(self.proc.pid))
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=1) as r:
                    up = r.read().decode().strip() == "ok"
            except Exception:
                up = False
            if up:
                try:
                    self._calm()
                except Exception:
                    self.stop()
                    raise
                self._own_port = False
                return self
            time.sleep(0.2)
        self.stop()
        with open(os.path.join(self.home, "coordinator.log")) as f:
            said = f.read()[-2000:]
        taken = "port %d is taken, so" % self.port in said          # (loadcap/server.py)
        raise (PortTaken if taken else RuntimeError)("test instance did not start:\n" + said)

    def _calm(self):
        r = urllib.request.Request(self.url + "/settings", method="PUT", data=json.dumps(CALM).encode(),
                                   headers={"Content-Type": "application/json"})
        urllib.request.urlopen(r, timeout=10).close()

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            wait_for_rest = system.when_ended(self.proc.pid)
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            wait_for_rest()
        self.proc = None
        if self.log is not None:
            self.log.close()
            self.log = None

    def cleanup(self):
        self.stop()
        if self._own_home:
            shutil.rmtree(self.home, ignore_errors=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.cleanup()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--dev", action="store_true", help="let the dashboard of `npm run dev` in (CONTRIBUTING.md)")
    a = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # (so that it doesn't leave the coordinator behind)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(129))
    inst = Instance(port=a.port, dev=a.dev)
    try:
        inst.start()
        print("test instance up: %s (home %s)" % (inst.url, inst.home), flush=True)
        inst.proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        inst.cleanup()


if __name__ == "__main__":
    main()
