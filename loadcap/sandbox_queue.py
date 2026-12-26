"""`loadcap run` from inside an agent's sandbox that blocks 127.0.0.1 (Codex CLI's default sandbox).

Such a sandbox allows no connection to the coordinator, but it does allow reading the user's files and taking
*read locks* on them. That is all this uses:

  client -> coordinator   The coordinator owns the empty file LOADCAP_HOME/run/sandbox-<port>/box. The client opens
                          it read-only and takes one-byte read locks (fcntl) far beyond its end. The offsets are the
                          message. The coordinator lists the locks with F_GETLK; the kernel says which process holds
                          each one, so neither the text nor the sender can be forged by another process.
  coordinator -> client   A small file per client in the same folder, which the sandbox can read and not write.
  "is it running?"        The coordinator holds a *write* lock on byte 0. Nobody who can only read the file can.

So nothing a sandboxed process writes is ever opened, and no folder is shared. What it can ask for is the list in
FIELDS: queue one job for itself, say which of its own children runs it, say that it ended. See "The sandbox queue" in
docs/SECURITY_REVIEW.md for what this protects against.

Layout of a lock offset (63 bits):  1 | client 19 | slot 2 | index 8 | data 32 | 0
A message is JSON of at most MAX_BYTES. Index 0 holds its length and checksum and is locked last; 1.. hold four
bytes each. The last bit is always 0, so two locks never touch (the kernel would merge them).
"""
import asyncio
import errno
import fcntl
import io
import json
import logging
import os
import secrets
import stat
import struct
import sys
import time
import urllib.error
import zlib

LOG = logging.getLogger("loadcap")
VERSION = 1
BASE = 1 << 62
TOP = (1 << 63) - 1
CLIENT_BITS = 19
CLIENT, SLOT, INDEX = 1 << 43, 1 << 41, 1 << 33
MAX_BYTES = 640

HELLO_WAIT_S = 10           # client: no answer to the first message for this long: the command runs without a lease
CALL_WAIT_S = 30            # client: ...to a later one: an error, as when the coordinator cannot be reached
END_WAIT_S = 3              # client: ...to the last one: it is not needed, the coordinator sees the process go
GONE_WAIT_S = 60            # client: a coordinator that restarts within this time finds the job still in line

MAX_CLIENTS = 64            # server: sandboxed `loadcap run` processes at once
NEW_BURST, NEW_PER_S = 60, 0.5      # server: ...and how fast new ones are taken (each one leaves rows in the database)
SCAN_PROBES, SCAN_S = 4000, 0.025   # server: most work in one look at the locks
TICK_S, BUSY_TICK_S, FLOOD_TICK_S = 0.5, 0.1, 3.0
HEARTBEAT_S = 20
POLL_S = 1.0                # server: a waiting lease is looked at this often (the client asks every 2 s)
ORPHAN_S = 5                # server: ...and the command of a client that was killed
CHECK_FILES_S = 10
KV = "sandbox_clients"


# --------------------------------------------------------------------------------------------- lock messages
_FLOCK = "qqihh" if sys.platform == "darwin" else "hhqqi4x"      # struct flock (64-bit)


def getlk(fd, start, length):
    """A lock of another process in [start, start+length), or None. -> (start, length, pid, type)"""
    if sys.platform == "darwin":
        r = fcntl.fcntl(fd, fcntl.F_GETLK, struct.pack(_FLOCK, start, length, 0, fcntl.F_WRLCK, 0))
        at, n, pid, kind, _ = struct.unpack(_FLOCK, r)
    else:
        r = fcntl.fcntl(fd, fcntl.F_GETLK, struct.pack(_FLOCK, fcntl.F_WRLCK, 0, start, length, 0))
        kind, _, at, n, pid = struct.unpack(_FLOCK, r)
    return None if kind == fcntl.F_UNLCK else (at, n, pid, kind)


def slot_base(client, seq):
    return BASE + client * CLIENT + (seq % 4) * SLOT


def encode(client, seq, msg):
    """The offsets that say `msg`, the header last."""
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError("message too long")
    words = [int.from_bytes(raw[i:i + 4].ljust(4, b"\0"), "big") for i in range(0, len(raw), 4)]
    head = len(raw) << 22 | zlib.crc32(raw) >> 10
    base = slot_base(client, seq)
    return [base + i * INDEX + (w << 1) for i, w in enumerate(words, 1)] + [base + (head << 1)]


def private_dir(path, make=False):
    """An fd of a folder that is really there (no link), ours, and closed to everyone else."""
    if make:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid():
            raise OSError(errno.EPERM, "owned by another user", path)
        if make and stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_plain(name, flags, dir_fd):
    """Open a regular file of ours. Never follows a link, never waits for the other end of a FIFO."""
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise OSError(errno.EPERM, "not a file of ours", name)
    return fd


def same_file(fd, name, dir_fd=None):
    try:
        a, b = os.fstat(fd), os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def printable(v, limit):
    """Text of a sandboxed process ends up in the user's terminal (`loadcap status`): no control characters."""
    s = "".join(c if c.isprintable() else " " for c in v)
    return s.encode("utf-8", "replace")[:limit].decode("utf-8", "ignore").strip()


# ---------------------------------------------------------------------------------------------------- client
def sandboxed():
    """In the sandbox of Codex CLI, or of Claude Code: both say so."""
    return os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1" or os.environ.get("SANDBOX_RUNTIME") == "1"


def folder():
    from . import service
    return os.path.join(service.home(), "run", "sandbox-%d" % service.port())


def connect():
    """A Client whose coordinator has answered, or None: not in a sandbox, no coordinator, switched off, full."""
    from . import service
    given = os.environ.get("LOADCAP_URL", "").rstrip("/")
    own = ("", "http://127.0.0.1:%d" % service.port(), "http://localhost:%d" % service.port())
    if not sandboxed() or given not in own:
        return None
    c = Client(folder())
    try:
        c.open()
        if c.alive():
            c.call("hello", HELLO_WAIT_S, v=VERSION, n=c.nonce)
            return c
    except (OSError, ValueError):       # (URLError and HTTPError are OSErrors)
        pass
    c.close()
    return None


class Client(object):
    """Stands in for cli.api() in `loadcap run`: the same calls, the same answers, for the caller's own job only."""

    def __init__(self, path):
        self.path = path
        self.fd = self.dir = None
        self.id = secrets.randbits(CLIENT_BITS)
        self.nonce = secrets.token_hex(8)
        self.seq = 0
        self.pending = []           # the locks of messages that have no answer yet
        self.seen_alive = time.monotonic()

    # One fd for the whole life of the process: closing any fd of a file drops all the process's locks on it.
    def open(self):
        self.close()
        self.dir = private_dir(self.path)
        self.fd = open_plain("box", os.O_RDONLY, self.dir)
        while self.seq == 0 and getlk(self.fd, slot_base(self.id, 0), CLIENT):
            self.id = secrets.randbits(CLIENT_BITS)     # somebody uses this number

    def close(self):
        for fd in (self.fd, self.dir):
            if fd is not None:
                os.close(fd)
        self.fd = self.dir = None

    def alive(self):
        lock = getlk(self.fd, 0, 1) if self.fd is not None else None
        ok = lock is not None and lock[3] == fcntl.F_WRLCK
        if ok:
            self.seen_alive = time.monotonic()
        return ok

    def reply(self):
        if self.dir is None:
            return {}
        try:
            with os.fdopen(open_plain("%05x.json" % self.id, os.O_RDONLY, self.dir), "rb") as f:
                r = json.loads(f.read(65536).decode("utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return r if isinstance(r, dict) and r.get("n") == self.nonce else {}

    def _reopen(self):
        """The coordinator has made a new file (its folder had been removed): move to it. -> moved"""
        if self.fd is not None and same_file(self.dir, self.path) and same_file(self.fd, "box", self.dir):
            return False
        try:
            self.open()
        except OSError:
            self.close()
            return False
        return True

    def call(self, op, wait, **fields):
        """Say it and wait for the answer. wait 0: only say it, the next call sees to the rest."""
        seq = self.seq + 1
        self.pending.append(encode(self.id, seq, dict(fields, op=op, q=seq)))
        self.seq = seq
        end, look, sent = time.monotonic() + wait, 0.0, False
        while True:
            if not sent and self.fd is not None:
                for locks in self.pending:      # (again after an interruption, or in a new file: no harm)
                    for at in locks:
                        fcntl.lockf(self.fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, at)
                sent = True
            if not wait:
                return {}
            r = self.reply()
            if r.get("ack", 0) >= seq:
                self.pending = []
                fcntl.lockf(self.fd, fcntl.LOCK_UN, CLIENT, slot_base(self.id, 0))
                if r.get("error") and r["ack"] == seq:
                    raise urllib.error.HTTPError(self.path, 400, "refused", {}, io.BytesIO(
                        json.dumps({"error": str(r["error"])}).encode("utf-8")))
                return r
            t = time.monotonic()
            if t >= end:
                raise urllib.error.URLError("the coordinator does not answer from outside the sandbox")
            if t >= look:
                look = t + 1.0
                if self._reopen():
                    sent = False
            time.sleep(0.05)

    def api(self, method, path, body=None):
        b = body or {}
        what = path.strip("/").split("/")
        if method == "POST" and what[-1] == "heartbeat":        # (from another thread: touches nothing)
            return {}                                           # the coordinator sees that the process is there
        if (method, path) == ("POST", "/sessions"):
            return self._job(b.get("name"), b.get("task"), b.get("priority"))
        if (method, path) == ("POST", "/jobs"):
            r = self.reply()
            return r if r.get("job_id") else self._job(os.path.basename(b.get("cwd") or ""), b.get("label"), None)
        if (method, path) == ("POST", "/leases"):
            return self.call("lease", CALL_WAIT_S, cpu=b.get("cpu_cores") or 0, ram=b.get("ram_gb") or 0,
                             gpu=bool(b.get("gpu")), vram=b.get("vram_gb") or 0, est=b.get("est_minutes") or 0)
        if (method, path) == ("GET", "/leases"):
            return self._leases()
        if method == "POST" and what[-1] == "progress" and b.get("pid"):
            return self.call("started", 0, pid=b["pid"])        # (cmd_run forwards signals only after this returns)
        if method == "POST" and what[-1] == "state" and b.get("state") == "finished":
            return self.call("finished", END_WAIT_S, how=b.get("end_reason") or "done")
        if method == "DELETE":      # (the lease and the session end with the job, or with this process)
            return {"ok": True}
        raise urllib.error.URLError("not available inside the agent's sandbox")

    def _job(self, name, label, priority):
        return self.call("job", CALL_WAIT_S, name=printable(name or "", 60) or "loadcap-run",
                         label=printable(label or "", 200) or "loadcap run", priority=priority or 2)

    def _leases(self):
        self._reopen()
        if not self.alive() and time.monotonic() - self.seen_alive > GONE_WAIT_S:
            raise urllib.error.URLError("it has stopped")
        r = self.reply()
        if not r.get("lease_id") or r.get("status") not in ("queued", "granted", "refused"):
            return []
        return [dict({k: r.get(k) for k in ("job_id", "session_id", "status", "reason", "position")}, id=r["lease_id"])]


# ----------------------------------------------------------------------------------------------- coordinator
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1e6      # (false for NaN too)


def _text(limit):
    return lambda v: isinstance(v, str) and len(v.encode("utf-8", "replace")) <= limit


def _int(lo, hi):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


# everything a sandboxed process can say: exactly these messages, with exactly these fields
FIELDS = {
    "hello": {"v": _int(1, 1000), "n": lambda v: isinstance(v, str) and len(v) == 16 and v.isalnum() and v.isascii()},
    "job": {"name": _text(60), "label": _text(200), "priority": _int(1, 3)},
    "lease": {"cpu": _num, "ram": _num, "gpu": lambda v: isinstance(v, bool), "vram": _num, "est": _num},
    "started": {"pid": _int(1, 1 << 31)},
    "finished": {"how": lambda v: v in ("done", "failed", "cancelled")},
}


def valid(msg):
    if not isinstance(msg, dict) or not isinstance(msg.get("op"), str) or msg["op"] not in FIELDS:
        return False
    want = FIELDS[msg["op"]]
    return set(msg) == set(want) | {"op", "q"} and _int(1, 1 << 30)(msg["q"]) and all(ok(msg[k]) for k, ok in want.items())


def inner_pid(pid):
    """Linux: the process's pid in its own pid namespace (what a sandboxed parent calls it)."""
    try:
        with open("/proc/%d/status" % pid) as f:
            return next((int(x.split()[-1]) for x in f if x.startswith("NSpid:")), pid)
    except (OSError, ValueError):
        return pid


def same_process(c, pid, started):
    from .core.config import PID_START_TOLERANCE_S
    return c["pid"] == pid and abs(c["started"] - started) <= PID_START_TOLERANCE_S


def own_child(holder, claimed):
    """The child of process `holder` that it calls `claimed`, if that child leads a session (and so a process group)
    of its own: only its own descendants can be in that group. The parent is what the kernel says. -> (pid, start
    time) or None"""
    import psutil
    try:
        for p in psutil.Process(holder).children():
            known_as = inner_pid(p.pid) if sys.platform.startswith("linux") else p.pid
            if known_as == claimed and os.getpgid(p.pid) == p.pid == os.getsid(p.pid):
                return p.pid, p.create_time()
    except (psutil.Error, OSError):
        pass
    return None


class Server(object):
    """The coordinator's side. scan() only looks (it may run in a thread); step() acts, on the event loop."""

    def __init__(self, core, path):
        self.core, self.path = core, path
        self.fd = self.dir = None
        self.clients = {}               # number -> what is known about that client (kept in the database, see load)
        self.tokens, self.token_at = float(NEW_BURST), time.monotonic()
        self.checked = self.busy_until = self.polled = -1e9
        self.orphans = {}               # number of a killed client whose command runs on -> when to look again
        self.flooded = False
        self.said = None

    # ------------------------------------------------------------------ files
    def open(self):
        """-> serving. The file is made anew unless a coordinator holds its lock (then that one serves) or it is a
        plain file of ours that this one can lock (then clients that wait across a restart keep their locks)."""
        self.close()
        self.dir = private_dir(self.path, make=True)
        try:
            self.fd = open_plain("box", os.O_RDWR, self.dir)
            fcntl.lockf(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
        except OSError:
            other = getlk(self.fd, 0, 1) if self.fd is not None else None
            if other is not None and other[3] == fcntl.F_WRLCK:
                self.close()
                raise OSError(errno.EBUSY, "another coordinator serves it", self.path)
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            self._remove(".box")
            self.fd = open_plain(".box", os.O_RDWR | os.O_CREAT | os.O_EXCL, self.dir)
            fcntl.lockf(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)       # locked before anyone can see it
            os.rename(".box", "box", src_dir_fd=self.dir, dst_dir_fd=self.dir)
        for name in os.listdir(self.dir):
            if name != "box" and name not in {"%05x.json" % n for n in self.clients}:
                self._remove(name)
        for n in self.clients:
            self._write(n)

    def close(self):
        fds, self.fd, self.dir = (self.fd, self.dir), None, None
        for fd in fds:
            if fd is not None:
                os.close(fd)

    def _remove(self, name):
        if self.dir is None:
            return
        try:
            os.unlink(name, dir_fd=self.dir)        # (a link itself, never what it points to)
        except OSError:
            pass

    def _write(self, n):
        """A new file renamed into place: nothing that was put at that name is ever followed or written to."""
        if self.dir is None:        # no folder right now: open() writes them all
            return
        c = self.clients[n]
        r = {k: c.get(k) for k in ("n", "ack", "error", "session_id", "job_id", "lease_id", "status", "reason", "position")}
        name = "%05x.json" % n
        try:
            self._remove("." + name)
            with os.fdopen(open_plain("." + name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, self.dir), "w") as f:
                json.dump(r, f)
            os.rename("." + name, name, src_dir_fd=self.dir, dst_dir_fd=self.dir)
        except OSError as e:
            self._say("cannot answer a sandboxed loadcap run: %s" % e)

    def _say(self, what):
        if what != self.said:
            self.said = what
            LOG.warning("sandbox queue: %s", what)

    def ready(self):
        """The files are there and ours; looked at every CHECK_FILES_S."""
        t = time.monotonic()
        if t - self.checked < CHECK_FILES_S:
            return self.fd is not None
        self.checked = t
        if self.fd is not None and same_file(self.dir, self.path) and same_file(self.fd, "box", self.dir):
            return True
        try:
            self.open()
            self.said = None
            return True
        except OSError as e:
            self.close()
            self._say("off for now: %s" % e)
            return False

    # ------------------------------------------------------------------ what survives a restart
    def load(self):
        for c in self.core.db.kv_get(KV, None) or []:
            self.clients[c["id"]] = c

    def save(self):
        self.core.db.kv_set(KV, list(self.clients.values()))

    # ------------------------------------------------------------------ looking
    def quiet(self):
        return not self.clients and getlk(self.fd, BASE, 0) is None

    def scan(self):
        """-> ([(client number, pid, start time, message)], [numbers whose process is gone]). A fixed amount of work,
        whatever is locked: the messages of known clients first, then new ones."""
        from .core.procs import proc_state
        self._left, self._until = SCAN_PROBES, time.monotonic() + SCAN_S
        gone = [n for n, c in self.clients.items() if proc_state(c["pid"], c["started"]) == "dead"]
        found = [(n, self._read(n, c["ack"] + 1)) for n, c in self.clients.items() if n not in gone]
        ranges = [(BASE, TOP)]
        while ranges and self._go():
            lo, hi = ranges.pop()
            lock = getlk(self.fd, lo, hi - lo)
            if lock is None:
                continue
            at, size = lock[0], lock[1]
            if size == 1:
                n = (at - BASE) // CLIENT
                a, b = BASE + n * CLIENT, BASE + (n + 1) * CLIENT
                if n not in self.clients:
                    found.append((n, self._read(n, 1)))
            else:                           # not a message: step over it
                a, b = at, at + size if size else hi
            # (which of several locks F_GETLK names first is up to the system: look on both sides)
            ranges += [(x, y) for x, y in ((lo, a), (b, hi)) if x < y]
        self.flooded = bool(ranges)
        return [(n,) + m for n, m in found if m], gone

    def _go(self):
        self._left -= 1
        return self._left >= 0 and time.monotonic() < self._until

    def _read(self, n, seq):
        """The complete message `seq` of client n. -> (pid, start time, message) or None"""
        from .core.procs import proc_started
        base = slot_base(n, seq)

        def word(i, pid=None):
            lock = getlk(self.fd, base + i * INDEX, INDEX) if self._go() else None
            if lock is None or lock[1] != 1 or lock[2] <= 1 or (pid is not None and lock[2] != pid):
                return None, None
            return (lock[0] - base - i * INDEX) >> 1, lock[2]

        head, pid = word(0)
        if head is None or not 0 < head >> 22 <= MAX_BYTES:
            return None
        size, raw = head >> 22, b""
        for i in range(1, (size + 3) // 4 + 1):
            w, _ = word(i, pid)
            if w is None:
                return None
            raw += w.to_bytes(4, "big")
        raw = raw[:size]
        if zlib.crc32(raw) >> 10 != head & 0x3fffff:
            return None
        started = proc_started(pid)
        if started is None or word(0, pid)[0] != head:      # still the holder: the start time is that process's
            return None
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return (pid, started, msg) if valid(msg) and msg["q"] == seq else None

    # ------------------------------------------------------------------ acting
    def step(self, messages, gone):
        for n, pid, started, msg in messages:
            c = self.clients.get(n)
            if c is None:
                c = self._new(n, pid, started, msg)
                if c is None:
                    continue
            elif not same_process(c, pid, started) or msg["q"] != c["ack"] + 1:
                continue
            c["error"] = self._do(c, msg)
            c["ack"] = msg["q"]
            self.busy_until = time.monotonic() + 2
            self._status(c)
            self.save()
            self._write(n)
        for n in gone:
            self._ended(n)
        t, poll = time.time(), time.monotonic() - self.polled >= POLL_S
        if poll:
            self.polled = time.monotonic()
        for n, c in list(self.clients.items()):
            if poll and c.get("status") == "queued" and self._status(c):
                self._write(n)
            if c.get("session_id") and not c.get("over") and t - c.get("beat", 0) > HEARTBEAT_S:
                c["beat"] = t
                self._try(self.core.heartbeat, c["session_id"], {"keepalive": True, "holding": c["label"]})

    def _new(self, n, pid, started, msg):
        t = time.monotonic()
        self.tokens = min(float(NEW_BURST), self.tokens + (t - self.token_at) * NEW_PER_S)
        self.token_at = t
        if msg["op"] != "hello" or self.tokens < 1 or len(self.clients) >= MAX_CLIENTS or pid == os.getpid() or \
                any(same_process(c, pid, started) for c in self.clients.values()):      # one job per process
            return None
        self.tokens -= 1
        c = self.clients[n] = {"id": n, "pid": pid, "started": started, "ack": 0, "n": msg["n"]}
        return c

    def _try(self, fn, *args):
        """-> (result, None) or (None, why). A message that upsets the core is answered, never repeated."""
        from .core.validate import ApiError
        try:
            return fn(*args), None
        except ApiError as e:
            return None, e.msg
        except Exception:
            LOG.exception("sandbox queue")
            return None, "internal error (see logs/coordinator.log)"

    def _do(self, c, m):
        """One message of client c. -> None or why not"""
        core, op, jid = self.core, m["op"], c.get("job_id")
        if op == "hello":
            return None if m["v"] == VERSION else "another version of loadcap runs outside the sandbox: restart it"
        if op == "job" and not jid:
            c["label"] = printable(m["label"], 200) or "loadcap run"
            r, why = self._try(core.register_session, {"name": printable(m["name"], 60) or "loadcap-run",
                                                       "task": c["label"], "priority": m["priority"]})
            if why:
                return why
            c.update(session_id=r["session_id"], beat=time.time())
            # (no resume_cmd, no folder: nothing of a sandboxed process may be run or opened from out here)
            r, why = self._try(core.create_job, {"session_id": c["session_id"], "backend": "mac", "label": c["label"]})
            if not why:
                c["job_id"] = r["job_id"]
            return why
        if op == "lease" and jid and not c.get("lease_id"):
            r, why = self._try(core.request_lease, {
                "session_id": c["session_id"], "job_id": jid, "backend": "mac", "cpu_cores": m["cpu"], "ram_gb": m["ram"],
                "gpu": m["gpu"], "vram_gb": m["vram"], "est_minutes": m["est"]})
            if not why:
                c.update(lease_id=r["lease_id"], status=r["status"], reason=r["reason"], position=r.get("position"))
            return why
        if op == "started" and jid and not c.get("child"):
            return self._started(c, m["pid"])
        if op == "finished" and jid and not c.get("over"):
            # (as `loadcap run` reports it over HTTP)
            self._finish(c, {"end_reason": m["how"], "wrapper": m["how"] != "cancelled"})
            return None
        return "not now"

    def _started(self, c, claimed):
        from .core.config import PID_START_TOLERANCE_S
        core, jid = self.core, c["job_id"]
        child = own_child(c["pid"], claimed)
        if child is None:
            return "that is not a child of yours that leads its own process group"
        _, why = self._try(core.progress, jid, {"pid": child[0], "self_pid": True, "self_pgid": True, "step": 0})
        if why:
            return why
        g = core.groups.get(jid)
        if g is None or g["pgid"] != child[0] or abs(g["started"] - child[1]) > PID_START_TOLERANCE_S or \
                (own_child(c["pid"], claimed) or (0, 0))[0] != child[0]:
            # it ended just then, and its pid may be another process's by now: no authority over that
            core.groups.pop(jid, None)
            core._self_pids.pop(jid, None)
            core.db.update("jobs", "id", jid, {"pid": None, "pid_started": None, "pid_self": 0, "launch_pgid": None,
                                               "launch_started": None})
            return "it has ended"
        c["child"] = True
        return None

    def _status(self, c):
        """The lease as it is now. -> changed"""
        if not c.get("lease_id"):
            return False
        row = self.core.db.one("SELECT status, reason FROM leases WHERE id=?", (c["lease_id"],)) or {}
        pos = None
        if row.get("status") == "queued":
            pos = next((q["position"] for q in self.core.queue() if q["id"] == c["lease_id"]), None)
        now_ = {"status": row.get("status"), "reason": row.get("reason"), "position": pos}
        changed = any(c.get(k) != v for k, v in now_.items())
        c.update(now_)
        return changed

    def _finish(self, c, report):
        core = self.core
        c["over"] = True
        self._try(core.report_state, c["job_id"], dict(report, state="finished", exited=True))
        if c.get("lease_id"):
            self._try(core.release_lease, c["lease_id"])
        self._try(core.end_session, c["session_id"])

    def _ended(self, n):
        """The client's process is gone. Its job ends with it, unless the command itself runs on (the client was
        killed): then the job and its lease stay until that has ended too."""
        c = self.clients[n]
        j = self.core.job(c["job_id"], must=False) if c.get("job_id") else None
        if j is not None and not c.get("over"):
            if time.monotonic() < self.orphans.get(n, 0):
                return
            self.orphans[n] = time.monotonic() + ORPHAN_S
            if self.core._group_state(j["id"]) in ("alive", "unknown"):
                return
            # (a job the user stopped stays listed, as any other: see report_state, "wrapper")
            self._finish(c, {"end_reason": "stopped" if c.get("child") else "cancelled", "wrapper": j["state"] == "paused"})
        elif c.get("session_id") and not c.get("over"):
            self._try(self.core.end_session, c["session_id"])
        del self.clients[n]
        self.orphans.pop(n, None)
        self._remove("%05x.json" % n)
        self.save()

    def wait(self):
        if self.flooded:
            return FLOOD_TICK_S
        return BUSY_TICK_S if time.monotonic() < self.busy_until else TICK_S


async def serve(core, path):
    """The coordinator's loop. With no sandboxed client it asks the kernel one question every TICK_S."""
    s = Server(core, path)
    s.load()
    while True:
        try:
            if s.ready() and not s.quiet():
                s.step(*await asyncio.to_thread(s.scan))
        except Exception:
            LOG.exception("sandbox queue")
            await asyncio.sleep(5)
        await asyncio.sleep(s.wait())
