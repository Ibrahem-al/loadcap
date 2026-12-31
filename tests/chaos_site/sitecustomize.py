"""Stand-ins for tests/chaos.py, in every Python process of a trial: a clock that can be set, a full disk, and an end in the middle.

Python imports this file by itself, as its folder is on PYTHONPATH. $LOADCAP_CHAOS is the folder of the trial. In there:
    clock       lines "<real time> <seconds>": from then on the clock is that far off
    full        there: nothing more can be written into the trial's loadcap home
    die-in      a number: the coordinator is killed (SIGKILL) right after so many more writes to its database
"""
import builtins
import errno
import functools
import os
import shutil
import signal
import sqlite3
import time

HERE = os.environ.get("LOADCAP_CHAOS")
REAL = time.time


def _install():
    home, clock, full = (os.path.join(HERE, n) for n in ("home", "clock", "full"))
    seen = [None, []]

    def shifts():
        try:
            at = os.stat(clock).st_mtime_ns
        except OSError:
            return []
        if at != seen[0]:
            with REAL_OPEN(clock) as f:
                seen[:] = at, [tuple(map(float, ln.split())) for ln in f if ln.endswith("\n")]
        return seen[1]

    def off(t):
        return next((by for since, by in reversed(shifts()) if since <= t), 0.0)

    time.time = lambda: REAL() + off(REAL())
    try:
        # macOS notes the start of a process by the clock as it was then, and never changes that
        import psutil
        kernel = psutil._psosx.Process.create_time

        def create_time(self, monotonic=False):
            t = kernel(self, monotonic=True)
            return t + off(t)
        psutil._psosx.Process.create_time = create_time
    except (ImportError, AttributeError):       # (Linux counts from the start of the machine)
        pass

    if os.name == "nt":         # Windows notes it by the clock of that moment, too
        import psutil
        of_windows = psutil._pswindows.Process.create_time

        def created(self, fast_only=False):
            t = of_windows(self, fast_only=fast_only)
            return t + off(t)
        psutil._pswindows.Process.create_time = created

    if os.environ.get("LOADCAP_CHAOS_PS"):      # a sandbox that forbids /bin/ps: the one on PATH
        there = os.path.exists
        os.path.exists = functools.partial(lambda path: path != "/bin/ps" and there(path))

    # ------------------------------------------------------------------ a full disk (APFS and ext4: no new file, no new block)
    def is_full(path):
        return os.path.exists(full) and isinstance(path, str) and os.path.abspath(path).startswith(home + os.sep)

    def no_room(path):
        return OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), path)

    def open_(file, mode="r", *a, **kw):
        if set(mode) & set("wax+") and is_full(file):
            raise no_room(file)
        return REAL_OPEN(file, mode, *a, **kw)

    def os_open(path, flags, *a, **kw):
        if flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR) and is_full(path):
            raise no_room(path)
        return real_os_open(path, flags, *a, **kw)

    def usage(path):
        u = real_usage(path)
        return u._replace(free=0) if os.path.exists(full) else u
    real_os_open, real_usage = os.open, shutil.disk_usage
    # (partial: as an attribute of a class, which pathlib makes of it, a function would get `self` too)
    builtins.open, os.open, shutil.disk_usage = functools.partial(open_), functools.partial(os_open), usage

    die_in = os.path.join(HERE, "die-in")
    WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER")

    class Connection(sqlite3.Connection):
        file, before = None, 0

        def execute(self, sql, *args):
            word = sql.lstrip()[:7].upper()
            if self.file is None:
                return sqlite3.Connection.execute(self, sql, *args)
            if word.startswith("BEGIN"):
                self.before = self.total_changes
            writes = word.startswith("COMMIT") and self.total_changes != self.before or \
                word.startswith(WRITES) and not self.in_transaction
            if writes and os.path.exists(full):
                raise sqlite3.OperationalError("database or disk is full")
            r = sqlite3.Connection.execute(self, sql, *args)
            if writes and os.path.exists(die_in):
                left[0] = left[0] - 1 if left[0] is not None else int(REAL_OPEN(die_in).read() or 0)
                if left[0] <= 0:
                    os.unlink(die_in)
                    os.kill(os.getpid(), getattr(signal, "SIGKILL", 9))
            return r

    def connect(path, *a, **kw):
        conn = real_connect(path, *a, **dict(kw, factory=Connection))
        conn.file = path if str(path).startswith(home + os.sep) else None
        return conn
    left, real_connect, sqlite3.connect = [None], sqlite3.connect, connect


if HERE:
    REAL_OPEN = open
    _install()
