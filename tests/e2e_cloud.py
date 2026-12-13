"""Cloud path test through the real Vercel relay, using the isolated coordinator (:7778) and a
local client.py process pretending to be a Colab/Kaggle job (backend=colab, relay mode).
Deletes only the keys it created (this job's relay keys: ctl:, prog:, met:, seq:, metb:, mark:, evt:). The shared
public `snapshot` and `snapshot_rev` keys are never read or written. With LOADCAP_E2E_PUBLISH=1 the publish check
looks at the content only: the snapshot the coordinator would publish (GET /publish/preview, what POST /publish
sends) must hold the test session and no private field. Storing it (the relay's rev compare-and-set) is
covered offline by tests/harness/vercel/harness.mjs, never against the production key. The relay is reached
through its header routes (/api/job/*, token in an Authorization header), never with the token in a path (the
relay retired those routes: 410). The relay keeps three lists per job (prog:, coalesced progress; evt:, events
and state reports; met:, metrics); the coordinator drains and acknowledges all three.

The coordinator under test must hold the publish token to push control docs to the relay, and an isolated
instance reads the relay token only when started with LOADCAP_ALLOW_RELAY_TOKEN=1:

    LOADCAP_ALLOW_RELAY_TOKEN=1 LOADCAP_ISOLATED=1 python tests/instance.py --port 7778 && LOADCAP_URL=http://127.0.0.1:7778 python tests/e2e_cloud.py

Any Redis error (HTTP error or an `error` reply) stops the test; it is never read as "no value".
"""
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import warnings
from urllib.parse import urlsplit

warnings.filterwarnings("ignore")
import requests  # noqa: E402

U = os.environ.get("LOADCAP_URL", "http://127.0.0.1:7778")
SITE = os.environ.get("LOADCAP_SITE", "https://relay.example.com")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
TMP = tempfile.mkdtemp(prefix="loadcap-cloud-")
PUBLISH = os.environ.get("LOADCAP_E2E_PUBLISH") == "1"
results = []
try:
    _port = urlsplit(U).port or (443 if urlsplit(U).scheme == "https" else 80)
except ValueError:
    sys.exit("bad LOADCAP_URL %r" % U)
if _port == 7777:
    sys.exit("refusing to run against %s: :7777 is the live coordinator with real jobs. Use the isolated "
             "instance (python tests/instance.py --port 7778, LOADCAP_URL=http://127.0.0.1:7778)" % U)


def api(m, p, b=None):
    r = requests.request(m, U + p, json=b, timeout=30)
    r.raise_for_status()
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def job(jid):
    return api("GET", "/jobs/" + jid)


def wait(pred, what, timeout=150):
    """Up to `timeout` seconds of time awake: the monotonic clock stands still while the Mac sleeps, and so
    do the coordinator and the fake cloud job. (By the wall clock, a lid closed for two minutes mid-test used
    up a whole wait: "timeout waiting for cloud job paused" with nothing wrong.)"""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(1)
    raise AssertionError("timeout waiting for " + what)


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)


def kv():
    env = {}
    for line in open(os.path.join(BASE, "relay", ".env.local")):
        if "=" in line and not line.startswith("#"):
            k, v = line.strip().split("=", 1)
            env[k] = v.strip().strip('"')
    return env["KV_REST_API_URL"], env["KV_REST_API_TOKEN"]


class RedisError(RuntimeError):
    pass


def kv_cmd(*args):
    """One Upstash command -> its result. An HTTP error, an `error` reply or a reply without `result`
    raises RedisError naming the command only (never its arguments: they hold snapshot contents)."""
    url, tok = kv()
    r = requests.post(url, json=list(args), headers={"Authorization": "Bearer " + tok}, timeout=20)
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code != 200 or not isinstance(body, dict) or body.get("error") is not None or "result" not in body:
        err = body.get("error") if isinstance(body, dict) else None
        raise RedisError("Upstash %s failed (HTTP %s%s)" % (args[0], r.status_code, ": %s" % str(err)[:120] if err else ""))
    return body["result"]


RELAY_KEYS = ("ctl:", "prog:", "met:", "seq:", "metb:", "mark:", "evt:")     # what the relay keeps per job

NO_TOKEN = ("no control doc reached the relay within 60 s: the coordinator at %s has no publish token. An isolated "
            "instance reads the relay token only when started with LOADCAP_ALLOW_RELAY_TOKEN=1 "
            "(LOADCAP_ALLOW_RELAY_TOKEN=1 LOADCAP_ISOLATED=1 python tests/instance.py --port 7778), and its public_site_url must be the relay." % U)


def api_any(m, p, b=None):
    """-> (status, json body or {}) without raising on a non-2xx answer (POST /publish answers 4xx/5xx on failure)."""
    r = requests.request(m, U + p, json=b, timeout=60)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def relay_control(token):
    """The job's control doc from the relay (GET /api/job/control, the token in an Authorization header, no
    redirects followed), or None. Errors are swallowed on purpose: nothing about the request is printed."""
    try:
        r = requests.get("%s/api/job/control" % SITE, headers={"Authorization": "Bearer " + token}, timeout=20,
                         allow_redirects=False)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def start_cloud_job(token, label):
    d = os.path.join(TMP, label)
    code = (
        "import sys; sys.path.insert(0, %r); import client as mlp, time, random\n"
        "random.seed(1)\n"
        # item 144: a Colab runtime is released for keep-warm only with its checkpoints on a mounted Google Drive.
        # This local stand-in has none: its checkpoint folder's parent plays the mounted Drive
        "mlp.COLAB_DRIVE = %r; mlp._ismount = lambda p: True\n"
        "ctl = mlp.init(label=%r, backend='colab', checkpoint_dir=%r, relay_url=%r, total_steps=100000)\n"
        "st = {'w': 0.0, 'step': 0, 'epoch': 0, 'batch': 0}\n"
        "ctl.restore(st)\n"
        "while st['step'] < 100000:\n"
        "    st['w'] += random.random(); ctl.log(loss=1.0/(1+st['step'])); ctl.step(st); time.sleep(0.05)\n"
    ) % (os.path.join(BASE, "loadcap"), TMP, label, d, SITE)
    # the token goes through the environment (client.py reads LOADCAP_JOB_TOKEN), never into the command line
    env = dict(os.environ, LOADCAP_POLL_SECONDS="5", LOADCAP_CKPT_SECONDS="3", LOADCAP_JOB_TOKEN=token)
    return subprocess.Popen([PY, "-c", code], env=env, start_new_session=True,
                            stdout=open(os.path.join(TMP, label + ".log"), "a"), stderr=subprocess.STDOUT)


def main():
    p = None
    old = api("GET", "/settings")
    api("PUT", "/settings", {"public_site_url": SITE, "keep_warm_minutes": 10})
    sid = api("POST", "/sessions", {"name": "cloud relay test", "task": "Relay test with a fake Colab job", "priority": 3,
                                    "cwd": TMP})["session_id"]
    r = api("POST", "/jobs", {"session_id": sid, "backend": "colab", "label": "cloud-dummy", "resume_cmd": "reopen notebook"})
    jid, token = r["job_id"], r["job_token"]
    h = hashlib.sha256(token.encode()).hexdigest()
    try:
        try:
            c = wait(lambda: relay_control(token), "control doc pushed to relay", timeout=60)
        except AssertionError:
            check("coordinator pushed the job's control doc to the relay", False, "(no publish token, see below)")
            sys.exit(NO_TOKEN)
        check("coordinator pushed the job's control doc to the relay", c.get("desired") == "running",
              {k: c.get(k) for k in ("desired", "keep_warm_minutes", "needs_mac", "pause_on_sleep")})
        p = start_cloud_job(token, "cloud-dummy")
        wait(lambda: (job(jid)["step"] or 0) > 0, "progress drained from relay")
        check("cloud progress reached the coordinator through the relay (drained every 60 s)", True, "step %s" % job(jid)["step"])

        api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})
        wait(lambda: job(jid)["state"] == "paused", "cloud job paused")
        check("pause from coordinator -> relay -> job saved and paused -> reported back", p.poll() is None)

        api("POST", "/jobs/%s/resume" % jid)
        wait(lambda: job(jid)["state"] == "running", "cloud job running")
        s0 = job(jid)["step"]
        check("resume from coordinator -> job running again", True, "step %s" % s0)

        api("PUT", "/settings", {"keep_warm_minutes": 0.25})   # pushed to the relay for live cloud jobs
        api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})
        wait(lambda: p.poll() is not None, "keep-warm release (process exits)", timeout=120)
        wait(lambda: job(jid)["released"], "release reported", timeout=120)
        check("paused longer than keep_warm_minutes -> saved, released the runtime, exited", job(jid)["exited"])
        api("POST", "/jobs/%s/resume" % jid)
        j = job(jid)
        hb = api("POST", "/sessions/%s/heartbeat" % sid, {})
        check("resume of a released Colab job -> needs_relaunch + 'relaunch' command to its session",
              j["state"] == "needs_relaunch" and any(x.get("kind") == "relaunch" for x in hb["commands"]), j["state"])
        p = start_cloud_job(token, "cloud-dummy")            # what the session does: reopen the notebook
        wait(lambda: job(jid)["state"] == "running" and (job(jid)["step"] or 0) >= s0, "relaunched job running")
        check("relaunched notebook resumed from its checkpoint and shows running", True, "step %s" % job(jid)["step"])
        api("POST", "/jobs/%s/cancel" % jid)
        wait(lambda: p.poll() is not None, "cancel reaches cloud job", timeout=90)
        check("cancel reaches the cloud job through the relay", True)

        if PUBLISH:
            # content only: the production snapshot key is never written by this test (item 88)
            status, preview = api_any("GET", "/publish/preview")
            if status != 200 or not isinstance(preview, dict) or not preview:
                check("publish: the coordinator built a public snapshot", False, "HTTP %s" % status)
            else:
                raw = json.dumps(preview, separators=(",", ":"))
                # report only the names of leaked items, never their values (one of them is the job token)
                probes = {"temp dir path": TMP, "/Users/ path": "/Users/", "job token": token, "job token hash": h,
                          "resume_cmd": "resume_cmd", "checkpoint_dir": "checkpoint_dir", "job_token field": "job_token",
                          "cwd field": '"cwd"', "settings": "settings"}
                leaks = [name for name, w in probes.items() if w in raw]
                check("publish: the preview snapshot holds the test session and no private fields",
                      sid in raw and not leaks, ("leaked: " + ", ".join(leaks)) if leaks else "%d bytes" % len(raw))
        else:
            print("SKIP  publish check (set LOADCAP_E2E_PUBLISH=1: checks the snapshot the coordinator would publish)")
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except Exception:
            pass
        try:
            api("PUT", "/settings", {"public_site_url": old["public_site_url"], "keep_warm_minutes": old["keep_warm_minutes"]})
        except Exception as e:
            print("cleanup: could not restore the test instance's settings (%s)" % type(e).__name__)
        try:
            n = 0
            for key in [k + h for k in RELAY_KEYS]:         # only keys this test created
                n += kv_cmd("DEL", key) or 0
            print("cleanup: removed %d test keys from Upstash" % n)
        except RedisError as e:
            check("cleanup: remove this test's relay keys", False, str(e))
    failed = [n for n, ok in results if not ok]
    print("\n%d/%d checks passed" % (len(results) - len(failed), len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
