"""Items 112-121 (client side) for loadcap/client.py against local stub relay / coordinator
servers (no network, never :7777).     python test_client_items5.py <dir containing client.py>     (LOADCAP_NO_REQUESTS=1: urllib)
The stubs are those of test_client_items4.py, plus: the relay's events list with its cap (item 117: 429
{"error": "events buffer full", buffered, refused: [indices], control}) and a coordinator that is down (503)."""
import contextlib, hashlib, io, json, os, pickle, shutil, sys, tempfile, threading, time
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

def on_drive(path):
    """Item 144: a Colab runtime is released for keep-warm only with its checkpoint_dir inside a mounted
    Google Drive: tests of the release itself put the folder "on Drive" (lc.COLAB_DRIVE, lc._ismount)."""
    if hasattr(lc, "COLAB_DRIVE"):
        lc.COLAB_DRIVE = os.path.dirname(os.path.abspath(path))
        lc._ismount = lambda p: True



def run(name, fn):
    import signal as _sig
    def _hung(*a):
        raise TimeoutError("hung for 240 s (a hold that never ends?)")
    _sig.signal(_sig.SIGALRM, _hung)
    _sig.alarm(240)                       # a test that hangs fails instead of stopping the run
    d = tempfile.mkdtemp(prefix="loadcap-items5-")
    cwd = os.getcwd()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            fn(d)
    except BaseException as e:   # noqa
        check(name, False, "raised %r" % e)
    finally:
        _sig.alarm(0)
        clock.sleep = real_sleep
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


# ---------------------------------------------------------------------------------------------- 112
def t_explicit_job_id(d):
    co = Coord(); co.sessions.update({"s1": {"status": "active"}})
    a = lc.Controller(label="x", checkpoint_dir=d, url=co.url, session_id="s1"); a._stop.set()
    st = {"step": 0, "w": 1.0}
    a.restore(st); a.step(st); a.step(st); a.save(st)
    co.jobs["j_other"] = {"session_id": "s1", "private": False, "desired": "running", "state": "running", "reason": None}
    err = refused(lambda: lc.Controller(label="x", checkpoint_dir=d, url=co.url, session_id="s1", job_id="j_other")._stop.set())
    check("112: an explicit, different job_id does not adopt the job file's run: the owner check applies (live owner -> refused)",
          bool(err) and "in use by another run" in err, "%s" % err)
    age_owner(d)
    b = lc.Controller(label="x", checkpoint_dir=d, url=co.url, session_id="s1", job_id="j_other"); b._stop.set()
    ok = b.restore({})
    check("112: ...and with the owner stale, it gets a new run identity (not the stale owner's) and restores nothing",
          b.run_id != a.run_id and ok is False and b.step_n == 0, "run %s vs %s restored %s" % (b.run_id, a.run_id, ok))
    co.stop()
run("explicit job id", t_explicit_job_id)


def t_same_job_relaunch(d):
    co = Coord(); co.sessions.update({"s1": {"status": "active"}})
    a = lc.Controller(label="y", checkpoint_dir=d, url=co.url, session_id="s1"); a._stop.set()
    st = {"step": 0}
    a.restore(st); a.step(st); a.save(st)
    os.environ["LOADCAP_JOB_ID"] = a.job_id        # what the coordinator sets when it relaunches the job
    b = lc.Controller(label="y", checkpoint_dir=d, url=co.url, session_id="s1"); b._stop.set()
    check("112: the same job (LOADCAP_JOB_ID = the job file's job) adopts the run and resumes", b.run_id == a.run_id and b.restore({}) and b.step_n == 1)
    os.environ.pop("LOADCAP_JOB_ID", None)
    co.stop()
run("same job relaunch", t_same_job_relaunch)


def t_cloud_token_identity(d):
    r = Relay()
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st); a.step(st); a.save(st)
    jf = jobfile(d)
    check("112: a cloud job file records a fingerprint of the job token (never the token)",
          jf.get("token_id") and TOKEN not in json.dumps(jf) and TOKEN not in open(os.path.join(d, ".loadcap_owner.json")).read(), "%s" % jf)
    age_owner(d)
    other = "U" * 32
    b = lc.Controller(backend="colab", label="t", checkpoint_dir=d, relay_url=r.url, job_token=other); b._stop.set()
    check("112: another job token in the same folder does not adopt the run (new run id) and restores nothing",
          b.run_id != a.run_id and not b.restore({}), "run %s vs %s" % (b.run_id, a.run_id))
    r.stop()
run("cloud token identity", t_cloud_token_identity)


HOLDER = r'''
import sys, time, os
sys.path.insert(0, sys.argv[1]); import client as lc
c = lc.Controller(label="w", checkpoint_dir=sys.argv[2], offline=True); c._stop.set()
st = {"step": 0}
c.step(st); c.save(st)
print("READY", c.run_id, flush=True)
time.sleep(60)
'''


def t_two_writers(d):
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", HOLDER, sys.argv[1], d], stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, LOADCAP_POLL_SECONDS="1000"))
    try:
        line = p.stdout.readline().split()
        o = owner(d)
        check("112: the owner file carries pid, process start time and host",
              o.get("pid") == p.pid and o.get("started") and o.get("host"), "%s" % o)
        err = refused(lambda: lc.Controller(label="w", checkpoint_dir=d, offline=True)._stop.set())
        check("112: a second live process for the same run is refused", bool(err) and str(p.pid) in err, "%s" % err)
        try:
            c = lc.Controller(label="w", checkpoint_dir=d, offline=True, allow_foreign=True); c._stop.set(); ok = True
        except RuntimeError:
            ok = False
        check("112: ...unless allow_foreign", ok)
    finally:
        p.kill(); p.wait()
    p2 = subprocess.Popen([sys.executable, "-c", HOLDER, sys.argv[1], os.path.join(d, "z")], stdout=subprocess.PIPE, text=True,
                          env=dict(os.environ, LOADCAP_POLL_SECONDS="1000"))
    p2.stdout.readline()
    p2.kill()          # killed but not reaped yet (a zombie: its parent hasn't waited for it)
    import psutil as _psutil
    _t0 = time.monotonic()
    while time.monotonic() - _t0 < 5:
        try:
            if _psutil.Process(p2.pid).status() == _psutil.STATUS_ZOMBIE:
                break
        except _psutil.Error:
            break
        real_sleep(0.01)
    try:
        z = lc.Controller(label="w", checkpoint_dir=os.path.join(d, "z"), offline=True); z._stop.set(); zok = z.restore({})
    except RuntimeError as e:
        zok = "refused: %s" % e
    p2.wait()
    check("112: a killed owner that is not reaped yet (zombie) is not a live writer", zok is True, "%s" % zok)
    c = lc.Controller(label="w", checkpoint_dir=d, offline=True); c._stop.set()
    check("112: once that process is gone (kill -9), the relaunch takes the run over at once and resumes",
          c.run_id == line[1] and c.restore({}) and c.step_n == 1, "%s %s" % (c.run_id, line))
    o = owner(d); o["pid"] = 1; o["started"] = "not-the-real-start"; json.dump(o, open(os.path.join(d, ".loadcap_owner.json"), "w"))
    c2 = lc.Controller(label="w", checkpoint_dir=d, offline=True); c2._stop.set()
    check("112: a live pid with another start time (pid reused) is not the owner", c2.run_id == line[1])
    o = owner(d); o["host"] = "another-machine"; o["pid"] = 999999; o["updated_at"] = time.time()
    json.dump(o, open(os.path.join(d, ".loadcap_owner.json"), "w"))
    err = refused(lambda: lc.Controller(label="w", checkpoint_dir=d, offline=True)._stop.set())
    check("112: an owner of the same run on another machine that saved moments ago is refused", bool(err), "%s" % err)
    age_owner(d, 600)
    c3 = lc.Controller(label="w", checkpoint_dir=d, offline=True); c3._stop.set()
    check("112: ...and taken over once it has been silent for minutes", c3.run_id == line[1])
run("two writers", t_two_writers)


def t_exit_releases_owner(d):
    r = Relay(); r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
    clock.sleep = lambda s: None
    on_drive(d)
    try:
        c = cloud(r, d); c._stop.set(); out = "returned"
    except SystemExit:
        out = "exited"
    check("112: a clean exit (keep-warm release) marks the owner file released", out == "exited" and owner(d).get("released") is True,
          "%s %s" % (out, owner(d)))
    r.stop()
run("exit releases owner", t_exit_releases_owner)


# ---------------------------------------------------------------------------------------------- 113
def t_persisted_control_mac(d):
    co = Coord()
    a = lc.Controller(label="p", checkpoint_dir=d, url=co.url); a._stop.set()
    a.restore({"step": 0})
    co.jobs[a.job_id].update(desired="paused", reason="user"); co.extra = {"expected_step": 7}
    a._poll_control()
    pc = jobfile(d).get("control") or {}
    check("113: the job file keeps the last control received (desired, reason, fresh_start, expected_step, time)",
          pc.get("desired") == "paused" and pc.get("reason") == "user" and pc.get("expected_step") == 7 and "fresh_start" in pc
          and isinstance(pc.get("at"), (int, float)), "%s" % pc)
    co.down = True
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 60:
            co.down = False
            co.jobs[a.job_id].update(desired="running", reason=None)
    clock.sleep = fake_sleep
    b = lc.Controller(label="p", checkpoint_dir=d, url=co.url); b._stop.set()
    clock.sleep = real_sleep
    check("113: Mac: relaunched while the coordinator is down and the last control said paused -> held (retrying) until "
          "a newer control (Resume) arrives", n["i"] >= 60 and b.job_id == a.job_id and (b.control or {}).get("desired") == "running",
          "sleeps %d" % n["i"])
    co.stop()
run("persisted control mac", t_persisted_control_mac)


def t_persisted_running_mac(d):
    co = Coord()
    a = lc.Controller(label="pr", checkpoint_dir=d, url=co.url); a._stop.set()
    a.restore({"step": 0}); a._poll_control()
    co.down = True
    slept = []
    clock.sleep = lambda s: slept.append(s)
    b = lc.Controller(label="pr", checkpoint_dir=d, url=co.url); b._stop.set()
    clock.sleep = real_sleep
    check("113: Mac: an existing job whose last control said running retries the read for ~2 min, then trains (warning)",
          110 <= sum(slept) <= 130, "slept %.0f" % sum(slept))
    slept.clear()
    clock.sleep = lambda s: slept.append(s)
    c = lc.Controller(label="new", checkpoint_dir=os.path.join(d, "n"), url=co.url); c._stop.set()
    clock.sleep = real_sleep
    check("113: a brand-new job (no job file, no LOADCAP_JOB_ID) starts at once while the coordinator is down", sum(slept) == 0, "slept %s" % slept)
    os.environ["LOADCAP_OFFLINE"] = "1"
    try:
        clock.sleep = lambda s: (_ for _ in ()).throw(AssertionError("held"))
        o = lc.Controller(label="pr", checkpoint_dir=d, url=co.url); o._stop.set(); ok = True
    except AssertionError:
        ok = False
    finally:
        os.environ.pop("LOADCAP_OFFLINE", None); clock.sleep = real_sleep
    check("113: offline mode never waits or holds", ok)
    co.stop()
run("persisted running mac", t_persisted_running_mac)


def t_persisted_cloud(d):
    r = Relay()
    a = cloud(r, d)
    a._stop.set()
    r.control = {"desired": "paused", "reason": "user"}
    a._poll_control()
    check("113: cloud: the job file keeps the last control too", (jobfile(d).get("control") or {}).get("desired") == "paused")
    r.get_script = [500] * 10000; r.script = [500] * 10000
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 80:
            r.get_script, r.script = [], []
            r.control = {"desired": "running"}
    clock.sleep = fake_sleep
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("113: cloud: relaunched while the relay is unreachable and the last control said paused -> held past the 2 min "
          "retry, until the relay answers again (running)", n["i"] >= 80, "sleeps %d" % n["i"])
    r.stop()
run("persisted cloud", t_persisted_cloud)


def t_hold_pending(d):
    r = Relay()
    clock.sleep = lambda s: None
    a = cloud(r, d); a._stop.set()
    st = {"step": 0}
    a.restore(st); a.step(st); a.save(st)
    r.control = {"desired": "running", "pause_on_sleep": True, "mac_asleep": True}
    a._poll_control()
    try:
        n = {"i": 0}
        def stop_after(s):
            n["i"] += 1
            if n["i"] > 3:
                raise KeyboardInterrupt()
        clock.sleep = stop_after
        a.step(st)
    except KeyboardInterrupt:
        pass
    check("113: a hold in progress is kept in the job file (hold pending)", jobfile(d).get("hold") == "sleep", "%s" % jobfile(d).get("hold"))
    r.get_script = [500] * 10000; r.script = [500] * 10000
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 70:
            r.get_script, r.script = [], []
            r.control = {"desired": "running"}
    clock.sleep = fake_sleep
    b = cloud(r, d); b._stop.set()
    clock.sleep = real_sleep
    check("113: relaunched with a hold pending (desired running, Mac asleep) and the relay unreachable -> held until a control arrives",
          n["i"] >= 70, "sleeps %d" % n["i"])
    r.stop()
run("hold pending", t_hold_pending)


def t_restore_pending_no_ckpt(d):
    r = Relay(); r.control = {"desired": "running", "expected_step": 500}
    clock.sleep = lambda s: None
    a = cloud(r, d); a._stop.set()
    a._poll_control()
    for f in os.listdir(d):
        if f.startswith("ckpt-"):
            os.unlink(os.path.join(d, f))
    r.get_script = [500] * 10000; r.script = [500] * 10000
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 60:
            r.get_script, r.script = [], []
            r.control = {"desired": "running", "expected_step": 500, "fresh_start": True}
    clock.sleep = fake_sleep
    b = cloud(r, d); b._stop.set()
    ok = b.restore({"step": 0})
    clock.sleep = real_sleep
    check("113: restore() with the relay unreachable: nothing found and the persisted expected_step > 0 -> held until fresh_start",
          ok is False and n["i"] >= 60, "sleeps %d" % n["i"])
    r.stop()
    r = Relay(); r.get_script = [500] * 10000; r.script = [500] * 10000
    clock.sleep = lambda s: None
    c = cloud(r, os.path.join(d, "x")); c._stop.set()
    c.restore({"step": 0})
    check("113: ...without any control yet, the missing-checkpoint decision stays pending (not cleared)", c._no_ckpt is True)
    r.get_script, r.script = [], []
    r.control = {"desired": "running", "expected_step": 300}
    c._poll_control()
    check("113: ...and the first control that arrives decides it (expected_step 300 -> held)", c._should_pause() is True)
    clock.sleep = real_sleep
    r.stop()
run("restore pending no ckpt", t_restore_pending_no_ckpt)


def t_new_job_down_never_held(d):
    co = Coord(); co.echo_step = True; co.down = True
    c = lc.Controller(label="nd", checkpoint_dir=d, url=co.url); c._stop.set()
    def no_sleep(s):
        raise AssertionError("held (slept %s)" % s)
    clock.sleep = no_sleep
    st = {"step": 0}
    c.restore(st)
    for _ in range(4):
        c.step(st)
    co.down = False
    c._attach(None, False, quiet=True)
    c._send(); c.step(st); c._send()
    check("113: a brand-new Mac job started while the coordinator was down is not held later by its own progress "
          "(expected_step echoing its own step)", c.job_id and not c._should_pause() and c.step_n == 5, "job %s step %d" % (c.job_id, c.step_n))
    co.stop()
run("new job down never held", t_new_job_down_never_held)


# ---------------------------------------------------------------------------------------------- 114
def t_no_memory_drop(d):
    r = Relay()
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    for i in range(6000):
        c.log(step=i, loss=float(i))
    spool = c._spool.path      # per run since item 145
    sp = sum(1 for _ in open(spool)) if os.path.exists(spool) else 0
    check("114: cloud: 6000 metrics between two sends are all kept (memory buffer spilled to the disk spool, none dropped)",
          sp + len(c.metrics_buf) == 6000, "spool %d mem %d" % (sp, len(c.metrics_buf)))
    for _ in range(5):
        c._spool_next = 0; c._send()
    steps = sorted(m["step"] for m in r.stored_metrics())
    check("114: ...and all 6000 reach the relay", steps == list(range(6000)), "got %d" % len(steps))
    r.stop()
run("no memory drop", t_no_memory_drop)


def t_spool_loss_count(d):
    r = Relay(); r.met_room = 0
    lc.SPOOL_MAX = 20000
    c = cloud(r, d); c._stop.set()
    c.restore({"step": 0})
    for i in range(1000):
        c.log(step=i, loss=1.0)
    c._send()
    msgs = [e.get("msg", "") for e in c._events if e.get("level") == "warn" and "spool" in e.get("msg", "")]
    import re as _re
    nums = [int(x) for m in msgs for x in _re.findall(r"dropped the oldest (\d+) metrics", m)]
    left = sum(1 for _ in open(c._spool.path))
    check("114: a real loss (spool full) is an event with the number of metrics lost", nums and sum(nums) + left == 1000,
          "msgs %s left %d" % (msgs[:1], left))
    r.stop()
run("spool loss count", t_spool_loss_count)


# ---------------------------------------------------------------------------------------------- 115
def t_finish_flushes(d):
    r = Relay(); r.met_room = 0
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    for i in range(300):
        c.log(step=i, loss=1.0); c.step(st)
    c._send()
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 3:
            r.met_room = None
    clock.sleep = fake_sleep
    c.finish(st)
    clock.sleep = real_sleep
    order = [("m" if it.get("kind") == "metrics" else it.get("state")) for it in r.stored]
    fin = order.index("finished") if "finished" in order else -1
    steps = sorted(m["step"] for m in r.stored_metrics())
    check("115: finish() first delivers the metrics backlog and the spool (retrying), then sends finished",
          steps == list(range(300)) and fin >= 0 and "m" not in order[fin + 1:], "metrics %d finished at %d of %d" % (len(steps), fin, len(order)))
    r.stop()
    r = Relay(); r.met_room = 0
    d2 = os.path.join(d, "b")
    c = cloud(r, d2); c._stop.set()
    c.restore(st)
    for i in range(50):
        c.log(step=i, loss=1.0)
    slept = []
    # item 146 made the 2 min deadline monotonic (wall time, requests included): a fake clock that the patched
    # sleep advances, so the test still runs in no real time
    at = [time.monotonic()]
    clock.monotonic = lambda: at[0]
    def fake_sleep(s):
        slept.append(s); at[0] += s
    clock.sleep = fake_sleep
    try:
        c.finish(st)
    finally:
        clock.sleep, clock.monotonic = real_sleep, time.monotonic
    ev = [it for it in r.stored if it.get("kind") == "event" and "not delivered" in it.get("msg", "")]
    check("115: relay full for 2 min: finish() gives up after ~2 min, reports 'N metrics not delivered' and leaves the spool",
          110 <= sum(slept) <= 130 and ev and "50 metrics not delivered" in ev[0]["msg"] and os.path.exists(c._spool.path)
          and any(it.get("state") == "finished" for it in r.stored), "slept %.0f ev %s" % (sum(slept), ev[:1]))
    r.stop()
run("finish flushes", t_finish_flushes)


def t_stop_after_epoch_flushes(d):
    r = Relay(); r.met_room = 0
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    for i in range(20):
        c.log(step=i, loss=1.0)
    c._send()
    r.control = {"desired": "running", "stop_after_epoch": True}
    c._poll_control()
    n = {"i": 0}
    def fake_sleep(s):
        n["i"] += 1
        if n["i"] == 2:
            r.met_room = None
    clock.sleep = fake_sleep
    try:
        c.epoch_end(st)
    except SystemExit:
        pass
    clock.sleep = real_sleep
    check("115: stop-after-epoch also delivers pending metrics before 'finished'", len(r.stored_metrics()) == 20, "%d" % len(r.stored_metrics()))
    r.stop()
run("stop after epoch flushes", t_stop_after_epoch_flushes)


# ---------------------------------------------------------------------------------------------- 117 (client)
def t_events_full(d):
    r = Relay(); r.evt_room = 0
    c = cloud(r, d); c._stop.set()
    st = {"step": 0}
    c._event("ev-1", level="warn"); c._event("ev-2")
    c.log(step=1, loss=1.0)
    ctl = c._send()
    epath = c._events_path()      # per run since item 145
    on_disk = [json.loads(x) for x in open(epath)] if os.path.exists(epath) else []
    check("117: relay 429 'events buffer full': refused events are kept (memory + <checkpoint_dir>/.loadcap_events.jsonl), "
          "metrics are not re-sent as if refused", ctl is not None and [e["msg"] for e in c._events] == ["ev-1", "ev-2"]
          and len(on_disk) == 2 and len(r.stored_metrics()) == 1 and not [e for e in c._events if "full" in e["msg"]],
          "events %s disk %d metrics %d" % (c._events, len(on_disk), len(r.stored_metrics())))
    c2 = cloud(r, d); c2._stop.set()
    check("117: ...and survive a restart (loaded from the events spool)", [e["msg"] for e in c2._events] == ["ev-1", "ev-2"], "%s" % c2._events)
    r.evt_room = None
    c2._send()
    sent = [it["msg"] for it in r.stored if it.get("kind") == "event"]
    check("117: once there is room they are delivered once, and the events spool is removed", sent == ["ev-1", "ev-2"] and not os.path.exists(epath), "%s" % sent)
    r.evt_room = 0
    slept = []
    clock.sleep = lambda s: slept.append(s)
    res = c2._deliver(lambda: c2._send(state="finished", extra={"end_reason": "done"}))
    clock.sleep = real_sleep
    check("117: a refused terminal state item is not taken as delivered (_deliver retries it)", res is None and len(slept) == 2, "%s %s" % (res, slept))
    r.stop()
run("events full", t_events_full)


def t_metrics_refused_exact(d):
    r = Relay(); r.met_room = 1
    c = cloud(r, d); c._stop.set()
    c._event("e1")
    for i in range(3000):
        c.log(step=i, loss=1.0, acc=1.0, b=2.0)
    c._send()
    sp = c._spool.count(c.run_id) + len(c.metrics_buf)       # undelivered (lines past the delivered offset)
    check("117: with `refused` indices, exactly the refused metrics are kept (no duplicates, none lost)",
          sp + len(r.stored_metrics()) == 9000 and [it["msg"] for it in r.stored if it.get("kind") == "event"] == ["e1"],
          "spool %d stored %d" % (sp, len(r.stored_metrics())))
    r.stop()
run("metrics refused exact", t_metrics_refused_exact)


# ---------------------------------------------------------------------------------------------- 119
def t_kaggle_never_released(d):
    for env, backend in ((True, "colab"), (False, "kaggle")):
        r = Relay(); r.control = {"desired": "running", "keep_warm_minutes": None}
        if env:
            os.environ["KAGGLE_KERNEL_RUN_TYPE"] = "Interactive"
        c = cloud(r, os.path.join(d, backend), backend=backend); c._stop.set()
        st = {"step": 0}
        c.restore(st); c.step(st)
        r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
        c._poll_control()
        n = {"i": 0}
        def fake_sleep(s):
            n["i"] += 1
            if n["i"] == 50:
                r.control = {"desired": "running", "keep_warm_minutes": None}
        clock.sleep = fake_sleep
        try:
            c.step(st); out = "resumed"
        except SystemExit:
            out = "released"
        clock.sleep = real_sleep
        rel = [it for it in r.posted() if it.get("released")]
        check("119: Kaggle (%s): a paused job is never released for keep-warm (keep_warm 0 or null): it waits for Resume"
              % ("env KAGGLE_KERNEL_RUN_TYPE" if env else "backend='kaggle'"), out == "resumed" and not rel and n["i"] >= 50, out)
        os.environ.pop("KAGGLE_KERNEL_RUN_TYPE", None)
        r.stop()
    r = Relay(); r.control = {"desired": "running"}
    on_drive(os.path.join(d, "colab2"))
    c = cloud(r, os.path.join(d, "colab2")); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    r.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
    c._poll_control()
    clock.sleep = lambda s: None
    try:
        c.step(st); out = "resumed"
    except SystemExit:
        out = "released"
    check("119: Colab is unchanged: keep_warm 0 releases at once (checkpoint on a mounted Drive, item 144)", out == "released")
    r.stop()
run("kaggle never released", t_kaggle_never_released)


# ---------------------------------------------------------------------------------------------- 121
def t_throttle_steps(d):
    co = Coord()
    c = lc.Controller(label="th", checkpoint_dir=d, url=co.url); c._stop.set()
    st = {"step": 0}
    c.restore(st); c.step(st)
    co.extra = {"throttle": 3}
    c._poll_control()
    co.extra = {}
    c._poll_control()                   # throttling ended before the step finished: the step was still slowed
    c._last_hook = time.monotonic() - 400
    c.step(st)
    warned = [b for p, b in co.posts(lambda p: p == "/events") if "one step took" in (b or {}).get("msg", "")]
    # item 142 changed half of this: a throttled step still counts, at its raw duration, for the save
    # estimate (the 15 min bound must hold while slowed); it is only left out of the long-step warning
    check("121/142: a step measured while the control said throttle > 0 is not warned about, but counts (raw) for the early-save estimate",
          not warned and max(c._units or [0]) >= 400, "units %s warned %d" % (list(c._units), len(warned)))
    c._last_hook = time.monotonic() - 400
    c.step(st)
    warned = [b for p, b in co.posts(lambda p: p == "/events") if "one step took" in (b or {}).get("msg", "")]
    check("121: an unthrottled long step is still warned about and counted", warned and max(c._units) >= 400, "units %s" % list(c._units))
    co.stop()
run("throttle steps", t_throttle_steps)


print("\n%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
