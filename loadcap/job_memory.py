"""How much memory a command and everything it started use, and the watcher of `loadcap run --max-ram`.

The watcher is a small process of its own beside the job. It asks nobody: not the coordinator, which may be down or slow,
and not `loadcap run`, which may be stopped (Ctrl-Z) or killed while the command runs on. run_memory.py starts this file
as a program (`python -I -S`), so it uses the standard library only and imports nothing of loadcap.
"""
import ctypes
import json
import os
import select
import signal
import struct
import sys
import time

GROWTH = 40 * 1024 ** 3         # bytes per second a job is taken to grow at most: decides when to look again
SOONEST_S, LATEST_S = 0.005, 0.25
REST = 8                        # it rests at least this many times as long as a look took
END_S = 10.0                    # how long it waits for what it has killed


# ------------------------------------------------------------------------------------------------- the system
class Mac(object):
    """libproc. (Not the process table of sysctl, as in ps and psutil: Codex's sandbox does not let a command read that.)"""
    INFO = struct.Struct("<4xI8xI28x16s32s4xI16x2Q")        # of struct proc_bsdinfo
    REGION = struct.Struct("<36x3I16x3I4x2Q8xQ")            # of struct proc_regionwithpathinfo
    # The system's libraries are mapped here in every process: hundreds of regions and next to no memory of its own
    SYSTEM = ((0x180000000, 0xFC0000000), (0x7FF800000000, 0x7FFFFE000000))

    def __init__(self):
        self.lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)

    def pids(self):
        room = 4096
        while True:
            buf = (ctypes.c_int32 * room)()
            n = self.lib.proc_listpids(1, 0, buf, ctypes.sizeof(buf)) // 4
            if n <= 0:
                raise OSError(ctypes.get_errno(), "cannot list the processes")
            if n < room:
                return set(buf[:n]) - {0}
            room *= 2

    def info(self, pid):
        """(parent, group, session, start, name), None when it has ended, or False when it is another user's."""
        buf = ctypes.create_string_buffer(136)
        if self.lib.proc_pidinfo(pid, 3, ctypes.c_uint64(0), buf, 136) != 136:      # PROC_PIDTBSDINFO
            return False if ctypes.get_errno() == 1 else None
        status, parent, comm, name, group, sec, usec = self.INFO.unpack_from(buf)
        try:
            session = os.getsid(pid)
        except OSError:
            return None
        if status == 5:         # a zombie
            return None
        return parent, group, session, sec * 1000000 + usec, (name.split(b"\0")[0] or comm.split(b"\0")[0]).decode("utf-8", "replace")

    def own(self, pid):
        return footprint(pid)

    def exact(self, own):
        """The footprint counts memory that several processes share once in each that has touched it (forked workers, a
        shared mapping). Here every piece counts once. Takes about 10 ms per GB."""
        alone, times, once = 0, {}, {}
        for pid in own:
            for moved, swapped, private, shared, thing, inode in self._regions(pid):
                if inode:               # a file: only the pages that the process has changed for itself
                    alone += moved
                    continue
                alone += private
                if shared:
                    times[thing] = times.get(thing, 0) + shared + swapped
                    once[thing] = max(once.get(thing, 0), shared + swapped)
                else:
                    alone += swapped
        page, all_once = os.sysconf("SC_PAGE_SIZE"), sum(once.values())
        total = sum(own.values())
        # (the first is right when every process has touched what it shares, the second when not all have)
        return min(total, max(total - (sum(times.values()) - all_once) * page, (alone + all_once) * page))

    def _regions(self, pid):
        at, buf = 0, ctypes.create_string_buffer(1272)
        while self.lib.proc_pidinfo(pid, 8, ctypes.c_uint64(at), buf, 1272) == 1272:       # PROC_PIDREGIONPATHINFO
            _, moved, swapped, private, shared, thing, start, size, inode = self.REGION.unpack_from(buf)
            at = next((end for first, end in self.SYSTEM if first <= start < end), 0)
            if not at:
                at = start + size
                yield moved, swapped, private, shared, thing, inode


class Linux(object):
    """/proc. Loadcap shows the unique set size here; that leaves out what the job's own processes share, and swap."""

    def pids(self):
        return {int(n) for n in os.listdir("/proc") if n.isdigit()}

    def info(self, pid):
        try:
            with open("/proc/%d/stat" % pid, "rb") as f:
                head, rest = f.read().rsplit(b")", 1)
        except OSError:
            return None
        w = rest.split()
        if w[0] in (b"Z", b"X"):
            return None
        return int(w[1]), int(w[2]), int(w[3]), int(w[19]), head.split(b"(", 1)[1].decode("utf-8", "replace")

    def _sum(self, pid, name, *fields):
        """The sum of these "Field:  123 kB" lines in bytes, or None when the file or every field is missing."""
        try:
            with open("/proc/%d/%s" % (pid, name)) as f:
                got = [int(line.split()[1]) for line in f if line.split(":")[0] in fields]
        except (OSError, ValueError):
            return None
        return sum(got) * 1024 if got else None

    def own(self, pid):
        """What it has in RAM and swap, without file pages. Quick, but shared pages count in every process."""
        return self._sum(pid, "status", "RssAnon", "RssShmem", "VmSwap")

    def exact(self, own):
        """The same with every shared page divided among the processes that share it."""
        total = 0
        for pid, most in own.items():
            pss = self._sum(pid, "smaps_rollup", "Pss_Anon", "Pss_Shmem", "SwapPss")
            total += most if pss is None else min(pss, most)
        return total


_libproc = None


def footprint(pid):
    """The process's memory footprint in bytes (macOS: proc_pid_rusage, ri_phys_footprint: what Activity Monitor
    shows as Memory; file-backed pages are not in it, compressed ones are), or None when it cannot be read (no such process,
    not allowed). Unlike USS (task_for_pid), macOS lets a process read this for the user's other processes."""
    global _libproc
    try:
        if _libproc is None:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        buf = (ctypes.c_uint64 * 64)()          # rusage_info_v4 is 37 words; room to spare
        if _libproc.proc_pid_rusage(int(pid), 4, ctypes.byref(buf)) != 0:       # RUSAGE_INFO_V4
            return None
        return int(buf[9])      # after uuid (2 words), user, system, idle/interrupt wakeups, pageins, wired, resident
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------------- the job
class Job(object):
    """The process `root` and everything that comes from it."""

    def __init__(self, system, root, coordinator=lambda: None):
        self.system, self.root, self.coordinator = system, root, coordinator
        self.members = {}               # pid: (start, name)
        self.ids = set()                # pids that are or were members: groups and sessions with such a number are the job's
        self.outside = set()            # pids that are not
        self.twice, self.took, self.again = 0, 0.0, 0.0         # bytes counted more than once, by the last exact count
        first = system.info(root)
        if first:
            self.members[root], self.ids = first[3:], {root}

    def look(self):
        """Who is there now. A process belongs to the job if its parent does, or if it is in a process group or a
        session that a process of the job began; and then for as long as it lives, whoever becomes its parent."""
        there = self.system.pids()
        self.members = {p: m for p, m in self.members.items() if p in there}
        self.outside &= there
        new = {}
        for p in there - self.outside - set(self.members):
            i = self.system.info(p)
            if i:
                new[p] = i
                self.ids.discard(p)     # (a member had this pid, and has ended: the number says nothing any more)
            elif i is False:
                self.outside.add(p)
        while True:
            mine = [p for p, i in new.items() if i[0] in self.members or i[1] in self.ids or i[2] in self.ids]
            if not mine:
                break
            for p in mine:
                self.members[p] = new.pop(p)[3:]
                self.ids.add(p)
        self.outside.update(new)
        # `loadcap run` in the job may have started the coordinator: it is everybody's
        c = self.coordinator()
        if c in self.members and c != self.root:
            del self.members[c]
            self.ids.discard(c)
            self.outside.add(c)

    def used(self, limit):
        """-> (bytes, {pid: bytes}). What the processes share is counted out only when that decides whether it is more
        than the limit. That takes long with a lot of memory, so what it found is used for a while: as long as the job
        does not get over the limit with it."""
        self.took = 0.0
        own = {p: self.system.own(p) for p in self.members}
        own = {p: b for p, b in own.items() if b is not None}
        total = sum(own.values())
        if total > limit and len(own) > 1 and max(own.values()) <= limit:
            t = time.perf_counter()
            if total - self.twice > limit or t >= self.again:
                self.twice = total - self.system.exact(own)
                now = time.perf_counter()
                self.took, self.again = now - t, now + max(LATEST_S, REST * (now - t))
            total -= self.twice
        return total, own

    def signal(self, pid, sig):
        """Only to the very process that was seen in the job."""
        i = self.system.info(pid)
        if not i or i[3] != self.members[pid][0] or pid <= 1 or pid in (os.getpid(), os.getppid()):
            return
        try:
            os.kill(pid, sig)
        except OSError:
            pass

    def end(self):
        """End all of it, at once: with memory running away there is no time to ask. First everything is stopped, so that
        nothing starts another process while it is being killed. -> the pids that are still there after END_S."""
        stopped, until = set(), time.monotonic() + END_S
        while set(self.members) - stopped and time.monotonic() < until:
            for p in set(self.members) - stopped:
                self.signal(p, signal.SIGSTOP)
                stopped.add(p)
            self.look()
        while True:
            for p in list(self.members):
                self.signal(p, signal.SIGKILL)
            time.sleep(0.01)
            self.look()
            left = [p for p in self.members if self.system.info(p)]
            if not left or time.monotonic() > until:
                return left


def rest(used, limit, took):
    """Seconds until the next look: before then, not even a job that grows by GROWTH gets from here to the limit."""
    return max(SOONEST_S, REST * took, min(LATEST_S, (limit - used) / float(GROWTH)))


def watch(job, limit, wait):
    """Until the job's first process has ended or wait(seconds) says that it has. -> what was ended, or None."""
    while True:
        t = time.perf_counter()
        job.look()
        if job.root not in job.members or not job.system.info(job.root):
            return None
        used, own = job.used(limit)
        if used > limit:
            seen = dict(job.members)
            left = job.end()
            top = sorted(own.items(), key=lambda x: -x[1])[:3]
            return {"used": used, "processes": len(seen), "left": left,
                    "top": [[seen[p][1], p, b] for p, b in top]}
        if wait(max(job.took, rest(used, limit, time.perf_counter() - t - job.took))):
            return None


def main(limit, pid_file):
    """Says "ready" when it can measure, reads the pid of the command, and says what it ended, as one line of JSON.
    `x` from `loadcap run`: the command has ended. Without that word the end of the pipe only means that `loadcap run`
    is gone, and the limit stays."""
    system = Mac() if sys.platform == "darwin" else Linux()
    me = system.info(os.getpid())
    if not me or me[:3] != (os.getppid(), os.getpgrp(), os.getsid(0)) or not system.own(os.getpid()) or \
            os.getpid() not in system.pids():
        raise SystemExit("cannot read the memory of processes here")
    os.write(1, b"ready\n")
    root = b""
    while not root.endswith(b"\n"):
        got = os.read(0, 1)
        if not got:
            return
        root += got
    alone = []

    def wait(seconds):
        if alone:
            time.sleep(seconds)
        elif select.select([0], [], [], seconds)[0]:
            if os.read(0, 1):
                return True
            alone.append(True)
        return False

    def coordinator():
        try:
            with open(pid_file) as f:
                return int(f.read())
        except (OSError, ValueError):
            return None
    over = watch(Job(system, int(root), coordinator), limit, wait)
    if over:
        os.write(1, json.dumps(over).encode() + b"\n")


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    main(int(sys.argv[1]), sys.argv[2])
