"""How far does a job get past `loadcap run --max-ram` before it is ended?

    python bench/max_ram.py [--limit 0.4] [--workers 1] [--runs 10]

The job writes to new memory as fast as it can, in 4 MB steps, with one or several processes, and notes how far it got in a small file.
It stops by itself at 1.4 GB. Nothing is queued: the command runs without a coordinator, which plays no part in the limit.
"""
import argparse
import mmap
import os
import statistics
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MB = 1 << 20
STEP, MOST = 4 * MB, 1400 * MB


def grow(workers, path):
    with open(path, "r+b") as f:
        log = mmap.mmap(f.fileno(), 4096)
    start = time.time()
    me = next((i for i in range(1, workers) if os.fork() == 0), 0)
    m, chunk = mmap.mmap(-1, MOST // workers, flags=mmap.MAP_PRIVATE | mmap.MAP_ANON), b"\1" * STEP
    for at in range(0, len(m) - STEP + 1, STEP):
        m[at:at + STEP] = chunk
        struct.pack_into("<Qd", log, me * 16, at + STEP, time.time() - start)
    time.sleep(20)


def once(limit, workers):
    """-> (MB over the limit, GB/s)"""
    with tempfile.TemporaryDirectory(prefix="loadcap-bench-") as home:
        path = os.path.join(home, "log")
        with open(path, "wb") as f:
            f.write(b"\0" * 4096)
        env = dict(os.environ, LOADCAP_HOME=home, LOADCAP_URL="http://127.0.0.1:9", PYTHONPATH=ROOT)
        r = subprocess.run([sys.executable, "-m", "loadcap", "run", "--max-ram", str(limit), "--", sys.executable,
                            os.path.abspath(__file__), "--grow", path, "--workers", str(workers)], env=env,
                           stderr=subprocess.PIPE, universal_newlines=True)
        if r.returncode != 122:
            raise SystemExit("exit code %d instead of 122:\n%s" % (r.returncode, r.stderr))
        with open(path, "rb") as f:
            got = [struct.unpack("<Qd", f.read(16)) for _ in range(workers)]
    total = sum(b for b, _ in got)
    return total / MB - limit * 1024, total / 1024 / MB / max(s for _, s in got)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--limit", type=float, default=0.4, help="GB, at most 1")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--runs", type=int, default=10)
    p.add_argument("--grow", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.grow:
        return grow(a.workers, a.grow)
    if not 0 < a.limit <= 1 or not 0 < a.workers <= 16:
        p.error("a limit up to 1 GB and up to 16 workers")
    runs = [once(a.limit, a.workers) for _ in range(a.runs)]
    over = sorted(o for o, _ in runs)
    print("%d runs, limit %g GB, %d process(es) adding %.0f GB/s together: %.0f MB over (median), %.0f MB at most" % (
        a.runs, a.limit, a.workers, statistics.median(s for _, s in runs), statistics.median(over), over[-1]))


if __name__ == "__main__":
    main()
