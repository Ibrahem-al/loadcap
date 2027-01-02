"""`loadcap run`: class Run, from the arguments to the exit code. What only some runs need is in run_*.py: a limit on memory, a longest
wait, a job around this command, CI, a coordinator that goes away."""
import errno
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error

# (job_memory is for run_guard.py: all that a run needs is loaded before it waits, since an upgrade may replace the files meanwhile)
from . import (job_memory, process_id, project_file, run_ci, run_endings, run_guard, run_limits, run_max_time, run_max_wait,  # noqa: F401
               run_memory, run_nested, run_retry, run_sizes, run_wait, run_workers, sandbox_queue, service, slots_cmd, system, usual_sizes)
if system.WINDOWS:
    from . import awake

CANCELLED = "the job was cancelled or stopped before its command had started; the command was not run. " + run_endings.ASK_FIRST
ENDED = "the job was ended while it waited; the command was not run. " + run_endings.ASK_FIRST


# (loading the rules for credentials takes a millisecond, and most commands have nothing that they could match)
MAY_HOLD_ONE = re.compile(r"(?i)token|secret|pass|key|auth|credential|cookie|bearer|://|\s-u[\s=]|-user|\b(?:sk|pk|hf)[-_]|AKIA|AIza|eyJ|"
                         r"(?=[\w-]*\d)[\w-]{15,}")


def shown(cmd):
    """The label of a job without --label: its command, without the credentials that can be told by their shape. Other agents read
    it in `loadcap status`, and people paste that into bug reports."""
    if MAY_HOLD_ONE.search(" ".join(cmd)):
        from . import credentials
        cmd = [credentials.without_credentials(cmd)]
    return " ".join(cmd)[:120]


class NotRun(Exception):
    """The command isn't started, and it has been said why. code: for `loadcap run`; its_end: for the history."""

    def __init__(self, code=1, **its_end):
        Exception.__init__(self)
        self.code, self.its_end = code, its_end


class Run(object):
    """One `loadcap run`. main() decides where the command runs: directly(), inside() another job, or, as usual, queued()."""

    def __init__(self, args, cmd, network):
        self.args, self.cmd = args, cmd
        self.network, self.box = network, None      # cli.api, and in an agent's sandbox the way around it (sandbox_queue.Client)
        self.project = project_file.wanted(cmd, args.quiet)
        self.cpu = run_limits.Cpu(args.max_cpu, args.cpu, self.project.max_cpu)
        self.time = run_max_time.Limit(args.max_time)
        self.memory = run_memory.Limit(args.max_ram, args.ram, cmd, self.cpu, self.project.max_ram, self.time)      # (starts it, and hears its end)
        self.limit = run_max_wait.Limit(args, cmd, self.cpu, self.project.slot, self.project.disk)
        self.ask = run_retry.Patient(self.api, args.quiet, self.limit)       # (never starts a coordinator: one that goes away is waited for)
        self.known = project_file.heavy(cmd, run_max_wait.here())
        self.named = bool(args.label or self.known)     # (else it is just the command line, which the public page doesn't show)
        self.watches = project_file.watches(cmd, run_max_wait.here())
        self.label = args.label or (self.known[0] if self.known else shown(cmd))
        self.jid = self.lid = None      # the job and the lease
        self.sid = self.own = None      # the session, and the same if this run has opened it
        self.elsewhere = False          # the coordinator doesn't see this process: it is outside of our container
        self.proc = self.guard = None
        self.early = None               # a list while the command is being started: the signals that arrive meanwhile
        self.passed_on = False          # a signal to this process that could have ended the command
        self.leaves = None              # when a signal ended the waiting
        self.asks, self.held = False, None      # POST /jobs has no answer yet; the signal that waits for that
        self.ignored = False            # is Ctrl-C ignored here, and so by the command too?
        self.its_end = {}               # of a job whose command never started
        self.tidy = None
        self.ended, self.over = threading.Event(), threading.Event()       # the command; this run

    def api(self, method, path, body=None, timeout=10):
        return self.network(method, path, body, timeout=timeout) if self.box is None else self.box.api(method, path, body)

    def note(self, line):
        """What --quiet leaves out."""
        if line and not self.args.quiet:
            print(line, file=sys.stderr, flush=True)

    def main(self):
        """-> the exit code of `loadcap run`"""
        limit = self.limit
        _own_locale()
        up = ensure_up()
        self.box = box = None if up else sandbox_queue.connect()
        if box is not None:
            box.strict, box.named, box.say_away = limit.strict, self.named, self.ask.say_away
            # (client.py in the command can't reach the coordinator from in here: it would wait for ever to hear that its job isn't paused)
            os.environ.setdefault("LOADCAP_OFFLINE", "1")
            if limit.disk and limit.no_disk("in this agent's sandbox"):
                return run_max_wait.EX_NO_QUEUE
        elif not up:
            return self.directly(service.problem)
        try:
            outer, stays = self.around() if box is None else (box.outer, True)
        except run_retry.Gone as e:
            return self.directly(str(e))
        return self.queued() if outer is None else self.inside(outer, stays)

    # ------------------------------------------------------------------------------------- without a job of its own
    def directly(self, why, started=None):
        """Without the coordinator, but never not at all (unless --strict says so)."""
        why = " (%s)" % why.split("\n")[0] if why else ""
        if self.limit.strict:
            return self.limit.refuse(why)
        self.cpu.why_not = run_max_wait.GONE
        run_max_wait.say("coordinator unavailable%s, running the command directly" % why)
        self.as_it_came()
        return _call(self.cmd, self.memory, started)

    def around(self):
        """-> (the lease of the job around this command, or None; does it stay until this command has ended too?)"""
        outer = run_nested.outer_lease(self.ask)
        stays = run_nested.stay(self.ask, outer) if outer is not None else None
        return (None if stays is False else outer), stays

    def inside(self, outer, stays):
        """In the lease of the job around this command (run_nested.py)."""
        args, limit, memory = self.args, self.limit, self.memory
        lacks = slots_cmd.not_held(limit.slots, outer, limit.word)
        if limit.slots and not lacks and not stays:
            lacks = [limit.word(n) for n in limit.slots], "for longer than the job around this command runs"
        if lacks:
            return limit.unconfirmed(*lacks)
        if limit.disk > (outer.get("disk_gb") or 0) and limit.no_disk("inside a loadcap job that didn't ask for that much itself"):
            return run_max_wait.EX_NO_QUEUE
        self.note(run_nested.line(outer, args.cpu, args.ram, args.gpu))
        memory.nested(outer.get("max_cpu"), outer.get("max_ram"))
        # (these need this process beside the command)
        if system.WINDOWS or memory.gb or self.time.s or self.cpu.cores and self.cpu.why_not:
            return _call(self.cmd, memory)
        return _become(self.cmd)

    # ---------------------------------------------------------------------------------- with a job and a lease of its own
    def queued(self):
        """Ask for a place, wait for it, start the command, wait for its end, tell how it ended."""
        run_nested.forget_job()
        self.cwd = run_max_wait.here()
        try:
            most = self.join_session()
        except run_retry.Gone as e:
            return self.directly(str(e))
        threading.Thread(target=self.heartbeat, daemon=True).start()
        try:
            self.catch_signals()
            lease = self.wait(self.ask_for_place(self.register(most)))
            self.start(lease)
            return self.tell_end(system.wait(self.proc))
        except NotRun as e:
            self.its_end = e.its_end
            return e.code
        except run_max_wait.NotConfirmed as e:
            return self.limit.unconfirmed(*e.args)
        except urllib.error.HTTPError as e:
            if self.proc is not None:
                raise
            why = run_retry.http_error_text(e)
            self.its_end = {"end_reason": "not_started", "reason": why}
            return self.not_taken(why)
        except run_retry.Gone as e:         # (only requests before the start of the command raise it)
            return self.without_it(str(e))
        except SystemExit as e:
            if self.proc is None and e.code == 128 + signal.SIGTERM:
                run_max_wait.ended_waiting()
            raise
        finally:
            self.clean_up()

    def join_session(self):
        """-> `loadcap limits --cpu`, as the coordinator says it"""
        self.sid = self.args.session or os.environ.get("LOADCAP_SESSION_ID")
        if not self.sid:
            return self.open_session()
        if self.box is not None:
            return self.box.last.get("max_cpu_cores")
        # (no heartbeat for a session that is there already: that would open one again that has been ended)
        return project_file.total_cores(self.ask)

    def open_session(self):
        r = self.ask("POST", "/sessions", {
            "name": self.args.name or os.path.basename(self.cwd) or "loadcap-run", "task": self.label, "priority": self.args.priority,
            "cwd": self.cwd})
        self.sid = self.own = r["session_id"]
        return r.get("max_cpu_cores")

    def heartbeat(self):
        said_over, notes = False, 0
        while not self.over.wait(20.0):
            try:
                r = self.api("POST", "/sessions/%s/heartbeat" % self.sid, {
                    "keepalive": True, "holding": self.label, **({"job_id": self.jid} if self.elsewhere else {})}, timeout=5)
                over = (r.get("over_ram") or {}).get(self.jid)
                if over and not said_over:          # it uses far more memory than it asked for (core/over_use.py)
                    said_over = True
                    self.note("loadcap run: this command " + run_wait.plain(over, 500))
                if self.own and r.get("unread_notes", 0) > notes:       # from the dashboard: nobody else reads what is for this session
                    for n in self.api("GET", "/sessions/%s/inbox?peek=1" % self.sid, timeout=5)["notes"][notes:]:
                        notes += 1
                        run_max_wait.say("note from the dashboard: " + run_wait.plain(n["text"], 4000))
            except Exception:
                pass

    def catch_signals(self):
        for s in (signal.SIGTERM, signal.SIGINT, system.SIGHUP, system.QUIT):      # (QUIT, None on Windows: it would end only this process, not the command)
            if s and (s == signal.SIGTERM or signal.getsignal(s) != signal.SIG_IGN):    # (nohup: ignored here, and so by the command too)
                signal.signal(s, self.on_signal)
        # A script's shell lets what it starts with `&` ignore Ctrl-C. While it waits it leaves the queue all the same: else the command
        # starts when the script is long gone
        self.ignored = signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        if self.ignored:
            signal.signal(signal.SIGINT, self.on_signal)

    def as_it_came(self):
        """Right before the command starts: it ignores Ctrl-C where the shell protects it from that, as without loadcap."""
        if self.ignored:
            signal.signal(signal.SIGINT, signal.SIG_IGN)

    def on_signal(self, signum, frame):
        if self.proc is not None:
            if signum != system.RESIZED:
                self.passed_on = True
            # (Windows: this comes only once the command has ended, and says why)
            if system.WINDOWS or self.proc.poll() is None:
                try:
                    system.pass_on(self.proc, signum, missed=frame is None)
                except OSError:
                    pass
        elif self.early is not None:
            self.early.append(signum)           # (quitting now would leave the command running without its lease)
        elif self.leaves is None or time.monotonic() - self.leaves > AGAIN_S:
            if self.leaves is None and self.asks and not self.ask.failing:
                self.leaves, self.held = time.monotonic(), signum
            else:
                self.leave(signum)

    def leave(self, signum):
        self.leaves = time.monotonic()
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)      # (clean_up takes the job and the lease out of the queue)

    def leave_now(self):
        """A signal came while the job was asked for: without the answer clean_up would not know which job that is, and it would be
        listed as running for the seconds until the coordinator sees that this process is gone."""
        signum, self.held = self.held, None
        if signum is not None:
            self.leave(signum)

    def register(self, most):
        """The job, with what is known of the command. -> the coordinator's answer"""
        args, cmd = self.args, self.cmd
        if isinstance(args.cpu, run_workers.AllCores):
            args.cpu = run_workers.AllCores(most)
        cores, source = run_workers.named(args.cpu, self.cpu.cores, self.cpu.source, most)
        self.workers = run_workers.Workers(cores, cmd, self.cwd, off=args.no_worker_limits, flag=source)
        self.about = run_sizes.job_fields(cmd, self.cwd, self.workers.size_word())
        # (a test or a linter: its last runs may have taken seconds. Whoever says what it needs wants that place)
        if self.known and self.known[3:] and not (args.cpu or args.ram or args.gpu) and self.about:
            self.about["unless_short"] = True
        try:
            job = self.open_job()
        except urllib.error.HTTPError as e:
            if e.code != 404 or not self.own or args.tab:
                raise
            self.open_session()     # (it was started again in between, and had this one only in memory: a full disk)
            job = self.open_job()
        if job.get("state") == "finished":      # (the first answer got lost, and somebody cancelled the job meanwhile)
            run_max_wait.say(CANCELLED)
            raise NotRun()
        if self.cpu.only_there():
            self.cpu.check()
        return job

    def open_job(self):
        # (in an agent's sandbox the coordinator sees the end of this process at once)
        self.asks = self.box is None
        try:
            return self.ask_for_job()
        finally:
            self.asks = False
            self.leave_now()

    def ask_for_job(self):
        r = self.ask("POST", "/jobs", {
            **self.about,
            "session_id": self.sid,
            "tab_id": self.args.tab,
            "backend": "mac",
            "label": self.label,
            "named": self.named,
            **self.memory.resume(self.cmd),
            "cwd": self.cwd,
            "waiter": process_id.myself(),
            "claims": True,             # (run_retry.last_look)
            "max_cpu": self.cpu.cores,
            "max_ram": self.memory.gb,
            "limits_dir": run_limits.my_folder(),
        }, already=self.leave_now)      # (no answer: the coordinator is away, and nobody waits for that)
        self.jid, self.elsewhere = r["job_id"], bool(r.get("elsewhere"))
        self.cpu.registered(r)
        return r

    def ask_for_place(self, job):
        """-> the lease, granted or queued"""
        if system.in_no_folder(self.cmd[0]):        # (it would wait for its turn, only to say this)
            e = FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), self.cmd[0])
            raise NotRun(_not_started(self.cmd, e), end_reason="not_started", reason=reason(self.cmd, e))
        args, cpu, memory, limit = self.args, self.cpu, self.memory, self.limit
        program = run_workers.sizing_program(self.about.get("size_name", ""), self.cwd)
        self.sizes = sizes = run_sizes.choose(
            args.cpu, args.ram, job.get("learned"), {"cpu_cores": args.approx_cpu, "ram_gb": args.approx_ram}, program,
            usual_sizes.usual(self.cmd, self.known, self.cwd), self.project.sources, run_sizes.whole_suite(self.cmd))
        if memory.gb:                   # (a size loadcap chose: it cannot use more)
            sizes.ram = min(sizes.ram, memory.gb)
        if cpu.cores:
            sizes.cpu = min(sizes.cpu, cpu.cores)
        # Its last runs took seconds: no place in the queue. But a slot, a disk need and a limit hold for a short run too.
        self.short = job.get("short") is True and not (limit.slots or limit.disk or cpu.cores or memory.gb)
        if self.short:
            from . import init_asks
            if init_asks.person_reads():        # (somebody who tries two at once would think that the queue is broken)
                self.note("loadcap run: not queued, its last runs took under 10 s")
            return {"status": "granted"}
        try:
            lease = self.open_lease()
        except urllib.error.HTTPError as e:
            lease = self.open_lease_again() if e.code == 404 else None      # (as in register)
            if lease is None:
                raise
        self.not_refused(lease)
        self.note(sizes.line(lease))
        self.note(run_max_wait.back(lease))
        if self.watches:
            self.note("loadcap run: this Vitest waits for changes when it is done, and keeps its place in the queue until you quit it. "
                      "To run the tests once, add --run (npm test -- --run)")
        return lease

    def open_lease(self):
        r = self.ask("POST", "/leases", {
            "session_id": self.sid,
            "job_id": self.jid,
            "backend": "mac",
            "cpu_cores": self.sizes.cpu,
            "ram_gb": self.sizes.ram,
            "guessed": self.sizes.guessed,
            "gpu": bool(self.args.gpu),
            "vram_gb": self.args.vram,
            "est_minutes": self.args.est,
            "disk_gb": self.limit.disk,
            "place": self.limit.place(),
            "agent": self.limit.agent(),
            **({"slots": self.limit.slots} if self.limit.slots else {}),
        }, already=lambda: run_retry.lease_of(self.api, self.jid))
        self.lid = r.get("lease_id")
        return self.limit.confirmed(r)

    def open_lease_again(self):
        """The lease is not there any more. None: because someone ended the job or the session."""
        job = self.ask("GET", "/jobs/%s" % self.jid, missing_ok=True)
        try:
            if job is None:         # it came back with another database
                self.open_session()
                self.open_job()
            elif run_retry.ended_by_user(job) and not run_retry.on_hold(job):
                return None
            return self.open_lease()
        except urllib.error.HTTPError as e:
            if job is None:
                raise run_retry.Gone("it answers with HTTP %d" % e.code)
            return None

    def not_refused(self, lease):
        """An agent sees exit code 1 and may take it for a failed build, so it is told that nothing ran, and what to do."""
        if lease.get("status") == "refused":
            run_max_wait.say("lease refused: %s" % lease.get("reason", "unknown"))
            run_max_wait.say("the command was NOT started; this is not a failure of the command. Ask for less with --cpu or --ram "
                             "(`loadcap limits` shows what may be asked for)")
            raise NotRun(end_reason="refused")
        return lease

    def wait(self, lease):
        """Until the lease is granted, and the coordinator knows that the command starts now. -> what it holds"""
        waiting, status = run_wait.Waiting(self.args.quiet), lease.get("status")
        while status == "queued" or run_retry.not_yet(job := self.last_look()):
            if status != "queued":
                self.limit.check()
                time.sleep(self.limit.nap())
            lease = self.look(waiting) or lease
            status = lease.get("status")
        self.limit.check()          # (exits: the answers took so long that the time is well over)
        if run_retry.is_over(job):
            run_max_wait.say(CANCELLED if job["state"] == "finished" else ENDED)
            raise NotRun()
        if self.limit.slots and isinstance(lease.get("slots"), str):        # (0.5.0, back in its place meanwhile, passes on the database's text)
            raise run_max_wait.NotConfirmed([self.limit.word(n) for n in self.limit.slots], run_max_wait.OLD)
        waiting.over()
        return dict(lease, **{k: job[k] for k in ("slots", "alone", "cut") if k in job})

    def last_look(self):
        # (a short run has no lease that it could claim: it only looks whether somebody has cancelled or paused it)
        return run_retry.job_now(self.api, self.jid) if self.short else run_retry.last_look(self.ask, self.api, self.jid)

    def look(self, waiting):
        """One look at the lease, and a pause if it is still queued. -> the lease, or None: nobody could say"""
        ask, limit = self.ask, self.limit
        try:
            leases = ask("GET", "/leases", expect=list)
        except run_retry.Gone:
            if not run_retry.still_on_hold(self.api, self.jid, ask.on_hold):
                raise
            if not ask.on_hold:         # (it has just been said that the command runs directly soon)
                self.note("loadcap run: the job is paused, so it keeps waiting")
            ask.on_hold = True
            return None
        lease = next((x for x in leases if x.get("id") == self.lid), None)
        ask.on_hold = bool(lease and lease.get("on_hold"))
        if lease is None:               # (GET /leases of the sandbox queue shows a refused one)
            lease = (run_retry.refused(ask, self.lid) if self.box is None else None) or self.open_lease_again()
            if lease is None:
                run_max_wait.say(ENDED)
                raise NotRun()
            if lease.get("status") == "queued":
                time.sleep(run_retry.PAUSE_S)
        elif lease.get("status") == "queued":       # (also one that had been granted)
            if limit.left() > 0:
                waiting.update(lease, leases)
                self.note(limit.files_disk(lease))
                time.sleep(limit.nap(lease))
            else:
                lease = limit.leave(ask, lease)     # (exits, unless it is not queued any more)
                if lease["status"] not in ("granted", "refused"):
                    lease["status"] = "queued"
        return self.not_refused(lease)

    def start(self, lease):
        cpu, memory, slots = self.cpu, self.memory, slots_cmd.taken(lease.get("slots"), self.limit.slots)
        for line in (run_wait.alone(lease), lease.get("cut") and "loadcap run: %s" % run_wait.plain(lease["cut"], 300), self.workers.line(),
                     slots_cmd.line(slots),
                     run_sizes.not_held(self.cmd, [o for o, v in (("--max-cpu", cpu.cores), ("--max-ram", memory.gb)) if v])):
            self.note(line)
        env = dict(os.environ, LOADCAP_SESSION_ID=self.sid, LOADCAP_JOB_ID=self.jid, LOADCAP_URL=service.url(),
                   LOADCAP_RUN=run_nested.around_command(self.own))
        env = self.workers.apply(slots_cmd.environ(env, slots))
        # MSBuild's server (.NET 11) and workers would build for other jobs too: Pause, Stop and limits then miss a build, or hit another's
        env.setdefault("MSBUILDDISABLENODEREUSE", "1")
        self.usage = run_sizes.Usage()
        self.early = []             # from here on a signal is for the command
        if system.RESIZED:
            signal.signal(system.RESIZED, self.on_signal)
        self.guard = run_guard.Guard()
        self.time.paused = self.is_paused
        self.oom_kills = run_endings.oom_kills()
        self.as_it_came()
        try:
            self.proc = memory.popen(self.cmd, env, first=self.guard.naming(self.jid, service.url() if self.box is None else None, self.own))
        except (OSError, run_memory.CannotLimit) as e:
            raise NotRun(_not_started(self.cmd, e), end_reason="not_started", reason=reason(self.cmd, e))
        # (only now: where a script protects the command from Ctrl-C, it has started that way. npm listens for it all the same. At once:
        # a Ctrl-C between the two lines is lost there)
        signal.signal(signal.SIGINT, self.on_signal)
        run_memory.goes_first(self.proc.pid)        # (at once: only what it starts from then on has it too)
        if self.box is None:
            run_endings.begun(self.jid, self.proc.pid)      # (at once: from here on this process may be killed)
        self.guard.begin(self.proc.pid)
        memory.follow = run_limits.Follow(memory, self.jid,
                                          tell=lambda word: self.api("POST", "/jobs/%s/memory-watch" % self.jid, {"state": word}, timeout=5))
        for s in self.early:
            self.on_signal(s, None)
        _keep_awake_while(os.getpid())
        if self.elsewhere:          # (its pid may be another program's there, and Stop would end that one)
            self.note("loadcap run: loadcap runs outside of this container or sandbox and doesn't see the command: it keeps its place in the "
                      "queue, but Pause, Stop and --max-cpu don't reach it")
        # (the command leads a process group: the coordinator may slow, pause and stop exactly that group)
        its = {"pid": self.proc.pid, "self_pid": True, "self_pgid": system.in_own_group(self.proc)} if not self.elsewhere else {}
        if its and getattr(self.proc, "held_cpu", None):
            its["held_cpu"] = self.proc.held_cpu        # (Windows: a limit that is there already)
        self.said = threading.Thread(target=self.tell_start, args=(its,), daemon=True)      # (a slow answer is no time the command took)
        self.said.start()
        if self.box is not None:        # (there only the heartbeat may come from another thread)
            self.said.join()

    def is_paused(self):
        """Its first process stands still: has somebody paused the job? (loadcap also stops it for moments, to hold a CPU limit)"""
        try:        # (in an agent's sandbox no other thread may ask)
            return self.box is not None or self.api("GET", "/jobs/%s" % self.jid, timeout=5).get("state") in ("paused", "pausing")
        except Exception:
            return True

    def tell_start(self, its):
        """Until it is heard: as long as the coordinator doesn't know the process, Pause, Stop and --max-cpu do nothing to it."""
        if self.box is not None:
            self.ended.set()        # (once: no waiting there)
        r = run_retry.until_heard(lambda: self.api("POST", "/jobs/%s/progress" % self.jid, dict(its, step=0)), self.ended) or {}
        if r.get("max_cpu_problem"):        # (it was taken before the command started, and can't be held now that it runs)
            run_max_wait.say(run_memory.not_held("CPU", r["max_cpu_problem"]))

    def tell_end(self, rc):
        """The command has ended with rc. -> the exit code of `loadcap run`"""
        self.ended.set()
        if self.passed_on:
            self.guard.finish(self.proc.pid)
        self.guard.end()
        system.ended(self.proc)     # (Windows counts the CPU time there)
        # (hours of waiting for changes say nothing about the cores and the time that the tests take where they run once)
        used, ended = {} if self.watches else self.usage.fields(), time.monotonic()
        self.said.join(run_endings.TELL_S)
        code, short = self.memory.ended(rc), bool(rc) and run_endings.ran_out(self.oom_kills)
        answer = run_endings.tell(self.api, self.jid, {      # (kept in a file if the coordinator is away)
            "state": "finished",
            "exited": True,
            "wrapper": True,
            "end_reason": "done" if rc == 0 else "failed",
            "ended_s_ago": round(time.monotonic() - ended, 2),
            **({"reason": run_endings.why_failed(rc, short)} if rc else {}),
            **self.memory.report(),
            **used,
        }, self.proc.pid, self.own)
        if answer is None:
            self.lid = self.own = None
            if code == 128 + signal.SIGTERM and not self.passed_on and self.box is None and service.wait_healthy(RESTART_S):
                answer = run_retry.job_now(self.api, self.jid)      # (it restarts: did its memory guard end the command just before?)
        elif self.own and self.box is None and answer.get("state") == "finished":
            self.lid = None         # (given back with that already, and the end of our session gives back what it may still have: a request less)
        why = run_endings.by_loadcap(answer, code)
        if why:
            print(why, file=sys.stderr, flush=True)
            return code or run_endings.STOPPED
        why = run_endings.by_system(rc, code) if short and code not in (run_memory.EXIT, run_max_time.EXIT) else None      # (its own limit has said so already)
        if why:
            print(why, file=sys.stderr, flush=True)
        return code

    def not_taken(self, why):
        """The coordinator answered that it takes no job like this: mostly because the session that was chosen is over."""
        run_max_wait.say("%s; the command was NOT started" % why)
        if not self.own and "session" in why:
            run_max_wait.say("without %s it gets a session of its own" % (
                "--session" if self.args.session else "LOADCAP_SESSION_ID in the environment"))
        return 1

    def left_behind(self, **how):
        return run_retry.Tidy(self.api, self.jid, self.lid, self.own, **how)

    def without_it(self, why):
        """The coordinator has gone while the command waited."""
        if self.limit.strict:           # (it does not run, so it did not fail)
            self.tidy = self.left_behind(reason=run_max_wait.NOT_WITHOUT.replace("--strict", self.limit.why_strict()))
            return self.directly(why)
        tidy = self.left_behind(runs=True)
        if tidy.ended_meanwhile():
            run_max_wait.say(ENDED)
            return 1
        self.tidy = tidy
        return tidy.ran(self.directly(why, tidy.started), self.memory.report())

    def clean_up(self):
        """Whatever happened: nothing of this run stays in the queue."""
        self.over.set()
        if self.guard is not None and self.proc is None:
            self.guard.end()
        if self.ask.failing:            # interrupted while it did not answer, or run without it: one short try
            (self.tidy or self.left_behind(reason=self.limit.reason)).finish()
            return
        if self.jid and self.proc is None:      # refused, or interrupted while queued: the job never ran
            end = {"state": "finished", "exited": True, "end_reason": "cancelled", **self.its_end}
            if self.limit.reason:
                end["reason"] = self.limit.reason
            if run_endings.tell(self.api, self.jid, end, None, self.own) is None:
                return
        for path in (self.lid and "/leases/%s" % self.lid, self.own and "/sessions/%s" % self.own):
            if path:
                try:
                    self.api("DELETE", path)
                except Exception:
                    pass


AGAIN_S = 1              # npm passes on the Ctrl-C that the terminal has sent here too: the second one must not cut clean_up short
RESTART_S = 5            # so long a coordinator that restarts may be away


def ensure_up():
    if service.healthy(timeout=1.5):
        return True
    if not run_endings.ours():
        service.problem = "nothing answers at LOADCAP_URL=%s" % service.url()
        return False        # someone else's coordinator: never start one for it
    if service.only_slow():
        return True         # (run_retry.Patient waits for its answer, for up to a minute, and says so)
    if os.environ.get("LOADCAP_NO_START"):
        service.problem = "it has stopped"
        return False        # (`loadcap doctor` tries the coordinator that is there, and starts none: check.py)
    if service.sandboxed():
        service.problem = "it cannot be started from inside this agent's sandbox"
        return False        # (it may well run: sandbox_queue.connect finds out)
    if run_ci.name() and not service.has_service():
        # (none is started here, but one that is there may be out of breath, and one that restarts is back in a moment)
        busy = service.port_busy()
        if service.wait_healthy(20 if busy else RESTART_S):
            return True
        service.problem = service.no_answer() if busy else run_ci.not_started()
        return False
    return service.start(quiet=True, wait=20) or service.only_slow(started=True)


def _own_locale():
    """Where no language is set (cron, an app from the Dock, a container) Python puts LC_CTYPE=C.UTF-8 into its environment. The
    command gets what was there: some programs work differently with it (Ruby, initdb)."""
    if os.environ.get("LC_CTYPE") in ("C.UTF-8", "C.utf8", "UTF-8"):
        try:
            import psutil
            if "LC_CTYPE" not in psutil.Process().environ():        # (as this process was started)
                del os.environ["LC_CTYPE"]
        except Exception:
            pass


def _become(cmd):
    """Run cmd as this process, inside a loadcap job. The outer `loadcap run`, Stop and Cancel signal the whole group: a process that
    stayed here and passed that on would give the command every signal twice, and the second one breaks off its cleanup."""
    for s in (signal.SIGPIPE, signal.SIGXFSZ):      # (Python ignores them; subprocess does the same for a child)
        signal.signal(s, signal.SIG_DFL)
    try:
        try:
            os.execvp(cmd[0], cmd)
        except OSError as e:
            script = e.errno == errno.ENOEXEC and run_memory.for_sh(cmd)
            if not script:
                raise
            os.execv(script[0], script)
    except OSError as e:
        return _not_started(cmd, e)


def why_not_started(cmd, e):
    if isinstance(e, run_memory.CannotLimit):
        return "%s: %s" % (run_memory.CANNOT, e)
    if isinstance(e, FileNotFoundError):
        return "command not found: %s" % cmd[0]
    return "cannot run %s: %s" % (cmd[0], e.strerror or e)


def reason(cmd, e):
    """why_not_started() for the history, which names the command as its label does."""
    return why_not_started([shown(cmd[:1])], e)


SCRIPTS = {".sh": "bash", ".ps1": "powershell -File"}      # what Windows doesn't start by itself (error 193: no program)


def _shell_of(path):
    """What a file without a known ending names in its first line (`#!/bin/sh`, `#!/usr/bin/env ruby`), or None."""
    try:
        with open(path, "rb") as f:
            line = f.readline(200)
    except OSError:
        return None
    words = [os.path.basename(x) for x in line[2:].decode("utf-8", "replace").split() if not x.startswith("-") and "=" not in x]
    shell = next((x for x in words if x != "env"), None) if line.startswith(b"#!") else None
    return "python" if shell == "python3" else shell           # (python3 is mostly the Microsoft Store's there)


def _not_started(cmd, e):
    """The command itself could not be started: say so, with a shell's exit codes."""
    if isinstance(e, run_memory.CannotLimit):
        print("loadcap run: %s, so the command was not run: %s" % (run_memory.CANNOT, e), file=sys.stderr)
        return run_max_wait.EX_NO_QUEUE
    missing = isinstance(e, FileNotFoundError)
    shell = SCRIPTS.get(os.path.splitext(cmd[0])[1].lower()) or _shell_of(cmd[0]) if getattr(e, "winerror", None) == 193 else None
    hint = " (a script needs its shell: loadcap run -- %s %s)" % (shell, cmd[0]) if shell else ""
    if missing:
        hint = " (%s)" % system.ENV_HINT.format(cmd[0].partition("=")[0]) if run_sizes.ASSIGN.match(cmd[0]) else \
            " (for a shell builtin, alias or several commands: loadcap run -- %s)" % system.SHELL_HINT
        if len(cmd) == 1 and re.fullmatch(r"[\w./:@%+=,-]+( [\w./:@%+=,-]+)+", cmd[0]) and shutil.which(cmd[0].split()[0]):
            hint = " (leave out the quotes: loadcap run -- %s)" % cmd[0]
        here = system.here(cmd) if system.WINDOWS else None
        if here:
            hint = " (it is in this folder: loadcap run -- %s)" % here
    print("loadcap run: %s%s" % (why_not_started(cmd, e), hint), file=sys.stderr)
    return 127 if missing else 126


def _call(cmd, memory, started=None):
    try:
        return memory.ended(run_retry.call(cmd, memory.popen, started))
    except (OSError, run_memory.CannotLimit) as e:
        memory.not_started = reason(cmd, e)
        return _not_started(cmd, e)
    except run_max_wait.NotConfirmed as e:
        memory.not_started = "%s can't be confirmed" % " and ".join(e.args[0])
        return run_max_wait.unconfirmed(*e.args)


def _keep_awake_while(pid):
    """macOS, and Windows for this process: no idle sleep while pid runs (the display may still sleep; closing the lid still sleeps)."""
    if system.WINDOWS:
        try:
            awake.hold("loadcap run")
        except OSError:
            pass
    if os.path.exists("/usr/bin/caffeinate"):
        try:
            subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(pid)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass
