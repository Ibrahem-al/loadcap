"""`loadcap run --max-ram G`: the command and everything it starts are ended when they use more than G GB.

On Linux with a systemd user session the kernel holds the limit (Scope). Everywhere else a small process beside the job
measures it and ends it (Watch, job_memory.py). Neither needs the coordinator. docs/architecture.md has the reasons.
"""
import errno
import json
import math
import os
import select
import signal
import subprocess
import sys
import threading
import time

from . import run_wait, service, system

EXIT = 122                      # `loadcap run`'s exit code when it ended the command for its memory (docs/agent-integration.md)
CANNOT = "--max-ram cannot be held here"
KEY = "job_max_ram_gb"          # in config.json: the limit of every run that does not say --max-ram
CONFIG_KEYS = (KEY, "allow_relaunch", "sandbox_queue")
GB = 1024 ** 3
START_S = 20.0                  # for the watcher to say that it can measure (a cold Python on a busy machine)


class CannotLimit(Exception):
    """str() says why. The command has not been started."""


def config_path():
    return os.path.join(service.home(), "config.json")


def default():
    """The limit in config.json in GB, or None. Read here and not asked of the coordinator, which may be down."""
    path = config_path()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, ValueError):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        if '"%s"' % KEY in text:
            raise ValueError('%s: not valid JSON (line %d, column %d: %s); "%s" was not read' % (
                path, e.lineno, e.colno, e.msg, KEY))
        return None
    if not isinstance(data, dict):
        data = {KEY: "?"} if '"%s"' % KEY in text else {}       # (such as a list around it: said below, and not ignored)
    for name in sorted(k for k in data if k not in CONFIG_KEYS):
        print('loadcap: %s: unknown setting "%s" (known: %s)' % (path, name, ", ".join(CONFIG_KEYS)), file=sys.stderr)
    gb = data.get(KEY)
    if gb is None or gb is False or gb == 0:
        return None
    if isinstance(gb, bool) or not isinstance(gb, (int, float)) or not 0 < gb < math.inf:
        raise ValueError('%s: "%s" must be a number of GB, or 0 for no limit' % (path, KEY))
    return float(gb)


class Limit(object):
    """What one run does about --max-ram. flag, ram: --max-ram and --ram, None when not given."""

    def __init__(self, flag, ram, cmd):
        self.asked, self.name, self.how = flag is not None, os.path.basename(cmd[0]), None
        if flag is None:
            self.gb = default()
            if self.gb and ram:         # the user or their agent knows this one is big: the default is for runaways
                self.gb = max(self.gb, ram)
        else:
            self.gb = flag or None
        self.over = False
        self.not_started = None         # why the command could not even be started

    def nested(self):
        """Inside another `loadcap run`, which has the default limit already."""
        if not self.asked:
            self.gb = None

    def again(self, cmd):
        """The command that Resume runs (jobs.resume_cmd): with the same limit."""
        if not self.gb:
            return cmd
        me = os.path.abspath(sys.argv[0])
        me = [me] if os.path.basename(me) == "loadcap" and os.access(me, os.X_OK) else [sys.executable, "-m", "loadcap"]
        return me + ["run", "-q", "--max-ram", "%g" % self.gb, "--"] + cmd

    def popen(self, cmd, env=None, own_group=True):
        """system.start, with the limit in force from the start of the command."""
        if self.gb and system.refuse("max_ram"):
            self._cannot(CannotLimit(system.refuse("max_ram")))
        elif self.gb:
            return self._limited(cmd, env=env, start_new_session=own_group)
        return system.start(cmd, env, own_group)

    def _limited(self, cmd, **how):
        limit = int(self.gb * GB)
        if sys.platform.startswith("linux"):
            self.how, child = gated(cmd, limit, how, self._watch)
            return child
        self.how = self._watch(limit)
        child = subprocess.Popen(cmd, **how)
        if self.how:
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
        print("loadcap run: no memory limit for this run: %s" % e, file=sys.stderr, flush=True)

    def ended(self, rc):
        """The command has ended with rc. -> the exit code of `loadcap run`."""
        over = self.how.over(rc) if self.how else None
        if over is None:
            return system.exit_code(rc)
        self.over = True
        print(self.words(over), file=sys.stderr, flush=True)
        return EXIT

    def report(self):
        """For the coordinator, with the end of the job: why it was ended or could not even be started, if so."""
        if self.not_started:
            return {"end_reason": "not_started", "reason": self.not_started}
        return {"memory_limit_gb": self.gb, "reason": "ended at its memory limit of %g GB (%s)" % (
            self.gb, "--max-ram" if self.asked else KEY)} if self.over else {}

    def words(self, over):
        flag = "--max-ram" if self.asked else "%s in %s" % (KEY, config_path())
        used = "used %.3g GB, more than" % (over["used"] / GB) if over.get("used") else "reached"
        out = ["loadcap run: memory limit: '%s' %s the %g GB it may use (%s), so it was ended with all its processes "
               "(exit code %d)" % (run_wait.plain(self.name), used, self.gb, flag, EXIT)]
        if over.get("top"):
            out.append("  most of it: " + ", ".join("%s %.2g GB (pid %d)" % (run_wait.plain(n), b / GB, p)
                                                   for n, p, b in over["top"] if b * 50 > over["used"]))
        if over.get("left"):
            out.append("  still there: pid %s" % ", ".join("%d" % p for p in over["left"]))
        out.append("  Run again unchanged, it will probably end the same way. Find what needs the memory (a runaway test, too many "
                   "workers),\n  or allow more with --max-ram if the command really needs it.")
        return "\n".join(out)


# ---------------------------------------------------------------------------------------------------- watching
class Watch(object):
    """The watcher (job_memory.py), a process in a session of its own: Ctrl-C, Ctrl-Z and whatever ends `loadcap run`
    do not reach it."""

    def __init__(self, limit):
        self.limit, self.pid, self.found, self.done, self.reader = limit, None, None, False, None
        self._start()

    def _start(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "job_memory.py")
        pid_file = service.pid_file()
        try:
            self.proc = subprocess.Popen([sys.executable, "-I", "-S", script, str(self.limit), pid_file], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/", start_new_session=True)
        except OSError as e:
            raise CannotLimit("the watcher could not be started: %s" % (e.strerror or e))
        there = select.select([self.proc.stdout], [], [], START_S)[0]
        if not there or self.proc.stdout.readline() != b"ready\n":
            self.proc.kill()
            why = self.proc.communicate()[1].decode("utf-8", "replace").strip().split("\n")[-1]
            raise CannotLimit("the watcher could not be started: %s" % (why or "no answer"))
        self.proc.stderr.close()

    def _tell(self, word):
        try:
            self.proc.stdin.write(word)
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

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
            try:
                if starts > 3:
                    raise CannotLimit("its watcher was killed again and again")
                self._start()
            except CannotLimit as e:
                print("loadcap run: the memory limit no longer holds: %s" % e, file=sys.stderr, flush=True)
                return
            self._tell(b"%d\n" % self.pid)

    def over(self, _rc):
        self.done = True
        self._tell(b"x")
        self.reader.join(15.0)
        return self.found


# --------------------------------------------------------------------------------------------------- the kernel
# Runs in place of the command, as the same process, until it is told to go: by then its limit is in force. It keeps what
# Popen gave it (terminal, environment, folder, signals), and says why the command could not be started, as Popen does.
GATE = """import os, signal, sys
go, say = int(sys.argv[1]), int(sys.argv[2])
os.set_inheritable(go, False); os.set_inheritable(say, False)
for s in (signal.SIGPIPE, signal.SIGXFSZ): signal.signal(s, signal.SIG_DFL)
if signal.getsignal(signal.SIGINT) is signal.default_int_handler: signal.signal(signal.SIGINT, signal.SIG_DFL)
if os.read(go, 1) != b"g": os._exit(125)
try: os.execvp(sys.argv[3], sys.argv[3:])
except OSError as e: os.write(say, b"%d" % e.errno)
os._exit(127)
"""


def gated(cmd, limit, how, watch):
    """-> (what holds the limit: a Scope, or what watch(limit) gives; the command's process)"""
    go, go_w = os.pipe()
    said, say = os.pipe()
    child = held = None
    try:
        child = subprocess.Popen([sys.executable, "-I", "-S", "-c", GATE, str(go), str(say)] + list(cmd),
                                 pass_fds=(go, say), **how)
        os.close(say)
        say = None
        held = Scope.around(child.pid, limit) or watch(limit)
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


def _cgroup(pid):
    """The process's cgroup (v2), or ""."""
    try:
        with open("/proc/%d/cgroup" % pid) as f:
            return next((line[3:].rstrip("\n") for line in f if line.startswith("0::")), "")
    except OSError:
        return ""


def _write(folder, name, text):
    with open(os.path.join(folder, name), "w") as f:
        f.write(text)


def _read(folder, name):
    with open(os.path.join(folder, name)) as f:
        return f.read()


class Scope(object):
    """A transient scope of the systemd user session with two cgroups: `job`, with the limit, and `keep`, with a process
    that does nothing. While that one is there systemd keeps the scope, and we can read what happened in `job`."""
    PREFIX = "loadcap-run-"

    def __init__(self, job, keeper):
        self.job, self.keeper = job, keeper

    @classmethod
    def around(cls, pid, limit):
        """Put this process in one. None: not possible here."""
        # A scope is no part of the cgroup of the process that asks for it. So inside another job with a limit, this one
        # would leave that limit behind.
        if not os.path.exists("/sys/fs/cgroup/cgroup.controllers") or "/" + cls.PREFIX in _cgroup(os.getpid()):
            return None
        env = dict(os.environ)
        if not env.get("XDG_RUNTIME_DIR"):          # (cron, some agents)
            env["XDG_RUNTIME_DIR"] = "/run/user/%d" % os.getuid()
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and not os.path.exists(os.path.join(env["XDG_RUNTIME_DIR"], "bus")):
            return None
        keeper = None
        try:
            keeper = subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True, cwd="/")
            unit = "%s%d-%d.scope" % (cls.PREFIX, pid, time.time())
            subprocess.run(["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                            "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))", unit, "fail", "5",
                            "Description", "s", "loadcap run --max-ram %g" % (limit / GB),
                            "PIDs", "au", "2", str(pid), str(keeper.pid), "Delegate", "b", "true",
                            "TasksMax", "t", str(2 ** 64 - 1),          # (a scope would bring a limit of its own)
                            "CollectMode", "s", "inactive-or-failed", "0"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=True)
            until = time.monotonic() + 3
            while not all(_cgroup(p).endswith("/" + unit) for p in (pid, keeper.pid)):      # (systemd does it a moment later)
                if time.monotonic() > until:
                    raise OSError(errno.ETIMEDOUT, "not in the scope")
                time.sleep(0.002)
            top = "/sys/fs/cgroup" + _cgroup(pid)
            job, keep = os.path.join(top, "job"), os.path.join(top, "keep")
            os.mkdir(job)
            os.mkdir(keep)
            _write(keep, "cgroup.procs", str(keeper.pid))
            _write(job, "cgroup.procs", str(pid))
            _write(top, "cgroup.subtree_control", "+memory")
            _write(job, "memory.max", str(limit))
            _write(job, "memory.swap.max", "0")
            _write(job, "memory.oom.group", "1")        # all of it or nothing
            if not 0 < int(_read(job, "memory.max")) <= limit or int(_read(job, "memory.oom.group")) != 1 or \
                    int(_read(job, "memory.swap.max")) != 0:
                raise OSError(errno.EIO, "the limit was not taken")
            return cls(job, keeper)
        except (OSError, ValueError, subprocess.SubprocessError):       # (what is half done has no limit, and does no harm)
            if keeper is not None:
                keeper.communicate()
            return None

    def over(self, rc):
        try:
            events = dict(line.split() for line in _read(self.job, "memory.events").splitlines())
        except (OSError, ValueError):
            events = {}
        self.keeper.communicate()
        return {} if rc == -signal.SIGKILL and int(events.get("oom_kill", 0)) else None
