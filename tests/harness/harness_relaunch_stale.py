"""Offline replica of the failure the real relay test (tests/e2e_cloud.py) hit on 2026-11-30, with the real
client and the real coordinator logic and a stub relay in between (no network, never :7777):

  a Colab job is paused, sits out the keep-warm time and releases its runtime; Resume makes it
  `needs_relaunch`; the notebook is started again AT ONCE and reads the relay's control doc before the
  coordinator's push has arrived. It still says "paused", so client.py holds at start and reports 'paused'.

Before the fix (loadcap/core.py, report_state) that report counted as a new pause: desired went back to
paused and was pushed to the relay, the 'running' reports that followed were dropped as stale, and the
relaunched job was paused again, sat out the keep-warm time and released its runtime ("timeout waiting for
relaunched job running").

    venv/bin/python tests/harness/harness_relaunch_stale.py [dir containing client.py]
    LOADCAP_TEST_CODE=<dir with a loadcap/ package>   runs it against another copy of the coordinator code

The client is loadcap/client.py in real processes (the same training script as e2e_cloud.py). The coordinator is
an in-process Core on a temp DB; `push()` and `drain()` below do what app.relay_push / app.relay_drain do
(control doc to the relay; buffered items applied in order with their seq). The relay stub keeps one control
doc and one item list, like the real one.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
INSTALL = os.path.dirname(os.path.dirname(HERE))
CODE = os.path.abspath(os.environ.get("LOADCAP_TEST_CODE") or INSTALL)
CLIENT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(INSTALL, "loadcap")
PY = sys.executable
socket.getfqdn = lambda name="": name       # (HTTPServer asks for the name of 127.0.0.1 when it starts: 35 s on a Mac CI runner)
TMP = tempfile.mkdtemp(prefix="loadcap-relaunch-")
for k in ("LOADCAP_ALLOW_KEYCHAIN", "LOADCAP_ALLOW_KAGGLE", "LOADCAP_DEV", "LOADCAP_URL", "LOADCAP_RELAY_URL", "LOADCAP_JOB_ID", "LOADCAP_SESSION_ID",
          "LOADCAP_OFFLINE", "LOADCAP_CKPT_MIN", "KAGGLE_KERNEL_RUN_TYPE"):
    os.environ.pop(k, None)
os.environ.update(LOADCAP_HOME=os.path.join(TMP, "home"), LOADCAP_DB=os.path.join(TMP, "app.db"), LOADCAP_PORT="7791",
                  LOADCAP_NO_SLEEPWATCH="1")
sys.path.insert(0, CODE)
from loadcap.core import Core  # noqa: E402
from loadcap.db import DB  # noqa: E402

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)


class Relay(object):
    """/api/job/control (GET) and /api/job/progress (POST) with the job token in the Authorization header."""

    def __init__(self):
        self.ctl, self.items, self.seq, self.lock = None, [], 0, threading.Lock()
        self.token = None
        relay = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _known(self):
                return relay.ctl is not None and self.headers.get("Authorization") == "Bearer %s" % relay.token

            def do_GET(self):
                if self.path != "/api/job/control" or not self._known():
                    return self._reply(404, {"error": "unknown job"})
                self._reply(200, dict(relay.ctl, mac_last_seen=time.time(), mac_asleep=False))

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if self.path != "/api/job/progress" or not self._known():
                    return self._reply(404, {"error": "unknown job"})
                if relay.ctl.get("finished"):
                    return self._reply(410, {"error": "job finished", "control": relay.ctl})
                body = json.loads(raw) if raw else {}
                items = body.get("items") if isinstance(body.get("items"), list) else [body]
                with relay.lock:
                    for it in items[:20]:
                        relay.seq += 1
                        relay.items.append(dict(it, seq=relay.seq, received_at=time.time()))
                self._reply(200, {"ok": True, "buffered": min(20, len(items)),
                                  "control": dict(relay.ctl, mac_last_seen=time.time(), mac_asleep=False)})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def take(self):
        with self.lock:
            out, self.items = self.items, []
        return out

    def seen(self, pred):
        with self.lock:
            return [it for it in self.items if pred(it)]


def start_job(relay, label):
    d = os.path.join(TMP, label)
    code = (
        "import sys; sys.path.insert(0, %r); import client as lc, time, random\n"
        "random.seed(1)\n"
        # item 144: a Colab runtime is released only with its checkpoints on a mounted Google Drive;
        # here TMP plays the mounted Drive
        "if hasattr(lc, 'COLAB_DRIVE'): lc.COLAB_DRIVE = %r; lc._ismount = lambda p: True\n"
        "ctl = lc.init(label=%r, backend='colab', checkpoint_dir=%r, relay_url=%r, total_steps=100000)\n"
        "st = {'w': 0.0, 'step': 0, 'epoch': 0, 'batch': 0}\n"
        "ctl.restore(st)\n"
        "while st['step'] < 100000:\n"
        "    st['w'] += random.random(); ctl.log(loss=1.0/(1+st['step'])); ctl.step(st); time.sleep(0.01)\n"
    ) % (CLIENT, TMP, label, d, relay.url)
    env = dict(os.environ, LOADCAP_POLL_SECONDS="0.3", LOADCAP_CKPT_SECONDS="0.5", LOADCAP_JOB_TOKEN=relay.token)
    return subprocess.Popen([PY, "-c", code], env=env, start_new_session=True,
                            stdout=open(os.path.join(TMP, label + ".log"), "a"), stderr=subprocess.STDOUT)


def main():
    c = Core(DB(os.path.join(TMP, "core.db")))
    relay = Relay()
    sid = c.register_session({"name": "relaunch harness"})["session_id"]
    r = c.create_job({"session_id": sid, "backend": "colab", "label": "relaunch-stale", "resume_cmd": "reopen the notebook"})
    jid, relay.token = r["job_id"], r["job_token"]
    job = lambda: c.job(jid)  # noqa: E731
    procs = []

    def push():
        """app.relay_push: the control doc of a job that changed goes to the relay."""
        if jid in c.relay_dirty:
            c.relay_dirty.discard(jid)
            relay.ctl = c.relay_control_doc(job())

    def drain():
        """app.relay_drain: what the job sent is applied, oldest first."""
        items = relay.take()
        c.apply_relay_items(jid, [it for it in items if it.get("kind") != "metrics"], "p")
        c.apply_relay_items(jid, [it for it in items if it.get("kind") == "metrics"], "m")

    def until(pred, timeout, sync=True):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if sync:
                drain()
                push()
            if pred():
                return True
            time.sleep(0.05)
        return False

    try:
        c.update_settings({"keep_warm_minutes": 0.02})                 # 1.2 s
        push()
        procs.append(start_job(relay, "relaunch-stale"))
        check("the job trains and its progress arrives", until(lambda: (job()["step"] or 0) > 20, 20), "step %s" % job()["step"])
        c.request_pause(jid, "user")
        ok = until(lambda: job()["released"] and procs[0].poll() is not None, 20)
        j = job()
        check("Pause: it saves, sits out the keep-warm time, releases its runtime and exits",
              ok and (j["state"], j["desired"]) == ("paused", "paused"), "%s/%s step %s" % (j["state"], j["desired"], j["step"]))
        s0 = j["step"]

        c.request_resume(jid)
        cmds = [x for x in c.heartbeat(sid, {})["commands"] if x.get("kind") == "relaunch"]
        check("Resume: needs_relaunch and one relaunch command", job()["state"] == "needs_relaunch" and len(cmds) == 1)
        # the notebook is reopened before the coordinator's push has reached the relay: it still says "paused"
        assert relay.ctl["desired"] == "paused" and jid in c.relay_dirty
        procs.append(start_job(relay, "relaunch-stale"))
        held = until(lambda: relay.seen(lambda it: it.get("state") == "paused" and not it.get("released")), 10, sync=False)
        check("the relaunched job reads the old control doc, holds at start and reports 'paused'", held and procs[1].poll() is None)
        push()                                                         # now the Resume arrives at the relay
        check("...and the Resume then reaches the relay", relay.ctl["desired"] == "running")

        ok = until(lambda: job()["state"] == "running" and (job()["step"] or 0) > s0 + 20, 15)
        j = job()
        check("the relaunched job runs on from its checkpoint and shows running",
              ok and j["desired"] == "running" and not j["released"] and not j["exited"],
              "state %s desired %s step %s (was %s)" % (j["state"], j["desired"], j["step"], s0))
        check("the coordinator never asked the relaunched job to pause again", relay.ctl["desired"] == "running",
              "relay control doc: desired %s" % relay.ctl["desired"])
        time.sleep(2.0)                                                # longer than the keep-warm time
        drain()
        push()
        j = job()
        check("it is still training after the keep-warm time has passed",
              procs[1].poll() is None and (j["state"], j["desired"]) == ("running", "running") and not j["released"],
              "process %s, %s/%s" % ("alive" if procs[1].poll() is None else "exited", j["state"], j["desired"]))
        check("no second relaunch was asked for",
              not [x for x in c.heartbeat(sid, {})["commands"] if x.get("kind") == "relaunch"])

        c.cancel(jid)
        ok = until(lambda: procs[1].poll() is not None and job()["state"] == "finished", 15)
        check("Cancel reaches the relaunched job", ok, job()["state"])
    finally:
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except Exception:
                pass
        relay.srv.shutdown()
        relay.srv.server_close()
        shutil.rmtree(TMP, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
