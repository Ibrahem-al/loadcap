"""The memory (PSS) of all processes with this word in their command line."""
import glob
import sys

n = kb = 0
for d in glob.glob("/proc/[0-9]*"):
    try:
        c = open(d + "/cmdline").read()
        if sys.argv[1] in c and "mem.py" not in c and "ssh" not in c:
            kb += sum(int(x.split()[1]) for x in open(d + "/smaps_rollup") if x.startswith("Pss:"))
            n += 1
    except OSError:
        pass
print("MEMORY %s: %d processes, %.0f MB together (PSS)" % (sys.argv[1], n, kb / 1024))
