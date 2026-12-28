"""Items 82-89 (client side) for loadcap/client.py against local stub relay / coordinator servers (no
network, never :7777).     python test_client_items4.py <dir containing client.py>     (LOADCAP_NO_REQUESTS=1: urllib)"""
import contextlib, hashlib, io, json, os, pickle, shutil, sys, tempfile, threading, time, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, sys.argv[1]); import client as lc  # noqa
if os.environ.get("LOADCAP_NO_REQUESTS"):
    lc._rq = None
for k in ("LOADCAP_CKPT_SECONDS", "LOADCAP_CKPT_MIN", "LOADCAP_URL", "LOADCAP_RELAY_URL", "LOADCAP_JOB_TOKEN", "LOADCAP_JOB_ID",
          "LOADCAP_SESSION_ID", "KAGGLE_KERNEL_RUN_TYPE", "LOADCAP_OFFLINE", "LOADCAP_KAGGLE_SLUG"):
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
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown(); self.srv.server_close()


def _reply(h, code, obj, raw=None):
    b = raw if raw is not None else json.dumps(obj).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json" if raw is None else "text/plain")
    h.send_header("Content-Length", str(len(b))); h.end_headers(); h.wfile.write(b)


class Relay(Srv):
    """Stub relay with header routes. met_room: how many more metrics items fit (None = no limit); when a POST
    holds more, the relay stores the progress/event items and the metrics items that fit (a prefix) and answers
    429 {"error": "metrics buffer full", "buffered", "control"} (J6). header_routes=False: a relay deployed
    before /api/job/* (Vercel's plain-text 404)."""
    def __init__(self):
        self.reqs = []
        self.control = {"desired": "running"}
        self.script, self.get_script = [], []
        self.header_routes = True
        self.met_room = None
        self.stored = []            # items accepted, in order
        relay = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _tok(self):
                auth = self.headers.get("Authorization") or ""
                if self.path in ("/api/job/control", "/api/job/progress") and relay.header_routes:
                    return auth[7:] if auth.startswith("Bearer ") else "", False
                for pre in ("/api/control/", "/api/progress/"):
                    if self.path.startswith(pre):
                        return self.path[len(pre):], False
                return None, True

            def do_GET(self):
                tok, missing = self._tok()
                relay.reqs.append(("GET", self.path, None))
                if missing:
                    return _reply(self, 404, None, raw=b"The page could not be found\n\nNOT_FOUND\n")
                if tok != TOKEN:
                    return _reply(self, 404, {"error": "unknown job"})
                st = relay.get_script.pop(0) if relay.get_script else 200
                _reply(self, st, dict(relay.control, mac_last_seen=time.time()) if st == 200 else {"error": "x"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                tok, missing = self._tok()
                body = json.loads(raw) if raw else {}
                items = body.get("items") if isinstance(body.get("items"), list) else [body]
                relay.reqs.append(("POST", self.path, items))
                if missing:
                    return _reply(self, 404, None, raw=b"The page could not be found\n\nNOT_FOUND\n")
                if tok != TOKEN:
                    return _reply(self, 404, {"error": "unknown job"})
                st = relay.script.pop(0) if relay.script else 200
                if st != 200:
                    return _reply(self, st, {"error": "x"})
                ctl = dict(relay.control, mac_last_seen=time.time())
                n, full = 0, False
                for it in items[:20]:
                    if it.get("kind") == "metrics":
                        if full or (relay.met_room is not None and relay.met_room <= 0):
                            full = True
                            continue
                        if relay.met_room is not None:
                            relay.met_room -= 1
                    relay.stored.append(it); n += 1
                if full:
                    return _reply(self, 429, {"error": "metrics buffer full", "buffered": n, "control": ctl})
                _reply(self, 200, {"ok": True, "buffered": n, "control": ctl})
        self._start(H)

    def posted(self, kind=None):
        return [it for m, p, items in self.reqs if m == "POST" for it in items or [] if kind is None or it.get("kind") == kind]

    def stored_metrics(self):
        return [m for it in self.stored if it.get("kind") == "metrics" for m in it["metrics"]]


class Coord(Srv):
    """Stub coordinator: /jobs, /jobs/{id}, /jobs/{id}/state|progress|control|pause, /metrics, /events, /sessions.
    extra: fields added to every control answer (expected_step, fresh_start, ...). register_fail: how many
    POST /jobs answer 500 first. on_metrics: called (in the server thread) when /metrics is posted."""
    def __init__(self):
        self.bodies, self.jobs, self.sessions, self.n = [], {}, {}, 0
        self.extra = {}
        self.echo_step = False          # control carries expected_step = the job's last reported step (J5)
        self.register_fail = 0
        self.on_metrics = None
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
                    if coord.register_fail > 0:
                        coord.register_fail -= 1
                        return _reply(self, 500, {"error": "busy"})
                    sid = b.get("session_id")
                    if sid and sid not in coord.sessions:
                        return _reply(self, 404, {"error": "unknown session"})
                    coord.n += 1; jid = "j_new%d" % coord.n
                    coord.jobs[jid] = {"session_id": sid, "private": bool(b.get("private")), "desired": "running",
                                       "state": "running", "reason": None, "cwd": b.get("cwd")}
                    return _reply(self, 200, {"job_id": jid, "state": "running"})
                if self.path == "/metrics":
                    if coord.on_metrics:
                        coord.on_metrics()
                    return _reply(self, 200, {"ok": True})
                if self.path == "/events":
                    return _reply(self, 200, {"ok": True})
                if len(parts) == 3 and parts[0] == "jobs":
                    j = coord.jobs.get(parts[1])
                    if not j:
                        return _reply(self, 404, {"error": "unknown job"})
                    if parts[2] == "pause":
                        j.update(desired="paused", reason=(b or {}).get("reason") or "user")
                        return _reply(self, 200, coord.ctl(j))
                    if parts[2] in ("state", "progress"):
                        if isinstance((b or {}).get("step"), int):
                            j["step"] = b["step"]
                        st = (b or {}).get("state")
                        if st == "paused" and j["desired"] != "paused":
                            return _reply(self, 200, coord.ctl(j))
                        if st:
                            j["state"] = st
                        return _reply(self, 200, coord.ctl(j))
                _reply(self, 404, {"error": "no route"})
        self._start(H)

    def ctl(self, j):
        d = dict({"desired": j["desired"], "state": j["state"], "reason": j["reason"]}, **self.extra)
        if self.echo_step:
            d["expected_step"] = j.get("step") or 0
        return d

    def posts(self, pred=lambda p: True):
        return [(p, b) for m, p, b in self.bodies if m == "POST" and pred(p)]


real_sleep = time.sleep



class ClientTime(object):
    """`time` as client.py sees it. A test replaces clock.sleep: time.sleep itself is used by others too, for example by
    subprocess, which waits for a program in steps of 0.001, 0.002, 0.004 s, ..."""
    sleep = staticmethod(real_sleep)

    def __getattr__(self, name):
        return getattr(time, name)


lc.time = clock = ClientTime()
_consts = {k: getattr(lc, k, None) for k in ("KAGGLE_WORKING", "KAGGLE_INPUT", "SPOOL_MAX")}


def run(name, fn):
    d = tempfile.mkdtemp(prefix="loadcap-items4-")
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
        os.environ.pop("LOADCAP_KAGGLE_SLUG", None)
        sys.modules.pop("google.colab", None); sys.modules.pop("google", None)
        shutil.rmtree(d, ignore_errors=True)


def cloud(relay, d, **kw):
    kw.setdefault("label", "t")
    return lc.Controller(backend=kw.pop("backend", "colab"), checkpoint_dir=d, relay_url=relay.url, job_token=TOKEN, **kw)


class Boom(object):
    """Unpickling this creates `path` (stands for code run by a hostile pickle)."""
    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return (open, (self.path, "w"))


def write_raw(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump(obj, f)


def sidecar(path, **kw):
    with open(path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    d = dict({"sha256": sha}, **kw)
    with open(path + ".json", "w") as f:
        json.dump(d, f)
    return d


def kaggle_dirs(d):
    work, inp = os.path.join(d, "working"), os.path.join(d, "input")
    os.makedirs(work); os.makedirs(inp)
    lc.KAGGLE_WORKING, lc.KAGGLE_INPUT = work, inp
    os.environ["KAGGLE_KERNEL_RUN_TYPE"] = "Batch"
    return work, inp


# ---------------------------------------------------------------------------------------------- 82
def t_sidecar(d):
    c = lc.Controller(label="sc", checkpoint_dir=d, offline=True); c._stop.set()
    st = {"step": 0, "w": 1.0}
    c.restore(st); c.step(st)
    p = c.save(st)
    sc = json.load(open(p + ".json")) if os.path.exists(p + ".json") else {}
    sha = hashlib.sha256(open(p, "rb").read()).hexdigest()
    check("82: every checkpoint gets a sidecar <file>.json with label, run_id, step and the file's sha256",
          sc.get("label") == "sc" and sc.get("run_id") == c.run_id and sc.get("step") == 1 and sc.get("sha256") == sha, "%s" % sc)
    c.epoch_end(st, metric=1.0, mode="min")
    best = os.path.join(d, "best.pt")
    bsc = json.load(open(best + ".json")) if os.path.exists(best + ".json") else {}
    check("82: best.pt has its sidecar too (matching its content)",
          bsc.get("sha256") == hashlib.sha256(open(best, "rb").read()).hexdigest() and bsc.get("run_id") == c.run_id, "%s" % bsc)
    for _ in range(4):
        c.step(st); c.save(st)
    left = sorted(f for f in os.listdir(d) if f.startswith("ckpt-"))
    pairs = all((f[:-5] in left) for f in left if f.endswith(".json"))
    check("82: pruning removes a checkpoint's sidecar with it", pairs and len([f for f in left if f.endswith(".pt")]) == 2, "%s" % left)
run("sidecar", t_sidecar)


def first_run(relay, work, rel="ck"):
    """A Kaggle version that trains and saves (its /kaggle/working/<rel> becomes the next version's input)."""
    c = cloud(relay, os.path.join(work, rel), label="k", backend="kaggle"); c._stop.set()
    st = {"step": 0, "w": 0.0}
    c.restore(st)
    for _ in range(3):
        c.step(st)
    st["w"] = 7.0
    p = c.save(st)
    return c, p


def mount_output(work, inp, name, rel="ck"):
    """Kaggle mounts the previous version's output at /kaggle/input/<notebook>/ (and wipes /kaggle/working)."""
    dst = os.path.join(inp, name)
    shutil.copytree(work, dst)
    shutil.rmtree(work); os.makedirs(work)
    return os.path.join(dst, rel)


def t_kaggle_own_output(d):
    work, inp = kaggle_dirs(d)
    r = Relay(); r.control = {"desired": "running", "kaggle_slug": "someone/my-kernel"}
    c1, p1 = first_run(r, work)
    mount_output(work, inp, "my-kernel")
    c2 = cloud(r, os.path.join(work, "ck"), label="k", backend="kaggle"); c2._stop.set()
    st = {"step": 0}
    ok = c2.restore(st)
    check("82: a new Kaggle version (empty working dir, same job token) restores its own previous output via the "
          "control doc's kaggle_slug; same run id", ok and st.get("w") == 7.0 and c2.step_n == 3 and c2.run_id == c1.run_id,
          "ok %s step %s run %s/%s" % (ok, c2.step_n, c2.run_id, c1.run_id))
    loc = os.path.join(c2.dir, "ckpt-3.pt")
    check("82: the imported checkpoint and its sidecar are in checkpoint_dir", os.path.exists(loc) and os.path.exists(loc + ".json"))
    r.stop()
run("kaggle own output", t_kaggle_own_output)


def t_kaggle_slug_sources(d):
    work, inp = kaggle_dirs(d)
    r = Relay()
    c1, _ = first_run(r, work)
    mount_output(work, inp, "nb-one")
    c2 = cloud(r, os.path.join(work, "ck"), label="k", backend="kaggle", kaggle_slug="me/nb-one"); c2._stop.set()
    check("82: kaggle_slug= passed to init also finds the own output", c2.restore({}) and c2.step_n == 3)
    shutil.rmtree(work); os.makedirs(work)
    os.environ["LOADCAP_KAGGLE_SLUG"] = "nb-one"
    c3 = cloud(r, os.path.join(work, "ck"), label="k", backend="kaggle"); c3._stop.set()
    check("82: ...and so does LOADCAP_KAGGLE_SLUG", c3.restore({}) and c3.step_n == 3)
    os.environ.pop("LOADCAP_KAGGLE_SLUG")
    shutil.rmtree(work); os.makedirs(work)
    c4 = cloud(r, os.path.join(work, "ck"), label="k", backend="kaggle"); c4._stop.set()
    check("82: no slug known anywhere: /kaggle/input is not searched at all", c4.restore({}) is False and not c4.checkpoints())
    r.stop()
run("kaggle slug sources", t_kaggle_slug_sources)


def t_kaggle_untrusted(d):
    work, inp = kaggle_dirs(d)
    r = Relay(); r.control = {"desired": "running", "kaggle_slug": "me/mine"}
    c1, _ = first_run(r, work)
    run_id = c1.run_id
    mine = mount_output(work, inp, "mine")
    for f in os.listdir(mine):                                     # the own output has nothing usable now
        os.unlink(os.path.join(mine, f))
    marks = {k: os.path.join(d, "PWNED-" + k) for k in ("other", "nosidecar", "badsha", "badrun", "badlabel")}
    # another dataset with a perfect-looking sidecar (right label and run id): never looked at
    p = os.path.join(inp, "evil-data", "ck", "ckpt-900.pt"); write_raw(p, Boom(marks["other"]))
    sidecar(p, label="k", run_id=run_id, step=900)
    # the own output: no sidecar / wrong sha256 / another run id / another label
    p = os.path.join(mine, "ckpt-800.pt"); write_raw(p, Boom(marks["nosidecar"]))
    p = os.path.join(mine, "ckpt-700.pt"); write_raw(p, Boom(marks["badsha"]))
    json.dump({"label": "k", "run_id": run_id, "step": 700, "sha256": "0" * 64}, open(p + ".json", "w"))
    p = os.path.join(mine, "ckpt-600.pt"); write_raw(p, Boom(marks["badrun"])); sidecar(p, label="k", run_id="other", step=600)
    p = os.path.join(mine, "ckpt-500.pt"); write_raw(p, Boom(marks["badlabel"])); sidecar(p, label="x", run_id=run_id, step=500)
    c2 = cloud(r, os.path.join(work, "ck"), label="k", backend="kaggle"); c2._stop.set()
    ok = c2.restore({})
    hit = [k for k, m in marks.items() if os.path.exists(m)]
    check("82: nothing under /kaggle/input is unpickled unless it is in the own output with a sidecar matching "
          "label, run id and sha256 (other datasets, no sidecar, bad sha, other run, other label)",
          ok is False and not hit and not c2.checkpoints(), "restored %s, unpickled %s" % (ok, hit))
    r.stop()
run("kaggle untrusted", t_kaggle_untrusted)


def t_local_legacy(d):
    write_raw(os.path.join(d, "ckpt-40.pt"), {"__loadcap__": 1, "objects": {}, "values": {"w": 3.0}, "rng": None,
                                               "saved_at": time.time(), "loadcap": {"step": 40, "epoch": 0, "label": "L"}})
    c = lc.Controller(label="L", checkpoint_dir=d, offline=True); c._stop.set()
    st = {}
    check("82: a local checkpoint without a sidecar (older run) is still restored from checkpoint_dir",
          c.restore(st) and st.get("w") == 3.0 and c.step_n == 40)
run("local legacy", t_local_legacy)


# ---------------------------------------------------------------------------------------------- 83
def t_owner_live(d):
    co = Coord(); co.sessions.update({"s1": {"status": "active"}, "s2": {"status": "active"}})
    a = lc.Controller(label="same", checkpoint_dir=d, url=co.url, session_id="s1"); a._stop.set()
    st = {"step": 0, "w": 1.0}
    a.restore(st); a.step(st); a.save(st)
    own = json.load(open(os.path.join(d, ".loadcap_owner.json"))) if os.path.exists(os.path.join(d, ".loadcap_owner.json")) else {}
    check("83: init writes <checkpoint_dir>/.loadcap_owner.json (run_id, label, session)",
          own.get("run_id") == a.run_id and own.get("label") == "same" and own.get("session") == "s1", "%s" % own)
    try:
        b = lc.Controller(label="same", checkpoint_dir=d, url=co.url, session_id="s2"); b._stop.set()
        refused, b_run = False, b.run_id
    except Exception as e:
        refused, b_run = "checkpoint" in str(e).lower() or "owned" in str(e).lower(), None
    check("83: another session's run with the same label and folder, while the owner is live -> clear error, no job "
          "registered", refused and len(co.posts(lambda p: p == "/jobs")) == 1, "refused %s run %s" % (refused, b_run))
    b = lc.Controller(label="same", checkpoint_dir=d, url=co.url, session_id="s2", allow_foreign=True); b._stop.set()
    st2 = {"step": 0}
    ok = b.restore(st2)
    check("83: allow_foreign=True: allowed, a different run id, and restore() adopts nothing from the other run",
          b.run_id != a.run_id and ok is False and b.step_n == 0, "run %s vs %s, restored %s" % (b.run_id, a.run_id, ok))
    co.stop()
run("owner live", t_owner_live)


def t_owner_stale(d):
    co = Coord(); co.sessions.update({"s1": {"status": "active"}, "s2": {"status": "active"}})
    os.environ["LOADCAP_CKPT_SECONDS"] = "60"
    try:
        a = lc.Controller(label="same", checkpoint_dir=d, url=co.url, session_id="s1"); a._stop.set()
        st = {"step": 0, "w": 1.0}
        a.restore(st)
        for _ in range(5):
            a.step(st)
        a.save(st); a.epoch_end(st, metric=0.5, mode="min")
        theirs = sorted(f for f in os.listdir(d) if f.startswith("ckpt-") and f.endswith(".pt"))
        best_before = open(os.path.join(d, "best.pt"), "rb").read()
        of = os.path.join(d, ".loadcap_owner.json")
        o = json.load(open(of)); o["updated_at"] = time.time() - 3600; json.dump(o, open(of, "w"))
        os.utime(of, (time.time() - 3600, time.time() - 3600))
        b = lc.Controller(label="same", checkpoint_dir=d, url=co.url, session_id="s2"); b._stop.set()
        st2 = {"step": 0}
        ok = b.restore(st2)
        check("83: the job file of another session's run is not adopted: a new run id", b.run_id != a.run_id)
        check("83: a stale owner of another session: the folder is taken over, its checkpoints are not restored",
              ok is False and b.step_n == 0, "restored %s step %s" % (ok, b.step_n))
        for _ in range(9):
            b.step(st2); b.save(st2)
        b.epoch_end(st2, metric=0.1, mode="min")
        left = sorted(f for f in os.listdir(d) if f.startswith("ckpt-") and f.endswith(".pt"))
        check("83: pruning touches only this run's checkpoints (the other run's are all still there)",
              all(f in left for f in theirs), "theirs %s left %s" % (theirs, left))
        check("83: best.pt of the other run is not overwritten", open(os.path.join(d, "best.pt"), "rb").read() == best_before)
    finally:
        os.environ.pop("LOADCAP_CKPT_SECONDS", None)
    co.stop()
run("owner stale", t_owner_stale)


def t_owner_relaunch(d):
    co = Coord(); co.sessions.update({"s1": {"status": "active"}})
    a = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s1"); a._stop.set()
    st = {"step": 0, "w": 2.0}
    a.restore(st); a.step(st); a.step(st); a.save(st)
    b = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s1"); b._stop.set()    # kill -9 + relaunch
    st2 = {}
    check("83: a relaunch of the same run (same job file) is not refused and resumes", b.restore(st2) and b.step_n == 2 and b.run_id == a.run_id)
    c = lc.Controller(label="r", checkpoint_dir=d, offline=True); c._stop.set()                  # no session at all
    check("83: a sessionless relaunch of it also resumes", c.restore({}) and c.step_n == 2)
    co.stop()
run("owner relaunch", t_owner_relaunch)


# ---------------------------------------------------------------------------------------------- 84
def t_cwd(d):
    co = Coord()
    os.chdir(d)
    a = lc.Controller(label="cw", checkpoint_dir=os.path.join(d, "ck"), url=co.url); a._stop.set()
    reg = [b for p, b in co.posts(lambda p: p == "/jobs")]
    b = lc.Controller(label="cw", checkpoint_dir=os.path.join(d, "ck"), url=co.url); b._stop.set()
    att = [b_ for p, b_ in co.posts(lambda p: p.endswith("/state"))]
    check("84: registration sends cwd = os.getcwd()", reg and reg[0].get("cwd") == os.getcwd(), "%s" % (reg[:1],))
    check("84: re-attachment (POST /jobs/{id}/state) sends cwd too", att and att[0].get("cwd") == os.getcwd(), "%s" % att[:1])
    co.stop()
run("cwd", t_cwd)


# ---------------------------------------------------------------------------------------------- 85
def t_mac_hold_at_init(d):
    co = Coord()
    a = lc.Controller(label="h", checkpoint_dir=d, url=co.url); a._stop.set()
    co.jobs[a.job_id].update(desired="paused", reason="user")
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] >= 3:
            co.jobs[a.job_id].update(desired="running", reason=None)
    clock.sleep = fake_sleep
    b = lc.Controller(label="h", checkpoint_dir=d, url=co.url); b._stop.set()
    clock.sleep = real_sleep
    check("85: Mac: a relaunched helper attaching to a paused job holds in init until Resume (no step, no save)",
          n["i"] >= 3 and not b.checkpoints() and b.job_id == a.job_id, "polls %d ckpts %s" % (n["i"], b.checkpoints()))
    co.stop()
run("mac hold at init", t_mac_hold_at_init)


def t_cloud_first_read(d):
    r = Relay(); r.get_script = [500, 500, 500]; r.control = {"desired": "paused", "reason": "user"}
    slept = []
    def fake_sleep(s):
        slept.append(s)
        if len(slept) > 6:
            r.control = {"desired": "running"}
    clock.sleep = fake_sleep
    c = cloud(r, d); c._stop.set()
    gets = [x for x in r.reqs if x[0] == "GET"]
    check("85: cloud: a failed first control read is retried (then the user's pause found in it is held)",
          len(gets) >= 4 and any(it.get("state") == "paused" for it in r.posted()), "gets %d slept %s" % (len(gets), slept[:8]))
    r.stop()
    r = Relay(); r.get_script = [500] * 1000
    slept = []
    clock.sleep = lambda s: slept.append(s)
    c = cloud(r, os.path.join(d, "b")); c._stop.set()
    warned = [e for e in c._events if e.get("level") == "warn" and "control" in e.get("msg", "")]
    check("85: ...for up to 2 minutes, then it proceeds with a warning event",
          110 <= sum(slept) <= 130 and warned, "slept %.0f s, warned %s" % (sum(slept), bool(warned)))
    r.stop()
run("cloud first read", t_cloud_first_read)


def t_no_checkpoint_hold(d):
    r = Relay(); r.control = {"desired": "running", "expected_step": 500}
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 2:
            r.control = {"desired": "paused", "reason": "no checkpoint found; press Resume to start fresh", "expected_step": 500}
        if n["i"] == 4:
            r.control = {"desired": "running", "expected_step": 500}       # lag: not fresh_start yet
        if n["i"] == 6:
            r.control = {"desired": "running", "expected_step": 500, "fresh_start": True}
    clock.sleep = fake_sleep
    c = cloud(r, d); c._stop.set()
    ok = c.restore({"step": 0})
    first = r.posted("progress")[:1]
    check("85: restore() found nothing but expected_step > 0: reports resumed_from_step 0 and holds until fresh_start",
          ok is False and first and first[0].get("resumed_from_step") == 0 and n["i"] >= 6, "polls %d first %s" % (n["i"], first))
    r.stop()
    r = Relay(); r.control = {"desired": "running", "expected_step": 500}
    clock.sleep = lambda s: None
    c = cloud(r, os.path.join(d, "x")); c._stop.set()
    def cancel_soon(s):
        r.control = {"desired": "running", "expected_step": 500, "cancel": True}
    clock.sleep = cancel_soon
    try:
        c.restore({}); out = "returned"
    except SystemExit:
        out = "exited"
    check("85: a cancel while held for a missing checkpoint exits", out == "exited", out)
    r.stop()
    co = Coord(); co.extra = {"expected_step": 300}
    n = {"i": 0}
    def fresh_later(s):
        n["i"] += 1
        if n["i"] >= 3:
            co.extra = {"expected_step": 300, "fresh_start": True}
    clock.sleep = fresh_later
    m = lc.Controller(label="mh", checkpoint_dir=os.path.join(d, "m"), url=co.url); m._stop.set()
    ok = m.restore({})
    reps = [b for p, b in co.posts(lambda p: p.endswith("/progress"))]
    check("85: Mac: the same hold (resumed_from_step 0 reported, released by fresh_start)",
          ok is False and n["i"] >= 3 and reps and reps[0].get("resumed_from_step") == 0, "polls %d" % n["i"])
    co.extra = {}
    n["i"] = 0
    m2 = lc.Controller(label="mh2", checkpoint_dir=os.path.join(d, "m2"), url=co.url); m2._stop.set()
    m2.restore({})
    check("85: no expected_step in the control (older coordinator, or a new job): no hold", n["i"] == 0)
    co.stop()
run("no checkpoint hold", t_no_checkpoint_hold)


def t_fresh_job_never_held(d):
    co = Coord(); co.echo_step = True
    c = lc.Controller(label="fj", checkpoint_dir=d, url=co.url); c._stop.set()
    def no_sleep(s):
        raise AssertionError("held (slept %s)" % s)
    clock.sleep = no_sleep
    st = {"step": 0}
    c.restore(st)
    for _ in range(5):
        c.step(st); c._send()
    c.save(st); c._send(); c.step(st)
    paused = [b for p, b in co.posts() if (b or {}).get("state") == "paused"]
    check("85: a brand-new job (nothing to restore, expected_step 0) is never held later, when expected_step follows "
          "its own progress", c.step_n == 6 and not paused and co.jobs[c.job_id].get("step", 0) >= 5, "step %d paused %d" % (c.step_n, len(paused)))
    co.stop()
run("fresh job never held", t_fresh_job_never_held)


def t_owner_takeover_and_release(d):
    a = lc.Controller(label="o1", checkpoint_dir=d, offline=True); a._stop.set()
    st = {"step": 0}
    a.step(st); a.save(st)
    b = lc.Controller(label="o2", checkpoint_dir=d, offline=True, allow_foreign=True); b._stop.set()
    b.save({"step": 0})
    try:
        a.step(st); a.save(st); out = "saved"
    except RuntimeError as e:
        out = "refused" if "took over" in str(e) else repr(e)
    check("83: a run whose folder another live run took over (allow_foreign) refuses to save", out == "refused", out)
    d2 = os.path.join(d, "f")
    c = lc.Controller(label="o3", checkpoint_dir=d2, offline=True); c._stop.set()
    st = {"step": 0}
    c.step(st); c.finish(st)
    try:
        e = lc.Controller(label="o4", checkpoint_dir=d2, offline=True); e._stop.set(); out = "allowed"
    except RuntimeError:
        out = "refused"
    check("83: after finish() the folder is released: another run may use it at once", out == "allowed", out)
run("owner takeover and release", t_owner_takeover_and_release)


# ---------------------------------------------------------------------------------------------- 86
def t_no_path_fallback(d):
    r = Relay(); r.header_routes = False
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0}); c.log(loss=1.0); c._send(); c._send()
    olds = [p for m, p, i in r.reqs if not p.startswith("/api/job/")]
    check("86: a relay without the header routes: never falls back to token-in-path routes", not olds and r.reqs, "%s" % olds)
    r.stop()
run("no path fallback", t_no_path_fallback)


# ---------------------------------------------------------------------------------------------- 87
def t_spool(d):
    r = Relay(); r.met_room = 1
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    for i in range(1500):
        c.log(step=i, loss=float(i), acc=0.5, x=1.0)
    ctl = c._send()
    spool = c._spool.path      # per run since item 145 (.loadcap_spool-<run_id>.jsonl)
    sp_n = sum(1 for _ in open(spool)) if os.path.exists(spool) else 0
    stored = len(r.stored_metrics())
    check("87: relay 429 (buffer full): the report counts as delivered (control returned), the refused metrics go to "
          "<checkpoint_dir>/.loadcap_spool-<run_id>.jsonl, not the memory buffer", ctl is not None and stored > 0 and sp_n > 0
          and stored + sp_n == 4500 and not c.metrics_buf, "stored %d spooled %d buf %d" % (stored, sp_n, len(c.metrics_buf)))
    c.log(step=5000, loss=-1.0)
    r.met_room = None
    c._spool_next = 0
    c._send()
    got = r.stored_metrics()
    steps = [m["step"] for m in got if m["name"] == "loss"]
    rest = os.path.getsize(spool) if os.path.exists(spool) else 0
    check("87: when the relay has room again, the spool is sent oldest first, before newer metrics, then emptied",
          len(steps) == 1501 and steps == sorted(steps) and steps[-1] == 5000 and rest == 0, "loss n %d last %s spool %d" % (len(steps), steps[-1:], rest))
    r.stop()
run("spool", t_spool)


def t_spool_bounds(d):
    r = Relay(); r.met_room = 0
    lc.SPOOL_MAX = 200 * 1000
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    for k in range(6):
        for i in range(500):
            c.log(step=k * 500 + i, loss=1.0)
        c._spool_next = 0
        c._send()
    spool = c._spool.path      # per run since item 145 (.loadcap_spool-<run_id>.jsonl)
    size = os.path.getsize(spool)
    warned = [e for e in c._events + [it for it in r.posted("event")] if "spool" in e.get("msg", "") and e.get("level") == "warn"]
    lines = [json.loads(x) for x in open(spool)]
    check("87: the spool stays under its cap (oldest dropped) with a warning event",
          size <= lc.SPOOL_MAX and warned and lines[-1]["m"]["step"] == 2999, "size %d warned %d" % (size, len(warned)))
    # another run's spool lines are never sent
    with open(spool, "a") as f:
        f.write(json.dumps({"r": "someone-else", "m": {"run": "x", "step": 1, "name": "secret", "value": 1}}) + "\n")
    r.met_room = None; c._spool_next = 0
    c._send()
    check("87: spool lines of another run are never sent", not [m for m in r.stored_metrics() if m["name"] == "secret"])
    r.stop()
run("spool bounds", t_spool_bounds)


def t_spool_failed_request(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    c.log(step=1, loss=1.0)
    r.script = [500]
    c._send()
    spool = c._spool.path      # per run since item 145 (.loadcap_spool-<run_id>.jsonl)
    check("87: cloud metrics of a failed request go to the spool (no metrics.jsonl any more)",
          os.path.exists(spool) and not os.path.exists(os.path.join(d, "metrics.jsonl")))
    c._send()
    check("87: ...and are delivered by the next request", [m["step"] for m in r.stored_metrics()] == [1])
    r.stop()
run("spool failed request", t_spool_failed_request)


# ---------------------------------------------------------------------------------------------- 89
def t_control_before_metrics(d):
    co = Coord()
    c = lc.Controller(label="cb", checkpoint_dir=d, url=co.url); c._stop.set()
    c.restore({"step": 0})
    seen = {}
    co.on_metrics = lambda: seen.setdefault("desired", (c.control or {}).get("desired"))
    co.jobs[c.job_id].update(desired="paused", reason="user")
    c.log(loss=1.0)
    c._send()
    check("89: Mac: the control from the progress response is stored before metrics are posted", seen.get("desired") == "paused", "%s" % seen)
    co.stop()
run("control before metrics", t_control_before_metrics)


def t_paused_reregister(d):
    co = Coord()
    c = lc.Controller(label="pr", checkpoint_dir=d, url=co.url); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    co.jobs[c.job_id].update(desired="paused", reason="user")
    c.control = {"desired": "paused", "reason": "user"}
    polls = {"n": 0}
    def fake_sleep(s):
        polls["n"] += 1
        if polls["n"] == 2:
            co.jobs.clear(); co.register_fail = 3         # coordinator reset; the first registrations fail
        if polls["n"] > 40:
            raise KeyboardInterrupt("still paused (good)")
    clock.sleep = fake_sleep
    try:
        c._pause(st); why = "resumed"
    except KeyboardInterrupt:
        why = "stayed paused"
    j = co.jobs.get(c.job_id) if c.job_id else None
    check("89: a paused client whose re-registration failed keeps retrying from the paused loop; the replacement is paused",
          why == "stayed paused" and j is not None and j["desired"] == "paused", "%s job %s %s" % (why, c.job_id, j))
    co.stop()
run("paused reregister", t_paused_reregister)


def t_init_joins_old(d):
    co = Coord()
    os.environ["LOADCAP_POLL_SECONDS"] = "0.05"
    try:
        a = lc.init(label="ij", checkpoint_dir=d, url=co.url)
        t = a._thread
        b = lc.init(label="ij", checkpoint_dir=d, url=co.url)
        alive = t.is_alive()
        b._stop.set()
    finally:
        os.environ["LOADCAP_POLL_SECONDS"] = "1000"
    check("89: lc.init() stops and joins the superseded controller's poller", not alive and a._stop.is_set())
    co.stop()
run("init joins old", t_init_joins_old)


def t_colab_unassign(d):
    called = []
    g = types.ModuleType("google"); gc = types.ModuleType("google.colab"); rt = types.ModuleType("google.colab.runtime")
    rt.unassign = lambda: called.append(1)
    gc.runtime = rt; g.colab = gc
    sys.modules.update({"google": g, "google.colab": gc, "google.colab.runtime": rt})
    r = Relay()
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    r.control = {"desired": "running", "cancel": True}
    c._poll_control()
    try:
        c.step(st); out = "returned"
    except SystemExit:
        out = "exited"
    fin = [it for it in r.posted() if it.get("state") == "finished"]
    check("89: a cancelled Colab job reports finished, then calls google.colab.runtime.unassign()",
          out == "exited" and fin and called, "%s fin %d unassign %d" % (out, len(fin), len(called)))
    r.stop()
run("colab unassign", t_colab_unassign)


print("\n%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
