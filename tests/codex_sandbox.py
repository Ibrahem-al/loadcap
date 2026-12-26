"""`loadcap run` in the real sandbox of Codex CLI: two commands that cannot fit together run one after the other.

    python tests/codex_sandbox.py           # needs the `codex` program on the PATH

Not part of run_all.py or CI, which have no Codex. It runs only `codex sandbox -- <command>`: no login, no model, and
an empty CODEX_HOME. The coordinator is an isolated one. Its home is made next to this checkout, not in the temporary
folder, because Codex lets sandboxed commands write there and a real ~/.loadcap is out of their reach.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from instance import ROOT, Instance  # noqa: E402

WORK = """import json, os, socket, sys, time
def tries(f):
    try: f(); return True
    except OSError: return False
start = time.time(); time.sleep(1)
print(json.dumps({"start": start, "end": time.time(), "job": os.environ.get("LOADCAP_JOB_ID"),
    "network": tries(lambda: socket.create_connection(("127.0.0.1", int(sys.argv[1])), 2)),
    "home": tries(lambda: open(os.path.join(os.environ["LOADCAP_HOME"], "x"), "w"))}))
"""


def get(inst, path):
    with urllib.request.urlopen(inst.url + path, timeout=10) as r:
        return json.loads(r.read().decode())


def main():
    codex = shutil.which("codex")
    if not codex:
        print("skipped: no codex on the PATH")
        return 0
    base = tempfile.mkdtemp(prefix=".loadcap-codex-test-", dir=os.path.dirname(ROOT))
    bad = []

    def check(what, ok):
        print("%s  %s" % ("PASS" if ok else "FAIL", what), flush=True)
        if not ok:
            bad.append(what)

    try:
        for d in ("home", "codex", "work"):
            os.mkdir(os.path.join(base, d))
        with Instance(home=os.path.join(base, "home")) as inst:
            cores = get(inst, "/state")["mac"]["cores"]
            for mode in ("workspace-write", "read-only"):
                env = inst.env(CODEX_HOME=os.path.join(base, "codex"))
                argv = [codex, "sandbox", "-c", 'sandbox_mode="%s"' % mode, "--", sys.executable, "-m", "loadcap", "run",
                        "--cpu", str(cores), "--ram", "0.1", "--label", mode, "--", sys.executable, "-c", WORK, str(inst.port)]
                procs = [subprocess.Popen(argv, cwd=os.path.join(base, "work"), env=env, text=True,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
                most = 0
                t0 = time.time()
                while any(p.poll() is None for p in procs) and time.time() - t0 < 90:
                    held = [x for x in get(inst, "/leases") if x["status"] == "granted"]
                    most = max(most, len(held))
                    time.sleep(0.2)
                for p in procs:
                    if p.poll() is None:
                        p.kill()
                outs = [p.communicate() for p in procs]
                print("\n".join("    " + x for o in outs for t in o for x in t.splitlines()))
                check(mode + ": both commands ended well", [p.returncode for p in procs] == [0, 0])
                runs = sorted((json.loads(o[0]) for o in outs if o[0].startswith("{")), key=lambda r: r["start"])
                check(mode + ": no connection and no writing to the loadcap home from inside",
                      len(runs) == 2 and not any(r["network"] or r["home"] for r in runs))
                check(mode + ": one after the other", len(runs) == 2 and runs[1]["start"] >= runs[0]["end"] and most == 1)
                check(mode + ": one of them said that it was queued", sum("queued" in o[1] for o in outs) == 1)
                jobs = [get(inst, "/jobs/" + str(r["job"])) for r in runs]
                check(mode + ": both were jobs with a process of their own, and are finished",
                      [(j["state"], j["end_reason"], j["label"], bool(j["pid"])) for j in jobs]
                      == [("finished", "done", mode, True)] * 2)
                check(mode + ": no lease is left", get(inst, "/leases") == [])
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("%s" % ("FAILED: %d" % len(bad) if bad else "all passed"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
