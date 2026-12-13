"""Real client.py processes against the current relay code (relay/api, served locally over HTTP by
tests/harness/vercel/harness.mjs --serve with its in-memory Upstash fake; no network, nothing deployed).

    python test_relay_compat.py <dir with the current client.py> [<dir with an older client.py> ...]
    LOADCAP_RELAY_ROOT=<older relay> python test_relay_compat.py <dir with the current client.py>

Each client.py runs a short cloud (backend=colab) job through the relay: restore, 40 steps with metrics, a NaN,
epoch_end, finish. Then the coordinator side is played: the new drain protocol (read, ack, nothing left) for
one job and the legacy drain (read-and-delete, as a coordinator from before the ack protocol does) for another.
"""
import json, os, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# LOADCAP_RELAY_ROOT=<an older relay>: serve that relay instead (only the legacy drain is checked then: a
# relay from before the ack protocol has no other)
ROOT = os.path.abspath(os.environ.get("LOADCAP_RELAY_ROOT") or os.path.join(HERE, "..", "..", "relay"))
OLD_RELAY = bool(os.environ.get("LOADCAP_RELAY_ROOT"))
results = []


def check(name, cond, detail=""):
    results.append(bool(cond)); print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)


def call(base, method, path, body=None, auth=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers=dict({"Content-Type": "application/json"}, **({"Authorization": "Bearer " + auth} if auth else {})))
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


JOB = r'''
import sys, os, math
sys.path.insert(0, sys.argv[1]); import client as lc
c = lc.Controller(label="compat", backend="colab", checkpoint_dir=sys.argv[2], relay_url=sys.argv[3], job_token=sys.argv[4])
st = {"step": 0, "epoch": 0, "batch": 0, "w": 0.0}
c.restore(st)
for i in range(40):
    c.log(loss=1.0 / (i + 1)); c.step(st)
c.log(loss=float("nan"))
c.epoch_end(st, metric=0.5)
c.finish(st)
print("JOBDONE", c.step_n)
'''


def j6(base, cdir):
    """J6 end to end (item 87): the real relay code at its 20 MB metrics cap and the real client.py. The relay
    refuses the metrics with 429 (no eviction), client.py spools them; after the Mac drains and acks, the next
    report delivers the spool, in order, and empties it."""
    import hashlib, urllib.error
    sys.path.insert(0, cdir)
    import client as lc
    tok = "j6".ljust(32, "x"); h = hashlib.sha256(tok.encode()).hexdigest()
    call(base, "POST", "/__seed", {"token": tok, "doc": {"desired": "running", "state": "running", "finished": False,
                                                          "cancel": False, "keep_warm_minutes": 20}})
    full = False
    for size in (60000, 2000, 100):          # fill the 20 MB to the brim: big items, then smaller ones
        items = [{"kind": "metrics", "metrics": [{"name": "x" * size, "step": i, "value": 1}]} for i in range(20)]
        for _ in range(400):
            try:
                call(base, "POST", "/api/job/progress", {"items": items}, auth=tok)
            except urllib.error.HTTPError as e:
                body = json.loads(e.read() or b"{}")
                full = e.code == 429 and body.get("error") == "metrics buffer full" and "control" in body
                break
    check("J6: the relay at its metrics cap answers 429 {error: 'metrics buffer full', buffered, control}", full)
    d = tempfile.mkdtemp(prefix="loadcap-compat-j6-")
    c = lc.Controller(label="j6", backend="colab", checkpoint_dir=d, relay_url=base, job_token=tok); c._stop.set()
    c.restore({"step": 0})
    for i in range(100):
        c.log(step=i, loss=float(i))
    ctl = c._send()
    spool = getattr(c._spool, "path", None) or os.path.join(d, ".loadcap_spool.jsonl")   # per run since item 145
    n = sum(1 for _ in open(spool)) if os.path.exists(spool) else 0
    check("J6: real client.py: the report still gets the control; the 100 refused metrics are in its spool", ctl is not None and n == 100,
          "spooled %d" % n)
    for _ in range(30):
        r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 2000000, "start": 0}, auth="pub-secret")
        if not r.get("items"):
            break
        call(base, "POST", "/api/progress-drain", {"ack": r["read"]}, auth="pub-secret")
    c._spool_next = 0
    c._send()
    r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 2000000, "start": 0}, auth="pub-secret")
    got = [m["step"] for it in r.get("items", {}).get(h, []) if it.get("kind") == "metrics" for m in it["metrics"]]
    check("J6: after the Mac drained, the spool is delivered once, in order, and emptied",
          got == list(range(100)) and not os.path.exists(spool), "got %d, spool left %s" % (len(got), os.path.exists(spool)))


def j117(base, cdir):
    """Item 117 end to end: the real relay code and the real client.py. Plain progress is coalesced, events and state
    reports are never evicted; at the events cap the relay answers 429 naming the refused items, client.py keeps the
    refused events (memory + .loadcap_events.jsonl) and delivers them once the Mac has drained the list."""
    import hashlib, urllib.error
    sys.path.insert(0, cdir)
    import client as lc
    tok = "j117".ljust(32, "x"); h = hashlib.sha256(tok.encode()).hexdigest()
    call(base, "POST", "/__seed", {"token": tok, "doc": {"desired": "running", "state": "running", "finished": False,
                                                          "cancel": False, "keep_warm_minutes": 20}})
    d = tempfile.mkdtemp(prefix="loadcap-compat-j117-")
    c = lc.Controller(label="j117", backend="colab", checkpoint_dir=d, relay_url=base, job_token=tok); c._stop.set()
    st = {"step": 0}
    c.restore(st)
    c._event("early warning", level="warn")
    for i in range(120):
        c.step(st); c._send()
    r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 4000000, "start": 0}, auth="pub-secret")
    items = r.get("items", {}).get(h, [])
    plain = [it for it in items if it.get("kind") == "progress" and "state" not in it and "resumed_from_step" not in it]
    check("117: real client.py, 120 reports while the Mac is away: plain progress coalesced to the newest 50; the event and the "
          "first report (resumed_from_step) kept", len(plain) == 50 and plain[-1].get("step") == 120
          and any(it.get("msg") == "early warning" for it in items) and any("resumed_from_step" in it for it in items),
          "plain %d events %s" % (len(plain), [it.get("msg") for it in items if it.get("kind") == "event"]))
    call(base, "POST", "/api/progress-drain", {"ack": r["read"]}, auth="pub-secret")
    # fill the events list to its cap, then the job's own events are refused and kept
    full = False
    for _ in range(200):
        try:
            call(base, "POST", "/api/job/progress", {"items": [{"kind": "event", "msg": "filler"}] * 20}, auth=tok)
        except urllib.error.HTTPError as e:
            body = json.loads(e.read() or b"{}")
            full = e.code == 429 and body.get("error") == "events buffer full" and isinstance(body.get("refused"), list)
            break
    check("117: the relay at its events cap answers 429 {error: 'events buffer full', refused, ...}", full)
    c._event("mine-1"); c._event("mine-2")
    ctl = c._send()
    ep = c._events_path() if hasattr(c, "_events_path") else os.path.join(d, ".loadcap_events.jsonl")   # per run (item 145)
    check("117: real client.py keeps the refused events (memory and .loadcap_events.jsonl), the control still arrives",
          ctl is not None and [e["msg"] for e in c._events] == ["mine-1", "mine-2"] and os.path.exists(ep), "%s" % c._events)
    for _ in range(30):
        r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 4000000, "start": 0}, auth="pub-secret")
        if not r.get("items"):
            break
        call(base, "POST", "/api/progress-drain", {"ack": r["read"]}, auth="pub-secret")
    c._send()
    r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 4000000, "start": 0}, auth="pub-secret")
    got = [it.get("msg") for it in r.get("items", {}).get(h, []) if it.get("kind") == "event"]
    check("117: after the Mac drained, they are delivered once, in order, and the events file is removed",
          got == ["mine-1", "mine-2"] and not os.path.exists(ep), "%s" % got)


def j146(base, cdir):
    """Item 146 end to end: 26 events wait (e.g. after an outage); the real relay takes at most 20 items per request,
    the real client.py pages them: all 26 arrive once, in order, after the progress item."""
    import hashlib
    sys.path.insert(0, cdir)
    import client as lc
    tok = "j146".ljust(32, "x"); h = hashlib.sha256(tok.encode()).hexdigest()
    call(base, "POST", "/__seed", {"token": tok, "doc": {"desired": "running", "state": "running", "finished": False,
                                                          "cancel": False, "min_restore_step": None}})
    d = tempfile.mkdtemp(prefix="loadcap-compat-j146-")
    c = lc.Controller(label="j146", backend="colab", checkpoint_dir=d, relay_url=base, job_token=tok); c._stop.set()
    for i in range(26):
        c._event("ev-%d" % i)
    c.log(step=1, loss=1.0)
    ctl = c._send()
    r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 4000000, "start": 0}, auth="pub-secret")
    items = r.get("items", {}).get(h, [])
    got = [it.get("msg") for it in items if it.get("kind") == "event"]
    check("146: real client.py + real relay: 26 waiting events and the progress item are paged (20 items per request max): "
          "all 26 delivered once, in order", ctl is not None and got == ["ev-%d" % i for i in range(26)] and not c._events
          and sum(len(it.get("metrics", [])) for it in items if it.get("kind") == "metrics") == 1,
          "got %d, left %d" % (len(got), len(c._events)))
    call(base, "POST", "/api/progress-drain", {"ack": r["read"]}, auth="pub-secret")


def main():
    clients = [os.path.abspath(a) for a in sys.argv[1:]]
    if not clients:
        sys.exit(__doc__)
    node = subprocess.Popen(["node", os.path.join(HERE, "vercel", "harness.mjs"), ROOT, "--serve-only" if OLD_RELAY else "--serve"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        port = None
        t0 = time.time()
        while time.time() - t0 < 30:
            line = node.stdout.readline()
            if line.startswith("SERVING "):
                port = int(line.split()[1]); break
            if line.startswith("FAILED") and not OLD_RELAY:
                break
        check("relay harness passes and serves", port is not None)
        if port is None:
            return
        base = "http://127.0.0.1:%d" % port
        import hashlib
        for n, cdir in enumerate(clients):
            for mode in (("legacy",) if OLD_RELAY else ("ack", "legacy")):
                tok = ("tok%d%s" % (n, mode)).ljust(32, "x")
                h = hashlib.sha256(tok.encode()).hexdigest()
                call(base, "POST", "/__seed", {"token": tok, "doc": {"desired": "running", "state": "running", "finished": False,
                                                                       "cancel": False, "keep_warm_minutes": 20}})
                d = tempfile.mkdtemp(prefix="loadcap-compat-")
                env = dict(os.environ, LOADCAP_POLL_SECONDS="1000")
                for k in ("LOADCAP_URL", "LOADCAP_RELAY_URL", "LOADCAP_JOB_TOKEN", "KAGGLE_KERNEL_RUN_TYPE"):
                    env.pop(k, None)
                p = subprocess.run([sys.executable, "-c", JOB, cdir, d, base, tok], env=env, capture_output=True, text=True, timeout=120)
                who = "%s (%s drain)" % (os.path.relpath(cdir), mode)
                check("%s: the job runs to the end through the relay" % who, p.returncode == 0 and "JOBDONE 40" in p.stdout,
                      (p.stderr or "")[-300:])
                if mode == "ack":
                    r = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 2000000, "start": 0}, auth="pub-secret")
                    items = r.get("items", {}).get(h, [])
                    mets = [m for it in items if it.get("kind") == "metrics" for m in it.get("metrics", [])]
                    seqs = [it.get("seq") for it in items]
                    states = [it.get("state") for it in items if it.get("state")]
                    check("%s: drain returns its reports oldest first with seqs, all 41 metrics, ending finished" % who,
                          seqs and all(isinstance(s, int) for s in seqs) and seqs == sorted(seqs) and len(mets) == 41
                          and states[-1:] == ["finished"] and r.get("next") is None,
                          "items %d metrics %d states %s" % (len(items), len(mets), states))
                    a = call(base, "POST", "/api/progress-drain", {"ack": {h: r["read"][h]}}, auth="pub-secret")
                    r2 = call(base, "POST", "/api/progress-drain", {"jobs": [h], "max_bytes": 2000000, "start": 0}, auth="pub-secret")
                    check("%s: after the ack nothing is left" % who, not r2.get("items") and a.get("acked", {}).get(h), json.dumps(r2)[:200])
                else:
                    r = call(base, "POST", "/api/progress-drain", {"jobs": [h]}, auth="pub-secret")
                    items = r.get("items", {}).get(h, [])
                    mets = [m for it in items if it.get("kind") == "metrics" for m in it.get("metrics", [])]
                    r2 = call(base, "POST", "/api/progress-drain", {"jobs": [h]}, auth="pub-secret")
                    check("%s: legacy drain returns everything once (read-and-delete), no `read`" % who,
                          len(mets) == 41 and "read" not in r and not r2.get("items"), "metrics %d second %s" % (len(mets), r2))
        if not OLD_RELAY:
            j6(base, clients[0])
            j117(base, clients[0])
            j146(base, clients[0])
    finally:
        node.terminate()
        node.wait(5)
    print("\n%d/%d passed" % (sum(results), len(results)))


main()
sys.exit(0 if results and all(results) else 1)
