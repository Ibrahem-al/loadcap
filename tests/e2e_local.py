"""End-to-end test of the local coordinator with real client.py training processes.
Run against the isolated test instance (python tests/instance.py --port 7778 -> :7778) because it simulates
sleep, trips the guard and uses pause-all, which would also touch real jobs on :7777.

    LOADCAP_URL=http://127.0.0.1:7778 python tests/e2e_local.py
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
import warnings

warnings.filterwarnings("ignore")
import requests  # noqa: E402

U = os.environ.get("LOADCAP_URL", "http://127.0.0.1:7778")


def _port_of(url):
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
        return u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        sys.exit("bad LOADCAP_URL %r" % url)


def _refuse_live(url):
    """Never run against the live coordinator on :7777 (the user's real jobs)."""
    if _port_of(url) == 7777:
        sys.exit("refusing to run against %s: :7777 is the live coordinator with real jobs. Start the isolated "
                 "instance (python tests/instance.py --port 7778) and use LOADCAP_URL=http://127.0.0.1:7778" % url)


_refuse_live(U)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SELFTEST = os.path.join(BASE, "loadcap", "selftest.py")
# where the coordinator under test writes logs/ and run/: LOADCAP_HOME if given, else the temp home that
# python tests/instance.py --port 7778 uses for this port ($TMPDIR/loadcap-test, or loadcap-test-<port> for LOADCAP_TEST_PORT)
_T = os.path.join(os.environ.get("TMPDIR") or "/tmp", "loadcap-test" + ("" if _port_of(U) == 7778 else "-%d" % _port_of(U)))
LOADCAP_HOME = os.environ.get("LOADCAP_HOME") or (_T if os.path.isdir(_T) else BASE)
TMP = tempfile.mkdtemp(prefix="loadcap-e2e-")
results = []


def api(m, p, b=None):
    r = requests.request(m, U + p, json=b, timeout=30)
    r.raise_for_status()
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def job(jid):
    return api("GET", "/jobs/" + jid)


def situation():
    """Every job and the guard as the coordinator sees them: what a wait that ran out needs to say."""
    try:
        g = api("GET", "/state")["guard"]
        lines = ["%s: %s" % (j["label"], ", ".join("%s=%s" % (k, j.get(k)) for k in (
            "state", "desired", "reason", "step", "exited", "pid"))) for j in api("GET", "/jobs")]
        return "\n  ".join(lines + ["guard: %s (%s), %s GB free" % (g["status"], g["reason"] or "no reason", g["free_gb"])])
    except Exception as e:  # noqa
        return "the coordinator did not say: %r" % e


def free_port():
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port != 7777:
            return port


def wait(pred, what, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timeout waiting for %s\n  %s" % (what, situation()))


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail))


class SSE(threading.Thread):
    """Records every job state seen on /stream (what the website's buttons are drawn from)."""

    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.seen = []

    def run(self):
        with requests.get(U + "/stream", stream=True, timeout=600) as r:
            ev = None
            for line in r.iter_lines(decode_unicode=True):
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:") and ev == "state":
                    d = json.loads(line[5:])
                    for j in d["jobs"]:
                        self.seen.append((time.time(), j["id"], j["state"], j["reason"]))

    def states(self, jid, since):
        return [(s, r) for t, i, s, r in self.seen if i == jid and t >= since]


def start_job(sid, tid, label, steps=20000, sleep=0.005, prefix="", register=True):
    d = os.path.join(TMP, label)
    cmd = "%s%s %s train --dir %s --steps %d --sleep %s --label %s --session-id %s --tab-id %s" % (
        prefix, PY, SELFTEST, d, steps, sleep, label, sid, tid)
    env = dict(os.environ, LOADCAP_URL=U, LOADCAP_CKPT_SECONDS="0.5", LOADCAP_POLL_SECONDS="0.3")
    p = subprocess.Popen(cmd + " --resume-cmd '%s'" % cmd.replace("'", ""), shell=True, env=env,
                         stdout=open(os.path.join(TMP, label + ".log"), "a"), stderr=subprocess.STDOUT,
                         start_new_session=True)
    if not register:
        return p, None
    jid = wait(lambda: next((j["id"] for j in api("GET", "/jobs") if j["label"] == label and j["session_id"] == sid and j["state"] != "finished"), None),
               "job registration")
    wait(lambda: (job(jid)["step"] or 0) > 20, "progress")
    return p, jid


def core_checks():
    """Guard rules with synthetic memory samples, on a private in-memory-sized Core + temp DB (no HTTP,
    nothing shared with any running coordinator)."""
    sys.path.insert(0, BASE)
    from loadcap.core import Core
    from loadcap.db import DB

    def sample(swap, avail=30.0):
        return {"cpu_pct": 1, "cores": 8, "ram_total_gb": 64.0, "ram_available_gb": avail, "ram_used_pct": 50,
                "pressure": "normal", "swap_used_mb": swap, "swap_total_mb": 8192, "gpu_pct": 0, "ts": time.time()}

    core = Core(DB(os.path.join(TMP, "core1.db")))
    sid = core.register_session({"name": "core checks"})["session_id"]
    core.guard_tick(sample(5000))
    core.guard_tick(sample(5100))
    core.guard_tick(sample(5100))                                # the guard trips on the 2nd bad sample in a row
    tripped = core.guard["status"]
    core.guard_tick(sample(5100))
    lease = core.request_lease({"session_id": sid, "backend": "mac", "ram_gb": 1, "cpu_cores": 1})
    core.guard_tick(sample(5200))
    core.guard_tick(sample(5200))
    check("guard (growth): swap growth with no Mac job to stop is absorbed instead of blocking leases for good; new growth trips again",
          tripped == "tripped" and lease["status"] == "granted" and core.guard["status"] == "tripped",
          "%s -> lease %s -> %s" % (tripped, lease["status"], core.guard["status"]))

    core = Core(DB(os.path.join(TMP, "core2.db")))
    sid = core.register_session({"name": "core checks"})["session_id"]
    j1 = core.create_job({"session_id": sid, "backend": "mac", "label": "older", "pid": os.getpid()})["job_id"]
    time.sleep(0.01)
    j2 = core.create_job({"session_id": sid, "backend": "mac", "label": "newer", "pid": os.getpid()})["job_id"]
    core.guard_tick(sample(5000))
    core.guard_tick(sample(5000, avail=5))                       # RAM under the 8 GB headroom (of a 64 GB machine)
    core.guard_tick(sample(5000, avail=5))                       # 2nd bad sample in a row: trips and acts
    first = core.job(j2)["state"], core.job(j2)["reason"], core.job(j1)["state"]
    core.report_state(j2, {"state": "paused", "reason": "guard", "exited": True})   # saved; about to exit
    core.guard_tick(sample(5000, avail=5))                       # sample from before its memory was freed
    same_tick = core.job(j1)["state"]
    core.guard_tick(sample(5000, avail=5))                       # still short on a fresh sample
    check("guard stops one job at a time: the next one only after a fresh sample still shows the trip",
          first == ("pausing", "guard", "running") and same_tick == "running" and core.job(j1)["state"] == "pausing",
          "%s, then %s, then %s" % (first, same_tick, core.job(j1)["state"]))


    # "no checkpoint for 15 min" must stay open until a new checkpoint is reported
    old = time.time() - 1800
    core.db.update("jobs", "id", j1, {"state": "running", "desired": "running", "running_since": old, "last_checkpoint_at": old})
    open_ = lambda: [f["rule"] for f in core.db.q("SELECT rule FROM flags WHERE job_id=? AND resolved_at IS NULL", (j1,))]  # noqa
    core.periodic_checks()
    raised = open_()
    core.progress(j1, {"step": 5, "last_checkpoint_at": old})                # what client.py sends every 3 s
    kept = open_()
    core.progress(j1, {"step": 6, "last_checkpoint_at": time.time()})
    check("checkpoint-age flag stays until a new checkpoint is reported (not cleared by the next progress report)",
          raised == ["checkpoint"] and kept == ["checkpoint"] and open_() == [], "%s, %s, %s" % (raised, kept, open_()))


def client_checks(sid, tid):
    """client.py against the coordinator: restart after cancel, stale job file, late registration, relaunch shells."""
    # re-running a cancelled job (same label + checkpoint dir) must run, not cancel itself again
    p, jid = start_job(sid, tid, "e2e-recancel")
    api("POST", "/jobs/%s/cancel" % jid)
    wait(lambda: p.poll() is not None and job(jid)["state"] == "finished", "cancel")
    s0 = job(jid)["step"]
    p, _ = start_job(sid, tid, "e2e-recancel", register=False)
    try:
        wait(lambda: job(jid)["state"] == "running" and job(jid)["step"] > s0 + 20, "restarted job runs", timeout=15)
        ok = p.poll() is None
    except AssertionError:
        ok = False
    check("a cancelled job that is started again runs (old cancel request cleared)", ok,
          "%s step %s -> %s" % (job(jid)["state"], s0, job(jid)["step"]))
    api("POST", "/jobs/%s/cancel" % jid)
    wait(lambda: p.poll() is not None, "cancel 2")

    # job file from another coordinator / a reset DB: client.py must register a new job, not report into a 404
    d = os.path.join(TMP, "e2e-stale-jobfile")
    os.makedirs(d)
    json.dump({"job_id": "j_ffffff", "label": "e2e-stale-jobfile", "session_id": sid, "backend": "mac"},
              open(os.path.join(d, "loadcap_job.json"), "w"))
    try:
        p, g = start_job(sid, tid, "e2e-stale-jobfile")
        ok = g != "j_ffffff"
        api("POST", "/jobs/%s/cancel" % g)
    except AssertionError:
        p, ok = None, False
    check("job file naming an unknown job: registered as a new job (stays visible and pausable)", ok)

    # relaunch through a compound resume_cmd keeps /bin/sh as the parent: it must be reaped when the job ends
    p, z = start_job(sid, tid, "e2e-shell", prefix="cd %s && " % TMP)
    wait(lambda: job(z)["last_checkpoint_at"], "a checkpoint before SIGKILL", timeout=15)      # (without one it isn't started again)
    os.killpg(p.pid, signal.SIGKILL)
    wait(lambda: job(z)["state"] == "needs_relaunch", "crash detected", timeout=20)
    api("POST", "/jobs/%s/resume" % z)
    wait(lambda: job(z)["state"] == "running", "relaunched", timeout=30)
    api("POST", "/jobs/%s/cancel" % z)
    wait(lambda: job(z)["state"] == "finished", "cancel", timeout=20)
    port = U.rsplit(":", 1)[1]
    cpid = str(api("GET", "/state")["server"]["pid"])      # (portable: no lsof, whose path differs by OS)

    def zombies():
        out = subprocess.check_output(["/bin/ps", "-axo", "ppid=,stat="]).decode()
        return [l for l in out.splitlines() if l.split()[:1] == [cpid] and "Z" in l.split()[1]]
    try:
        wait(lambda: not zombies(), "relaunch shell reaped", timeout=15)
        ok = True
    except AssertionError:
        ok = False
    check("relaunched job's shell is reaped after the job ends (no zombie left under the coordinator)", ok, zombies())

    # coordinator not reachable when the job starts (e.g. it is restarting): the job registers once it is up
    port2 = str(free_port())
    u2 = "http://127.0.0.1:" + port2
    _refuse_live(u2)
    late_dir = os.path.join(TMP, "e2e-late")
    p = subprocess.Popen([PY, SELFTEST, "train", "--dir", late_dir, "--steps", "20000", "--sleep", "0.005",
                          "--label", "e2e-late"],     # no session: the throwaway coordinator below has none
                         env=dict(os.environ, LOADCAP_URL=u2, LOADCAP_CKPT_SECONDS="0.5", LOADCAP_POLL_SECONDS="0.3"), start_new_session=True,
                         stdout=open(os.path.join(TMP, "e2e-late.log"), "a"), stderr=subprocess.STDOUT)
    wait(lambda: os.path.exists(os.path.join(late_dir, "loadcap_job.json")), "e2e-late started while coordinator down", timeout=15)
    env = dict(os.environ, LOADCAP_PORT=port2, LOADCAP_DB=os.path.join(TMP, "late.db"), LOADCAP_NO_SLEEPWATCH="1", LOADCAP_HOME=TMP)
    co = subprocess.Popen([PY, "-m", "loadcap.server"], cwd=BASE, env=env, start_new_session=True,
                          stdout=open(os.path.join(TMP, "late-coordinator.log"), "a"), stderr=subprocess.STDOUT)
    try:
        def late():
            try:
                return [j for j in requests.get(u2 + "/jobs", timeout=2).json() if j["label"] == "e2e-late" and (j["step"] or 0) > 0]
            except Exception:
                return None
        try:
            got = wait(late, "late registration", timeout=20)
        except AssertionError:
            got = None
        check("job started while the coordinator was down registers itself when it comes up", bool(got) and p.poll() is None)
    finally:
        for proc in (p, co):                 # each has its own session/process group
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                pass

    # SSE: with a client that isn't reading, 2 s 'sys' frames must not push the last 'state' frame out
    code = ("import asyncio, loadcap.app as a\n"
            "q = asyncio.Queue(maxsize=4); a.clients.add(q)\n"
            "a.broadcast('event: state\\ndata: {}\\n\\n')\n"
            "for i in range(10): a.broadcast('event: sys\\ndata: {}\\n\\n')\n"
            "print(any(q.get_nowait().startswith('event: state') for _ in range(q.qsize())))\n")
    env = dict(os.environ, LOADCAP_DB=os.path.join(TMP, "sse.db"), LOADCAP_PORT=port2, LOADCAP_NO_SLEEPWATCH="1", LOADCAP_HOME=TMP)
    out = subprocess.run([PY, "-c", code], cwd=BASE, env=env, capture_output=True, text=True)
    check("SSE: a slow client's queue keeps the latest state frame", out.stdout.strip().endswith("True"), out.stderr[-200:])

    # relay: a cloud job that changes while its control doc is being pushed must be pushed again
    code = ("import asyncio, threading, loadcap.app as a\n"
            "a.core.update_settings({'public_site_url': 'https://relay.invalid'})\n"
            "jid = a.core.create_job({'backend': 'colab', 'label': 'x'})['job_id']\n"
            "sent, entered, release = [], threading.Event(), threading.Event()\n"
            "def fake(method, url, payload=None, token=None, timeout=20):\n"
            "    if not entered.is_set():\n"
            "        entered.set(); release.wait(5)\n"
            "    sent.append(payload['control']['jobs']); return {}\n"
            "a.http_json = fake; a.get_token = lambda: 't'\n"
            "async def main():\n"
            "    t = asyncio.ensure_future(a.relay_push())\n"
            "    while not entered.is_set():\n"
            "        await asyncio.sleep(0.01)\n"
            "    a.core.request_pause(jid, 'user')\n"
            "    release.set()\n"
            "    await t\n"
            "    await a.relay_push()\n"
            "    print(len(sent), list(sent[-1].values())[0]['desired'])\n"
            "asyncio.get_event_loop().run_until_complete(main())\n")
    env = dict(os.environ, LOADCAP_DB=os.path.join(TMP, "relay.db"), LOADCAP_PORT=port2, LOADCAP_NO_SLEEPWATCH="1", LOADCAP_HOME=TMP)
    out = subprocess.run([PY, "-c", code], cwd=BASE, env=env, capture_output=True, text=True)
    check("relay: a change made while a control push is in flight is pushed afterwards (not dropped)",
          out.stdout.strip().endswith("2 paused"), out.stdout.strip()[-40:] + out.stderr[-200:])


def cancel_run_checks():
    """`loadcap cancel` on a `loadcap run` process group (it never reads the cancel flag itself) stops the
    group, running or frozen, and finishes the job as cancelled with its lease released."""
    env = dict(os.environ, LOADCAP_URL=U)
    for frozen in (False, True):
        label = "e2e-cancel-%s" % ("frozen" if frozen else "running")
        p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0.5", "--label", label,
                              "--", "sleep", "120"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        jid = wait(lambda: next((j["id"] for j in api("GET", "/jobs") if j["label"] == label and j["state"] == "running"
                                 and j["pid"]), None), label + " running")
        if frozen:
            api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})
            wait(lambda: job(jid)["state"] == "paused", label + " frozen")
        api("POST", "/jobs/%s/cancel" % jid)
        try:
            wait(lambda: job(jid)["state"] == "finished", label + " cancelled", timeout=20)
            rc = p.wait(timeout=20)
        except Exception:
            rc = None
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
        j = job(jid)
        leases = [x for x in api("GET", "/leases") if x.get("job_id") == jid]
        check("cancel stops a %s `loadcap run` job" % ("frozen" if frozen else "running"),
              j["state"] == "finished" and j["end_reason"] == "cancelled" and rc is not None and not leases,
              "state=%s end=%s rc=%s open leases=%d" % (j["state"], j["end_reason"], rc, len(leases)))


def _new_session():
    sid = api("POST", "/sessions", {"name": "e2e test session", "task": "End-to-end test of pause/resume", "priority": 3,
                                    "cwd": TMP})["session_id"]
    tid = api("POST", "/tabs", {"session_id": sid, "title": "Can every job be paused and resumed safely?"})["tab_id"]
    api("PUT", "/tabs/%s/idea" % tid, {"idea": "Run a dummy training job and push it through every pause path.",
                                       "why": "Jobs must survive pauses, sleep and crashes with <15 min lost.",
                                       "success": "Every path resumes from the right step."})
    return sid, tid


def _end_part(*jids):
    """What every part ends with: the public snapshot of all that it has done, and its jobs cancelled."""
    # 7. public snapshot has no private fields
    snap = json.dumps(api("GET", "/publish/preview"))
    leaks = [w for w in (TMP, "/Users/", "resume_cmd", "checkpoint_dir", "job_token", '"cwd"', '"pid"', "settings",
                         "--session-id") if w in snap]
    check("public snapshot contains no private fields", not leaks, leaks)
    for j in jids:
        api("POST", "/jobs/%s/cancel" % j)
    for j in jids:
        wait(lambda: job(j)["state"] == "finished", "cancel", timeout=40)


def _drop_jobs(sid):
    """After a part that broke off: none of its training processes stays behind."""
    mine = lambda: [j["id"] for j in api("GET", "/jobs") if j["session_id"] == sid and j["state"] != "finished"]  # noqa
    try:
        for j in mine():
            api("POST", "/jobs/%s/cancel" % j)
        wait(lambda: not mine(), "the jobs to end", timeout=20)
    except Exception as e:  # noqa
        print("(clean-up: %r)" % e)


def part_pause(sid, tid):
    sse = SSE()
    sse.start()
    p, jid = start_job(sid, tid, "e2e-dummy")
    check("dummy job registered and reporting progress", job(jid)["state"] == "running", "step %s" % job(jid)["step"])

    # 1. pause / resume as the website does
    t = time.time()
    api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})
    wait(lambda: job(jid)["state"] == "paused", "paused")
    s1 = job(jid)["step"]
    time.sleep(2)
    check("website pause: job saved and paused, process alive, step frozen",
          job(jid)["step"] == s1 and p.poll() is None and job(jid)["reason"] == "user", "step %s" % s1)
    api("POST", "/jobs/%s/resume" % jid)
    wait(lambda: job(jid)["state"] == "running" and job(jid)["step"] > s1 + 5, "resumed")
    check("website resume: running again from the same step", True, "now step %s" % job(jid)["step"])
    try:
        wait(lambda: (sse.states(jid, t) or [(None, None)])[-1][0] == "running", "SSE frame", timeout=3)
    except AssertionError:
        pass
    st = sse.states(jid, t)
    seq = [x for x, _ in st]
    check("SSE pushed every change (button labels follow the coordinator state)",
          # brief states (pausing/resuming) may be coalesced by the 250 ms debounce; the end states must arrive
          "paused" in seq and seq.index("paused") < len(seq) - 1 and seq[-1] == "running",
          seq)

    # 2. pause by telling a session: the session calls the same endpoint; heartbeat sees the change
    t = time.time()
    api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})          # what an agent session does on "pause it"
    wait(lambda: job(jid)["state"] == "paused", "paused via session")
    hb = api("POST", "/sessions/%s/heartbeat" % sid, {})
    try:
        wait(lambda: ("paused", "user") in sse.states(jid, t), "SSE frame", timeout=3)
    except AssertionError:
        pass
    seen = sse.states(jid, t)
    check("session-initiated pause reaches the website (SSE) and the session (heartbeat)",
          ("paused", "user") in seen and any(c["state"] == "paused" for c in hb["job_changes"]),
          "sse=%s hb=%s" % (seen, [(c["state"], c["reason"]) for c in hb["job_changes"]]))
    api("POST", "/jobs/%s/resume" % jid)
    wait(lambda: job(jid)["state"] == "running", "running")

    # 6b. very quick pause -> resume (resume lands before the job has seen the pause)
    wait(lambda: job(jid)["state"] == "running", "running before quick toggle")
    api("POST", "/jobs/%s/pause" % jid, {"reason": "user"})
    api("POST", "/jobs/%s/resume" % jid)
    wait(lambda: job(jid)["state"] == "running", "quick toggle settles", timeout=20)
    s0 = job(jid)["step"]
    try:        # (it makes steps again; a slow CI runner may take more than a couple of seconds)
        wait(lambda: job(jid)["state"] == "running" and job(jid)["step"] > s0, "steps after the quick toggle", timeout=15)
        moved = True
    except AssertionError:
        moved = False
    check("quick pause->resume settles on running (no stuck 'Resuming…')", moved, (job(jid)["state"], s0, job(jid)["step"]))

    # 6c. jobs without an client.py reporter (registered by a session with a bare POST /jobs)
    bare = api("POST", "/jobs", {"session_id": sid, "tab_id": tid, "backend": "mac", "label": "e2e-bare"})["job_id"]
    api("POST", "/jobs/%s/pause" % bare, {"reason": "user"})
    b1 = job(bare)["state"]
    api("POST", "/jobs/%s/resume" % bare)
    b2 = job(bare)["state"]
    hb = api("POST", "/sessions/%s/heartbeat" % sid, {})
    check("reporter-less job: pause/resume take effect at once and the session is told",
          b1 == "paused" and b2 == "running" and any(c["job_id"] == bare for c in hb["job_changes"]), "%s -> %s" % (b1, b2))
    # a job its session runs by hand that HAS reported (no pid): nothing can confirm a checkpoint in
    # time, so sleep must not be held 20 s for it; it resumes with its next progress report after wake
    hand = api("POST", "/jobs", {"session_id": sid, "tab_id": tid, "backend": "mac", "label": "e2e-by-hand"})["job_id"]
    api("POST", "/jobs/%s/progress" % hand, {"step": 1, "total_steps": 10})
    t0 = time.time()
    api("POST", "/system/sleep")
    took = time.time() - t0
    s_sleep = job(bare)["state"], job(bare)["reason"]
    h_sleep = job(hand)["state"], job(hand)["reason"]
    api("POST", "/system/wake")
    wait(lambda: job(jid)["state"] == "running", "wake 2")
    h_wake = job(hand)["state"]
    api("POST", "/jobs/%s/progress" % hand, {"step": 2})
    check("session-run job (reported, no pid): sleep is not held for it; paused (sleep), running again after wake",
          took < 10 and h_sleep == ("paused", "sleep") and h_wake == "resuming" and job(hand)["state"] == "running",
          "sleep took %.1fs; %s -> %s -> %s" % (took, h_sleep, h_wake, job(hand)["state"]))
    api("POST", "/jobs/%s/state" % hand, {"state": "finished"})
    check("reporter-less job: paused (sleep) on sleep, running again after wake",
          s_sleep == ("paused", "sleep") and job(bare)["state"] == "running", "%s then %s" % (s_sleep, job(bare)["state"]))
    api("POST", "/jobs/%s/state" % bare, {"state": "finished"})
    _end_part(jid)


def part_guard(sid, tid):
    p, jid = start_job(sid, tid, "e2e-guard-1")
    p2, jid2 = start_job(sid, tid, "e2e-user-paused")
    # 4. sleep / wake with a second, user-paused job
    api("POST", "/jobs/%s/pause" % jid2, {"reason": "user"})
    wait(lambda: job(jid2)["state"] == "paused", "user pause 2")
    r = api("POST", "/system/sleep")
    check("simulated sleep: Mac job checkpointed and paused (reason sleep) before sleep was allowed",
          job(jid)["state"] == "paused" and job(jid)["reason"] == "sleep", str(r.get("jobs")))
    check("user-paused job keeps reason 'user' through sleep", job(jid2)["reason"] == "user")
    api("POST", "/system/wake")
    wait(lambda: job(jid)["state"] == "running", "wake resume")
    time.sleep(2)
    check("wake: sleep-paused job resumed, user-paused job still paused",
          job(jid)["state"] == "running" and job(jid2)["state"] == "paused" and job(jid2)["reason"] == "user")

    # 5. guard: force a trip by raising the headroom above free RAM; newest low-priority job is saved + stopped
    api("POST", "/jobs/%s/resume" % jid2)
    wait(lambda: job(jid2)["state"] == "running", "job2 running")
    old = api("GET", "/settings")["ram_headroom_gb"]
    api("PUT", "/settings", {"ram_headroom_gb": int(api("GET", "/state")["mac"]["ram_total_gb"]) + 10})
    try:
        wait(lambda: job(jid2)["reason"] == "guard" and job(jid2)["state"] == "paused", "guard pause", timeout=30)
        wait(lambda: p2.poll() is not None, "guard exit", timeout=20)
        check("guard tripped: newest low-priority Mac job saved and exited (reason guard)",
              job(jid2)["exited"] and job(jid)["state"] in ("running", "pausing", "paused"))
        lr = api("POST", "/leases", {"session_id": sid, "backend": "mac", "ram_gb": 1, "cpu_cores": 1})
        check("Mac lease refused/queued while guard is tripped", lr["status"] != "granted", lr["reason"])
        api("DELETE", "/leases/" + lr["lease_id"])
    finally:
        api("PUT", "/settings", {"ram_headroom_gb": old})

    # 6. pause-all / resume-all
    api("POST", "/pause-all")
    wait(lambda: job(jid)["state"] == "paused", "pause-all")
    api("POST", "/resume-all")
    wait(lambda: job(jid)["state"] == "running", "resume-all (live job)")
    wait(lambda: job(jid2)["state"] in ("resuming", "running"), "resume-all relaunches the guard-stopped job", timeout=30)
    check("pause-all / resume-all (relaunches the guard-stopped job too)", True)
    _end_part(jid, jid2)


def part_relaunch(sid, tid):
    # 3. kill -9 and resume (coordinator relaunches resume_cmd)
    p, jid = start_job(sid, tid, "e2e-kill-relaunch")
    ck = wait(lambda: job(jid)["last_checkpoint_at"], "checkpoint before SIGKILL", timeout=15)
    os.killpg(p.pid, signal.SIGKILL)   # own session/group (start_new_session) -> kills only the job
    wait(lambda: job(jid)["state"] == "needs_relaunch", "crash detected", timeout=20)
    check("SIGKILL detected: job marked needs_relaunch", True, "last checkpoint %.0fs before kill" % (time.time() - ck))
    api("POST", "/jobs/%s/resume" % jid)
    wait(lambda: job(jid)["state"] == "running" and job(jid)["pid"] and job(jid)["pid"] != p.pid, "relaunched", timeout=30)

    def resumed():
        with open(os.path.join(LOADCAP_HOME, "logs", "job_%s.log" % jid)) as f:
            return [l for l in f.read().splitlines() if "resumed from ckpt-" in l]
    # the job reports running when it attaches, just before it loads its checkpoint and logs this line
    try:
        wait(resumed, "the resume line", timeout=15)
    except AssertionError:
        pass
    check("relaunch resumed from the latest checkpoint", resumed(), resumed()[-1:])
    cancel_run_checks()
    _end_part(jid)


def part_client(sid, tid):
    core_checks()
    client_checks(sid, tid)
    _end_part()


PARTS = {
    "pause": part_pause,
    "guard": part_guard,
    "relaunch": part_relaunch,
    "client": part_client,
}


def main():
    wanted = []
    rest = iter(sys.argv[1:])
    for a in rest:
        if a == "--part":
            wanted.append(next(rest, ""))
        elif not a.startswith("-"):
            wanted.append(a)
    if wanted:
        bad = [w for w in wanted if w not in PARTS]
        if bad:
            sys.exit("unknown e2e part(s): %s (choose from %s)" % (", ".join(bad), ", ".join(PARTS)))
    else:
        wanted = list(PARTS)

    sid, tid = _new_session()
    try:
        for name in wanted:
            PARTS[name](sid, tid)
    except BaseException:
        _drop_jobs(sid)
        raise
    api("DELETE", "/sessions/" + sid)
    shutil.rmtree(TMP, ignore_errors=True)
    failed = [n for n, ok, _ in results if not ok]
    print("\n%d/%d checks passed" % (len(results) - len(failed), len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
