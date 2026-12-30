"""Item 24 and 39 checks for loadcap/client.py against a local stub relay and stub coordinator (no network).
    python test_client_items.py <dir containing client.py>"""
import fcntl, json, os, shutil, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, sys.argv[1]); import client as lc  # noqa
import client_time  # noqa
lc._rq = None   # exercise the urllib fallback
for k in ("LOADCAP_CKPT_SECONDS", "LOADCAP_CKPT_MIN", "LOADCAP_URL", "LOADCAP_RELAY_URL", "LOADCAP_JOB_TOKEN"): os.environ.pop(k, None)
os.environ["LOADCAP_POLL_SECONDS"] = "1000"
results = []
def check(name, cond, detail=""):
    results.append(bool(cond)); print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)

class Relay(object):
    """Stub of /api/progress/{token}: strict JSON, <=20 items kept, items > 64 KB dropped (like the real one)."""
    def __init__(self):
        self.reqs, self.metrics, self.dropped, self.bad_json = [], [], 0, 0
        self.script = []           # list of (status, control) to answer in order; then default
        self.default = (200, {"desired": "running"})
        self.max_items = 20        # items kept per request (the real relay: 20)
        self.report_buffered = True  # an older relay answered without `buffered`
        self.get_control = None      # GET control: None = 404 (unknown job), else this doc (like the real relay)
        relay = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if relay.get_control is None:
                    return self._send(404, {"error": "unknown job"})
                self._send(200, relay.get_control)
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                def bad(c): raise ValueError(c)
                try:
                    body = json.loads(raw, parse_constant=bad)
                except ValueError:
                    relay.bad_json += 1; return self._send(400, {"error": "bad json"})
                items = body.get("items") if isinstance(body.get("items"), list) else [body]
                relay.reqs.append(items)
                status, ctl = relay.script.pop(0) if relay.script else relay.default
                kept = 0
                if status == 200:
                    for it in items[:relay.max_items]:
                        if len(json.dumps(dict(it, received_at=time.time()), separators=(",", ":"))) > 64 * 1024:
                            relay.dropped += 1; continue
                        kept += 1
                        if it.get("kind") == "metrics": relay.metrics += it["metrics"]
                    relay.dropped += max(0, len(items) - relay.max_items)
                out = {"ok": status == 200, "control": ctl}
                if status == 200 and relay.report_buffered:
                    out["buffered"] = kept
                self._send(status, out if status in (200, 410) else {"error": "x"})
            def _send(self, code, obj):
                b = json.dumps(obj).encode(); self.send_response(code)
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
                self.end_headers(); self.wfile.write(b)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

class Coord(object):
    """Stub of the local coordinator: /jobs, /jobs/{id}/state|progress|control, /metrics, /sessions.
    reset() forgets every job and session, like a coordinator restarted on a new database."""
    def __init__(self):
        self.bodies, self.jobs, self.sessions, self.n = [], set(), {}, 0
        coord = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _body(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                return json.loads(raw) if raw else None
            def do_GET(self):
                coord.bodies.append(("GET", self.path, None))
                if self.path == "/sessions":
                    return self._send(200, [{"id": k, "status": v} for k, v in coord.sessions.items()])
                parts = self.path.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "control":
                    return self._send(200, {"desired": "running"}) if parts[1] in coord.jobs else self._send(404, {"error": "unknown job"})
                self._send(404, {"error": "no route"})
            def do_POST(self):
                b = self._body(); coord.bodies.append(("POST", self.path, b))
                parts = self.path.strip("/").split("/")
                if self.path == "/jobs":
                    sid = b.get("session_id")
                    if sid and sid not in coord.sessions:
                        return self._send(404, {"error": "unknown session"})
                    coord.n += 1; jid = "j_new%d" % coord.n; coord.jobs.add(jid)
                    return self._send(200, {"job_id": jid, "state": "running"})
                if self.path == "/metrics":
                    return self._send(200, {"ok": True})
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] in ("state", "progress"):
                    if parts[1] not in coord.jobs:
                        return self._send(404, {"error": "unknown job %s" % parts[1]})
                    return self._send(200, {"desired": "running", "state": "running"})
                self._send(404, {"error": "no route"})
            def _send(self, code, obj):
                b = json.dumps(obj).encode(); self.send_response(code)
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
                self.end_headers(); self.wfile.write(b)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
    def reset(self):
        self.jobs.clear(); self.sessions.clear()
    def posts(self, pred=lambda p: True):
        return [(p, b) for m, p, b in self.bodies if m == "POST" and pred(p)]

def cloud_ctl(relay, d):
    return lc.Controller(label="t", backend="colab", checkpoint_dir=d, relay_url=relay.url, job_token="T" * 32)

real_sleep = time.sleep
clock = client_time.of(lc)       # (the client's own sleep: a test replaces clock.sleep)
def run(name, fn):
    d = tempfile.mkdtemp(prefix="loadcap-items-")
    try:
        fn(d)
    except BaseException as e:   # noqa
        check(name, False, "raised %r" % e)
    finally:
        clock.sleep = real_sleep
        shutil.rmtree(d, ignore_errors=True)

def t_interval(d):
    c = lc.Controller(label="i", checkpoint_dir=d, offline=True)
    a = c.interval; c._stop.set()
    c = lc.Controller(label="i", checkpoint_dir=d, offline=True, interval_min=30); b = c.interval; c._stop.set()
    os.environ["LOADCAP_CKPT_MIN"] = "60"; c = lc.Controller(label="i", checkpoint_dir=d, offline=True); e = c.interval; c._stop.set()
    del os.environ["LOADCAP_CKPT_MIN"]
    check("checkpoint interval: default 12 min, capped at 15 min (arg and LOADCAP_CKPT_MIN)", (a, b, e) == (720, 900, 900), (a, b, e))
run("interval", t_interval)

def t_ckpt_names(d):
    for n in ("ckpt-3.pt", "ckpt-10.pt", "ckpt-final.pt", "ckpt-3 copy.pt", "ckpt-.pt"): open(os.path.join(d, n), "wb").close()
    c = lc.Controller(label="n", checkpoint_dir=d, offline=True); c._stop.set()
    got = [os.path.basename(p) for p in c.checkpoints()]
    check("checkpoints() ignores files whose name doesn't parse", got == ["ckpt-3.pt", "ckpt-10.pt"], got)
run("ckpt names", t_ckpt_names)

def t_best_fsync(d):
    c = lc.Controller(label="b", checkpoint_dir=d, offline=True); c._stop.set()
    synced, real = [], os.fsync
    def rec(fd):
        try:
            if os.path.isdir("/proc/self/fd"): synced.append(os.readlink("/proc/self/fd/%d" % fd))     # Linux
            else: synced.append(fcntl.fcntl(fd, 50, b"\0" * 1024).split(b"\0")[0].decode())        # F_GETPATH (macOS)
        except Exception: synced.append("?")
        return real(fd)
    os.fsync = rec
    try: c.save({"step": 0, "x": 1}, best=True)
    finally: os.fsync = real
    check("best.pt copy is fsynced before it replaces best.pt", any(".best-" in p for p in synced), [os.path.basename(p) for p in synced])
run("best fsync", t_best_fsync)

def t_pause_on_sleep(d):
    c = lc.Controller(label="s", checkpoint_dir=d, offline=True); c._stop.set()
    c.cloud = True
    c.control = {"desired": "running", "pause_on_sleep": True, "mac_asleep": False, "mac_last_seen": time.time() - 200}
    a = c._should_pause()
    c.control["mac_last_seen"] = time.time() - 30
    b = c._should_pause()
    check("cloud + pause_on_sleep: pauses when the Mac is unseen for 3 min (not when seen recently)", a and not b, (a, b))
run("pause_on_sleep", t_pause_on_sleep)

def t_nan_and_chunks(d):
    r = Relay(); c = cloud_ctl(r, d); c._stop.set()
    for i in range(3000):
        c.log(step=i, **{"metric_with_a_fairly_long_name_%02d" % (i % 7): 0.5})
    c.log(step=3000, loss=float("nan")); c.log(step=3001, loss=float("inf"))
    ctl = c._send()
    nan_vals = [m["value"] for m in r.metrics if m["name"] == "loss"]
    check("NaN/inf metrics are sent to the relay as null (strict JSON accepted)", r.bad_json == 0 and nan_vals == [None, None],
          "bad_json=%d loss=%r" % (r.bad_json, nan_vals))
    check("relay metric batches split below 60 KB: all 3002 metrics kept, none dropped",
          len(r.metrics) == 3002 and r.dropped == 0 and ctl is not None,
          "kept %d dropped %d requests %d sizes %s" % (len(r.metrics), r.dropped, len(r.reqs),
                                                       [max(len(json.dumps(i)) for i in q) for q in r.reqs]))
    r.srv.shutdown()
run("nan/chunks", t_nan_and_chunks)

def t_many_chunks(d):
    r = Relay(); c = cloud_ctl(r, d); c._stop.set(); c.metrics_buf = []
    with c.lock:
        c.metrics_buf = [{"run": "r" * 300, "step": i, "name": "n" * 300, "value": 1.0, "source": "agent"} for i in range(5000)]
    c._send()
    check("more than 19 chunks: spread over several requests of <= 20 items, nothing dropped",
          len(r.metrics) == 5000 and r.dropped == 0 and all(len(q) <= 20 for q in r.reqs),
          "kept %d dropped %d requests %d" % (len(r.metrics), r.dropped, len(r.reqs)))
    r.srv.shutdown()
run("many chunks", t_many_chunks)

def t_terminal_retry(d):
    r = Relay(); c = cloud_ctl(r, d); c._stop.set()
    clock.sleep = lambda s: None
    r.script = [(500, None), (500, None)]
    c.finish({"step": 1})
    fin = [q for q in r.reqs if any(i.get("state") == "finished" for i in q)]
    check("terminal 'finished' report retried after failures (3 tries)", len(fin) == 3, "%d finished attempts" % len(fin))
    r.srv.shutdown()
run("terminal retry", t_terminal_retry)

def t_offline_no_retry(d):
    c = lc.Controller(label="o", checkpoint_dir=d, offline=True); c._stop.set()
    waits = []; clock.sleep = waits.append          # counted, not timed: a busy machine can take a while to write the files
    c.finish({"step": 1})
    check("offline finish() does not wait on retries", not waits, "waits: %s" % waits)
run("offline", t_offline_no_retry)

def t_resume_before_release(d):
    r = Relay(); c = cloud_ctl(r, d); c._stop.set()
    clock.sleep = lambda s: None
    c.control = {"desired": "paused", "reason": "user", "keep_warm_minutes": 0}
    r.script = [(200, {"desired": "paused", "reason": "user", "keep_warm_minutes": 0})]
    r.default = (200, {"desired": "running", "keep_warm_minutes": 0})
    try:
        c._pause({"step": 1})
        ok, why = c.paused_since is None, "resumed"
    except SystemExit:
        ok, why = False, "released the runtime and exited although a resume had arrived"
    check("a received Resume wins over the keep-warm release", ok, why)
    r.srv.shutdown()
run("resume before release", t_resume_before_release)

def t_410(d):
    r = Relay(); r.default = (410, {"desired": "running", "state": "finished", "finished": True})
    r.get_control = {"desired": "running", "state": "finished", "finished": True}   # what the relay's GET says then
    clock.sleep = lambda s: None
    st = {"step": 0, "batch": 0, "epoch": 0}
    try:
        c = cloud_ctl(r, d); c._stop.set()
        for _ in range(3): c.step(st)
        ok, why = False, "kept training after the relay said the job is finished (410)"
    except SystemExit:
        ok, why = not os.path.exists(os.path.join(d, "ckpt-3.pt")), "exited before training"
    check("relay says the job is finished (control doc at init): exits instead of training unseen", ok, why)
    r.srv.shutdown()
    r = Relay(); r.default = (410, {"desired": "running", "state": "finished", "finished": True})   # no GET answer
    d2 = os.path.join(d, "b")
    c = cloud_ctl(r, d2); c._stop.set()
    try:
        c.restore(st)                     # its first progress report gets the 410
        for _ in range(3): c.step(st)
        ok, why = False, "kept training after the relay said the job is finished (410)"
    except SystemExit:
        # (item 85: restore() honours the finished/cancel it learns from its first report and exits before any
        # step; a job that already trained saves first)
        ok, why = bool(c.checkpoints()) or st["step"] == 0, "saved and exited" if c.checkpoints() else "exited in restore(), before any step"
    check("relay 410 (job finished): exits instead of training unseen (saving what it trained)", ok, why)
    r.srv.shutdown()
run("410", t_410)

# ---------------------------------------------------------------------------- item 39
def t_self_pid(d):
    co = Coord(); co.sessions["s_1"] = "active"
    c = lc.Controller(label="p", checkpoint_dir=d, url=co.url, session_id="s_1"); c._stop.set()
    c.log(loss=1.0); c._send(); c._report("paused", reason="user"); c._report("running")
    c2 = lc.Controller(label="p", checkpoint_dir=d, url=co.url); c2._stop.set()      # reattach by job file: POST state
    with_pid = [(p, b) for p, b in co.posts() if isinstance(b, dict) and "pid" in b]
    paths = sorted(set(p.split("/")[-1] for p, b in with_pid))
    good = with_pid and all(b.get("self_pid") is True and b["pid"] == os.getpid() for p, b in with_pid)
    check("39: every report carrying a pid also sends self_pid: true with client.py's own pid", good and paths == ["jobs", "progress", "state"],
          "%d bodies with pid, paths %s, missing self_pid on %s" % (len(with_pid), paths, sorted(set(p for p, b in with_pid if b.get("self_pid") is not True))))
    co.srv.shutdown()
run("self_pid", t_self_pid)

def t_relay_https(d):
    bad, good = [], []
    real_http = lc._http
    def no_net(method, url, *a, **k):     # a refused URL must never be contacted (and this test never goes online)
        if not url.startswith(("http://127.0.0.1:", "http://localhost:")):
            raise RuntimeError("network call to a non-local URL attempted")
        return real_http(method, url, *a, **k)
    lc._http = no_net
    for u in ("http://example.com", "http://127.0.0.1.evil.com", "http://localhost@evil.com", "http://localhost.evil.com:80",
              "ftp://127.0.0.1", "http://10.0.0.1:3000", "//example.com", "example.com"):
        try:
            lc.Controller(label="h", backend="colab", checkpoint_dir=d, relay_url=u, job_token="T" * 32)._stop.set()
            bad.append(u)
        except ValueError:
            pass
        except Exception as e:      # noqa  (e.g. tried to connect: not refused up front)
            bad.append("%s (%s)" % (u, type(e).__name__))
    os.environ["LOADCAP_RELAY_URL"] = "http://example.com"
    try:
        lc.Controller(label="h", backend="kaggle", checkpoint_dir=d, job_token="T" * 32)._stop.set(); bad.append("env LOADCAP_RELAY_URL")
    except ValueError:
        pass
    finally:
        del os.environ["LOADCAP_RELAY_URL"]
    r = Relay()
    # (one folder each: this stub relay answers GET control with "unknown job", and an existing job (a job file in its
    # folder) holds on that until the relay has a control for it, item 141)
    for i, u in enumerate((r.url, r.url.replace("127.0.0.1", "localhost"))):
        try:
            lc.Controller(label="h", backend="colab", checkpoint_dir=os.path.join(d, str(i)), relay_url=u, job_token="T" * 32)._stop.set(); good.append(u)
        except Exception as e:    # noqa
            bad.append("refused test URL %s (%r)" % (u, e))
    ok_https = all(getattr(lc, "_relay_url_ok", lambda u: False)(u) for u in ("https://relay.example.com", "https://x.example/"))
    lc._http = real_http
    check("39: a non-https relay URL is refused (only http://127.0.0.1 / localhost allowed)", not bad and len(good) == 2 and ok_https,
          "accepted %s; https ok %s" % (bad, ok_https))
    r.srv.shutdown()
run("relay https", t_relay_https)

def t_oversize_metric(d):
    import io, contextlib
    r = Relay(); c = cloud_ctl(r, d); c._stop.set()
    c.log(step=1, loss=0.5)
    with c.lock:
        c.metrics_buf.append({"run": "R" * 70000, "step": 2, "name": "huge", "value": 1.0, "source": "agent"})
    c.log(step=3, loss=0.25)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        ctl = c._send()
    names = [m["name"] for m in r.metrics]
    check("39: a single metric over the relay's 64 KB item limit is dropped with a warning; the others are delivered",
          names == ["loss", "loss"] and r.dropped == 0 and "huge" in err.getvalue() and ctl is not None and not c.metrics_buf,
          "delivered %s, relay dropped %d, warning %r" % (names, r.dropped, err.getvalue().strip()[:120]))
    r.srv.shutdown()
run("oversize metric", t_oversize_metric)

def t_buffered(d):
    r = Relay(); c = cloud_ctl(r, d); c._stop.set()
    r.max_items = 5          # this relay keeps only 5 items per request
    with c.lock:
        c.metrics_buf = [{"run": "r" * 300, "step": i, "name": "n" * 300, "value": 1.0, "source": "agent"} for i in range(2000)]
    for _ in range(30):
        c._send()
        if not c.metrics_buf and not c._spool.pending():     # (J6: what the relay didn't take waits in the spool)
            break
    steps = sorted(m["step"] for m in r.metrics)
    check("39: metrics the relay didn't accept (buffered < sent) are kept and delivered later, each exactly once",
          steps == list(range(2000)) and not c.metrics_buf and not c._spool.pending(),
          "delivered %d (unique %d), still buffered %d, requests %d" % (len(steps), len(set(steps)), len(c.metrics_buf), len(r.reqs)))
    r.srv.shutdown()
    r = Relay(); r.report_buffered = False; c = cloud_ctl(r, os.path.join(d, "old")); c._stop.set()   # a new job (item 141)
    c.log(step=1, loss=1.0); c._send()
    check("39: a relay answer without `buffered` (older relay) counts as all accepted", len(r.metrics) == 1 and not c.metrics_buf,
          "delivered %d buffered %d" % (len(r.metrics), len(c.metrics_buf)))
    r.srv.shutdown()
run("buffered", t_buffered)

def t_attachment_lost(d):
    import io, contextlib
    co = Coord(); co.sessions["s_1"] = "active"
    c = lc.Controller(label="a", checkpoint_dir=d, url=co.url, session_id="s_1", tab_id="t_1"); c._stop.set()
    first = c.job_id
    co.reset()                                      # coordinator restarted on a new database
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        c.log(loss=1.0); c._send(); c._send()
    regs = co.posts(lambda p: p == "/jobs")
    sess_checked = any(m == "GET" and p == "/sessions" for m, p, b in co.bodies)
    jf = json.load(open(os.path.join(d, "loadcap_job.json")))
    check("39: progress 404 = attachment lost: validates the session, re-registers (without the unknown session), job file updated",
          first and c.job_id not in (None, first) and len(regs) == 2 and sess_checked and regs[-1][1].get("session_id") is None
          and jf["job_id"] == c.job_id and c.job_id in co.jobs,
          "job %s -> %s, registrations %d, session checked %s, last session %r" % (first, c.job_id, len(regs), sess_checked,
                                                                                   regs[-1][1].get("session_id") if regs else None))
    second = c.job_id
    co.reset()
    with contextlib.redirect_stderr(io.StringIO()):
        c._send(); c._send()
    check("39: re-registration happens once only (a second loss does not register again)",
          len(co.posts(lambda p: p == "/jobs")) == 2 and c.job_id == second, "registrations %d" % len(co.posts(lambda p: p == "/jobs")))
    co.srv.shutdown()
run("attachment lost", t_attachment_lost)

def t_attachment_lost_race(d):
    import io, contextlib
    co = Coord(); co.sessions["s_1"] = "active"
    c = lc.Controller(label="r", checkpoint_dir=d, url=co.url, session_id="s_1"); c._stop.set()
    co.jobs.clear()
    real_http, gate, done = lc._http, threading.Event(), threading.Event()
    def slow(method, url, *a, **k):        # the replacement registration is slow: the poller wakes up meanwhile
        if method == "POST" and url.endswith("/jobs") and not gate.is_set():
            gate.set(); done.wait(5)
        return real_http(method, url, *a, **k)
    lc._http = slow
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            t = threading.Thread(target=c._send); t.start()
            gate.wait(5)
            t2 = threading.Thread(target=lambda: c._reported_state is None and c.job_id is None
                                  and c._attach(c._reg[0], c._reg[1], quiet=True))
            t2.start()
            t2.join(0.3)          # (time enough for a second registration, if it did not wait for the first)
            done.set()
            t.join(5); t2.join(5)
    finally:
        lc._http = real_http
    n = len(co.posts(lambda p: p == "/jobs"))
    check("39: the poller and the attachment-loss recovery never both register a replacement", n == 2 and c.job_id in co.jobs,
          "registrations %d" % n)
    co.srv.shutdown()
run("attachment lost race", t_attachment_lost_race)

def t_attachment_lost_valid_session(d):
    import io, contextlib
    co = Coord(); co.sessions["s_1"] = "active"
    c = lc.Controller(label="v", checkpoint_dir=d, url=co.url, session_id="s_1"); c._stop.set()
    co.jobs.clear()                                 # only the job is gone; the session is still active
    with contextlib.redirect_stderr(io.StringIO()):
        c._send()
    regs = co.posts(lambda p: p == "/jobs")
    check("39: attachment lost with a still-active session: re-registered in that session",
          len(regs) == 2 and regs[-1][1].get("session_id") == "s_1" and c.job_id in co.jobs, "registrations %d" % len(regs))
    c._stop.set()
    co.reset(); co.sessions["s_2"] = "ended"
    # (its own folder: item 83 refuses a second live run in the first one's checkpoint_dir)
    c = lc.Controller(label="e", checkpoint_dir=os.path.join(d, "e"), url=co.url, session_id="s_2"); c._stop.set()   # first registration: session given
    co.jobs.clear()
    with contextlib.redirect_stderr(io.StringIO()):
        c._send()
    regs = co.posts(lambda p: p == "/jobs")
    check("39: attachment lost with an ended session: re-registered without it",
          regs and regs[-1][1].get("session_id") is None and c.job_id in co.jobs, "last session %r" % (regs[-1][1].get("session_id") if regs else None))
    co.srv.shutdown()
run("attachment lost, session states", t_attachment_lost_valid_session)

def t_jobfile_stale_session(d):
    import io, contextlib
    co = Coord()
    json.dump({"job_id": "j_old", "label": "f", "session_id": "s_gone", "backend": "mac"}, open(os.path.join(d, "loadcap_job.json"), "w"))
    with contextlib.redirect_stderr(io.StringIO()):
        c = lc.Controller(label="f", checkpoint_dir=d, url=co.url); c._stop.set()
    check("39: relaunch with a job file naming an unknown job and session: registers a replacement without the stale session",
          c.job_id in co.jobs and c.session_id is None, "job %r session %r" % (c.job_id, c.session_id))
    co.srv.shutdown()
run("job file stale session", t_jobfile_stale_session)

print("\n%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
