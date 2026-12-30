"""loadcap on Windows (experimental): the functions of system.py, built on Job Objects. Imported on Windows only.

A command that `loadcap run` starts gets a Job Object of its own, named after the pid of its first process ("leader").
Every process it starts is in that job too; none can leave it. That is what a process group is on macOS and Linux, so
the coordinator keeps calling it a group, and the leader's pid is the group's id.

- Only `loadcap run` keeps the job open. When it goes, however it goes, Windows ends every process in the job
  (KILL_ON_JOB_CLOSE): agents end a command with TerminateProcess, which leaves no chance to pass anything on.
- Windows does not give a pid to another process while a handle to the old one is open, and `loadcap run` holds one for
  as long as it holds the job. So the name of a job that can be opened never means another command.
- The coordinator opens a job by its name for each call and closes it again: it never keeps one alive.
- Pausing suspends every process in the job (NtSuspendProcess, which debuggers and Process Explorer use too). Windows
  counts how often a thread was suspended, so each process is resumed exactly as often as it was suspended: once.
"""
import ctypes
import errno
import os
import re
import signal
import subprocess
import sys
import time
from ctypes import wintypes as w

try:
    import psutil
except ImportError:         # the MCP bundle has no dependencies: it asks the coordinator, and touches no process
    psutil = None

UNSUPPORTED = {
    "fan": "the fan limit needs fan readings, which loadcap does not have on Windows",
    "awake": "`loadcap awake` is not supported on Windows yet",
    "relaunch": "loadcap cannot start a command again by itself on Windows yet: start it again yourself, or let its agent do it",
    "hooks": "the agents' hook is not supported on Windows yet; the rules work: leave out --hooks",
    "leftovers": "`loadcap leftovers` is not supported on Windows yet",
    "max_ram": "a memory limit for one job is not supported on Windows yet",
    "strict": "guard_mode strict does not work on Windows: its page file is always in use, so nothing would ever start",
    "save": "Windows has no signal that asks a program to save and stop",
}
SIGHUP = signal.SIGBREAK                    # (Ctrl-Break; closing the window ends this process, and the job with it)
SIGKILL, SIGSTOP, SIGCONT = "SIGKILL", "SIGSTOP", "SIGCONT"      # names for killpg() only
END_SIGNALS = (signal.SIGINT, signal.SIGBREAK, signal.SIGTERM)
NO_ACCESS = "Windows does not let the coordinator reach it: it was started as administrator"
STOPS_AT_ONCE = True
SWAP_GROWS_WHEN_SHORT = False               # the page file is in use all the time, and grows with plenty of RAM free
SHELL_HINT = 'cmd /c "..."'
TEST_JOBS = (("ping", "-n", "3", "127.0.0.1"), ("cmd", "/c", "echo", "the", "second", "job", "runs"))
STOPPED_CODE = 143                          # the exit code of a stopped command, as on macOS and Linux

_k = ctypes.WinDLL("kernel32", use_last_error=True)


def _api(name, result, *args):
    f = getattr(_k, name)
    f.restype, f.argtypes = result, args
    return f


_CreateJob = _api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
_OpenJob = _api("OpenJobObjectW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_AssignProcess = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
_TerminateJob = _api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
_SetJob = _api("SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
_QueryJob = _api("QueryInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPDWORD)
_OpenProcess = _api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_OpenThread = _api("OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_SuspendThread = _api("SuspendThread", w.DWORD, w.HANDLE)
_ResumeThread = _api("ResumeThread", w.DWORD, w.HANDLE)
_CloseHandle = _api("CloseHandle", w.BOOL, w.HANDLE)
_LowMemory = _api("CreateMemoryResourceNotification", w.HANDLE, ctypes.c_int)
_QueryLowMemory = _api("QueryMemoryResourceNotification", w.BOOL, w.HANDLE, ctypes.POINTER(w.BOOL))

_nt = ctypes.WinDLL("ntdll")
for _f in (_nt.NtSuspendProcess, _nt.NtResumeProcess):
    _f.restype, _f.argtypes = ctypes.c_long, [w.HANDLE]

_NOT_FOUND, _DENIED, _NO_SUCH_ID, _EXISTS, _MORE_DATA = 2, 5, 87, 183, 234
_FAILED = 0xFFFFFFFF                        # what SuspendThread and ResumeThread return then
_JOB_SET, _JOB_QUERY, _JOB_TERMINATE = 2, 4, 8
_ACCOUNTING, _PID_LIST, _EXTENDED_LIMITS, _CPU_RATE = 1, 3, 9, 15       # JOBOBJECTINFOCLASS
_RATE_ENABLE, _RATE_HARD_CAP = 1, 4
_KILL_ON_JOB_CLOSE = 0x2000
_SUSPEND_RESUME, _THREAD_SUSPEND_RESUME = 0x800, 0x2
_CREATE_SUSPENDED, _CREATE_BREAKAWAY = 0x4, 0x01000000


class _Accounting(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int64) for n in ("user", "kernel", "period_user", "period_kernel")] + \
               [(n, w.DWORD) for n in ("page_faults", "processes", "active", "terminated")]


class _CpuRate(ctypes.Structure):
    _fields_ = [("flags", w.DWORD), ("rate", w.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", w.DWORD),
                ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("active_limit", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)] + \
               [(n, ctypes.c_uint64) for n in ("io1", "io2", "io3", "io4", "io5", "io6")] + \
               [(n, ctypes.c_size_t) for n in ("process_memory", "job_memory", "peak_process", "peak_job")]


def _fail():
    raise ctypes.WinError(ctypes.get_last_error())


# --------------------------------------------------------------------------------------- the coordinator's side
def _name(pgid):
    # Global: a coordinator started at login and a command started over SSH are in different sessions
    return "Global\\loadcap-%d" % int(pgid)


class _Job(object):
    """with _Job(pgid, access) as h: the open job, or None when there is none. OSError: it may not be opened."""

    def __init__(self, pgid, access):
        self.h = _OpenJob(access, False, _name(pgid))
        if not self.h and ctypes.get_last_error() != _NOT_FOUND:
            _fail()

    def __enter__(self):
        return self.h

    def __exit__(self, *_exc):
        if self.h:
            _CloseHandle(self.h)


def _pids(job):
    room = 64
    while True:
        class PidList(ctypes.Structure):
            _fields_ = [("assigned", w.DWORD), ("listed", w.DWORD), ("pids", ctypes.c_size_t * room)]
        got = PidList()
        if _QueryJob(job, _PID_LIST, ctypes.byref(got), ctypes.sizeof(got), None):
            return [int(p) for p in got.pids[:got.listed]]
        if ctypes.get_last_error() != _MORE_DATA:
            _fail()
        room = max(room * 2, got.assigned + 16)


def cpu_seconds(pgid):
    """CPU time of the group since it started, with the processes that have exited, or None."""
    used = _Accounting()
    try:
        with _Job(pgid, _JOB_QUERY) as job:
            if job and _QueryJob(job, _ACCOUNTING, ctypes.byref(used), ctypes.sizeof(used), None):
                return (used.user + used.kernel) / 1e7
    except OSError:
        pass
    return None


def machine_cpu_seconds():
    """CPU time that everything on this machine has used since it started."""
    t = psutil.cpu_times()
    return t.user + t.system            # (interrupts are part of system here)


def limit_cpu(pgid, percent):
    """Let the group use at most this share of the whole machine's CPU time (None: no limit). Windows itself holds it
    back, also what it starts later. A group that has gone needs no limit."""
    rate = _CpuRate()
    if percent is not None:
        rate = _CpuRate(_RATE_ENABLE | _RATE_HARD_CAP, min(10000, max(1, int(percent * 100))))
    with _Job(pgid, _JOB_SET) as job:
        if job and not _SetJob(job, _CPU_RATE, ctypes.byref(rate), ctypes.sizeof(rate)):
            _fail()


_asked = set()              # the groups this process has looked at, for getpgid()


def group_members(pgid):
    """Pids of the processes in the group that still run ([]: there is no such group any more), or None when it may
    not be looked at (it was started as administrator, and this process was not)."""
    try:
        with _Job(pgid, _JOB_QUERY) as job:
            if job is None:
                _asked.discard(pgid)
                return []
            _asked.add(pgid)
            return _pids(job)
    except OSError:
        return None


def getpgid(pid):
    """The group a process is in, of those this process knows: its own (it is the leader) or one it has looked at.
    0: none of them."""
    pid = int(pid)
    if group_members(pid) is None:
        return pid
    return next((g for g in [pid] + sorted(_asked) if pid in (group_members(g) or ())), 0)


def getpgrp():
    return 0                # (`loadcap run` and the coordinator are in no group of ours)


def own_group(candidate=None):
    """`candidate` if this process is in that group, else 0."""
    return candidate if candidate and os.getpid() in (group_members(candidate) or ()) else 0


def killpg(pgid, sig):
    """SIGTERM, SIGKILL: end every process of the group, at once. SIGSTOP: suspend them all. SIGCONT: resume what this
    process has suspended."""
    if sig in (SIGSTOP, SIGCONT):
        return _suspend(pgid) if sig == SIGSTOP else _resume(pgid)
    if sig not in (signal.SIGTERM, SIGKILL):
        raise OSError("Windows has no such signal")
    with _Job(pgid, _JOB_TERMINATE) as job:
        if job is None:
            raise ProcessLookupError("no such group")
        if not _TerminateJob(job, STOPPED_CODE):
            _fail()


_held = {}                  # {pgid: {pid: handle}}: suspended by this process. (An open handle keeps the pid from being reused.)
_owed = {}                  # {pid: {thread id: handle}}: threads of those that have one suspension too many
_SETTLE_S, _SUSPEND_S, _RESUME_S = 1.0, 5.0, 0.2


def _suspend(pgid):
    """Suspend every process of the group, all or none. One that is being started at this moment turns up a little later:
    so it looks again until all have come to a halt and nothing new has appeared since. OSError: it is not suspended."""
    held, t0 = _held.setdefault(pgid, {}), time.monotonic()
    try:
        while True:
            took = time.monotonic() - t0
            running = [p for p in held if psutil.pid_exists(p) and not group_stopped([p])]
            sure = all([_suspend_late_threads(pid) for pid in running])
            # (a thread that is in a driver halts as soon as it leaves it: then its suspension has to do as proof)
            halted = bool(held) and (not running or (took > _SETTLE_S and sure))
            members = group_members(pgid)
            if not members:
                raise ProcessLookupError("no such group") if members == [] else PermissionError("the group may not be opened")
            new = [p for p in members if p not in held]
            if halted and not new:
                return
            if took > _SUSPEND_S:
                raise OSError("the group keeps starting processes" if new else "a process of the group does not stop")
            for pid in new:
                h = _OpenProcess(_SUSPEND_RESUME, False, pid)
                if h and _nt.NtSuspendProcess(h) >= 0:
                    held[pid] = h
                elif h:
                    _CloseHandle(h)             # (it is exiting)
                elif ctypes.get_last_error() == _DENIED:
                    _fail()
            time.sleep(0.01)
    except OSError:
        try:
            _resume(pgid)
        except OSError:
            pass                                # (still_held() says so, and the coordinator tries again)
        raise


def _suspend_late_threads(pid):
    """A thread that was being created while its process was suspended runs: suspend it too. All the others keep the one
    suspension they have, or are noted in _owed. -> had every thread been suspended before this look?"""
    try:
        threads = psutil.Process(pid).threads()
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:
        return False
    sure = True
    for t in threads:
        if t.id in _owed.get(pid, ()):
            continue
        h = _OpenThread(_THREAD_SUSPEND_RESUME, False, t.id)
        if not h:
            sure = sure and ctypes.get_last_error() == _NO_SUCH_ID      # (it has just ended)
            continue
        before = _SuspendThread(h)              # how often it was suspended already
        if 0 < before < _FAILED:
            if _ResumeThread(h) == _FAILED:
                _owed.setdefault(pid, {})[t.id] = h         # (_resume() tries again)
                continue
        else:
            sure = False
        _CloseHandle(h)
    return sure


def _give_back(pid):
    """Take the second suspension from the threads in _owed. -> none is left"""
    owed = _owed.get(pid, {})
    if owed:
        try:
            there = [t.id for t in psutil.Process(pid).threads()]
        except psutil.NoSuchProcess:
            there = []
        except psutil.Error:
            there = list(owed)
        for tid, h in list(owed.items()):
            if _ResumeThread(h) != _FAILED or tid not in there:
                _CloseHandle(owed.pop(tid))
    if not owed:
        _owed.pop(pid, None)
    return not owed


def _resume(pgid):
    """Resume what this process has suspended. OSError: some of it could not be; that stays in _held for the next try. A
    process with a thread in _owed stays suspended as a whole until that is settled: it must not run without the thread."""
    held, end = _held.get(pgid, {}), time.monotonic() + _RESUME_S
    while True:
        for pid, h in list(held.items()):
            if (_give_back(pid) and _nt.NtResumeProcess(h) >= 0) or not psutil.pid_exists(pid):
                for x in [held.pop(pid)] + list(_owed.pop(pid, {}).values()):
                    _CloseHandle(x)
        if not held:
            _held.pop(pgid, None)
            return
        if time.monotonic() > end:
            raise OSError("Windows did not resume process %s" % ", ".join(map(str, held)))
        time.sleep(0.02)


def still_held(pgid):
    """Has this process suspended something of the group that it could not resume?"""
    return bool(_held.get(pgid))


def group_stopped(pids):
    """Are these processes suspended, all of them that still run? (One of several says nothing: browsers and store apps
    suspend some of their own.)"""
    states = []
    for p in pids:
        try:
            states.append(psutil.Process(p).status() == psutil.STATUS_STOPPED)
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            return False
        if not states[-1]:
            return False
    return bool(states)


# If the coordinator goes while a job is paused (`loadcap shutdown` too: Windows has no signal that asks it to clean up),
# nobody would resume it. So a small process of its own waits at a pipe, as /bin/sh does on macOS and Linux (_watchdog_spawn
# in core/throttle.py): "s group <id>" before a group is suspended, "c group <id>" once it runs again, "x" to retire. A pipe
# that closes without that word means the coordinator is gone. The limits of the CPU cap are lifted then too.
def watchdog(stopped, limited):
    """Start it. stopped: [(kind, id)] suspended right now; limited: the groups with a CPU limit. -> its Popen"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # (with -c the first place Python looks is the current folder: a project's own ctypes.py would run instead of Python's)
    code = "import sys; sys.path[:] = [%r] + [p for p in sys.path if p]; from loadcap import windows; windows.watch(%r, %r, sys.stdin.buffer)" % (
        root, [int(pid) for kind, pid in stopped if kind == "group"], [int(pid) for pid in limited])
    return spawn_detached([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)


def watch(stopped, limited, pipe):
    stopped = set(stopped)
    for line in iter(pipe.readline, b""):
        op = line.split()
        if op == [b"x"]:
            return
        if len(op) == 3 and op[1] == b"group":
            (stopped.add if op[0] == b"s" else stopped.discard)(int(op[2]))
    for pgid in limited:
        try:
            limit_cpu(pgid, None)
        except OSError:
            pass
    for pgid in stopped:            # (maybe only half of it, or half resumed: what is not suspended stays as it is)
        for pid in group_members(pgid) or ():
            h = _OpenProcess(_SUSPEND_RESUME, False, pid)
            if h:
                for _ in range(20):
                    if _nt.NtResumeProcess(h) >= 0 or not psutil.pid_exists(pid):
                        break
                    time.sleep(0.05)
                _CloseHandle(h)


class _With(object):
    """A standard module with a few names added."""

    def __init__(self, module, **more):
        self.__dict__.update(more, _module=module)

    def __getattr__(self, name):
        return getattr(self._module, name)


# ------------------------------------------------------------------------------------------- `loadcap run`'s side
_BATCH = (".bat", ".cmd")
_PLAIN = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789#$*+-./:?@\\_")


def find_program(name, environ=None):
    """The file a shell would start for `name`, or None. CreateProcess knows only .exe: it finds neither npm.cmd nor
    gradlew.bat. A file in the current folder needs a path (.\\build), as in PowerShell."""
    env = os.environ if environ is None else environ
    exts = [e.lower() for e in (env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";")]
    exts = [e for e in exts if e in (".com", ".exe") + _BATCH] or [".exe"]
    names = [name] if os.path.splitext(name)[1].lower() in exts else [name + e for e in exts]
    if os.path.dirname(name) or os.path.splitdrive(name)[0]:
        folders = [""]
    else:
        folders = [f.strip('"') for f in (env.get("PATH") or "").split(os.pathsep) if f.strip('"')]
    return next((p for f in folders for p in (os.path.join(f, n) for n in names) if os.path.isfile(p)), None)


def _batch_word(arg, quote=False):
    """One argument for a batch file. cmd.exe reads the line before the batch file does, and a plain list2cmdline()
    would let it run what stands behind an & or a quote in the argument ("BatBadBut", CVE-2024-24576). The rules are
    those of Rust's standard library: quote whatever is not known to be harmless, double the quotes, and break up
    every % so that no %VARIABLE% is replaced."""
    if any(c in arg for c in "\0\r\n"):
        raise OSError("a batch file cannot be given an argument with a line break")
    quote = quote or not arg or arg.endswith("\\") or any(c not in _PLAIN if c < "\x80" else c < "\xa0" for c in arg)
    out, slashes = [], 0
    for c in arg:
        if c == "\\":
            slashes += 1
        else:
            if c == '"':
                out.append("\\" * slashes + '"')
            elif c == "%":
                out.append("%%cd:~,")
            slashes = 0
        out.append(c)
    return '"%s"' % ("".join(out) + "\\" * slashes) if quote else "".join(out)


def popen_args(cmd):
    """-> (args, executable) for subprocess.Popen."""
    found = find_program(cmd[0])
    if found is None and not (os.path.dirname(cmd[0]) or os.path.splitdrive(cmd[0])[0]):
        raise FileNotFoundError(errno.ENOENT, "command not found", cmd[0])      # (CreateProcess would look in the current folder)
    if found is None:
        return cmd, None                    # (CreateProcess has the last word, and says "not found")
    if os.path.splitext(found)[1].lower() not in _BATCH:
        return cmd, found
    line = " ".join([_batch_word(found, quote=True)] + [_batch_word(a) for a in cmd[1:]])
    shell = os.path.join(os.environ.get("SystemRoot") or "C:\\Windows", "System32", "cmd.exe")
    return '"%s" /e:ON /v:OFF /d /c "%s"' % (shell, line), shell


_cpu_s = 0.0
_PDB_SERVER = "_MSPDBSRV_ENDPOINT_"         # which mspdbsrv.exe the compiler talks to: the one of this name


def _own_helpers(environ):
    """The environment for a command whose compilers keep their background processes to themselves. Whatever a command leaves
    running ends with it, and Visual C++ and MSBuild leave processes that other builds of the same user go on using: without this,
    a build would fail (C1090, MSB4166) because another job has ended. What the user has set counts."""
    env = dict(environ)
    if env.get(_PDB_SERVER, "loadcap-").startswith("loadcap-"):         # (an outer `loadcap run` has set its own)
        env[_PDB_SERVER] = "loadcap-" + os.urandom(8).hex()
    env.setdefault("MSBUILDDISABLENODEREUSE", "1")
    # os.environ has every name in capitals. Windows doesn't mind, but bash does: $http_proxy would be empty
    import nt
    names = {n.upper(): n for n in nt.environ}
    return {names.get(n.upper(), n): v for n, v in env.items()}


def start(cmd, env=None, own_group=True):
    """Start a command in a new job. (own_group makes no difference: it always gets one, so that it ends with us.)
    If Windows does not allow the job, the command still runs, as it would without loadcap, and it says what is missing.
    OSError: it does not run, and nothing of it is left."""
    args, executable = popen_args(cmd)
    # suspended until it is in the job: what it started before that would stay outside
    proc = subprocess.Popen(args, executable=executable, env=_own_helpers(os.environ if env is None else env),
                            creationflags=_CREATE_SUSPENDED)
    proc.job, proc.job_named = None, False
    try:
        try:
            proc.job, proc.job_named = _new_job(proc)
        except OSError as e:
            print("loadcap run: Windows did not allow a job object for this command (%s). It runs, but loadcap cannot stop, "
                  "pause or limit it, and if `loadcap run` is killed it goes on" % (e.strerror or e), file=sys.stderr, flush=True)
        else:
            if not proc.job_named:
                print("loadcap run: another program has taken the name of this command's job object. It runs, but loadcap "
                      "cannot stop, pause or limit it", file=sys.stderr, flush=True)
        try:
            psutil.Process(proc.pid).resume()
        except psutil.Error as e:
            if proc.poll() is None:         # (else something has ended it already: its exit code says so)
                raise OSError("Windows did not let it start (%s)" % e)
    except BaseException:
        proc.kill()                         # still suspended: nobody else would ever continue or end it
        proc.wait()
        ended(proc)
        raise
    return proc


def _new_job(proc):
    """Put a suspended process into a job of its own that ends with this process. -> (its handle, can the coordinator find it?)"""
    job = _CreateJob(None, _name(proc.pid))
    named = bool(job) and ctypes.get_last_error() != _EXISTS        # (else it is another program's)
    if not named:
        if job:
            _CloseHandle(job)
        job = _CreateJob(None, None) or _fail()
    limits = _ExtendedLimits(flags=_KILL_ON_JOB_CLOSE)
    if not _SetJob(job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)) or \
            not _AssignProcess(job, int(proc._handle)):
        e = ctypes.WinError(ctypes.get_last_error())
        _CloseHandle(job)
        raise e
    return job, named


def in_own_group(proc):
    return proc.job_named


def pass_on(proc, _signum, group=True, missed=False):
    """Ctrl-C and Ctrl-Break reach every program in the console, the command too: there is nothing to pass on. Only one
    that came before the command was there (missed) has to be made up for."""
    if missed:
        if proc.job:
            _TerminateJob(proc.job, STOPPED_CODE)
        else:
            proc.kill()


def wait(proc):
    return proc.wait()


def ended(proc):
    """The command has exited: what it left running ends too, and its CPU time is counted."""
    global _cpu_s
    job = getattr(proc, "job", None)
    if not job:
        return
    proc.job = None
    used = _Accounting()
    if _QueryJob(job, _ACCOUNTING, ctypes.byref(used), ctypes.sizeof(used), None):
        _cpu_s += (used.user + used.kernel) / 1e7
        if used.active:
            _TerminateJob(job, 1)
    _CloseHandle(job)


def children_cpu():
    return _cpu_s


def exit_code(rc):
    """sys.exit() takes a signed number; Windows' own codes (0xC0000005, a crash) are above that. The bits stay."""
    return rc - 2 ** 32 if rc >= 2 ** 31 else rc


def command_line(cmd):
    return subprocess.list2cmdline(cmd)


def program_name(name):
    stem, ext = os.path.splitext(name)
    return stem if ext.lower() in (".exe", ".com") + _BATCH else name


# ------------------------------------------------------------------------------------------------- other facts
def footprint(pid):
    """Private memory in bytes. (Committed memory counts what was never touched, the working set what is shared; the
    smaller of the two is close to the private working set, which is slow to read.)"""
    try:
        m = psutil.Process(int(pid)).memory_info()
        return int(min(m.private, m.rss))
    except (psutil.Error, OSError, ValueError):
        return None


_low = None


def pressure():
    """"warn" while Windows itself says that memory is low."""
    global _low
    _low = _low or _LowMemory(0) or _fail()
    yes = w.BOOL()
    if not _QueryLowMemory(_low, ctypes.byref(yes)):
        _fail()
    return "warn" if yes.value else "normal"


def spawn_detached(argv, **kw):
    """Without a window, and outside the job of whoever starts it, if that job allows it: agents and CI runners end
    everything in theirs when a command is done."""
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(argv, creationflags=flags | _CREATE_BREAKAWAY, close_fds=True, **kw)
    except PermissionError:
        return subprocess.Popen(argv, creationflags=flags, close_fds=True, **kw)


LOGIN_KEY, LOGIN_NAME = "Software\\Microsoft\\Windows\\CurrentVersion\\Run", "loadcap"
_LOGIN = """# Written by `loadcap install`: starts the coordinator when you log in. `loadcap uninstall` removes it.
import sys
sys.path.insert(0, %r)
sys.executable = %r
from loadcap import service
service.start(quiet=True, wait=60)
"""


def _login_script(home):
    return os.path.join(home, "bin", "login.pyw")


def _login_line():
    """What stands under our name in the Run key, or None."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, LOGIN_KEY) as key:
            return str(winreg.QueryValueEx(key, LOGIN_NAME)[0])
    except FileNotFoundError:
        return None


def _login_is_ours(line, home):
    """Is it the whole command that login_start writes, `<python> <script>`, maybe with another Python than today's (after an
    upgrade)? Anything else under that name is the user's, also when it names our script."""
    script = " " + subprocess.list2cmdline([_login_script(home)])
    if os.path.normcase(line[-len(script):]) != os.path.normcase(script):
        return False
    first = line[:-len(script)]
    python = first.strip('"')
    return subprocess.list2cmdline([python]) == first and os.path.isabs(python) and (
        os.path.normcase(python) in [os.path.normcase(p) for p in _pythons()] or
        re.match(r"pythonw?[0-9.]*t?\.exe\Z", os.path.basename(python).lower()) is not None)


def _pythons():
    """This Python without a console window (none at every login then), if it is there, and as it is."""
    folder, name = os.path.split(sys.executable)
    quiet = os.path.join(folder, name.lower().replace("python", "pythonw", 1))
    return [quiet, sys.executable] if os.path.isfile(quiet) else [sys.executable]


def login_start(home, package_parent):
    """Start the coordinator when this user logs in: an entry under "Startup apps" in Windows' settings, no service and
    no task, which would need an administrator. -> what was done"""
    import winreg
    script, there = _login_script(home), _login_line()
    if there is not None and not _login_is_ours(there, home):
        return "skipped: there is a startup entry named %s that is not loadcap's; `loadcap run` starts the coordinator " \
               "when it is needed" % LOGIN_NAME
    with open(script, "w", encoding="utf-8") as f:
        f.write(_LOGIN % (package_parent, sys.executable))
    line = subprocess.list2cmdline([_pythons()[0], script])
    if len(line) > 260:                     # Windows ignores a longer one
        return "skipped: the paths are too long to start at login; `loadcap run` starts the coordinator when it is needed"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, LOGIN_KEY) as key:
        winreg.SetValueEx(key, LOGIN_NAME, 0, winreg.REG_SZ, line)
    return "starts when you log in (%s, under Startup apps in Settings)" % LOGIN_NAME


def login_there(home):
    """Is loadcap's own entry there?"""
    line = _login_line()
    return line is not None and _login_is_ours(line, home)


def login_remove(home):
    """-> what was done, or None: there was nothing to remove"""
    import winreg
    try:
        line = _login_line()
        if line is not None and not _login_is_ours(line, home):         # (it may use our script, so that stays too)
            return "kept the startup entry named %s: it is not loadcap's" % LOGIN_NAME
        if line is not None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, LOGIN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, LOGIN_NAME)
        try:
            os.remove(_login_script(home))
        except OSError:
            pass
        return None if line is None else "removed the start at login"
    except OSError as e:
        return "the start at login could not be removed (%s): Settings > Apps > Startup" % (e.strerror or e)


def when_ended(pid):
    """In a virtual environment (pipx, uv) python.exe is a small starter, and the Python it has started ends a moment after
    it: until then the port is taken. -> a function that waits for that."""
    try:
        behind = [p for p in psutil.Process(pid).children() if p.name().lower().startswith("python")]
    except psutil.Error:
        behind = []
    return lambda: psutil.wait_procs(behind, timeout=5)


def pid_exists(pid):
    return psutil.pid_exists(pid)           # (never os.kill(pid, 0): 0 is CTRL_C_EVENT here)


def is_mine(p):
    return p.username().lower() == psutil.Process().username().lower()


def port_help(port, other):
    return ("  Stop that program (`netstat -ano | findstr :%d` shows its process id in the last column), or give loadcap another "
            "port and data folder,\n  for your agents too (they read it after a restart):\n%s" % (port, set_both_help(other)))


def set_both_help(port):
    return "  setx LOADCAP_PORT %d & setx LOADCAP_HOME %%USERPROFILE%%\\.loadcap-%d" % (port, port)


def newline_of(path):
    """Text files of the user keep the line ends they have; a new one gets those of Unix, as agents write them."""
    try:
        with open(path, "rb") as f:
            return "\r\n" if b"\r\n" in f.read() else "\n"
    except OSError:
        return "\n"


def prepare_output():
    """A label may hold characters the console's or the pipe's encoding does not know: shown as \\u...., never an error."""
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="backslashreplace")


# (at the end: everything above uses the standard ones)
core_os = _With(os, getpgid=getpgid, getpgrp=getpgrp, killpg=killpg)
core_signal = _With(signal, SIGKILL=SIGKILL, SIGSTOP=SIGSTOP, SIGCONT=SIGCONT)
