"""Start a throwaway coordinator on a spare port and fill it with clearly labelled DEMO jobs.

    python scripts/demo_instance.py [--port 7870] [--hold 900]

Every job is a real `loadcap run` wrapping a Python sleep, so leases, the queue and the dashboard behave exactly as
they do for real work, but nothing heavy runs. Labels start with "demo:". The machine readings on the
dashboard (CPU, RAM, swap) are this machine's real numbers. A CPU cap of 8 cores is set so that some demo
jobs wait in the queue. Ctrl-C (or --hold seconds) stops the jobs and the instance and deletes its home.
Used to make docs/assets/dashboard.png (a window of 1232x770 at 2880 pixels, light); never run it against port 7777.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS = [  # (label, cores, GB, priority)
    ("demo: next build (web)", 4, 3, 1),
    ("demo: cargo test --workspace", 3, 2, 2),
    ("demo: pytest -n 4 (api)", 4, 2, 2),
]


def api(url, method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw.strip() else {}


def main():
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.default_int_handler)
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7870)
    ap.add_argument("--hold", type=float, default=900)
    a = ap.parse_args()
    if a.port == 7777:
        sys.exit("refusing: 7777 is the default (live) coordinator port")
    home = tempfile.mkdtemp(prefix="loadcap-demo-")
    env = dict(os.environ, LOADCAP_HOME=home, LOADCAP_PORT=str(a.port), LOADCAP_NO_SLEEPWATCH="1",
               PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    for k in ("LOADCAP_URL", "LOADCAP_JOB_ID", "LOADCAP_SESSION_ID"):
        env.pop(k, None)
    url = "http://127.0.0.1:%d" % a.port
    log = open(os.path.join(home, "coordinator.log"), "ab")
    server = subprocess.Popen([sys.executable, "-m", "loadcap.server"], cwd=ROOT, env=env, stdout=log, stderr=log)
    procs = []
    try:
        for _ in range(80):
            try:
                if urllib.request.urlopen(url + "/health", timeout=1).read() == b"ok":
                    break
            except Exception:
                time.sleep(0.25)
        api(url, "PUT", "/settings", {"max_cpu_cores": 8})
        for label, cores, gb, prio in JOBS:
            procs.append(subprocess.Popen(
                [sys.executable, "-m", "loadcap", "run", "-q", "--cpu", str(cores), "--ram", str(gb),
                 "--priority", str(prio), "--name", "demo", "--label", label, "--",
                 sys.executable, "-c", "import time; time.sleep(%d)" % int(a.hold)],
                cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            time.sleep(0.6)
        print("demo instance: %s  (home %s; Ctrl-C stops it)" % (url, home), flush=True)
        t0 = time.time()
        while time.time() - t0 < a.hold:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
