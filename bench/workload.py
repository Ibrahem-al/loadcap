"""One synthetic job: hold RAM_GB of touched memory and keep CPUS processes busy for SECONDS.

    python bench/workload.py --ram-gb 1.5 --cpus 2 --seconds 20
"""
import argparse
import multiprocessing as mp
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
    a = ap.parse_args()
    block = bytearray(int(a.ram_gb * 1024 ** 3))
    for i in range(0, len(block), 4096):        # touch every page so the memory is really resident
        block[i] = 1
    procs = [mp.Process(target=spin, args=(a.seconds,)) for _ in range(max(0, a.cpus - 1))]
    for p in procs:
        p.start()
    spin(a.seconds)
    for p in procs:
        p.join()
    del block


if __name__ == "__main__":
    main()
