# Stub `requests` for harness_smoke_leak.py: a fake coordinator whose answers satisfy tests/smoke_api.py up
# to its leak checks, and whose /publish/preview (or an error body) contains the job token. No network.
import json, os
TOKEN = os.environ["FAKE_JOB_TOKEN"]
MODE = os.environ.get("FAKE_MODE", "leak")          # leak: preview leaks the token; error: a 500 echoes it


class _R(object):
    def __init__(self, code, obj):
        self.status_code = code
        self.text = obj if isinstance(obj, str) else json.dumps(obj)
        self.headers = {"content-type": "text/plain" if isinstance(obj, str) else "application/json"}

    def json(self):
        return json.loads(self.text)


def request(m, url, json=None, timeout=None, **k):
    p = url.split("://", 1)[1].split("/", 1)[1] if "/" in url.split("://", 1)[1] else ""
    if p == "health":
        return _R(200, "ok")
    if p == "publish/preview":
        return _R(200, {"x": TOKEN} if MODE == "leak" else {})
    if MODE == "error" and p == "leases":
        return _R(500, {"error": "boom", "job": {"job_token": TOKEN}})
    if MODE == "boundary" and p == "leases":      # the token straddles the 300-character cut of the message
        return _R(500, {"error": "x" * 270, "t": TOKEN})
    if p == "state":                              # (smoke sizes a lease that can never fit from it)
        return _R(200, {"mac": {"ram_total_gb": 16.0}})
    tok = {"job_token": TOKEN} if p == "jobs" else {}      # only job creation returns a token
    return _R(200, dict(tok, **{"session_id": "s1", "tab_id": "t1", "job_id": "j1", "lease_id": "l1",
                    "status": "refused", "desired": "paused", "state": "resuming", "flags": [1], "job_changes": [1],
                    "notes": [{"text": "secret note"}]}))


def _abort(*a, **k):
    raise AssertionError("unexpected call")


get = post = put = delete = _abort
