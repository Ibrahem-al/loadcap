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
from . import process_id
from .core import procs as core_procs
from .core import scrub

MAC = sys.platform == "darwin"
MIN_AGE_S = 600.0           # younger: its agent may be restarting right now
TERM_WAIT_S, KILL_WAIT_S = 8.0, 3.0
INITS = {"launchd", "systemd", "init", "openrc-init", "runit"}
ERRORS = core_procs.PROC_ERRORS + (ValueError, IndexError, AttributeError, KeyError)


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
        self.argv = _try(p.cmdline, [])
        self.exe = _try(p.exe, "")
        self.started = _try(p.create_time)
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
        return _try(self.ps.terminal)

    def in_open_terminal(self):
        """The first process of the terminal's session still runs. In macOS's Terminal that is `login`, which is root's."""
        return bool(self.terminal()) and (self.session() is None or psutil.pid_exists(self.session()))

    def unit(self):
        """Linux: the systemd service it belongs to, or ""."""
        if MAC:
            return ""
        with open("/proc/%d/cgroup" % self.pid) as f:
            return _unit(f.read())

    def ignores_hangup(self):
        """Started with nohup (or it ignores the signal itself). None: can't tell."""
        return _try(lambda: _ignores_hangup(self.pid))

    def streams(self):
        return _streams(self.pid)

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
        if MAC:
            return core_procs.proc_footprint(self.pid) or 0
        return _try(lambda: self.ps.memory_full_info().pss) or _try(lambda: self.ps.memory_info().rss, 0)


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


def _streams(pid):
    """What standard input and output are: {0: ..., 1: ...} with "pipe", "closed pipe" (nobody is left at its other
    end), "terminal", "null" or a file's path."""
    out = {}
    if not MAC:
        for fd in (0, 1):
            path = _try(lambda: os.readlink("/proc/%d/fd/%d" % (pid, fd)))
            if path and path.startswith(("pipe:", "socket:")):
                out[fd] = "closed pipe" if fd == 0 and _other_end_closed(path) else "pipe"
            elif path:
                out[fd] = "null" if path == "/dev/null" else "terminal" if path.startswith(("/dev/pts/", "/dev/tty")) else path
        return out
    try:
        text = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-w", "-a", "-p", str(pid), "-d", "0,1", "-F", "ftn"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return out
    fd = typ = None
    for line in text.splitlines():
        if line[:1] == "f":
            fd = int(line[1:]) if line[1:].isdigit() else None
        elif line[:1] == "t":
            typ = line[1:]
        elif line[:1] == "n" and fd is not None:
            name = line[1:]
            out[fd] = (("closed pipe" if name in ("", "->(none)") else "pipe") if typ in ("PIPE", "unix") else "null" if name == "/dev/null"
                       else "terminal" if name.startswith("/dev/tty") else name)
    return out


def _other_end_closed(link):
    """Linux: has everybody closed the other end of this "pipe:[inode]" or "socket:[inode]" (a socket pair)?"""
    inode = link.split("[")[1].rstrip("]")
    if link.startswith("socket:"):
        try:
            text = subprocess.run(["ss", "-xnaH"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.decode()
        except (OSError, subprocess.SubprocessError):
            return False
        # ... "<local path or *> <its inode> <peer path or *> <the peer's inode, 0 when it is closed>"
        return any(w[-3] == inode and w[-1] == "0" for w in (line.split() for line in text.splitlines()) if len(w) >= 8)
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


def adopters(table):
    """The pids that take in processes whose parent has ended: pid 1 and, on Linux, the user's own systemd."""
    return {1} | {p.pid for p in table.values() if not MAC and p.name == "systemd" and p.ppid == 1}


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
    jobs: pids and process groups of
    loadcap's running jobs."""
    table = processes() if table is None else table
    own = set(process_id.ancestors()) | {os.getpid()} if own is None else set(own)
    now, min_age = now or time.time(), MIN_AGE_S if min_age is None else min_age
    kids = {}
    for p in table.values():
        kids.setdefault(p.ppid, []).append(p)
    agents = Agents(table, kids)
    out = []
    for root in [p for a in adopters(table) for p in kids.get(a, [])]:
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


def _tree(root, kids):
    out, todo = [], [root]
    while todo:
        p = todo.pop(0)
        if p not in out:
            out.append(p)
            todo.extend(kids.get(p.pid, []))
    return out


def _recognise(root, kids):
    """(process, kind) of the first program known by name, reached from the root only through programs that are there
    to start it. Below any other program it is that program's business: a process manager's, a container's, a script's."""
    todo = [root]
    while todo:
        p = todo.pop(0)
        k = kinds.kind(p.argv, p.exe)
        if k:
            return p, k
        if kinds.is_wrapper(p.argv) or (p is root and kinds.shell_script(p.argv)):
            todo.extend(kids.get(p.pid, []))
    return None


def _unknown(root, main, kids, ports):
    """The programs that would be ended too although we don't know them: beside a dev server, or instead of one in
    `npm start`. What a known program has started itself is its own business."""
    out, known, todo = [], False, [root]
    while todo:
        p = todo.pop(0)
        if kinds.is_wrapper(p.argv) or kinds.runs_dev_script(p.argv) or (kinds.shell_script(p.argv) and kids.get(p.pid)):
            todo.extend(kids.get(p.pid, []))
        elif kinds.kind(p.argv, p.exe):
            known = True
        elif kinds.script(p.argv)[0] not in kinds.HARMLESS:
            out.append(p)
    # `npm run dev` -> `node server.js` with a port, `npx tsc` -> the program itself: that one is what is listed
    if len(out) == 1 and not known and (ports or not kinds.runs_dev_script(main.argv)):
        return []
    return out


def _on_purpose(root, tree):
    """A service, something in an open terminal, or something that holds an agent, a multiplexer or loadcap."""
    for p in tree:
        env = p.read_env()
        if (kinds.agent(p.argv, p.exe) or kinds.is_multiplexer(p.argv, p.exe) or kinds.is_loadcap(p.argv)
                or env.get("LOADCAP_JOB_ID")):
            return True
        service = env.get("XPC_SERVICE_NAME", "0")          # (launchd's label; an app's children have "application...")
        if service != "0" and not service.startswith("application."):
            return True
    if root.session() == 1:                                 # started by launchd itself: a service, or an app that was opened
        return True
    try:
        unit = root.unit()
    except ERRORS:
        return True
    if unit and unit != _own_unit():
        return True
    # a terminal whose shell is still there: its user sees it, and tmux and screen keep theirs open
    return any(p.in_open_terminal() for p in tree)


def _own_unit():
    """The service this command itself runs in (a terminal or an agent can be one): being in it too says nothing."""
    if MAC:
        return ""
    try:
        with open("/proc/self/cgroup") as f:
            return _unit(f.read())
    except OSError:
        return ""


def _real(folder):
    return os.path.realpath(folder) if folder else None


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

    def in_same_folder(self, folder):
        """Does an agent work in this folder, above or below it? (It may have taken over from the one that ended.)"""
        folder = _real(folder)
        broad = {"/", _real(os.path.expanduser("~"))}       # (from there every folder is "below")
        for f in self.folders - {None}:
            if folder is None or f == folder or (f not in broad and folder.startswith(f + "/")) \
                    or (folder not in broad and f.startswith(folder + "/")):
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
            if born is None:
                alive = psutil.pid_exists(pid)          # (one that can't be read may be the agent)
            else:                                       # (a later birth: the pid was given out again)
                alive = born <= birth or bool(now and kinds.agent(now.argv, now.exe))
            if alive:
                return False
        older = [p for a, p in self.live if a in names and p.birth <= item.root.birth]
        who = kinds.AGENT_NAMES.get(item.agent, item.agent)
        if not names:
            if item.kind != kinds.MCP:
                item.doubts.append("nothing says that an agent started it")
        elif pids and names == {"claude"}:
            item.evidence.append("started by %s (process %s), which has ended" % (who, ", ".join(str(p) for p, _ in sorted(pids))))
        elif item.kind == kinds.MCP:        # (its own client is gone, whatever else runs: see _weigh)
            item.evidence.append("started by %s" % who)
        elif not older:
            item.evidence.append("started by %s; no %s from that time still runs" % (who, who))
        else:
            item.doubts.append("started by %s, and one that was running then still is" % who)
        return True


def _weigh(item, agents, kids, now, min_age):
    """The facts for the listing, and everything that speaks against "certain". False: somebody still uses it."""
    main, doubts = item.main, item.doubts
    item.evidence.insert(0, "its parent has ended (now under %s)" % ("launchd" if MAC else "process %d" % item.root.ppid))
    ports, clients, unread = set(), [], False
    for p in item.tree:
        got = p.connections()
        unread = unread or got is None
        ports |= got[0] if got else set()
        clients += got[1] if got else []
    item.ports = sorted(ports)
    # (the tree's own connections to itself have both ends in it; they are counted too, which only makes it a "maybe")
    item.clients = len(clients)
    if clients:
        doubts.append("%d open connection%s to its port" % (len(clients), "" if len(clients) == 1 else "s"))
    elif unread:
        doubts.append("its connections can't be read")
    streams = main.streams()
    out = streams.get(1)
    if item.kind == kinds.MCP:
        if streams.get(0) == "pipe":        # (whoever started it has ended, and has passed it on)
            return False
        if streams.get(0) == "closed pipe":
            item.evidence.append("its client is gone: the pipe it reads from is closed at the other end")
            if ports:
                doubts.append("it also listens on a port")
        else:
            doubts.append("it is a server of its own, not tied to one client")
    elif item.kind != kinds.BROWSER:        # (what drives a browser often starts it with no output)
        if out is None:
            doubts.append("can't tell where its output goes")
        elif out == "null" or not (out in ("pipe", "closed pipe", "terminal") or _agents_file(out)):
            doubts.append("its output was sent to %s, so it may be meant to stay"
                          % ("/dev/null" if out == "null" else os.path.basename(out)))
    elif not kinds.has_option(main.argv, "--headless", "-headless") and "headless" not in (main.exe or "").lower():
        if not kinds.words(main.argv)[0].rsplit("/", 1)[-1].startswith("agent-browser"):
            doubts.append("it has a window")
    hup = [p.ignores_hangup() for p in item.tree]
    if any(hup):
        doubts.append("it ignores the end of its terminal, as after nohup")
    elif None in hup:
        doubts.append("can't tell whether it was started with nohup")
    script = kinds.shell_script(item.root.argv)
    if script:
        doubts.append("a script runs it (%s)" % os.path.basename(script))
    others = [_line(p.argv, p.cwd(), 80) for p in _unknown(item.root, main, kids, ports)]
    if others:
        doubts.append("this would be ended too: " + ", ".join(others[:3]) + (" and %d more" % (len(others) - 3) if others[3:] else ""))
    if streams.get(0) != "closed pipe" and agents.in_same_folder(main.cwd()):
        doubts.append("an agent is open in the same folder")
    if item.root.started is None or now - item.root.started < min_age:
        doubts.append("it started less than %d minutes ago" % round(min_age / 60))
    if _init_name() not in INITS:
        doubts.append("process 1 is no system's init here, so it may be the parent")
    return True


def _agents_file(path):
    """Claude Code sends what its background commands print to a file of its own."""
    return bool(re.search(r"/claude-\d+/.*/tasks/[^/]+\.output(?: \(deleted\))?$", path))


def _init_name():
    if MAC:
        return "launchd"
    try:
        with open("/proc/1/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------------------------------- showing
def measure(items, wait=0.3):
    """Processor use now and memory, for the listing."""
    for final in (False, True):
        for i in items:
            use = [_try(lambda p=p: p.ps.cpu_percent(None), 0.0) for p in i.tree]
            if final:
                i.cpu, i.memory = sum(use), sum(p.memory() or 0 for p in i.tree)
        if not final and items:
            time.sleep(wait)


_SECRET_NAME = r"[\w-]*(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|credentials?|auth)[\w-]*"
_SECRET_OPTION = re.compile(r"(?i)--?%s$" % _SECRET_NAME)
_SECRET_VALUE = re.compile(r"(?i)((?:^|\s|--?)%s=)\S+" % _SECRET_NAME)


def command(argv):
    """The command line without the credentials in it (the rules of core/scrub.py). Its paths stay: it is shown to the
    user of this machine only, who has to recognise it."""
    out, secret = [], False
    for w in kinds.words(argv):
        out.append("[secret]" if secret and not w.startswith("-") else w)
        secret = bool(_SECRET_OPTION.match(w))
    text = _SECRET_VALUE.sub(r"\1[secret]", " ".join(w if w == "[secret]" else shlex.quote(w) for w in out))
    text = scrub._URL_ANY_RE.sub(scrub._url_sub, scrub._WEBHOOK_RE.sub("[secret]", scrub._USERINFO_RE.sub(r"\1[secret]@", text)))
    text = scrub._AUTH_HEADER_RE.sub(r"\1: [secret]", text)
    text = scrub._COOKIE_HEADER_RE.sub(r"\1: [secret]", text)
    text = scrub._BEARER_RE.sub(r"\1 [secret]", text)
    for rx in (scrub._JWT_RE, scrub._PREFIX_RE, scrub._HEX_RE):
        text = rx.sub("[secret]", text)
    text = scrub._OPAQUE_RE.sub(scrub._opaque, scrub._KEYVAL_RE.sub(r"\1=[secret]", text))
    return "".join(c if c.isprintable() else "?" for c in text)     # (nothing in it may steer the terminal)


def _home(path):
    home = os.path.expanduser("~")
    path = "".join(c if c.isprintable() else "?" for c in path or "")
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


def _short(argv, folder):
    """For one line on the screen: the program without its folder, and paths in its own folder from there."""
    argv = kinds.words(argv)
    argv = [os.path.basename(w) if i == 0 else w for i, w in enumerate(argv)]
    return [w[len(folder) + 1:] if folder and folder != "/" and w.startswith(folder + "/") else w for w in argv]


def _line(argv, folder, width=150):
    text = command(_short(argv, folder))
    return text if len(text) <= width else text[:width - 3] + "..."


def _age(seconds):
    m = int(seconds // 60)
    return "%d min" % m if m < 60 else "%d h %d min" % (m // 60, m % 60) if m < 1440 else "%d d %d h" % (m // 1440, m % 1440 // 60)


def record(item, now=None):
    age = (now or time.time()) - item.root.started if item.root.started else None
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
        self.forced = False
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

    @staticmethod
    def _send(how, target, sig):
        try:
            how(target, sig)
            if sig == signal.SIGTERM:
                how(target, signal.SIGCONT)     # (a stopped process gets the signal only when it goes on)
        except OSError:                         # gone meanwhile; whether it is shows in left()
            pass


def _wait(all_, seconds):
    end = time.monotonic() + seconds
    while any(s.left() for s in all_) and time.monotonic() < end:
        time.sleep(0.1)


def stop(items):
    """Ends them, politely first. -> [{id, result: "ended" | "killed" | "still running", pids: what is left}]"""
    all_ = [Stopping(i) for i in items]
    for s in all_:
        s.send(signal.SIGTERM)
    _wait(all_, TERM_WAIT_S)
    for s in all_:
        if s.left():
            s.forced = True
            s.send(signal.SIGKILL)
    _wait([s for s in all_ if s.forced], KILL_WAIT_S)
    out = []
    for s in all_:
        left = s.left()
        out.append({"id": s.item.id, "result": "still running" if left else "killed" if s.forced else "ended", "pids": left})
    return out


WORDS = {"ended": "ended", "killed": "ended by force (it did not react to SIGTERM)", "still running": "STILL RUNNING",
         "changed": "left alone: it is gone, or no longer what was listed"}


def main(args, jobs=lambda: ()):
    """`loadcap leftovers`. args.stop: None (list), [] (every certain one) or ids. jobs: gives the pids of loadcap's jobs."""
    items = find(jobs=jobs())
    if args.stop is None:
        measure(items)
        if args.json:
            print(json.dumps({"leftovers": [record(i) for i in items]}, indent=2))
        else:
            show(items)
        return 0
    known = {i.id: i for i in items}
    unknown = [x for x in args.stop if x not in known]
    if unknown:
        print("loadcap leftovers: not in the list: %s (ids look like 4821-3fa1; run `loadcap leftovers` again)" % ", ".join(unknown),
              file=sys.stderr)
        return 2
    chosen = [known[x] for x in dict.fromkeys(args.stop)] if args.stop else [i for i in items if i.certain]
    if chosen and not args.yes:
        if args.json or not sys.stdin.isatty():
            print("loadcap leftovers: nothing was stopped: there is nobody to ask here, so add --yes", file=sys.stderr)
            return 2
        measure(chosen)
        for i in chosen:
            print("\n".join(lines(i)))
        if input("End %s? [y/N] " % ("this one" if len(chosen) == 1 else "these %d" % len(chosen))).strip().lower() not in ("y", "yes"):
            print("Nothing was stopped.")
            return 0
    # Time has passed since the listing. Everything is judged again, and what is no longer the same is left alone.
    again = {i.id: i for i in find(jobs=jobs())} if chosen else {}
    ready = [again[i.id] for i in chosen if i.id in again and (args.stop or again[i.id].certain)]
    results = stop(ready) + [{"id": i.id, "result": "changed", "pids": []} for i in chosen if i.id not in {r.id for r in ready}]
    if args.json:
        print(json.dumps({"stopped": results}, indent=2))
    elif not chosen:
        print("Nothing is certainly left over, so nothing was stopped. `loadcap leftovers` lists the doubtful ones.")
    else:
        for r in results:
            print("%s  %s%s" % (r["id"].ljust(11), WORDS[r["result"]],
                                ": process %s" % ", ".join(str(p) for p in r["pids"]) if r["pids"] else ""))
    return 1 if any(r["result"] in ("still running", "changed") for r in results) else 0
