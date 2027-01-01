"""Hours of normal use: does the coordinator grow?  By hand, not part of `make test`.

    python tests/soak.py --hours 3                     # a table every quarter of an hour, and at the end what grew
    python tests/soak.py --hours 3 --out FOLDER        # keeps samples.jsonl, one line a minute, and the output of a command that went wrong

A coordinator with a home of its own on a free port, and `loadcap run` commands that sleep, some ten a minute, now and then several at once,
so that some wait: with and without sizes, with workers, with limits, some paused, stopped, or given up while they wait. A dashboard is open
half of the time, and somebody asks for the status. Nothing is broken on purpose (tests/chaos.py does that). The numbers come from inside the
coordinator (soak_site/sitecustomize.py). Needs about a tenth of a core.
"""
import argparse
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from instance import clean_env, free_port  # noqa: E402

WINDOWS = os.name == "nt"
AT_ONCE = 3
JOB = """import subprocess, sys, time
secs, code, workers = float(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
kids = [subprocess.Popen([sys.executable, "-S", "-c", "import time; time.sleep(%s)" % secs]) for _ in range(workers)]
time.sleep(secs)
for k in kids:
    k.wait()
sys.exit(code)
"""
COLUMNS = (("rss_mb", "%.1f"), ("own_mb", "%.1f"), ("sqlite_mb", "%.1f"), ("threads", "%d"), ("handles", "%d"), ("children", "%d"), ("cpu_pct", "%.2f"), ("objects", "%d"), ("db_mb", "%.2f"),
           ("wal_mb", "%.2f"), ("log_mb", "%.2f"), ("jobs", "%d"), ("events", "%d"))


class Soak(object):
    def __init__(self, seed, out, every):
        self.rng, self.out, self.every = random.Random(seed), out, every
        self.home, self.port = os.path.join(out, "home"), free_port()
        os.makedirs(self.home)
        self.url, self.raw, self.job = "http://127.0.0.1:%d" % self.port, os.path.join(out, "raw.jsonl"), os.path.join(out, "job.py")
        with open(self.job, "w") as f:
            f.write(JOB)
        self.alive, self.n, self.wrong, self.waited, self.last, self.samples, self.stream, self.counts = [], 0, [], 0, None, [], None, {}

    def env(self, **more):
        return clean_env(LOADCAP_HOME=self.home, LOADCAP_PORT=str(self.port), LOADCAP_NO_SLEEPWATCH="1", **more)

    def loadcap(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "loadcap"] + list(args), cwd=os.path.expanduser("~"), env=self.env(**env), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)

    def api(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code != 409:       # (the job has just ended)
                raise

    def start(self):
        env = self.env()
        p = self.loadcap("start", LOADCAP_SOAK=self.raw, LOADCAP_SOAK_EVERY=str(self.every), PYTHONPATH=os.path.join(HERE, "soak_site") + os.pathsep + env["PYTHONPATH"])
        if p.returncode:
            raise SystemExit("the coordinator does not start:\n" + p.stdout.decode(errors="replace"))
        with open(os.path.join(self.home, "run", "coordinator.pid")) as f:
            self.pid = int(f.read())
        # (what other programs do to the memory of this computer is no part of it)
        self.api("PUT", "/settings", {"ram_headroom_gb": 0, "swap_growth_mb": 1000000, "throttle_agent_children": False, "max_mac_jobs": AT_ONCE})

    # ------------------------------------------------------------------------------------------ the use
    def spawn(self):
        r, self.n = self.rng, self.n + 1
        # Forty commands that come again and again, as in a project, and now and then a new one
        kind = r.randrange(40) if r.random() < 0.9 else 1000 + self.n
        like = random.Random(kind)
        secs, workers, code = like.choice((0.2, 1, 3, 6, 10, 20, 40)), like.choice((0, 0, 1, 3)), like.choice((0, 0, 0, 0, 1))
        args = ["run", "--label", "soak-%d" % self.n] + (["--cpu", "1", "--ram", "0.1"] if r.random() < 0.5 else [])
        args += r.choice(([],) * 12 + (["--priority", "3"], ["--slot", "port-3000"], ["--max-cpu", "1"], ["--max-ram", "1"], ["--max-time", "5m"], ["--max-wait", "8s"]))
        path = os.path.join(self.out, "%d.txt" % self.n)
        with open(path, "wb") as f:
            p = subprocess.Popen([sys.executable, "-m", "loadcap"] + args + ["--", sys.executable, self.job, str(secs), str(code), str(workers), "kind%d" % kind],
                                 cwd=self.out, env=self.env(), stdin=subprocess.DEVNULL, stdout=f, stderr=f)
        # (75: gave up waiting)
        self.alive.append({"p": p, "n": self.n, "want": {code, 75} if "--max-wait" in args else {code}, "path": path, "at": time.time()})

    def look(self):
        for c in list(self.alive):
            rc = c["p"].poll()
            if rc is None and time.time() - c["at"] < 1200:
                continue
            self.alive.remove(c)
            self.counts[rc] = self.counts.get(rc, 0) + 1
            with open(c["path"], errors="replace") as f:
                said = f.read()
            if rc is None or not {rc, None} & c["want"] or "Traceback" in said or "directly" in said:
                self.wrong.append("soak-%d ended with %s instead of %s:\n%s" % (c["n"], rc, sorted(c["want"], key=str), said[-1500:]))
                self.say(self.wrong[-1])
            else:
                os.unlink(c["path"])

    def meddle(self):
        """A person at the dashboard: one job paused for a while, or stopped."""
        jobs = [j for j in self.api("GET", "/state")["jobs"] if j["state"] != "finished"]
        self.waited = max(self.waited, len(jobs) - AT_ONCE)
        mine = {"soak-%d" % c["n"]: c for c in self.alive}
        for j in jobs:
            if j["desired"] == "paused" and self.rng.random() < 0.7:
                self.api("POST", "/jobs/%s/resume" % j["id"], {})
        jobs = [j for j in jobs if j["desired"] != "paused" and j["label"] in mine]
        if jobs and self.rng.random() < 0.3:
            j = self.rng.choice(jobs)
            what = self.rng.choice(("pause", "pause", "stop"))
            if what == "stop":
                mine[j["label"]]["want"].add(None)          # (any code will do)
            self.api("POST", "/jobs/%s/%s" % (j["id"], what), {})

    def dashboard(self, on):
        if self.stream:
            self.stream.set()
            self.stream = None
        if on:
            self.stream = gone = threading.Event()

            def read():
                try:
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(self.url + "/stream", timeout=60) as r:
                        while not gone.is_set() and r.readline():
                            pass
                except OSError:
                    pass
            threading.Thread(target=read, daemon=True).start()

    # ------------------------------------------------------------------------------------------ the numbers
    def say(self, words):
        print("%6.1f min  %s" % ((time.time() - self.t0) / 60, words), flush=True)

    def read(self):
        """The new samples, each with what lies on the disk."""
        try:
            with open(self.raw) as f:
                lines = f.read().splitlines()[self.seen:]
        except FileNotFoundError:
            return
        self.seen += len(lines)
        for s in map(json.loads, lines):
            if "error" in s or s["pid"] != self.pid:
                self.wrong.append("a sample of another coordinator, or none: %s" % {k: s.get(k) for k in ("error", "pid")})
                continue
            db = os.path.join(self.home, "state.db")
            for k, path in (("db_mb", db), ("wal_mb", db + "-wal"), ("log_mb", os.path.join(self.home, "logs", "coordinator.log"))):
                s[k] = os.path.getsize(path) / 1048576.0 if os.path.exists(path) else 0
            c = sqlite3.connect(db, timeout=20)
            for t in ("jobs", "events", "leases", "sessions", "outbox"):
                s[t] = c.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
            c.close()
            old = self.samples[-1] if self.samples else None
            s["cpu_pct"] = 100 * (s["cpu_s"] - old["cpu_s"] - s["probe_s"] + old["probe_s"]) / (s["at"] - old["at"]) if old else 0
            s["minute"], s["commands"], s["at_work"] = (s["at"] - self.t0) / 60, self.n, len(self.alive)
            self.samples.append(s)
            with open(os.path.join(self.out, "samples.jsonl"), "a") as f:
                f.write(json.dumps(s) + "\n")

    def table(self, minutes):
        print("  min  commands " + " ".join("%9s" % k for k, _ in COLUMNS))
        shown = None
        for s in self.samples:
            if shown is None or s["minute"] >= shown + minutes - 0.2 or s is self.samples[-1]:
                near = [x["cpu_pct"] for x in self.samples if s["minute"] - minutes < x["minute"] <= s["minute"]]
                print("%5.0f  %8d " % (s["minute"], s["commands"]) + " ".join("%9s" % (f % (sum(near) / len(near) if k == "cpu_pct" else s[k])) for k, f in COLUMNS))
                shown = s["minute"]
        sys.stdout.flush()

    def grew(self):
        """The middle of the second quarter of the time against that of the last one: before, caches fill."""
        n = len(self.samples) // 4
        if n < 2:
            return
        early, late = self.samples[n:2 * n], self.samples[-n:]

        def middle(rows, f):
            return sorted(f(s) for s in rows)[len(rows) // 2]
        print("\nMiddle of the second quarter -> of the last:")
        for k, f in COLUMNS:
            print(("  %-9s " + f + " -> " + f) % ((k,) + tuple(middle(rows, lambda s: s[k]) for rows in (early, late))))
        for what in ("held", "kinds"):
            for k in sorted({k for s in early + late for k in s[what]}):
                a, b = (middle(rows, lambda s: s[what].get(k, 0)) for rows in (early, late))
                if b > a * 1.05 + 3:
                    print("  %s %s: %d -> %d" % ("more kept in" if what == "held" else "more objects:", k, a, b))
        sys.stdout.flush()

    def run(self, hours):
        self.t0, self.seen = time.time(), 0
        self.start()
        end, shown, burst, asked, on, switch = self.t0 + hours * 3600, 0, 0, 0, False, 0
        try:
            while time.time() < end:
                time.sleep(1)
                self.look()
                self.read()
                now = time.time()
                if now >= switch:
                    on, switch = not on, now + min(600, hours * 900)
                    self.dashboard(on)
                if len(self.alive) < 15 and (burst or self.rng.random() < 0.1):
                    burst = burst - 1 if burst else self.rng.choice((0, 0, 0, 0, 0, 5))
                    self.spawn()
                if self.rng.random() < 0.1:
                    self.meddle()
                if now - asked > 60:
                    asked = now
                    for args in (("status",), ("status", "--json"), ("report",)):
                        p = self.loadcap(*args)
                        if p.returncode:
                            self.wrong.append("%s: %d\n%s" % (args, p.returncode, p.stdout.decode(errors="replace")[-1500:]))
                if now - shown > 900:
                    shown = now
                    self.table(15)
            self.settle()
        finally:
            for c in self.alive:
                c["p"].kill()
            self.dashboard(False)
            self.loadcap("shutdown")
        self.table(15)
        self.grew()
        print("\n%d commands, ended with %s; at most %d waited at once" % (self.n, {str(k): v for k, v in self.counts.items()}, self.waited))
        return self.wrong

    def settle(self):
        until = time.time() + 300
        while self.alive and time.time() < until:
            self.api("POST", "/resume-all", {})
            time.sleep(1)
            self.look()
        self.wrong += ["soak-%d never ended" % c["n"] for c in self.alive]
        time.sleep(self.every + 5)
        self.read()
        left = self.api("GET", "/leases")
        if left:
            self.wrong.append("places left in the queue: %s" % left)
        if not self.samples:
            self.wrong.append("not one sample came from the coordinator")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=3)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--every", type=float, default=60, help="seconds between two samples")
    ap.add_argument("--out", help="a new folder (default: a temporary one, which goes away)")
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="loadcap-soak-"))
    os.makedirs(out, exist_ok=True)
    try:
        wrong = Soak(a.seed, out, a.every).run(a.hours)
    finally:
        if not a.out:
            shutil.rmtree(out, ignore_errors=True)
    print("\n%s" % ("\n".join(["WRONG:"] + wrong) if wrong else "Nothing went wrong."))
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    main()
