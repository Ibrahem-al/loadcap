"""Which process is it, and is it still there? A pid is given out again, so a process is known by its pid and its birth:
a number the kernel keeps for as long as it lives, which no change of the clock and no sleep moves. `loadcap run` and the
coordinator both work it out here, so they get the same number (or, for a pid from another container, not)."""
import os
import sys

import psutil


def birth(pid):
    """The process's birth (a number to compare, not a time), or None if there is no such process or it can't be told."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/%d/stat" % int(pid), "rb") as f:
                return float(f.read().rsplit(b")", 1)[1].split()[19])      # starttime: clock ticks since boot
        p = psutil.Process(int(pid))
        try:
            return float(p._proc.create_time(monotonic=True))
        except (AttributeError, TypeError):     # psutil before 7.1: its create_time() does not follow the clock
            return float(p.create_time())
    except Exception:
        return None


def is_gone(pid, born):
    """Has this process verifiably ended? A stopped one (Ctrl-Z) has not, and one that can't be looked at has not."""
    try:
        if psutil.Process(int(pid)).status() == psutil.STATUS_ZOMBIE:
            return True
    except psutil.NoSuchProcess:
        return True
    except Exception:
        return False
    now_born = birth(pid)
    return now_born is not None and abs(now_born - born) > 0.001


def myself(pid=None):
    """{pid, birth} of this process, or of another one, for the coordinator. None: it can't be told."""
    pid = pid or os.getpid()
    born = birth(pid)
    return None if born is None else {"pid": pid, "birth": born}


def known(who):
    """(pid, birth) from another process's myself(), if that is a process here that lives; otherwise (None, None)."""
    try:
        pid, born = int(who["pid"]), float(who["birth"])
        here = birth(pid)
        if pid > 1 and here is not None and abs(here - born) <= 0.001:
            return pid, born
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None, None


def ancestors(of=None):
    """The pids of the processes this one (or process `of`) descends from, the parent first."""
    try:
        pid = os.getppid() if of is None else psutil.Process(of).ppid()
    except Exception:
        return []
    out = []
    while pid > 1 and pid not in out and len(out) < 200:
        out.append(pid)
        try:
            pid = psutil.Process(pid).ppid()
        except Exception:
            break
    return out
