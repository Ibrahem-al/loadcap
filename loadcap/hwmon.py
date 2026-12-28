"""The fan monitor on Linux: prints the lines of helpers/fanwatch.swift, one JSON object per interval, from hwmon.

    python -m loadcap.hwmon [parent_pid] [--interval seconds] [--once] [--root folder]

    {"ts":1764500000.1,"fans":[{"rpm":2400,"min":1200,"max":6800}],"thermal":"nominal","ok":true,"fans_known":1}

Read only, and the standard library alone. ok is true only when every fan was read in this sample; a machine without
fans prints "fans":[],"ok":true,"fans_known":0. A max that the driver doesn't report is 0, and so is a min without a max
above it: on mainboard chips (it87, nct6775) that is an alarm limit. thermal comes from the CPU's own sensors and is left
out when none of them reports a critical temperature. It exits when its parent (the coordinator) goes away, or when stdout
is closed.
"""
import argparse
import errno
import glob
import json
import os
import re
import sys
import time

ROOT = "/sys/class/hwmon"
CPU = re.compile(r"coretemp|k8temp|k10temp|zenpower|via_cputemp|(cpu|soc).*thermal")
STATES = ((0, "critical"), (10, "serious"), (20, "fair"))      # degrees below the critical temperature, at most


def _text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _number(path):
    try:
        return int(_text(path))
    except ValueError:
        return None


def _chips(root):
    """The folders of the chips. A device that sleeps is left out: its fan stands still, and a read can wake it (a GPU)."""
    return [os.path.join(root, name) for name in sorted(os.listdir(root))
            if _text(os.path.join(root, name, "device", "power", "runtime_status")) != "suspended"]


def _fans(chip):
    """-> [the reading of each fan, or None for one that can't be read now]. A pump always runs at full speed, so it is no
    fan here, and neither is one whose driver reports a fault."""
    out = []
    for path in sorted(glob.glob(os.path.join(glob.escape(chip), "fan*_input"))):
        stem = path[:-len("input")]
        if "pump" in _text(stem + "label").lower() or _number(stem + "fault") == 1:
            continue
        try:
            with open(path) as f:
                rpm = int(f.read())
        except OSError as e:
            if e.errno != errno.ENODATA:        # (that one: the sensor is switched off)
                out.append(None)
            continue
        except ValueError:
            out.append(None)
            continue
        low, high = (max(0, _number(stem + end) or 0) for end in ("min", "max"))
        out.append({"rpm": max(0, rpm), "min": low if low < high else 0, "max": high})
    return out


def _margins(chip):
    """Degrees that each CPU sensor of this chip is below the critical temperature that it reports."""
    if not CPU.fullmatch(_text(os.path.join(chip, "name"))):
        return []
    margins = []
    for path in glob.glob(os.path.join(glob.escape(chip), "temp*_input")):
        stem = path[:-len("input")]
        value, critical = _number(path), _number(stem + "crit")
        if value is not None and critical is not None and 0 < critical < 150000:
            margins.append((critical - value) / 1000.0)
    return margins


def thermal(margins):
    """fanwatch's words, by the hottest CPU sensor: fair from 20 degrees below critical, serious from 10."""
    return next((word for at, word in STATES if min(margins) <= at), "nominal")


def sample(root=ROOT):
    try:
        chips = _chips(root)
    except OSError:
        return {"ts": round(time.time(), 1), "fans": [], "ok": False, "fans_known": 0}
    fans = [fan for chip in chips for fan in _fans(chip)]
    got = {"ts": round(time.time(), 1), "fans": [fan for fan in fans if fan], "ok": None not in fans, "fans_known": len(fans)}
    margins = [margin for chip in chips for margin in _margins(chip)]
    if margins:
        got["thermal"] = thermal(margins)
    return got


def present(root=ROOT):
    """Whether there is anything to read: a fan, or the thermal state of the CPU. (A virtual machine has neither.)"""
    got = sample(root)
    return got["fans_known"] > 0 or "thermal" in got


def main(argv=None):
    ap = argparse.ArgumentParser(prog="loadcap.hwmon")
    ap.add_argument("parent", nargs="?", type=int, default=os.getppid())
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)
    while os.getppid() == args.parent:
        try:
            os.write(1, (json.dumps(sample(args.root), separators=(",", ":")) + "\n").encode())
        except OSError:
            break       # the reader went away
        if args.once:
            break
        time.sleep(max(0.05, args.interval))
    return 0


if __name__ == "__main__":
    sys.exit(main())
