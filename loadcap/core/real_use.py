"""What running jobs really use, next to what they asked for.

Every few seconds the CPU time of each leased job's processes is read, and its memory with it: for `loadcap status`, `top` and the
dashboard, the learned sizes (learned.py) and the live CPU target (what other programs use, fans.py). The queue counts what the jobs
asked for. Work that a job hands to a daemon can't be seen in its process group: it shows up as the use of other programs.
"""
import ctypes
import math
import time

import psutil

from .. import system
from .learned import SAMPLE_EVERY_S, SAMPLE_SHARE
from .procs import group_members, group_others, now, one_look

OVER_S = 30             # what a job uses is the average of this long: a short burst is nobody's problem
OVER_TIMES = 1.5        # "uses more than it asked for": this far above, and by about a core at least
STALE_S = 30            # a reading older than this (sleep, a blocked loop) says nothing
REAP_S = 15             # how long the CPU time of an ended process may take to show up at its parent


# ------------------------------------------------------------------------------------------- reading CPU time
class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


_mac = None             # (libproc, seconds per tick of its times), or False when they cannot be trusted


def _mac_open():
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    base = _Timebase()
    ctypes.CDLL(None).mach_timebase_info(ctypes.byref(base))
    buf = (ctypes.c_uint64 * 64)()
    mine = time.process_time()
    if lib.proc_pid_rusage(system.os.getpid(), 4, ctypes.byref(buf)) != 0:
        return False
    # An x86 Python on an Apple chip is told another unit than the kernel uses (24 MHz): jobs would seem to use nothing
    for tick in (float(base.numer) / base.denom / 1e9, 1 / 24e6):
        if 0.5 < (buf[2] + buf[3]) * tick / max(mine, 1e-9) < 2:
            return lib, tick
    return False


def cpu_times(pid):
    """(CPU seconds of the process, those of its ended children), or None when it has gone. The second part is what
    makes compilers count, which live for less than one reading. OSError or psutil.Error: it cannot be read."""
    global _mac
    if not psutil.MACOS:
        try:
            t = psutil.Process(pid).cpu_times()
        except psutil.NoSuchProcess:
            return None
        return t.user + t.system, t.children_user + t.children_system
    if _mac is None:
        _mac = _mac_open()
    if not _mac:
        raise OSError("the CPU times of other processes cannot be read")
    buf = (ctypes.c_uint64 * 64)()      # rusage_info_v4, as in job_memory.footprint (psutil has no children's times here)
    if _mac[0].proc_pid_rusage(int(pid), 4, ctypes.byref(buf)) != 0:
        if ctypes.get_errno() == 3:     # ESRCH
            return None
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return (buf[2] + buf[3]) * _mac[1], (buf[12] + buf[13]) * _mac[1]


def group_times(pgid):
    """{pid: cpu_times} of a process group and of what it has started in other groups, or None when that cannot be told for
    every one."""
    whole = getattr(system, "cpu_seconds", None)        # (Windows counts for the whole group, ended processes included)
    if whole is not None:
        s = whole(pgid)
        return None if s is None else {pgid: (s, 0.0)}
    pids = group_members(pgid)
    if pids is None:
        return None
    out = {}
    for pid in pids + [p for p, _started in group_others(pgid)] if pids else ():
        try:
            t = cpu_times(pid)
        except (OSError, AttributeError, psutil.Error):
            return None
        if t is not None:
            out[pid] = t
    return out


def spent(old, new, owed, t):
    """CPU seconds a group used between two readings. -> (seconds, owed for the next call). A process that ended was
    counted while it lived, and its parent gets all of its time once more when it collects it. That may be a reading
    later: owed is [(when it ended, its seconds)]."""
    own = kids = 0.0
    owed = [o for o in owed if t - o[0] <= REAP_S]
    for pid, (o, k) in new.items():
        was = old.get(pid, (0.0, 0.0))
        if o < was[0] or k < was[1]:            # another process with the same pid
            owed.append((t, sum(was)))
            was = (0.0, 0.0)
        own, kids = own + o - was[0], kids + k - was[1]
    owed += [(t, sum(was)) for pid, was in old.items() if pid not in new]
    left = []
    for at, s in owed:
        paid = min(s, kids)
        kids -= paid
        if s - paid > 0:
            left.append((at, s - paid))
    return own + kids, left


# ------------------------------------------------------------------------------------------- the core's part
class RealUseMixin(object):
    @one_look()
    def use_tick(self):
        """Every round of the fast loop: read the leased jobs that are due, and what the rest of the machine uses."""
        t = now()
        leased = [g["job_id"] for g in self.db.q(
            "SELECT DISTINCT job_id FROM leases WHERE status='granted' AND backend='mac' AND job_id IS NOT NULL")]
        for jid in [j for j in self._use if j not in leased or j not in self.groups]:
            self._use.pop(jid)
        busy = (self.mac.get("cpu_pct") or 0) / 100.0 * self.mac["cores"]
        for jid in leased:
            group, u = self.groups.get(jid), self._use.get(jid)
            if u and t < u["at"]:
                u = None                # the clock was set back: that reading is from the future, and tells no time any more
            if group is None or (u and t < u["due"]):
                continue
            t0 = time.perf_counter()
            times = group_times(group["pgid"])
            ram = self._used_gb({"id": jid, "backend": None, "pid": None})
            due = t + max(SAMPLE_EVERY_S, (time.perf_counter() - t0) / SAMPLE_SHARE)
            if not times or u is None or not 0 < t - u["at"] <= max(STALE_S, 2 * (u["due"] - u["at"])):
                # the first reading, or one after a gap: what was seen before proves nothing now
                self._use[jid] = {"due": due, "at": t, "times": times or {}, "owed": [], "seen": [], "ram": ram}
                continue
            s, owed = spent(u["times"], times, u["owed"], t)
            used = min(s / (t - u["at"]), float(self.mac["cores"]))
            seen = [x for x in u["seen"] if t - x[1] < OVER_S] + [(u["at"], t, used)]
            self._use[jid] = {"due": due, "at": t, "times": times, "owed": owed, "seen": seen, "ram": ram}
            # (a new one each time: the state is built in another thread)
        mine = sum(u["seen"][-1][2] for u in self._use.values() if u["seen"])
        last = self._use_others[-1][0] if self._use_others else t
        kept = [x for x in self._use_others if t - x[0] <= OVER_S] if 0 <= t - last <= STALE_S else []
        # (Jobs in slices run between two readings of theirs and not at the next, so only the average of many tells anything.
        # None: a job isn't measured yet, and would be taken for other programs)
        known = all(jid in self._use and self._use[jid]["seen"] for jid in leased)
        self._use_others = kept + [(t, busy - mine if known else None, busy)]
        seen = [x for x in self._use_others if x[1] is not None]
        others = [x[1] for x in seen]
        if seen:
            self._others_known = t, sum(others) / len(seen), sum(x[2] for x in seen) / len(seen)
        self.cpu_cap["others_pct"] = round(max(0.0, 100.0 * sum(others) / len(others) / max(1, self.mac["cores"])), 1) if others else None

    def _used_cores(self, jid):
        """-> (cores the job uses, on average over the last OVER_S; for how long that was watched), or (None, 0)."""
        u = self._use.get(jid)
        if not u or not u["seen"] or not 0 <= now() - u["at"] <= max(STALE_S, u["due"] - u["at"]):
            return None, 0
        long = sum(b - a for a, b, _ in u["seen"])
        return sum((b - a) * used for a, b, used in u["seen"]) / long, long

    def _leases_of(self, g):
        """The granted local leases of the job of lease g, as a rule only g. They are compared with its use together."""
        return self.db.q("SELECT * FROM leases WHERE job_id=? AND status='granted' AND backend='mac' ORDER BY created_at, id",
                         (g["job_id"],)) or [g]

    def _over_cores(self, g):
        """The cores the job of a lease should have asked for, when it uses much more than it did, or None."""
        used, watched = self._used_cores(g.get("job_id"))
        if used is None:
            return None
        asked = sum(x["cpu_cores"] or 0 for x in self._leases_of(g))
        if watched < OVER_S - SAMPLE_EVERY_S or used < asked + 0.9 or used < asked * OVER_TIMES:
            return None
        return min(int(math.ceil(used - 0.25)), self.mac["cores"])

    @staticmethod
    def _over_gb(g, used):
        """The same for memory. (At least 1 GB more: a small job's memory is a guess, and does no harm.)"""
        asked = g["ram_gb"] or 0
        return math.ceil(used) if used is not None and used >= max(asked + 1, asked * OVER_TIMES) else None

    def _ram_to_ask(self, asked, gb):
        """The --ram to name for a job that asked for so much and uses gb: never more than the queue takes (it would refuse the next
        run). None: it asked for that much already."""
        want = math.ceil(gb)
        if self.mac.get("ram_total_gb"):
            most, cap = self._most_ram(), self.settings()["max_ram_gb"]
            want = min(want, most, self._most_ram(cap) if cap else most)
        return want if want > (asked or 0) else None

    def use_view(self, g):
        """What a granted local lease's job asked for (with all its leases) and uses, for GET /state (jobs[].use)."""
        of = self._leases_of(g)
        whole = {k: sum(x[k] or 0 for x in of) for k in ("cpu_cores", "ram_gb")}
        used, u = self._used_cores(g["job_id"])[0], self._use.get(g["job_id"]) or {}
        ram = u.get("ram")
        return {"asked_cpu_cores": whole["cpu_cores"], "asked_ram_gb": whole["ram_gb"],
                "used_cpu_cores": None if used is None else round(used, 1), "used_ram_gb": None if ram is None else round(ram, 2),
                "over_cpu_cores": self._over_cores(g), "over_ram_gb": self._over_gb(whole, ram) and self._ram_to_ask(whole["ram_gb"], ram)}
