#!/usr/bin/env python3
"""A stand-in for a training: python train.py NAME SECONDS [EXIT CODE]. It uses the cards that CUDA_VISIBLE_DEVICES names, as CUDA
would number them (none named: the first). A card holds one training: a second one gets what PyTorch prints."""

import fcntl
import os
import sys
import time

D = "/srv/t/cards"
name, secs, rc = sys.argv[1], float(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 0
vis = os.environ.get("CUDA_VISIBLE_DEVICES")
want = int(os.environ.get("WANT", "1"))
cards = ("0,1" if vis is None else vis).split(",")[:want]
def log(*a):
    with open("/srv/t/events", "a") as f:
        f.write("%.1f %s\n" % (time.time(), " ".join(map(str, a))))
got = []
lock = os.open(D, os.O_RDONLY)      # two that start at the same moment must not both find the card free
fcntl.flock(lock, fcntl.LOCK_EX)
for c in cards:
    p = "%s/%s" % (D, c)
    try:
        old = int(open(p).read() or 0)
        os.kill(old, 0)
        busy = True
    except PermissionError:      # (another user's)
        busy = True
    except (OSError, ValueError):
        busy = False
    if busy or c not in ("0", "1") or len(cards) < want:
        log(name, "OOM", "card", c, "visible", vis)
        print("torch.OutOfMemoryError: CUDA out of memory (card %s)" % c, flush=True)
        for g in got:
            os.remove(g)
        sys.exit(1)
    with open(p, "w") as f:
        f.write(str(os.getpid()))
    got.append(p)
os.close(lock)
log(name, "start", "card", ",".join(cards))
print("training", name, "on", cards, flush=True)
time.sleep(secs)
for g in got:
    os.remove(g)
log(name, "end", "rc", rc)
sys.exit(rc)
