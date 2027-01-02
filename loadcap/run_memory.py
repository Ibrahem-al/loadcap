"""`loadcap run --max-ram G`: the command and everything it starts are ended when they use more than G GB.

On Linux with a systemd user session the kernel holds the limit (Scope), on Windows the job object (windows.Memory).
Everywhere else a small process beside the job measures it and ends it (Watch, job_memory.py). None of them needs the
coordinator. docs/architecture.md has the reasons.
"""
import errno
import functools
import json
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import job_cgroup, run_wait, service, system

EXIT = 122                      # `loadcap run`'s exit code when it ended the command for its memory (docs/run.md)
CANNOT = "--max-ram cannot be held here"
KEY = "job_max_ram_gb"          # in config.json: the limit of every run that does not say --max-ram
CPU_KEY = "job_max_cpu_cores"   # ...or --max-cpu (run_limits.py)
TIME_KEY = "job_max_minutes"    # ...or --max-time (run_max_time.py)
NICE_KEY = "job_nice"           # ...and the priority that the system gives every run (as `nice -n`)
CONFIG_KEYS = (KEY, CPU_KEY, TIME_KEY, NICE_KEY, "allow_relaunch", "limits_locked", "sandbox_queue", "relay_url")
GB = 1024 ** 3
GOES_FIRST = 500                # Linux: oom_score_adj of a command (0 for most programs, 200 for a service such as the coordinator)
NO_LIMIT = 1 << 62               # for a watcher whose limit was taken away while the job runs
START_S = 20.0                  # for the watcher to say that it can measure (a cold Python on a busy machine)
OK = "ok"
TROUBLE = {                     # why nobody holds a memory limit: what the coordinator is told, and what people read everywhere
    "start": "the process that watches the job's memory does not start",
    "killed": "the process that watches the job's memory was ended again and again",
    "windows": "Windows has not taken the limit",
}


def not_held(what, why):
    """The one sentence for a limit that was set and that nobody holds. what: "CPU" or "memory"."""
    return "the %s limit is NOT held now: %s" % (what, run_wait.plain(why, 300))


def _say(code, detail):
    print("loadcap run: %s (%s)" % (not_held("memory", TROUBLE[code]), detail), file=sys.stderr, flush=True)


@functools.lru_cache(maxsize=None)
def _say_once(words):
    """(config.json is read again when the job is ended at its limit)"""
    print(words, file=sys.stderr)


class CannotLimit(Exception):
    """str() says why. The command has not been started."""


def goes_first(pid):
    """Linux: when memory runs out before the guard can stop a job (that takes 45 s), the kernel kills the process that counts most.
    That is to be one of the job's: without this it was the editor or the database next to it, or, when the job is many small
    processes, the coordinator. What the command starts from now on has it too."""
    try:
        with open("/proc/%d/oom_score_adj" % pid, "r+") as f:
            if int(f.read()) < GOES_FIRST:
                f.seek(0)
                f.write(str(GOES_FIRST))
    except (OSError, ValueError):       # (another system, or it has ended)
        pass


def config_path():
    return os.path.join(service.home(), "config.json")


def _config():
    """What is in it, whatever that is. OSError, ValueError. (Bytes: also UTF-16 and a BOM, as PowerShell 5 writes them.)"""
    with open(config_path(), "rb") as f:
        return json.loads(f.read())


def default(key=KEY, unit="GB"):
    """The limit in config.json, or None. Read here and not asked of the coordinator, which may be down."""
    path = config_path()
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    named = b'"%s"' % key.encode() in raw.replace(b"\0", b"")
    try:
        data = json.loads(raw)          # (bytes: also UTF-16 and a BOM, as PowerShell 5 writes them. core/config.py does the same)
    except ValueError as e:
        if named:
            raise ValueError('%s: not valid JSON (%s); "%s" was not read' % (path, "line %d, column %d: %s" % (
                e.lineno, e.colno, e.msg) if isinstance(e, json.JSONDecodeError) else e, key))
        return None
    if not isinstance(data, dict):
        data = {key: "?"} if named else {}       # (such as a list around it: said below, and not ignored)
    for name in sorted(k for k in data if k not in CONFIG_KEYS and key == KEY):      # (not for each limit)
        _say_once('loadcap: %s: unknown setting "%s" (known: %s)' % (path, name, ", ".join(CONFIG_KEYS)))
    most = data.get(key)
    if not _limit_ok(most):
        raise ValueError('%s: "%s" must be a number of %s, or 0 for no limit' % (path, key, unit))
    return float(most) if most else None


def _nice_ok(v):
    return v is None or v is False or (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 19)


def nice():
    """job_nice in config.json, 0 without one. A wrong value stops no command, unlike that of a limit: nothing relies on it."""
    try:
        data = _config()
    except (OSError, ValueError):       # (default() has said what is wrong)
        return 0
    n = data.get(NICE_KEY) if isinstance(data, dict) else None
    if not _nice_ok(n):
        _say_once('loadcap: %s: "%s" must be a whole number from 0 to 19; the command runs at the usual priority' % (config_path(), NICE_KEY))
        return 0
    return n or 0


def at_low_priority(n, first=None):
    """-> what the new process has to call before it becomes the command: first, and the priority, which all that it starts has too.
    Not of this process: it passes on signals, and starts the watcher of a memory limit."""
    def lower():
        if first:
            first()
        try:
            os.setpriority(os.PRIO_PROCESS, 0, max(n, os.getpriority(os.PRIO_PROCESS, 0)))      # (`nice loadcap run` counts too)
        except OSError:
            pass
    return lower


def _limit_ok(v):
    return v is None or v is False or (isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < math.inf)


def config_problems():
    """What is wrong in config.json, one line each: for the coordinator's log and `loadcap doctor`. The coordinator starts
    whatever is in there, and `loadcap run` only looks at what it needs itself."""
    nothing, locks = "so nothing in it is in force", ", but your limits are locked"      # (core/config.py: LIMITS_LOCKED)
    try:
        with open(config_path(), "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return []
    except OSError as e:
        return ["can't be read (%s), %s" % (e.strerror, nothing + locks)]
    nothing += locks if b"limits_locked" in raw.replace(b"\0", b"") else ""
    try:
        data = json.loads(raw)
    except ValueError as e:         # (or no text at all)
        return ["is not valid JSON (%s), %s" % (e, nothing)]
    if not isinstance(data, dict):
        return ["must be one JSON object, like {\"%s\": 8}, %s" % (KEY, nothing)]
    out = ['"%s" must be true or false, so it is not used' % k for k in ("allow_relaunch", "sandbox_queue")
           if data.get(k) is not None and not isinstance(data[k], bool)]
    if data.get("limits_locked") not in (None, True, False):
        out.append('"limits_locked" must be true or false; until then your limits are locked')
    out += ['"%s" must be a number of %s, or 0 for no limit; until then `loadcap run` starts nothing' % (k, unit)
            for k, unit in ((KEY, "GB"), (CPU_KEY, "cores"), (TIME_KEY, "minutes")) if not _limit_ok(data.get(k))]
    if not _nice_ok(data.get(NICE_KEY)):
        out.append('"%s" must be a whole number from 0 to 19; until then jobs run at the usual priority' % NICE_KEY)
    return out + ['unknown setting "%s" (known: %s)' % (k, ", ".join(CONFIG_KEYS)) for k in sorted(data) if k not in CONFIG_KEYS]


def unasked(key, own, theirs, size):
    """The limit of a run without the option for it. own: the user's default (config.json). theirs: the project's, which can
    be stricter, never looser. -> (limit or None, where it is from)"""
    source = key
    if theirs and (not own or theirs < own):
        own, source = theirs, "%s in .loadcap.json" % {KEY: "max_ram", CPU_KEY: "max_cpu"}[key]
    # (the user or their agent knows that this one is big: the default is for runaways)
    return max(own, size or 0) if own else None, source


def past_lock(option, flag, key, unit, size):
    """With "limits_locked" in config.json: why --max-ram or --max-cpu (flag, 0: no limit) may not be so much, or None. It may be
    what the run would have without it (size: --ram or --cpu)."""
    own = default(key, unit) if flag is not None else None
    if not own or 0 < flag <= max(own, size or 0):
        return None
    if _config().get("limits_locked") in (None, False):         # (anything else locks: core/config.py)
        return None
    return "%s %g%s: your limits are locked in %s (limits_locked; %s is %g), so a run can only be held to less. Leave out %s" % (
        option, flag, "m" if flag and unit == "minutes" else "", config_path(), key, own, option)


def for_sh(cmd):
    """A script without a `#!` line, started as every shell starts it: with sh. None: the file is something else, for another
    computer perhaps."""
    path = cmd[0] if "/" in cmd[0] else shutil.which(cmd[0]) or cmd[0]
    with open(path, "rb") as f:
        return None if b"\0" in f.read(256) else ["/bin/sh", path] + list(cmd[1:])


class Limit(object):
    """What one run does about --max-ram. flag, ram: --max-ram and --ram, None when not given. cpu: run_limits.Cpu, for
    the kernel, which holds both in one place. project: max_ram from the project's .loadcap.json. time: run_max_time.Limit."""

    def __init__(self, flag, ram, cmd, cpu=None, project=None, time=None):
        self.cpu, self.child, self.follow, self.rc, self.time = cpu, None, None, None, time
        self.asked, self.name, self.how = flag is not None, os.path.basename(cmd[0]), None
        self.ram, self.project, self.source = ram, project, "--max-ram"
        if flag is None:
            self.gb, self.source = unasked(KEY, default(), project, ram)
        else:
            self.gb = flag or None
        self.over, self.failed = False, None    # failed: why not even a watcher is there (a key of TROUBLE)
        self.not_started = None         # why the command could not even be started

    def nested(self, outer_cpu=None, outer_ram=None):
        """Inside another `loadcap run`, which has the default limit already. outer_cpu, outer_ram: the limits of its job. A memory
        limit that is no higher than this one holds this command too, but only until that job has ended: not for one in the background
        (`loadcap run ... &` in a script, where SIGINT is ignored)."""
        if self.cpu:
            self.cpu.nested(outer_cpu)
        if self.time:
            self.time.nested()
        if not self.asked:
            self.gb, self.source = unasked(KEY, None, self.project, self.ram)
        if self.gb and outer_ram and outer_ram <= self.gb and signal.getsignal(signal.SIGINT) != signal.SIG_IGN:
            self.gb = None

    def resume(self, cmd):
        """What Resume runs, for POST /jobs. resume_parts: `loadcap run -q`, and the command. The coordinator puts them together with
        the options that the job has by then (relaunch_cmd). resume_cmd: for an older one, with the options of now."""
        try:
            "".join(cmd).encode("utf-8")
        except UnicodeEncodeError:      # (a file name that isn't UTF-8 can't be stored: Resume would run something else)
            return {}
        try:
            me = os.path.abspath(sys.argv[0])
        except OSError:          # (a relative path when the current folder has been deleted)
            me = ""
        me = [me] if os.path.basename(me) == "loadcap" and os.access(me, os.X_OK) else [sys.executable, "-m", "loadcap"]
        run, options = me + ["run", "-q"], ["--max-ram", "%g" % self.gb] if self.gb else []
        return {"resume_cmd": system.command_line(run + options + ["--"] + cmd if options else cmd),
                "resume_parts": [system.command_line(run), system.command_line(cmd)]}

    def popen(self, cmd, env=None, own_group=True, first=None):
        """system.start, with the limit in force from the start of the command. first: called in the new process (run_guard.naming)."""
        n = nice()
        if n and system.WINDOWS:
            system.low_priority()
        elif n:
            first = at_low_priority(n, first)
        try:
            self.child = self._popen(cmd, env, own_group, first)
        except OSError as e:
            script = e.errno == errno.ENOEXEC and not system.WINDOWS and for_sh(cmd)
            if not script:
                raise
            if self.how:
                self.how.over(None)
            self.child = self._popen(script, env, own_group, first)
        if self.time:
            self.time.begin(self.child)
        return self.child

    def _popen(self, cmd, env, own_group, first=None):
        limit, kernel, fds = int(self.gb * GB) if self.gb else None, sys.platform.startswith("linux"), system.inherited()
        if kernel and (limit or self.cpu and self.cpu.by_kernel()):
            self.how, child = gated(cmd, limit, dict(env=env, start_new_session=own_group, pass_fds=fds, stdin=system.keyboard(own_group),
                                                      preexec_fn=first), self._watch, self.cpu)
            return child
        if self.cpu:
            self.cpu.check()
        # (not inside another job: what holds that one holds this command too, and nobody would lift a second limit)
        cores = {"max_cpu": self.cpu.cores} if system.WINDOWS and self.cpu and own_group else {}
        if system.WINDOWS and limit:
            try:
                child = system.start(cmd, env, own_group, limit, **cores)
                self.how = child.memory
                return child
            except system.NoLimit as e:
                self._cannot(CannotLimit(str(e)))
        elif limit:
            self.how = self._watch(limit)
        more = {k: v for k, v in (("fds", fds), ("first", first)) if v}
        child = system.start(cmd, env, own_group, **(more or cores))
        if limit and self.how:
            self.how.begin(child.pid)
        return child

    def _watch(self, limit):
        try:
            return Watch(limit)
        except CannotLimit as e:
            return self._cannot(e)

    def _cannot(self, e):
        if self.asked:
            raise e
        self.failed = "windows" if system.WINDOWS else "start"
        _say(self.failed, e)

    @property
    def trouble(self):
        """Why nobody holds the limit at this moment (a key of TROUBLE), or None."""
        return None if not self.gb else self.how.lost if isinstance(self.how, Watch) else self.failed

    def another(self):
        """A new watcher for a limit that nobody holds, or None: it doesn't start either."""
        try:
            return None if system.WINDOWS else Watch(self._bytes(), quiet=True)
        except CannotLimit:
            return None

    def take(self, watch):
        """Let it watch the command, which must still run: its pid is somebody else's later."""
        if self.child.returncode is not None:
            watch.over(None)
            return
        watch.change(self._bytes())             # (it may have been changed while this one was starting)
        watch.begin(self.child.pid)
        self.how, self.failed = watch, None

    def _bytes(self):
        return int(self.gb * GB) if self.gb else NO_LIMIT

    def change(self, gb):
        """The user has changed the limit while the command runs (run_limits.Follow). Where the kernel holds it, the
        coordinator has told the kernel already."""
        if gb == self.gb:
            return
        self.gb, self.source = gb, "set while it ran"
        if isinstance(self.how, Watch) and not self.how.lost:
            self.how.change(self._bytes())
        elif gb and (self.how is None or isinstance(self.how, Watch)):
            try:
                self.take(Watch(self._bytes()))
            except CannotLimit as e:
                self.how, self.failed = None, "start"
                _say("start", e)

    def ended(self, rc):
        """The command has ended with rc. -> the exit code of `loadcap run`."""
        self.rc = rc
        if self.follow:
            self.follow.end()
        over = self.how.over(rc) if self.how else None
        late = self.time is not None and self.time.ended(self.name)
        if over is None or not self.gb:
            return self.time.EXIT if late else system.exit_code(rc)
        self.over = True
        # (on Windows the refusal often comes in the middle of a line that a compiler writes)
        print(("\n" if system.WINDOWS else "") + self.words(over), file=sys.stderr, flush=True)
        return EXIT

    def report(self):
        """For the coordinator, with the end of the job: why it was ended or could not even be started, if so."""
        if self.not_started:
            return {"end_reason": "not_started", "reason": self.not_started}
        return {"memory_limit_gb": self.gb, "reason": "ended at its memory limit of %s (%s)" % (
            run_wait.memory(self.gb), KEY + " in config.json" if self.source == KEY else self.source)} if self.over else \
            self.time.report() if self.time else {}

    def words(self, over):
        used = "used %.3g GB, more than" % (over["used"] / GB) if over.get("used") else \
            "asked for more than" if over.get("asked") else "reached"
        source = "%s in %s" % (KEY, config_path()) if self.source == KEY else self.source
        out = ["loadcap run: memory limit: '%s' %s the %s it may use (%s), so it was ended with all its processes "
               "(exit code %d)" % (run_wait.plain(self.name), used, run_wait.memory(self.gb), source, EXIT)]
        top = ["%s %s (pid %d)" % (run_wait.plain(n), run_wait.memory(float("%.2g" % (b / GB))), p)
               for n, p, b in over.get("top", ()) if b * 50 > over.get("used", self.gb * GB) and b >= 10 << 20]
        if top:
            out.append("  most of it: " + ", ".join(top))
        if over.get("left"):
            out.append("  still there: pid %s" % ", ".join("%d" % p for p in over["left"]))
        try:
            locked = past_lock("--max-ram", self.gb + 0.01, KEY, "GB", self.ram)
        except (OSError, ValueError):       # (config.json has been broken meanwhile)
            locked = None
        out.append("  Run again unchanged, it will probably end the same way. Find what needs the memory (a runaway test, too many "
                   "workers),\n  or %s if the command really needs it." % ("ask the user to allow more in %s" % config_path() if locked
                                                                          else "allow more with --max-ram"))
        return "\n".join(out)


# ---------------------------------------------------------------------------------------------------- watching
class Watch(object):
    """The watcher (job_memory.py), a process in a session of its own: Ctrl-C, Ctrl-Z and whatever ends `loadcap run`
    do not reach it."""

    def __init__(self, limit, quiet=False):
        self.limit, self.pid, self.found, self.done, self.reader = limit, None, None, False, None
        self.lost, self.quiet = None, quiet     # lost: why nobody watches any more (a key of TROUBLE). quiet: that was said already
        self._start()

    def _start(self):
        # (stable_path: `brew upgrade` removes the folder of the version that waits in the queue here)
        script = service.stable_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "job_memory.py"))
        pid_file = service.pid_file()
        try:
            self.proc = subprocess.Popen([service.stable_path(sys.executable), "-I", "-S", script, str(self.limit), pid_file],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/",
                                         start_new_session=True)
        except OSError as e:
            raise CannotLimit("the watcher could not be started: %s" % (e.strerror or e))
        there = select.select([self.proc.stdout], [], [], START_S)[0]
        if not there or self.proc.stdout.readline() != b"ready\n":
            self.proc.kill()
            why = self.proc.communicate()[1].decode("utf-8", "replace").strip().split("\n")[-1]
            raise CannotLimit("the watcher could not be started: %s" % (why or "no answer"))
        self.proc.stderr.close()

    def _tell(self, word):
        pipe = self.proc.stdin
        try:
            pipe.write(word)
            pipe.flush()
        except (OSError, ValueError):       # it has ended. (Closed at once: Python would try again at its end, and print a traceback)
            try:
                pipe.close()
            except OSError:
                pass

    def change(self, limit):
        self.limit = limit              # (also for the next one, if this one is killed)
        self._tell(b"m%d\n" % limit)

    def begin(self, pid):
        self.pid = pid
        self._tell(b"%d\n" % pid)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        """What the watcher has to say; and another watcher if somebody has killed it."""
        starts = 0
        while True:
            line = self.proc.stdout.readline()
            rc = self.proc.wait()
            if line:
                self.found = json.loads(line.decode())
            if line or rc == 0 or self.done:
                return
            starts += 1
            why, detail = "killed", "%d times" % starts
            if starts <= 3:
                try:
                    self._start()
                    why = None
                except CannotLimit as e:
                    why, detail = "start", e
            if why:
                self.lost = why
                if not self.quiet:
                    _say(why, detail)
                return
            self._tell(b"%d\n" % self.pid)

    def over(self, _rc):
        self.done = True
        if self.reader is None:         # the command was never let go, so there is nothing to watch
            self.proc.communicate()
            return None
        self._tell(b"x")
        self.reader.join(15.0)
        return self.found


# --------------------------------------------------------------------------------------------------- the kernel
# Runs in place of the command, as the same process, until it is told to go: by then its limit is in force. It keeps what
# Popen gave it (terminal, environment, folder, signals), and says why the command could not be started, as Popen does.
# (Python sets LC_CTYPE where no language is set, also in the gate: run_cmd._own_locale)
GATE = """import os, signal, sys
go, say = int(sys.argv[1]), int(sys.argv[2])
if sys.argv[3] == "no": os.environ.pop("LC_CTYPE", None)
os.set_inheritable(go, False); os.set_inheritable(say, False)
for s in (signal.SIGPIPE, signal.SIGXFSZ): signal.signal(s, signal.SIG_DFL)
if signal.getsignal(signal.SIGINT) is signal.default_int_handler: signal.signal(signal.SIGINT, signal.SIG_DFL)
if os.read(go, 1) != b"g": os._exit(125)
try: os.execvp(sys.argv[4], sys.argv[4:])
except OSError as e: os.write(say, b"%d" % e.errno)
os._exit(127)
"""


def gated(cmd, limit, how, watch, cpu=None):
    """limit: bytes or None. cpu: run_limits.Cpu.
    -> (what holds the limits: a Scope, or what watch(limit) gives, or None; the command's process)"""
    go, go_w = os.pipe()
    said, say = os.pipe()
    child = held = None
    try:
        lang = "yes" if "LC_CTYPE" in (how.get("env") or os.environ) else "no"
        child = subprocess.Popen([service.stable_path(sys.executable), "-I", "-S", "-c", GATE, str(go), str(say), lang] + list(cmd),
                                 **dict(how, pass_fds=(go, say) + tuple(how.get("pass_fds", ()))))
        os.close(say)
        say = None
        held = Scope.around(child.pid, limit, cpu.cores if cpu else None) or (watch(limit) if limit else None)
        if cpu:
            cpu.check(getattr(held, "cpu", False))
        if isinstance(held, Watch):
            held.begin(child.pid)
        os.write(go_w, b"g")
        no = os.read(said, 16)
        if no:
            child.wait()
            raise OSError(int(no), os.strerror(int(no)))
        return held, child
    except BaseException:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
        if held is not None:
            held.over(0)
        raise
    finally:
        for fd in (go, go_w, said, say):
            if fd is not None:
                os.close(fd)


class Scope(object):
    """A transient scope of the systemd user session with two cgroups: `job`, with the limits, and `keep`, with a process
    that does nothing. While that one is there systemd keeps the scope, and we can read what happened in `job`."""

    def __init__(self, job, keeper, cpu=False):
        self.job, self.keeper, self.cpu = job, keeper, cpu      # cpu: the kernel holds the CPU limit too

    @classmethod
    def around(cls, pid, limit, cores=None):
        """Put this process in one. None: not possible here, or it would hold nothing."""
        # A scope is no part of the cgroup of the process that asks for it. So inside another job with a limit, this one
        # would leave that limit behind; and the same with a limit that the user has put around `loadcap run`.
        mine = job_cgroup.cgroup_of(os.getpid())
        if not os.path.exists(job_cgroup.ROOT + "/cgroup.controllers") or "/" + job_cgroup.PREFIX in mine or job_cgroup.limited(mine):
            return None
        env = dict(os.environ)
        if not env.get("XDG_RUNTIME_DIR"):          # (cron, some agents)
            env["XDG_RUNTIME_DIR"] = "/run/user/%d" % os.getuid()
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and not os.path.exists(os.path.join(env["XDG_RUNTIME_DIR"], "bus")):
            return None
        keeper = None
        try:
            keeper = subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True, cwd="/")
            unit = "%s%d-%d.scope" % (job_cgroup.PREFIX, pid, time.time())
            subprocess.run(["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                            "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))", unit, "fail", "5",
                            "Description", "s", "loadcap run%s%s" % (" --max-ram %g" % (limit / GB) if limit else "",
                                                                             " --max-cpu %g" % cores if cores else ""),
                            "PIDs", "au", "2", str(pid), str(keeper.pid), "Delegate", "b", "true",
                            "TasksMax", "t", str(2 ** 64 - 1),          # (a scope would bring a limit of its own)
                            "CollectMode", "s", "inactive-or-failed", "0"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=True)
            until = time.monotonic() + 3
            while not all(job_cgroup.cgroup_of(p).endswith("/" + unit) for p in (pid, keeper.pid)):      # (systemd does it a moment later)
                if time.monotonic() > until:
                    raise OSError(errno.ETIMEDOUT, "not in the scope")
                time.sleep(0.002)
            top = job_cgroup.ROOT + job_cgroup.cgroup_of(pid)
            job, keep = os.path.join(top, "job"), os.path.join(top, "keep")
            os.mkdir(job)
            os.mkdir(keep)
            job_cgroup.write(keep, "cgroup.procs", str(keeper.pid))
            job_cgroup.write(job, "cgroup.procs", str(pid))
            ram = job_cgroup.can_ram(job)               # (without a limit too: one can be set while the command runs)
            if limit:
                job_cgroup.set_ram(job, limit)
            cpu = bool(cores) and job_cgroup.set_cpu(job, cores)
            if not ram and not cpu:
                raise OSError(errno.ENOTSUP, "nothing to hold here")
            return cls(job, keeper, cpu)
        except (OSError, ValueError, subprocess.SubprocessError):       # (what is half done has no limit, and does no harm)
            if keeper is not None:
                keeper.communicate()
            return None

    def over(self, rc):
        try:
            events = dict(line.split() for line in job_cgroup.read(self.job, "memory.events").splitlines())
        except (OSError, ValueError):
            events = {}
        self.keeper.communicate()
        return {} if rc == -signal.SIGKILL and int(events.get("oom_kill", 0)) else None
