"""A randomised, seeded simulation of a whole machine around the real Core.

The coordinator's own code runs unchanged; the clock, the processes, the signals, the memory and the fans are
made up (World), and so are the clients: `loadcap run` commands, training clients and jobs a session runs by
hand. A run is a list of operations drawn from the seed before it starts, so the same list always gives the
same run and a failing one can be shrunk by leaving operations out.

    python tests/unit/liveness_sim.py --seeds 0:200 --ticks 400       # search
    python tests/unit/liveness_sim.py --seeds 17 --shrink --log       # one seed, made small, with its log

What is checked after every tick is in Sim.check, what must hold once everything has calmed down in Sim.settle.
"""
import argparse
import contextlib
import logging
import os
import random
import shutil
import signal
import sys
import tempfile
import traceback

if __name__ == "__main__":
    _TMP = tempfile.mkdtemp(prefix="loadcap-sim-")
    os.environ.update(LOADCAP_HOME=os.path.join(_TMP, "home"), LOADCAP_PORT="7909")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psutil  # noqa: E402

import loadcap.core as core_mod  # noqa: E402
from loadcap.db import DB  # noqa: E402

TICK = 2.0
ME, PARENT = 900, 899               # the coordinator's own pid (and group) and its parent's
CORES, RAM_GB = 8, 16.0


class Violation(Exception):
    pass


# ---------------------------------------------------------------------------------------- the machine
class Proc(object):
    def __init__(self, pid, pgid, ppid, started, owner, ram=0.0, stubborn=False):
        self.pid, self.pgid, self.ppid, self.started, self.owner = pid, pgid, ppid, started, owner
        self.ram, self.stubborn = ram, stubborn
        self.alive, self.stopped, self.term, self.bg = True, None, False, False     # stopped: None, "us" or "other"
        self.alone, self.bg_theirs = 0, False           # bg_theirs: the user has put it at background priority


class World(object):
    """Processes, memory and a clock. Every signal the coordinator sends arrives here."""

    def __init__(self):
        self.t, self.mono = 1.8e9, 5000.0
        self.procs, self.free_pids, self.next_pid = {}, [], 1000
        self.sys_ram, self.swap, self.pressure, self.rpm = 4.0, 0.0, "normal", 1200
        self.macos = False              # free RAM is reported the way macOS does it: see ram()
        self.wrappers, self.n_wrappers = set(), 0           # the `loadcap run` processes (not in procs: nobody signals them), by number
        self.signals = []
        self.wild = []                  # signals that went to a process that is not a job's

    def spawn(self, owner, ram=0.0, pgid=None, ppid=1, stubborn=False, reuse=False):
        if reuse and self.free_pids and pgid is None:
            pid = self.free_pids.pop(0)
        else:
            pid = self.next_pid
            self.next_pid += 1
        p = self.procs[pid] = Proc(pid, pgid or pid, ppid, self.t, owner, ram, stubborn)
        if ppid in self.procs:          # macOS: a process starts at the background priority of its parent, and keeps it
            p.bg, p.bg_theirs = self.procs[ppid].bg, self.procs[ppid].bg_theirs
        return pid

    def kill(self, pid):
        p = self.procs.pop(pid, None)
        if p:
            for q in self.procs.values():
                q.ppid = 1 if q.ppid == pid else q.ppid
            p.alive = False
            # (a pid is not given out again while a group has it as its id)
            self.free_pids += [n for n in {pid, p.pgid} if n not in self.procs and not self.group(n)]

    def group(self, pgid):
        return [p for p in self.procs.values() if p.pgid == pgid]

    def deliver(self, p, sig):
        self.signals.append((self.t, p.pid, int(sig), p.owner))
        if p.owner is None:
            self.wild.append((p.pid, int(sig)))
        if sig == signal.SIGKILL:
            self.kill(p.pid)
        elif sig == signal.SIGSTOP:
            p.stopped = p.stopped or "us"
        elif sig == signal.SIGCONT:
            if p.stopped == "other":
                raise Violation("continued pid %d, which somebody else had stopped" % p.pid)
            p.stopped = None
        elif sig == signal.SIGTERM:
            p.term = True
        self.settle_term(p)

    def settle_term(self, p):
        if p.term and not p.stopped and not p.stubborn:
            self.kill(p.pid)

    def available(self):
        return RAM_GB - self.sys_ram - sum(p.ram for p in self.procs.values())

    def ram(self):
        """The free RAM as sysmon.ram reports it. macOS: "available" contains up to half of what the jobs hold; how the
        memory is divided up is there as well. (Of other programs' memory half can be given back, so that sys_ram is
        what cannot.)"""
        real = self.available()
        if not self.macos:
            return {"ram_available_gb": round(real, 2)}
        jobs = sum(p.ram for p in self.procs.values())
        rest = max(0.0, RAM_GB - 1.5 * self.sys_ram - jobs)         # free and file cache
        return {"ram_available_gb": round(real + max(0.0, jobs / 2 - rest / 4), 2), "ram_free_gb": round(rest / 2, 2),
                "ram_file_gb": round(rest / 2, 2), "ram_app_gb": round(max(0.0, 2 * (real - rest)) + jobs, 2)}

    def sample(self):
        busy = sum(1.0 for p in self.procs.values() if p.owner and not p.stopped and p.ram)
        return {"cpu_pct": min(100.0, 100.0 * busy * 2 / CORES), "cores": CORES, "ram_total_gb": RAM_GB, **self.ram(),
                "ram_used_pct": 50.0, "pressure": self.pressure,
                "swap_used_mb": self.swap, "swap_total_mb": 9000.0, "gpu_pct": None, "ts": self.t}


class FakeProcess(object):
    def __init__(self, w, pid):
        self.w, self.pid = w, int(pid)
        self._get()

    def _get(self):
        p = self.w.procs.get(self.pid)
        if p is None:
            raise psutil.NoSuchProcess(self.pid)
        return p

    def create_time(self):
        return self._get().started

    def status(self):
        return psutil.STATUS_STOPPED if self._get().stopped else psutil.STATUS_RUNNING

    def children(self, recursive=False):
        out, todo = [], [self._get().pid]
        while todo:
            up = todo.pop()
            for p in list(self.w.procs.values()):
                if p.ppid == up:
                    out.append(FakeProcess(self.w, p.pid))
                    todo.append(p.pid)
        return out

    def ppid(self):
        return self._get().ppid

    def terminal(self):
        self._get()

    def cpu_percent(self, _interval=None):
        return 0.0 if self._get().stopped else 200.0


class FakePsutil(object):
    def __init__(self, w):
        self.Process = lambda pid=None: FakeProcess(w, ME if pid is None else pid)
        self.pids = lambda: list(w.procs)
        self.process_iter = lambda *a, **k: iter([])

    def __getattr__(self, name):
        return getattr(psutil, name)


class FakeOs(object):
    def __init__(self, w):
        self.w = w

    def __getattr__(self, name):
        return getattr(os, name)

    getpid, getppid, getpgrp = staticmethod(lambda: ME), staticmethod(lambda: PARENT), staticmethod(lambda: ME)

    def getpgid(self, pid):
        p = self.w.procs.get(int(pid))
        if p is None:
            raise ProcessLookupError(pid)
        return p.pgid

    def kill(self, pid, sig):
        p = self.w.procs.get(int(pid))
        if p is None:
            raise ProcessLookupError(pid)
        self.w.deliver(p, sig)

    def killpg(self, pgid, sig):
        ps = self.w.group(int(pgid))
        if not ps:
            raise ProcessLookupError(pgid)
        for p in ps:
            self.w.deliver(p, sig)


class FakeTime(object):
    def __init__(self, w):
        self.time, self.monotonic, self.sleep = (lambda: w.t), (lambda: w.mono), (lambda s: None)


class Child(object):
    """The Popen of a resume_cmd the coordinator launched."""

    def __init__(self, w, pid):
        self.w, self.pid, self.p, self.returncode = w, pid, w.procs[pid], None

    def poll(self):
        if self.returncode is None and not self.p.alive:
            self.returncode = 0
        return self.returncode


class FakeWatchdog(object):
    """What the shell from _watchdog_spawn does: it knows some processes, is told what is stopped, and continues
    those when the coordinator dies without saying goodbye."""

    def __init__(self, w, targets, bg, stopped, extra):
        self.w, self.stdin, self.dead = w, self, False
        self.on = set(p for _k, p in stopped)
        self.known, self.bg = [], list(bg)
        for n, (kind, pid, _st) in enumerate(list(targets) + list(extra)):
            who = w.group(pid) if kind == "group" else [w.procs[pid]] if pid in w.procs else []
            if not who and n < len(targets):
                raise OSError("no process of %s %d could be identified" % (kind, pid))
            self.known.append((kind, pid, [(p.pid, p.started) for p in who]))

    def write(self, line):
        for op, *rest in [x.split() for x in line.decode().splitlines()]:
            if op == "x":
                self.dead = True
            elif op == "s":
                self.on.add(int(rest[1]))
            else:
                self.on.discard(int(rest[1]))

    def flush(self):
        pass

    close = flush

    def poll(self):
        return 0 if self.dead else None

    def wait(self, timeout=None):
        return 0

    def orphaned(self):
        ours = [self.w.procs[p] for p, st in self.bg if p in self.w.procs and self.w.procs[p].started == st]
        for p in ours:
            p.bg = p.bg_theirs
            ours += [q for q in self.w.procs.values() if q.ppid == p.pid and q.bg and q not in ours]
        for kind, pid, members in self.known:
            if pid not in self.on:
                continue
            lead = self.w.procs.get(pid)
            if kind == "group" and lead and (pid, lead.started) in members:
                who = self.w.group(pid)
            else:
                who = [self.w.procs[p] for p, st in members if p in self.w.procs and self.w.procs[p].started == st]
            for p in who:
                p.stopped = None if p.stopped == "us" else p.stopped
                self.w.settle_term(p)


@contextlib.contextmanager
def installed(w, relaunch):
    """The fakes in every module of loadcap.core, and the real things back afterwards."""
    ids = iter(range(10 ** 9))

    class Sub(object):
        PIPE = DEVNULL = STDOUT = -1

        @staticmethod
        def Popen(cmd, **kw):
            jid = kw["env"]["LOADCAP_JOB_ID"]
            return Child(w, w.spawn(jid, ram=0.5))

        @staticmethod
        def run(argv, **kw):                # taskpolicy -b|-B -p pid
            p = w.procs.get(int(argv[3]))
            if p:
                p.bg = argv[1] == "-b"
                if p.bg_theirs:
                    raise Violation("changed the priority of pid %d, which the user had put in the background" % p.pid)
            return type("R", (), {"returncode": 0 if p else 1})

    fakes = {"psutil": FakePsutil(w), "os": FakeOs(w), "time": FakeTime(w), "subprocess": Sub, "now": lambda: w.t,
             "proc_backgrounded": lambda pid: w.procs[pid].bg if pid in w.procs else None,
             "proc_footprint": lambda pid: int(w.procs[pid].ram * 1073741824) if pid in w.procs else None,
             "sysmon": type("S", (), {"sample": staticmethod(w.sample)}), "ALLOW_RELAUNCH": relaunch,
             "waiter_known": lambda who: (who, 1.0) if who in w.wrappers else (None, None),
             "waiter_gone": lambda pid, _born: pid not in w.wrappers,
             "new_id": lambda prefix: "%s_%06d" % (prefix, next(ids))}
    saved = [(m, k, vars(m)[k]) for m in core_mod._SUBMODULES + (core_mod,) for k in fakes if k in vars(m)]
    spawn = core_mod.Core._watchdog_spawn
    try:
        for m, k, _v in saved:
            vars(m)[k] = fakes[k]
        core_mod.Core._watchdog_spawn = lambda self, targets, bg=(), stopped=(), extra=(), theirs=(): FakeWatchdog(w, targets, bg, stopped, extra)
        yield
    finally:
        core_mod.Core._watchdog_spawn = spawn
        for m, k, v in saved:
            vars(m)[k] = v


# ---------------------------------------------------------------------------------------- the clients
class Client(object):
    """One client with one job. kind "run": `loadcap run` (cli.py cmd_run). "train": the training client, which
    reports its own pid, polls and obeys. "hand": a session that runs a job by hand and registers no pid."""

    def __init__(self, sim, kind, cores=1, ram=1.0, gpu=False, prio=2, life=10 ** 6, grow=0.5, stubborn=False, kids=0,
                 guessed=None):
        self.sim, self.kind, self.cores, self.ram, self.gpu, self.life = sim, kind, cores, ram, gpu, life
        self.grow, self.stubborn, self.kids = grow, stubborn, kids
        self.gone, self.pid, self.lid, self.stage, self.proc = False, None, None, "queued", None
        c = sim.core
        self.sid = c.register_session({"name": kind, "priority": prio, "cwd": "/"})["session_id"]
        self.wrapper = None
        if kind == "run":
            sim.w.n_wrappers += 1
            self.wrapper = sim.w.n_wrappers
            sim.w.wrappers.add(self.wrapper)
        self.jid = c.create_job({"session_id": self.sid, "backend": "mac", "label": kind, "cwd": "/", "resume_cmd": "x",
                                 "waiter": self.wrapper})["job_id"]
        r = c.request_lease({"session_id": self.sid, "job_id": self.jid, "cpu_cores": cores, "ram_gb": ram, "gpu": gpu,
                             "guessed": guessed})
        self.lid = r["lease_id"]
        self.status = r["status"]
        self.beat = sim.w.t
        self.paused = False

    def running(self):
        return self.proc is not None and self.proc.alive

    def end(self, **state):
        c = self.sim.core
        self.stage = "over"
        if state:
            c.report_state(self.jid, state)
        if c.db.one("SELECT id FROM leases WHERE id=?", (self.lid,)):
            c.release_lease(self.lid)
        c.end_session(self.sid)

    def tick(self):
        c, w = self.sim.core, self.sim.w
        if self.stage == "over":
            return
        if self.proc is not None and self.proc.alive and not self.proc.stopped:
            self.proc.ram = min(self.ram * 0.9, self.proc.ram + self.grow)
            if not self.paused or self.gone:        # (nobody is left in it who could hear of the Resume)
                self.life -= 1
        if self.running() and self.life <= 0 and not self.proc.stopped and (self.kind != "train" or self.gone):
            for p in w.group(self.pid):             # the command ends by itself, with what it started
                w.kill(p.pid)
        if self.gone:
            return
        if w.t - self.beat >= 20:
            self.beat = w.t
            hb = c.heartbeat(self.sid, {"keepalive": self.kind == "run"})
            if self.kind == "hand" and self.running():
                for cmd in hb["commands"]:
                    if cmd.get("kind") in ("stop_job", "cancel") and not self.stubborn:
                        w.kill(self.pid)
                        if cmd["kind"] == "stop_job":
                            c.report_state(self.jid, {"state": "paused", "exited": True})
                        return self.end()
        if self.stage == "queued":
            l = c.db.one("SELECT status FROM leases WHERE id=? AND status IN ('granted','queued')", (self.lid,))
            if l is None:
                return self.end(state="finished", exited=True, end_reason="cancelled")
            if l["status"] == "granted":
                self.start()
            return
        getattr(self, "tick_" + self.kind)()

    def start(self):
        w, c = self.sim.w, self.sim.core
        self.stage = "running"
        self.pid = w.spawn(self.jid, ram=0.1, stubborn=self.stubborn)
        self.proc = w.procs[self.pid]
        for _ in range(self.kids):
            w.spawn(self.jid, ram=0.1, pgid=self.pid, ppid=self.pid, stubborn=self.stubborn or self.kids == 2)
        if self.kind == "run":
            c.progress(self.jid, {"pid": self.pid, "self_pid": True, "self_pgid": True, "step": 0})
        elif self.kind == "train":
            c.report_state(self.jid, {"state": "running", "pid": self.pid, "self_pid": True})

    def tick_run(self):
        if not self.running():
            self.end(state="finished", exited=True, wrapper=True, end_reason="done")

    def tick_hand(self):
        if not self.running():
            self.end(state="finished", exited=True)

    def tick_train(self):
        c, w = self.sim.core, self.sim.w
        if not self.running() or self.proc.stopped:
            if not self.running():
                self.stage = "over"         # killed: nothing reports any more, only the session lives on
                c.end_session(self.sid)
            return
        if self.stubborn:                   # stuck in one long step: it does not poll
            if self.life <= 0:
                self.stubborn = False
            return
        ctl = c.control(c.job(self.jid))
        if ctl["cancel"] or self.life <= 0:
            for p in w.group(self.pid):
                w.kill(p.pid)
            return self.end(state="finished", exited=True, end_reason="cancelled" if ctl["cancel"] else "done")
        if ctl["exit_after_save"]:
            for p in w.group(self.pid):
                w.kill(p.pid)
            c.report_state(self.jid, {"state": "paused", "exited": True, "reason": ctl["reason"]})
            return self.end()
        if ctl["desired"] == "paused" and not self.paused:
            self.paused = True
            c.report_state(self.jid, {"state": "paused", "reason": ctl["reason"], "pid": self.pid, "self_pid": True})
        elif ctl["desired"] == "running" and self.paused:
            self.paused = False
            c.report_state(self.jid, {"state": "running", "pid": self.pid, "self_pid": True})
        elif not self.paused:
            c.progress(self.jid, {"pid": self.pid, "self_pid": True, "step": 1})


# ---------------------------------------------------------------------------------------- the simulation
# operation -> how often it is drawn
OPS = {"run": 14, "train": 6, "hand": 4, "vanish": 3, "kill": 3, "kill_leader": 1, "stranger": 3, "other_stop": 1, "fork": 8, "user_bg": 1,
       "pause": 5, "resume": 5, "stop": 3, "cancel": 3, "pause_all": 1, "resume_all": 2, "after_save": 1, "priority": 1,
       "cap_cores": 2, "cap_ram": 2, "cap_jobs": 2, "headroom": 1, "gpu_slots": 1, "cpu_cap": 2, "fan_limit": 2,
       "guard_mode": 1, "fans": 4, "ram": 5, "swap": 4, "swap_down": 2, "pressure": 2, "sleep": 1, "restart": 1, "crash": 1,
       "none": 40}


def plan(seed, ticks):
    """The operations of a run: per tick [(name, three numbers in 0..1, where)], where: before the tick, or in
    the middle of a slice (jobs stopped)."""
    r = random.Random(seed)
    names, weights = list(OPS), list(OPS.values())
    return [(n, r.choices(names, weights)[0], r.random(), r.random(), r.random(), r.random() < 0.15) for n in range(ticks)]


class Sim(object):
    def __init__(self, seed, ticks, folder, log=None):
        self.seed, self.ticks, self.log = seed, ticks, log
        self.w = World()
        self.w.macos = seed // 2 % 2 == 1
        self.path = os.path.join(folder, "sim.db")
        self.clients, self.n, self.core = [], 0, None
        self.since = {}                 # what looks wrong -> the tick it was first seen
        self.granted = set()
        self.mid = None

    def say(self, *a):
        if self.log is not None:
            self.log.append("%4d  %s" % (self.n, " ".join(str(x) for x in a)))

    # ---- the coordinator, as app.py runs it
    def boot(self):
        c = self.core = core_mod.Core(DB(self.path))
        c.db.x("UPDATE sessions SET last_heartbeat=? WHERE status='active'", (self.w.t,))
        c.on_startup()
        c.heat_live = True
        c.peer_on, c.external_cap_path, c.ram_now = False, None, self.w.ram
        self.loops = 0

    def down(self, crash):
        c = self.core
        if crash:
            if c._wd is not None and not c._wd.dead:
                c._wd.orphaned()
        else:
            c.heat_shutdown()
        self.still_stopped("the coordinator has ended")
        c.db.conn.close()
        c.rdb.conn.close()
        self.boot()

    def loop_fast(self):
        c = self.core
        c.check_awake()
        c.guard_tick(self.w.sample())
        self.check_grants()             # (the end of a trip grants, before the fans are looked at)
        c.heat_tick()
        c.schedule()
        self.loops += 1
        if self.loops % 3 == 0:
            c.check_jobs()
        if self.loops % 5 == 0:
            c.reap()
        c.housekeeping()

    # ---- operations
    def pick(self, x, rows):
        return rows[int(x * len(rows))] if rows else None

    def op(self, name, x, y, z):
        c, w = self.core, self.w
        if name in ("run", "train", "hand"):
            if len([k for k in self.clients if k.stage != "over"]) >= 10:
                return
            cl = Client(self, name, cores=1 + int(x * 6), ram=0.5 + round(y * 7, 1), gpu=z < 0.15, prio=1 + int(z * 100) % 3,
                        life=5 + int(z * 1000) % 60, grow=0.2 + 8 * y ** 4, stubborn=int(x * 1000) % 5 == 0, kids=int(y * 1000) % 3,
                        guessed=["cpu_cores", "ram_gb"] if name == "run" and int(y * 10000) % 3 == 0 else None)
            self.clients.append(cl)
            return self.say(name, cl.jid, cl.status, "cores", cl.cores, "ram", cl.ram, "stubborn" if cl.stubborn else "")
        live = [k for k in self.clients if k.stage != "over" and not k.gone]
        if name == "vanish":
            k = self.pick(x, live)
            if k:
                k.gone = True
                w.wrappers.discard(k.wrapper)
                self.say("vanish", k.jid, k.stage)
        elif name in ("kill", "kill_leader", "other_stop"):
            k = self.pick(x, [k for k in self.clients if k.running()])
            if k:
                self.say(name, k.jid)
                for p in w.group(k.pid) if name != "kill_leader" else [k.proc]:
                    if name == "other_stop":
                        p.stopped = p.stopped or "other"
                    else:
                        w.kill(p.pid)
        elif name in ("fork", "user_bg"):
            k = self.pick(x, [k for k in self.clients if k.running()])
            if k:
                p = self.pick(y, w.group(k.pid))
                self.say(name, k.jid, p.pid)
                if name == "fork" and not p.stopped:
                    w.spawn(k.jid, ram=0.1, pgid=p.pgid, ppid=p.pid)
                elif name == "user_bg" and not p.bg:
                    p.bg = p.bg_theirs = True
        elif name == "stranger":
            pid = w.spawn(None, reuse=True)
            self.say("stranger", pid)
        elif name in ("pause", "resume", "stop", "cancel", "after_save"):
            j = self.pick(x, c.active_jobs())
            if j:
                self.say(name, j["id"], j["state"], j["reason"])
                {"pause": c.request_pause, "resume": c.request_resume, "stop": c.request_stop, "cancel": c.cancel,
                 "after_save": c.stop_after_save}[name](j["id"])
        elif name in ("pause_all", "resume_all"):
            self.say(name)
            getattr(c, name)()
        elif name == "priority":
            k = self.pick(x, live)
            if k:
                c.set_priority(k.sid, 1 + int(y * 3))
        elif name in SETTINGS:
            key, values = SETTINGS[name]
            v = values[int(x * len(values))]
            self.say(name, v)
            c.update_settings({key: v})
        elif name == "fans":
            w.rpm = [1200, 1200, 2100, 3000, 4500, None][int(x * 6)]
        elif name == "ram":
            w.sys_ram = round(3 + x * x * 12, 1)
            self.say("ram", w.sys_ram)
        elif name == "swap":
            w.swap += int(x * 400)
            self.say("swap", w.swap)
        elif name == "swap_down":
            w.swap = int(w.swap * x)
        elif name == "pressure":
            w.pressure = ["normal", "normal", "warn", "critical"][int(x * 4)]
            self.say("pressure", w.pressure)
        elif name == "sleep":
            self.say("sleep")
            waiting = c.on_sleep()
            for k in self.clients:
                k.tick()
            c.finish_sleep(waiting)
            w.t += 30 + x * 4000
            w.mono += 1
            if y < 0.8:
                c.on_wake("wake")
        elif name in ("restart", "crash"):
            self.say(name)
            self.down(name == "crash")

    # ---- one tick
    def tick(self, op=None):
        self.n += 1
        w = self.w
        w.t += TICK
        w.mono += TICK
        self.mid = None
        if op is not None:
            if op[5] and op[1] not in ("restart", "crash", "sleep"):
                self.mid = op
            else:
                self.do(op)
        for k in list(self.clients):
            k.tick()
            self.check_grants()
        for p in list(w.procs.values()):    # (a relaunched resume_cmd, or a worker that lost its leader, runs a while)
            if p.owner and not p.stopped and (p.pgid not in w.procs or not any(k.pid == p.pgid for k in self.clients)):
                p.alone += 1
                if p.alone > 150:
                    w.kill(p.pid)
        if w.rpm is not None:
            self.core.fan_sample({"fans": [{"rpm": w.rpm, "min": 1000, "max": 6000}], "thermal": "nominal", "ok": True})
        self.loop_fast()
        self.check_grants()
        self.core.throttle_cycle(sleep=self.in_slice)
        if self.mid:
            self.do(self.mid)
        self.check()

    def in_slice(self, _seconds):
        op, self.mid = self.mid, None
        if op:
            self.do(op)

    def do(self, op):
        try:
            self.op(*op[1:5])
        except core_mod.ApiError as e:
            self.say("   refused:", e.msg)
        self.check_grants()

    # ---- what must hold
    def bad_since(self, key, wrong, ticks, words):
        """`wrong` may be true for a while, but not for more than `ticks` ticks in a row."""
        if not wrong:
            self.since.pop(key, None)
        elif self.n - self.since.setdefault(key, self.n) > ticks:
            raise Violation("%s (for %d ticks)" % (words, self.n - self.since[key]))

    def check_grants(self):
        """Whatever was granted since the last look keeps to the caps, the headroom, the guard and the fan limit."""
        c = self.core
        rows = c.db.q("SELECT * FROM leases WHERE status='granted'")
        new = [r for r in rows if r["id"] not in self.granted]
        self.granted = {r["id"] for r in rows}
        if not new:
            return
        st = c.settings()
        cores, ram = sum(r["cpu_cores"] for r in rows), sum(r["ram_gb"] for r in rows)
        if cores > min(CORES, st["max_cpu_cores"] or CORES) or (st["max_ram_gb"] and ram > st["max_ram_gb"] + 1e-6) or \
                (st["max_mac_jobs"] and len(rows) > st["max_mac_jobs"]) or \
                (any(r["gpu"] for r in new) and sum(1 for r in rows if r["gpu"]) > st["mac_gpu_slots"]):
            raise Violation("granted past a cap: %g cores, %g GB, %d leases with %s" % (cores, ram, len(rows), {
                k: st[k] for k in ("max_cpu_cores", "max_ram_gb", "max_mac_jobs", "mac_gpu_slots")}))
        if c.guard["status"] == "tripped" or c.heat["status"] == "over":
            raise Violation("granted while the guard is %s and the fans are %s" % (c.guard["status"], c.heat["status"]))
        promised = 0.0
        for r in rows:
            used = sum(p.ram for p in self.w.procs.values() if p.owner == r["job_id"])
            promised += max(0.0, r["ram_gb"] - used)
        left = self.w.available() - promised
        # (what a job without its lease still holds looks like another program's memory: half of it could be given back.
        # So does what an earlier run of the job left behind)
        known = {g["pgid"] for g in c.groups.values()}
        loose = sum(p.ram for p in self.w.procs.values() if p.owner and (
            p.owner not in [r["job_id"] for r in rows] or p.pgid not in known))
        if left < st["ram_headroom_gb"] - 0.02 - (loose / 2 if self.w.macos else 0):
            if any(r["alone"] is not None for r in new):
                return self.check_alone(rows, left, st)
            raise Violation("granted into the headroom: %.2f GB would be left of %g" % (left, st["ram_headroom_gb"]))

    def reserve(self, st):
        return max(st["ram_headroom_gb"] / 5, st["ram_headroom_gb"] - 2.4)          # (2.4: the default for 16 GB)

    def check_alone(self, rows, left, st):
        """A job was started below the headroom: only when nothing of ours is there, a part of it stays free, nothing
        is wrong with the memory, and the guard has not stopped a job a moment ago."""
        queued = {r["job_id"] for r in self.core.db.q("SELECT job_id FROM leases WHERE status='queued'")}
        # (what a job that is over left behind is a program like any other: nobody waits for its end. Nor for that of a
        # job without a pid whose session went quiet: the guard has given up on it)
        queued |= {j["id"] for j in self.core.db.q("SELECT * FROM jobs") if j["state"] in ("finished", "needs_relaunch") or j["exited"] or
                   not (j["pid"] or self.core._coop_running(j))} | {rows[0]["job_id"]}
        others = [p.owner for p in self.w.procs.values() if p.owner and p.owner not in queued]
        if len(rows) > 1 or others or left < self.reserve(st) - 0.02 or self.w.pressure != "normal" or \
                self.w.t - (self.core.guard["last_action_at"] or 0) < 600:
            raise Violation("started alone with %d leases, jobs %s, %.2f GB left, pressure %s, guard %s" % (
                len(rows), others, left, self.w.pressure, self.core.guard))

    def still_stopped(self, when, allowed=()):
        for p in self.w.procs.values():
            if p.stopped == "us" and p.owner not in allowed:
                raise Violation("pid %d of %s is still stopped although %s" % (p.pid, p.owner, when))

    def check(self):
        c, w = self.core, self.w
        if w.wild:
            raise Violation("signalled processes that are no job's: %s" % w.wild)
        frozen = {jid for jid in c._frozen if c.job(jid)["state"] == "paused"}
        self.still_stopped("it is neither frozen nor in a slice", frozen)
        if not c._throttled and not c._bg_mine:
            slow = [(p.pid, p.owner) for p in w.procs.values() if p.bg and not p.bg_theirs]
            if slow:
                raise Violation("nothing is slowed, and still at background priority: %s" % slow)
        jobs = c.active_jobs()
        for j in jobs:
            alive = [p for p in w.procs.values() if p.owner == j["id"]]
            lead = w.procs.get(j["pid"]) if j["pid"] else None
            ours = lead is not None and lead.started == j["pid_started"] and c._authority(j)[0] is not None
            is_group = ours and c._authority(j)[0] == "group"
            self.bad_since(("runs", j["id"]), is_group and j["state"] == "paused" and j["reason"] in ("user", "heat") and
                           not j["exited"] and any(not p.stopped for p in alive if p.pgid == lead.pgid),
                           150 if j["exit_after_save"] else 60,         # (the guard has asked it to stop: that is followed up instead)
                           "%s is paused (%s) but runs on" % (j["id"], j["reason"]))
            self.bad_since(("stop", j["id"]), ours and j["state"] == "pausing" and j["exit_after_save"] and
                           j["desired"] == "paused" and c.guard["status"] != "tripped",
                           120, "%s was asked to stop (%s) and nothing follows it up" % (j["id"], j["reason"]))
            self.bad_since(("straggler", j["id"]), j["state"] == "pausing" and j["exit_after_save"] and j["reason"] == "user" and
                           any(p.term for p in alive), 150, "%s got a SIGTERM and runs on" % j["id"])
            self.bad_since(("resuming", j["id"]), j["state"] == "resuming" and not j["relaunch_wait"] and is_group and
                           not j["pid_self"] and not j["relaunches"], 30, "%s stays 'resuming'" % j["id"])
            self.bad_since(("cancel", j["id"]), j["cancel_requested"] and any(p.stopped == "us" for p in alive),
                           120, "%s is cancelled but stays frozen" % j["id"])
            self.bad_since(("dead", j["id"]), bool(j["pid"]) and not alive and not j["exited"], 60,
                           "%s has no process left and still counts as %s" % (j["id"], j["state"]))
        # a `loadcap run` that was killed before it started its command has no place any more
        for k in self.clients:
            self.bad_since(("killed", k.jid), k.wrapper is not None and k.gone and k.stage == "queued" and c.db.one(
                "SELECT 1 AS x FROM leases WHERE id=? AND status IN ('granted','queued')", (k.lid,)), 25,     # (it is looked for twice, and a restart begins again)
                "%s has a lease although its loadcap run was killed" % k.jid)

        # the queue: with no local lease granted, no job's process there and room for the first one, it moves
        q = [r for r in c.queue() if r["backend"] == "mac"]
        st = c.settings()
        room = q and w.available() - q[0]["ram_gb"] >= st["ram_headroom_gb"] + 1.1 and w.pressure != "critical" and \
            (st["guard_mode"] != "strict" or not w.swap)
        idle = room and not any(p.owner for p in w.procs.values()) and c.mac_awake and c.heat["status"] != "over" and \
            not c.db.one("SELECT 1 AS x FROM leases WHERE status='granted'")
        # (a job without a process whose session was told to stop it: it is waited for until that session has been
        # quiet for 10 minutes, see _coop_running)
        told = any(c._coop_running(j) for j in jobs)
        self.since.pop("queue" if told else "queue-told", None)
        self.bad_since("queue" + "-told" * told, bool(idle), 450 if told else 12, "nothing runs, there is room, and %s waits: %s; guard %s" % (
            q and q[0]["id"], q and q[0]["reason"], c.guard))
        # ...and with room for the first one, but not next to the headroom, it is started alone (after 30 s, and a minute
        # for a guard that has tripped for the memory of other programs)
        alone = q and w.available() - q[0]["ram_gb"] >= self.reserve(st) + 0.05 and w.pressure == "normal" and \
            (st["guard_mode"] != "strict" or not w.swap) and not any(p.owner for p in w.procs.values()) and c.mac_awake and \
            c.heat["status"] != "over" and not c.db.one("SELECT 1 AS x FROM leases WHERE status='granted'") and \
            w.t - (c.guard["last_action_at"] or 0) > 600 and not told
        self.bad_since("alone", bool(alone), 60, "nothing runs, it fits alone, and %s waits: %s; guard %s" % (
            q and q[0]["id"], q and q[0]["reason"], c.guard))
        # a job that was started below the headroom is not stopped for being there
        held = c.db.q("SELECT * FROM leases WHERE status='granted' AND backend='mac'")
        if len(held) == 1 and held[0]["alone"] is not None and c.guard["reason"].startswith("only") and \
                c.guard["status"] == "tripped" and c.guard["free_gb"] >= held[0]["alone"] / 2 + 0.02:
            raise Violation("%s runs alone, %.2f GB of %.2f are free, and the guard trips: %s" % (
                held[0]["job_id"], c.guard["free_gb"], held[0]["alone"], c.guard["reason"]))
        never = q and not q[0]["guessed"] and w.sys_ram < 4 and not any(p.owner for p in w.procs.values()) and \
            q[0]["ram_gb"] + st["ram_headroom_gb"] > RAM_GB
        self.bad_since("never", bool(never), 12, "%s can never fit and holds up the queue: %s" % (q and q[0]["id"], q and q[0]["reason"]))

    def settle(self):
        """The operations stop, memory is free, the fans are quiet, the user resumes everything: within an
        hour everything has run or is over, nothing is stopped and nothing is reserved."""
        w, c = self.w, self.core
        w.sys_ram, w.pressure, w.rpm = 3.0, "normal", 1200
        c.on_wake("settling")
        c.update_settings({"guard_mode": "growth", "ram_headroom_gb": 2.4, "max_cpu_cores": 0, "max_ram_gb": 0, "max_mac_jobs": 0,
                           "mac_gpu_slots": 1})
        for p in w.procs.values():
            p.stopped = None if p.stopped == "other" else p.stopped
        for p in list(w.procs.values()):
            w.settle_term(p)
        self.say("---- settling")
        for n in range(1500):
            if n % 100 == 0 and n < 500:    # (a relaunched job runs again: at some point it is enough)
                self.core.resume_all()
            self.tick()
        c = self.core
        if c.guard["status"] == "tripped":
            raise Violation("the guard never cleared: %s" % c.guard)
        held = c.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')")
        if held:
            raise Violation("leases left after everything ended: %s" % [(r["id"], r["job_id"], r["status"], r["reason"],
                            (c.job(r["job_id"]) or {}).get("state")) for r in held])
        if c._frozen or c._stopped_now or c._throttled or c._stops:
            raise Violation("left behind: frozen %s, stopped %s, throttled %s, stops %s" % (
                c._frozen, c._stopped_now, c._throttled, c._stops))


@contextlib.contextmanager
def machine(folder, relaunch=False):
    """A quiet simulated machine with a coordinator, for a test that does its own steps (Client(...), sim.tick())."""
    sim = Sim(0, 0, str(folder))
    with installed(sim.w, relaunch):
        sim.boot()
        try:
            sim.tick()
            yield sim
        finally:
            sim.core.db.conn.close()
            sim.core.rdb.conn.close()


def run(seed, ticks=300, ops=None, log=None, relaunch=None):
    """One simulation. -> None, or what went wrong. ops: the operations to run instead of the seed's own."""
    folder = tempfile.mkdtemp(prefix="loadcap-sim-")
    sim = Sim(seed, ticks, folder, log)
    by_tick = {o[0]: o for o in (plan(seed, ticks) if ops is None else ops)}
    try:
        with installed(sim.w, seed % 2 == 1 if relaunch is None else relaunch):
            sim.boot()
            sim.op("ram", 0.3, 0, 0)
            for n in range(ticks):
                sim.tick(by_tick.get(n))
            sim.settle()
        return None
    except Violation as e:
        return "tick %d: %s" % (sim.n, e)
    except Exception:
        return "tick %d: %s" % (sim.n, traceback.format_exc())
    finally:
        for db in (sim.core.db, sim.core.rdb) if sim.core else ():
            db.conn.close()
        shutil.rmtree(folder, ignore_errors=True)


def kind_of(problem):
    """What went wrong without the ids and numbers: two runs with the same kind show the same bug."""
    import re
    last = problem.strip().splitlines()[-1]
    return re.sub(r"\d[\d.]*", "#", re.sub(r"^tick \d+: ", "", last))[:90]


def shrink(seed, ticks, relaunch=None):
    """Leave out operations for as long as the same kind of problem remains."""
    ops = [o for o in plan(seed, ticks) if o[1] != "none"]
    first = run(seed, ticks, ops, relaunch=relaunch)
    if first is None:
        return ops, None
    size = max(1, len(ops) // 2)
    while size:
        n = 0
        while n < len(ops):
            less = ops[:n] + ops[n + size:]
            got = run(seed, ticks, less, relaunch=relaunch)
            if got and kind_of(got) == kind_of(first):
                ops = less
            else:
                n += size
        size //= 2
    return ops, first


SETTINGS = {"cap_cores": ("max_cpu_cores", [0, 0, 2, 4, 6]), "cap_ram": ("max_ram_gb", [0, 0, 3, 6, 10]),
            "cap_jobs": ("max_mac_jobs", [0, 0, 1, 2]), "headroom": ("ram_headroom_gb", [1.5, 2.4, 2.4, 6, 12]),
            "gpu_slots": ("mac_gpu_slots", [0, 1, 1, 2]), "cpu_cap": ("cpu_cap_pct", [0, 30, 60]),
            "fan_limit": ("fan_limit", ["quiet", "balanced", "full"]), "guard_mode": ("guard_mode", ["growth", "growth", "strict"])}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seeds", default="0:50", help="one seed or from:to")
    ap.add_argument("--ticks", type=int, default=300)
    ap.add_argument("--shrink", action="store_true")
    ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    logging.disable(logging.CRITICAL)
    lo, _, hi = a.seeds.partition(":")
    seen, runs = {}, 0
    for seed in range(int(lo), int(hi or int(lo) + 1)):
        got = run(seed, a.ticks)
        runs += 1
        if got:
            seen.setdefault(kind_of(got), []).append((seed, got))
    for k, hits in sorted(seen.items(), key=lambda kv: -len(kv[1])):
        print("%4d x  %s\n        e.g. seed %d, %s" % (len(hits), k, hits[0][0], hits[0][1][-1500:]))
        if a.shrink:
            ops, _ = shrink(hits[0][0], a.ticks)
            print("        operations: %s" % [(o[0], o[1]) for o in ops])
            log = [] if a.log else None
            print("        %s" % run(hits[0][0], a.ticks, ops, log))
            print("\n".join("        " + x for x in log or []))
    print("%d runs, %d with a problem" % (runs, sum(len(h) for h in seen.values())))
    return 1 if seen else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
