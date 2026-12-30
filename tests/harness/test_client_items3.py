"""Items 57-60 for loadcap/client.py against local stub relay / coordinator servers (no network,
never :7777).     python test_client_items3.py <dir containing client.py>      (LOADCAP_NO_REQUESTS=1: urllib path)"""
import contextlib, hashlib, io, json, os, pickle, shutil, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, sys.argv[1]); import client as lc  # noqa
import client_time  # noqa
if os.environ.get("LOADCAP_NO_REQUESTS"):
    lc._rq = None
for k in ("LOADCAP_CKPT_SECONDS", "LOADCAP_CKPT_MIN", "LOADCAP_URL", "LOADCAP_RELAY_URL", "LOADCAP_JOB_TOKEN", "LOADCAP_JOB_ID",
          "LOADCAP_SESSION_ID", "KAGGLE_KERNEL_RUN_TYPE", "LOADCAP_OFFLINE"):
    os.environ.pop(k, None)
os.environ["LOADCAP_POLL_SECONDS"] = "1000"
NOWHERE = "http://127.0.0.1:9"       # default coordinator URL for these tests: never the live :7777
lc.DEFAULT_URL = NOWHERE
results = []
TOKEN = "T" * 32


def check(name, cond, detail=""):
    results.append(bool(cond)); print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)


class Srv(object):
    def _start(self, H):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown(); self.srv.server_close()


def _reply(h, code, obj, raw=None):
    b = raw if raw is not None else json.dumps(obj).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json" if raw is None else "text/plain")
    h.send_header("Content-Length", str(len(b))); h.end_headers(); h.wfile.write(b)


class Relay(Srv):
    """Stub relay: header routes (/api/job/*) and path routes (/api/control|progress/<token>).
    header_routes=False: like the relay before item 56 (Vercel answers a plain-text 404 for the new routes)."""
    def __init__(self):
        self.reqs = []              # (method, path, auth header, items or None)
        self.control = {"desired": "running"}
        self.script = []            # statuses to answer POSTs with, in order (then 200)
        self.get_script = []
        self.header_routes = True
        self.known = True
        relay = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _route(self):
                auth = self.headers.get("Authorization") or ""
                if self.path in ("/api/job/control", "/api/job/progress"):
                    if not relay.header_routes:
                        return None, True
                    return (auth[7:] if auth.startswith("Bearer ") else ""), False
                for pre in ("/api/control/", "/api/progress/"):
                    if self.path.startswith(pre):
                        return self.path[len(pre):], False
                return None, True

            def do_GET(self):
                tok, missing = self._route()
                relay.reqs.append(("GET", self.path, self.headers.get("Authorization"), None))
                if missing:
                    return _reply(self, 404, None, raw=b"The page could not be found\n\nNOT_FOUND\n")
                if tok != TOKEN or not relay.known:
                    return _reply(self, 404, {"error": "unknown job"})
                st = relay.get_script.pop(0) if relay.get_script else 200
                _reply(self, st, dict(relay.control, mac_last_seen=time.time()) if st == 200 else {"error": "x"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                tok, missing = self._route()
                body = json.loads(raw) if raw else {}
                items = body.get("items") if isinstance(body.get("items"), list) else [body]
                relay.reqs.append(("POST", self.path, self.headers.get("Authorization"), items))
                if missing:
                    return _reply(self, 404, None, raw=b"The page could not be found\n\nNOT_FOUND\n")
                if tok != TOKEN or not relay.known:
                    return _reply(self, 404, {"error": "unknown job"})
                st = relay.script.pop(0) if relay.script else 200
                if st != 200:
                    return _reply(self, st, {"error": "x"})
                _reply(self, 200, {"ok": True, "buffered": min(20, len(items)), "control": dict(relay.control, mac_last_seen=time.time())})
        self._start(H)

    def posted(self, kind=None):
        return [it for m, p, a, items in self.reqs if m == "POST" for it in items or [] if kind is None or it.get("kind") == kind]


class Coord(Srv):
    """Stub coordinator: /jobs, /jobs/{id}, /jobs/{id}/state|progress|control|pause, /metrics, /events,
    /sessions, /tabs/{id}. reset() forgets every job, session and tab (a coordinator on a new database)."""
    def __init__(self):
        self.bodies, self.jobs, self.sessions, self.tabs, self.n = [], {}, {}, {}, 0
        self.metrics, self.events = [], []
        self.metrics_limit = None       # reject a /metrics batch with more metrics than this (413)
        self.metrics_reject = set()     # names of metrics rejected with 400
        self.metrics_down = False       # /metrics: connection dropped (no answer)
        coord = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _body(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                return json.loads(raw) if raw else None

            def do_GET(self):
                coord.bodies.append(("GET", self.path, None))
                parts = self.path.strip("/").split("/")
                if self.path == "/sessions":
                    return _reply(self, 200, [dict(v, id=k) for k, v in coord.sessions.items()])
                if len(parts) == 2 and parts[0] == "tabs":
                    t = coord.tabs.get(parts[1])
                    return _reply(self, 200, dict(t, id=parts[1])) if t else _reply(self, 404, {"error": "unknown tab"})
                if len(parts) == 2 and parts[0] == "jobs":
                    j = coord.jobs.get(parts[1])
                    return _reply(self, 200, dict(j, id=parts[1])) if j else _reply(self, 404, {"error": "unknown job"})
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "control":
                    j = coord.jobs.get(parts[1])
                    return _reply(self, 200, coord.ctl(j)) if j else _reply(self, 404, {"error": "unknown job"})
                _reply(self, 404, {"error": "no route"})

            def do_POST(self):
                b = self._body(); coord.bodies.append(("POST", self.path, b))
                parts = self.path.strip("/").split("/")
                if self.path == "/jobs":
                    sid = b.get("session_id")
                    if sid and sid not in coord.sessions:
                        return _reply(self, 404, {"error": "unknown session"})
                    coord.n += 1; jid = "j_new%d" % coord.n
                    coord.jobs[jid] = {"session_id": sid, "tab_id": b.get("tab_id"), "private": bool(b.get("private")),
                                       "desired": "running", "state": "running", "reason": None}
                    return _reply(self, 200, {"job_id": jid, "state": "running"})
                if self.path == "/metrics":
                    if coord.metrics_down:
                        self.close_connection = True
                        return
                    if coord.metrics_limit is not None and len(b) > coord.metrics_limit:
                        return _reply(self, 413, {"error": "too large"})
                    if any(m.get("name") in coord.metrics_reject for m in b):
                        return _reply(self, 400, {"error": "bad metric"})
                    coord.metrics += b
                    return _reply(self, 200, {"ok": True})
                if self.path == "/events":
                    coord.events.append(b)
                    return _reply(self, 200, {"ok": True})
                if len(parts) == 3 and parts[0] == "jobs":
                    j = coord.jobs.get(parts[1])
                    if not j:
                        return _reply(self, 404, {"error": "unknown job %s" % parts[1]})
                    if parts[2] == "pause":
                        j.update(desired="paused", reason=(b or {}).get("reason") or "user")
                        return _reply(self, 200, coord.ctl(j))
                    if parts[2] in ("state", "progress"):
                        st = (b or {}).get("state")
                        if st == "paused" and j["desired"] != "paused":
                            return _reply(self, 200, coord.ctl(j))     # stale pause: like the real one
                        if st:
                            j["state"] = st
                        return _reply(self, 200, coord.ctl(j))
                _reply(self, 404, {"error": "no route"})
        self._start(H)

    def ctl(self, j):
        return {"desired": j["desired"], "state": j["state"], "reason": j["reason"]}

    def reset(self):
        self.jobs.clear(); self.sessions.clear(); self.tabs.clear()

    def posts(self, pred=lambda p: True):
        return [(p, b) for m, p, b in self.bodies if m == "POST" and pred(p)]


real_sleep = time.sleep
clock = client_time.of(lc)       # (the client's own sleep: a test replaces clock.sleep)
_consts = {k: getattr(lc, k, None) for k in ("KAGGLE_WORKING", "KAGGLE_INPUT", "MAX_LOSS_S", "LONG_STEP_S", "COLAB_DRIVE", "_ismount")}

def on_drive(path):
    """Item 144: a Colab runtime is released for keep-warm only with its checkpoint_dir inside a mounted
    Google Drive: tests of the release itself put the folder "on Drive" (lc.COLAB_DRIVE, lc._ismount)."""
    if hasattr(lc, "COLAB_DRIVE"):
        lc.COLAB_DRIVE = os.path.dirname(os.path.abspath(path))
        lc._ismount = lambda p: True



def run(name, fn):
    d = tempfile.mkdtemp(prefix="loadcap-items3-")
    cwd = os.getcwd()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            fn(d)
    except BaseException as e:   # noqa
        check(name, False, "raised %r" % e)
    finally:
        clock.sleep = real_sleep
        os.chdir(cwd)
        for k, v in _consts.items():
            if v is not None:
                setattr(lc, k, v)
        os.environ.pop("KAGGLE_KERNEL_RUN_TYPE", None)
        shutil.rmtree(d, ignore_errors=True)


def cloud(relay, d, **kw):
    kw.setdefault("label", "t")
    return lc.Controller(backend=kw.pop("backend", "colab"), checkpoint_dir=d, relay_url=relay.url, job_token=TOKEN, **kw)


def write_ckpt(path, step, label=None, run_id=None, w=1.0, meta=True):
    pk = {"__loadcap__": 1, "objects": {}, "values": {"w": w, "step": step}, "rng": None, "saved_at": time.time()}
    if meta:
        pk["loadcap"] = {"step": step, "epoch": 0, "compute_s": 1.0, "best": None}
        if label is not None:
            pk["loadcap"]["label"] = label
        if run_id is not None:
            pk["loadcap"]["run_id"] = run_id
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump(pk, f)


# ---------------------------------------------------------------------------------------------- 57: I3
def t_header_routes(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0}); c.log(loss=1.0); c._send()
    paths = [p for m, p, a, i in r.reqs]
    in_path = [p for p in paths if TOKEN in p]
    auth_ok = all(a == "Bearer " + TOKEN for m, p, a, i in r.reqs)
    check("57: cloud requests use /api/job/control + /api/job/progress with the token in an Authorization header, never in a path",
          paths and not in_path and auth_ok and "/api/job/progress" in paths and paths[0] == "/api/job/control",
          "paths %s" % sorted(set(paths)))
    r.stop()
run("header routes", t_header_routes)


def t_header_fallback(d):
    clock.sleep = lambda s: None                  # (the job asks again for two minutes before it trains)
    r = Relay(); r.header_routes = False          # a relay deployed before the header routes existed
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0}); c.log(loss=1.0); ctl = c._send(); c._send()
    olds = [p for m, p, a, i in r.reqs if not p.startswith("/api/job/")]
    # item 86 reversed this: no automatic fallback to token-in-path routes (the relay must be redeployed)
    check("57/86: an older relay without the header routes (plain 404): never falls back to the token-in-path routes",
          ctl is None and not olds and r.reqs, "old routes used: %d" % len(olds))
    r.stop()
    r = Relay(); r.known = False                  # the relay's own JSON 404: unknown job, not a missing route
    # (a new folder: a brand-new job. In the folder above, an existing job now holds on a relay 404 until the
    # relay has its control again, item 141)
    c = cloud(r, os.path.join(d, "new")); c._stop.set()
    c._send(); c._send()
    olds = [p for m, p, a, i in r.reqs if not p.startswith("/api/job/")]
    check("57: the relay's own 404 (unknown job) does not switch to the path routes", not olds, "%s" % olds)
    r.stop()
run("header fallback", t_header_fallback)


# ---------------------------------------------------------------------------------------------- 57: I4
def kaggle_dirs(d):
    work, inp = os.path.join(d, "working"), os.path.join(d, "input")
    os.makedirs(work); os.makedirs(inp)
    lc.KAGGLE_WORKING, lc.KAGGLE_INPUT = work, inp
    os.environ["KAGGLE_KERNEL_RUN_TYPE"] = "Batch"
    return work, inp


def t_kaggle_restore(d):
    work, inp = kaggle_dirs(d)
    prev = os.path.join(inp, "my-kernel", "ckpt", "run1")
    write_ckpt(os.path.join(prev, "ckpt-100.pt"), 100, label="k", w=5.0)
    with open(os.path.join(prev, "ckpt-200.pt"), "wb") as f:
        f.write(b"truncated")                                   # newest is unreadable: skipped
    write_ckpt(os.path.join(inp, "other-data", "ckpt", "run1", "ckpt-900.pt"), 900, label="someone-else")
    # item 82: only the notebook's own output, and only files whose sidecar matches this job's label,
    # run id (from the job token on a new Kaggle version) and sha256
    rid = hashlib.sha256(("loadcap-run-id:" + TOKEN).encode()).hexdigest()[:12]
    for s_, p_ in ((100, os.path.join(prev, "ckpt-100.pt")), (200, os.path.join(prev, "ckpt-200.pt"))):
        sha = hashlib.sha256(open(p_, "rb").read()).hexdigest()
        json.dump({"label": "k", "run_id": rid, "step": s_, "sha256": sha}, open(p_ + ".json", "w"))
    pk = pickle.load(open(os.path.join(prev, "ckpt-100.pt"), "rb")); pk["loadcap"]["run_id"] = rid
    pickle.dump(pk, open(os.path.join(prev, "ckpt-100.pt"), "wb"))
    sha = hashlib.sha256(open(os.path.join(prev, "ckpt-100.pt"), "rb").read()).hexdigest()
    json.dump({"label": "k", "run_id": rid, "step": 100, "sha256": sha}, open(os.path.join(prev, "ckpt-100.pt.json"), "w"))
    r = Relay(); r.control = {"desired": "running", "kaggle_slug": "me/my-kernel"}
    c = cloud(r, os.path.join(work, "ckpt", "run1"), label="k", backend="kaggle"); c._stop.set()
    st = {"step": 0}
    ok = c.restore(st)
    local = sorted(os.listdir(c.dir))
    first = [it for it in r.posted() if it.get("kind") == "progress"][:1]
    check("57/I4: Kaggle: no local checkpoint -> the newest valid one of this job is copied from /kaggle/input/<own notebook>/<same path> and restored",
          ok and st.get("w") == 5.0 and c.step_n == 100 and "ckpt-100.pt" in local and not any(x.endswith(".tmp") for x in local),
          "restored %s step %s files %s" % (ok, c.step_n, local))
    check("57/I4: the first progress report carries resumed_from_step=100 (and state running)",
          first and first[0].get("resumed_from_step") == 100 and first[0].get("state") == "running", "%s" % first)
    r.stop()
run("kaggle restore", t_kaggle_restore)


def t_kaggle_prefers_local(d):
    work, inp = kaggle_dirs(d)
    write_ckpt(os.path.join(inp, "k1", "ck", "ckpt-500.pt"), 500, label="k", w=9.0)
    write_ckpt(os.path.join(work, "ck", "ckpt-50.pt"), 50, label="k", w=2.0)
    c = lc.Controller(label="k", checkpoint_dir=os.path.join(work, "ck"), offline=True); c._stop.set()
    st = {}
    c.restore(st)
    check("57/I4: a valid local checkpoint wins; /kaggle/input is only looked at when there is none", st.get("w") == 2.0 and c.step_n == 50,
          "step %s" % c.step_n)
    os.environ.pop("KAGGLE_KERNEL_RUN_TYPE")
    shutil.rmtree(os.path.join(work, "ck"))
    c = lc.Controller(label="k", checkpoint_dir=os.path.join(work, "ck"), offline=True); c._stop.set()
    check("57/I4: not on Kaggle (KAGGLE_KERNEL_RUN_TYPE unset): /kaggle/input is not used", c.restore({}) is False)
run("kaggle local", t_kaggle_prefers_local)


def t_resumed_fresh(d):
    r = Relay(); r.script = [500]
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})                 # nothing to restore; this first send fails
    c._send()                              # the next one succeeds: the value is still pending
    c._send()
    reps = [it for it in r.posted("progress")]
    vals = [it.get("resumed_from_step") for it in reps]
    check("57/I4: a fresh start reports resumed_from_step=0, kept pending until a send succeeds, then not repeated",
          vals[:2] == [0, 0] and all(v is None for v in vals[2:]) and len(vals) == 3 and reps[1].get("state") == "running",
          "%s" % vals)
    r.stop()
run("resumed fresh", t_resumed_fresh)


def t_resumed_without_restore(d):
    co = Coord()
    c = lc.Controller(label="m", checkpoint_dir=d, url=co.url); c._stop.set()
    c._send()                              # the poller, before the script has restored anything
    before = [b for p, b in co.posts(lambda p: p.endswith("/progress"))]
    st = {"step": 0}
    c.step(st); c._send()
    after = [b for p, b in co.posts(lambda p: p.endswith("/progress"))][len(before):]
    check("57/I4: reports sent before restore()/the first step carry no step (they would overwrite the job's last known step)",
          before and all("step" not in b and "resumed_from_step" not in b for b in before), "%s" % before)
    check("57/I4: training without restore(): the first report after the first step carries resumed_from_step=0",
          after and after[0].get("resumed_from_step") == 0 and after[0].get("step") == 1, "%s" % after[:1])
    co.stop()
run("resumed without restore", t_resumed_without_restore)


# ---------------------------------------------------------------------------------------------- 58
class Clock(object):
    def __init__(self):
        self.t = 1000.0
    def __call__(self):
        return self.t


def with_clock(fn):
    clk = Clock()
    clock.monotonic = clk
    try:
        return fn(clk)
    finally:
        clock.monotonic = time.monotonic


def t_long_steps(d):
    co = Coord()
    def go(clk):
        c = lc.Controller(label="L", checkpoint_dir=d, url=co.url); c._stop.set()
        c.interval = 900.0      # the 15-min maximum: only the long-step rule can save earlier
        st = {"step": 0}
        c.restore(st)
        clk.t += 600            # model loading before the first step: not a step (no warning for it)
        c.step(st)
        c.save(st)
        n0 = len(c.checkpoints())
        saves = []
        for i in range(4):      # 4-minute steps: after 3 of them 12 min have passed; 12 + 4 > 15 -> save then
            clk.t += 240
            n = len(c.checkpoints()); last = c.last_ckpt_at
            c.step(st)
            saves.append(c.last_ckpt_at != last)
        return c, n0, saves
    c, n0, saves = with_clock(go)
    check("58: long steps: saves early so that time since the last save + the longest step + save time stays within 15 min",
          saves[:3] == [False, False, True], "saved at steps %s (without the rule: only once 15 min have passed)" % saves)
    warns = [e for e in co.events if e.get("level") == "warn" and "step" in str(e.get("msg"))]
    check("58: one warning event (not one per step) when a step is longer than 3 min, about this job; none for the load time",
          len(warns) == 1 and warns[0].get("job_id") == c.job_id, "%s" % warns)
    co.stop()
run("long steps", t_long_steps)


def t_long_steps_cloud(d):
    r = Relay()
    def go(clk):
        c = cloud(r, d); c._stop.set()
        st = {"step": 0}
        c.restore(st)
        for i in range(3):
            clk.t += 200
            c.step(st)
        c._send()
        return c
    with_clock(go)
    ev = [it for it in r.posted("event") if it.get("level") == "warn"]
    check("58: cloud: the long-step warning goes to the relay as one event item", len(ev) == 1, "%s" % ev)
    r.stop()
run("long steps cloud", t_long_steps_cloud)


def t_checkpoint_if_due(d):
    co = Coord()
    def go(clk):
        c = lc.Controller(label="V", checkpoint_dir=d, url=co.url); c._stop.set()
        c.interval = 720.0
        st = {"step": 0}
        c.restore(st)
        c.step(st)
        a = c.checkpoint_if_due(st)          # nothing due yet
        clk.t += 700; b0 = c.checkpoint_if_due(st)
        clk.t += 30; b = c.checkpoint_if_due(st)   # just saved: 30 s + the longest unit (700 s) < 15 min
        return c, a, b0, b
    c, a, b0, b = with_clock(go)
    check("58: ctl.checkpoint_if_due(state) for long phases: saves only when due, returns whether it saved",
          (a, b0, b) == (False, True, False), "%s %s %s" % (a, b0, b))
    doc = (lc.Controller.checkpoint_if_due.__doc__ or "") + (lc.__doc__ or "")
    check("58: checkpoint_if_due is documented (docstring)", "checkpoint_if_due" in (lc.__doc__ or "") and len(lc.Controller.checkpoint_if_due.__doc__ or "") > 40)
    co.stop()
run("checkpoint_if_due", t_checkpoint_if_due)


def t_checkpoint_if_due_pause(d):
    co = Coord()
    c = lc.Controller(label="W", checkpoint_dir=d, url=co.url); c._stop.set()
    clock.sleep = lambda s: None
    st = {"step": 0}
    c.restore(st); c.step(st)
    c.control = {"desired": "paused", "exit_after_save": True, "reason": "guard"}
    co.jobs[c.job_id].update(desired="paused", reason="guard")
    try:
        c.checkpoint_if_due(st)
        ok = False
    except SystemExit:
        ok = bool(c.checkpoints())
    check("58: checkpoint_if_due honours a request to save and stop (inside a long validation)", ok)
    co.stop()
run("checkpoint_if_due pause", t_checkpoint_if_due_pause)


# ---------------------------------------------------------------------------------------------- 59
def t_identity(d):
    c = lc.Controller(label="A", checkpoint_dir=d, offline=True); c._stop.set()
    c.save({"step": 0, "w": 1.0})
    pk = lc._load(c.latest_checkpoint())
    rid = (pk.get("loadcap") or {}).get("run_id")
    check("59: checkpoints carry the job label and a run id", (pk.get("loadcap") or {}).get("label") == "A" and isinstance(rid, str) and len(rid) >= 8, "%s" % pk.get("loadcap"))
    # (item 83: a second live run in the folder needs allow_foreign=True at init)
    c2 = lc.Controller(label="B", checkpoint_dir=d, offline=True, allow_foreign=True); c2._stop.set()
    st = {"w": 0.0}
    got = c2.restore(st)
    check("59: restore() refuses a checkpoint of another label: starts fresh, state untouched", got is False and st == {"w": 0.0} and c2.step_n == 0)
    c3 = lc.Controller(label="B", checkpoint_dir=d, offline=True, allow_foreign=True); c3._stop.set()
    check("59: ...unless allow_foreign=True", c3.restore(st, allow_foreign=True) is True and st.get("w") == 1.0)
    d2 = os.path.join(d, "old"); write_ckpt(os.path.join(d2, "ckpt-7.pt"), 7, meta=False, w=3.0)
    c4 = lc.Controller(label="C", checkpoint_dir=d2, offline=True); c4._stop.set()
    st = {}
    check("59: an old checkpoint without metadata is accepted", c4.restore(st) is True and st.get("w") == 3.0)
    d5 = os.path.join(d, "own"); a = lc.Controller(label="A", checkpoint_dir=d5, offline=True); a._stop.set()
    a.save({"step": 0, "w": 1.0}); rid5 = a.run_id
    c5 = lc.Controller(label="A", checkpoint_dir=d5, offline=True); c5._stop.set()     # its relaunch (job file)
    c5.restore({})
    check("59: a resumed run keeps its run id", c5.run_id == rid5, "%s vs %s" % (getattr(c5, "run_id", None), rid5))
run("identity", t_identity)


def t_no_prune_foreign(d):
    for s in (100, 200, 300):
        write_ckpt(os.path.join(d, "ckpt-%d.pt" % s), s, label="other")
    c = lc.Controller(label="mine", checkpoint_dir=d, offline=True, keep=2); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    for i in range(4):
        c.step_n = i + 1
        c.save(st)
    names = sorted(os.listdir(d))
    check("59: after refusing another run's checkpoints, save() prunes only its own",
          all("ckpt-%d.pt" % s in names for s in (100, 200, 300)) and "ckpt-4.pt" in names and "ckpt-3.pt" in names and "ckpt-1.pt" not in names,
          "%s" % names)
run("no prune foreign", t_no_prune_foreign)


def t_default_dir(d):
    os.chdir(d)
    c = lc.Controller(label="my run/1", offline=True); c._stop.set()
    check("59: the default checkpoint_dir includes the label", os.path.dirname(c.dir) == os.path.join(os.path.realpath(d), "checkpoints")
          and os.path.basename(c.dir) not in ("checkpoints", "") and "my" in os.path.basename(c.dir) and "/" not in os.path.basename(c.dir), c.dir)
    os.makedirs("checkpoints2")
    os.chdir("checkpoints2")
    os.makedirs("checkpoints")
    json.dump({"job_id": None, "label": "legacy"}, open("checkpoints/loadcap_job.json", "w"))
    write_ckpt(os.path.join("checkpoints", "ckpt-40.pt"), 40, label="legacy")
    c = lc.Controller(label="legacy", offline=True); c._stop.set()
    st = {}
    check("59: ./checkpoints holding this label's job file (an older client.py's default) is still used", c.restore(st) and c.step_n == 40,
          "%s %s" % (c.dir, c.step_n))
    c = lc.Controller(label="newjob", offline=True); c._stop.set()
    check("59: ...but not for another label", c.dir.endswith(os.path.join("checkpoints", "newjob")), c.dir)
run("default dir", t_default_dir)


def t_privacy_jobfile(d):
    co = Coord(); co.sessions["s_1"] = {"status": "active", "private": True}
    c = lc.Controller(label="p", checkpoint_dir=d, url=co.url, session_id="s_1"); c._stop.set()
    jf = json.load(open(os.path.join(d, "loadcap_job.json")))
    check("59: the job file records the session and the effective privacy (private session -> private)",
          jf.get("session_id") == "s_1" and jf.get("private") is True, "%s" % jf)
    co.reset()
    c._send()
    reg = co.posts(lambda p: p == "/jobs")[-1][1]
    check("59: after a coordinator reset, the job of a private session is re-registered private: true", reg.get("private") is True and len(co.posts(lambda p: p == "/jobs")) == 2, "%s" % reg)
    co.stop()
run("privacy jobfile", t_privacy_jobfile)


def t_privacy_public(d):
    co = Coord(); co.sessions["s_1"] = {"status": "active", "private": False}
    c = lc.Controller(label="q", checkpoint_dir=d, url=co.url, session_id="s_1"); c._stop.set()
    jf = json.load(open(os.path.join(d, "loadcap_job.json")))
    co.reset()
    c._send()
    reg = co.posts(lambda p: p == "/jobs")[-1][1]
    check("59: an established public job is re-registered public", jf.get("private") is False and not reg.get("private"), "%s %s" % (jf, reg))
    co.stop()
    co = Coord()
    d2 = os.path.join(d, "x"); os.makedirs(d2)
    json.dump({"job_id": "j_old", "label": "q", "session_id": None, "backend": "mac"}, open(os.path.join(d2, "loadcap_job.json"), "w"))
    c = lc.Controller(label="q", checkpoint_dir=d2, url=co.url); c._stop.set()
    reg = co.posts(lambda p: p == "/jobs")[-1][1]
    check("59: an older job file (privacy unknown) naming a job the coordinator lost: re-registered private: true", reg.get("private") is True, "%s" % reg)
    co.stop()
    co = Coord(); co.sessions["s_2"] = {"status": "active", "private": False}
    d3 = os.path.join(d, "y"); os.makedirs(d3)
    c = lc.Controller(label="z", checkpoint_dir=d3, url=co.url, session_id="s_2", private=True); c._stop.set()
    reg = co.posts(lambda p: p == "/jobs")[-1][1]
    check("59: init(private=True) registers the job private", reg.get("private") is True, "%s" % reg)
    co.stop()
run("privacy public", t_privacy_public)


def t_jobfile_other_session(d):
    co = Coord(); co.sessions["s_a"] = {"status": "active"}; co.sessions["s_b"] = {"status": "active"}
    c = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s_a"); c._stop.set()
    first = c.job_id
    of = os.path.join(d, ".loadcap_owner.json")          # (item 83: the first run has stopped; otherwise s_b is refused)
    o = json.load(open(of)); o["updated_at"] = time.time() - 7200; json.dump(o, open(of, "w"))
    c2 = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s_b"); c2._stop.set()
    c3 = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s_b"); c3._stop.set()
    check("59: the job file of another session's job is not reattached (a new job is registered); the same session reattaches",
          c2.job_id != first and c3.job_id == c2.job_id, "%s %s %s" % (first, c2.job_id, c3.job_id))
    co.stop()
run("jobfile other session", t_jobfile_other_session)


# ---------------------------------------------------------------------------------------------- 60
def t_metrics_rejected(d):
    co = Coord(); co.metrics_limit = 100; co.metrics_reject = {"bad"}
    c = lc.Controller(label="m", checkpoint_dir=d, url=co.url); c._stop.set()
    for i in range(350):
        c.log(step=i, loss=float(i))
    c.log(step=5, bad=1.0)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        ctl = c._send()
    names = sorted(set(m["name"] for m in co.metrics))
    check("60: a rejected local metrics batch is split (413) and a single rejected metric dropped with a warning; control still read",
          ctl is not None and len(co.metrics) == 350 and names == ["loss"] and not c.metrics_buf and "bad" in err.getvalue(),
          "delivered %d buffered %d warn %r" % (len(co.metrics), len(c.metrics_buf), err.getvalue()[:100]))
    order = [p for m, p, b in co.bodies if m == "POST" and (p.endswith("/progress") or p == "/metrics")]
    check("60: the control (progress) request goes before metrics delivery", order and order[0].endswith("/progress"), "%s" % order[:3])
    co.metrics_down = True
    c.log(step=1, loss=1.0)
    with contextlib.redirect_stderr(io.StringIO()):
        ctl = c._send()
    check("60: metrics are kept for retry when the coordinator can't be reached for them (not split or dropped); control still read",
          ctl is not None and len(c.metrics_buf) == 1, "buffered %d ctl %s" % (len(c.metrics_buf), ctl))
    co.stop()
run("metrics rejected", t_metrics_rejected)


def t_paused_404(d):
    co = Coord()
    c = lc.Controller(label="z", checkpoint_dir=d, url=co.url); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    co.jobs[c.job_id].update(desired="paused", reason="user")
    c.control = {"desired": "paused", "reason": "user"}
    polls = {"n": 0}
    def fake_sleep(s):
        polls["n"] += 1
        if polls["n"] == 2:
            co.reset()                      # the coordinator restarts on a new database while the job is paused
        if polls["n"] > 8:
            raise KeyboardInterrupt("still paused (good)")
    clock.sleep = fake_sleep
    try:
        c._pause(st)
        why = "resumed"
    except KeyboardInterrupt:
        why = "stayed paused"
    new = c.job_id
    j = co.jobs.get(new)
    check("60: a paused client whose control poll gets 404 re-attaches and stays paused (new job held paused)",
          why == "stayed paused" and j is not None and j["desired"] == "paused" and j["state"] == "paused",
          "%s, job %s %s" % (why, new, j))
    co.stop()
run("paused 404", t_paused_404)


def t_cloud_init_pause(d):
    r = Relay(); r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 20}
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] >= 3:
            r.control = {"desired": "running", "keep_warm_minutes": 20}
    clock.sleep = fake_sleep
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    paused = [it for it in r.posted() if it.get("state") == "paused"]
    check("60: cloud init reads the control doc first and holds a pause before training (no checkpoint saved)",
          paused and n["i"] >= 3 and not c.checkpoints() and r.reqs[0][1].endswith("/control") and "step" not in paused[0],
          "paused reports %d polls %d ckpts %s" % (len(paused), n["i"], c.checkpoints()))
    r.stop()
    r = Relay(); r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
    clock.sleep = lambda s: None
    on_drive(os.path.join(d, "b"))
    try:
        cloud(r, os.path.join(d, "b"))._stop.set()
        ok = False
    except SystemExit:
        ok = any(it.get("released") for it in r.posted())
    check("60: a pause at start with keep-warm 0: reports released and exits before training", ok)
    r.stop()
    r = Relay(); r.control = {"desired": "running", "cancel": True}
    try:
        cloud(r, os.path.join(d, "c"))._stop.set()
        ok = False
    except SystemExit:
        ok = any(it.get("state") == "finished" and it.get("end_reason") == "cancelled" for it in r.posted())
    check("60: a cancel at start: reports finished (cancelled) and exits before training", ok)
    r.stop()
run("cloud init pause", t_cloud_init_pause)


def t_cloud_control_on_failure(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    r.script = [413]
    r.control = {"desired": "paused", "reason": "user"}
    c.log(loss=1.0)
    c._send()
    check("60: cloud: a rejected progress POST still reads the control doc (GET), so a pause is seen",
          (c.control or {}).get("desired") == "paused", "%s" % c.control)
    r.stop()
run("cloud control on failure", t_cloud_control_on_failure)


print("\n%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
