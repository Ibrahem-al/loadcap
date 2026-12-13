"""Item 40: tests/smoke_api.py must never print a token value when a check fails (it prints the check's
name). Runs smoke_api.py against a stub `requests` (tests/harness/smokeleak/) that fakes a coordinator
leaking the job token, first in the snapshot, then in an error body. No network, no coordinator."""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
SMOKE = os.path.join(HERE, "..", "smoke_api.py")
TOKEN = "LEAKTOKEN_" + "x7" * 16
PREFIX = TOKEN[:6]
ok = True
for mode in ("leak", "error", "boundary"):
    env = dict(os.environ, PYTHONPATH=os.path.join(HERE, "smokeleak"), FAKE_JOB_TOKEN=TOKEN, FAKE_MODE=mode,
               LOADCAP_URL="http://127.0.0.1:7999")
    r = subprocess.run([sys.executable, SMOKE], capture_output=True, text=True, env=env, timeout=60)
    out = r.stdout + r.stderr
    good = r.returncode != 0 and TOKEN not in out and PREFIX not in out
    named = ("job token" in out) if mode == "leak" else ("/leases" in out)
    ok &= good and named
    print("%s  [%s] smoke fails without printing the token value (exit %d, token printed: %s, check named: %s)"
          % ("PASS" if good and named else "FAIL", mode, r.returncode, TOKEN in out, named))
    if not (good and named):
        print("   last lines: " + " | ".join(out.strip().splitlines()[-3:]).replace(TOKEN, "<TOKEN>"))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
