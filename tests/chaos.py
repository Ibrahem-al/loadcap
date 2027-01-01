"""Real trouble for a real coordinator: is a job lost, run twice, or stuck?  By hand, not part of `make test`.

    python tests/chaos.py --minutes 5                          # one trial after another, each with a new seed
    python tests/chaos.py --seed 17                            # one of them again (real processes: much alike, never the same)
    python tests/chaos.py --minutes 60 --before OLD1,OLD2      # folders with older versions of the package: each trial upgrades twice

A trial has a loadcap home, a coordinator on a free port (--port) and `loadcap run` commands of its own, whose jobs sleep. For
--ticks half-seconds it draws from TROUBLE: the coordinator is killed, stopped, frozen, or dies between two writes; the disk is full; the clock
is set; `loadcap run` gets SIGKILL, SIGTERM or Ctrl-C, also at the points in chaos_site/chaos_run.py; jobs are paused, resumed, stopped and
cancelled; another program locks the database. Then all trouble ends, and `check` compares what the jobs themselves left (a file at their start and at their end) with
the exit codes, the history and the queue. tests/unit/liveness_sim.py does the like on a simulated machine, thousands of times faster.

The full disk and the clock are stand-ins (chaos_site/sitecustomize.py). With --disk FOLDER the loadcap home lies in that folder, which must be a
small disk of its own (some 60 MB), and the disk is really filled. Signals go only to processes of the trial.

On Windows a job is a Python script, `loadcap run` and the coordinator are ended the way Windows does it (TerminateProcess), Ctrl-Break stands for
Ctrl-C, and "stop" is `loadcap shutdown`.
"""
import argparse
import collections
import json
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from instance import ROOT, clean_env, free_port  # noqa: E402

SITE = os.path.join(HERE, "chaos_site")
WINDOWS = os.name == "nt"
KILL = getattr(signal, "SIGKILL", 9)        # (Windows has none: os.kill with a 9 is TerminateProcess there)
AT_ONCE = 3                     # jobs that may run at the same time (max_mac_jobs)
CLIENTS = 7                     # `loadcap run` commands at a time
END_S = 150                     # when all trouble is over, everything has to end within this time
# Its arguments: folder, number, seconds, exit code, kind. What it leaves: N.start.PID and N.end
JOB = """d=$1; n=$2
[ "$5" = stubborn ] && trap '' TERM
: > "$d/$n.start.$$"
if [ "$5" = workers ]; then sleep "$3" & sleep "$3" & wait; else sleep "$3"; fi
: > "$d/$n.end"
exit "$4"
"""
JOB_PY = """import os, subprocess, sys, time
d, n, secs, code, kind = sys.argv[1:]
open(os.path.join(d, "%s.start.%d" % (n, os.getpid())), "w").close()
if kind == "workers":
    for p in [subprocess.Popen([sys.executable, "-S", "-c", "import time; time.sleep(%s)" % secs]) for _ in range(2)]:
        p.wait()
else:
    time.sleep(float(secs))
open(os.path.join(d, n + ".end"), "w").close()
sys.exit(int(code))
"""
# A program that may only read the files keeps them locked (a command in an agent's sandbox can)
LOCK = """import fcntl, sys, time
fds = [open(p, "rb") for p in sys.argv[1:]]
for f in fds:
    fcntl.lockf(f, fcntl.LOCK_SH)
time.sleep(300)
"""
POINTS = ("job-before", "job-after", "lease-before", "lease-after", "claim-before", "claim-after", "start-before", "started", "noted",
          "guarded", "told-before", "told-after", "end-before", "end-between", "end-after", "tidy-after")
# After these the command goes on, or had ended already. ("started" and "noted": less than a millisecond, before the small process that ends it has
# been told which one it is. After "noted" the coordinator finds it and keeps its place; after "started" nobody knows of it.)
NOT_ENDED = ("started", "noted", "end-before", "end-between", "end-after", "tidy-after")
SENT = (KILL, KILL, signal.CTRL_BREAK_EVENT) if WINDOWS else (KILL, KILL, signal.SIGTERM, signal.SIGINT)
AT_POINTS = (KILL,) if WINDOWS else SENT       # (a Ctrl-Break to oneself arrives some time later)


def called(sig):
    return "SIGKILL" if sig == KILL else signal.Signals(sig).name if not WINDOWS else "SIGBREAK"


class Client(object):
    """One `loadcap run`, and what was done to it."""

    def __init__(self, n, secs, code, kind, version):
        self.n, self.secs, self.code, self.kind, self.version = n, secs, code, kind, version
        self.proc, self.done, self.asked, self.rc, self.ended = None, [], set(), None, None

    def __str__(self):
        return "chaos-%d (%.1f s, exit %d, %s, %s; done to it: %s; loadcap run ended with %s)" % (
            self.n, self.secs, self.code, self.kind, self.version, ", ".join(self.done) or "nothing", self.rc)


class Trial(object):
    def __init__(self, seed, ticks, port, versions, folder, log, only=None, points=False, often=0.3, disk=None):
        self.rng, self.seed, self.ticks, self.port, self.versions, self.say, self.only, self.points, self.often = random.Random(seed), seed, ticks, port, versions, log, only, points, often
        self.top = os.path.join(folder, "trial-%d" % seed)
        self.home, self.jobs, self.out, self.app = (os.path.join(self.top, n) for n in ("home", "jobs", "out", "app"))
        self.ballast = disk and os.path.join(disk, "ballast")
        if disk:
            self.home = os.path.join(disk, "trial-%d" % seed)
        for d in (self.home, self.jobs, self.out):
            os.makedirs(d)
        self.job = os.path.join(self.top, "job.py" if WINDOWS else "job.sh")
        with open(self.job, "w") as f:
            f.write(JOB_PY if WINDOWS else JOB)
        self.url = "http://127.0.0.1:%d" % port
        self.t0, self.room_at, self.clients, self.off, self.frozen_until, self.down_until, self.full_until = time.time(), 0, [], 0, 0, 0, 0
        self.version, self.forgot, self.away, self.wrong, self.server = -1, [], [], [], None
        self.locker, self.locked_until = None, 0
        self.counts, self.log_from = collections.Counter(), 0
        self.upgrade()

    def log(self, words, *a):
        self.say("%7.1f  %s" % (time.time() - self.t0, words % a if a else words))

    def env(self):
        return clean_env(LOADCAP_HOME=self.home, LOADCAP_PORT=str(self.port), LOADCAP_CHAOS=self.top, LOADCAP_NO_SLEEPWATCH="1",
                         PYTHONPATH=os.pathsep.join((self.app, SITE)), PYTHONDONTWRITEBYTECODE="1")

    def api(self, method, path, body=None, timeout=4):
        req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code >= 500 and not self.full_until:
                self.wrong.append("%s %s answered %d" % (method, path, e.code))
        except (OSError, ValueError, urllib.error.URLError):
            pass
        return None

    # ---------------------------------------------------------------------------------------- the coordinator
    def coordinator(self):
        """Its psutil.Process, or None: only one that works in our home."""
        try:
            with open(os.path.join(self.home, "run", "coordinator.pid")) as f:
                p = psutil.Process(int(f.read()))
            if "loadcap.server" in p.cmdline() and p.status() != psutil.STATUS_ZOMBIE and os.path.samefile(p.cwd(), self.home):
                return p
        except (OSError, ValueError, psutil.Error):
            pass
        return None

    def start(self):
        self.loadcap("start")

    def loadcap(self, *args):
        # (not from a folder above the stand-ins: `loadcap start` takes such folders out of the coordinator's PYTHONPATH)
        subprocess.run([sys.executable, "-m", "loadcap"] + list(args), cwd=os.path.expanduser("~") if WINDOWS else "/", env=self.env(), stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)

    def settings(self):
        """(Until it has them: a coordinator that lost its data on a full disk forgot them.) The guard is off: what other programs do to
        the memory of this computer is no part of the trial."""
        for _ in range(40):
            if self.api("PUT", "/settings", {"ram_headroom_gb": 0, "swap_growth_mb": 1000000, "throttle_agent_children": False,
                                             "max_mac_jobs": AT_ONCE, "max_cpu_cores": 0, "max_ram_gb": 0, "wake_grace_s": 5}):
                return
            if self.coordinator() is None:
                return              # (it has died again)
            time.sleep(0.5)
        self.log("the settings could not be set")

    def in_memory(self):
        """May it have changes that are not in the file yet? (It tries every 6 seconds whether there is room again, once it is no longer frozen.)"""
        return self.full_until or self.locker or time.time() < self.room_at + 40

    def end_it(self, sig, down):
        p = self.coordinator()
        if p is None:
            return False
        if self.in_memory():
            self.forgot.append(time.time())         # (what it had only in memory is lost: db.DB says so)
        try:
            p.resume()
            self.tell(p, sig)
        except psutil.NoSuchProcess:        # (it was just about to die by itself)
            pass
        self.frozen_until, self.down_until = 0, time.time() + down
        self.away.append(time.time())
        return True

    def tell(self, p, sig):
        """sig to the coordinator. Windows has no SIGTERM: there somebody types `loadcap shutdown`."""
        if WINDOWS and sig == signal.SIGTERM:
            self.loadcap("shutdown")
        else:
            p.kill() if sig == KILL else p.send_signal(sig)

    def upgrade(self):
        """Another version of the package in the same place, as an installer does it: gone for a moment, then there."""
        self.version += 1
        if self.version:
            self.log("upgrade to %s", self.versions[self.version])
            self.end_it(signal.SIGTERM, 1.0)
            time.sleep(self.rng.uniform(0.2, 1.5))
            os.unlink(self.app)
            time.sleep(0.2)
            log = os.path.join(self.home, "logs", "coordinator.log")
            self.log_from = os.path.getsize(log) if os.path.exists(log) else 0      # (what the older one says is past help)
        os.symlink(self.versions[self.version], self.app, target_is_directory=True)

    # ---------------------------------------------------------------------------------------- `loadcap run`
    def spawn(self, point=None, sig=None):
        r = self.rng
        c = Client(len(self.clients), r.choice((0.0, 0.3, 1.0, 3.0, 6.0, r.uniform(0, 15))), r.choice((0, 0, 0, 0, 3)),
                   r.choice(("plain",) * 7 + ("workers", "workers", "stubborn")), os.path.basename(self.versions[self.version]))
        args = ["run", "--cpu", "1", "--ram", "0.1", "--label", "chaos-%d" % c.n, "--priority", str(r.choice((1, 2, 2, 3)))]
        module = ["-m", "loadcap"]
        if point:
            c.secs, c.code, c.kind = 2.5, 0, r.choice(("plain", "workers"))
        elif r.random() < 0.06:
            args += ["--max-wait", "20s"]
            c.done.append("--max-wait")
        elif r.random() < 0.3 and self.version == len(self.versions) - 1:
            point, sig = r.choice(POINTS), r.choice(AT_POINTS)
        if point:
            module = ["-m", "chaos_run", point, str(int(sig))]
            c.done.append("%s at %s" % (called(sig), point))
        with open(os.path.join(self.out, "%d.txt" % c.n), "wb") as f:
            c.proc = subprocess.Popen([sys.executable] + module + args + ["--", sys.executable if WINDOWS else "/bin/sh", self.job, self.jobs, str(c.n), "%.2f" % c.secs,
                                                                          str(c.code), c.kind],
                                      cwd=self.top, env=self.env(), stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                                      **{"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True})
        c.at = time.time()
        self.clients.append(c)

    def look(self):
        for c in self.clients:
            if c.rc is None and c.proc.poll() is not None:
                c.rc, c.ended = c.proc.returncode, time.time()

    def alive(self):
        return [c for c in self.clients if c.rc is None]

    def its_jobs(self):
        """The jobs that are not over, as the coordinator says, with the client of each."""
        if self.frozen_until or self.down_until:
            return []
        jobs = (self.api("GET", "/state") or {}).get("jobs") or []
        return [(j, self.clients[int(j["label"][6:])]) for j in jobs if j["label"].startswith("chaos-") and j["state"] != "finished"]

    # ---------------------------------------------------------------------------------------- the trouble
    def t_kill(self):
        return self.end_it(KILL, self.rng.choice((0.1, 1, 3, 8)))

    def t_kill_for_long(self):
        """(After a minute the waiting commands run without it.)"""
        return self.rng.random() < 0.25 and self.end_it(KILL, 75)

    def t_die_between(self):
        n = self.rng.randint(1, 60)
        with open(os.path.join(self.top, "die-in"), "w") as f:
            f.write(str(n))
        if self.in_memory():
            self.forgot.append(time.time())
        self.away.append(time.time())
        return "after %d writes" % n

    def t_stop(self):
        return self.end_it(signal.SIGTERM, self.rng.choice((0.1, 2, 6)))

    def t_freeze(self):
        p = self.coordinator()
        if p is None or self.frozen_until:
            return False
        s = self.rng.choice((2, 6, 25))
        p.suspend()
        self.frozen_until = time.time() + s
        self.away.append(time.time())
        return "for %d s" % s

    def t_clock(self):
        self.off += self.rng.choice((-7200, -600, -90, -5, 5, 90, 3600))
        with open(os.path.join(self.top, "clock"), "a") as f:
            f.write("%.6f %d\n" % (time.time(), self.off))
        return "now %+d s" % self.off

    def t_full(self):
        if self.full_until:
            return False
        if self.ballast:
            self.fill()
        else:
            open(os.path.join(self.top, "full"), "w").close()
        self.full_until = time.time() + self.rng.choice((3, 15, 40))
        return "for %d s" % (self.full_until - time.time())

    def t_lock(self):
        if WINDOWS or self.locker:
            return False
        db = os.path.join(self.home, "state.db")
        files = [f for f in self.rng.choice(((db + "-shm",), (db, db + "-shm", db + "-wal", db + ".in-use"))) if os.path.exists(f)]
        self.locker = subprocess.Popen([sys.executable, "-c", LOCK] + files)
        self.locked_until = time.time() + self.rng.choice((3, 15, 40))
        return "%s for %d s" % (", ".join(map(os.path.basename, files)), self.locked_until - time.time())

    def unlock(self):
        self.locker.kill()
        self.locker.wait()
        self.locker, self.room_at = None, time.time()

    def fill(self):
        """Every last block of the disk that the home is on."""
        with open(self.ballast, "wb", 0) as f:
            for size in (1 << 20, 4096, 1):
                while True:
                    try:
                        f.write(b"x" * size)
                    except OSError:
                        break
            os.fsync(f.fileno())

    def t_signal(self):
        c = self.rng.choice(self.alive() or [None])
        if c is None:
            return False
        sig = self.rng.choice(SENT)
        c.done.append("%s after %.1f s" % (called(sig), time.time() - c.at))
        if WINDOWS and sig != KILL:
            os.kill(c.proc.pid, sig)
        else:
            c.proc.kill() if sig == KILL else c.proc.send_signal(sig)
        return "%s to chaos-%d" % (called(sig), c.n)

    def ask(self, what):
        jobs = [(j, c) for j, c in self.its_jobs() if (j["desired"] == "paused") == (what == "resume")]
        if not jobs:
            return False
        j, c = self.rng.choice(jobs)
        if what in ("stop", "cancel"):
            c.asked.add(what)           # (also when no answer comes: it may have been heard)
        r = self.api("POST", "/jobs/%s/%s" % (j["id"], what), {})
        c.done.append(what if r else what + " without an answer")
        return "chaos-%d" % c.n

    def t_pause(self):
        return self.ask("pause")

    def t_resume(self):
        return self.ask("resume")

    def t_stop_job(self):
        return self.ask("stop")

    def t_cancel(self):
        return self.ask("cancel")

    def t_all(self):
        return bool(self.api("POST", self.rng.choice(("/pause-all", "/resume-all")), {}))

    TROUBLE = (("kill", 5), ("kill_for_long", 1), ("die_between", 6), ("stop", 3), ("freeze", 3), ("clock", 3), ("full", 2), ("lock", 3), ("signal", 14),
               ("pause", 14), ("resume", 18), ("stop_job", 5), ("cancel", 5), ("all", 2))

    def calm(self, all_of_it=False):
        """Ends the trouble whose time is over."""
        now = time.time()
        if self.full_until and (all_of_it or now > self.full_until):
            os.unlink(self.ballast or os.path.join(self.top, "full"))
            self.full_until, self.room_at = 0, time.time()
            self.log("room on the disk")
        if self.locker and (all_of_it or now > self.locked_until):
            self.unlock()
            self.log("the database is free again")
        if self.frozen_until and (all_of_it or now > self.frozen_until):
            p = self.coordinator()
            if p:
                p.resume()
            self.frozen_until = 0
        p = self.coordinator()
        if p is None and not self.frozen_until and (all_of_it or now > self.down_until):
            self.log("start the coordinator")
            self.start()
            self.down_until = time.time() + 2       # (it may have died again at once)
            p = self.coordinator()
        if p is not None and not self.frozen_until and p.pid != self.server:
            self.server, self.down_until = p.pid, 0
            try:
                if SITE not in p.environ().get("PYTHONPATH", "").split(os.pathsep):
                    raise SystemExit("the coordinator runs without %s, so half of the trouble would not reach it" % SITE)
            except psutil.Error:
                pass
            self.settings()

    def run(self):
        try:
            self.start()
            self.calm()
            names, weights = zip(*[(n, w) for n, w in self.TROUBLE if not self.only or n in self.only])
            for point, sig in [(p, s) for s in sorted(set(AT_POINTS)) for p in POINTS] if self.points else ():
                while len(self.alive()) >= CLIENTS:
                    time.sleep(0.1)
                    self.look()
                self.spawn(point, sig)
            for tick in range(0 if self.points else self.ticks):
                began = time.time()
                self.look()
                self.calm()
                if self.version < len(self.versions) - 1 and tick >= self.ticks * (self.version + 1) // len(self.versions):
                    self.upgrade()
                if len(self.alive()) < CLIENTS and self.rng.random() < 0.6:
                    self.spawn()
                if self.rng.random() < self.often:
                    name = self.rng.choices(names, weights)[0]
                    did = getattr(self, "t_" + name)()
                    if did:
                        self.counts[name] += 1
                        self.log("%s %s", name, "" if did is True else did)
                time.sleep(max(0.0, 0.5 - (time.time() - began)))
            self.settle()
            self.check()
        finally:
            self.clear_up()
        return self.wrong

    def settle(self):
        self.log("the trouble is over")
        if os.path.exists(os.path.join(self.top, "die-in")):
            os.unlink(os.path.join(self.top, "die-in"))
        self.calm(all_of_it=True)
        until = time.time() + END_S
        while time.time() < until:
            self.look()
            self.calm()
            self.api("POST", "/resume-all", {})
            if not self.alive() and not [j for j, c in self.its_jobs() if not self.is_old(j, c)] and self.api("GET", "/leases") == []:
                break
            time.sleep(1)
        self.look()
        if WINDOWS:             # (there `loadcap shutdown` is TerminateProcess: what the coordinator has only in memory is lost)
            while self.in_memory():
                time.sleep(1)
        time.sleep(3)
        p = self.coordinator()          # (as `loadcap shutdown`: then everything is in the file)
        if p is None:
            self.wrong.append("NO COORDINATOR at the end")
        else:
            self.tell(p, signal.SIGTERM)
            try:
                p.wait(15)
            except psutil.TimeoutExpired:
                self.wrong.append("STUCK: the coordinator does not end")

    # ---------------------------------------------------------------------------------------- the rules
    def left(self):
        """{number: ([(when, pid) of each start], when it ended or None)}"""
        out = {}
        for name in os.listdir(self.jobs):
            n, what = name.split(".")[:2]
            at = os.stat(os.path.join(self.jobs, name)).st_mtime
            starts = out.setdefault(int(n), [[], None])
            if what == "end":
                starts[1] = at
            else:
                starts[0].append((at, int(name.split(".")[2])))
        return out

    def check(self):
        bad, left = self.wrong.append, self.left()
        rows = collections.defaultdict(list)
        db = sqlite3.connect("file:%s?mode=ro" % os.path.join(self.home, "state.db"), uri=True)
        db.row_factory = sqlite3.Row
        for j in db.execute("SELECT * FROM jobs WHERE label LIKE 'chaos-%'"):
            rows[int(j["label"][6:])].append(dict(j))
        leases = [dict(r) for r in db.execute("SELECT * FROM leases WHERE status IN ('granted','queued')")]
        db.close()
        directly = set()
        for c in self.clients:
            starts, end = left.get(c.n, ([], None))
            with open(os.path.join(self.out, "%d.txt" % c.n), errors="replace") as f:
                out = f.read()
            if "running the command directly" in out:
                directly.add(c.n)
            signalled = [d for d in c.done if d.startswith("SIG")]
            touched = c.asked or signalled or "--max-wait" in c.done
            if len(starts) > 1:
                bad("TWICE: %s started %d times" % (c, len(starts)))
            if c.rc is None:
                bad("STUCK: %s after %.0f s\n%s" % (c, time.time() - c.at, out[-600:]))
                continue
            if not touched and (not starts or end is None or c.rc != c.code):
                bad("LOST: %s: started %s, ended %s\n%s" % (c, bool(starts), end is not None, out[-600:]))
            if c.rc == 0 and end is None:
                bad("FALSE SUCCESS: %s\n%s" % (c, out[-600:]))
            if self.points and "SIGKILL" in c.done[0] and end is not None and not c.done[0].endswith(NOT_ENDED):
                bad("WENT ON: %s, although its loadcap run was killed" % c)
            if "Traceback" in out:
                bad("TRACEBACK: %s\n%s" % (c, out[-1500:]))
            for _, pid in starts:
                if self.is_job(pid):
                    bad("LEFT RUNNING: pid %d of %s" % (pid, c))
            its = rows[c.n]
            if not its and not self.forgot and c.n not in directly and starts:
                bad("NOT IN THE HISTORY: %s\n%s" % (c, out[-600:]))
            if len(its) > 1 and not self.forgot:
                bad("TWICE IN THE HISTORY: %s: %s" % (c, [(j["state"], j["end_reason"], j["reason"]) for j in its]))
            for j in its:
                self.check_history(c, j, starts, end, signalled)
        for l in leases:            # (settle has waited for the last one, for up to END_S)
            bad("LEASE LEFT: %s" % {k: l[k] for k in ("id", "status", "job_id", "reason")})
        self.check_together(left, directly)
        with open(os.path.join(self.home, "logs", "coordinator.log"), errors="replace") as f:
            f.seek(self.log_from)
            words = f.read()
        for part in words.split("Traceback (most recent call last):")[1:]:
            # (one that was started at the moment when an upgrade took the package away: it ends, and the next one starts)
            # (Python's own words on Windows about a client that was gone before it was heard: windows.keep_accepting deals with it)
            if "in accept_coro" in part.partition("OSError:")[0]:
                continue
            if len(self.versions) == 1 or "ImportError" not in part and "ModuleNotFoundError" not in part:
                lines = part.strip("\n").split("\n")
                last = next((n for n, l in enumerate(lines) if l[:1].strip()), len(lines))      # (its last line says what it was)
                bad("TRACEBACK in the coordinator's log: %s" % "\n".join(lines[:last + 1])[-1800:])
        self.counts.update(jobs=len(self.clients), ran=len(left), directly=len(directly),
                           unknown=sum(j["end_reason"] == "unknown" for js in rows.values() for j in js))

    @staticmethod
    def is_old(j, c):
        """0.5.1 let Resume ask for a relaunch of a command that was stopped, or whose end it had not heard. That entry stays."""
        return j["state"] == "needs_relaunch" and c.version != os.path.basename(ROOT)

    def check_history(self, c, j, starts, end, signalled):
        how, bad = j["end_reason"], self.wrong.append
        words = "%s, in the history %s/%s (%s)" % (c, j["state"], how, j["reason"])
        if self.is_old(j, c):
            return
        if j["state"] != "finished":
            return bad("NOT OVER: %s" % words)
        if how == "done" and (end is None or c.code) or how == "failed" and end is not None and c.code == 0 and not signalled and not c.asked:
            bad("WRONG END: %s; it %s" % (words, "ended" if end else "did not end"))
        if how in ("cancelled", "not_started", "refused") and end is not None and not c.asked and "SIGKILL at started" not in c.done:
            bad("SAID NOT TO HAVE RUN: %s" % words)
        if how == "unknown" and not signalled and not self.away:
            bad("NOBODY KNOWS WHY: %s" % words)
        if c.asked == {"cancel"} and how == "stopped" and not signalled:
            bad("CANCEL SHOWN AS STOP: %s" % words)

    def check_together(self, left, directly):
        """Never more at once than allowed. Not counted: what ran without the coordinator, what ended by a signal (nobody knows when), and
        all if the coordinator died with its data in memory."""
        marks = sorted(m for n, (starts, end) in left.items() if n not in directly and end and len(starts) == 1
                       for m in ((starts[0][0], 1, n), (end, -1, n)))
        now = set()
        for at, way, n in marks:
            (now.add if way > 0 else now.discard)(n)
            if len(now) > AT_ONCE and not self.forgot:
                self.wrong.append("TOO MANY AT ONCE at %.1f: %s" % (at - self.t0, ", ".join(str(self.clients[i]) for i in sorted(now))))
                return

    def is_job(self, pid):
        try:
            return self.job in psutil.Process(pid).cmdline()
        except psutil.Error:
            return False

    def clear_up(self):
        """Ends only what belongs to this trial: the coordinator that works in its home, its `loadcap run` commands and its jobs."""
        if self.locker:
            self.unlock()
        p = self.coordinator()
        if p is not None:
            p.resume()
            p.terminate()
            try:
                p.wait(10)
            except psutil.TimeoutExpired:
                p.kill()
        for c in self.clients:
            if c.proc.poll() is None:
                c.proc.kill()
                c.proc.wait()
        time.sleep(0.5)
        for starts, _end in self.left().values():
            for _at, pid in starts:
                if WINDOWS and self.is_job(pid):
                    psutil.Process(pid).kill()
                elif self.is_job(pid) and os.getpgid(pid) == pid:
                    os.killpg(pid, KILL)
        if self.ballast and os.path.exists(self.ballast):
            os.unlink(self.ballast)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--minutes", type=float, help="trials until this time is over (without it: one)")
    ap.add_argument("--seed", type=int, default=None, help="the first seed (default: by the clock)")
    ap.add_argument("--ticks", type=int, default=400, help="half-seconds of trouble in each trial")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--before", default="", help="older versions to begin with: folders that hold the package, comma between")
    ap.add_argument("--only", default="", help="only this trouble: " + ", ".join(n for n, _ in Trial.TROUBLE))
    ap.add_argument("--often", type=float, default=0.3, help="trouble in this share of the half-seconds")
    ap.add_argument("--points", action="store_true", help="no chance: each signal once at each point of chaos_site/chaos_run.py")
    ap.add_argument("--disk", help="a folder on a small disk of its own, for the loadcap home: that disk is really filled")
    ap.add_argument("--folder", help="where the trials go, and stay (default: a temporary folder, kept if something is wrong)")
    a = ap.parse_args()
    if a.disk and shutil.disk_usage(a.disk).total > 2 << 30:
        ap.error("--disk fills the whole disk, and %s is on one of more than 2 GB: make a small one for it" % a.disk)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # (so that it doesn't leave a trial behind)
    if a.port == 7777:
        raise SystemExit("refusing: 7777 is the default (live) coordinator port")
    versions = [os.path.abspath(v) for v in a.before.split(",") if v] + [ROOT]
    folder = os.path.abspath(a.folder or tempfile.mkdtemp(prefix="loadcap-chaos-"))
    os.makedirs(folder, exist_ok=True)
    seed, until, total, failed = a.seed if a.seed is not None else int(time.time()) % 1000000, time.time() + (a.minutes or 0) * 60, \
        collections.Counter(), []
    while True:
        with open(os.path.join(folder, "trial-%d.log" % seed), "w") as f:
            def log(line):
                f.write(line + "\n")
                f.flush()
            trial = Trial(seed, a.ticks, a.port or free_port(), versions, folder, log, set(filter(None, a.only.split(","))), a.points, a.often,
                          a.disk and os.path.abspath(a.disk))
            wrong = trial.run()
            for w in wrong:
                log("WRONG  " + w)
        total.update(trial.counts)
        print("seed %d: %s  %s" % (seed, "%d WRONG" % len(wrong) if wrong else "ok", dict(trial.counts)), flush=True)
        for w in wrong:
            print("   " + w.replace("\n", "\n      "), flush=True)
        failed += [seed] if wrong else []
        if not wrong and not a.folder:
            shutil.rmtree(trial.top, ignore_errors=WINDOWS)     # (a file may still be open there)
        if a.disk:
            if wrong:
                shutil.copytree(trial.home, os.path.join(trial.top, "home"))
            shutil.rmtree(trial.home)
        seed += 1
        if time.time() >= until:
            break
    print("%s\n%s" % (dict(total), "wrong: seeds %s, see %s" % (failed, folder) if failed else "no job lost, none twice, none stuck"))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
