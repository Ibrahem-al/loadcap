"""The coordinator's side of the sandbox queue: sandbox_queue.py says how it works, and what a client may ask for (FIELDS)."""
import asyncio
import errno
import json
import logging
import os
import secrets
import sys
import time
import zlib

import psutil

from . import process_id, run_endings, run_nested, sandbox_queue as sq, sandbox_status
from .core import job_limits
from .core.config import ENDED_AWAY, LEFT_RUNNING, PID_START_TOLERANCE_S
from .core.procs import proc_started
from .core.validate import ApiError
from .core.when import unsaid

LOG = logging.getLogger("loadcap")
MAX_CLIENTS = 64            # sandboxed `loadcap run` processes at once
NEW_BURST, NEW_PER_S = 60, 0.5      # ...and how fast new ones are taken (each one leaves rows in the database)
MSG_BURST, MSG_PER_S = 10, 1.0      # ...what one of them can say (an honest one needs nine messages in all, and now and then a `watch`)
SCAN_PROBES, SCAN_S = 4000, 0.025   # most work in one look at the locks
STEP_S = 0.05               # ...and for the messages found, on the event loop; the others wait for the next look
TICK_S, BUSY_TICK_S, FLOOD_TICK_S = 0.5, 0.1, 3.0
QUICK_TICK_S, QUICK_S = 0.01, 0.3   # so soon after an answer the next message of that client is on its way: one waits for the other
REST = 4                    # ...but it rests this many times as long as the last look took, whatever is locked and said
HEARTBEAT_S = 20
POLL_S = 1.0                # a waiting lease is looked at this often (the client asks every 2 s, the first in the queue more often)
ORPHAN_S = 5                # ...and the command of a client that was killed
CHECK_FILES_S = 10
KV = "sandbox_clients"

# messages this coordinator takes that older ones did not (Client._can)
CAN = ["place", "leave", "unknown", "named", "learn", "slots", "limits", "short", "claim", "watch"]


def same_process(c, pid, started):
    return c["pid"] == pid and abs(c["started"] - started) <= 0.001


def one_more(buckets, key, burst, per_s):
    """A token bucket: so many at once, and then so many a second. buckets: {key: (how many are left, when that was)}"""
    t = time.monotonic()
    left, at = buckets.get(key, (burst, t))
    left = min(float(burst), left + (t - at) * per_s)
    if left < 1:
        return False
    buckets[key] = (left - 1, t)
    return True


def own_child(holder, claimed):
    """The child of process `holder` that it calls `claimed`, if that child leads a session (and so a process group)
    of its own: only its own descendants can be in that group. The parent is what the kernel says. -> (pid, start
    time) or None"""
    try:
        for p in psutil.Process(holder).children():
            known_as = sq.inner_pid(p.pid) if sys.platform.startswith("linux") else p.pid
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
        self.checked = self.busy_until = self.quick_until = self.polled = -1e9
        self.took = 0.0                 # seconds that the last look took, with what it led to
        self.orphans = {}               # number of a client that has ended, or says so, whose command runs on -> next look
        self.heard = {}                 # number -> (messages it may still say now, when it was heard last)
        self.new = {}                   # the same under "new", for what all of them together may add to the database
        self.unwritten = set()          # numbers whose last answer could not be written (a full disk): again every POLL_S
        self.flooded = False
        self.unseen = {}                # number of a client whose process isn't to be seen from here -> why (Linux; sq.NOT_SEEN)
        self.said = None
        self.opened = 0                 # how often the folder was opened, which empties it

    # ------------------------------------------------------------------ files
    def open(self):
        """-> serving. The file is made anew unless a coordinator holds its lock (then that one serves) or it is a
        plain file of ours that this one can lock (then clients that wait across a restart keep their locks)."""
        self.close()
        self.dir = sq.private_dir(self.path, make=True)
        try:
            self.fd = sq.open_plain("box", os.O_RDWR, self.dir)
            sq.fcntl.lockf(self.fd, sq.fcntl.LOCK_EX | sq.fcntl.LOCK_NB, 1, 0)
        except OSError:
            if self.fd is not None and sq.write_locked(self.fd):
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
            fd = sq.open_plain(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, self.dir, 0)
            try:
                sq.fcntl.lockf(fd, sq.fcntl.LOCK_EX | sq.fcntl.LOCK_NB, 1, 0)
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
        r = {k: c.get(k) for k in ("n", "who", "ack", "error", "session_id", "job_id", "job", "learned", "short", "outer", "max_cpu_cores", "lease_id",
                                    "asked_at", "left", "claim") + sq.LEASE}
        r["can"] = CAN
        if self.put("%05x.json" % n, r):
            self.unwritten.discard(n)
        else:
            self.unwritten.add(n)

    def put(self, name, r):
        """-> written"""
        if self.dir is None:
            return False
        try:
            self._remove("." + name)
            with os.fdopen(sq.open_plain("." + name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, self.dir), "w") as f:
                json.dump(r, f)
            os.rename("." + name, name, src_dir_fd=self.dir, dst_dir_fd=self.dir)
            return True
        except OSError as e:
            self._say("cannot write for sandboxed commands: %s" % e)
            return False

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
        if self.fd is not None and sq.same_file(self.dir, self.path) and sq.same_file(self.fd, "box", self.dir):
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
        return not self.clients and sq.getlk(self.fd, sq.BASE, 0) is None

    def scan(self):
        """-> ([(client number, pid, birth, message)], [numbers whose process is gone]). A fixed amount of work,
        whatever is locked: the messages of known clients first, then new ones."""
        self._left, self._until = SCAN_PROBES, time.monotonic() + SCAN_S
        gone = [n for n, c in self.clients.items() if process_id.is_gone(c["pid"], c["started"])]
        found = [(n, self._read(n, c["ack"] + 1)) for n, c in self.clients.items() if n not in gone]
        ranges = [(sq.BASE, sq.TOP)]
        while ranges and self._go():
            lo, hi = ranges.pop()
            lock = sq.getlk(self.fd, lo, hi - lo)
            if lock is None:
                continue
            at, size = lock[0], lock[1]
            if size == 1:
                n = (at - sq.BASE) // sq.CLIENT
                a, b = sq.BASE + n * sq.CLIENT, sq.BASE + (n + 1) * sq.CLIENT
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
        base = sq.slot_base(n, seq)

        def word(i, pid=None):
            lock = sq.getlk(self.fd, base + i * sq.INDEX, sq.INDEX) if self._go() else None
            if lock is not None and lock[2] == 0 and sys.platform.startswith("linux"):
                self.unseen[n] = "container"
            if lock is None or lock[1] != 1 or lock[2] <= 1 or (pid is not None and lock[2] != pid):
                return None, None
            return (lock[0] - base - i * sq.INDEX) >> 1, lock[2]

        head, pid = word(0)
        if head is None or not 0 < head >> 22 <= sq.MAX_BYTES:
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
        if started is None or not self._has_box(n, pid) or word(0, pid)[0] != head:   # still the holder: the birth is its own
            return None
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return (pid, started, msg) if sq.valid(msg) and msg["q"] == seq else None

    def _has_box(self, n, pid):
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
        try:            # (the kernel shows them only to a process of the same user and group)
            if psutil.Process(pid).gids().effective != os.getegid():
                self.unseen[n] = "group"
        except psutil.Error:
            pass
        return False

    # ------------------------------------------------------------------ acting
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
            if not one_more(self.heard, n, MSG_BURST, MSG_PER_S):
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
            if any(self.clients[n]["ack"] <= MSG_BURST for n in answers):      # (else a few that chat for ever would keep it quick)
                self.quick_until = time.monotonic() + QUICK_S
        end = time.monotonic() + STEP_S
        for n in gone:
            self._ended(n)
            if time.monotonic() >= end:
                break
        t, poll = time.time(), time.monotonic() - self.polled >= POLL_S
        if poll:
            self.polled = time.monotonic()
            if self.unseen:
                self.put(sq.UNSEEN, sorted(self.unseen.items()))
                self.unseen = {}
        waits = self._waits() if poll and any(c.get("status") == "queued" for c in self.clients.values()) else None
        for n, c in list(self.clients.items()):
            if c.get("how") and not c.get("over") and not self._runs(n, c):
                self._finish(c)
            # (granted, but not started yet: a Cancel or a Pause gives the lease back)
            waiting = waits is not None if c.get("status") == "queued" else \
                poll and c.get("status") == "granted" and not c.get("child") and not c.get("over")
            if (waiting and self._status(c, waits)) or (poll and n in self.unwritten):
                self._write(n)
            if c.get("session_id") and not c.get("over") and abs(t - c.get("beat", 0)) > HEARTBEAT_S:     # (abs: the clock was set back)
                c["beat"] = t
                self._try(self.core.heartbeat, c["session_id"], {"keepalive": True, "holding": c["label"]})

    def _token(self):
        """May something new be written to the database now?"""
        return one_more(self.new, "new", NEW_BURST, NEW_PER_S)

    def _new(self, n, pid, started, msg):
        if msg["op"] != "hello" or len(self.clients) >= MAX_CLIENTS or pid == os.getpid() or \
                any(same_process(c, pid, started) for c in self.clients.values()) or not self._token():  # (one job per process)
            return None
        c = self.clients[n] = {"id": n, "pid": pid, "started": started, "ack": 0, "n": msg["n"],
                                 "who": sq.identity(pid), "said": []}
        return c

    def _try(self, fn, *args):
        """-> (result, None) or (None, why). A message that upsets the core is answered, never repeated."""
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
        if op in c["said"] and op not in ("lease", "leave", "claim", "watch"):    # (once each: some of them make it look at many processes)
            return "not now"
        c["said"] = sorted(set(c["said"] + [op]))
        if op == "hello":
            c["outer"], c["max_cpu_cores"] = self._outer(c["pid"]), core.limits_now()["max_cpu_cores"]
            return None if m["v"] == sq.VERSION else "another version of loadcap runs outside the sandbox: restart it"
        if op == "job" and not jid:
            c["label"], c["named"] = sq.printable(m["label"], 200) or "loadcap run", m.get("named") is True
            # (private: its text is not to get out of the sandbox through a published snapshot)
            r, why = self._try(core.register_session, {"name": sq.printable(m["name"], 60) or "loadcap-run", "private": True,
                                                       "task": c["label"], "priority": m["priority"]})
            if why:
                return why
            c.update(session_id=r["session_id"], beat=time.time())
            # (no resume_cmd, no folder: nothing of a sandboxed process may be run or opened from out here)
            r, why = self._try(core.create_job, {"session_id": c["session_id"], "backend": "mac", "label": c["label"],
                                                 "private": True, "waiter": {"pid": c["pid"], "birth": c["started"]},
                                                 "claims": m.get("claims")})
            if not why:
                c["job_id"] = r["job_id"]
            return why
        if op == "sizes" and jid:
            # Anyone can name the keys of any project's commands, and what a run "needs" is up to it: what it teaches is
            # kept apart, for sandboxed runs only (core/learned.py). An older `loadcap run` sends no name, and teaches nothing.
            its = {"size_keys": m["keys"], "size_name": m.get("name"), "unless_short": "short" in m}
            c["learned"] = core.learn_start(jid, its, boxed=True) if "name" in m else core.learned_for(m["keys"], boxed=True)
            c["short"] = "short" in m and core.short_run(m["keys"], boxed=True)
            return None
        if op == "limits" and jid:      # (they only hold its own job back; the folder is ours, not one it names)
            _, why = self._try(core.limits_declared, jid, {"max_cpu": m["cpu"] or None, "max_ram": m["ram"] or None,
                                                           "limits_dir": job_limits.LIMITS_DIR})
            return why
        if op == "watch" and jid and not c.get("over"):         # (changes what is shown for its own job, nothing else)
            return self._try(core.ram_watch, jid, {"state": m["state"]})[1]
        if op == "place" and jid:       # (boxed: what it says about itself is not enough to get a kept place, see places.py)
            c["place"] = {"key": m["key"], "agent": m["agent"], "boxed": True}
            return None
        if op == "leave" and c.get("lease_id"):
            c["left"], why = self._try(core.leave_queue, c["lease_id"], {"place": c.get("place")})
            return why
        if op == "claim" and jid:
            c["claim"], why = self._try(core.claim, jid)
            return why
        if op == "lease" and jid and not c.get("child") and (not c.get("lease_id") or (
                c.get("status") == "released" and self._token())):      # (taken back while it waited: the reaper)
            r, why = self._try(core.request_lease, {
                "session_id": c["session_id"], "job_id": jid, "backend": "mac", "cpu_cores": m["cpu"], "ram_gb": m["ram"],
                "gpu": m["gpu"], "vram_gb": m["vram"], "est_minutes": m["est"], "guessed": m["guessed"], "private": True,
                "place": c.get("place"), "slots": m.get("slots")})       # (whose turn it is, its processes say: order.py)
            if not why:
                c.update(lease_id=r["lease_id"], status=r["status"], asked_at=r.get("asked_at"))
            return why
        if op == "started" and jid and not c.get("child"):
            return self._started(c, m["pid"])
        if op in ("finished", "ended") and jid and not c.get("over"):
            c["how"], c["why"] = m["how"], sq.printable(m.get("why") or "", 200) or None
            core.learn_report(jid, {k: m[k] for k in sq.USED if k in m})
            if not self._runs(c["id"], c, now=True):    # (while its command runs, its lease is in use: see step)
                self._finish(c)
            elif not core.job(jid)["reason"]:           # (not a paused one: that says why)
                core._job_update(core.job(jid), {"reason": LEFT_RUNNING})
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
        for r in self.core.db.q("SELECT l.cpu_cores, l.ram_gb, l.gpu, l.slots, l.nested, j.id, j.max_cpu, j.max_ram, j.pid, j.launch_pgid, "
                                "j.waiter_pid, j.waiter_birth, j.state, j.exited FROM leases l JOIN jobs j ON j.id = l.job_id WHERE l.status='granted' AND l.backend='mac' AND "
                                "j.backend='mac' ORDER BY l.created_at DESC"):
            if run_nested.among(r, chain) or run_nested.runs(r) and run_nested.inside(r, chain, group):
                job = self.core.job(r["id"])
                r.update(max_cpu_problem=self.core.limit_problem(job), max_ram_problem=self.core.ram_problem(job))
                return dict({k: r[k] for k in ("cpu_cores", "ram_gb", "gpu")}, max_cpu=run_nested.cpu_limit(r), max_ram=run_nested.ram_limit(r),
                            slots=list(r["slots"] or ()))
        return None

    def _started(self, c, claimed):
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
        now_ = {"job": dict({k: j[k] for k in ("state", "desired", "reason", "exited", "end_reason")}, cancel=bool(j["cancel_requested"])) if j else None}
        if c.get("lease_id"):
            if waits is None and c["status"] == "queued":
                waits = self._waits()
            row = (waits or {}).get(c["lease_id"]) or \
                self.core.db.one("SELECT * FROM leases WHERE id=?", (c["lease_id"],)) or {}
            now_.update({k: row.get(k) for k in sq.LEASE})
            now_["reason"] = unsaid(self.core, now_["reason"])
            if row.get("status") == "queued":
                now_["waiting_since"] = row["created_at"]
            held = row.get("held_by")
            if held:                    # (`loadcap run` names the first and counts the others)
                now_["held_by"] = [{"job_id": held[0]["job_id"], "since": held[0]["since"], "took_s": held[0].get("took_s"),
                                    "state": held[0]["state"],
                                    "label": sq.printable(held[0]["label"] or "", 200), "paused": held[0].get("paused"),
                                    "folder": sq.printable(held[0].get("folder") or "", 60) or None}] + [{}] * (len(held) - 1)
        changed = any(c.get(k) != v for k, v in now_.items())
        c.update(now_)
        return changed

    def _finish(self, c):
        """The job has ended, as the client says or because it is gone."""
        core, jid, first = self.core, c["job_id"], not c.get("over")
        c["over"] = True
        j = core.job(jid, must=False) or {}
        if j.get("reason") == LEFT_RUNNING:
            j = core._job_update(j, {"reason": None})
        how, why = c.get("how"), c.get("why")
        if not how and c.get("away"):       # (one that waited may have run its command directly by now)
            how, why = "unknown", ENDED_AWAY
        elif how == "unknown":
            why = run_endings.DIRECT_UNKNOWN
        elif not how and c.get("child"):
            how, why = "stopped", run_endings.KILLED    # (that is the only way to be gone without a word)
        how = how or "cancelled"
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
                # does not stay listed. One that the user holds does, like any other, until they stop or cancel it.
                self._try(core.report_state, j["id"], {"state": "finished", "exited": True, "end_reason": c.get("how") or "stopped"})
        elif c.get("session_id") and not c.get("over"):
            self._try(core.end_session, c["session_id"])
        core.sandbox_jobs.pop(c.get("job_id"), None)
        del self.clients[n]
        self.orphans.pop(n, None)
        self.heard.pop(n, None)
        self.unwritten.discard(n)
        self._remove("%05x.json" % n)
        self.save()

    def wait(self):
        if self.flooded:
            return FLOOD_TICK_S
        t = time.monotonic()
        if t < self.quick_until:
            return min(BUSY_TICK_S, max(QUICK_TICK_S, REST * self.took))
        return BUSY_TICK_S if t < self.busy_until else TICK_S


async def serve(core, path):
    """The coordinator's loop. With no sandboxed client it asks the kernel one question every TICK_S."""
    if sq.fcntl is None:
        return
    s = Server(core, path)
    s.load()
    status = sandbox_status.Writer(s)
    while True:
        t = time.monotonic()
        try:
            if s.ready():
                status.tick()
                if not s.quiet():
                    s.step(*await asyncio.to_thread(s.scan))
        except Exception:
            LOG.exception("sandbox queue")
            await asyncio.sleep(5)
        s.took = time.monotonic() - t
        await asyncio.sleep(s.wait())
