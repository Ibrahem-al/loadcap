"""Benchmark of the case loadcap exists for: jobs that together need more memory than the machine has.

    python bench/oversubscribed.py --scenario vscode --work /path/with/room --order at-once,loadcap --yes-overload-this-machine

The same N jobs are started at once, then the same N jobs through `loadcap run` against an isolated
coordinator (temp home, port 7880). THIS OVERLOADS THE MACHINE ON PURPOSE: the "at once" side swaps and has
jobs killed by the kernel's out-of-memory killer. Run it on a throwaway machine, as
.github/workflows/bench-oversubscribed.yml does; on macOS it runs on a CI runner only.

Modes: `solo` (one job alone, for reference), `at-once`, `loadcap` (each job declares its measured size with
--cpu/--ram) and `loadcap-default` (plain `loadcap run -- cmd`: the default 2 cores and 2 GB, whatever the job
really needs). Everything is read from the kernel's own counters: /proc on Linux, machine_macos.py on macOS.
On macOS a small command is also started every second, to see whether the machine is still usable (Probe).
Method and limits: docs/benchmark.md.
"""
import argparse
import ctypes
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORKLOAD = os.path.join(HERE, "workload.py")
GB = 1024.0 ** 3
MAC = platform.system() == "Darwin"
if MAC:
    import machine_macos as mac


def synthetic(ram_gb):
    return [sys.executable, WORKLOAD, "--ram-gb", str(ram_gb), "--cpus", "2", "--seconds", "20"]


# cpu / ram: what each job declares to loadcap. For the real builds: the solo run's mean cores rounded to a whole
# core, and its peak RAM rounded up to the next 0.5 GB. {dir} is the job's own checkout.
SCENARIOS = {
    "synthetic-17gb": {"jobs": 6, "cpu": 2, "ram": 2.75, "argv": synthetic(2.75)},
    "synthetic-24gb": {"jobs": 6, "cpu": 2, "ram": 4, "argv": synthetic(4)},
    # `pnpm run build` of Grafana 13.4.1 (production frontend build)
    "grafana": {"jobs": 6, "cpu": 3, "ram": 4.5, "argv": ["pnpm", "run", "build"]},
    # macOS runners have 3 cores and 7 GB. These jobs read their memory all the time, and do a fixed amount of work.
    "macos-synthetic": {"jobs": 5, "cpu": 1, "ram": 1.5, "argv": [
        sys.executable, WORKLOAD, "--ram-gb", "1.5", "--fill", "half-random", "--passes", "20"]},
    # `yarn build` of Excalidraw 0.18.1. Alone: 2.52 GB, 2.6 cores. Declared as 2.5 GB, not rounded up to 3: an idle
    # runner has 3.8-4.9 GB free and loadcap keeps 1.5 GB of it, so a 3 GB job might never be let in.
    "macos-excalidraw": {"jobs": 4, "cpu": 3, "ram": 2.5, "clean": ["excalidraw-app/build"], "argv": ["yarn", "build"]},
    # Grafana's build again. Alone: 3.74 GB, 3 cores. At that size loadcap never lets it in here (docs/benchmark.md).
    "macos-grafana": {"jobs": 3, "cpu": 3, "ram": 4, "argv": ["pnpm", "run", "build"]},
    # the type-check of VS Code 1.151.1
    "vscode": {"jobs": 4, "cpu": 3, "ram": 7.5, "argv": ["pnpm", "run", "typecheck-client"]},
}
# Sets its own OOM score, notes when it started, then becomes the command. The jobs get the highest score in
# every mode, so that the kernel kills a job and not the CI runner's agent.
# (macOS has no such score, and its `date` no fractions of a second.)
LAUNCH = ('shift; [ -z "$1" ] || perl -MTime::HiRes=time -e "print time" > "$1"; shift; exec "$@"' if MAC else
          'echo "$1" > /proc/self/oom_score_adj; [ -z "$2" ] || date +%s.%N > "$2"; shift 2; exec "$@"')
JOB_OOM, NORMAL_OOM = 1000, 500         # 500 is what a GitHub Actions step has


def launcher(adj, argv, stamp=""):
    return ["sh", "-c", LAUNCH, "sh", str(adj), stamp] + argv


def meminfo():
    with open("/proc/meminfo") as f:
        return {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in f)}


def vmstat():
    with open("/proc/vmstat") as f:
        d = dict(line.split() for line in f)
    return {k: int(d.get(k, 0)) for k in ("pgmajfault", "pswpin", "pswpout", "oom_kill")}


def psi():
    """{"some": (avg10 in %, total stalled seconds), "full": ...} from /proc/pressure/memory."""
    with open("/proc/pressure/memory") as f:
        return {m.group(1): (float(m.group(2)), int(m.group(3)) / 1e6)
                for m in re.finditer(r"(some|full) avg10=([\d.]+).*?total=(\d+)", f.read())}


def cpu_busy_s():
    t = psutil.cpu_times()
    return t.user + t.nice + t.system + getattr(t, "irq", 0) + getattr(t, "softirq", 0)      # (no irq times on macOS)


def sudo(*cmd):
    return subprocess.run(["sudo", "-n"] + list(cmd), capture_output=True, text=True)


def reset_machine():
    """The same start for every run: empty page cache, empty swap."""
    os.sync()
    sudo("sh", "-c", "echo 3 > /proc/sys/vm/drop_caches").check_returncode()
    with open("/proc/swaps") as f:      # by name: `swapon -a` turns on only what fstab lists, and not every image lists it
        swaps = [line.split()[0] for line in f.readlines()[1:]]
    before = meminfo()["SwapTotal"]
    for path in swaps:
        sudo("swapoff", path).check_returncode()
        sudo("swapon", path).check_returncode()
    if meminfo()["SwapTotal"] != before:
        sys.exit("the swap is not what it was before the reset")
    sudo("dmesg", "--clear")
    time.sleep(5)


def protect_self():
    """The sampler must keep running while the machine thrashes: never swapped out, never the OOM victim."""
    sudo("prlimit", "--memlock=unlimited:unlimited", "--pid", str(os.getpid()))
    ok = ctypes.CDLL(None).mlockall(3) == 0         # MCL_CURRENT | MCL_FUTURE
    ok &= sudo("choom", "-n", "-900", "-p", str(os.getpid())).returncode == 0
    return ok


def own_cgroup():
    """Leave the CI agent's systemd service for a control group of our own, without limits. systemd stops a
    whole service when the kernel OOM-kills any process in it (OOMPolicy=stop), so the first killed job would
    take the CI runner down with it: an effect of where the jobs run, not of the memory they need."""
    return sudo("sh", "-c", "mkdir -p /sys/fs/cgroup/loadcap-bench && echo %d > /sys/fs/cgroup/loadcap-bench/cgroup.procs"
                % os.getpid()).returncode == 0


class Probe(threading.Thread):
    """Is the machine still usable? Every second, start a shell that lists a folder and reads a 1 MB file, and
    note how long that took. The next one starts a second after the last one started, or when that one is done."""

    def __init__(self, work):
        threading.Thread.__init__(self, daemon=True)
        self.path, self.stop_ev, self.rows = os.path.join(work, "probe.bin"), threading.Event(), []
        if not os.path.exists(self.path):
            with open(self.path, "wb") as f:
                f.write(os.urandom(1 << 20))
        self.t0 = time.time()

    def once(self):
        t = time.time()
        subprocess.run(["/bin/sh", "-c", 'ls -l / > /dev/null; cat "$1" > /dev/null', "sh", self.path])
        return time.time() - t

    def run(self):
        while not self.stop_ev.is_set():
            t = time.time()
            self.rows.append((round(t - self.t0, 2), round(self.once(), 4)))
            self.stop_ev.wait(max(0.0, 1.0 - (time.time() - t)))

    def result(self):
        v = sorted(x[1] for x in self.rows)
        return {"probes": len(v), "median_ms": round(1000 * v[len(v) // 2], 1), "p95_ms": round(1000 * v[math.ceil(0.95 * len(v)) - 1], 1),
                "worst_ms": round(1000 * v[-1], 1), "over_1s": sum(x > 1 for x in v),
                "seconds_in_probes_over_1s": round(sum(x for x in v if x > 1), 1), "rows": self.rows}


class Sampler(threading.Thread):
    EVERY = 0.25

    def __init__(self, running):
        threading.Thread.__init__(self, daemon=True)
        self.running, self.stop_ev, self.rows = running, threading.Event(), []
        self.t0 = time.time()

    def run(self):
        while True:
            if MAC:
                self.rows.append((time.time() - self.t0,) + mac.sample() + (self.running(),))
                if self.stop_ev.wait(self.EVERY):
                    return
                continue
            m, p = meminfo(), psi()
            self.rows.append((time.time() - self.t0, (m["MemTotal"] - m["MemAvailable"]) / GB,
                              (m["SwapTotal"] - m["SwapFree"]) / GB, p["some"][0], p["full"][0], self.running()))
            if self.stop_ev.wait(self.EVERY):
                return


class Coordinator(object):
    """A fresh isolated coordinator with default settings."""

    def __init__(self, port):
        self.port, self.home = port, tempfile.mkdtemp(prefix="loadcap-bench-")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("LOADCAP_")}
        self.env.update(LOADCAP_HOME=self.home, LOADCAP_PORT=str(port),
                        PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
        self.log = open(os.path.join(self.home, "coordinator.log"), "ab")
        self.proc = subprocess.Popen(launcher(NORMAL_OOM, [sys.executable, "-m", "loadcap.server"]), cwd=ROOT,
                                     env=self.env, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(80):
            try:
                self.get("/health")
                break
            except OSError:
                time.sleep(0.25)
        self.settings = json.loads(self.get("/settings"))

    def get(self, path):
        return urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5).read()

    def close(self):
        """Stop it -> its event log."""
        self.proc.terminate()
        self.proc.wait(timeout=30)
        self.log.close()
        db = sqlite3.connect(os.path.join(self.home, "state.db"))
        db.row_factory = sqlite3.Row
        events = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY rowid")]
        db.close()
        shutil.rmtree(self.home, ignore_errors=True)
        return events


def kill_tree(p):
    try:
        victims = psutil.Process(p.pid).children(recursive=True) + [psutil.Process(p.pid)]
    except psutil.Error:
        return
    for v in victims:
        try:
            v.kill()
        except psutil.Error:
            pass


def tree_footprint_gb(pid):
    """macOS: the private memory of a job's processes, as loadcap itself measures it."""
    from loadcap.core.procs import proc_footprint
    try:
        p = psutil.Process(pid)
        return sum(proc_footprint(x.pid) or 0 for x in [p] + p.children(recursive=True)) / GB
    except psutil.Error:
        return 0.0


def batch(sc, which, mode, env, work, deadline, live=None):
    """Start the jobs numbered in `which` together and wait for all of them -> one record per job."""
    jobs, procs = live if live is not None else [], []
    logs = tempfile.mkdtemp(prefix="logs-", dir=work)
    peak, looked = 0.0, 0.0
    for i in which:
        cwd = os.path.join(work, "job%d" % i)
        os.makedirs(cwd, exist_ok=True)
        stamp = os.path.join(logs, "%d.start" % i)
        argv = launcher(JOB_OOM, sc["argv"], stamp)
        if mode.startswith("loadcap"):
            size = ["--cpu", str(sc["cpu"]), "--ram", str(sc["ram"])] if mode == "loadcap" else []
            argv = launcher(NORMAL_OOM, [sys.executable, "-m", "loadcap", "run"] + size +
                            ["--label", "bench job %d" % i, "--"] + argv)
        out = open(os.path.join(logs, "%d.log" % i), "wb")
        jobs.append({"job": i, "asked_at": time.time(), "exit": None, "timed_out": False, "_stamp": stamp, "_log": out.name})
        procs.append(subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT))
        out.close()
    while any(j["exit"] is None for j in jobs):
        for j, p in zip(jobs, procs):
            if j["exit"] is None and p.poll() is not None:
                j["exit"], j["ended_at"] = p.returncode, time.time()
        if MAC and mode == "solo" and time.time() - looked > 0.5:
            peak, looked = max(peak, tree_footprint_gb(procs[0].pid)), time.time()
        disk_low = MAC and mac.disk_free_gb() < mac.MIN_DISK_GB
        if time.time() > deadline or (disk_low and deadline != float("inf")):
            for j, p in zip(jobs, procs):
                if j["exit"] is None:
                    j["timed_out"] = True
                    if disk_low:
                        j["given_up_because"] = "disk almost full"
                    kill_tree(p)
            deadline = float("inf")
        time.sleep(0.05)
    for j in jobs:
        try:
            with open(j["_stamp"]) as f:
                j["started_at"] = float(f.read())
        except (OSError, ValueError):
            j["started_at"] = None          # it never ran
        with open(j.pop("_log"), errors="replace") as f:
            text = f.read()
        if j["exit"] != 0:
            j["output_tail"] = text[-600:]
        if peak:
            j["peak_footprint_gb"] = round(peak, 2)
    shutil.rmtree(logs, ignore_errors=True)
    return jobs


def run_mode_macos(sc, mode, a):
    mac.reset()
    probe = Probe(a.work)
    idle = sorted(probe.once() for _ in range(9))
    before = mac.state()
    coord = Coordinator(a.port) if mode.startswith("loadcap") else None
    env = coord.env if coord else {k: v for k, v in os.environ.items() if not k.startswith("LOADCAP_")}
    which = [0] if mode == "solo" else list(range(sc["jobs"]))
    reports, c0, busy0, live = mac.jetsam_reports(), mac.counters(), cpu_busy_s(), []
    s = Sampler(lambda: sum(1 for j in list(live) if j["exit"] is None and os.path.exists(j["_stamp"])))
    probe.t0 = s.t0 = t0 = time.time()
    s.start()
    probe.start()
    jobs = batch(sc, which, mode, env, a.work, t0 + a.timeout, live)
    wall = time.time() - t0
    s.stop_ev.set()
    probe.stop_ev.set()
    s.join()
    probe.join()
    c1, busy1 = mac.counters(), cpu_busy_s()
    retries, left, all_done = start_failed_again(sc, mode, a, env, jobs, t0, wall)
    tidy(jobs, t0)
    out = {"mode": mode, "jobs": len(which), "wall_s": round(wall, 1),
           "jobs_ok": sum(j["exit"] == 0 for j in jobs), "jobs_failed": sum(j["exit"] != 0 for j in jobs),
           "timed_out": sum(j["timed_out"] for j in jobs),
           "wall_until_all_succeeded_s": all_done, "retries": retries, "still_failing_after_retries": left,
           "before": before, "probe_idle_median_ms": round(1000 * idle[4], 1), "probe": probe.result(),
           "cpu_busy_core_s": round(busy1 - busy0, 1), "max_jobs_at_once": max(r[-1] for r in s.rows),
           "longest_sampling_gap_s": round(max([b[0] - x[0] for x, b in zip(s.rows, s.rows[1:])] or [0]), 2),
           "job_records": jobs,
           "series": {"columns": mac.COLUMNS, "rows": [[round(x, 2) for x in r] for r in s.rows[::4]]}}
    out.update(mac.summary(s.rows, c0, c1))
    if mode != "solo":
        out["kernel_log"] = mac.kernel_kills(t0)
        out["new_jetsam_reports"] = len(mac.jetsam_reports() - reports)
    if coord:
        finish(coord, out, t0)
    return out


def finish(coord, out, t0):
    out["loadcap_settings"] = coord.settings
    out["loadcap_events"] = [{"t_s": round(e["created_at"] - t0, 1), "level": e["level"], "text": e["msg"]}
                             for e in coord.close()]


def start_failed_again(sc, mode, a, env, jobs, t0, wall):
    """What the user still has to do: start the jobs that failed again, together and in the same mode."""
    retries, left = [], [j["job"] for j in jobs if j["exit"] != 0]
    while left and len(retries) < a.retries and mode != "solo" and time.time() < t0 + a.total_timeout - 5:
        r0 = time.time()
        again = batch(sc, left, mode, env, a.work, min(r0 + a.timeout, t0 + a.total_timeout))
        retries.append({"jobs": left, "wall_s": round(time.time() - r0, 1), "exit_codes": [j["exit"] for j in again],
                        "timed_out": sum(j["timed_out"] for j in again)})
        left = [j["job"] for j in again if j["exit"] != 0]
    return retries, left, round(wall + sum(r["wall_s"] for r in retries), 1) if not left else None


def tidy(jobs, t0):
    """Times of the job records as seconds since the start of the batch."""
    for j in jobs:
        for k in ("asked_at", "started_at", "ended_at"):
            j[k.replace("_at", "_s")] = round(j[k] - t0, 1) if j.get(k) else None
            j.pop(k, None)
        j.pop("_stamp")


def run_mode(sc, mode, a):
    for i in range(sc["jobs"]):             # what an earlier build left behind that would make the next one shorter
        for path in sc.get("clean", []):
            shutil.rmtree(os.path.join(a.work, "job%d" % i, path), ignore_errors=True)
    if MAC:
        return run_mode_macos(sc, mode, a)
    reset_machine()
    coord = Coordinator(a.port) if mode.startswith("loadcap") else None
    env = coord.env if coord else {k: v for k, v in os.environ.items() if not k.startswith("LOADCAP_")}
    which = [0] if mode == "solo" else list(range(sc["jobs"]))
    m0, v0, p0, c0 = meminfo(), vmstat(), psi(), cpu_busy_s()
    live = []

    def running():
        """Jobs whose command has started (see LAUNCH) and that have not ended."""
        return sum(1 for j in list(live) if j["exit"] is None and os.path.exists(j["_stamp"]))
    s = Sampler(running)
    s.start()
    t0 = time.time()
    jobs = batch(sc, which, mode, env, a.work, t0 + a.timeout, live)
    wall = time.time() - t0
    s.stop_ev.set()
    s.join()
    v1, p1, c1 = vmstat(), psi(), cpu_busy_s()
    killed = re.findall(r"Out of memory: Killed process \d+ \(([^)]*)\)", sudo("dmesg").stdout)
    retries, left, all_done = start_failed_again(sc, mode, a, env, jobs, t0, wall)
    tidy(jobs, t0)
    rows = s.rows
    out = {
        "mode": mode, "jobs": len(which), "wall_s": round(wall, 1),
        "jobs_ok": sum(j["exit"] == 0 for j in jobs), "jobs_failed": sum(j["exit"] != 0 for j in jobs),
        "oom_kills": v1["oom_kill"] - v0["oom_kill"], "oom_killed_processes": killed,
        "timed_out": sum(j["timed_out"] for j in jobs),
        "wall_until_all_succeeded_s": all_done, "retries": retries, "still_failing_after_retries": left,
        "swap_total_gb": round(m0["SwapTotal"] / GB, 2), "ram_in_use_before_gb": round((m0["MemTotal"] - m0["MemAvailable"]) / GB, 2),
        "peak_ram_in_use_gb": round(max(r[1] for r in rows), 2),
        "peak_swap_gb": round(max(r[2] for r in rows), 2),
        "swapped_out_gb": round((v1["pswpout"] - v0["pswpout"]) * 4096 / GB, 2),
        "swapped_in_gb": round((v1["pswpin"] - v0["pswpin"]) * 4096 / GB, 2),
        "major_faults": v1["pgmajfault"] - v0["pgmajfault"],
        "psi_some_s": round(p1["some"][1] - p0["some"][1], 1), "psi_full_s": round(p1["full"][1] - p0["full"][1], 1),
        "psi_some_peak_avg10_pct": max(r[3] for r in rows), "psi_full_peak_avg10_pct": max(r[4] for r in rows),
        "cpu_busy_core_s": round(c1 - c0, 1), "max_jobs_at_once": max(r[5] for r in rows),
        "longest_sampling_gap_s": round(max([b[0] - x[0] for x, b in zip(rows, rows[1:])] or [0]), 2),
        "job_records": jobs,
        "series": {"columns": ["t_s", "ram_in_use_gb", "swap_gb", "psi_some_avg10", "psi_full_avg10", "jobs_running"],
                   "rows": [[round(x, 2) for x in r] for r in rows[::4]]},
    }
    if coord:
        finish(coord, out, t0)
    return out


def machine():
    if MAC:
        return mac.machine()
    m = meminfo()
    with open("/proc/cpuinfo") as f:
        cpu = re.search(r"model name\s*:\s*(.*)", f.read())
    return {"os": platform.platform(), "cpu": cpu.group(1) if cpu else None, "logical_cores": psutil.cpu_count(),
            "ram_total_gb": round(m["MemTotal"] / GB, 2), "swap_total_gb": round(m["SwapTotal"] / GB, 2),
            "python": platform.python_version(), "runner_image": os.environ.get("ImageOS"),
            "runner_image_version": os.environ.get("ImageVersion"),
            "vm": {k: open("/proc/sys/vm/" + k).read().strip() for k in ("swappiness", "overcommit_memory")}}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), required=True)
    ap.add_argument("--order", default="solo,at-once,loadcap", help="modes to run, in this order")
    ap.add_argument("--work", required=True, help="folder with one checkout per job: job0, job1, ... (created empty if missing)")
    ap.add_argument("--out", default="", help="result file (default: bench/results/oversubscribed-<scenario>-<time>.json)")
    ap.add_argument("--port", type=int, default=7880)
    ap.add_argument("--timeout", type=float, default=360, help="seconds before a batch is given up on")
    ap.add_argument("--total-timeout", type=float, default=480, help="the same for one mode, with all its retries")
    ap.add_argument("--retries", type=int, default=3, help="how often jobs that failed are started again")
    ap.add_argument("--repetition", type=int, default=1, help="recorded in the result")
    ap.add_argument("--note", default="", help="recorded in the result")
    ap.add_argument("--yes-overload-this-machine", action="store_true")
    a = ap.parse_args()
    if platform.system() not in ("Linux", "Darwin"):
        sys.exit("refusing: this measures through /proc (Linux) or Mach (macOS)")
    if MAC and os.environ.get("GITHUB_ACTIONS") != "true" and set(a.order.split(",")) != {"solo"}:
        sys.exit("refusing: this overloads the machine on purpose. On macOS it runs on a GitHub Actions runner only; "
                 "`--order solo` (one job) runs anywhere")
    if not a.yes_overload_this_machine:
        sys.exit("refusing: this makes the machine swap and run out of memory. On a throwaway machine, "
                 "add --yes-overload-this-machine")
    if a.port == 7777:
        sys.exit("refusing: 7777 is the default coordinator port; the benchmark uses its own instance")
    if sudo("true").returncode:
        sys.exit("needs passwordless sudo (to empty the page cache and swap between runs)")
    a.work = os.path.abspath(a.work)
    os.makedirs(a.work, exist_ok=True)
    sc = SCENARIOS[a.scenario]
    out = {"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "scenario": a.scenario, "repetition": a.repetition,
           "order": a.order.split(","), "machine": machine(), "note": a.note,
           "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
           "run_url": "%s/%s/actions/runs/%s" % tuple(os.environ.get(k, "") for k in (
               "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")),
           "jobs": sc["jobs"], "declared_cpu": sc["cpu"], "declared_ram_gb": sc["ram"],
           "command": [os.path.basename(x) if os.path.isabs(x) else x for x in sc["argv"]],
           "timeout_s": a.timeout, "total_timeout_s": a.total_timeout, "results": []}
    if not MAC:
        out.update(own_cgroup=own_cgroup(), sampler_protected=protect_self())
    path = a.out or os.path.join(HERE, "results", "oversubscribed-%s-%s.json" % (a.scenario, time.strftime("%Y%m%d-%H%M%S")))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    for mode in out["order"]:
        r = run_mode(sc, mode, a)
        out["results"].append(r)
        with open(path, "w") as f:          # after every run: a later one may take the machine down
            json.dump(out, f, separators=(",", ":"))
        print(json.dumps({k: v for k, v in r.items() if k not in ("series", "probe", "loadcap_settings", "loadcap_events")}), flush=True)
        for e in r.get("loadcap_events", []):
            print("   ", e["t_s"], e["level"], e["text"], flush=True)
    print("wrote", path)


if __name__ == "__main__":
    main()
