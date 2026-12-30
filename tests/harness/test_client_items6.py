"""Items 141-147 and min_restore_step (client side) for loadcap/client.py against local stub relay /
coordinator servers (no network, never :7777).   python test_client_items6.py <dir containing client.py>   (LOADCAP_NO_REQUESTS=1:
urllib). The stubs are those of test_client_items5.py, plus: a relay that has lost the job's control doc (`lost`: its
JSON 404 "unknown job" for every request) and a hook run before a POST is answered (`on_post(items)`: may sleep, or
return a status to answer instead)."""
import contextlib, hashlib, io, json, os, pickle, shutil, sys, tempfile, threading, time, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, sys.argv[1]); import client as lc  # noqa
import client_time  # noqa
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
        self.evt_room = None        # how many more events/state items fit (None = no limit), item 117
        self.refused_idx = True     # answer `refused` (item 117 relay); False: an older relay (buffered only)
        self.stored = []            # items accepted, in order
        self.lost = False           # the relay lost the job's control doc: JSON 404 "unknown job" for everything
        self.on_post = None         # called with the items before a POST is answered; a returned int is the status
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
                if tok != TOKEN or relay.lost:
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
                if tok != TOKEN or relay.lost:
                    return _reply(self, 404, {"error": "unknown job"})
                hooked = relay.on_post(items) if relay.on_post else None
                st = relay.script.pop(0) if relay.script else (hooked if isinstance(hooked, int) else 200)
                if st != 200:
                    return _reply(self, st, {"error": "x"})
                ctl = dict(relay.control, mac_last_seen=time.time())
                n, full, efull, refused = 0, False, False, []
                for i, it in enumerate(items[:20]):
                    cls = "m" if it.get("kind") == "metrics" else "e" if it.get("kind") == "event" or any(
                        k in it for k in ("state", "resumed_from_step", "released", "exited", "end_reason")) else "p"
                    if cls == "m":
                        if full or (relay.met_room is not None and relay.met_room <= 0):
                            full = True; refused.append(i)
                            continue
                        if relay.met_room is not None:
                            relay.met_room -= 1
                    if cls == "e":
                        if efull or (relay.evt_room is not None and relay.evt_room <= 0):
                            efull = True; refused.append(i)
                            continue
                        if relay.evt_room is not None:
                            relay.evt_room -= 1
                    relay.stored.append(it); n += 1
                if full or efull:
                    body = {"error": "events buffer full" if efull else "metrics buffer full", "buffered": n, "control": ctl}
                    if relay.refused_idx:
                        body["refused"] = refused
                    return _reply(self, 429, body)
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
        self.pause_fail = 0             # how many POST /jobs/{id}/pause answer 500 first
        self.on_metrics = None
        self.down = False               # every request answers 503 (the coordinator can't be reached)
        coord = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _body(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                return json.loads(raw) if raw else None

            def do_GET(self):
                coord.bodies.append(("GET", self.path, None))
                if coord.down:
                    return _reply(self, 503, {"error": "down"})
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
                if coord.down:
                    return _reply(self, 503, {"error": "down"})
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
                        if coord.pause_fail > 0:
                            coord.pause_fail -= 1
                            return _reply(self, 500, {"error": "busy"})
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
clock = client_time.of(lc)       # (the client's own sleep: a test replaces clock.sleep)
_consts = {k: getattr(lc, k, None) for k in ("KAGGLE_WORKING", "KAGGLE_INPUT", "SPOOL_MAX", "COLAB_DRIVE", "_ismount")}
real_mono = time.monotonic


def run(name, fn):
    import signal as _sig
    def _hung(*a):
        raise TimeoutError("hung for 240 s (a hold that never ends?)")
    _sig.signal(_sig.SIGALRM, _hung)
    _sig.alarm(240)                       # a test that hangs fails instead of stopping the run
    d = tempfile.mkdtemp(prefix="loadcap-items6-")
    cwd = os.getcwd()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            fn(d)
    except BaseException as e:   # noqa
        check(name, False, "raised %r" % e)
    finally:
        _sig.alarm(0)
        clock.sleep = real_sleep
        clock.monotonic = real_mono
        sys.modules.pop("IPython", None)
        os.chdir(cwd)
        for k, v in _consts.items():
            if v is not None:
                setattr(lc, k, v)
        os.environ.pop("KAGGLE_KERNEL_RUN_TYPE", None)
        os.environ.pop("LOADCAP_JOB_ID", None)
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


def jobfile(d):
    try:
        return json.load(open(os.path.join(d, "loadcap_job.json")))
    except Exception:
        return {}


def owner(d):
    try:
        return json.load(open(os.path.join(d, ".loadcap_owner.json")))
    except Exception:
        return {}


def age_owner(d, secs=3600):
    of = os.path.join(d, ".loadcap_owner.json")
    o = json.load(open(of)); o["updated_at"] = time.time() - secs; json.dump(o, open(of, "w"))


def refused(fn):
    try:
        fn()
        return False
    except RuntimeError as e:
        return str(e)

class Clock(object):
    """A fake monotonic clock: time.sleep advances it (nothing really waits), `advance` stands for time spent
    elsewhere (a slow network call)."""
    def __init__(self):
        self.t = real_mono()

    def mono(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def advance(self, s):
        self.t += s


def use_clock():
    clk = Clock()
    clock.monotonic, clock.sleep = clk.mono, clk.sleep
    return clk


def set_jobfile(d, **kw):
    jf = jobfile(d)
    for k, v in kw.items():
        if k == "control_at":
            jf["control"]["at"] = v
        else:
            jf[k] = v
    json.dump(jf, open(os.path.join(d, "loadcap_job.json"), "w"))


def counter_sleep(n, at, fn):
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == at:
            fn()
    return fake_sleep


def spool_files(d):
    out = {}
    for f in sorted(os.listdir(d)):
        if f.startswith(".loadcap_spool") or f.startswith(".loadcap_events"):
            out[f] = open(os.path.join(d, f), "rb").read()
    return out


# ---------------------------------------------------------------------------------------------- 141
def t_relay_lost_doc(d):
    r = Relay()
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st); a.step(st); a.save(st)
    r.control = {"desired": "paused", "reason": "user"}
    a._poll_control()
    r.lost = True
    n = {"i": 0}
    def back():
        r.lost = False; r.control = {"desired": "running"}
    clock.sleep = counter_sleep(n, 60, back)
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("141: cloud: the relay answers 'unknown job' (JSON 404) for an existing job whose kept control says paused -> "
          "'unknown', not 'no hold': held until the relay has a control again", n["i"] >= 60 and (b.control or {}).get("desired") == "running",
          "sleeps %d" % n["i"])
    r.lost = True
    set_jobfile(d, control_at=time.time() - 700)
    n = {"i": 0}
    clock.sleep = counter_sleep(n, 60, back)
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("141: ...also when the kept control says running but is older than 10 min (needs an authoritative read)",
          n["i"] >= 60, "sleeps %d" % n["i"])
    r.stop()
run("relay lost doc", t_relay_lost_doc)


def t_stale_running(d):
    r = Relay()
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st); a.step(st); a.save(st); a._poll_control()
    def down():
        r.get_script = [500] * 10000; r.script = [500] * 10000
    def back():
        r.get_script, r.script = [], []
    set_jobfile(d, control_at=time.time() - 700)
    down(); n = {"i": 0}
    clock.sleep = counter_sleep(n, 60, back)
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("141: cloud: kept control 'running' but 11 min old, relay unreachable -> held past the 2 min retry until the "
          "relay answers", n["i"] >= 60 and b._authoritative, "sleeps %d" % n["i"])
    set_jobfile(d, control_at=time.time() - 60, paused_seen=time.time() - 5)
    down(); n = {"i": 0}
    clock.sleep = counter_sleep(n, 60, back)
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("141: cloud: kept control 'running' but older than the last time the job was seen paused -> held until the "
          "relay answers", n["i"] >= 60, "sleeps %d" % n["i"])
    set_jobfile(d, control_at=time.time() - 60, paused_seen=None)
    down(); slept = []
    clock.sleep = lambda s: slept.append(s)
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("141: ...a recent kept 'running' (1 min old, no pause since) still trains after ~2 min of retries (with backoff)",
          110 <= sum(slept) <= 130 and not b._should_pause() and len(slept) < 24, "slept %s" % slept)
    back()
    slept = []
    clock.sleep = lambda s: slept.append(s)
    c = cloud(r, os.path.join(d, "new")); c._stop.set()
    r.lost = True
    c2 = cloud(r, os.path.join(d, "new2")); c2._stop.set()
    clock.sleep = real_sleep
    check("141: a brand-new job is exempt (no job file: starts at once, also on a relay 404)", not slept and not c._should_pause()
          and not c2._should_pause(), "slept %s" % slept)
    r.stop()
run("stale running", t_stale_running)


def t_mac_replacement_hold(d):
    co = Coord()
    a = lc.Controller(label="rp", checkpoint_dir=d, url=co.url); a._stop.set()
    a.restore({"step": 0})
    co.jobs[a.job_id].update(desired="paused", reason="user")
    a._poll_control()
    co.jobs.clear()                    # the coordinator's database was reset
    n = {"i": 0}
    def resume():
        for j in co.jobs.values():
            j.update(desired="running", reason=None)
    clock.sleep = counter_sleep(n, 20, resume)
    b = lc.Controller(label="rp", checkpoint_dir=d, url=co.url); b._stop.set()
    clock.sleep = real_sleep
    pauses = [p for p, _ in co.posts(lambda p: p.endswith("/pause"))]
    check("141: Mac: a replacement registration after a reset carries the known hold (registered, paused at once) and "
          "holds until Resume", b.job_id and b.job_id != a.job_id and pauses[:1] == ["/jobs/%s/pause" % b.job_id] and n["i"] >= 20,
          "job %s pauses %s sleeps %d" % (b.job_id, pauses, n["i"]))
    co.stop()
run("mac replacement hold", t_mac_replacement_hold)


def t_mac_replacement_pause_fails(d):
    co = Coord()
    a = lc.Controller(label="rf", checkpoint_dir=d, url=co.url); a._stop.set()
    a.restore({"step": 0})
    co.jobs[a.job_id].update(desired="paused", reason="user")
    a._poll_control()
    co.jobs.clear(); co.pause_fail = 3          # reset, and the first /pause calls on the replacement fail
    n = {"i": 0}
    seen = {}
    def resume():
        seen["desired"] = [j["desired"] for j in co.jobs.values()]
        for j in co.jobs.values():
            j.update(desired="running", reason=None)
    clock.sleep = counter_sleep(n, 20, resume)
    b = lc.Controller(label="rf", checkpoint_dir=d, url=co.url); b._stop.set()
    clock.sleep = real_sleep
    pauses = [p for p, _ in co.posts(lambda p: p.endswith("/pause"))]
    check("141: Mac: the replacement's /pause fails -> the process holds by itself and retries it until it lands; then "
          "it holds until Resume", len(pauses) >= 4 and seen.get("desired") == ["paused"] and n["i"] >= 20 and b._carry_hold is None,
          "pauses %d desired then %s sleeps %d" % (len(pauses), seen.get("desired"), n["i"]))
    co.stop()
run("mac replacement pause fails", t_mac_replacement_pause_fails)


# ---------------------------------------------------------------------------------------------- 142
def t_throttled_bound(d):
    clk = use_clock()
    c = lc.Controller(label="tb", checkpoint_dir=d, offline=True); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    c.control = {"desired": "running", "throttle": 1}
    c.step(st)                          # the first step after restore() is not timed
    worst, saves = 0.0, []
    orig = c.save
    def save(state, best=False):
        saves.append(c.step_n); return orig(state, best)
    c.save = save
    for _ in range(8):
        clk.advance(330)
        c.step(st)
        worst = max(worst, c.since_ckpt + 330)
    check("142: steady 330 s steps while throttled (interval 720 s): a save comes before the next step could put more "
          "than 15 min at risk", worst <= 900 and saves, "worst %.0f s, saves at %s" % (worst, saves))
    check("142: ...and the throttled steps are still not warned about", not c._warned_long)
run("throttled bound", t_throttled_bound)


# ---------------------------------------------------------------------------------------------- 143 / min_restore_step
def t_min_restore_floor(d):
    r = Relay()
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st)
    for _ in range(50):
        a.step(st)
    a.save(st)
    r.control = {"desired": "running", "expected_step": 400, "min_restore_step": 300}
    n = {"i": 0}
    def accept():
        r.control = {"desired": "running", "expected_step": 400, "min_restore_step": None, "accept_older": True}
    clock.sleep = counter_sleep(n, 30, accept)
    b = cloud(r, d); b._stop.set()
    st2 = {"step": 0}
    ok = b.restore(st2)
    clock.sleep = real_sleep
    rep = [it for it in r.posted() if "resumed_from_step" in it]
    check("143: restored step 50 below min_restore_step 300 -> held before the first step, resumed_from_step reported, "
          "until Resume (accept_older, floor null)", ok and b.step_n == 50 and n["i"] >= 30 and rep and rep[-1]["resumed_from_step"] == 50,
          "ok %s step %d sleeps %d rep %s" % (ok, b.step_n, n["i"], rep[-1:]))
    check("143: ...the hold is not reported as a 'paused' state (the coordinator's own check holds the job)",
          not [it for it in r.posted() if it.get("state") == "paused"])
    # the floor drops (L: refreshed at most every 10 min, it follows the rate estimate): a fresh control whose
    # min_restore_step is no longer above the restored step releases the hold, without accept_older / fresh_start
    for label, ctl in (("drops to 40", {"desired": "running", "expected_step": 400, "min_restore_step": 40}),
                       ("becomes null", {"desired": "running", "expected_step": 400, "min_restore_step": None})):
        r.control = {"desired": "running", "expected_step": 400, "min_restore_step": 300}
        n = {"i": 0}
        def drop(ctl=ctl):
            r.control = dict(ctl)
        clock.sleep = counter_sleep(n, 15, drop)
        g = cloud(r, d); g._stop.set()
        okg = g.restore({"step": 0})
        clock.sleep = real_sleep
        check("143: the hold clears when a fresh control's min_restore_step %s (no accept_older / fresh_start)" % label,
              okg and g.step_n == 50 and 15 <= n["i"] <= 17 and not g._should_pause(), "sleeps %d" % n["i"])
    def no_sleep(s):
        raise AssertionError("held")
    r.control = {"desired": "running", "min_restore_step": 40}
    c = cloud(r, d); c._stop.set()
    st3 = {"step": 0}
    clock.sleep = no_sleep
    c.restore(st3); c.step(st3)
    r.control = {"desired": "running", "min_restore_step": 100000}
    c._poll_control(); c.step(st3)
    clock.sleep = real_sleep
    check("143: at or above the floor it trains; a floor that rises later (with progress) never holds a running job",
          c.step_n == 52 and not c._should_pause(), "step %d" % c.step_n)
    r.control = {"desired": "running", "expected_step": 400, "min_restore_step": 300}
    set_jobfile(d, control_at=time.time() - 61)
    e = cloud(r, d); e._stop.set(); e._poll_control()
    check("143: the job file keeps the control's min_restore_step (a change of it alone: at most once a minute, like "
          "expected_step)", (jobfile(d).get("control") or {}).get("min_restore_step") == 300,
          "%s" % jobfile(d).get("control"))
    r.get_script = [500] * 10000; r.script = [500] * 10000
    n = {"i": 0}
    def back():
        r.get_script, r.script = [], []
        accept()
    clock.sleep = counter_sleep(n, 60, back)
    f = cloud(r, d); f._stop.set()
    f.restore({"step": 0})
    clock.sleep = real_sleep
    check("143: control unreadable: the kept control's min_restore_step holds the restore too (until a control says otherwise)",
          f.step_n == 50 and n["i"] >= 60, "step %d sleeps %d" % (f.step_n, n["i"]))
    r.stop()
run("min restore floor", t_min_restore_floor)


# ---------------------------------------------------------------------------------------------- 144
def _pause_and_wait(r, c, st, resume_at=20):
    r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
    c._poll_control()
    n = {"i": 0}
    def resume():
        r.control = {"desired": "running"}
    clock.sleep = counter_sleep(n, resume_at, resume)
    try:
        c.step(st); out = "resumed"
    except SystemExit:
        out = "released"
    clock.sleep = real_sleep
    return out


def t_colab_drive(d):
    r = Relay(); r.control = {"desired": "running"}
    c = cloud(r, os.path.join(d, "local")); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    out = _pause_and_wait(r, c, st)
    ev = [it for it in r.stored if it.get("kind") == "event" and "checkpoint is not on Google Drive; not releasing the runtime" in it.get("msg", "")]
    check("144: Colab: keep-warm over, checkpoint dir not on a mounted Google Drive -> not released (stays paused, one event)",
          out == "resumed" and len(ev) == 1 and not [it for it in r.posted() if it.get("released")], "%s ev %d" % (out, len(ev)))
    drive = os.path.join(d, "drive")
    os.makedirs(drive)
    lc.COLAB_DRIVE = drive
    lc._ismount = lambda p: os.path.realpath(p) == os.path.realpath(drive)
    c2 = cloud(r, os.path.join(drive, "MyDrive", "ck")); c2._stop.set()
    st = {"step": 0}
    c2.restore(st); c2.step(st)
    r.control = {"desired": "running"}
    out = _pause_and_wait(r, c2, st)
    check("144: ...on the mounted Drive, with the saved checkpoint read back (size, sha256 = sidecar) -> released",
          out == "released" and [it for it in r.posted() if it.get("released")], out)
    r.control = {"desired": "running"}
    c3 = cloud(r, os.path.join(drive, "MyDrive", "ck3")); c3._stop.set()
    st = {"step": 0}
    c3.restore(st); c3.step(st)
    orig = c3.save
    def bad_save(state, best=False):
        p = orig(state, best)
        with open(p, "ab") as f:
            f.write(b"x")               # the file on Drive is not what was written
        return p
    c3.save = bad_save
    r.control = {"desired": "running"}
    n0 = len([it for it in r.posted() if it.get("released")])
    out = _pause_and_wait(r, c3, st)
    ev = [it for it in r.stored if it.get("kind") == "event" and "not releasing the runtime" in it.get("msg", "") and "read back" in it.get("msg", "")]
    check("144: ...but a checkpoint that does not read back (size / sha256 differ from its sidecar) -> not released",
          out == "resumed" and len([it for it in r.posted() if it.get("released")]) == n0 and ev, "%s ev %d" % (out, len(ev)))
    os.makedirs(os.path.join(d, "elsewhere"))
    r.control = {"desired": "running"}
    c4 = cloud(r, os.path.join(d, "elsewhere")); c4._stop.set()
    st = {"step": 0}
    c4.restore(st); c4.step(st)
    r.control = {"desired": "running"}
    out = _pause_and_wait(r, c4, st)
    check("144: ...Drive mounted but the checkpoint dir outside it -> not released", out == "resumed", out)
    r.stop()
run("colab drive", t_colab_drive)


# ---------------------------------------------------------------------------------------------- 145
def t_per_run_spool(d):
    global TOKEN
    r = Relay(); r.met_room = 0; r.evt_room = 0
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st)
    for i in range(30):
        a.log(step=i, loss=1.0)
    a._event("a-event")
    a._send()                           # refused: metrics spooled, the event kept on disk
    a._touch_owner(every=0, released=True)   # run A is over (its leftovers stay)
    before = spool_files(d)
    check("145: run A's undelivered metrics and events are in per-run files (.loadcap_spool-<run_id>.jsonl)",
          any(f == ".loadcap_spool-%s.jsonl" % a.run_id for f in before) and any(f.startswith(".loadcap_events-%s" % a.run_id) for f in before),
          "%s" % sorted(before))
    old_tok, TOKEN = TOKEN, "U" * 32
    try:
        r.met_room, r.evt_room = 0, None
        b = lc.Controller(backend="colab", label="t", checkpoint_dir=d, relay_url=r.url, job_token=TOKEN); b._stop.set()
        sb = {"step": 0}
        b.restore(sb)
        for i in range(10):
            b.log(step=100 + i, loss=2.0)
        b._event("b-event")
        b._send()
        r.met_room = None
        b._spool_next = 0; b._send(); b._spool_next = 0; b._send()
        b._touch_owner(every=0, released=True)
    finally:
        TOKEN = old_tok
    after = {k: v for k, v in spool_files(d).items() if k in before}
    check("145: another job's run in the same folder never reads, advances or deletes run A's spool or events file",
          after == before, "changed: %s" % sorted(k for k in before if before.get(k) != after.get(k)))
    check("145: ...while its own metrics were delivered", sum(1 for m in r.stored_metrics() if m["step"] >= 100) == 10)
    set_jobfile(d, label="t", token_id=a.token_id, run_id="cccccccccccc", job_id=None, session_id=None)
    c = cloud(r, d); c._stop.set()
    for _ in range(4):
        c._spool_next = 0; c._send()
    steps = sorted(m["step"] for m in r.stored_metrics() if m["step"] < 100)
    check("145: a later run of the same job (run %s) delivers run A's leftover spool, which is then removed" % c.run_id,
          c.run_id != a.run_id and steps == list(range(30)) and not os.path.exists(os.path.join(d, ".loadcap_spool-%s.jsonl" % a.run_id)),
          "delivered %d" % len(steps))
    r.met_room = 0
    for i in range(5):
        c.log(step=200 + i, loss=1.0)
    c._send()                            # run c leaves a spool too
    set_jobfile(d, label="t", token_id=a.token_id, run_id="dddddddddddd", job_id=None, session_id=None)
    c._touch_owner(every=0, released=True)
    before = spool_files(d)
    f = cloud(r, d, allow_foreign=True); f._stop.set()
    check("145: a run started with allow_foreign (the folder may be shared with a live run) takes no other run's spool",
          not f._old_spools and spool_files(d) == before, "%s" % [o.path for o in f._old_spools])
    r.stop()
run("per-run spool", t_per_run_spool)


def t_legacy_spool(d):
    r = Relay()
    a = cloud(r, d); a._stop.set()
    own = [{"r": a.run_id, "m": {"run": "t", "step": i, "name": "loss", "value": 1.0}} for i in range(5)]
    other = [{"r": "ffffffffffff", "m": {"run": "o", "step": 50 + i, "name": "loss", "value": 1.0}} for i in range(3)]
    legacy = os.path.join(d, ".loadcap_spool.jsonl")
    with open(legacy, "w") as f:
        for x in own:
            f.write(json.dumps(x) + "\n")
    b = cloud(r, d); b._stop.set()
    b._spool_next = 0; b._send()
    check("145: a legacy shared spool holding only this run's lines is taken over and delivered",
          sorted(m["step"] for m in r.stored_metrics()) == list(range(5)) and not os.path.exists(legacy), "%d" % len(r.stored_metrics()))
    with open(legacy, "w") as f:
        for x in own + other:
            f.write(json.dumps(x) + "\n")
    raw = open(legacy, "rb").read()
    c = cloud(r, d); c._stop.set()
    c._spool_next = 0; c._send()
    check("145: a legacy shared spool that also holds another run's lines is left untouched", open(legacy, "rb").read() == raw)
    r.stop()
run("legacy spool", t_legacy_spool)


# ---------------------------------------------------------------------------------------------- 146
def t_event_pages(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    for i in range(26):
        c._event("ev-%d" % i)
    c.log(step=1, loss=1.0)
    c._send()
    got = [it["msg"] for it in r.stored if it.get("kind") == "event"]
    sizes = [len(items) for m, p, items in r.reqs if m == "POST"]
    check("146: 26 waiting events + the progress item go in pages of at most 20 items; all delivered once, in order",
          got == ["ev-%d" % i for i in range(26)] and max(sizes) <= 20 and not c._events and len(r.stored_metrics()) == 1,
          "delivered %d sizes %s left %d" % (len(got), sizes, len(c._events)))
    r2 = Relay()
    c2 = cloud(r2, os.path.join(d, "b")); c2._stop.set()
    for i in range(45):
        c2._event("e-%d" % i)
    r2.script = [200, 500]
    c2._send()
    left = [e["msg"] for e in c2._events]
    check("146: a later page that fails keeps exactly its events and the rest (by index), not the pages already delivered",
          left == ["e-%d" % i for i in range(19, 45)], "left %s..%s (%d)" % (left[:1], left[-1:], len(left)))
    c2._send()
    got = [it["msg"] for it in r2.stored if it.get("kind") == "event"]
    check("146: ...and they are delivered next time: each event once", got == ["e-%d" % i for i in range(45)], "%d" % len(got))
    r3 = Relay(); r3.refused_idx = False
    c3 = cloud(r3, os.path.join(d, "c")); c3._stop.set()
    for i in range(5):
        c3._event("o-%d" % i)
    r3.evt_room = 3
    c3._send()
    check("146: an older relay (only `buffered`): a short count keeps the last items sent, events included",
          [e["msg"] for e in c3._events] == ["o-3", "o-4"] and [it["msg"] for it in r3.stored if it.get("kind") == "event"]
          == ["o-0", "o-1", "o-2"], "%s" % c3._events)
    r.stop(); r2.stop(); r3.stop()
run("event pages", t_event_pages)


def t_finish_inflight(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    for i in range(10):
        c.log(step=i, loss=1.0)
    entered, saved, calls = threading.Event(), threading.Event(), {"n": 0}
    orig_save = c._save_no_stop
    def mark_save(state):
        try:
            return orig_save(state)
        finally:
            saved.set()
    c._save_no_stop = mark_save
    def on_post(items):
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set(); saved.wait(5); real_sleep(0.5); return 500     # the poller's batch: slow, then it fails
        return None
    r.on_post = on_post
    t = threading.Thread(target=c._send); t.start()
    entered.wait(5)
    c.finish(st)
    t.join()
    order = [("m" if it.get("kind") == "metrics" else it.get("state")) for it in r.stored]
    fin = order.index("finished") if "finished" in order else -1
    steps = sorted(m["step"] for m in r.stored_metrics())
    check("146: finish() waits for an in-flight batch of the poller (it failed and was spooled), delivers it, then 'finished'",
          steps == list(range(10)) and fin >= 0 and "m" not in order[fin + 1:], "metrics %d order %s" % (len(steps), order))
    r.stop()
    r = Relay(); r.met_room = 0
    clk = use_clock()
    r.on_post = lambda items: clk.advance(10)      # every request takes 10 s
    c = cloud(r, os.path.join(d, "b")); c._stop.set()
    c.restore(st)
    for i in range(50):
        c.log(step=i, loss=1.0)
    t0 = clk.t
    c.finish(st)
    took = clk.t - t0
    check("146: finish()'s 2 min flush deadline is monotonic and counts the time spent in requests, not only the sleeps",
          110 <= took <= 150 and any(it.get("state") == "finished" for it in r.stored), "took %.0f s" % took)
    r.stop()
run("finish in flight", t_finish_inflight)


# ---------------------------------------------------------------------------------------------- 147
class _Kernel(object):
    kernel = object()


def t_notebook_exit(d):
    co = Coord()
    ipy = types.ModuleType("IPython")
    ipy.get_ipython = lambda: _Kernel()
    for nb in (True, False):
        if nb:
            sys.modules["IPython"] = ipy
        else:
            sys.modules.pop("IPython", None)
        dd = os.path.join(d, "nb" if nb else "script")
        c = lc.Controller(label="nb", checkpoint_dir=dd, url=co.url); c._stop.set()
        st = {"step": 0}
        c.restore(st); c.step(st)
        co.jobs[c.job_id].update(desired="paused", reason="guard"); co.extra = {"exit_after_save": True}
        c._poll_control()
        try:
            c.step(st)
        except SystemExit:
            pass
        co.extra = {}
        bodies = [b for p, b in co.posts(lambda p: p == "/jobs/%s/state" % c.job_id) if (b or {}).get("exited")]
        if nb:
            check("147: in a notebook (IPython kernel), a guard exit reports exited together with process_alive: true",
                  bodies and bodies[-1].get("process_alive") is True, "%s" % bodies[-1:])
        else:
            check("147: ...a plain script does not", bodies and "process_alive" not in bodies[-1], "%s" % bodies[-1:])
    co.stop()
    sys.modules["IPython"] = ipy
    r = Relay(); r.control = {"desired": "running"}
    drive = os.path.join(d, "drive"); os.makedirs(drive)
    lc.COLAB_DRIVE = drive
    lc._ismount = lambda p: os.path.realpath(p) == os.path.realpath(drive)
    c = cloud(r, os.path.join(drive, "ck")); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    out = _pause_and_wait(r, c, st)
    rel = [it for it in r.posted() if it.get("released")]
    check("147: ...and a keep-warm exit in a notebook too (released, exited, process_alive)",
          out == "released" and rel and rel[-1].get("exited") is True and rel[-1].get("process_alive") is True, "%s" % rel[-1:])
    r.stop()
run("notebook exit", t_notebook_exit)


print("\n%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
