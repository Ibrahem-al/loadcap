"""Harness for fanwatch (the one-JSON-line-per-reading interface). Read only: fanwatch only reads SMC keys.

    venv/bin/python tests/harness/harness_fanwatch.py [--measure SECONDS]

Checks: the JSON line format, parent death (explicit pid and real parent), a closed stdout, the source never
uses the SMC write selector, and the cost: CPU% and memory over SECONDS (default 60) at the real 5 s interval,
plus the cost of one sample (measured at a 50 ms interval).
"""
import json
import os
import re
import subprocess
import sys
import time

import psutil

HOME = os.path.expanduser("~/.loadcap")
FW = os.environ.get("LOADCAP_FANWATCH") or os.path.join(HOME, "sleepwatch", "fanwatch")   # a candidate build to test
SRC = os.path.join(HOME, "sleepwatch", "fanwatch.swift")
bad = 0


def check(name, ok, detail=""):
    global bad
    bad += 0 if ok else 1
    print("%s  %s %s" % ("PASS" if ok else "FAIL", name, detail))


def wait_gone(p, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if p.poll() is not None:
            return True
        time.sleep(0.05)
    return False


def valid_line(s):
    try:
        d = json.loads(s)
    except ValueError:
        return False, "not JSON: %r" % s[:120]
    if not isinstance(d.get("ts"), (int, float)) or abs(d["ts"] - time.time()) > 30:
        return False, "ts %r" % d.get("ts")
    if d.get("thermal") not in ("nominal", "fair", "serious", "critical"):
        return False, "thermal %r" % d.get("thermal")
    fans = d.get("fans")
    if not isinstance(fans, list):
        return False, "fans %r" % fans
    for f in fans:
        if set(f) != {"rpm", "min", "max"} or not all(isinstance(v, int) and v >= 0 for v in f.values()):
            return False, "fan %r" % f
    # item 118: "ok" (every fan the SMC reports was read) and "fans_known" (FNum), so a fanless Mac (fans_known 0,
    # ok true) differs from failed reads (ok false)
    if not isinstance(d.get("ok"), bool) or not isinstance(d.get("fans_known"), int) or isinstance(d.get("fans_known"), bool):
        return False, "ok %r fans_known %r" % (d.get("ok"), d.get("fans_known"))
    if d["ok"] and d["fans_known"] != len(fans):
        return False, "ok but %d of %d fans" % (len(fans), d["fans_known"])
    if d.get("error") and d["ok"]:
        return False, "error with ok true"
    return True, s.strip()


def main():
    secs = 60.0
    if "--measure" in sys.argv:
        secs = float(sys.argv[sys.argv.index("--measure") + 1])
    check("fanwatch binary exists and is newer than its source",
          os.path.exists(FW) and os.path.getmtime(FW) >= os.path.getmtime(SRC))
    src = open(SRC).read()
    sels = re.findall(r"data8\s*=\s*(\w+)", src)
    check("118: a failed FNum read is not 'no fans': FNum is asked again at each sample until it is read",
          "?? 0" not in src.split("func sample()")[0].split("var fanCount")[-1] and "knowFans()" in src.split("func sample()")[1][:200])
    check("source sets only the read selectors (5 read key, 9 key info), never 6 (write)",
          sels and set(sels) <= {"SMC_READ_KEY", "SMC_GET_KEY_INFO"} and "UInt8 = 5" in src and "UInt8 = 9" in src
          and not re.search(r"data8\s*=\s*6", src), str(sels))

    # --once: one valid line, exit 0
    r = subprocess.run([FW, "--once"], capture_output=True, text=True, timeout=10)
    ok, det = valid_line(r.stdout)
    check("--once prints one valid JSON line and exits 0", r.returncode == 0 and r.stdout.count("\n") == 1 and ok, det)
    nfans = len(json.loads(r.stdout)["fans"]) if ok else 0

    # explicit parent pid: lines every interval, exits within ~1 s when that process dies
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    fw = subprocess.Popen([FW, str(sleeper.pid), "--interval", "0.2"], stdout=subprocess.PIPE, text=True)
    lines = [fw.stdout.readline() for _ in range(5)]
    oks = [valid_line(x)[0] for x in lines]
    check("streaming: 5 consecutive valid lines at --interval 0.2", all(oks), str(oks))
    sleeper.kill()
    sleeper.wait()
    t0 = time.time()
    gone = wait_gone(fw, 3)
    check("exits when the parent pid given on the command line dies (within 1 s)", gone and time.time() - t0 < 1.0,
          "%.2fs" % (time.time() - t0))
    if not gone:
        fw.kill()

    # the real parent dies (no pid argument): an intermediate process starts fanwatch, then exits
    code = ("import subprocess,sys,time; p=subprocess.Popen([%r,'--interval','0.2'],stdout=subprocess.DEVNULL); "
            "print(p.pid, flush=True); time.sleep(0.5)" % FW)
    mid = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    pid = int(mid.stdout.split()[0])
    t0 = time.time()
    while time.time() - t0 < 3 and psutil.pid_exists(pid):
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.NoSuchProcess:
            break
        time.sleep(0.05)
    alive = psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    check("exits when its real parent exits (no pid argument)", not alive, "%.2fs" % (time.time() - t0))
    if alive:
        os.kill(pid, 9)

    # stdout closed by the reader: exits at the next write
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    fw = subprocess.Popen([FW, str(sleeper.pid), "--interval", "0.2"], stdout=subprocess.PIPE)
    fw.stdout.readline()
    fw.stdout.close()
    check("exits when its stdout is closed", wait_gone(fw, 3))
    if fw.poll() is None:
        fw.kill()
    sleeper.kill()
    sleeper.wait()

    # item 146: a failed SMC open is retried with backoff (it recovers by itself), and after continuous failure
    # (--fail-exit, 5 min by default) the helper exits so the coordinator starts a fresh one
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    fw = subprocess.Popen([FW, str(sleeper.pid), "--interval", "0.1", "--test-smc-fail", "3"], stdout=subprocess.PIPE, text=True)
    got = []
    for _ in range(40):
        x = fw.stdout.readline()
        if not x:
            break
        try:
            got.append(json.loads(x))
        except ValueError:
            got.append({})
    fw.kill()
    fw.wait()
    bad_n = sum(1 for d in got if d.get("error") == "smc unavailable")
    healed = [d for d in got if d.get("ok") is True and not d.get("error")]
    check("146: the first SMC opens fail -> 'smc unavailable' lines, then it reopens by itself (backoff) and reads again",
          got and got[0].get("error") == "smc unavailable" and bad_n >= 3 and healed and valid_line(json.dumps(healed[0]))[0],
          "%d unavailable, %d ok of %d" % (bad_n, len(healed), len(got)))
    t0 = time.time()
    fw = subprocess.Popen([FW, str(sleeper.pid), "--interval", "0.1", "--test-smc-fail", "-1", "--fail-exit", "1.5"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = fw.communicate(timeout=10)
    lines = [json.loads(x) for x in out.splitlines() if x.strip()]
    check("146: SMC unavailable continuously for --fail-exit seconds -> exits (status 3) so it is started again",
          fw.returncode == 3 and 1.4 <= time.time() - t0 < 4 and lines and all(d.get("ok") is False for d in lines),
          "rc %s after %.1f s, %d lines" % (fw.returncode, time.time() - t0, len(lines)))
    src = open(SRC).read()
    check("146: the default continuous-failure limit is 5 minutes", re.search(r"var failExit: Double = 300\b", src) is not None)
    sleeper.kill()
    sleeper.wait()

    # cost of one sample: 50 ms interval for 10 s
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    fw = subprocess.Popen([FW, str(sleeper.pid), "--interval", "0.05"], stdout=subprocess.PIPE)
    fw.stdout.readline()
    pp = psutil.Process(fw.pid)
    c0, t0, n = sum(pp.cpu_times()[:2]), time.time(), 0
    while time.time() - t0 < 10:
        fw.stdout.readline()
        n += 1
    c1, t1 = sum(pp.cpu_times()[:2]), time.time()
    per = (c1 - c0) / max(1, n)
    print("INFO  one sample (%d fans): %.3f ms CPU (%d samples in %.1f s)" % (nfans, per * 1e3, n, t1 - t0))
    fw.kill()
    fw.wait()
    sleeper.kill()
    sleeper.wait()

    # the real thing: default 5 s interval for `secs`
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(100000)"])
    fw = subprocess.Popen([FW, str(sleeper.pid)], stdout=subprocess.PIPE)
    first_ok = valid_line(fw.stdout.readline())[0]
    pp = psutil.Process(fw.pid)
    c0, t0 = sum(pp.cpu_times()[:2]), time.time()
    n = 0
    while time.time() - t0 < secs:
        fw.stdout.readline()
        n += 1
    c1, t1 = sum(pp.cpu_times()[:2]), time.time()
    mem = pp.memory_info()
    try:
        foot = pp.memory_full_info().uss
    except Exception:
        foot = None
    pct = 100.0 * (c1 - c0) / (t1 - t0)
    print("INFO  default interval: %d lines in %.1f s, CPU %.4f s total = %.4f%% of one core, RSS %.1f MB%s"
          % (n, t1 - t0, c1 - c0, pct, mem.rss / 2 ** 20,
             (", USS %.1f MB" % (foot / 2 ** 20)) if foot is not None else ""))
    check("default interval: one line about every 5 s", first_ok and abs((t1 - t0) / max(1, n) - 5) < 0.6,
          "%.2f s per line" % ((t1 - t0) / max(1, n)))
    check("CPU well under 0.5% of one core (<0.05%)", pct < 0.05, "%.4f%%" % pct)
    check("resident memory under 16 MB", mem.rss < 16 * 2 ** 20, "%.1f MB" % (mem.rss / 2 ** 20))
    fw.kill()
    fw.wait()
    sleeper.kill()
    sleeper.wait()
    print("FAILED (%d)" % bad if bad else "ALL PASS")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
