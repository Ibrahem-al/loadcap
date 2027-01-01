"""For tests/soak.py: the coordinator writes down once every $LOADCAP_SOAK_EVERY seconds how much it uses and holds, one JSON line in
$LOADCAP_SOAK. From inside, since macOS tells other processes little, and since a list that is never emptied shows here long before the
memory does. Python imports this file by itself, as its folder is on PYTHONPATH; without that variable it does nothing."""
import collections
import ctypes
import gc
import json
import os
import sys
import threading
import time

HELD = (dict, list, set, collections.deque, collections.OrderedDict)


def size(v):
    """How many things are in it, also in the lists and dicts in it."""
    try:
        inside = list(v.values()) if isinstance(v, dict) else list(v)
    except RuntimeError:            # (changed at this moment)
        return len(v)
    return len(v) + sum(len(x) for x in inside if isinstance(x, HELD))


def sqlite_mb():
    """What SQLite holds: pages and prepared statements, which are no Python objects."""
    import _sqlite3
    try:
        used = (ctypes.CDLL("sqlite3") if os.name == "nt" else ctypes.CDLL(_sqlite3.__file__)).sqlite3_memory_used
    except (OSError, AttributeError):
        return -1
    used.restype = ctypes.c_int64
    return used() / 1048576.0


def sample(p, app):
    m = p.memory_full_info()
    held = {}
    if hasattr(app, "core"):
        held.update(("core." + k, size(v)) for k, v in list(vars(app.core).items()) if isinstance(v, HELD))
        held["streams"] = len(app.clients)
    for name, mod in list(sys.modules.items()):
        if name.startswith("loadcap."):
            held.update((name[8:] + "." + k, size(v)) for k, v in list(vars(mod).items()) if isinstance(v, HELD) and not k.isupper() and not k.startswith("__"))
    t = p.cpu_times()
    objects = gc.get_objects()
    kinds = collections.Counter(type(o).__name__ for o in objects)
    return {"at": time.time(), "pid": p.pid, "rss_mb": m.rss / 1048576.0, "own_mb": m.uss / 1048576.0, "sqlite_mb": sqlite_mb(), "threads": p.num_threads(), "children": len(p.children()),
            "handles": p.num_handles() if os.name == "nt" else p.num_fds(), "cpu_s": t.user + t.system, "probe_s": time.thread_time(),
            "objects": len(objects), "kinds": dict(kinds.most_common(40)), "held": held}


def watch(path, every):
    while True:
        time.sleep(every)           # (`loadcap start` has the variable too, and has ended by then)
        import psutil
        app = sys.modules.get("loadcap.app")
        if app is None:             # (what the coordinator starts has the variable too: windows.watchdog)
            continue
        try:
            line = json.dumps(sample(psutil.Process(), app))
        except Exception as e:      # (said, so that a gap has a reason)
            line = json.dumps({"at": time.time(), "pid": os.getpid(), "error": repr(e)})
        with open(path, "a") as f:
            f.write(line + "\n")


if os.environ.get("LOADCAP_SOAK"):
    threading.Thread(target=watch, args=(os.environ["LOADCAP_SOAK"], float(os.environ.get("LOADCAP_SOAK_EVERY") or 60)), daemon=True).start()
