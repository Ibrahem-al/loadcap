"""Offline harness for tests/e2e_cloud.py: stubs the coordinator API, Popen and Upstash at the HTTP layer
(requests.post), so e2e_cloud's own kv_cmd error handling and its atomic restore run against a fake Redis.
Nothing touches the network or relay/.env.local (kv() is replaced by fixed fake values).
EVAL: no Lua interpreter here; only e2e_cloud's RESTORE_LUA and PUBLISH_CAS_LUA are accepted (exact text) and
they run as hand-written Python ports of those scripts."""
import contextlib, hashlib, importlib.util, io, os, subprocess, sys
TOKEN = "TESTTOKEN_abcdefghijklmnopqrstuvwxyz0123"
SID = "s_e2etest0001"
CTL_KEY = "ctl:" + hashlib.sha256(TOKEN.encode()).hexdigest()


class _Resp(object):
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        if self._b is None:
            raise ValueError("no json")
        return self._b


def run(publish, prior, prior_rev=None, kv_error=None, preview_status=200, meddle=False, meddle_before=False,
        no_token=False):
    """kv_error: (op, key or None, how[, nth]) -> that Upstash call answers an error (how: 'reply' = HTTP 200
    with {error}, 'http' = HTTP 500). preview_status: what GET /publish/preview answers. meddle: someone
    publishes a newer snapshot just before the cleanup restore. meddle_before: someone publishes between the
    test's backup and its own write. no_token: the relay never gets a control doc."""
    os.environ["LOADCAP_URL"] = "http://127.0.0.1:7999"
    if publish: os.environ["LOADCAP_E2E_PUBLISH"] = "1"
    else: os.environ.pop("LOADCAP_E2E_PUBLISH", None)
    spec = importlib.util.spec_from_file_location("e2e_cloud_under_test", os.path.expanduser("~/.loadcap/tests/e2e_cloud.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    store = {} if prior is None else {"snapshot": prior}
    if prior_rev is not None: store["snapshot_rev"] = prior_rev
    store["ctl:x"] = "other"; log = []; popens = []; apis = []

    def evalscript(script, keys, argv):
        if script == getattr(m, "PUBLISH_CAS_LUA", None) and len(keys) == 2:     # port of PUBLISH_CAS_LUA
            s_, r_ = store.get(keys[0]), store.get(keys[1])
            if (argv[1] == "1") != (s_ is not None) or (s_ is not None and s_ != argv[2]):
                return 0
            if (argv[3] == "1") != (r_ is not None) or (r_ is not None and r_ != argv[4]):
                return 0
            store[keys[0]] = argv[0]
            return 1
        if script != getattr(m, "RESTORE_LUA", None) or len(keys) != 2:
            raise AssertionError("unknown script")
        if store.get(keys[0]) != argv[0]:
            return 0
        if argv[1] == "1": store[keys[0]] = argv[2]
        else: store.pop(keys[0], None)
        if argv[3] == "1": store[keys[1]] = argv[4]
        else: store.pop(keys[1], None)
        return 1

    def post(url, json=None, headers=None, timeout=None):
        assert url == "https://kv.stub" and headers == {"Authorization": "Bearer stubtok"}, url
        a = json; op = a[0]; key = a[1] if op != "EVAL" else a[3]
        log.append((op, key))
        nth = sum(1 for x in log if x == (op, key))
        if kv_error and kv_error[0] == op and kv_error[1] in (None, key) and (len(kv_error) < 4 or kv_error[3] == nth):
            return _Resp(500, {"error": "ERR boom"}) if kv_error[2] == "http" else _Resp(200, {"error": "ERR boom"})
        if op == "GET": return _Resp(200, {"result": store.get(key)})
        if op == "SET": store[key] = a[2]; return _Resp(200, {"result": "OK"})
        if op == "DEL": return _Resp(200, {"result": 1 if store.pop(key, None) is not None else 0})
        if op == "EVAL":
            nk = int(a[2]); return _Resp(200, {"result": evalscript(a[1], a[3:3 + nk], a[3 + nk:])})
        raise AssertionError(op)

    def api(meth, path, b=None):
        apis.append((meth, path))
        if path == "/settings": return {"public_site_url": "", "keep_warm_minutes": 20} if meth == "GET" else {}
        if path == "/sessions": return {"session_id": SID}
        if path == "/jobs": return {"job_id": "j1", "job_token": TOKEN}
        if path.startswith("/jobs/j1/"): return {}
        if path == "/jobs/j1": return {"step": 1, "state": "needs_relaunch", "released": True, "exited": True}
        if path.endswith("/heartbeat"): return {"commands": [{"kind": "relaunch"}]}
        raise AssertionError(path)

    def api_any(meth, path, b=None):
        apis.append((meth, path))
        assert (meth, path) == ("GET", "/publish/preview"), (meth, path)   # never POST /publish on the shared key
        if preview_status != 200:
            return preview_status, {"error": "x"}
        # pretend the snapshot leaks the token (the leak check must name it, not print it)
        return 200, {"server": {"version": 1}, "sessions": [{"id": SID}], "x": TOKEN}

    real_kv_cmd = m.kv_cmd

    def kv_cmd(*a):
        if a[0] == "EVAL" and a[1] == getattr(m, "PUBLISH_CAS_LUA", None):
            log.append(("BACKUP_DONE_BEFORE_WRITE", [x for x in log if x[0] == "GET"][-2:]))
            if meddle_before:          # another publish lands between the test's backup and its own write
                store["snapshot"] = '{"real":"between"}'; store["snapshot_rev"] = "50"
        if meddle and a[0] == "EVAL" and a[1] == getattr(m, "RESTORE_LUA", None):
            store["snapshot"] = '{"real":"newer"}'; store["snapshot_rev"] = "99"   # just before the restore
        return real_kv_cmd(*a)

    class P:
        pid = 4194304 + 12345
        def poll(self): return 0

    def popen(args, env=None, **k): popens.append((args, env)); return P()

    def wait(pred, what, timeout=0):
        v = pred()
        if what.startswith("control doc") and not v:
            raise AssertionError("timeout waiting for " + what)
        return v or True

    m.kv = lambda: ("https://kv.stub", "stubtok")
    m.kv_cmd, m.api, m.api_any, m.wait = kv_cmd, api, api_any, wait
    m.relay_control = (lambda t: None) if no_token else (lambda t: {"desired": "running"})
    real_popen, real_post = m.subprocess.Popen, m.requests.post
    m.subprocess.Popen, m.requests.post = popen, post
    out = io.StringIO()
    exc, rc = None, None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = m.main()
            except BaseException as e:   # noqa  (RedisError, SystemExit)
                exc = e
    finally:
        m.subprocess.Popen, m.requests.post = real_popen, real_post
    return dict(store=store, log=log, popens=popens, out=out.getvalue() + ("\n" + str(exc) if exc else ""),
                exc=exc, rc=rc, apis=apis)


ok = True
def chk(name, c):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + name)

snap_touch = lambda r: [x for x in r["log"] if x[1] in ("snapshot", "snapshot_rev")]
snap_writes = lambda r: [x for x in snap_touch(r) if x[0] in ("SET", "DEL", "EVAL")]
for publish in (False, True):
    for prior, prior_rev in ((None, None), ('{"real":"snapshot","n":1}', "7")):
        r = run(publish, prior, prior_rev)
        tag = "[publish=%s prior=%s]" % (publish, "none" if prior is None else "set")
        # item 88: the production snapshot key is never written (no backup/write/restore path at all)
        chk(tag + " the production snapshot and snapshot_rev keys are never written (88)",
            not snap_writes(r) and r["store"].get("snapshot") == prior and r["store"].get("snapshot_rev") == prior_rev)
        chk(tag + " ...not even read: the publish content comes from GET /publish/preview only (88)", not snap_touch(r))
        chk(tag + " DEL only on this job's relay keys (ctl:, prog:, met:, seq:, metb:, mark:, evt: (122))",
            all(k.startswith(("ctl:", "prog:", "met:", "seq:", "metb:", "mark:", "evt:")) and k != "ctl:x" for op, k in r["log"] if op == "DEL")
            and {k.split(":")[0] for op, k in r["log"] if op == "DEL"} == {"ctl", "prog", "met", "seq", "metb", "mark", "evt"})
        chk(tag + " no EVAL at all (the direct-write and restore scripts are gone)", not [x for x in r["log"] if x[0] == "EVAL"])
        chk(tag + " token never printed", TOKEN not in r["out"])
        chk(tag + " token not in child argv, passed in env",
            all(TOKEN not in " ".join(a) and e.get("LOADCAP_JOB_TOKEN") == TOKEN for a, e in r["popens"]))
        if publish:
            chk(tag + " leak check on the preview failed by name only", "FAIL  publish" in r["out"] and "job token" in r["out"])
            apis = r["apis"]
            last_job_api = max(i for i, (mm, pp) in enumerate(apis) if pp.startswith("/jobs/j1/"))
            chk(tag + " the preview is checked after the job checks", apis.index(("GET", "/publish/preview")) > last_job_api)
            chk(tag + " the coordinator's POST /publish is never called", ("POST", "/publish") not in apis)
        else:
            chk(tag + " publish check skipped", "SKIP  publish" in r["out"] and ("GET", "/publish/preview") not in r["apis"])

spec = importlib.util.spec_from_file_location("e2e_cloud_src", os.path.expanduser("~/.loadcap/tests/e2e_cloud.py"))
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tests", "e2e_cloud.py")).read()
chk("e2e_cloud.py has no snapshot write path (no PUBLISH_CAS_LUA / RESTORE_LUA, no SET/EVAL on 'snapshot') (88)",
    "PUBLISH_CAS_LUA" not in src and "RESTORE_LUA" not in src and '"snapshot"' not in src)

# Redis errors are failures, never "no value"
r = run(True, None, None, kv_error=("DEL", CTL_KEY, "http"))
chk("[DEL error] a failing key removal is a failed check", "FAIL  cleanup: remove this test's relay keys" in r["out"] and r["rc"] == 1)
r = run(True, '{"real":"snapshot"}', "7", preview_status=500)
chk("[preview fails] a failed check, nothing written", "FAIL  publish: the coordinator built" in r["out"] and not snap_writes(r) and r["rc"] == 1)

# item 86: the test talks to the relay through the header route, the token never in a URL
os.environ["LOADCAP_URL"] = "http://127.0.0.1:7999"
spec = importlib.util.spec_from_file_location("e2e_cloud_rc", os.path.expanduser("~/.loadcap/tests/e2e_cloud.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
seen = []
def fake_get(url, headers=None, timeout=None, **k):
    seen.append((url, dict(headers or {}), k)); return _Resp(200, {"desired": "running"})
real_get = m.requests.get
m.requests.get = fake_get
try:
    got = m.relay_control(TOKEN)
finally:
    m.requests.get = real_get
chk("relay_control() uses GET /api/job/control with the token in an Authorization header, never in the URL (86)",
    got == {"desired": "running"} and seen and seen[0][0].endswith("/api/job/control") and TOKEN not in seen[0][0]
    and seen[0][1].get("Authorization") == "Bearer " + TOKEN and seen[0][2].get("allow_redirects") is False)
chk("e2e_cloud.py has no token-in-path relay route", "/api/control/" not in src and "/api/progress/" not in src)
# 122: the relay's per-job keys in e2e_cloud.py match the relay's own jobKeys() (relay/lib/kv.js)
kvsrc = open(os.path.expanduser("~/.loadcap/relay/lib/kv.js")).read()
import re as _re
relay_keys = set(_re.findall(r"(\w+): `\1:\$\{h\}`", kvsrc.split("export const jobKeys", 1)[1].split("\n", 1)[0])) | {"ctl"}
chk("122: e2e_cloud's RELAY_KEYS cover every per-job key the relay keeps (%s)" % ", ".join(sorted(relay_keys)),
    {k.rstrip(":") for k in m.RELAY_KEYS} == relay_keys)

# no publish token on the isolated instance: a clear error naming LOADCAP_ALLOW_RELAY_TOKEN=1, cleanup still runs
r = run(False, None, None, no_token=True)
chk("[no publish token] clear error naming LOADCAP_ALLOW_RELAY_TOKEN=1, non-zero exit, test keys still cleaned up",
    isinstance(r["exc"], SystemExit) and "LOADCAP_ALLOW_RELAY_TOKEN=1" in str(r["exc"]) and ("DEL", CTL_KEY) in r["log"])
chk("module docstring documents LOADCAP_ALLOW_RELAY_TOKEN=1",
    "LOADCAP_ALLOW_RELAY_TOKEN=1" in (open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tests", "e2e_cloud.py")).read().split('"""')[1]))

# wait() counts time awake: a Mac that slept mid-test (the wall clock leaps, nothing ran meanwhile) does not use
# up a wait. (2026-11-30: the lid was closed for 129 s of a 150 s wait: "timeout waiting for cloud job paused".)
os.environ["LOADCAP_URL"] = "http://127.0.0.1:7999"
spec = importlib.util.spec_from_file_location("e2e_cloud_wait", os.path.expanduser("~/.loadcap/tests/e2e_cloud.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
real_time, real_sleep, looks = m.time.time, m.time.sleep, []
try:
    m.time.time = lambda: real_time() + 3600 * len(looks)            # an hour of "sleep" before every look
    m.time.sleep = lambda s: real_sleep(0.001)
    try:
        got = m.wait(lambda: looks.append(1) or len(looks) >= 3, "x", timeout=30)
    except AssertionError:
        got = False
    chk("wait(): a leap of the wall clock (the Mac slept) does not end a wait early", got is True and len(looks) == 3)
    try:
        m.wait(lambda: False, "never", timeout=0.05)
        got = True
    except AssertionError as e:
        got = "timeout waiting for never" in str(e)
    chk("wait(): still times out, naming what it waited for", got is True)
finally:
    m.time.time, m.time.sleep = real_time, real_sleep

os.environ["LOADCAP_URL"] = "http://localhost:7777"
r = subprocess.run([sys.executable, os.path.expanduser("~/.loadcap/tests/e2e_cloud.py")], capture_output=True, text=True,
                   env=dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(os.path.abspath(__file__)), "stubreq")))
chk("refuses :7777 before any request (exit %d)" % r.returncode, r.returncode == 1 and "refusing" in r.stderr and "STUB" not in r.stderr)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
