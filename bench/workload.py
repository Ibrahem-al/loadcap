"""One synthetic job: hold RAM_GB of touched memory and keep CPUS processes busy for SECONDS.

    python bench/workload.py --ram-gb 1.5 --cpus 2 --seconds 20

With --passes N it does a fixed amount of work instead: it hashes all of its memory N times. macOS compresses
memory, and memory that is nearly all zeros (the default) costs it nothing: --fill half-random makes it shrink
to about half, which is closer to a real program.
"""
import argparse
import hashlib
import multiprocessing as mp
import os
import time


def spin(seconds):
    end = time.time() + seconds
    x = 0
    while time.time() < end:
        for i in range(10000):
            x = (x * 31 + i) % 1000003
    return x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ram-gb", type=float, default=1.0)
    ap.add_argument("--cpus", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--fill", choices=["touch", "half-random"], default="touch")
    ap.add_argument("--passes", type=int, default=0, help="hash all of the memory this often, instead of --seconds (one core)")
    a = ap.parse_args()
    block = bytearray(int(a.ram_gb * 1024 ** 3))
    for i in range(0, len(block), 4096):        # touch every page so the memory is really resident
        block[i] = 1
    if a.fill == "half-random":
        chunk = b"".join(os.urandom(2048) + bytes(2048) for _ in range(2048))       # 8 MB, repeated: compression is per page
        for i in range(0, len(block) - len(chunk) + 1, len(chunk)):
            block[i:i + len(chunk)] = chunk
    if a.passes:
        for _ in range(a.passes):
            hashlib.sha256(block).digest()
        return
    procs = [mp.Process(target=spin, args=(a.seconds,)) for _ in range(max(0, a.cpus - 1))]
    for p in procs:
        p.start()
    spin(a.seconds)
    for p in procs:
        p.join()
    del block


if __name__ == "__main__":
    main()
