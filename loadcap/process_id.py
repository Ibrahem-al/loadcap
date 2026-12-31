"""Which process is it, and is it still there? A pid is given out again, so a process is known by its pid and its birth:
a number the kernel keeps for as long as it lives, which no change of the clock and no sleep moves. `loadcap run` and the
coordinator both work it out here, so they get the same number (or, for a pid from another container, not)."""
import math
import os
import sys
import time

import psutil

from . import system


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


def where():
    """What only processes with the same numbering have in common: those of one start of one computer, outside of containers or in the
    same one. None: it can't be told (Windows)."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/sys/kernel/random/boot_id") as f:
                return "%s %s" % (f.read().strip(), os.readlink("/proc/self/ns/pid"))
        return "launchd %.6f" % birth(1) if sys.platform == "darwin" else None
    except (OSError, TypeError):
        return None


def myself(pid=None):
    """{pid, birth, where} of this process, or of another one, for the coordinator. None: it can't be told."""
    pid = pid or os.getpid()
    born = birth(pid)
    return None if born is None else {"pid": pid, "birth": born, "where": where()}


def _said(who):
    """(pid, birth, is that a process here that lives) from another process's myself(), or None: `who` doesn't say."""
    try:
        pid, born = int(who["pid"]), float(who["birth"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    # (With another numbering it is none here, even if a process here has the same number and birth: a sandbox may have numbers of its own
    # and still show the /proc of outside, and then a stranger's birth is what it reads for itself)
    here = birth(pid) if who.get("where") in (None, where()) else None
    return pid, born, here is not None and abs(here - born) <= 0.001


def known(who):
    """(pid, birth) from another process's myself(), if that is a process here that lives; otherwise (None, None)."""
    pid, born, here = _said(who) or (None, None, False)
    return (pid, born) if here and pid > 1 else (None, None)


def seen_here(who):
    """The same, also for one that was a process here and has ended since: a coordinator that hangs for some seconds hears of a
    `loadcap run` that was killed meanwhile."""
    pid, born, _ = _said(who) or (None, None, False)
    return (pid, born) if pid is not None and pid > 1 and math.isfinite(born) and _counts_here(who, pid) else known(who)


def _counts_here(who, pid):
    return who.get("where") is not None and who["where"] == where() and not _hidden(pid)


def _hidden(pid):
    """Linux, /proc mounted with hidepid: another user's process can't be seen, and looks as if it had ended. Only a signal tells.
    (Not asked on Windows, which has no where(): there os.kill would end it.)"""
    if birth(pid) is not None:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        pass
    return False


def elsewhere(who):
    """[pid, birth] from another process's myself(), if that is no process here: it runs in a container that shares the host's
    network, and its numbers are those in there. None: it is or was one here, or `who` doesn't say."""
    pid, born, here = _said(who) or (None, None, True)
    return None if here or not math.isfinite(born) or _counts_here(who, pid) else [pid, born]


_terminals_at = [float("-inf")]


def terminal(p):
    """The controlling terminal of psutil.Process `p`, or None. psutil lists the computer's terminals once and never again, so one that
    was opened since would be no terminal: here it does so anew, but at most twice a second (it takes 0.4 ms, and many processes are asked)."""
    got = p.terminal()
    if got is None and time.monotonic() - _terminals_at[0] > 0.5:
        _terminals_at[0] = time.monotonic()
        try:
            psutil._psposix.get_terminal_map.cache_clear()
        except AttributeError:          # (not a public part of psutil)
            return None
        got = p.terminal()
    return got


def _took_over(pid, child):
    """Has this process only got the number of `child`'s parent, which has ended? Asked on Windows, where the child keeps that number;
    elsewhere it gets a new parent. A birth that can't be told proves nothing, so the chain ends there too."""
    born, child_born = birth(pid), birth(child)
    return born is None or child_born is None or born > child_born


def ancestors(of=None):
    """The pids of the processes this one (or process `of`) descends from, the parent first."""
    try:
        pid = os.getppid() if of is None else psutil.Process(of).ppid()
    except Exception:
        return []
    out, child = [], os.getpid() if of is None else of
    while pid > 1 and pid not in out and len(out) < 200 and not (system.WINDOWS and _took_over(pid, child)):
        out.append(pid)
        child = pid
        try:
            pid = psutil.Process(pid).ppid()
        except Exception:
            break
    return out
