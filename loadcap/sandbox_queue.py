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
needed, say which of its own children runs it, say that it ended and what it used. A client that runs inside another
loadcap job is told so, and queues nothing (run_nested.py). See "The sandbox queue" in docs/SECURITY_REVIEW.md for what
this protects against. Here: what both sides need, and `loadcap run`'s side. The coordinator's: sandbox_server.py.

Layout of a lock offset (63 bits):  1 | client 19 | slot 2 | index 8 | data 32 | 0
A message is JSON of at most MAX_BYTES. Index 0 holds its length and checksum and is locked last; 1.. hold four
bytes each. The last bit is always 0, so two locks never touch (the kernel would merge them).
"""
import errno
import io
import json
import os
import re
import secrets
import stat
import struct
import sys
import threading
import time
import urllib.error
import zlib

try:
    import fcntl
except ImportError:         # Windows: no such locks, so no sandbox queue (connect, serve)
    fcntl = None

from . import process_id, run_endings, run_memory, run_retry, service, slots_cmd

VERSION = 1
BASE = 1 << 62
TOP = (1 << 63) - 1
CLIENT_BITS = 19
CLIENT, SLOT, INDEX = 1 << 43, 1 << 41, 1 << 33
MAX_BYTES = 640

HELLO_WAIT_S = 10           # no answer to the first message for this long: the command runs without a lease
CALL_WAIT_S = 30            # ...to a later one, from a coordinator that is there: it runs without one, too
LEAVE_WAIT_S = 5            # ...to "I give up waiting" (--max-wait): it stops then in any case
END_WAIT_S = 3              # ...to the last one: it is not needed, the coordinator sees the process go
AWAY_S = 4                  # a coordinator that is away for this long while the command waits: it says so
GONE_WAIT_S = 60            # a coordinator that restarts within this time finds the job still in line
FORGOTTEN_S = 15            # it is there, but has no answer file for us: it came back with another database
LOOK_S = 0.01               # it looks for an answer this often
TRIES = 20                  # numbers tried; one lock on everything makes them all look taken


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
    if pid == os.getpid() and sys.platform.startswith("linux"):
        try:        # (some sandboxes with process ids of their own leave the /proc of outside in place, where it has another number)
            pid = int(os.readlink("/proc/self"))
        except (OSError, ValueError):
            pass
    try:
        ns = os.stat("/proc/%d/ns/pid" % pid).st_ino if sys.platform.startswith("linux") else None
    except OSError:
        ns = 0
    return {"pid": inner_pid(pid), "birth": process_id.birth(pid), "ns": ns}


def slot_base(client, seq):
    return BASE + client * CLIENT + (seq % 4) * SLOT


def encode(client, seq, msg):
    """The offsets that say `msg`, the header last."""
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "replace")     # (as cli.api)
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
        raise OSError(errno.EPERM, OTHER_USER, name)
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


def network():
    """Linux: a number for the network this process is in, the same for all that share it. None: not known."""
    try:
        return os.stat("/proc/self/ns/net").st_ino if sys.platform.startswith("linux") else None
    except OSError:
        return None


def network_file():
    return os.path.join(service.home(), "run", "network")


_network = None         # the coordinator's, open and locked for as long as it runs


def say_network():
    """The coordinator, once the data folder is its own: other_network() reads it. Always a new file that nobody else can open before it
    is locked: a sandboxed command may read-lock the one that is there, and then nobody in a sandbox or container found us."""
    global _network
    if network() is None:
        return
    new = network_file() + ".new"
    if os.path.lexists(new):
        os.unlink(new)
    f = os.fdopen(os.open(new, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0), "w")
    try:
        f.write(str(network()))
        f.flush()
        fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.fchmod(f.fileno(), 0o600)
        os.rename(new, network_file())
    except OSError:
        f.close()
        raise
    _network = f


def other_network():
    """Does our coordinator run in a network that this process is not in, and can it see this process? Then the port says nothing
    here. (A coordinator that was started inside a sandbox sees nobody outside.) Only LOADCAP_HOME/run is read: all that a container
    needs to be shown."""
    mine = network()
    if mine is None or _network:        # (closing the file would drop the coordinator's lock)
        return False
    try:
        with open(network_file(), "rb") as f:
            if int(f.read(40)) == mine:
                return False
            lock = getlk(f.fileno(), 0, 1)
    except (OSError, ValueError):
        return False
    return lock is not None and lock[3] == fcntl.F_WRLCK and (lock[2] <= 0 or inner_pid(lock[2]) == lock[2])


def usable():
    """In a sandbox that blocks the network, and asked for the coordinator that this home and port belong to?"""
    return fcntl is not None and service.sandboxed() and run_endings.ours()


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
OTHER_USER = "it runs as another user. In a container: start that with --user and the numbers that `id -u` and `id -g` say outside"
UNSEEN = "unseen"           # [[number, key of NOT_SEEN], ...]: who asks, and why the coordinator can't see that process
CANNOT_SEE = "it runs in another container and doesn't see the processes of this one: start its container with --pid=host"
OTHER_GROUP = "it runs with another group, so Linux hides this process from it. In a container: start that with --user and the numbers that " \
              "`id -u` and `id -g` say in a new terminal outside (after `newgrp` the second one is another)"
NOT_SEEN = {"container": CANNOT_SEE, "group": OTHER_GROUP}


def why(e):
    """An error in words for the user."""
    if isinstance(e, urllib.error.URLError):        # (an HTTPError is one)
        return str(e.reason)
    if getattr(e, "strerror", None) == OTHER_USER:
        return OTHER_USER
    return "it cannot be reached from inside this agent's sandbox: %s" % (getattr(e, "strerror", None) or e)


class Taken(OSError):
    """Another process is registered under our number."""


def _http_error(code, text):
    return urllib.error.HTTPError("", code, text, {}, io.BytesIO(json.dumps({"error": text}).encode("utf-8")))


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
        self.talks = threading.RLock()      # (one message after the other: run_limits.Follow is a thread of its own)
        self.say_away, self.told = None, False      # (run_retry.Patient's, set by run_cmd.Run); it has said so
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

    def _unseen(self, since):
        """What the coordinator has said since then about why it can't see us, or None. (Us, not somebody else who asks: it may just be slow
        to answer.)"""
        if self.dir is None or time.time() - since <= 1.5:
            return None
        try:
            with os.fdopen(open_plain(UNSEEN, os.O_RDONLY, self.dir), "rb") as f:
                return NOT_SEEN.get(dict(json.loads(f.read(65536).decode("utf-8"))).get(self.id)) if os.fstat(f.fileno()).st_mtime > since else None
        except (OSError, ValueError, TypeError):
            return None

    def reply(self):
        """The coordinator's last answer to us, or {}."""
        return self._ours(self._answer())

    def _ours(self, r):
        """Only an answer that names this very process. Our messages, the nonce too, can be read and repeated by anyone
        who can open the file, and the coordinator then may have heard them from somebody else."""
        return r if r.get("n") == self.nonce and r.get("who") == self.who and self.who["birth"] is not None else {}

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
        end, look, sent, began = time.monotonic() + wait, 0.0, False, time.time()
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
                    raise _http_error(400, str(r["error"]))
                return r
            t = time.monotonic()
            if t >= end:
                raise urllib.error.URLError("it does not answer from outside this agent's sandbox")
            if t >= look:
                look = t + 1.0
                unseen = self._unseen(began) if seq == 1 else None
                if unseen:
                    raise urllib.error.URLError(unseen)
                if self._reopen():
                    sent = False
                if wait >= CALL_WAIT_S and not self.alive() and t - self.seen_alive < GONE_WAIT_S:
                    end = max(end, t + HELLO_WAIT_S)        # it may be restarting
            time.sleep(LOOK_S)

    def api(self, method, path, body=None):
        body, what = body or {}, path.strip("/").split("/")
        call = "%s %s" % (method, what[-1])
        if self.over or call == "POST heartbeat":       # (from another thread: touches nothing. The coordinator sees that the process is there)
            return {}
        with self.talks:
            if method == "DELETE":      # (the lease and the session end with the job, or with this process)
                return {"ok": True}
            tell = {"POST memory-watch": self._watch, "POST progress": self._started, "POST state": self._ended}.get(call)
            if tell:
                return tell(body)
            ask = {"POST sessions": self._session, "POST jobs": self._job, "POST leases": self._lease, "GET leases": self._leases,
                   "POST leave": self._leave, "POST claim": self._claim}.get(call)
            if method == "GET" and what[0] == "jobs" and len(what) == 2:
                ask, body = self._state, what[1]
            if ask is None:
                raise urllib.error.URLError("not available inside the agent's sandbox")
            try:
                return ask(body)
            except OSError as e:
                if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                    raise
                self._give_up()
                raise run_retry.Gone(why(e))

    def _started(self, b):
        return self.call("started", 0, pid=b["pid"])        # (Run is not to wait: its command runs)

    def _ended(self, b):
        if b.get("state") != "finished":        # (run_retry.Tidy: the command runs without the queue. Not a word for that here)
            raise urllib.error.URLError("not available inside the agent's sandbox")
        used = {k: b[k] for k, ok in USED.items() if b.get(k) is not None and ok(b[k]) and self._can("learn")}
        how = b.get("end_reason") or "done"
        if how in WITH_REASON and b.get("reason"):
            return self.call("ended", END_WAIT_S, how=how, why=printable(b["reason"], 200), **used)
        return self.call("finished", END_WAIT_S, how=how, **used)

    def _watch(self, b):
        """The only message that can come again. One without an answer stays said (_lock), so there is never a second one behind it."""
        if not self._can("watch"):
            return {}
        if len(self.pending) > 1:
            if self.reply().get("ack", 0) < self.seq:
                raise urllib.error.URLError("no answer yet")
            self.pending = []
            fcntl.lockf(self.fd, fcntl.LOCK_UN, CLIENT, slot_base(self.id, 0))
        try:
            return self.call("watch", END_WAIT_S, state=b["state"])
        except urllib.error.HTTPError:
            raise
        except OSError:         # (it is said, and heard when the coordinator is back)
            return {}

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
        more = dict({"named": True} if self.named and self._can("named") else {}, **({"claims": True} if self._can("claim") else {}))
        return self.call("job", CALL_WAIT_S, **more, name=printable(name or "", 60) or "loadcap-run",
                         label=printable(label or "", 200) or "loadcap run", priority=priority or 2)

    def _job(self, b):
        r = self.reply()
        if not r.get("job_id"):
            r = self._open(os.path.basename(b.get("cwd") or ""), b.get("label"), None)
        if b.get("size_keys"):      # (a message of its own: beside a long label it would not fit)
            name = {"name": printable(b.get("size_name") or "", 40)} if self._can("learn") else {}
            short = {"short": True} if b.get("unless_short") and self._can("short") else {}
            r = self.call("sizes", CALL_WAIT_S, keys=b["size_keys"], **name, **short)
        if self._can("limits"):     # (without a limit too: it says that this run follows one that is set later)
            cpu, ram = b.get("max_cpu") or 0, b.get("max_ram") or 0
            try:
                r = dict(self.call("limits", CALL_WAIT_S, cpu=cpu, ram=ram), max_cpu=b.get("max_cpu"))      # (it was taken)
            except urllib.error.HTTPError:
                if cpu or ram:      # (else nothing was asked for that could be missed)
                    raise
        return r

    def _can(self, op):
        """Does the coordinator know this message? An older one would never answer it."""
        return op in (self.last.get("can") or [])

    def _need(self, op):
        if not self._can(op):
            raise _http_error(404, "not known")

    def _lease(self, b):
        if b.get("place") and self._can("place") and not self.placed:
            self.placed = True
            self.call("place", CALL_WAIT_S, **b["place"])
        # (an older coordinator: no slots in the answer either, and Run does not start it then)
        more = {"slots": b["slots"]} if b.get("slots") and self._can("slots") else {}
        r = self.call("lease", CALL_WAIT_S, **more, cpu=b.get("cpu_cores") or 0, ram=b.get("ram_gb") or 0,
                      gpu=bool(b.get("gpu")), vram=b.get("vram_gb") or 0, est=b.get("est_minutes") or 0,
                      guessed=b.get("guessed") or [])
        r = {k: v for k, v in r.items() if v is not None}
        return r if r.get("status") in ("queued", "granted", "refused") else dict(r, status="queued")

    def _leave(self, _):
        self._need("leave")
        return self.call("leave", LEAVE_WAIT_S).get("left") or {}

    def _claim(self, _):
        self._need("claim")
        return self.call("claim", CALL_WAIT_S).get("claim") or {}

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
        away = None if self.alive() else time.monotonic() - self.seen_alive
        if away is None:
            self.told = False
        elif away >= AWAY_S and not self.told and self.say_away:
            self.told = True
            self.say_away()
        if away is not None and away > GONE_WAIT_S and not run_retry.on_hold(self.last.get("job") or {}):
            raise urllib.error.URLError("no answer for a minute")
        r = self._mine()
        if not r.get("lease_id") or r.get("status") not in ("queued", "granted", "refused"):
            return []
        return [dict({k: r[k] for k in ("job_id", "session_id") + LEASE if r.get(k) is not None}, id=r["lease_id"])]

    def _state(self, jid):
        """Our own job. There is no other that a client could ask for."""
        r = self._mine()
        if not r.get("job") or r.get("job_id") != jid:
            raise _http_error(404, "no such job")
        return r["job"]


# -------------------------------------------------------------------------------------------------- messages
def _upto(most):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= most      # (false for NaN too)


def _text(limit):
    return lambda v: isinstance(v, str) and len(v.encode("utf-8", "replace")) <= limit


def _int(lo, hi):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _list(most, ok):
    return lambda v: isinstance(v, list) and len(v) <= most and all(ok(x) for x in v)


def _is_key(v):
    return isinstance(v, str) and re.match(r"[0-9a-f]{32}\Z", v) is not None


def _is_bool(v):
    return isinstance(v, bool)


def _is_true(v):
    return v is True


_num = _upto(1e6)
_seconds = _upto(1e9)

# what a client is told about its lease (as in GET /leases; see run_wait.py)
LEASE = ("status", "reason", "position", "cpu_cores", "ram_gb", "waiting_since", "free", "held_by", "slots", "on_hold")

# everything a sandboxed process can say: exactly these messages, with exactly these fields
WITH_REASON = ("not_started", "failed", "cancelled")        # ends that `loadcap run` says why of
FIELDS = {
    "hello": {"v": _int(1, 1000), "n": lambda v: isinstance(v, str) and len(v) == 16 and v.isalnum() and v.isascii()},
    "job": {"name": _text(60), "label": _text(200), "priority": _int(1, 3)},
    "sizes": {"keys": _list(2, _is_key)},
    "lease": {"cpu": _num, "ram": _num, "gpu": _is_bool, "vram": _num, "est": _num, "guessed": _list(2, lambda k: k in ("cpu_cores", "ram_gb"))},
    "place": {"key": _is_key, "agent": _is_bool},
    "limits": {"cpu": _num, "ram": _num},           # of its own job; 0: none
    "watch": {"state": lambda v: isinstance(v, str) and (v == run_memory.OK or v in run_memory.TROUBLE)},   # of its own memory limit
    "leave": {},
    "claim": {},                                    # it is about to start its command (core/held.py)
    "started": {"pid": _int(1, 1 << 31)},
    "finished": {"how": lambda v: v in ("done", "failed", "cancelled", "refused", "unknown")},
    "ended": {"how": lambda v: v in WITH_REASON, "why": _text(200)},
}
# what `loadcap run` says for the learned sizes (_num is not enough for CPU time: 18 cores use up 1e6 s in 15 hours)
USED = {"run_s": _seconds, "cpu_s": _seconds, "memory_limit_gb": _num}
# ...and what may be left out of a message
OPTIONAL = {"job": {"named": _is_bool, "claims": _is_true}, "lease": {"slots": _list(slots_cmd.MOST, slots_cmd.is_name)},
            "sizes": {"name": _text(40), "short": _is_true}, "finished": USED, "ended": USED}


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
