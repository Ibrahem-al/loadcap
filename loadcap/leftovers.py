"""`loadcap leftovers`: the dev servers, headless browsers, test runs, type checkers and MCP servers that coding agents
left running, and a way to end them. It works without the coordinator and sends nothing anywhere.

A process is listed only if its parent is gone, it is a program known from leftover_kinds.py, and nothing shows that
somebody has it on purpose. "Certain" needs proof that its agent ended and not one sign to the contrary (_doubts);
whatever cannot be read counts as a sign. A wrong entry here can cost somebody their work, a missing one costs nothing.
"""
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time

import psutil

from . import leftover_kinds as kinds
from . import process_id, run_wait, system
from .core import procs as core_procs
from .credentials import _printable, without_credentials

MAC, WINDOWS = sys.platform == "darwin", system.WINDOWS
if WINDOWS:
    from . import leftovers_windows as win
MIN_AGE_S = 600.0           # younger: its agent may be restarting right now
TERM_WAIT_S, KILL_WAIT_S = 8.0, 3.0
CLOCK_S = 5.0               # Windows: a clock that was set back by less than this makes no process look like an orphan
INITS = {"launchd", "systemd", "init", "openrc-init", "runit"}
ERRORS = core_procs.PROC_ERRORS + (ValueError, IndexError, AttributeError, KeyError)
# Claude Code sends what its background commands print to a file of its own
AGENTS_FILE = re.compile(r"\\claude\\.*\\tasks\\[^\\]+\.output$" if WINDOWS else r"/claude-\d+/.*/tasks/[^/]+\.output(?: \(deleted\))?$")


def _try(fn, default=None):
    try:
        return fn()
    except ERRORS:
        return default


# --------------------------------------------------------------------------------------- what is read about a process
class Proc(object):
    """One process of this user. What is None could not be read. (Tests put plain values in the place of the methods.)"""

    def __init__(self, p):
        self.ps, self.pid = p, p.pid
        self.birth = process_id.birth(p.pid)
        self.ppid, self.name = p.ppid(), p.name()
        self.exe = _try(p.exe, "")
        self.argv = _own_words(_try(p.cmdline, []), self.exe)
        self.started = _try(p.create_time)
        self.table = {}                 # (Windows: the others, for in_open_terminal)
        self.env = None                 # (read only for the few processes that need it: read_env)

    def read_env(self):
        """The names in leftover_kinds.MARKERS and a few more; the rest of the environment is not kept."""
        if self.env is None:
            env = _try(self.ps.environ, {})     # (macOS hides that of its own programs, such as /bin/sh)
            keep = set(kinds.MARKERS) | {"CLAUDE_CODE_SESSION_ID", "XPC_SERVICE_NAME", "LOADCAP_JOB_ID"}
            self.env = {k: v for k, v in env.items() if k in keep}
        return self.env

    def cwd(self):
        return _try(self.ps.cwd)

    def session(self):
        return _try(lambda: os.getsid(self.pid))

    def terminal(self):
        return _try(lambda: process_id.terminal(self.ps))

    def in_open_terminal(self):
        """The first process of the terminal's session still runs. In macOS's Terminal that is `login`, which is root's."""
        if WINDOWS:
            return _in_open_console(self)
        return bool(self.terminal()) and (self.session() is None or psutil.pid_exists(self.session()))

    def console(self):
        """Windows: a number that all programs of one console share, or 0."""
        if self._console is None:
            self._console = win.console(self.pid) if WINDOWS else 0
        return self._console
    _console = None

    def unit(self):
        """Linux: the systemd service it belongs to, or ""."""
        return _unit_of(self.pid)

    def ignores_hangup(self):
        """Started with nohup (or it ignores the signal itself). None: can't tell. (Windows has no such thing.)"""
        if WINDOWS:
            return False
        return _try(lambda: _ignores_hangup(self.pid))

    def streams(self):
        """What standard input and output are: {0: ..., 1: ...} with "pipe", "closed pipe" (nobody is left at its other
        end), "terminal", "null" or a file's path."""
        return (win.streams if WINDOWS else _streams_mac if MAC else _streams_linux)(self.pid)

    def connections(self):
        """(ports it listens on, connections others have to them), or None."""
        try:
            conns = self.ps.net_connections("inet") if hasattr(self.ps, "net_connections") else self.ps.connections("inet")
        except ERRORS:
            return None
        ports = {c.laddr.port for c in conns if c.status == psutil.CONN_LISTEN}
        return ports, [(c.raddr.port, c.laddr.port) for c in conns if c.status == psutil.CONN_ESTABLISHED and c.raddr
                       and c.laddr.port in ports]

    def memory(self):
        """Bytes that ending it would free: not what it shares with others."""
        if WINDOWS:
            return system.footprint(self.pid) or 0
        if MAC:
            return core_procs.proc_footprint(self.pid) or 0
        return _try(lambda: self.ps.memory_full_info().pss) or _try(lambda: self.ps.memory_info().rss, 0)


def _own_words(argv, exe):
    """argv without what is not of it. A program that names itself (Node's process.title) writes over its arguments; when the name fills
    their place, macOS gives the first variables of its environment in their stead (their names can be npm_config_//host/:x)."""
    named = argv and os.path.basename(argv[0]) != os.path.basename(exe or "")
    return argv[:1] if MAC and named and all(re.match(r"[^-=][^=]*=|$", a) for a in argv[1:]) else argv


def _in_open_console(p):
    """Windows: does somebody work in the console that this process prints to? Another program of it says so: one that was started by something
    that still runs, or a shell that waits for input (Git Bash starts programs through others that have ended, so nearly all of its own look
    like orphans). What an agent started says nothing: it gives its commands a console that nobody sees."""
    console = p.console()
    for q in p.table.values() if console else ():
        above = [q]
        while parent(above[-1], p.table) and len(above) < 200:
            above.append(parent(above[-1], p.table))
        if (kinds.is_prompt(q.argv) or not _parent_gone(above[-1], p.table)) and q.console() == console and not any(
                kinds.agent(a.argv, a.exe) for a in above[1:]):
            return True
    return False


def _unit_of(pid):
    if MAC or WINDOWS:
        return ""
    with open("/proc/%s/cgroup" % pid) as f:
        return _unit(f.read())


def _unit(text):
    """The service in the text of /proc/<pid>/cgroup. The user's own manager (user@1000.service) holds everything."""
    parts = [p for line in text.splitlines() for p in line.split(":", 2)[-1].split("/")]
    return next((p for p in reversed(parts) if p.endswith(".service") and not p.startswith("user@")), "")


def _ignores_hangup(pid):
    if not MAC:
        with open("/proc/%d/status" % pid) as f:
            mask = next(line.split()[1] for line in f if line.startswith("SigIgn:"))
        return bool(int(mask, 16) & 1)
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    mib, size, buf = (ctypes.c_int * 4)(1, 14, 1, pid), ctypes.c_size_t(1024), ctypes.create_string_buffer(1024)
    if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0 or size.value != 648:     # sizeof(struct kinfo_proc)
        return None
    if int.from_bytes(buf.raw[40:44], sys.byteorder) != pid:            # p_pid: the layout is what we think it is
        return None
    return bool(int.from_bytes(buf.raw[232:236], sys.byteorder) & 1)    # p_sigignore


def _output(*cmd):
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def _file(path):
    return "null" if path == "/dev/null" else "terminal" if path.startswith(("/dev/pts/", "/dev/tty")) else path


def _streams_linux(pid):
    out = {}
    for fd in (0, 1):
        path = _try(lambda: os.readlink("/proc/%d/fd/%d" % (pid, fd)))
        if path and path.startswith(("pipe:", "socket:")):
            out[fd] = "closed pipe" if fd == 0 and _other_end_closed(path) else "pipe"
        elif path:
            out[fd] = _file(path)
    return out


def _streams_mac(pid):
    out, fd, typ = {}, None, None
    for line in _output("/usr/sbin/lsof", "-n", "-P", "-w", "-a", "-p", str(pid), "-d", "0,1", "-F", "ftn").splitlines():
        what, value = line[:1], line[1:]
        if what == "f":
            fd = int(value) if value.isdigit() else None
        elif what == "t":
            typ = value
        elif what == "n" and fd is not None:
            out[fd] = _file(value) if typ not in ("PIPE", "unix") else "closed pipe" if value in ("", "->(none)") else "pipe"
    return out


def _other_end_closed(link):
    """Linux: has everybody closed the other end of this "pipe:[inode]" or "socket:[inode]" (a socket pair)?"""
    inode = link.split("[")[1].rstrip("]")
    if link.startswith("socket:"):
        # ... "<local path or *> <its inode> <peer path or *> <the peer's inode, 0 when it is closed>"
        return any(w[-3] == inode and w[-1] == "0" for w in map(str.split, _output("ss", "-xnaH").splitlines()) if len(w) >= 8)
    for pid in psutil.pids():
        try:
            for fd in os.listdir("/proc/%d/fd" % pid):
                if os.readlink("/proc/%d/fd/%s" % (pid, fd)) != link:
                    continue
                with open("/proc/%d/fdinfo/%s" % (pid, fd)) as f:
                    flags = next(int(line.split()[1], 8) for line in f if line.startswith("flags:"))
                if flags & os.O_ACCMODE != os.O_RDONLY:
                    return False
        except PermissionError:         # (another user's process: it can't hold a pipe of ours that matters)
            continue
        except (OSError, StopIteration):
            continue
    return True


def processes():
    """{pid: Proc} of this user's processes (zombies left out)."""
    if WINDOWS:
        return _processes_windows()
    me, table = os.getuid(), {}
    for p in psutil.process_iter():
        try:
            u = p.uids()
            if p.pid > 1 and u.real == me and u.effective == me and p.status() != psutil.STATUS_ZOMBIE:
                q = Proc(p)
                if q.birth is not None:
                    table[p.pid] = q
        except ERRORS:
            continue
    return table


def _every_windows():
    """All processes. psutil.process_iter() remembers the name and the parent of those it has seen, and since version 6 it doesn't notice
    when Windows gives the number of one that has ended to another: a server that got the number of a conhost.exe stayed hidden."""
    for p in psutil.process_iter():
        if not p.is_running():          # (another has its number by now, or none)
            p = _try(lambda p=p: psutil.Process(p.pid))
        if p:
            yield p


def _processes_windows():
    """The same. What was started as administrator can't be read from an ordinary terminal, so it is left out there."""
    table = {}
    for p in _every_windows():
        try:
            if p.pid > 4 and win.is_mine(p.pid) and p.name().lower() not in win.CONSOLE_HOSTS:
                q = Proc(p)
                if q.birth is not None:
                    table[p.pid], q.table = q, table
        except ERRORS:
            continue
    return table


def _hidden_agents():
    """Windows: the agents that run but can't be read: started as administrator, or by somebody else. Only their name can be seen."""
    # (each is asked anew: of one that can't be read, psutil can't tell whether it is still the same)
    return [pid for pid in psutil.pids() if kinds.agent([_try(lambda: psutil.Process(pid).name(), "")]) and win.is_mine(pid) is None] if WINDOWS else []


def _with_window():
    """Windows: the pids of the programs that have a window on the screen."""
    return win.with_window() if WINDOWS else set()


def parent(p, table):
    """The process that started it, if that is in the table. Windows keeps its number when it has ended, and may give that to another
    program: one that is younger than its "child"."""
    q = table.get(p.ppid)
    return q if q and not (WINDOWS and q.birth > p.birth) else None


def children(table):
    """{pid: the processes it is the parent of}"""
    kids = {}
    for p in table.values():
        if not WINDOWS or parent(p, table):
            kids.setdefault(p.ppid, []).append(p)
    return kids


def _parent_gone(p, table):
    """Windows: has the process that started it certainly ended?"""
    born = table[p.ppid].birth if p.ppid in table else process_id.birth(p.ppid)
    return not psutil.pid_exists(p.ppid) if born is None else born > p.birth + CLOCK_S


def orphans(table, kids):
    """The processes whose parent has ended."""
    if WINDOWS:
        return [p for p in table.values() if _parent_gone(p, table)]
    return [p for a in adopters(table) for p in kids.get(a, [])]


def adopters(table):
    """The pids that take in processes whose parent has ended: pid 1 and, on Linux, the user's own systemd. (Windows has none.)"""
    return set() if WINDOWS else {1} | {p.pid for p in table.values() if not MAC and p.name == "systemd" and p.ppid == 1}


# ---------------------------------------------------------------------------------------------------- judging
class Leftover(object):
    def __init__(self, root, main, kind, tree):
        self.root, self.main, self.kind, self.tree = root, main, kind, tree
        self.agent = None           # the agent that started it, as far as is known
        self.evidence, self.doubts = [], []
        self.ports, self.clients, self.cpu, self.memory = [], 0, 0.0, 0
        digest = hashlib.sha256(repr(root.birth).encode()).hexdigest()[:4]
        self.id = "%d-%s" % (root.pid, digest)      # (the pid alone may be another process's by the time it is typed)

    @property
    def certain(self):
        return not self.doubts


def find(table=None, own=None, jobs=(), now=None, min_age=None):
    """Every leftover, the certain ones first. own: pids never to list (this command and what it runs in);
    jobs: the pids and process groups of loadcap's running jobs."""
    table = processes() if table is None else table
    own = set(process_id.ancestors()) | {os.getpid()} if own is None else set(own)
    now, min_age = now or time.time(), MIN_AGE_S if min_age is None else min_age
    kids = children(table)
    agents, out = Agents(table, kids), []
    for root in orphans(table, kids):
        got = _recognise(root, kids)
        if got is None:
            continue
        tree = _tree(root, kids)
        pids = {p.pid for p in tree}
        if own & pids or set(jobs) & (pids | {_try(lambda p=p: os.getpgid(p.pid)) for p in tree}) or _on_purpose(root, tree):
            continue
        item = Leftover(root, got[0], got[1], tree)
        if agents.judge(item) and _weigh(item, agents, kids, now, min_age):
            out.append(item)
    return sorted(out, key=lambda i: (not i.certain, i.root.started or 0))


def _tree(root, kids, through=lambda p: True):
    """The process and what it has started, the nearest first; what is below one only if `through` says so."""
    out, todo = [], [root]
    while todo:
        p = todo.pop(0)
        if p not in out:
            out.append(p)
            todo += kids.get(p.pid, []) if through(p) else []
    return out


def _recognise(root, kids):
    """(process, kind) of the first program known by name, reached from the root only through programs that are there
    to start it. Below any other program it is that program's business: a process manager's, a container's, a script's."""
    reached = _tree(root, kids, lambda p: kinds.is_wrapper(p.argv) or (p is root and kinds.shell_script(p.argv)))
    for p in reached:
        k = kinds.kind(p.argv, p.exe)
        if k:
            return _behind_starter(p, k, kids), k
    return None


def _behind_starter(p, kind, kids):
    """Windows: the python.exe of a virtual environment, and a command that pip or uv installs there (uvicorn.exe), only start the real
    Python with the same words and wait for it. That one is the server; uv's starters have even let go of their input and output."""
    for _ in range(3 if WINDOWS else 0):
        same = [c for c in kids.get(p.pid, []) if kinds.is_python(c.argv) and c.argv[len(c.argv) - len(p.argv) + 1:] == p.argv[1:] and kinds.kind(c.argv, c.exe) == kind]
        if len(same) != 1:
            break
        p = same[0]
    return p


def _unknown(root, main, kids, ports):
    """The programs that would be ended too although we don't know them: beside a dev server, or instead of one in
    `npm start`. What a known program has started itself is its own business."""
    def starts_others(p):
        return kinds.is_wrapper(p.argv) or kinds.runs_dev_script(p.argv) or (kinds.shell_script(p.argv) and kids.get(p.pid))
    programs = [p for p in _tree(root, kids, starts_others) if not starts_others(p)]
    known = any(kinds.kind(p.argv, p.exe) for p in programs)
    out = [p for p in programs if not kinds.kind(p.argv, p.exe) and kinds.script(p.argv)[0] not in kinds.HARMLESS]
    # `npm run dev` -> `node server.js` with a port, `npx tsc` -> the program itself: that one is what is listed
    if len(out) == 1 and not known and (ports or not kinds.runs_dev_script(main.argv)):
        return []
    return out


def service_label(p):
    """The name launchd gave the service that this process belongs to, or None. (An app's children have "application...".)"""
    label = p.read_env().get("XPC_SERVICE_NAME", "0")
    return None if label == "0" or label.startswith("application.") else label


def _on_purpose(root, tree):
    """A service, something in an open terminal, or something that holds an agent, a multiplexer or loadcap."""
    for p in tree:
        if (kinds.agent(p.argv, p.exe) or kinds.is_multiplexer(p.argv, p.exe) or kinds.is_loadcap(p.argv)
                or p.read_env().get("LOADCAP_JOB_ID") or service_label(p) is not None):
            return True
    if root.session() == 1:                                 # started by launchd itself: a service, or an app that was opened
        return True
    if _try(root.unit, "one that can't be read") not in ("", _own_unit()):
        return True
    # a terminal whose shell is still there: its user sees it, and tmux and screen keep theirs open
    return any(p.in_open_terminal() for p in tree)


def _own_unit():
    """The service this command itself runs in (a terminal or an agent can be one): being in it too says nothing."""
    return _try(lambda: _unit_of("self"), "")


def _real(folder):
    return os.path.normcase(os.path.realpath(folder)) if folder else None


class Agents(object):
    """The agents that run now, and which process belonged to which."""

    def __init__(self, table, kids):
        self.table = table
        self.live = [(a, p) for p in table.values() for a in [
            kinds.agent(p.argv, p.exe) or ("cursor" if kinds.is_cursor_app(p.argv, p.exe) else None)] if a]
        below = [q for _, p in self.live for q in _tree(p, kids)]
        self.sessions = " ".join(w for _, p in self.live for w in p.argv)       # (claude --resume <session>)
        self.sessions += " ".join(q.read_env().get("CLAUDE_CODE_SESSION_ID", "") for q in below)
        self.folders = {_real(p.cwd()) for _, p in self.live}
        self.hidden, self.with_window = _hidden_agents(), _with_window()

    def in_same_folder(self, folder):
        """Does an agent work in this folder, above or below it? (It may have taken over from the one that ended.)"""
        folder = _real(folder)
        broad = {_real(os.path.expanduser("~"))} | {f for f in self.folders | {folder} if f and os.path.dirname(f) == f}   # (from there every folder is "below")
        for f in self.folders - {None}:
            if folder is None or f == folder or (f not in broad and folder.startswith(f + os.sep)) \
                    or (folder not in broad and f.startswith(folder + os.sep)):
                return True
        return False

    def judge(self, item):
        """Who started it, and has that agent ended? False: it is running, so its processes are nobody's leftovers."""
        env, pids = {}, set()
        for p in item.tree:
            got = p.read_env()
            env.update(got)
            if got.get("CLAUDE_PID", "").isdigit():
                pids.add((int(got["CLAUDE_PID"]), p.birth))
        names = {kinds.MARKERS[k] for k in env if k in kinds.MARKERS}
        item.agent = sorted(names)[0] if names else None
        session = env.get("CLAUDE_CODE_SESSION_ID")
        if session and session in self.sessions:
            return False
        for pid, birth in pids:
            now = self.table.get(pid)
            born = now.birth if now else process_id.birth(pid)
            if born is None and psutil.pid_exists(pid):         # (one that can't be read may be the agent)
                return False
            if born is not None and (born <= birth or (now and kinds.agent(now.argv, now.exe))):    # (else the pid was given out again)
                return False
        who = kinds.AGENT_NAMES.get(item.agent, item.agent)
        if not names:
            if item.kind != kinds.MCP:          # (only agents have MCP servers)
                item.doubts.append("nothing says that an agent started it")
        elif pids and names == {"claude"}:
            item.evidence.append("started by %s (process %s), which has ended" % (who, ", ".join(str(p) for p in sorted({p for p, _ in pids}))))
        elif item.kind in kinds.PIPED:      # (its own client is gone, whatever else runs: see _weigh)
            item.evidence.append("started by %s" % who)
        elif not any(a in names and (WINDOWS or p.birth <= item.root.birth) for a, p in self.live):   # (there a birth is the clock's time, which can be set back)
            item.evidence.append("started by %s; no %s%s still runs" % (who, who, "" if WINDOWS else " from that time"))
        elif WINDOWS:
            item.doubts.append("started by %s, and %s is open, maybe the same one" % (who, who))
        else:
            item.doubts.append("started by %s, and one that was running then still is" % who)
        return True


def _weigh(item, agents, kids, now, min_age):
    """The facts for the listing, and everything that speaks against "certain". False: somebody still uses it."""
    main, doubts = item.main, item.doubts
    item.evidence.insert(0, "the process that started it (%d) has ended" % item.root.ppid if WINDOWS else
                         "its parent has ended (now under %s)" % ("launchd" if MAC else "process %d" % item.root.ppid))
    loop = next((p for p in item.tree if kinds.restarts(p.argv)), None)
    if loop:
        item.evidence.append("process %d starts it again when it ends; both are ended together" % loop.pid)
    conns = [p.connections() for p in item.tree]
    item.ports = sorted({port for c in conns if c for port in c[0]})
    # (the tree's own connections to itself have both ends in it; they are counted too, which only makes it a "maybe")
    item.clients = sum(len(c[1]) for c in conns if c)
    if item.clients:
        doubts.append("%d open connection%s to its port" % (item.clients, "" if item.clients == 1 else "s"))
    elif None in conns:
        doubts.append("its connections can't be read")
    streams = main.streams()
    if not _weigh_streams(item, streams):
        return False
    hup = [p.ignores_hangup() for p in item.tree]
    if any(hup):
        doubts.append("it ignores the end of its terminal, as after nohup")
    elif None in hup:
        doubts.append("can't tell whether it was started with nohup")
    script = kinds.shell_script(item.root.argv)
    if script:
        doubts.append("a script runs it (%s)" % _printable(os.path.basename(script)))
    others = [_line(p.argv, p.cwd(), 80) for p in _unknown(item.root, main, kids, item.ports)]
    if others:
        doubts.append("this would be ended too: " + ", ".join(others[:3]) + (" and %d more" % (len(others) - 3) if others[3:] else ""))
    shown = [_line(p.argv, p.cwd(), 80) for p in item.tree if p.pid in agents.with_window]
    if shown:           # (a dev server can have opened an editor or the browser; it would end at once, with what isn't saved)
        doubts.append("it has an open window, which would be closed: " + ", ".join(shown[:3]) + (" and %d more" % (len(shown) - 3) if shown[3:] else ""))
    if streams.get(0) != "closed pipe" and agents.in_same_folder(main.cwd()):
        doubts.append("an agent is open in the same folder")
    if streams.get(0) != "closed pipe" and agents.hidden:
        doubts.append("an agent is open that can't be read (process %d), maybe started as administrator" % agents.hidden[0])
    if item.root.started is None or now - item.root.started < min_age:
        doubts.append("it started less than %d minutes ago" % round(min_age / 60))
    if not WINDOWS and _init_name() not in INITS:
        doubts.append("process 1 is no system's init here, so it may be the parent")
    return True


def _weigh_streams(item, streams):
    """What its input and output say. False: somebody still holds the other end of the pipe it works through."""
    doubts, out = item.doubts, streams.get(1)
    if item.kind in kinds.PIPED:
        if streams.get(0) == "pipe":        # (whoever started it has ended, and has passed it on)
            return False
        if streams.get(0) == "closed pipe":
            item.evidence.append("its client is gone: the pipe it reads from is closed at the other end")
            if item.ports:
                doubts.append("it also listens on a port")
        else:
            doubts.append("it is a server of its own, not tied to one client" if item.kind == kinds.MCP else
                          "it doesn't read from a pipe, so it can't be told whom it works for")
    elif item.kind == kinds.BROWSER:        # (what drives a browser often starts it with no output, so that is no sign)
        argv, exe = item.main.argv, item.main.exe or ""
        if not (kinds.has_option(argv, "--headless", "-headless") or "headless" in exe.lower() or
                kinds.words(argv)[0].rsplit("/", 1)[-1].startswith("agent-browser")):
            doubts.append("it has a window")
    elif out is None:
        doubts.append("can't tell where its output goes")
    elif out == "terminal" and WINDOWS:
        doubts.append("it prints to a console of its own, maybe an open window, as after Start-Process, so it may be meant to stay")
    elif out not in ("pipe", "closed pipe", "terminal") and not AGENTS_FILE.search(out):
        doubts.append("its output was sent to %s, so it may be meant to stay" % ("/dev/null" if out == "null" else _printable(os.path.basename(out))))
    return True


def _init_name():
    if MAC:
        return "launchd"
    try:
        with open("/proc/1/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------------------------------- showing
def measure(items):
    """Processor use now and memory, for the listing."""
    def cpu(item):
        return sum(_try(lambda: p.ps.cpu_percent(None), 0.0) for p in item.tree)
    for i in items:
        cpu(i)              # (psutil counts from one call to the next)
    if items:
        time.sleep(0.3)
    for i in items:
        i.cpu, i.memory = cpu(i), sum(p.memory() or 0 for p in i.tree)


def command(argv):
    """The command line without the credentials in it (credentials.py). Its paths stay: it is shown to the
    user of this machine only, who has to recognise it."""
    return without_credentials(kinds.words(argv), (lambda w: subprocess.list2cmdline([w])) if WINDOWS else shlex.quote)


def _home(path):
    home, path = os.path.expanduser("~"), _printable(path or "")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def _short(argv, folder):
    """For one line on the screen: the program without its folder, and paths in its own folder from there."""
    argv = kinds.as_typed(argv)
    argv = [system.program_name(os.path.basename(w)) if i == 0 else w for i, w in enumerate(argv)]
    return [w[len(folder) + 1:] if folder and folder != "/" and os.path.normcase(w).startswith(os.path.normcase(folder) + os.sep) else w for w in argv]


def _line(argv, folder, width=150):
    text = command(_short(argv, folder))
    return text if len(text) <= width else text[:width - 3] + "..."


def _age(seconds):
    return run_wait.ago(seconds) if seconds >= 60 else "0 min"


def record(item):
    age = time.time() - item.root.started if item.root.started else None
    return {"id": item.id, "pid": item.root.pid, "kind": item.kind, "certain": item.certain, "command": command(item.main.argv),
            "folder": item.main.cwd(), "ports": item.ports, "connections": item.clients, "agent": item.agent,
            "age_s": None if age is None else round(age), "cpu_pct": round(item.cpu, 1),
            "memory_mb": round(item.memory / 1048576), "pids": [p.pid for p in item.tree],
            "evidence": item.evidence, "doubts": item.doubts}


def lines(item):
    r = record(item)
    head = [r["id"].ljust(11), r["kind"].ljust(16), "up %s" % ("?" if r["age_s"] is None else _age(r["age_s"])),
            "CPU %.0f%%" % r["cpu_pct"], "%.1f GB" % (r["memory_mb"] / 1024) if r["memory_mb"] >= 1000 else "%d MB" % r["memory_mb"]]
    if r["ports"]:
        head.append("port " + ", ".join(str(p) for p in r["ports"][:6]))
    if len(r["pids"]) > 1:
        head.append("%d processes" % len(r["pids"]))
    out = ["  " + "  ".join(head), "      " + _line(item.main.argv, r["folder"])]
    if r["folder"]:
        out.append("      in " + _home(r["folder"]))
    out.append("      " + "; ".join(r["evidence"]))
    if r["doubts"]:
        out.append("      only maybe: " + "; ".join(r["doubts"]))
    return out


def show(items):
    sure, maybe = [i for i in items if i.certain], [i for i in items if not i.certain]
    if not items:
        print("Nothing left over: no dev server, headless browser, test run, type checker or MCP server without a parent.")
    if sure:
        print("Left over: the agent has ended, and nothing shows that they are still needed")
        for i in sure:
            print("\n".join(lines(i)))
        print("End them: loadcap leftovers --stop   (or only some: --stop ID ...)")
    if maybe:
        print(("\n" if sure else "") + "Maybe left over: look first, then end one with loadcap leftovers --stop ID")
        for i in maybe:
            print("\n".join(lines(i)))


# ---------------------------------------------------------------------------------------------------- stopping
class Stopping(object):
    """Ends one leftover. This is the only place in it that sends signals, and only to processes that are still the
    ones that were listed (pid and birth, looked at again right before each signal)."""

    def __init__(self, item):
        self.item = item
        self.births = {p.pid: p.birth for p in item.tree}
        self.safe = set(process_id.ancestors()) | {0, 1, os.getpid()}
        self.groups = set()
        for pid in self.births:
            group = _try(lambda: os.getpgid(pid))
            if group and group > 1 and group != os.getpgrp() and self._only_ours(group):
                self.groups.add(group)

    def _only_ours(self, group):
        """Every process of the group belongs to this leftover."""
        members = core_procs.group_members(group)
        return bool(members) and all(m in self.births and self._same(m) for m in members)

    def _same(self, pid):
        return pid not in self.safe and not process_id.is_gone(pid, self.births[pid]) and process_id.birth(pid) == self.births[pid]

    def left(self):
        """The processes of it that still run, also ones it has started since in its own groups."""
        out = {pid for pid in self.births if self._same(pid)}
        for group in self.groups:
            members = core_procs.group_members(group) or []
            if any(m in out for m in members):          # (still the same group: one of the listed ones is in it)
                for m in members:
                    if m not in self.births and process_id.birth(m) is not None and m not in self.safe:
                        self.births[m] = process_id.birth(m)
                        out.add(m)
        return sorted(out)

    def send(self, sig):
        left = set(self.left())
        for group in sorted(self.groups):
            if left and self._only_ours(group):
                left -= {m for m in core_procs.group_members(group) or []}
                self._send(os.killpg, group, sig)
        for pid in sorted(left):
            if self._same(pid):
                self._send(os.kill, pid, sig)

    def let_go(self):
        """(Only Windows holds something.)"""

    @staticmethod
    def _send(how, target, sig):
        try:
            how(target, sig)
            if sig == signal.SIGTERM:
                how(target, signal.SIGCONT)     # (a stopped process gets the signal only when it goes on)
        except OSError:                         # gone meanwhile; whether it is shows in left()
            pass


class WindowsStopping(Stopping):
    """The same on Windows, where a program can't be asked: it ends at once. Each process is held first and looked at after that: as long as
    it is held, its number is given to no other."""

    def __init__(self, item):
        self.item, self.births, self.held = item, {}, {}
        self.safe = set(process_id.ancestors()) | {0, 4, os.getpid()}
        for p in item.tree:                 # (the nearest to the root first: what starts another again ends before that)
            self._hold(p.pid, p.birth)

    def _hold(self, pid, birth):
        self.births[pid] = birth
        handle = win.hold(pid)
        if handle and self._same(pid):
            self.held[pid] = handle
        elif handle:
            win.let_go(handle)

    def left(self):
        return sorted(pid for pid in self.births if (not win.has_ended(self.held[pid]) if pid in self.held else self._same(pid)))

    def send(self, _sig):
        new = list(self.held)
        while new:
            for pid in new:
                win.end(self.held[pid])
            end = time.monotonic() + KILL_WAIT_S        # (it ends a moment later, and may still start one until then)
            while not all(win.has_ended(self.held[pid]) for pid in new) and time.monotonic() < end:
                time.sleep(0.01)
            new = self._started_since()

    def _started_since(self):
        """What the held ones have started after they were listed is theirs too. -> the pids that are held now"""
        before = set(self.births)
        for p in _every_windows():
            born = process_id.birth(p.pid) if p.pid not in before and _try(p.ppid) in self.held else None
            if born is not None and born >= self.births[p.ppid()] and _try(p.name, "").lower() not in win.CONSOLE_HOSTS:
                self._hold(p.pid, born)
        return [pid for pid in self.held if pid not in before]

    def let_go(self):
        for pid in list(self.held):
            win.let_go(self.held.pop(pid))


def _wait(all_, seconds):
    end = time.monotonic() + seconds
    while any(s.left() for s in all_) and time.monotonic() < end:
        time.sleep(0.1)


def stop(items):
    """Ends them, politely first. -> [{id, result: "ended" | "killed" | "still running", pids: what is left}]"""
    all_ = [(WindowsStopping if WINDOWS else Stopping)(i) for i in items]
    for s in all_:
        s.send(signal.SIGTERM)
    _wait(all_, TERM_WAIT_S)
    deaf = [s for s in all_ if s.left()] if not WINDOWS else []
    for s in deaf:
        s.send(signal.SIGKILL)
    _wait(deaf, KILL_WAIT_S)
    out = []
    for s in all_:
        left = s.left()
        out.append({"id": s.item.id, "result": "still running" if left else "killed" if s in deaf else "ended", "pids": left})
        s.let_go()
    return out


WORDS = {"ended": "ended", "killed": "ended by force (it did not react to SIGTERM)", "still running": "STILL RUNNING",
         "changed": "left alone: it is gone, or no longer what was listed"}


def main(args, jobs=lambda: (), unwaited=lambda: ()):
    """`loadcap leftovers`. args.stop: None (list), [] (every certain one) or ids. jobs: gives the pids of loadcap's jobs,
    unwaited: those jobs that nobody waits for any more (core/unwaited.py). They are only named, never stopped here."""
    from . import leftover_restarts as restarts
    table, busy = processes(), jobs()
    items = find(table, jobs=busy)
    if args.stop is None:
        measure(items)
        comes_back = restarts.find(table, items, busy, own=set(process_id.ancestors()) | {os.getpid()})
        if args.json:
            print(json.dumps({"leftovers": [record(i) for i in items], "restarted": [restarts.record(r) for r in comes_back],
                              "jobs": [{k: j.get(k) for k in ("id", "label", "unwaited")} for j in unwaited()]}, indent=2))
        else:
            show(items)
            restarts.show(comes_back)
            for j in unwaited():
                print("loadcap job %s '%s': %s" % (j["id"], run_wait.plain(j["label"], 60), run_wait.unwaited(j["unwaited"], j["id"])))
        return 0
    known = {i.id: i for i in items}
    unknown = [x for x in args.stop if x not in known]
    if unknown:
        print("loadcap leftovers: not in the list: %s (ids look like 4821-3fa1; run `loadcap leftovers` again)" % ", ".join(unknown),
              file=sys.stderr)
        for r in restarts.find(table, items, busy):
            if str(r.proc.pid) in unknown:
                print("loadcap leftovers: %d is not ended, because it would come back: %s" % (r.proc.pid, restarts.reason(r)), file=sys.stderr)
        return 2
    chosen = [known[x] for x in dict.fromkeys(args.stop)] if args.stop else [i for i in items if i.certain]
    if chosen and not args.yes:
        if args.json or not _somebody_there():
            print("loadcap leftovers: nothing was stopped: there is nobody to ask here, so add --yes", file=sys.stderr)
            return 2
        if not _asked(chosen):
            print("Nothing was stopped.")
            return 0
    results = _end(chosen, args.stop, jobs) if chosen else []
    if args.json:
        print(json.dumps({"stopped": results}, indent=2))
    elif not chosen:
        print("Nothing is certainly left over, so nothing was stopped. `loadcap leftovers` lists the doubtful ones.")
    else:
        for r in results:
            _show_result(r, known[r["id"]].main.argv)
    return 1 if any(r["result"] in ("still running", "changed") or r.get("again") for r in results) else 0


def _somebody_there():
    return system.typed_in() if WINDOWS else sys.stdin.isatty()         # (there isatty() says yes to NUL too)


def _asked(chosen):
    measure(chosen)
    for i in chosen:
        print("\n".join(lines(i)))
    if WINDOWS:
        print("Windows can't ask a program to end, so it ends at once, and what it hasn't saved is lost.")
    return input("End %s? [y/N] " % ("this one" if len(chosen) == 1 else "these %d" % len(chosen))).strip().lower() in ("y", "yes")


def _end(chosen, by_id, jobs):
    """-> what stop() says of each, with its kind, command and folder. Time has passed since the listing, so everything is judged
    again, and what is no longer the same is left alone. `again`: its command runs again as this process, which `by` started."""
    from . import leftover_restarts as restarts
    shown = {i.id: record(i) for i in chosen}       # (while it runs: its folder can't be read afterward)
    before = processes()
    now = {i.id: i for i in find(before, jobs=jobs())}
    ready = {i.id: now[i.id] for i in chosen if i.id in now and (by_id or now[i.id].certain)}
    runs = {i: (r.main.argv, r.main.cwd()) for i, r in ready.items()}      # (its command can be another process by now than in the listing)
    results = stop(list(ready.values()))
    ended = [r for r in results if r["result"] != "still running"]
    if ended:
        time.sleep(restarts.AGAIN_S)
        after = processes()
        for r in ended:
            p = restarts.again(*runs[r["id"]], before, after)
            if p:
                by = restarts.starter(p, after)
                r.update(again=p.pid, by=restarts.name(by) if by else None)
    results += [{"id": i.id, "result": "changed", "pids": []} for i in chosen if i.id not in ready]
    for r in results:
        r.update({k: shown[r["id"]][k] for k in ("kind", "command", "folder")})
    return results


def _show_result(r, argv):
    print("%s  %s%s" % (r["id"].ljust(11), WORDS[r["result"]], ": process %s" % ", ".join(str(p) for p in r["pids"]) if r["pids"] else ""))
    print("             %s: %s%s" % (r["kind"], _line(argv, r["folder"]), ", in " + _home(r["folder"]) if r["folder"] else ""))
    if r.get("again"):
        print("             but the same command runs again as process %d, %s" % (
            r["again"], "started by %s" % r["by"] if r["by"] else "and what started it has ended already"))
