"""`loadcap run` from inside an agent's sandbox that blocks 127.0.0.1 (Codex CLI's default sandbox).

Such a sandbox allows no connection to the coordinator, but it does allow reading the user's files and taking
*read locks* on them. That is all this uses:

  client -> coordinator   The coordinator owns the empty file LOADCAP_HOME/run/sandbox-<port>/box. The client opens
                          it read-only and takes one-byte read locks (fcntl) far beyond its end. The offsets are the
                          message. The coordinator lists the locks with F_GETLK; the kernel says which process holds
                          each one, so neither the text nor the sender can be forged by another process.
  coordinator -> client   A small file per client in the same folder, which the sandbox can read and not write.
  "is it running?"        The coordinator holds a *write* lock on byte 0. Taking one needs a file that is open for
                          writing. (Not so for flock(), which the same question shows on macOS: see write_locked.)

So nothing a sandboxed process writes is ever opened, and no folder is shared. What it can ask for is the list in
FIELDS: queue one job for itself, leave the queue and come back to its place, ask what earlier runs of its command
needed, say which of its own children runs it, say that it ended. A client that runs inside another loadcap job is told
so, and queues nothing (run_nested.py). See "The sandbox queue" in docs/SECURITY_REVIEW.md for what this protects against.

Layout of a lock offset (63 bits):  1 | client 19 | slot 2 | index 8 | data 32 | 0
A message is JSON of at most MAX_BYTES. Index 0 holds its length and checksum and is locked last; 1.. hold four
bytes each. The last bit is always 0, so two locks never touch (the kernel would merge them).
"""
import asyncio
import errno
import io
import json
import logging
import os
import re
import secrets
import stat
import struct
import sys
import time
import urllib.error
import zlib

try:
    import fcntl
except ImportError:         # Windows: no such locks, so no sandbox queue (connect, serve)
    fcntl = None

from . import process_id, run_nested, run_retry, service

LOG = logging.getLogger("loadcap")
VERSION = 1
BASE = 1 << 62
TOP = (1 << 63) - 1
CLIENT_BITS = 19
CLIENT, SLOT, INDEX = 1 << 43, 1 << 41, 1 << 33
MAX_BYTES = 640

HELLO_WAIT_S = 10           # client: no answer to the first message for this long: the command runs without a lease
CALL_WAIT_S = 30            # client: ...to a later one, from a coordinator that is there: it runs without one, too
LEAVE_WAIT_S = 5            # client: ...to "I give up waiting" (--max-wait): it stops then in any case
END_WAIT_S = 3              # client: ...to the last one: it is not needed, the coordinator sees the process go
GONE_WAIT_S = 60            # client: a coordinator that restarts within this time finds the job still in line
FORGOTTEN_S = 15            # client: it is there, but has no answer file for us: it came back with another database
TRIES = 20                  # client: numbers tried; one lock on everything makes them all look taken

MAX_CLIENTS = 64            # server: sandboxed `loadcap run` processes at once
NEW_BURST, NEW_PER_S = 60, 0.5      # server: ...and how fast new ones are taken (each one leaves rows in the database)
MSG_BURST, MSG_PER_S = 10, 1.0      # server: ...what one of them can say (an honest one needs eight messages in all)
SCAN_PROBES, SCAN_S = 4000, 0.025   # server: most work in one look at the locks
STEP_S = 0.05               # server: ...and for the messages found, on the event loop; the others wait for the next look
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


def write_locked(fd):
    """Does a coordinator hold byte 0? The kernel gives a write lock only on a file that is open for writing, which a
    sandbox does not allow. macOS also lists flock() here, which works on any open file: those have no process id."""
    lock = getlk(fd, 0, 1)
    return lock is not None and lock[3] == fcntl.F_WRLCK and (lock[2] > 1 or sys.platform != "darwin")


def identity(pid):
    """Which process it is, as it sees itself: {pid, birth, ns}. On Linux with its pid namespace, since processes in two
    sandboxes can have the same pid there."""
    try:
        ns = os.stat("/proc/%d/ns/pid" % pid).st_ino if sys.platform.startswith("linux") else None
    except OSError:
        ns = 0
    return {"pid": inner_pid(pid), "birth": process_id.birth(pid), "ns": ns}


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


def _own_dir(name, dir_fd=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    if os.fstat(fd).st_uid != os.getuid():
        os.close(fd)
        raise OSError(errno.EPERM, "owned by another user", name)
    return fd


def private_dir(path, make=False):
    """An fd of a folder that is really there, ours, and closed to everyone else. Neither it nor the folder it is in
    (LOADCAP_HOME/run) may be a link: with a home that a sandbox can write to, it would lead anywhere."""
    parent, name = os.path.split(path)
    if make:
        os.makedirs(parent, exist_ok=True)
    up = _own_dir(parent)
    try:
        if make:
            try:
                os.mkdir(name, 0o700, dir_fd=up)
            except FileExistsError:
                pass
        fd = _own_dir(name, up)
    finally:
        os.close(up)
    try:
        if make and stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_plain(name, flags, dir_fd, mode=0o600):
    """Open a regular file of ours. Never follows a link, never waits for the other end of a FIFO."""
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, mode, dir_fd=dir_fd)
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
def folder():
    return os.path.join(service.home(), "run", "sandbox-%d" % service.port())


def usable():
    """In a sandbox that blocks the network, and asked for the coordinator that this home and port belong to?"""
    given = os.environ.get("LOADCAP_URL", "").rstrip("/")
    own = ("", "http://127.0.0.1:%d" % service.port(), "http://localhost:%d" % service.port())
    return fcntl is not None and service.sandboxed() and given in own


def connect():
    """A Client whose coordinator has answered, or None (service.problem says why): not in a sandbox, no coordinator,
    switched off, full."""
    if not usable():
        return None
    c = Client(folder())
    try:
        c.hello()
        return c
    except FileNotFoundError:
        service.problem = NOT_THERE
    except (OSError, ValueError) as e:       # (URLError and HTTPError are OSErrors)
        service.problem = why(e)
    c.close()
    return None


NOT_THERE = "it is not running, or its sandbox queue is off"


def why(e):
    """An error in words for the user."""
    if isinstance(e, urllib.error.HTTPError):
        return str(e.reason)
    if isinstance(e, urllib.error.URLError):
        return str(e.reason)
    return "it cannot be reached from inside this agent's sandbox: %s" % (getattr(e, "strerror", None) or e)


class Taken(OSError):
    """Another process is registered under our number."""


class Client(object):
    """Stands in for cli.api() in `loadcap run`: the same calls, the same answers, for the caller's own job only.

    Before the command has started, every failure is a run_retry.Gone: the command then runs without a lease. (Waiting
    for a coordinator that restarts is done in here.)"""

    def __init__(self, path):
        self.path = path
        self.fd = self.dir = None
        self.id = secrets.randbits(CLIENT_BITS)
        self.nonce = secrets.token_hex(8)
        self.who = identity(os.getpid())
        self.seq = 0
        self.pending = []           # the locks of messages that have no answer yet
        self.seen_alive = time.monotonic()
        self.last, self.missing = {}, None      # the last answer, and since when there has been none
        self.outer = None           # the lease of the job this process runs in (run_nested.py), as the coordinator sees it
        self.placed = False         # it has said which place in the queue is its own
        self.over = False           # the command runs without the queue: nothing more to say
        self.strict = False         # (or not at all: --strict)
        self.named = False          # its label was given (--label), and is not just the command line

    # One fd for the whole life of the process: closing any fd of a file drops all the process's locks on it.
    def open(self):
        self.close()
        self.dir = private_dir(self.path)
        self.fd = open_plain("box", os.O_RDONLY, self.dir)
        for _ in range(TRIES if self.seq == 0 else 0):
            # (a client that waits holds no locks: its answer file shows that the number is taken)
            if getlk(self.fd, slot_base(self.id, 0), CLIENT) is None and "%05x.json" % self.id not in os.listdir(self.dir):
                return
            self.id = secrets.randbits(CLIENT_BITS)
        if self.seq == 0:
            raise OSError(errno.EBUSY, "another process has locked the queue's file")

    def close(self):
        for fd in (self.fd, self.dir):
            if fd is not None:
                os.close(fd)
        self.fd = self.dir = None

    def hello(self):
        end = time.monotonic() + HELLO_WAIT_S
        for _ in range(TRIES):
            self.seq, self.pending, self.last, self.missing, self.placed = 0, [], {}, None, False
            self.open()
            if not self.alive():
                raise urllib.error.URLError(NOT_THERE)
            try:
                self.outer = self.call("hello", max(0.1, end - time.monotonic()), v=VERSION, n=self.nonce).get("outer")
                return
            except Taken:
                self.id = secrets.randbits(CLIENT_BITS)
        raise urllib.error.URLError("other processes keep taking its place")

    def alive(self):
        ok = self.fd is not None and write_locked(self.fd)
        if ok:
            self.seen_alive = time.monotonic()
        return ok

    def _answer(self):
        if self.dir is None:
            return {}
        try:
            with os.fdopen(open_plain("%05x.json" % self.id, os.O_RDONLY, self.dir), "rb") as f:
                r = json.loads(f.read(65536).decode("utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return r if isinstance(r, dict) else {}

    def _ours(self, r):
        """Only an answer that names this very process. Our messages, the nonce too, can be read and repeated by anyone
        who can open the file, and the coordinator then may have heard them from somebody else."""
        return r if r.get("n") == self.nonce and r.get("who") == self.who and self.who["birth"] is not None else {}

    def reply(self):
        return self._ours(self._answer())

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

    def _lock(self):
        """Say what has no answer yet (again after an interruption, or in a new file: no harm). -> said"""
        try:
            for locks in self.pending:
                for at in locks:
                    fcntl.lockf(self.fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, at)
        except OSError:         # somebody has locked the whole file (macOS: flock). A new coordinator makes a new one
            return False
        return True

    def call(self, op, wait, **fields):
        """Say it and wait for the answer. wait 0: only say it, the next call sees to the rest."""
        seq = self.seq + 1
        msg = dict(fields, op=op, q=seq)
        if not valid(msg):
            raise urllib.error.URLError("the sandbox queue does not take such a request")
        self.pending.append(encode(self.id, seq, msg))
        self.seq = seq
        end, look, sent = time.monotonic() + wait, 0.0, False
        while True:
            if not sent and self.fd is not None:
                sent = self._lock()
            if not wait:
                return {}
            answer = self._answer()
            r = self._ours(answer)
            if answer and not r and seq == 1:
                raise Taken()
            if r.get("ack", 0) >= seq:
                self.pending = []
                self.last, self.missing = r, None
                fcntl.lockf(self.fd, fcntl.LOCK_UN, CLIENT, slot_base(self.id, 0))
                if r.get("error") and r["ack"] == seq:
                    raise urllib.error.HTTPError(self.path, 400, str(r["error"]), {}, io.BytesIO(
                        json.dumps({"error": str(r["error"])}).encode("utf-8")))
                return r
            t = time.monotonic()
            if t >= end:
                raise urllib.error.URLError("it does not answer from outside this agent's sandbox")
            if t >= look:
                look = t + 1.0
                if self._reopen():
                    sent = False
                if wait >= CALL_WAIT_S and not self.alive() and t - self.seen_alive < GONE_WAIT_S:
                    end = max(end, t + HELLO_WAIT_S)        # it may be restarting
            time.sleep(0.05)

    def api(self, method, path, body=None):
        b, what = body or {}, path.strip("/").split("/")
        if self.over or (method == "POST" and what[-1] == "heartbeat"):     # (from another thread: touches nothing)
            return {}                                           # the coordinator sees that the process is there
        if method == "DELETE":      # (the lease and the session end with the job, or with this process)
            return {"ok": True}
        if method == "POST" and what[-1] == "progress" and b.get("pid"):
            return self.call("started", 0, pid=b["pid"])        # (cmd_run is not to wait: its command runs)
        if method == "POST" and what[-1] == "state" and b.get("end_reason") in WITH_REASON and b.get("reason"):
            return self.call("ended", END_WAIT_S, how=b["end_reason"], why=printable(b["reason"], 200))
        if method == "POST" and what[-1] == "state" and b.get("state") == "finished":
            return self.call("finished", END_WAIT_S, how=b.get("end_reason") or "done")
        ask = {("POST", "/sessions"): self._session, ("POST", "/jobs"): self._job, ("POST", "/leases"): self._lease,
               ("GET", "/leases"): self._leases}.get((method, path))
        if (method, what[0]) == ("GET", "jobs") and len(what) == 2:
            ask, b = self._state, what[1]
        if method == "POST" and what[-1] == "leave":
            ask = self._leave
        if ask is None:
            raise urllib.error.URLError("not available inside the agent's sandbox")
        try:
            return ask(b)
        except OSError as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                raise
            self._give_up()
            raise run_retry.Gone(why(e))

    def _give_up(self):
        """Nothing that was asked for may still be done, or stay, now that the command runs without it."""
        try:
            if self.last.get("job_id"):
                self.call("finished", 0, how="unknown" if self._can("unknown") and not self.strict else "cancelled")
            else:
                self.close()
        except OSError:
            pass
        self.over = True

    def _session(self, b):
        if self.seq > 1:        # asked for again: the coordinator has forgotten us (_mine)
            self.hello()
        return self._open(b.get("name"), b.get("task"), b.get("priority"))

    def _open(self, name, label, priority):
        named = {"named": True} if self.named and self._can("named") else {}
        return self.call("job", CALL_WAIT_S, **named, name=printable(name or "", 60) or "loadcap-run",
                         label=printable(label or "", 200) or "loadcap run", priority=priority or 2)

    def _job(self, b):
        r = self.reply()
        if not r.get("job_id"):
            r = self._open(os.path.basename(b.get("cwd") or ""), b.get("label"), None)
        if b.get("size_keys"):      # (a message of its own: beside a long label it would not fit)
            r = self.call("sizes", CALL_WAIT_S, keys=b["size_keys"])
        return r

    def _can(self, op):
        """Does the coordinator know this message? An older one would never answer it."""
        return op in (self.last.get("can") or [])

    def _lease(self, b):
        if b.get("place") and self._can("place") and not self.placed:
            self.placed = True
            self.call("place", CALL_WAIT_S, **b["place"])
        r = self.call("lease", CALL_WAIT_S, cpu=b.get("cpu_cores") or 0, ram=b.get("ram_gb") or 0,
                      gpu=bool(b.get("gpu")), vram=b.get("vram_gb") or 0, est=b.get("est_minutes") or 0,
                      guessed=b.get("guessed") or [])
        r = {k: v for k, v in r.items() if v is not None}
        return r if r.get("status") in ("queued", "granted", "refused") else dict(r, status="queued")

    def _leave(self, _):
        if not self._can("leave"):
            raise urllib.error.HTTPError(self.path, 404, "not known", {}, io.BytesIO(b"{}"))
        return self.call("leave", LEAVE_WAIT_S).get("left") or {}

    def _mine(self):
        """The coordinator's last word, also while it restarts; {} once it is there and has clearly forgotten us."""
        r, t = self.reply(), time.monotonic()
        if r:
            self.last, self.missing = r, None
        elif not self.alive():
            self.missing = None
        else:
            self.missing = self.missing or t
            if t - self.missing >= FORGOTTEN_S:
                return {}
        return self.last

    def _leases(self, _):
        self._reopen()
        if not self.alive() and time.monotonic() - self.seen_alive > GONE_WAIT_S:
            raise urllib.error.URLError("no answer for a minute")
        r = self._mine()
        if not r.get("lease_id") or r.get("status") not in ("queued", "granted", "refused"):
            return []
        return [dict({k: r[k] for k in ("job_id", "session_id") + LEASE if r.get(k) is not None}, id=r["lease_id"])]

    def _state(self, jid):
        """Our own job. There is no other that a client could ask for."""
        r = self._mine()
        if not r.get("job") or r.get("job_id") != jid:
            raise urllib.error.HTTPError(self.path, 404, "no such job", {}, io.BytesIO(b"{}"))
        return r["job"]


# ----------------------------------------------------------------------------------------------- coordinator
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1e6      # (false for NaN too)


def _text(limit):
    return lambda v: isinstance(v, str) and len(v.encode("utf-8", "replace")) <= limit


def _int(lo, hi):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _list(most, ok):
    return lambda v: isinstance(v, list) and len(v) <= most and all(ok(x) for x in v)


# what a client is told about its lease (as in GET /leases; see run_wait.py)
LEASE = ("status", "reason", "position", "cpu_cores", "ram_gb", "waiting_since", "free", "held_by")
# ...and which messages this coordinator takes that older ones did not
CAN = ["place", "leave", "unknown", "named"]

# everything a sandboxed process can say: exactly these messages, with exactly these fields
WITH_REASON = ("not_started", "failed", "cancelled")        # ends that `loadcap run` says why of
FIELDS = {
    "hello": {"v": _int(1, 1000), "n": lambda v: isinstance(v, str) and len(v) == 16 and v.isalnum() and v.isascii()},
    "job": {"name": _text(60), "label": _text(200), "priority": _int(1, 3)},
    "sizes": {"keys": _list(2, lambda k: isinstance(k, str) and re.match(r"[0-9a-f]{32}\Z", k) is not None)},
    "lease": {"cpu": _num, "ram": _num, "gpu": lambda v: isinstance(v, bool), "vram": _num, "est": _num,
              "guessed": _list(2, lambda k: k in ("cpu_cores", "ram_gb"))},
    "place": {"key": lambda k: isinstance(k, str) and re.match(r"[0-9a-f]{32}\Z", k) is not None,
              "agent": lambda v: isinstance(v, bool)},
    "leave": {},
    "started": {"pid": _int(1, 1 << 31)},
    "finished": {"how": lambda v: v in ("done", "failed", "cancelled", "refused", "unknown")},
    "ended": {"how": lambda v: v in WITH_REASON, "why": _text(200)},
}
# ...and what may be left out of one
OPTIONAL = {"job": {"named": lambda v: isinstance(v, bool)}}


def valid(msg):
    if not isinstance(msg, dict) or not isinstance(msg.get("op"), str) or msg["op"] not in FIELDS:
        return False
    want = dict(FIELDS[msg["op"]], **{k: ok for k, ok in OPTIONAL.get(msg["op"], {}).items() if k in msg})
    return set(msg) == set(want) | {"op", "q"} and _int(1, 1 << 30)(msg["q"]) and all(ok(msg[k]) for k, ok in want.items())


def inner_pid(pid):
    """Linux: the process's pid in its own pid namespace (what a sandboxed parent calls it)."""
    try:
        with open("/proc/%d/status" % pid) as f:
            return next((int(x.split()[-1]) for x in f if x.startswith("NSpid:")), pid)
    except (OSError, ValueError):
        return pid


def same_process(c, pid, started):
    return c["pid"] == pid and abs(c["started"] - started) <= 0.001


def own_child(holder, claimed):
    """The child of process `holder` that it calls `claimed`, if that child leads a session (and so a process group)
    of its own: only its own descendants can be in that group. The parent is what the kernel says. -> (pid, start
    time) or None"""
    import psutil
    from .core.procs import proc_started
    try:
        for p in psutil.Process(holder).children():
            known_as = inner_pid(p.pid) if sys.platform.startswith("linux") else p.pid
            if known_as == claimed and os.getpgid(p.pid) == p.pid == os.getsid(p.pid):
                started = proc_started(p.pid)
                return None if started is None else (p.pid, started)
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
        self.orphans = {}               # number of a client that has ended, or says so, whose command runs on -> next look
        self.heard = {}                 # number -> [messages it may still say now, when it was heard last]
        self.flooded = False
        self.said = None
        self.opened = 0                 # how often the folder was opened, which empties it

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
            if self.fd is not None and write_locked(self.fd):
                self.close()
                raise OSError(errno.EBUSY, "another coordinator serves it", self.path)
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            self._new_box()
        self.opened += 1
        for name in os.listdir(self.dir):
            if name != "box" and name not in {"%05x.json" % n for n in self.clients}:
                self._remove(name)
        for n in self.clients:
            self._write(n)

    def _new_box(self):
        """Locked before anyone else can lock it: until then it has no permissions, so nobody else can open it. (Somebody
        who can all the same, root in a Linux namespace of its own, has to win a race several times.)"""
        for i in range(5):
            name = ".box-" + secrets.token_hex(8)
            fd = open_plain(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, self.dir, 0)
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
                os.fchmod(fd, 0o600)
                os.rename(name, "box", src_dir_fd=self.dir, dst_dir_fd=self.dir)
                self.fd = fd
                return
            except OSError:
                os.close(fd)
                self._remove(name)
                if i == 4:
                    raise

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
        r = {k: c.get(k) for k in ("n", "who", "ack", "error", "session_id", "job_id", "job", "learned", "outer", "lease_id",
                                    "asked_at", "left") + LEASE}
        r["can"] = CAN
        self.put("%05x.json" % n, r)

    def put(self, name, r):
        if self.dir is None:
            return
        try:
            self._remove("." + name)
            with os.fdopen(open_plain("." + name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, self.dir), "w") as f:
                json.dump(r, f)
            os.rename("." + name, name, src_dir_fd=self.dir, dst_dir_fd=self.dir)
        except OSError as e:
            self._say("cannot write for sandboxed commands: %s" % e)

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
            if c.get("child") and not c.get("over"):
                self.core.sandbox_jobs[c["job_id"]] = 0
            # it ended while nobody was there to hear how (_finish), unless it can still say so
            c["away"] = process_id.is_gone(c["pid"], c["started"]) or bool(c.get("child") and not self._runs(c["id"], c, now=True))

    def save(self):
        self.core.db.kv_set(KV, list(self.clients.values()))

    # ------------------------------------------------------------------ looking
    def quiet(self):
        return not self.clients and getlk(self.fd, BASE, 0) is None

    def scan(self):
        """-> ([(client number, pid, birth, message)], [numbers whose process is gone]). A fixed amount of work,
        whatever is locked: the messages of known clients first, then new ones."""
        self._left, self._until = SCAN_PROBES, time.monotonic() + SCAN_S
        gone = [n for n, c in self.clients.items() if process_id.is_gone(c["pid"], c["started"])]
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
        """The complete message `seq` of client n. -> (pid, birth, message) or None"""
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
        started = process_id.birth(pid)
        if started is None or not self._has_box(pid) or word(0, pid)[0] != head:   # still the holder: the birth is its own
            return None
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return (pid, started, msg) if valid(msg) and msg["q"] == seq else None

    def _has_box(self, pid):
        """Linux: does it have the file open? A lock can outlive the process it names there (one that shared its open
        files with another, clone(CLONE_FILES)), and the pid can be another program's by now."""
        if not sys.platform.startswith("linux"):
            return True
        me = os.fstat(self.fd)
        try:
            with os.scandir("/proc/%d/fd" % pid) as fds:
                for _, f in zip(range(1000), fds):
                    try:
                        st = os.stat(f.path)
                    except OSError:
                        continue
                    if (st.st_dev, st.st_ino) == (me.st_dev, me.st_ino):
                        return True
        except OSError:
            pass
        return False

    # ------------------------------------------------------------------ acting
    def _may_speak(self, n):
        t = time.monotonic()
        left, at = self.heard.get(n, (MSG_BURST, t))
        left = min(float(MSG_BURST), left + (t - at) * MSG_PER_S)
        if left < 1:
            return False
        self.heard[n] = (left - 1, t)
        return True

    def step(self, messages, gone):
        end, answers = time.monotonic() + STEP_S, []
        for n, pid, started, msg in sorted(messages, key=lambda m: self.heard.get(m[0], (0, 0))[1]):    # (in turn)
            if answers and time.monotonic() >= end:
                self.busy_until = time.monotonic() + 2
                break
            c = self.clients.get(n)
            if c is None:
                c = self._new(n, pid, started, msg)
                if c is None:
                    continue
            elif not same_process(c, pid, started) or msg["q"] != c["ack"] + 1:
                continue
            if not self._may_speak(n):
                continue
            c["error"] = self._do(c, msg)
            c["ack"] = msg["q"]
            self.busy_until = time.monotonic() + 2
            self._status(c)
            answers.append(n)
        if answers:
            self.save()
            for n in answers:
                self._write(n)
        end = time.monotonic() + STEP_S
        for n in gone:
            self._ended(n)
            if time.monotonic() >= end:
                break
        t, poll = time.time(), time.monotonic() - self.polled >= POLL_S
        if poll:
            self.polled = time.monotonic()
        waits = self._waits() if poll and any(c.get("status") == "queued" for c in self.clients.values()) else None
        for n, c in list(self.clients.items()):
            if c.get("how") and not c.get("over") and not self._runs(n, c):
                self._finish(c)
            if waits is not None and c.get("status") == "queued" and self._status(c, waits):
                self._write(n)
            if c.get("session_id") and not c.get("over") and t - c.get("beat", 0) > HEARTBEAT_S:
                c["beat"] = t
                self._try(self.core.heartbeat, c["session_id"], {"keepalive": True, "holding": c["label"]})

    def _token(self):
        """May something new be written to the database now?"""
        t = time.monotonic()
        self.tokens = min(float(NEW_BURST), self.tokens + (t - self.token_at) * NEW_PER_S)
        self.token_at = t
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True

    def _new(self, n, pid, started, msg):
        if msg["op"] != "hello" or len(self.clients) >= MAX_CLIENTS or pid == os.getpid() or \
                any(same_process(c, pid, started) for c in self.clients.values()) or not self._token():  # (one job per process)
            return None
        c = self.clients[n] = {"id": n, "pid": pid, "started": started, "ack": 0, "n": msg["n"],
                                 "who": identity(pid), "said": []}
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
        if op in c["said"] and op not in ("lease", "leave"):    # (once each: some of them make it look at many processes)
            return "not now"
        c["said"] = sorted(set(c["said"] + [op]))
        if op == "hello":
            c["outer"] = self._outer(c["pid"])
            return None if m["v"] == VERSION else "another version of loadcap runs outside the sandbox: restart it"
        if op == "job" and not jid:
            c["label"], c["named"] = printable(m["label"], 200) or "loadcap run", m.get("named") is True
            # (private: its text is not to get out of the sandbox through a published snapshot)
            r, why = self._try(core.register_session, {"name": printable(m["name"], 60) or "loadcap-run", "private": True,
                                                       "task": c["label"], "priority": m["priority"]})
            if why:
                return why
            c.update(session_id=r["session_id"], beat=time.time())
            # (no resume_cmd, no folder: nothing of a sandboxed process may be run or opened from out here)
            r, why = self._try(core.create_job, {"session_id": c["session_id"], "backend": "mac", "label": c["label"],
                                                 "private": True, "waiter": {"pid": c["pid"], "birth": c["started"]}})
            if not why:
                c["job_id"] = r["job_id"]
            return why
        if op == "sizes" and jid:
            # Read, never taught: anyone can name the keys of any project's commands, and what a run "needs" is up to it.
            c["learned"] = core.learned_for(m["keys"])
            return None
        if op == "place" and jid:       # (boxed: what it says about itself is not enough to get a kept place, see places.py)
            c["place"] = {"key": m["key"], "agent": m["agent"], "boxed": True}
            return None
        if op == "leave" and c.get("lease_id"):
            c["left"], why = self._try(core.leave_queue, c["lease_id"], {"place": c.get("place")})
            return why
        if op == "lease" and jid and not c.get("child") and (not c.get("lease_id") or (
                c.get("status") == "released" and self._token())):      # (taken back while it waited: the reaper)
            r, why = self._try(core.request_lease, {
                "session_id": c["session_id"], "job_id": jid, "backend": "mac", "cpu_cores": m["cpu"], "ram_gb": m["ram"],
                "gpu": m["gpu"], "vram_gb": m["vram"], "est_minutes": m["est"], "guessed": m["guessed"], "private": True,
                "place": c.get("place")})
            if not why:
                c.update(lease_id=r["lease_id"], status=r["status"], asked_at=r.get("asked_at"))
            return why
        if op == "started" and jid and not c.get("child"):
            return self._started(c, m["pid"])
        if op in ("finished", "ended") and jid and not c.get("over"):
            c["how"], c["why"] = m["how"], printable(m.get("why") or "", 200) or None
            if not self._runs(c["id"], c, now=True):    # (while its command runs, its lease is in use: see step)
                self._finish(c)
            return None
        return "not now"

    def _outer(self, pid):
        """The granted lease of the job that process `pid` runs in, or None. The kernel says what it descends from, so a
        client can neither ask about a job of others nor miss its own: one that queued behind the job around it would
        wait for ever (run_nested.py)."""
        try:
            chain, group = process_id.ancestors(pid), os.getpgid(pid)
        except OSError:
            return None
        for r in self.core.db.q("SELECT l.cpu_cores, l.ram_gb, l.gpu, j.pid, j.launch_pgid, j.waiter_pid, j.waiter_birth FROM "
                                "leases l JOIN jobs j ON j.id = l.job_id WHERE l.status='granted' AND l.backend='mac' AND "
                                "j.backend='mac' AND j.state != 'finished' AND COALESCE(j.exited,0)=0 ORDER BY l.created_at DESC"):
            if run_nested.inside(r, chain, group):
                return {k: r[k] for k in ("cpu_cores", "ram_gb", "gpu")}
        return None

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
        core.sandbox_jobs[jid] = 0
        return None

    def _waits(self):
        rows = self.core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') ORDER BY created_at")
        return {r["id"]: r for r in self.core.explain_waits(rows)}

    def _status(self, c, waits=None):
        """The job and its lease as they are now. -> changed"""
        if not c.get("job_id"):
            return False
        j = self.core.job(c["job_id"], must=False)
        now_ = {"job": {k: j[k] for k in ("state", "desired", "reason")} if j else None}
        if c.get("lease_id"):
            if waits is None and c["status"] == "queued":
                waits = self._waits()
            row = (waits or {}).get(c["lease_id"]) or \
                self.core.db.one("SELECT * FROM leases WHERE id=?", (c["lease_id"],)) or {}
            now_.update({k: row.get(k) for k in LEASE})
            if row.get("status") == "queued":
                now_["waiting_since"] = row["created_at"]
            held = row.get("held_by")
            if held:                    # (`loadcap run` names the first and counts the others)
                now_["held_by"] = [{"job_id": held[0]["job_id"], "since": held[0]["since"],
                                    "label": printable(held[0]["label"] or "", 200)}] + [{}] * (len(held) - 1)
        changed = any(c.get(k) != v for k, v in now_.items())
        c.update(now_)
        return changed

    def _finish(self, c):
        """The job has ended, as the client says or because it is gone."""
        from .core.config import ENDED_AWAY
        from .run_endings import DIRECT_UNKNOWN
        core, jid, first = self.core, c["job_id"], not c.get("over")
        c["over"] = True
        j = core.job(jid, must=False) or {}
        how, why = c.get("how"), c.get("why")
        if not how and c.get("away"):       # (one that waited may have run its command directly by now)
            how, why = "unknown", ENDED_AWAY
        elif how == "unknown":
            why = DIRECT_UNKNOWN
        how = how or ("stopped" if c.get("child") else "cancelled")
        # "wrapper": a job that was stopped stays as it is, though its command has ended. Not one that check_jobs only
        # took for crashed, because this word of its end came late.
        stays = j.get("state") != "needs_relaunch" or j.get("desired") == "paused" or bool(j.get("relaunches"))
        self._try(core.report_state, jid, {"state": "finished", "exited": True, "end_reason": how, "reason": why,
                                           "wrapper": how not in ("cancelled", "refused", "not_started") and stays})
        core.sandbox_jobs.pop(jid, None)
        if first:
            if c.get("lease_id"):
                self._try(core.release_lease, c["lease_id"])
            self._try(core.end_session, c["session_id"])

    def _runs(self, n, c, now=False):
        """Does the command of a client that has ended, or says that it has, still run? Looked at every ORPHAN_S."""
        if not now and time.monotonic() < self.orphans.get(n, 0):
            return True
        self.orphans[n] = time.monotonic() + ORPHAN_S
        return self.core._group_state(c["job_id"]) in ("alive", "unknown")

    def _ended(self, n):
        """The client's process is gone. Its job ends with it, unless the command itself runs on (the client was
        killed): then the job and its lease stay until that has ended too."""
        c, core = self.clients[n], self.core
        j = core.job(c["job_id"], must=False) if c.get("job_id") else None
        if j is not None and j["state"] != "finished":
            if self._runs(n, c):
                return
            self._finish(c)
            j = core.job(j["id"])
            if j["state"] != "finished" and not (j["state"] == "paused" and j["reason"] == "user") and not j["relaunches"]:
                # Stopped by the guard, say. Nothing can start it again (its command is not known out here), so it
                # does not stay listed. One that the user stopped does, like any other, until they cancel it.
                self._try(core.report_state, j["id"], {"state": "finished", "exited": True, "end_reason": c.get("how") or "stopped"})
        elif c.get("session_id") and not c.get("over"):
            self._try(core.end_session, c["session_id"])
        core.sandbox_jobs.pop(c.get("job_id"), None)
        del self.clients[n]
        self.orphans.pop(n, None)
        self.heard.pop(n, None)
        self._remove("%05x.json" % n)
        self.save()

    def wait(self):
        if self.flooded:
            return FLOOD_TICK_S
        return BUSY_TICK_S if time.monotonic() < self.busy_until else TICK_S


async def serve(core, path):
    """The coordinator's loop. With no sandboxed client it asks the kernel one question every TICK_S."""
    if fcntl is None:
        return
    from . import sandbox_status
    s = Server(core, path)
    s.load()
    status = sandbox_status.Writer(s)
    while True:
        try:
            if s.ready():
                status.tick()
                if not s.quiet():
                    s.step(*await asyncio.to_thread(s.scan))
        except Exception:
            LOG.exception("sandbox queue")
            await asyncio.sleep(5)
        await asyncio.sleep(s.wait())
