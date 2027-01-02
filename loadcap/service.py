"""Starting and stopping the coordinator, and the background service that keeps it running.

macOS: a launchd user agent (~/Library/LaunchAgents/dev.loadcap.coordinator.plist).
Linux: a systemd user unit (~/.config/systemd/user/loadcap.service), when systemd is there.
Neither needs root. Without a service, `start()` launches the coordinator as a detached process.
"""
import errno
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from . import run_ci, run_wait, system

LABEL = "dev.loadcap.coordinator"
UNIT = "loadcap.service"
DEFAULT_PORT = 7777


def home():
    return os.path.abspath(os.path.expanduser(os.environ.get("LOADCAP_HOME") or "~/.loadcap"))


def make_home():
    """The data folder, for this user alone: the database, the logs of jobs and the shims are in it, and the home folder around it
    can often be read by others. One that LOADCAP_HOME names and that was there before keeps its rights: it may have other uses."""
    system.private_folder(home())
    if os.name != "nt" and home() == os.path.expanduser("~/.loadcap"):
        st = os.stat(home())
        if st.st_mode & 0o077 and st.st_uid == os.getuid():     # (made by a version before 0.6.0)
            os.chmod(home(), st.st_mode & 0o700)


def port():
    given = os.environ.get("LOADCAP_PORT") or DEFAULT_PORT
    try:
        n = int(given)
    except ValueError:
        n = 0
    if not 0 < n < 65536:
        raise ValueError("LOADCAP_PORT must be a port number from 1 to 65535 (it is %r)" % given)
    return n


def url():
    given = os.environ.get("LOADCAP_URL", "")
    if given and not given.startswith(("http://", "https://")):
        raise ValueError("LOADCAP_URL must begin with http:// or https:// (it is %r)" % given)
    return given.rstrip("/") or "http://127.0.0.1:%d" % port()


def is_mac():
    return sys.platform == "darwin"


def plist_path():
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", LABEL + ".plist")


def unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "systemd", "user", UNIT)


def _on_this_machine(host):
    return host in ("localhost", "::1") or host.startswith("127.")


CONNECT_S = 0.1


def connect(address, timeout, source=None):
    """socket.create_connection, but on Windows it is known soon that nobody listens on a port of this machine. Windows itself asks
    again and again, for 2 s, before it says so. Where a program does listen, Windows takes the connection at once, however busy the
    program or the machine is, until 200 wait. So only that gets the short limit, and a port that has its program all of `timeout`."""
    if not system.WINDOWS or not _on_this_machine(address[0] or ""):
        return socket.create_connection(address, timeout, source)
    try:
        s = socket.create_connection(address, min(timeout, CONNECT_S), source)
    except socket.timeout:
        if not _listens(address[1]):
            raise ConnectionRefusedError(errno.ECONNREFUSED, "nobody listens there")
        return socket.create_connection(address, timeout, source)
    s.settimeout(timeout)
    return s


def _listens(port):
    """Does a program listen on this port, as Windows' own list says? (In doubt it does: a job must not run past the queue.)"""
    try:
        import psutil
        return any(c.laddr.port == port for c in psutil.net_connections("tcp") if c.status == psutil.CONN_LISTEN)
    except Exception:
        return True


def _connection(host, **how):
    c = http.client.HTTPConnection(host, **how)
    c._create_connection = connect
    return c


class _Handler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_connection, req)


class _Https(getattr(urllib.request, "HTTPSHandler", urllib.request.BaseHandler)):
    """The one of urllib reads the computer's certificates as soon as it is made (Python 3.12 and newer), which cost every `loadcap run`
    3 ms. The coordinator on this machine speaks http, so here that waits until somebody has named an https address."""

    def __init__(self):
        urllib.request.AbstractHTTPHandler.__init__(self)

    def https_open(self, req):
        return urllib.request.HTTPSHandler().https_open(req)


_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Handler, *[_Https] * hasattr(urllib.request, "HTTPSHandler"))


def urlopen(req, timeout):
    """urllib's urlopen, except that a request to this machine never goes to a proxy (http_proxy, or the one
    set in macOS): a proxy cannot reach our loopback address, so loadcap would look as if it were down."""
    host = urllib.parse.urlsplit(req if isinstance(req, str) else req.full_url).hostname or ""
    return (_direct.open if _on_this_machine(host) else urllib.request.urlopen)(req, timeout=timeout)


def healthy(timeout=1.0):
    try:
        with urlopen(url() + "/health", timeout=timeout) as r:
            return r.read().decode().strip() == "ok"
    except Exception:
        return False


def wait_healthy(seconds, until=lambda: False):
    """Wait for /health; until() -> True means there is nothing left to wait for."""
    t0 = time.monotonic()       # (the clock may be set back meanwhile)
    while time.monotonic() - t0 < seconds:
        over = until()
        if healthy():
            return True
        if over:
            return False
        time.sleep(0.25)
    return False


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), capture_output=True, text=True, timeout=20)


def _agent():
    """What launchctl calls the login service."""
    return "gui/%d/%s" % (os.getuid(), LABEL)


def launchd_loaded():
    return is_mac() and _launchctl("print", _agent()).returncode == 0


def launchd_unload():
    """bootout, and wait until the coordinator is gone: launchctl returns before that, and until then the port is
    taken and a new bootstrap fails."""
    _launchctl("bootout", _agent())
    t0 = time.monotonic()
    while launchd_loaded() and time.monotonic() - t0 < 10:
        time.sleep(0.25)


def systemctl(*args, timeout=20, text=False):
    """Cron and `su -` can leave out the address of a running user session. Supply it to systemctl alone."""
    env = os.environ.copy()
    if os.name == "posix" and not env.get("XDG_RUNTIME_DIR") and not env.get("DBUS_SESSION_BUS_ADDRESS"):
        own = "/run/user/%d" % os.getuid()
        if os.path.isdir(own):
            env["XDG_RUNTIME_DIR"] = own
    return subprocess.run(["systemctl", "--user", *args], env=env, capture_output=True, timeout=timeout, text=text)


def systemd_available():
    return (not is_mac()) and shutil.which("systemctl") is not None and \
        systemctl("show-environment", timeout=10).returncode == 0


def is_default():
    """The default instance (port 7777, ~/.loadcap): the only one that gets a background service."""
    return port() == DEFAULT_PORT and not os.environ.get("LOADCAP_HOME")


def _service_owns_default():
    """Does an installed service own this instance (the default port and home)?"""
    if not is_default():
        return None
    if is_mac() and os.path.exists(plist_path()):
        return "launchd"
    # (a unit file is no use without a user session to run it: containers, WSL without systemd)
    if not is_mac() and os.path.exists(unit_path()) and systemd_available():
        return "systemd"
    return None


def has_service():
    return _service_owns_default() is not None


def how_to_restart():
    """What to type so that an upgrade takes effect. `loadcap init` would also install the login service, so it is only
    for those who have it."""
    if (system.login_there(home()) if system.login_there is not None and is_default() else _service_owns_default()):
        return "loadcap init"
    return "loadcap shutdown, then loadcap start"


DETACHED = "LOADCAP_DETACHED"       # (set for a coordinator that _spawn_detached starts, see name_myself)


def pid_file():
    return os.path.join(home(), "run", "coordinator.pid")


def stable_path(path):
    """Homebrew: the path that outlives an upgrade (.../opt/loadcap/... for .../Cellar/loadcap/0.1.0/...).
    macOS Python reports the Cellar path even when it was started through opt."""
    p = re.sub(r"/Cellar/([^/]+)/[^/]+/", r"/opt/\1/", path, count=1)
    return p if os.path.exists(p) else path


def server_argv():
    return [stable_path(sys.executable), "-m", "loadcap.server"]


def package_parent():
    """The folder that holds the loadcap package (site-packages, or a source checkout)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


TEMPORARY = ("/tmp", "/var/tmp", "/var/folders", "/dev/shm")


def _outside(path):
    """PATH or PYTHONPATH without the folders where a command in an agent's sandbox may be able to write: relative ones, those of
    the project (the current folder, or the Git repository around it), temporary ones, and every .venv, venv and node_modules:
    they may belong to another project, or lie above the current folder. When the project is the home folder itself, its other
    folders stay, since pyenv and conda are there. (Nearly as in agents/hooks/run.sh.)"""
    def real(p):
        return os.path.normcase(os.path.realpath(p))

    def up(p):
        """p and the folders around it"""
        while p:
            yield p
            p = os.path.dirname(p) if os.path.dirname(p) != p else ""

    def same(p):
        """What two names of one folder have in common, also with a link or other capitals in one of them"""
        try:
            st = os.stat(p)
            return st.st_dev, st.st_ino
        except (OSError, ValueError):
            return None

    from .run_max_wait import here          # (the current folder may have been deleted; that module needs this one)
    home_dir = real(os.path.expanduser("~"))
    top = real(here())
    for d in up(top):
        if d == home_dir:
            break
        top = d if os.path.exists(os.path.join(d, ".git")) else top
    in_home = top in up(home_dir)
    never = TEMPORARY + tuple(os.environ[k] for k in ("TMPDIR", "TEMP", "TMP") if os.environ.get(k))
    # (an administrator's shell on Windows opens in System32, which is no project)
    if not in_home and not (os.name == "nt" and real(os.environ.get("SYSTEMROOT") or "C:\\Windows") in up(top)):
        never += (top,)
    never = {same(p) for p in never} - {None}

    def stays(p):
        if not os.path.isabs(p) or real(p)[:4] == "\\\\?\\":        # (\\?\C:\x is C:\x, which realpath doesn't say)
            return False
        names = (os.path.normcase(p), real(p))      # (a link in the project that leads out of it can be changed too)
        if any({".venv", "venv", "node_modules"} & set(n.split(os.sep)) for n in names):
            return False
        return not any(same(d) in never for n in names for d in up(n))
    return os.pathsep.join(p for p in path.split(os.pathsep) if stays(p))


def server_env():
    """For a coordinator that is started without a service. It goes on for days, outside of any sandbox, and starts programs by name."""
    env = run_ci.clean_env(os.environ) if run_ci.name() else dict(os.environ)
    env.update({k: _outside(env[k]) for k in ("PATH", "PYTHONPATH") if env.get(k)})
    if os.name != "nt":                     # (Windows' own default begins with the current folder)
        env["PATH"] = env.get("PATH") or os.defpath
    if env.get("LOADCAP_HOME"):             # (it starts in that folder: a relative path would name another one there)
        env["LOADCAP_HOME"] = home()
    pp = env.get("PYTHONPATH", "")
    if package_parent() not in pp.split(os.pathsep):
        env["PYTHONPATH"] = package_parent() + (os.pathsep + pp if pp else "")
    return env


def is_our_coordinator(pid):
    """Is pid a loadcap coordinator run by this user? Never signal anything that is not."""
    try:
        import psutil
        p = psutil.Process(int(pid))
        cmd = p.cmdline()
        return system.is_mine(p) and "loadcap.server" in cmd and "-m" in cmd
    except Exception:
        return False


def stopped_mark():
    """There while the user wants loadcap to be off: `loadcap shutdown` leaves it, and a coordinator that starts takes it away
    (server.py). The agents' hook starts none while it is there."""
    return os.path.join(home(), "run", "stopped")


def held_jobs():
    """Windows: how many running jobs have a CPU limit, their own or that of `loadcap cap`. It is lifted when the coordinator goes."""
    try:
        with urlopen(url() + "/state", timeout=5) as r:
            st = json.loads(r.read().decode())
        cap = st["cpu_cap"]
        all_of_them = cap["limit_pct"] or cap["jobs"]["limit_pct"]
        return sum(1 for j in st["jobs"] if j["state"] == "running" and j["pid"] and (all_of_them or j["max_cpu_by"]))
    except Exception:
        return 0


def _jobs_left():
    """What becomes of the jobs when the coordinator goes, in words, or None."""
    from . import job_words
    try:
        with urlopen(url() + "/state", timeout=5) as r:
            st = json.loads(r.read().decode())
        n = job_words.counts(st["jobs"], st["leases"])
    except Exception:           # (only an extra: it must not keep `loadcap shutdown` from its work)
        return None
    run, wait = n["running"], n["waiting"]
    said = ["%d running job%s on" % (run, " goes" if run == 1 else "s go")] if run else []
    said += ["%d waiting command%s in about a minute, without the queue (not with --strict)" % (wait, " starts" if wait == 1 else "s start")] if wait else []
    return "; ".join(said) + ". `loadcap start` before that keeps the queue" if wait else "".join(said) or None


def stay_off(say=True):
    """stop(), and the hook is not to start it again."""
    try:
        if os.path.isdir(os.path.dirname(stopped_mark())):
            with open(stopped_mark(), "w"):     # (first: an agent's command may come at any moment)
                pass
    except OSError:         # (a full disk: it is stopped all the same)
        pass
    held = held_jobs() if say and system.WINDOWS else 0
    left = _jobs_left() if say else None
    done = stop(quiet=not say)
    if done and left:
        print(left)
    if done and held:
        print("%s no longer held to %s CPU limit, until `loadcap start`" % (
            ("1 running job is", "its") if held == 1 else ("%d running jobs are" % held, "their")))
    if not done and os.path.exists(stopped_mark()):
        os.remove(stopped_mark())
    return done


problem = ""         # why the last start() failed, in words for the user
SANDBOX_DOC = ("https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md#codexs-sandbox-on-windows" if system.WINDOWS else
               "https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md#codex-and-its-sandbox")


def works_in_a_sandbox():
    """What of loadcap is left where 127.0.0.1 is blocked. (Windows has no sandbox queue.)"""
    return ("in here only `loadcap run` works, and it starts the command at once, without the queue: %s" if system.WINDOWS else
            "only `loadcap run`, `loadcap status` and `loadcap limits` (without options) work in here: %s") % SANDBOX_DOC


def sandboxed():
    """Inside an agent's command sandbox, which normally blocks 127.0.0.1? Codex, Claude Code and Gemini CLI (`gemini -s`) say so
    in the environment. Others don't (Zed's agent, Antigravity, Copilot CLI): on macOS their sandboxes refuse the connection with
    EPERM, whether or not something listens there. On Linux many have a network of their own instead (`bwrap --unshare-net`: Kilo,
    Gemini CLI's security.toolSandboxing). Its 127.0.0.1 is another one, so the port only looks free: the coordinator says which
    network it is in."""
    if (os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1" or os.environ.get("SANDBOX_RUNTIME") == "1"
            or os.environ.get("SANDBOX") == "sandbox-exec"):
        return True
    if system.WINDOWS:
        return False
    try:
        socket.create_connection(("127.0.0.1", port()), timeout=1).close()
    except OSError as e:
        if is_mac() or e.errno == errno.EPERM:
            return e.errno == errno.EPERM
        from . import sandbox_queue         # (it imports this module)
        return sandbox_queue.other_network()
    return False


def own_url():
    """Is the coordinator that is asked the one of this port? (LOADCAP_URL can name another; `loadcap run` sets it to this one for
    its command.)"""
    return url() in ("http://127.0.0.1:%d" % port(), "http://localhost:%d" % port())


def port_busy():
    """Does anything accept connections where the coordinator should be?"""
    u = urllib.parse.urlsplit(url())
    try:
        connect((u.hostname, u.port or 80), 1).close()
        return True
    except (ConnectionResetError, socket.timeout):      # (so many wait there that it takes no more)
        return _on_this_machine(u.hostname)
    except (OSError, ValueError):
        return False


def port_taken():
    if os.environ.get("LOADCAP_URL"):
        return "LOADCAP_URL=%s does not answer as a loadcap coordinator" % url()
    other = port() + 1 if port() < 65535 else port() - 1
    return ("port %d is in use by something that is not a loadcap coordinator\n"
            "%s" % (port(), system.port_help(port(), other)))


def home_unusable(e):
    why, at = str(e.strerror or e), str(e.filename or "")
    if os.path.islink(home()) and not os.path.exists(home()):       # (the disk with the folder is not connected)
        why = "it is a link to %s, which is not there" % os.readlink(home())
    elif at.startswith(home() + os.sep):        # (after a `sudo loadcap` often only one file in there is root's)
        why += " (%s)" % at
    if e.errno == errno.EROFS:          # (Kilo's and Gemini CLI's on Linux. A folder of its own would only make a queue that nobody shares)
        return "cannot write to loadcap's data folder %s: %s. In an agent's sandbox that is normal: start loadcap in a terminal outside" % (home(), why)
    return "cannot write to loadcap's data folder %s: %s. Fix that, or set LOADCAP_HOME to another folder" % (home(), why)


def _cannot_start():
    """What makes a start pointless, known without trying. -> a message, or None."""
    if sandboxed():
        return ("it cannot be started from inside this agent's sandbox, which blocks 127.0.0.1. Start it in a terminal; "
                "if it already runs, %s" % works_in_a_sandbox())
    if (port() != DEFAULT_PORT and not os.environ.get("LOADCAP_DB") and os.environ.get("LOADCAP_ISOLATED") != "0"
            and os.path.realpath(home()) == os.path.realpath(os.path.expanduser("~/.loadcap"))):
        return ("LOADCAP_PORT=%d needs its own data folder (~/.loadcap belongs to port %d); set LOADCAP_HOME too\n%s"
                % (port(), DEFAULT_PORT, system.set_both_help(port())))
    return None


LOCK_S = 10.0           # longer than a coordinator that is told to stop goes on
_lock = None


def in_use_file():
    return os.path.expanduser(os.environ.get("LOADCAP_DB") or os.path.join(home(), "state.db")) + ".in-use"


def locked_by(start=False):
    """Which program keeps the coordinator's database locked, in words, or None. Every program that may read a file can take a read lock
    on it, and SQLite then waits: a command in an agent's sandbox can do that too. start: the file that a coordinator locks first.
    (Never in the coordinator: closing a file drops all locks that the process has on it.)"""
    from . import sandbox_queue             # (it imports this module)
    if sandbox_queue.fcntl is None:
        return None
    # (the bytes that SQLite locks: 120 in its -shm file for every write, 121 and 122 to store or restore, and one page at 1 GB)
    look = [(in_use_file(), 1 << 30, 512)] if start else [(in_use_file()[:-len(".in-use")] + "-shm", at, 1) for at in (120, 121, 122)]
    for path, at, n in look:
        try:
            with open(path, "rb") as f:
                lock = sandbox_queue.getlk(f.fileno(), at, n)
        except OSError:
            continue
        # (a write lock is a coordinator's: only that one has the file open for writing)
        if lock and lock[3] == sandbox_queue.fcntl.F_RDLCK and not is_our_coordinator(lock[2]):
            try:
                import psutil
                return "process %d (%s)" % (lock[2], run_wait.plain(psutil.Process(lock[2]).name()))
            except Exception:
                return "another program"
    return None


def home_taken(keep=False):
    """Does a coordinator on another port use this data folder? Each one locks a file beside its database for as long as it runs, and
    one of our own port that is just ending gets LOCK_S for that. keep: the coordinator itself, which takes the lock.
    -> a message, or None (also when nothing can be locked there: what is wrong then is said when it starts)"""
    global _lock
    import sqlite3          # (not for every `loadcap run`)
    # (not state.db.lock: where a disk knows no locks, SQLite on macOS makes <file>.lock instead, so that one would lock the database.
    # Such a file outlives a crash: it says nothing about a coordinator that runs)
    path = in_use_file()
    if os.path.exists(path + ".lock"):
        return None
    try:
        system.private_file(path)
        _lock = sqlite3.connect(path, timeout=min(1, LOCK_S))      # (SQLite's lock: the same on all systems, and gone with the process)
        try:
            _lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as e:
            other = "locked" in str(e) and locked_by(start=True)
            if other:
                return "%s has locked %s, so loadcap can't start. End that program" % (other, path)
            _lock.execute("PRAGMA busy_timeout=%d" % (LOCK_S * 1000))
            _lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.Error as e:
        if "locked" in str(e):
            return ("LOADCAP_PORT=%d needs its own data folder (a coordinator on another port or computer uses %s); set LOADCAP_HOME to another "
                    "folder. In a sandbox without network nothing is wrong: loadcap can't be reached from there\n%s"
                    % (port(), home(), system.set_both_help(port())))
    finally:
        if _lock and not keep:
            _lock.close()
    return None


def name_myself():
    """The coordinator has the port: if it was started without a service, the pid file names it. Two callers that both cleared away
    the lock of one that was killed each start a coordinator, and the file named the one that ended at once."""
    if os.environ.pop(DETACHED, None):
        with open(pid_file(), "w") as f:
            f.write(str(os.getpid()))


def _detached():
    """The process of our coordinator that was started without a service, or None."""
    try:
        with open(pid_file()) as f:
            pid = int(f.read())
    except (OSError, ValueError):
        return None
    return pid if is_our_coordinator(pid) else None


def _unnamed():
    """Our coordinator, when the pid file doesn't name it. Until 0.6.0 a `loadcap run` that got no answer for a moment started another
    one, which wrote its own pid there and ended at once, as the port was taken. The one that answers says who it is; it counts only
    if it works in this data folder. -> its pid, or None"""
    if _service_owns_default():         # (the login service's: only that ends it for good)
        return None
    try:
        import psutil
        with urlopen(url() + "/state", timeout=5) as r:
            pid = json.loads(r.read().decode())["server"]["pid"]
        return pid if is_our_coordinator(pid) and os.path.samefile(psutil.Process(pid).cwd(), home()) else None
    except Exception:
        return None


def _service_runs():
    try:
        owner = _service_owns_default()
        if owner == "launchd":
            return not _between_restarts(owner)
        # An inactive systemd unit is not between restarts either. Its file alone says nothing about who took the port.
        return owner == "systemd" and systemctl("is-active", "--quiet", UNIT, timeout=10).returncode == 0
    except subprocess.TimeoutExpired:       # (as slow as everything else there)
        return True


def _starting():
    """Is the coordinator that was started without a service, and gave no answer in time, still there? (_spawn_detached keeps its lock.)"""
    try:
        with open(os.path.join(home(), "run", "start.lock", "pid")) as f:
            return is_our_coordinator(int(f.read()))
    except (OSError, ValueError):
        return False


def _seems_there():
    """Does the coordinator of this loadcap home run, as far as its process says?"""
    return own_url() and (_service_runs() or _detached() is not None)


def only_slow(started=False):
    """Asked when there was no answer: does our coordinator run all the same, and have the port? started: start() has just been
    tried, and one that is still starting has no port yet."""
    if port_busy():
        return _seems_there()
    return started and own_url() and (_service_runs() or _starting())


def _await_answer(wait):
    """The port is taken, so nothing is started: a second coordinator could only end again, and the pid file would name that one.
    On a machine that is out of breath ours takes its time, and that is when the queue matters most. -> None when it answers,
    else what is wrong."""
    there = _seems_there()
    if wait_healthy(wait if there else 2):
        return None
    return "it runs, but has not answered for %d s\n  log: %s" % (wait, log_path()) if there else port_taken()


def no_answer():
    """Why the port is taken, but no coordinator answers there."""
    if _seems_there():
        return "the coordinator runs, but does not answer at the moment; try again in a few seconds\n  log: %s" % log_path()
    return port_taken()


def log_path():
    return os.path.join(home(), "logs", "coordinator.log")


def _log_size():
    try:
        return os.path.getsize(log_path())
    except OSError:
        return 0


def _last_words(offset):
    """The last line the coordinator logged after offset: its reason for stopping (an exception's last line too)."""
    try:
        with open(log_path(), "rb") as f:
            f.seek(offset if offset <= os.path.getsize(log_path()) else 0)     # (it was too long and has begun anew)
            lines = f.read()[-20000:].decode("utf-8", "replace").split("\n")
    except OSError:
        return ""
    lines = [ln.strip() for ln in lines if ln.strip() and "Application startup failed" not in ln]   # (uvicorn's; no reason)
    return re.sub(r"^(ERROR|CRITICAL):\s+", "", lines[-1])[:500] if lines else ""


def _other_version():
    """After an upgrade the old coordinator goes on until somebody stops it: `loadcap start` says so."""
    from . import check, doctor
    running = doctor._server_version()
    if running and running != check.__version__:
        print("  " + check.other_version(running))


def start(quiet=False, wait=20.0):
    """Make sure the coordinator answers. Idempotent and fast when it already runs. -> True when up.
    When it is not, `problem` says why; that is known at once when the coordinator exits by itself, so `wait` can be
    long: the very first start of a cold Python took more than 15 s on a small Mac."""
    global problem
    problem = ""
    say = (lambda *a: None) if quiet else print
    if healthy():
        say("loadcap coordinator is running: %s" % url())
        if not quiet and not os.environ.get("LOADCAP_URL"):      # (that one may be on another computer)
            _other_version()
        return True
    try:
        problem = _cannot_start()
        if not problem:
            busy = port_busy()
            taken = None if busy else home_taken()
            # (taken, by ours after all? Another caller's may have come up since we looked at the port)
            problem = _await_answer(wait) if busy or taken and port_busy() else taken or _start(wait)
    except OSError as e:
        problem = home_unusable(e)
    if not problem:
        say("loadcap coordinator started: %s" % url())
        say("  Open that address for the dashboard. See a job wait: loadcap doctor. Stop loadcap: loadcap shutdown")
        return True
    if not quiet:
        print("loadcap: the coordinator is not running: %s" % problem, file=sys.stderr)
    return False


def _between_restarts(owner):
    """Has the service's coordinator exited, so that launchd / systemd is waiting to start it again?"""
    if owner == "launchd":
        return "state = running" not in _launchctl("print", _agent()).stdout
    r = systemctl("is-active", UNIT, text=True)
    return r.stdout.strip() in ("activating", "failed")


def missing_python():
    """The Python that the login service would start, when it is gone: the loadcap that wrote the service file was removed or
    moved. launchd and systemd then try again for good and log nothing. -> its path, or None"""
    try:
        with open(plist_path() if is_mac() else unit_path(), "rb") as f:
            text = f.read()
        if is_mac():
            import plistlib         # (not for every `loadcap run`)
            path = plistlib.loads(text)["ProgramArguments"][0]
        else:                       # (as install._sd_quote wrote it)
            line = re.search(r"^ExecStart=(.*)$", text.decode("utf-8"), re.M).group(1)
            path = shlex.split(line)[0].replace("%%", "%").replace("$$", "$")
    except Exception:               # (none there, or changed by hand)
        return None
    return path if os.path.isabs(path) and not os.path.exists(path) else None


def _start(wait):
    """-> None when the coordinator answers, else what went wrong."""
    offset, exited = _log_size(), False
    owner = _service_owns_default()
    if owner and missing_python():
        owner = None
    if owner:           # (without this folder and a log that can be written, launchd and systemd start nothing and don't say why)
        make_home()
        system.private_folder(os.path.dirname(log_path()), close=True)
        open(log_path(), "ab").close()
    if owner == "launchd":
        if launchd_loaded():
            _launchctl("kickstart", _agent())
        else:
            r = _launchctl("bootstrap", "gui/%d" % os.getuid(), plist_path())
            if r.returncode != 0 and not launchd_loaded():
                owner = None        # (over SSH with nobody logged in at the screen, or switched off in Login Items)
    elif owner == "systemd":
        # (`start` does nothing while the unit waits out its RestartSec after a crash)
        verb = "restart" if _between_restarts(owner) else "start"
        systemctl(verb, UNIT)
    if owner:
        up = wait_healthy(wait, until=lambda: _last_words(offset) and _between_restarts(owner))
        exited = not up and _between_restarts(owner)
        # The service's Python is there, but loadcap is not in it any more: it was moved to another installer (see missing_python)
        if exited and "No module named" in _last_words(offset):
            offset, owner = _log_size(), None
    if not owner:
        up, exited = _spawn_detached(wait)
    if up:
        return None
    words = _last_words(offset)
    if "database is locked" in words:
        words += " by " + (locked_by() or "another program") + ". End that program"
    return "%s%s\n  log: %s" % ("it stopped right after starting" if exited else "no answer within %d s" % wait,
                               ": " + words if words else "", log_path())


def _wait_for_other(lock, wait):
    """Someone else is starting the coordinator: they hold the lock until it answers or has exited."""
    return wait_healthy(wait, until=lambda: not os.path.isdir(lock)), not os.path.isdir(lock)


def _spawn_detached(wait):
    """Start the coordinator without a service. -> (it answers, it exited by itself). A lock directory (mkdir is
    atomic) keeps two callers from each starting one; a lock older than a minute, or whose owner is gone, is stale. One that
    names no owner yet was made just now, unless it is older than 5 s."""
    run_dir = os.path.join(home(), "run")
    make_home()
    os.makedirs(run_dir, exist_ok=True)
    system.private_folder(os.path.dirname(log_path()), close=True)
    lock = os.path.join(run_dir, "start.lock")
    try:
        os.mkdir(lock)
    except FileExistsError:
        age = 999
        try:
            age = time.time() - os.stat(lock).st_mtime
            with open(os.path.join(lock, "pid")) as f:
                owner = int(f.read().strip() or 0)
        except (OSError, ValueError):
            owner = 0
        if (age < 60 and system.pid_exists(owner)) if owner else age < 5:
            return _wait_for_other(lock, wait)
        shutil.rmtree(lock, ignore_errors=True)
        try:
            os.mkdir(lock)
        except FileExistsError:
            return _wait_for_other(lock, wait)
    p, up = None, False
    try:
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(os.getpid()))
        if port_busy():         # (another caller's has come up since we looked)
            return wait_healthy(wait), False
        with open(log_path(), "ab") as log:     # (the child keeps its own copy)
            p = system.spawn_detached(server_argv(), cwd=home(), env=dict(server_env(), **{DETACHED: "1"}), stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=log)
        if _detached() is None:     # (until it has the port and says so itself: another one may get it, see name_myself)
            with open(pid_file(), "w") as f:
                f.write(str(p.pid))
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(p.pid))
        up = wait_healthy(wait, until=lambda: p.poll() is not None)
        return up, p.poll() is not None
    finally:
        if up or p is None or p.poll() is not None:     # (else it is still starting, and nobody is to start another)
            shutil.rmtree(lock, ignore_errors=True)


def stop(quiet=False):
    """Stop the coordinator: through the service if one owns it, else only a process that provably is
    our coordinator (pid file + its command line). Waits up to 5 s for it to exit, then SIGKILL."""
    say = (lambda *a: None) if quiet else print
    owner = _service_owns_default()
    stopped = False
    if owner == "systemd" and systemctl("is-active", UNIT, text=True).stdout.strip() in ("inactive", "failed"):
        owner = None            # (what answers, if anything, is not the unit's)
    if owner == "launchd" and launchd_loaded():
        launchd_unload()
        say("stopped (launchd agent unloaded until the next `loadcap start` or login)")
        stopped = True
    elif owner == "systemd":
        systemctl("stop", UNIT)
        say("stopped (systemd user unit)")
        stopped = True
    stopped = stop_detached(say) or stopped
    if not stopped and healthy():
        say("something answers on %s but it is not a coordinator this command started; left it alone. If it is `loadcap serve`, press Ctrl-C "
            "in its terminal" % url())
        return False
    if not stopped:
        say("the coordinator was not running")
    return True


def stop_detached(say=lambda *a: None):
    """Stop the coordinator that was started without a service, if there is one. -> was there one?"""
    pid = _detached() or _unnamed()
    if pid:
        wait_for_rest = system.when_ended(pid)
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            if not is_our_coordinator(pid):
                break
            time.sleep(0.25)
        else:
            if is_our_coordinator(pid):
                os.kill(pid, signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
                say("pid %d was still running 5 s after SIGTERM: killed" % pid)
        wait_for_rest()
        say("stopped loadcap (pid %d)" % pid)
    try:
        os.remove(pid_file())
    except OSError:
        pass
    return pid is not None
