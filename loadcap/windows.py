"""loadcap on Windows (experimental): the functions of system.py, built on Job Objects. Imported on Windows only.

A command that `loadcap run` starts gets a Job Object of its own, named after the pid of its first process ("leader").
Every process it starts is in that job too; none can leave it. That is what a process group is on macOS and Linux, so
the coordinator keeps calling it a group, and the leader's pid is the group's id.

- Only `loadcap run` keeps the job open. When it goes, however it goes, Windows ends every process in the job
  (KILL_ON_JOB_CLOSE): agents end a command with TerminateProcess, which leaves no chance to pass anything on.
- Windows does not give a pid to another process while a handle to the old one is open, and `loadcap run` holds one for
  as long as it holds the job. So the name of a job that can be opened never means another command.
- The coordinator opens a job by its name for each call and closes it again: it never keeps one alive.
- A memory limit (`--max-ram`) is a limit of the job. The job object holds it, so no process beside the job is needed.
- Pausing suspends every process in the job (NtSuspendProcess, which debuggers and Process Explorer use too). Windows
  counts how often a thread was suspended, so each process is resumed exactly as often as it was suspended: once.
"""
import codecs
import ctypes
import errno
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from ctypes import wintypes as w

try:
    import psutil
except ImportError:         # the MCP bundle has no dependencies: it asks the coordinator, and touches no process
    psutil = None

LEFT_EARLY = {64, 10053, 10054, 10057}      # ERROR_NETNAME_DELETED, WSAECONNABORTED, WSAECONNRESET, WSAENOTCONN


def keep_accepting(loop):
    """Python closes a server's port for good when a client connects and is gone before the server has got to it (cpython #93821,
    repaired in November 2026): the coordinator would run on and hear nobody. Here it waits for the next client."""
    proactor = getattr(loop, "_proactor", None)
    accept = getattr(proactor, "accept", None)
    if accept is None:
        return

    async def next_client(listener):
        while True:
            try:
                return await accept(listener)
            except OSError as e:
                if getattr(e, "winerror", None) not in LEFT_EARLY or listener.fileno() == -1:
                    raise
    proactor.accept = lambda listener: loop.create_task(next_client(listener))


UNSUPPORTED = {
    "fan": "the fan limit needs fan readings, which loadcap does not have on Windows",
    "relaunch": "loadcap cannot start a command again by itself on Windows yet: start it again yourself, or let its agent do it",
    "strict": "guard_mode strict does not work on Windows: its page file is always in use, so nothing would ever start",
    "save": "Windows has no signal that asks a program to save and stop",
    "hook_command": "`loadcap hook` is not supported on Windows yet. For Cursor there are rules, in each project: loadcap agents install --cursor . "
                    "For another agent, copy what `loadcap agents show` prints into its rules file",
    "shims": "`loadcap shims` is not supported on Windows: use the hook (`loadcap agents install --codex --claude --hooks`) or `loadcap run` there",
}
SIGHUP = signal.SIGBREAK                    # (Ctrl-Break; closing the window ends this process, and the job with it)
SIGKILL, SIGSTOP, SIGCONT = "SIGKILL", "SIGSTOP", "SIGCONT"      # names for killpg() only
END_SIGNALS = (signal.SIGINT, signal.SIGBREAK, signal.SIGTERM)
QUIT = RESIZED = None
NO_ACCESS = "Windows does not let the coordinator reach it: it was started as administrator"
STOPS_AT_ONCE = True
SWAP_GROWS_WHEN_SHORT = False               # the page file is in use all the time, and grows with plenty of RAM free
SHELL_HINT = "bash -c '...'" if os.environ.get("MSYSTEM") else 'cmd /c "...", or powershell -NoProfile -Command "..."'      # (Git Bash makes a path of /c)
ENV_HINT = "put {0}= in front of `loadcap run`" if os.environ.get("MSYSTEM") else \
    "set it before `loadcap run`: $env:{0} = '...' in PowerShell, set {0}=... in cmd"
TEST_JOBS = (("ping", "-n", "3", "127.0.0.1"), ("cmd", "/c", "echo", "the", "second", "job", "runs"))
CLEAN_UP_S = 5.0                            # after Ctrl-C, for what the command has started
SERVERS, SERVERS_S = ("mspdbsrv.exe", "vctip.exe"), 0.5     # ... and for what Visual C++ leaves: it waits for more work, not to clean up
STOPPED_CODE = 143                          # the exit code of a stopped command, as on macOS and Linux

_k = ctypes.WinDLL("kernel32", use_last_error=True)


def _api(name, result, *args):
    f = getattr(_k, name)
    f.restype, f.argtypes = result, args
    return f


_CreateJob = _api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
_OpenJob = _api("OpenJobObjectW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_AssignProcess = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
_IsInJob = _api("IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL))
_TerminateJob = _api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
_SetJob = _api("SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
_QueryJob = _api("QueryInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPDWORD)
_OpenProcess = _api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_OpenThread = _api("OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_SuspendThread = _api("SuspendThread", w.DWORD, w.HANDLE)
_ResumeThread = _api("ResumeThread", w.DWORD, w.HANDLE)
_CreatePort = _api("CreateIoCompletionPort", w.HANDLE, w.HANDLE, w.HANDLE, ctypes.c_size_t, w.DWORD)
_NextMessage = _api("GetQueuedCompletionStatus", w.BOOL, w.HANDLE, w.LPDWORD, ctypes.POINTER(ctypes.c_size_t),
                    ctypes.POINTER(w.LPVOID), w.DWORD)
_PostMessage = _api("PostQueuedCompletionStatus", w.BOOL, w.HANDLE, w.DWORD, ctypes.c_size_t, w.LPVOID)
_CloseHandle = _api("CloseHandle", w.BOOL, w.HANDLE)
_LowMemory = _api("CreateMemoryResourceNotification", w.HANDLE, ctypes.c_int)
_QueryLowMemory = _api("QueryMemoryResourceNotification", w.BOOL, w.HANDLE, ctypes.POINTER(w.BOOL))

_StdHandle = _api("GetStdHandle", w.HANDLE, w.DWORD)
_ConsoleMode = _api("GetConsoleMode", w.BOOL, w.HANDLE, w.LPDWORD)
_Ticks = _api("GetTickCount", w.DWORD)
_SessionOf = _api("ProcessIdToSessionId", w.BOOL, w.DWORD, w.LPDWORD)

_nt = ctypes.WinDLL("ntdll")
_SystemFolder = _api("GetSystemDirectoryW", w.UINT, w.LPWSTR, w.UINT)
for _f in (_nt.NtSuspendProcess, _nt.NtResumeProcess):
    _f.restype, _f.argtypes = ctypes.c_long, [w.HANDLE]

_NOT_FOUND, _DENIED, _NO_SUCH_ID, _EXISTS, _MORE_DATA = 2, 5, 87, 183, 234
_FAILED = 0xFFFFFFFF                        # what SuspendThread and ResumeThread return then
_JOB_SET, _JOB_QUERY, _JOB_TERMINATE = 2, 4, 8
_ACCOUNTING, _PID_LIST, _PORT, _EXTENDED_LIMITS, _CPU_RATE = 1, 3, 7, 9, 15       # JOBOBJECTINFOCLASS
_RATE_ENABLE, _RATE_HARD_CAP = 1, 4
_KILL_ON_JOB_CLOSE, _JOB_MEMORY = 0x2000, 0x200
_MEMORY_REFUSED, _FOR_EVER = 10, 0xFFFFFFFF         # JOB_OBJECT_MSG_JOB_MEMORY_LIMIT; INFINITE
_SUSPEND_RESUME, _THREAD_SUSPEND_RESUME = 0x800, 0x2
_CREATE_SUSPENDED, _CREATE_BREAKAWAY = 0x4, 0x01000000
_ENDED_BY_CTRL_C = 0xC000013A


class _Accounting(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int64) for n in ("user", "kernel", "period_user", "period_kernel")] + \
               [(n, w.DWORD) for n in ("page_faults", "processes", "active", "terminated")]


class _CpuRate(ctypes.Structure):
    _fields_ = [("flags", w.DWORD), ("rate", w.DWORD)]


class _Port(ctypes.Structure):
    _fields_ = [("key", ctypes.c_size_t), ("port", w.HANDLE)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", w.DWORD),
                ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("active_limit", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)] + \
               [(n, ctypes.c_uint64) for n in ("io1", "io2", "io3", "io4", "io5", "io6")] + \
               [(n, ctypes.c_size_t) for n in ("process_memory", "job_memory", "peak_process", "peak_job")]


def _cmd_exe():
    """The full path of cmd.exe, from Windows itself: by its name alone, PowerShell would take one from a project's folder that
    is in the PATH."""
    room = ctypes.create_unicode_buffer(260)
    n = _SystemFolder(room, len(room))
    return os.path.join(room.value if 0 < n < len(room) else "C:\\Windows\\System32", "cmd.exe")


CMD_EXE = _cmd_exe()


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
    0: none of them. ProcessLookupError: it has ended, as elsewhere."""
    pid = int(pid)
    if group_members(pid) is None:
        return pid
    group = next((g for g in [pid] + sorted(_asked) if pid in (group_members(g) or ())), 0)
    if not group and not psutil.pid_exists(pid):
        raise ProcessLookupError(pid)
    return group


def getpgrp():
    return 0                # (`loadcap run` and the coordinator are in no group of ours)


def own_group(candidate=None):
    """`candidate` if this process is in that group, else 0."""
    return candidate if candidate and os.getpid() in (group_members(candidate) or ()) else 0


def killpg(pgid, sig):
    """SIGTERM, SIGKILL: end every process of the group, at once. SIGSTOP: suspend them all. SIGCONT: resume what this
    process has suspended."""
    if sig in (SIGSTOP, SIGCONT):
        with _lock:
            if sig == SIGCONT:
                _paused.discard(pgid)           # (first: nothing of a group that runs again may be suspended)
                return _resume(pgid)
            _suspend(pgid)
            _paused.add(pgid)
            _look_again()
            return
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
_paused = set()             # the groups that _keep_paused() watches
_lock = threading.RLock()   # for all four
_LOOK_S, _LOOK_QUIET_S, _LOOK_REST = 0.05, 1.0, 20
_wake = threading.Event()
_keeper = None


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


def _look_again():
    global _keeper
    if _keeper is None or not _keeper.is_alive():
        _keeper = threading.Thread(target=_keep_paused, name="loadcap-keep-paused", daemon=True)
        _keeper.start()
    _wake.set()


def _keep_paused():
    """Windows starts threads in a suspended process too: its thread pool sees that work waits and nobody does it, so it adds
    one worker after the other, and they run. So as long as a group is paused, look again and again."""
    wait = None
    while True:
        if _wake.wait(wait):                    # (another group is paused now)
            _wake.clear()
            wait = _LOOK_S
            time.sleep(wait)
        t0, found = time.monotonic(), False
        with _lock:
            for pgid in list(_paused):
                try:
                    found = _hold_late(pgid) or found
                except OSError:
                    found = True                # (the next look tries again)
            rest = _LOOK_REST * (time.monotonic() - t0)         # (with many processes one look takes a while)
            wait = max(rest, _LOOK_S if found else min(2 * wait, _LOOK_QUIET_S)) if _paused else None


def _hold_late(pgid):
    """Suspend what has begun to run in a paused group: threads, and processes that such a thread has started. -> was there any?"""
    found, held, members = False, _held.get(pgid, {}), group_members(pgid)
    if members == []:
        _paused.discard(pgid)                   # (it has ended; _resume() closes the handles)
    for pid in members or ():
        if pid in held:
            if not group_stopped([pid]) and psutil.pid_exists(pid):
                found = True
                _suspend_late_threads(pid)
            continue
        found = True
        h = _OpenProcess(_SUSPEND_RESUME, False, pid)
        if h and _nt.NtSuspendProcess(h) >= 0:
            held[pid] = h
        elif h:
            _CloseHandle(h)
    return found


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


def in_no_folder(name):
    """Is there surely no such program? Only for a bare name, for which popen_args() then finds none either."""
    return not (os.path.dirname(name) or os.path.splitdrive(name)[0] or find_program(name))


def here(cmd):
    """The line that starts a program of the current folder which was named without a path, or None: there is none of that name."""
    bash = os.environ.get("MSYSTEM")            # (it takes a backslash away that isn't quoted)
    path = ("./" if bash else ".\\") + cmd[0]
    if os.path.dirname(cmd[0]) or not find_program(path):
        return None
    return (shlex.join if bash else command_line)([path] + cmd[1:])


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
    return '"%s" /e:ON /v:OFF /d /c "%s"' % (CMD_EXE, line), CMD_EXE


def tool(cmd):
    """cmd with the full path of its program, for one that loadcap itself starts by its name, such as git. Only from a folder in the PATH:
    CreateProcess looks in the current folder first, and whoever made a project could have put a git.exe there. OSError: there is none."""
    found = find_program(cmd[0])
    if found is None or not os.path.isabs(found):
        raise FileNotFoundError(2, "not found in the PATH", cmd[0])
    return popen_args([found] + cmd[1:])[0]         # (a batch file: a line that begins with the path of cmd.exe)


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


class NoLimit(Exception):
    """The command can't be held to its memory limit (str() says why), so it was not started."""


def low_priority():
    """This process, and with it all that it starts from now on: programs of the usual priority go before them. (Any `job_nice`: Windows
    has only this step between the usual priority and one that gets nothing while others work.)"""
    try:
        me = psutil.Process()
        if me.nice() != psutil.IDLE_PRIORITY_CLASS:
            me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except psutil.Error:
        pass


def start(cmd, env=None, own_group=True, max_bytes=None, max_cpu=None):
    """Start a command in a new job. (own_group makes no difference: it always gets one, so that it ends with us.)
    If Windows does not allow the job, the command still runs, as it would without loadcap, and it says what is missing.
    With max_bytes, the most memory it may use, that is NoLimit instead. max_cpu: cores, held from the first moment; later the
    coordinator does that (held_cpu: it has to know). OSError: it does not run, and nothing of it is left."""
    args, executable = popen_args(cmd)
    # suspended until it is in the job: what it started before that would stay outside
    proc = subprocess.Popen(args, executable=executable, env=_own_helpers(os.environ if env is None else env),
                            creationflags=_CREATE_SUSPENDED)
    proc.job, proc.job_named, proc.memory, proc.held_cpu = None, False, None, None
    try:
        try:
            proc.job, proc.job_named = _new_job(proc, max_bytes)
            if max_bytes:
                proc.memory = Memory(proc.job)
        except OSError as e:
            if max_bytes:
                raise NoLimit("Windows did not allow a job object for this command (%s)" % (e.strerror or e))
            print("loadcap run: Windows did not allow a job object for this command (%s). It runs, but loadcap cannot stop, "
                  "pause or limit it, and if `loadcap run` is killed it goes on" % (e.strerror or e), file=sys.stderr, flush=True)
        else:
            if not proc.job_named:
                print("loadcap run: another program has taken the name of this command's job object. It runs, but loadcap "
                      "cannot stop, pause or limit it", file=sys.stderr, flush=True)
            elif max_cpu:
                try:
                    limit_cpu(proc.pid, 100.0 * max_cpu / (psutil.cpu_count() or 1))     # (os.cpu_count: PYTHON_CPU_COUNT changes it)
                    proc.held_cpu = max_cpu
                except OSError:             # (the coordinator tries it again, and says so if that fails too)
                    pass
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


NAME_S = 1.0


def _new_job(proc, max_bytes=None):
    """Put a suspended process into a job of its own that ends with this process. -> (its handle, can the coordinator find it?)"""
    # The name can still be that of a command that has just ended: Windows gives a process id away again at once, and a coordinator that
    # looks at the old job at this moment keeps its name. So only a name that stays taken is another program's.
    end = time.monotonic() + NAME_S
    while True:
        job = _CreateJob(None, _name(proc.pid))
        named = bool(job) and ctypes.get_last_error() != _EXISTS
        if named or not job:
            break
        _CloseHandle(job)
        if time.monotonic() > end:
            break
        time.sleep(0.02)
    if not named:
        job = _CreateJob(None, None) or _fail()
    limits = _ExtendedLimits(flags=_KILL_ON_JOB_CLOSE | (_JOB_MEMORY if max_bytes else 0), job_memory=max_bytes or 0)
    if not _SetJob(job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)) or \
            not _AssignProcess(job, int(proc._handle)):
        e = ctypes.WinError(ctypes.get_last_error())
        _CloseHandle(job)
        raise e
    return job, named


class Memory(object):
    """`--max-ram`: ends a job that has a memory limit when it asks for more. Windows itself never gives it more, but only
    refuses, and the program goes on: maybe with an error message of its own, maybe with fewer workers, maybe without end. So
    this waits for Windows to say that it has refused something, and ends the job."""

    def __init__(self, job):
        self.job, self.found = job, None
        self.port = _CreatePort(w.HANDLE(-1), None, 0, 1) or _fail()
        link = _Port(1, self.port)
        if not _SetJob(job, _PORT, ctypes.byref(link), ctypes.sizeof(link)):
            e = ctypes.WinError(ctypes.get_last_error())
            _CloseHandle(self.port)
            raise e
        self.thread = threading.Thread(target=self._wait, daemon=True)
        self.thread.start()

    def _wait(self):
        what, key, about = w.DWORD(), ctypes.c_size_t(), w.LPVOID()
        while _NextMessage(self.port, ctypes.byref(what), ctypes.byref(key), ctypes.byref(about), _FOR_EVER) and key.value:
            if what.value == _MEMORY_REFUSED:
                self.found = {"asked": True, "top": self._top()}
                _TerminateJob(self.job, STOPPED_CODE)
                return

    def _top(self):
        """[(name, pid, bytes)] of the three that have most."""
        got = []
        try:
            for pid in _pids(self.job):
                try:
                    p = psutil.Process(pid)
                    got.append((p.name(), pid, p.memory_info().private))
                except psutil.Error:
                    pass
        except OSError:
            pass
        return sorted(got, key=lambda x: -x[2])[:3]

    def stop(self):
        """The command has ended. What Windows said before that is still heard: messages arrive in order."""
        _PostMessage(self.port, 0, 0, None)
        self.thread.join()
        _CloseHandle(self.port)

    def over(self, _rc):
        """Was it ended for its memory? (after ended())"""
        return self.found


def in_own_group(proc):
    return proc.job_named


def pass_on(proc, _signum, group=True, missed=False):
    """Ctrl-C and Ctrl-Break reach every program in the console, the command too: there is nothing to pass on. Only one
    that came before the command was there (missed) has to be made up for."""
    proc.interrupted = True
    if missed:
        if proc.job:
            _TerminateJob(proc.job, STOPPED_CODE)
        else:
            proc.kill()


def wait(proc):
    return proc.wait()


def _only_servers(job):
    try:
        return all(psutil.Process(p).name().lower() in SERVERS for p in _pids(job))
    except (OSError, psutil.Error):
        return False


def ended(proc):
    """The command has exited: what it left running ends too, and its CPU time is counted. After Ctrl-C the rest gets some seconds:
    npm ends at once, while the program it has started still cleans up."""
    global _cpu_s
    job = getattr(proc, "job", None)
    if not job:
        return
    proc.job = None
    used, end = _Accounting(), time.monotonic() + CLEAN_UP_S
    if getattr(proc, "interrupted", False) or proc.returncode == _ENDED_BY_CTRL_C:
        while _QueryJob(job, _ACCOUNTING, ctypes.byref(used), ctypes.sizeof(used), None) and used.active and time.monotonic() < end:
            if _only_servers(job):
                end = min(end, time.monotonic() + SERVERS_S)
            time.sleep(0.05)
    if getattr(proc, "memory", None):
        proc.memory.stop()
    if _QueryJob(job, _ACCOUNTING, ctypes.byref(used), ctypes.sizeof(used), None):
        _cpu_s += (used.user + used.kernel) / 1e7
        if used.active:
            _TerminateJob(job, 1)
    _CloseHandle(job)


def children_cpu():
    return _cpu_s


def end_by_ctrl_c():
    """(A batch file asks by itself whether to go on.)"""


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


class _LastInput(ctypes.Structure):
    _fields_ = [("size", w.UINT), ("tick", w.DWORD)]


def _shown():
    """Is this process's session on a screen, here or by remote desktop? (Also while it is locked.) Not after a switch to another
    user, or when remote desktop was closed."""
    wts, state, size = ctypes.WinDLL("wtsapi32", use_last_error=True), ctypes.POINTER(ctypes.c_int)(), w.DWORD()
    wts.WTSQuerySessionInformationW.argtypes = [w.HANDLE, w.DWORD, ctypes.c_int, ctypes.c_void_p, w.LPDWORD]
    wts.WTSFreeMemory.argtypes, wts.WTSFreeMemory.restype = [ctypes.c_void_p], None
    if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 8, ctypes.byref(state), ctypes.byref(size)):       # WTSConnectState
        _fail()
    try:
        return state.contents.value == 0            # WTSActive
    finally:
        wts.WTSFreeMemory(state)


def _session():
    n = w.DWORD()
    return n.value if _SessionOf(os.getpid(), ctypes.byref(n)) else _fail()


def _last_input():
    last = _LastInput(ctypes.sizeof(_LastInput))
    return last.tick if ctypes.WinDLL("user32", use_last_error=True).GetLastInputInfo(ctypes.byref(last)) else _fail()


def idle_seconds():
    """Seconds since the last key press or mouse movement in this session, or None where that says nothing about the computer: in
    the session of the services, and while another one is on the screen."""
    if _session() == 0 or not _shown():
        return None
    last = _last_input()                # (first: a key pressed between the two calls would be 49 days ago otherwise)
    return ((_Ticks() - last) & 0xFFFFFFFF) / 1000.0            # (both start again at 0 after 49 days)


def inherited():
    """(Windows' shells don't leave open files for a command, apart from the three.)"""
    return ()


def spawn_detached(argv, **kw):
    """Without a window, and outside the job of whoever starts it, if that job allows it: agents and CI runners end
    everything in theirs when a command is done. (its .tied: it is in one all the same.)"""
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        p = subprocess.Popen(argv, creationflags=flags | _CREATE_BREAKAWAY, close_fds=True, **kw)
    except PermissionError:
        p = subprocess.Popen(argv, creationflags=flags, close_fds=True, **kw)
    # (Asked, as no error doesn't mean that it got out: python.exe of a virtual environment puts the real Python into a job of its own, which
    # lets go of everything, and the one around that doesn't.)
    inside = w.BOOL()
    p.tied = bool(_IsInJob(int(p._handle), None, ctypes.byref(inside)) and inside.value)
    return p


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


def is_anothers(_pid):
    return False                            # (asked only where process_id.where() tells one numbering from another: not here)


def is_mine(p):
    return p.username().lower() == psutil.Process().username().lower()


def port_help(port, other):
    return ("  Stop that program (`netstat -ano | findstr :%d` shows its process id in the last column), or give loadcap another "
            "port and data folder,\n  for your agents too (they read it after a restart):\n%s" % (port, set_both_help(other)))


def set_both_help(port):
    # (PowerShell takes neither `&` nor %USERPROFILE%, cmd no `;`: a line each, with the whole path)
    return ('  setx LOADCAP_PORT %d\n  setx LOADCAP_HOME "%s"\n  Then open a new terminal: setx changes nothing in this one.'
            % (port, os.path.join(os.path.expanduser("~"), ".loadcap-%d" % port)))


def _is_console(stream, number):
    # (isatty() says so of NUL too, which services and some agents give their commands)
    return bool(stream and stream.isatty() and _ConsoleMode(_StdHandle(number & _FAILED), ctypes.byref(w.DWORD())))


def typed_in():
    """Is our stdin a console?"""
    return _is_console(sys.stdin, -10)


def can_ask():
    """Is there a console to put a question to, and nothing typed in it that nobody has read yet?"""
    import msvcrt
    return typed_in() and _is_console(sys.stdout, -11) and not msvcrt.kbhit()


def prepare_output():
    """Python writes to a pipe or a file in the code page of old Windows programs, which no reader expects. Git Bash and what has no
    console read UTF-8, the others what the console is set to: Claude Code and Codex set it to UTF-8 for their PowerShell.
    A character that an encoding does not know is shown as \\u...., never an error."""
    page = 65001 if os.environ.get("MSYSTEM") else _k.GetConsoleOutputCP() or 65001
    encoding = "utf-8" if page == 65001 else "cp%d" % page
    try:
        codecs.lookup(encoding)
    except LookupError:
        encoding = None         # (as it is)
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            told = s.isatty() or os.environ.get("PYTHONIOENCODING") or s.encoding.lower() == "utf-8"
            s.reconfigure(encoding=None if told else encoding, errors="backslashreplace")


# (at the end: everything above uses the standard ones)
core_os = _With(os, getpgid=getpgid, getpgrp=getpgrp, killpg=killpg)
core_signal = _With(signal, SIGKILL=SIGKILL, SIGSTOP=SIGSTOP, SIGCONT=SIGCONT)
