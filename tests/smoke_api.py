"""Quick API contract smoke test against the isolated test coordinator (refuses the live one on :7777).

    python tests/instance.py --port 7778 && LOADCAP_URL=http://127.0.0.1:7778 python tests/smoke_api.py
"""
import json, re, signal, subprocess, sys, time, requests, warnings
warnings.filterwarnings("ignore")
import os
U = os.environ.get("LOADCAP_URL", "http://127.0.0.1:7778")   # the isolated test instance (python tests/instance.py --port 7778)

def _refuse_live(url):
    """Never run against the live coordinator on :7777 (the user's real jobs)."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
        port = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        sys.exit("bad LOADCAP_URL %r" % url)
    if port == 7777:
        sys.exit("refusing to run against %s: :7777 is the live coordinator with real jobs. Start the isolated "
                 "instance (python tests/instance.py --port 7778) and use LOADCAP_URL=http://127.0.0.1:7778" % url)


_refuse_live(U)

SECRETS = {}   # check name -> secret value (job tokens): a failed check prints the name, never the value


def _redact(text):
    for name, v in SECRETS.items():
        text = text.replace(v, "[%s]" % name)
    return text


def c(m, p, b=None, ok=200):
    r = requests.request(m, U + p, json=b, timeout=10)
    assert r.status_code == ok, (m, p, r.status_code, _redact(r.text)[:300])
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
RUN = "smoke-%d" % time.time()
assert c("GET", "/health") == "ok"
sid = c("POST", "/sessions", {"name": "smoke", "task": "API smoke test", "priority": 3, "cwd": "/Users/x/secret"})["session_id"]
tid = c("POST", "/tabs", {"session_id": sid, "title": "Does the API work?"})["tab_id"]
c("PUT", f"/tabs/{tid}/idea", {"idea": "i", "why": "w", "success": "s"})
c("PUT", f"/tabs/{tid}/plan", [{"step": "a", "state": "done"}, {"step": "b", "state": "skipped", "note": "why"}])
c("PUT", f"/tabs/{tid}/health", [{"metric": "loss", "now": 0.5, "expected": "0.4-0.6", "verdict": "normal", "why": "ok"}])
c("POST", f"/tabs/{tid}/recap", [{"msg": "did a thing", "source": "agent"}])
c("POST", "/decisions", {"tab_id": tid, "what": "x", "why": "y", "source": "user"})
c("POST", "/events", {"session_id": sid, "tab_id": tid, "msg": "path /Users/alice/x and host", "level": "info", "source": "agent"})
c("POST", "/events", {"session_id": sid, "msg": "PRIVATE EVENT", "private": True})
c("POST", "/versions", {"artifact": "model", "version": "v1", "session_id": sid, "where": "/Users/alice/models/v1.pt", "metric": "acc 0.9", "change": "first", "source": "agent"})
c("POST", "/baselines", {"tab_id": tid, "metric": "acc", "value": 0.93, "source": "research", "source_url": "https://arxiv.org/abs/1", "title": "P", "authors": "A", "year": 2020, "comparable": False})
c("POST", "/panels", {"tab_id": None, "panel_id": "smoke-curve", "title": "loss", "kind": "line", "spec": {"series": [{"name": "ours", "source": "agent", "run": RUN, "metric": "loss"}]}, "source": "agent"})
c("POST", "/metrics", [{"session_id": sid, "tab_id": tid, "run": RUN, "step": i, "name": "loss", "value": 1.0 / (i + 1)} for i in range(20)])
c("POST", "/metrics", {"session_id": sid, "tab_id": tid, "run": RUN, "step": 21, "name": "loss", "value": 50})
c("POST", "/metrics", {"session_id": sid, "tab_id": tid, "run": RUN, "step": 22, "name": "loss", "value": "nan"})
j = c("POST", "/jobs", {"session_id": sid, "tab_id": tid, "backend": "mac", "label": "smoke-job", "resume_cmd": "true", "checkpoint_dir": "/tmp/x"})
jid = j["job_id"]
cj = c("POST", "/jobs", {"session_id": sid, "backend": "kaggle", "label": "smoke-kaggle", "resume_cmd": "user/nb"})
assert "job_token" in cj
SECRETS["job token"] = cj["job_token"]
l = c("POST", "/leases", {"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 2, "ram_gb": 2, "gpu": False, "est_minutes": 10})
print("lease", l)
big = c("POST", "/leases", {"session_id": sid, "backend": "mac", "ram_gb": int(c("GET", "/state")["mac"]["ram_total_gb"]) + 10})
assert big["status"] == "refused", big
c("POST", f"/jobs/{jid}/pause", {"reason": "user"})
assert c("GET", f"/jobs/{jid}/control")["desired"] == "paused"
c("POST", f"/jobs/{jid}/state", "paused")
c("POST", f"/jobs/{jid}/resume")
assert c("GET", f"/jobs/{jid}")["state"] == "resuming"
c("POST", f"/jobs/{jid}/state", {"state": "running"})
hb = c("POST", f"/sessions/{sid}/heartbeat", {})
print("heartbeat keys", {k: len(v) if isinstance(v, list) else v for k, v in hb.items() if k != "settings"})
assert hb["flags"] and hb["job_changes"]
c("POST", f"/sessions/{sid}/notes", {"text": "secret note"})
assert c("POST", f"/sessions/{sid}/heartbeat", {})["notes"][0]["text"] == "secret note"
c("POST", "/capacity", {"session_id": sid, "backend": "kaggle", "gpu": "T4 x2", "vram_total_gb": 30, "vram_used_gb": 2, "weekly_quota_left_h": 25, "weekly_quota_total_h": 30})
snap = c("GET", "/publish/preview")
s = json.dumps(snap)
for name, bad in [(x, x) for x in ("/Users/", "secret note", "PRIVATE EVENT", "resume_cmd", "checkpoint_dir", "job_token",
                                  "cwd", "settings")] + [("job token value", cj["job_token"])]:
    assert bad not in s, "LEAK: " + name
print("snapshot clean; bytes", len(s))
st = c("GET", "/state")
print("state ok:", len(st["sessions"]), "sessions,", len(st["jobs"]), "jobs, flags:", [f["rule"] for f in st["flags"]])

# --- regression checks (each one failed before its fix) --------------------------------------------
# privacy: nothing owned by a private session / tab / job may reach the snapshot, whatever table it is in
ps = c("POST", "/sessions", {"name": "PRIV-SESSION", "task": "PRIV-TASK", "priority": 3, "private": True})["session_id"]
ptid = c("POST", "/tabs", {"session_id": sid, "title": "PRIV-TAB", "private": True})["tab_id"]
pj = c("POST", "/jobs", {"session_id": sid, "backend": "mac", "label": "PRIV-JOB", "private": True})["job_id"]
jt = c("POST", "/jobs", {"session_id": sid, "tab_id": ptid, "backend": "mac", "label": "JOB-IN-PRIV-TAB"})["job_id"]
js = c("POST", "/jobs", {"session_id": ps, "backend": "mac", "label": "JOB-OF-PRIV-SESSION"})["job_id"]
c("POST", f"/jobs/{pj}/pause", {})                                         # job events carry the label
c("POST", "/versions", {"artifact": "VERSION-IN-PRIV-TAB", "version": "v1", "tab_id": ptid, "session_id": sid})
c("POST", "/metrics", {"tab_id": ptid, "run": "RUN-IN-PRIV-TAB", "step": 1, "name": "loss", "value": "nan"})   # -> flag
c("POST", "/metrics", {"job_id": pj, "session_id": sid, "run": "RUN-OF-PRIV-JOB", "step": 1, "name": "acc", "value": 1})
c("POST", "/metrics", {"session_id": sid, "run": "/Users/someone/proj/run1", "step": 1, "name": "acc", "value": 1})  # path in a key
c("POST", "/metrics", {"job_id": jt, "run": "RUN-JOBONLY-TAB", "step": 1, "name": "loss", "value": "nan"})     # only job_id given:
c("POST", "/metrics", {"job_id": js, "run": "RUN-JOBONLY-SESSION", "step": 1, "name": "loss", "value": "nan"})  # private via tab / session
pl = c("POST", "/leases", {"session_id": ps, "backend": "mac", "ram_gb": 1, "cpu_cores": 9999})   # refused, but logged
c("POST", f"/sessions/{ps}/priority", {"priority": 3})
s = json.dumps(c("GET", "/publish/preview"))
for bad in ("PRIV-SESSION", "PRIV-TASK", "PRIV-TAB", "PRIV-JOB", "JOB-IN-PRIV-TAB", "JOB-OF-PRIV-SESSION", "VERSION-IN-PRIV-TAB",
            "RUN-IN-PRIV-TAB", "RUN-OF-PRIV-JOB", "RUN-JOBONLY", "/Users/", "someone", ps, pj, jt, js):
    assert bad not in s, "LEAK (private owner): " + bad
for x in (pj, jt, js):
    c("POST", f"/jobs/{x}/state", {"state": "finished"})
c("DELETE", f"/sessions/{ps}")
# a NaN in stored JSON must not break /state (it used to answer 500 until the row was deleted by hand)
r = requests.post(U + "/panels", data='{"panel_id":"smoke-nan","title":"x","kind":"stat","spec":{"value":NaN,"label":"l"}}',
                  headers={"Content-Type": "application/json"}, timeout=10)
assert r.status_code == 200, r.text
c("GET", "/state"); c("GET", "/publish/preview")
c("DELETE", "/panels/smoke-nan")
# capacity numbers sent as strings must not crash the scheduler
c("POST", "/capacity", {"session_id": sid, "backend": "kaggle", "weekly_quota_left_h": "25", "weekly_quota_total_h": 30})
kl = c("POST", "/leases", {"session_id": sid, "backend": "kaggle", "gpu": True, "est_minutes": 30})
assert kl["status"] == "granted", kl
c("DELETE", f"/leases/{kl['lease_id']}")
# cancelling a job whose process is gone finishes it at once and must release its lease
dj = c("POST", "/jobs", {"session_id": sid, "backend": "mac", "label": "smoke-dead", "pid": 999999})["job_id"]
dl = c("POST", "/leases", {"session_id": sid, "job_id": dj, "backend": "mac", "cpu_cores": 1, "ram_gb": 1})
assert c("POST", f"/jobs/{dj}/cancel")["state"] == "finished"
assert dl["lease_id"] not in [x["id"] for x in c("GET", "/leases")], "lease of a cancelled job still held"
# finished is final: client.py reports it twice (one event, not two) and a late report must not reopen the job
fj = c("POST", "/jobs", {"session_id": sid, "backend": "mac", "label": "smoke-fin"})["job_id"]
c("POST", f"/jobs/{fj}/progress", {"step": 5, "state": "finished", "end_reason": "done"})
c("POST", f"/jobs/{fj}/state", {"state": "finished", "end_reason": "done"})
assert sum("'smoke-fin' finished" in e["msg"] for e in c("GET", "/events?limit=100")) == 1
assert c("POST", f"/jobs/{fj}/state", {"state": "paused"})["state"] == "finished"
# ...but the same job started again (client.py reattaches by job file) runs, without the old cancel request
c("POST", f"/jobs/{dj}/state", {"state": "running"})
dctl = c("GET", f"/jobs/{dj}/control")
assert dctl["state"] == "running" and not dctl["cancel"], dctl
c("POST", f"/jobs/{dj}/state", {"state": "finished"})
# a 'running' report that crosses a pause request must keep the request and its reason (it used to turn a
# sleep/guard pause into a held user pause, and made Resume a no-op)
import os
rj = c("POST", "/jobs", {"session_id": sid, "backend": "mac", "label": "smoke-race", "pid": os.getpid()})["job_id"]
c("POST", f"/jobs/{rj}/progress", {"step": 1})
c("POST", f"/jobs/{rj}/pause", {"reason": "sleep"})
x = c("POST", f"/jobs/{rj}/state", {"state": "running"})
assert (x["state"], x["desired"], x["reason"]) == ("pausing", "paused", "sleep"), x
assert c("POST", f"/jobs/{rj}/resume")["desired"] == "running"
c("POST", f"/jobs/{rj}/state", {"state": "finished"})
# a user pause on a job that is waiting to be relaunched must hold when the notebook comes back
kj = c("POST", "/jobs", {"session_id": sid, "backend": "colab", "label": "smoke-colab"})["job_id"]
c("POST", f"/jobs/{kj}/state", {"state": "paused", "reason": "user", "released": True})
assert c("POST", f"/jobs/{kj}/resume")["state"] == "needs_relaunch"
assert c("POST", f"/jobs/{kj}/pause", {})["desired"] == "paused"
x = c("POST", f"/jobs/{kj}/state", {"state": "running"})
assert x["desired"] == "paused" and x["reason"] == "user" and x["state"] != "running", x
c("POST", f"/jobs/{kj}/cancel")
print("regression checks ok")

# --- GET /prometheus: the Prometheus text exposition format, low-cardinality gauges only ------------
presp = requests.get(U + "/prometheus", timeout=10)
assert presp.status_code == 200 and presp.headers["Content-Type"].startswith("text/plain; version=0.0.4"), presp.headers
ptext = presp.text      # text/plain: read it as text, not as JSON
for line in ptext.splitlines():
    if line:
        assert re.match(r'^(# (HELP|TYPE) loadcap_\w+ .*|loadcap_\w+(\{(state|status)="[a-z_]+"\})? [0-9.eE+-]+|loadcap_\w+ NaN)$',
                        line), "bad exposition line: " + line
for name in ("loadcap_cpu_percent", "loadcap_ram_available_bytes", "loadcap_ram_total_bytes", "loadcap_swap_used_bytes",
             "loadcap_swap_total_bytes", "loadcap_memory_pressure", "loadcap_guard_status", "loadcap_guard_active",
             "loadcap_cpu_cap_limit_percent", "loadcap_cpu_cap_duty", "loadcap_cpu_cap_active",
             "loadcap_fan_limit_rpm", "loadcap_fan_limit_level", "loadcap_jobs", "loadcap_leases"):
    assert any(l.startswith(name + " ") or l.startswith(name + "{") for l in ptext.splitlines()), "missing " + name
assert 'loadcap_jobs{state="running"}' in ptext and 'loadcap_leases{status="granted"}' in ptext
assert 'loadcap_leases{status="queued"}' in ptext
# local-only, like every route: a foreign Host is refused (Prometheus must scrape with Host: 127.0.0.1:<port>)
assert requests.get(U + "/prometheus", headers={"Host": "evil.example"}, timeout=10).status_code == 403
print("prometheus ok; bytes", len(ptext))

c("POST", f"/jobs/{jid}/state", {"state": "finished"})
c("POST", f"/jobs/{cj['job_id']}/cancel")
c("DELETE", f"/leases/{l['lease_id']}")
c("DELETE", f"/sessions/{sid}")

if os.name == "nt":         # (Ctrl-C needs a console there: test_ctrl_c_while_waiting_gives_up_the_place_in_the_queue)
    print("SMOKE PASS")
    sys.exit()
# `loadcap run` interrupted while its lease is queued finishes the job (issue #16): no active job is left
st = c("GET", "/state")
bid = c("POST", "/sessions", {"name": "queue-blocker", "task": "fill the machine", "priority": 1})["session_id"]
bjid = c("POST", "/jobs", {"session_id": bid, "backend": "mac", "label": "queue-blocker"})["job_id"]
bl = c("POST", "/leases", {"session_id": bid, "job_id": bjid, "backend": "mac", "cpu_cores": st["mac"]["cores"], "ram_gb": 1})
assert bl["status"] == "granted", bl
env = {k: v for k, v in os.environ.items() if k not in ("LOADCAP_JOB_ID", "LOADCAP_SESSION_ID")}
signal.signal(signal.SIGINT, signal.default_int_handler)      # (a shell starts its background jobs with SIGINT ignored)
p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", "2", "--ram", "1", "--label", "smoke-queued",
                      "--", "sleep", "60"], env=dict(env, LOADCAP_URL=U),
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
out = ""
try:
    deadline, queued = time.time() + 20, False
    while not queued and time.time() < deadline:
        time.sleep(0.05)
        now = c("GET", "/state")
        mine = [j["id"] for j in now["jobs"] if j["label"] == "smoke-queued"]
        queued = any(q["job_id"] in mine for q in now["queue"])
    assert queued, "the run was not queued within 20 s: nothing to interrupt"
    p.send_signal(signal.SIGINT)
    out = p.communicate(timeout=20)[0]
finally:
    if p.poll() is None:
        p.kill()
        p.communicate()
c("DELETE", f"/leases/{bl['lease_id']}")
c("DELETE", f"/sessions/{bid}")
deadline = time.time() + 5
left = [j for j in c("GET", "/state")["jobs"] if j["label"] == "smoke-queued" and j["state"] != "finished"]
while left and time.time() < deadline:
    time.sleep(0.05)
    left = [j for j in c("GET", "/state")["jobs"] if j["label"] == "smoke-queued" and j["state"] != "finished"]
assert not left, (left, out)
print("queued run interrupt ok")
print("SMOKE PASS")
