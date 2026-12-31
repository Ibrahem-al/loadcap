#!/usr/bin/env python3
"""Vitest's "Failed to start forks worker" / "Timeout waiting for worker to respond": when it comes, what the reports say then, what helps.

    python3 bench/messages/vitest-start.py stopped|load|memory|runs [vitest version]      # Linux, about 10 to 25 minutes; keeps every core busy
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

part, version = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "latest"
work = Path(tempfile.mkdtemp())
os.chdir(str(work))
FILES = 12
(work / "package.json").write_text('{"type": "module", "private": true}')
subprocess.run(["npm", "install", "--no-audit", "--no-fund", "--silent", "vitest@" + version, "jsdom"], check=True)
print("vitest", json.loads(Path("node_modules/vitest/package.json").read_text())["version"], "node", subprocess.check_output(["node", "-v"]).decode().strip(), "cores", os.cpu_count(), flush=True)
for i in range(FILES):
    (work / ("f%d.test.js" % i)).write_text("import { expect, test } from 'vitest'\ntest('t%d', () => expect(document.body).toBeTruthy())\n" % i)
(work / "vitest.config.js").write_text("export default { test: { environment: 'jsdom', testTimeout: 120000, hookTimeout: 120000 } }\n")
ENV = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "CI")}
VITEST = ["node_modules/.bin/vitest", "run", "--reporter=default", "--reporter=json", "--outputFile=out.json"]


def tail(text, words=("Error:", "Caused", "Test Files", "Tests ", "Errors", "Duration", "Unhandled", "PEAK")):
    return [x.strip()[:260] for x in text.splitlines() if any(w in x for w in words)][-14:]


def one(label, extra=(), before=(), wait=600):
    Path("out.json").unlink() if Path("out.json").exists() else None
    t = time.time()
    p = subprocess.Popen(list(before) + VITEST + list(extra), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, env=dict(ENV, NO_COLOR="1"))
    try:
        out = p.communicate(timeout=wait)[0]
    except subprocess.TimeoutExpired:
        p.kill()
        out = p.communicate()[0] + "\n(ended by us)"
    r = json.loads(Path("out.json").read_text()) if Path("out.json").exists() else {}
    print("\n#", label, *extra)
    print(json.dumps({"exit": p.returncode, "seconds": round(time.time() - t, 1), "worker errors": out.count("Failed to start"), "timeouts starting": out.count("Timeout starting"),
                      "json": {k: r.get(k) for k in ("success", "numTotalTestSuites", "numPassedTests", "numFailedTests", "numTotalTests")}, "files in json": len(r.get("testResults", []))}))
    print("\n".join(tail(out)), flush=True)
    return out


def children(pid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], stdout=subprocess.PIPE, universal_newlines=True).stdout
    return [(int(x.split()[0]), x.split(None, 2)[2]) for x in out.splitlines() if x.split()[1] == str(pid)]


one("quiet computer")
if part == "stopped":           # a worker that gets no time at all: stopped at once after its start
    for extra in ([], ["--reporter=junit", "--outputFile=junit.xml"], ["--dangerouslyIgnoreUnhandledErrors"]):
        p = subprocess.Popen((VITEST[:3] if extra else VITEST) + extra, stdout=open("log.txt", "w"), stderr=subprocess.STDOUT, env=dict(ENV, NO_COLOR="1"))
        victim, t = None, time.time()
        while victim is None and time.time() - t < 20 and p.poll() is None:
            for pid, args in children(p.pid):
                if "workers/" in args or "forks" in args:
                    os.kill(pid, signal.SIGSTOP)
                    victim = pid
                    break
            time.sleep(0.005)
        print("\n#", " ".join(extra), "stopped worker", victim, "after", round(time.time() - t, 2), "s")
        try:
            p.wait(240)
        except subprocess.TimeoutExpired:
            print("still running after 240 s")
            p.kill()
        r = json.loads(Path("out.json").read_text()) if Path("out.json").exists() else {}
        print("exit", p.returncode, "seconds", round(time.time() - t, 1), json.dumps({k: v for k, v in r.items() if k != "testResults" and not isinstance(v, dict)}), "files in json", len(r.get("testResults", [])))
        print(Path("log.txt").read_text()[-3500:], flush=True)
        if extra:
            print(Path("junit.xml").read_text()[:600] if Path("junit.xml").exists() else "no junit.xml")
        try:
            os.kill(victim, signal.SIGKILL)
        except (OSError, TypeError):
            pass
elif part == "load":
    for hogs in (50, 200, 300):
        busy = [subprocess.Popen(["sh", "-c", "while :; do :; done"]) for _ in range(hogs)]
        try:
            time.sleep(3)
            print("\n#### %d busy processes, load %s" % (hogs, open("/proc/loadavg").read().split()[0]))
            one("%d busy" % hogs)
            if hogs == 300:
                one("%d busy" % hogs, ["--environment=node"])
                one("%d busy" % hogs, ["--maxWorkers=1"])
                one("%d busy" % hogs, ["--pool=threads"])
                one("%d busy" % hogs, ["--no-isolate"])
        finally:
            for b in busy:
                b.kill()
            for b in busy:
                b.wait()
elif part == "memory":         # idle cores, but not enough memory: the kernel holds the run back above MemoryHigh and swaps
    subprocess.run("sudo swapoff -a; sudo fallocate -l 6G /swapfile2 && sudo chmod 600 /swapfile2 && sudo mkswap /swapfile2 && sudo swapon /swapfile2; cat /proc/swaps", shell=True)
    report = 'cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup); "$@"; r=$?; echo "PEAK MB $(($(cat $cg/memory.peak) / 1048576)) held back $(grep "^high" $cg/memory.events) swap out $(grep ^pswpout $cg/memory.stat)"; exit $r'
    for high in (4000, 300, 200, 150, 100):
        before = ["sudo", "systemd-run", "--scope", "--quiet", "--uid=%d" % os.getuid(), "-p", "MemoryHigh=%dM" % high, "env", "HOME=" + ENV["HOME"], "PATH=" + ENV["PATH"], "sh", "-c", report, "sh"]
        one("at most %d MB, the rest is swapped" % high, before=before, wait=500)
        if high < 200:
            one("the same", ["--maxWorkers=1"], before=before, wait=500)
elif part == "runs":           # several runs of the same small suite at once, as from several worktrees
    for runs, extra in ((4, []), (8, []), (16, []), (16, ["--maxWorkers=1"]), (32, [])):
        t = time.time()
        ps = [subprocess.Popen(VITEST[:3] + extra, stdout=open("run%d.txt" % i, "w"), stderr=subprocess.STDOUT, env=dict(ENV, NO_COLOR="1")) for i in range(runs)]
        for p in ps:
            p.wait()
        outs = [Path("run%d.txt" % i).read_text() for i in range(runs)]
        print("%d runs at once %s: %.1f s, failed %d, with worker errors %d, files that never ran %d" % (runs, " ".join(extra), time.time() - t, sum(p.returncode != 0 for p in ps), sum("Failed to start" in o for o in outs), sum(o.count("Failed to start") for o in outs)), flush=True)
    t = time.time()
    print("16 runs one after the other: failed", sum(subprocess.run(VITEST[:3], stdout=subprocess.DEVNULL, env=ENV).returncode != 0 for _ in range(16)), "in %.1f s" % (time.time() - t))
