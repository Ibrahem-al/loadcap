"""Reproducible benchmark: N parallel synthetic CPU + RAM jobs, started all at once versus started through
loadcap (`loadcap run` against an isolated coordinator on a spare port with a temp home).

    python bench/bench.py --jobs 6 --ram-gb 1.5 --cpus 2 --seconds 20 --cap-cores 6

Reports, for each mode: wall time until every job finished, peak system RAM in use, peak swap growth over
the starting value, peak RAM growth over the starting value, peak and mean system CPU (sampled every 0.5 s),
the highest 1-minute load average seen, and the most jobs running at the same time.
Results are written to bench/results/<timestamp>.json with the machine's specs.

Safety: the script refuses to start if the jobs together would need more than half of the RAM that is
available right now (raise --max-share at your own risk). A run that needs more memory than the machine has
is exactly where loadcap matters most, but it can push the machine into swap in the "without" mode.
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from loadcap import sysmon  # noqa: E402

WORKLOAD = os.path.join(HERE, "workload.py")


class Sampler(threading.Thread):
    def __init__(self, every=0.5):
        threading.Thread.__init__(self, daemon=True)
        self.every, self.stop_ev = every, threading.Event()
        self.swap0 = sysmon.swap_usage_mb()[1]
        vm = psutil.virtual_memory()
        self.ram0 = (vm.total - vm.available) / 1024 ** 3
        self.peak_ram_gb = self.peak_swap_growth_mb = self.peak_load1 = self.peak_cpu = 0.0
        self.cpu_samples = []
        psutil.cpu_percent(None)
        self.peak_running = 0
        self.count_running = lambda: 0

    def run(self):
        while not self.stop_ev.is_set():
            vm = psutil.virtual_memory()
            self.peak_ram_gb = max(self.peak_ram_gb, (vm.total - vm.available) / 1024 ** 3)
            self.peak_swap_growth_mb = max(self.peak_swap_growth_mb, sysmon.swap_usage_mb()[1] - self.swap0)
            self.peak_load1 = max(self.peak_load1, os.getloadavg()[0])
            cpu = psutil.cpu_percent(None)
            self.cpu_samples.append(cpu)
            self.peak_cpu = max(self.peak_cpu, cpu)
            self.peak_running = max(self.peak_running, self.count_running())
            self.stop_ev.wait(self.every)


def workload_argv(a):
    return [sys.executable, WORKLOAD, "--ram-gb", str(a.ram_gb), "--cpus", str(a.cpus), "--seconds", str(a.seconds)]


def _is_workload(p):
    """A workload's own interpreter (argv[1] is workload.py), not a `loadcap run` wrapper that names it."""
    try:
        cmd = p.cmdline()
        return len(cmd) > 1 and cmd[1] == WORKLOAD and p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def count_workloads(root_pids):
    n = 0
    for pid in list(root_pids):
        try:
            p = psutil.Process(pid)
            if any(_is_workload(c) for c in [p] + p.children(recursive=True)):
                n += 1
        except psutil.Error:
            pass
    return n


def run_mode(a, mode, env):
    s = Sampler()
    t0 = time.time()
    procs = []
    if mode == "without":
        argvs = [workload_argv(a) for _ in range(a.jobs)]
    else:
        argvs = [[sys.executable, "-m", "loadcap", "run", "-q", "--cpu", str(a.cpus), "--ram", str(a.ram_gb),
                  "--label", "bench job %d" % i, "--"] + workload_argv(a) for i in range(a.jobs)]
    s.count_running = lambda: count_workloads([p.pid for p in procs])
    s.start()
    for argv in argvs:
        procs.append(subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    codes = [p.wait() for p in procs]
    wall = time.time() - t0
    s.stop_ev.set()
    s.join()
    avg_cpu = sum(s.cpu_samples) / len(s.cpu_samples) if s.cpu_samples else 0.0
    return {"mode": mode, "wall_s": round(wall, 1), "peak_ram_in_use_gb": round(s.peak_ram_gb, 2),
            "peak_ram_growth_gb": round(max(0.0, s.peak_ram_gb - s.ram0), 2),
            "peak_cpu_pct": round(s.peak_cpu, 1), "mean_cpu_pct": round(avg_cpu, 1),
            "peak_swap_growth_mb": round(max(0.0, s.peak_swap_growth_mb), 1), "peak_load1": round(s.peak_load1, 2),
            "max_jobs_at_once": s.peak_running, "exit_codes": codes}


def machine():
    vm = psutil.virtual_memory()
    info = {"os": platform.platform(), "machine": platform.machine(), "logical_cores": psutil.cpu_count(),
            "ram_total_gb": round(vm.total / 1024 ** 3, 1), "python": platform.python_version()}
    if platform.system() == "Darwin":
        try:
            info["cpu"] = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                         text=True).stdout.strip()
        except OSError:
            pass
    return info


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--ram-gb", type=float, default=1.5)
    ap.add_argument("--cpus", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--cap-cores", type=int, default=0, help="loadcap max_cpu_cores for the 'with' run (0 = none)")
    ap.add_argument("--port", type=int, default=7880)
    ap.add_argument("--max-share", type=float, default=0.5)
    ap.add_argument("--modes", default="without,with")
    a = ap.parse_args()
    if a.port == 7777:
        sys.exit("refusing: 7777 is the default coordinator port; the benchmark uses its own instance")
    need = a.jobs * a.ram_gb
    avail = psutil.virtual_memory().available / 1024 ** 3
    if need > a.max_share * avail:
        sys.exit("refusing: %d jobs x %.1f GB = %.1f GB is more than %.0f%% of the %.1f GB available now"
                 % (a.jobs, a.ram_gb, need, 100 * a.max_share, avail))
    home = tempfile.mkdtemp(prefix="loadcap-bench-")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LOADCAP_", "MLP_"))}
    env.update(LOADCAP_HOME=home, LOADCAP_PORT=str(a.port), LOADCAP_NO_SLEEPWATCH="1",
               PYTHONPATH=ROOT + os.pathsep + env.get("PYTHONPATH", ""))
    server = subprocess.Popen([sys.executable, "-m", "loadcap.server"], cwd=ROOT, env=env,
                              stdout=open(os.path.join(home, "coordinator.log"), "ab"), stderr=subprocess.STDOUT)
    results = []
    try:
        import urllib.request
        for _ in range(80):
            try:
                if urllib.request.urlopen("http://127.0.0.1:%d/health" % a.port, timeout=1).read() == b"ok":
                    break
            except Exception:
                time.sleep(0.25)
        if a.cap_cores:
            req = urllib.request.Request("http://127.0.0.1:%d/settings" % a.port, method="PUT",
                                         data=json.dumps({"max_cpu_cores": a.cap_cores}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
        for mode in a.modes.split(","):
            time.sleep(5)                       # let the machine settle between runs
            r = run_mode(a, mode, env)
            results.append(r)
            print(json.dumps(r), flush=True)
    finally:
        server.terminate()
        server.wait(timeout=10)
        shutil.rmtree(home, ignore_errors=True)
    out = {"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "machine": machine(), "params": vars(a), "results": results,
           "note": "the machine was not otherwise idle; other processes add to RAM and load in both modes"}
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    path = os.path.join(HERE, "results", time.strftime("%Y%m%d-%H%M%S") + ".json")
    with open(path, "w") as f:
        json.dump(out, f, indent=2)
    print("wrote", path)


if __name__ == "__main__":
    main()
