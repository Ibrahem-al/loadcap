"""Starting and stopping the coordinator, and the background service that keeps it running.

macOS: a launchd user agent (~/Library/LaunchAgents/dev.loadcap.coordinator.plist).
Linux: a systemd user unit (~/.config/systemd/user/loadcap.service), when systemd is there.
Neither needs root. Without a service, `start()` launches the coordinator as a detached process.
"""
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from . import system

LABEL = "dev.loadcap.coordinator"
UNIT = "loadcap.service"
DEFAULT_PORT = 7777


def home():
    return os.path.abspath(os.path.expanduser(os.environ.get("LOADCAP_HOME") or "~/.loadcap"))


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
    return os.environ.get("LOADCAP_URL", "").rstrip("/") or "http://127.0.0.1:%d" % port()


def is_mac():
    return platform.system() == "Darwin"


def plist_path():
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", LABEL + ".plist")


def unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "systemd", "user", UNIT)


_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def urlopen(req, timeout):
    """urllib's urlopen, except that a request to this machine never goes to a proxy (http_proxy, or the one
    set in macOS): a proxy cannot reach our loopback address, so loadcap would look as if it were down."""
    host = urllib.parse.urlsplit(req if isinstance(req, str) else req.full_url).hostname or ""
    local = host in ("localhost", "::1") or host.startswith("127.")
    return (_direct.open if local else urllib.request.urlopen)(req, timeout=timeout)


def healthy(timeout=1.0, base=None):
    try:
        with urlopen((base or url()) + "/health", timeout=timeout) as r:
            return r.read().decode().strip() == "ok"
    except Exception:
        return False


def wait_healthy(seconds, base=None, until=lambda: False):
    """Wait for /health; until() -> True means there is nothing left to wait for."""
    t0 = time.time()
    while time.time() - t0 < seconds:
        over = until()
        if healthy(base=base):
            return True
        if over:
            return False
        time.sleep(0.25)
    return False


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), capture_output=True, text=True, timeout=20)


def launchd_loaded():
    if not is_mac():
        return False
    return _launchctl("print", "gui/%d/%s" % (os.getuid(), LABEL)).returncode == 0


def launchd_unload(wait=10):
    """bootout, and wait until the coordinator is gone: launchctl returns before that, and until then the port is
    taken and a new bootstrap fails."""
    _launchctl("bootout", "gui/%d/%s" % (os.getuid(), LABEL))
    t0 = time.time()
    while launchd_loaded() and time.time() - t0 < wait:
        time.sleep(0.25)


def systemd_available():
    return (not is_mac()) and shutil.which("systemctl") is not None and \
        subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=10).returncode == 0


def is_default():
    """The default instance (port 7777, ~/.loadcap): the only one that gets a background service."""
    return port() == DEFAULT_PORT and not os.environ.get("LOADCAP_HOME")


def _service_owns_default():
    """Does an installed service own this instance (the default port and home)?"""
    if not is_default():
        return None
    if is_mac() and os.path.exists(plist_path()):
        return "launchd"
    # (a unit file is no use without a user session to run it: containers, WSL without systemd, su)
    if not is_mac() and os.path.exists(unit_path()) and systemd_available():
        return "systemd"
    return None


def how_to_restart():
    """What to type so that an upgrade takes effect. `loadcap init` would also install the login service, so it is only
    for those who have it."""
    if (system.login_there(home()) if system.login_there is not None and is_default() else _service_owns_default()):
        return "loadcap init"
    return "loadcap shutdown, then loadcap start"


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


def server_env():
    env = dict(os.environ)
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


problem = ""         # why the last start() failed, in words for the user
SANDBOX_DOC = "https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md#codex-and-its-sandbox"


def sandboxed():
    """Inside the command sandbox of Codex / Claude Code, which normally blocks 127.0.0.1?"""
    return os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1" or os.environ.get("SANDBOX_RUNTIME") == "1"


def port_busy():
    """Does anything accept connections where the coordinator should be?"""
    u = urllib.parse.urlsplit(url())
    try:
        socket.create_connection((u.hostname, u.port or 80), timeout=1).close()
        return True
    except (OSError, ValueError):
        return False


def port_taken():
    if os.environ.get("LOADCAP_URL"):
        return "LOADCAP_URL=%s does not answer as a loadcap coordinator" % url()
    other = port() + 1 if port() < 65535 else port() - 1
    return ("port %d is in use by something that is not a loadcap coordinator\n"
            "%s" % (port(), system.port_help(port(), other)))


def home_unusable(e):
    return ("cannot write to loadcap's data folder %s: %s. Fix that, or set LOADCAP_HOME to another folder"
            % (home(), e.strerror or e))


def _cannot_start():
    """What makes a start pointless, known without trying. -> a message, or None."""
    if sandboxed():
        return ("it cannot be started from inside this agent's sandbox, which blocks 127.0.0.1. Start it in a terminal; "
                "if it already runs, `loadcap run` and `loadcap status` work in here, and only they: %s" % SANDBOX_DOC)
    if (port() != DEFAULT_PORT and not os.environ.get("LOADCAP_DB") and os.environ.get("LOADCAP_ISOLATED") != "0"
            and os.path.realpath(home()) == os.path.realpath(os.path.expanduser("~/.loadcap"))):
        return ("LOADCAP_PORT=%d needs its own data folder (~/.loadcap belongs to port %d); set both\n%s"
                % (port(), DEFAULT_PORT, system.set_both_help(port())))
    if port_busy() and not wait_healthy(2):
        return port_taken()
    return None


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
            f.seek(offset)
            lines = f.read()[-20000:].decode("utf-8", "replace").split("\n")
    except OSError:
        return ""
    lines = [ln.strip() for ln in lines if ln.strip() and "Application startup failed" not in ln]   # (uvicorn's; no reason)
    return re.sub(r"^(ERROR|CRITICAL):\s+", "", lines[-1])[:500] if lines else ""


def start(quiet=False, wait=20.0):
    """Make sure the coordinator answers. Idempotent and fast when it already runs. -> True when up.
    When it is not, `problem` says why; that is known at once when the coordinator exits by itself, so `wait` can be
    long: the very first start of a cold Python took more than 15 s on a small Mac."""
    global problem
    problem = ""
    say = (lambda *a: None) if quiet else print
    if healthy():
        say("loadcap coordinator is running: %s" % url())
        return True
    try:
        problem = _cannot_start() or _start(wait)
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
        return "state = running" not in _launchctl("print", "gui/%d/%s" % (os.getuid(), LABEL)).stdout
    r = subprocess.run(["systemctl", "--user", "is-active", UNIT], capture_output=True, text=True, timeout=20)
    return r.stdout.strip() in ("activating", "failed")


def _start(wait):
    """-> None when the coordinator answers, else what went wrong."""
    offset, exited = _log_size(), False
    owner = _service_owns_default()
    if owner == "launchd":
        target = "gui/%d/%s" % (os.getuid(), LABEL)
        if _launchctl("print", target).returncode == 0:
            _launchctl("kickstart", target)
        else:
            _launchctl("bootstrap", "gui/%d" % os.getuid(), plist_path())
    elif owner == "systemd":
        # (`start` does nothing while the unit waits out its RestartSec after a crash)
        verb = "restart" if _between_restarts(owner) else "start"
        subprocess.run(["systemctl", "--user", verb, UNIT], capture_output=True, timeout=20)
    if owner:
        up = wait_healthy(wait, until=lambda: _last_words(offset) and _between_restarts(owner))
        exited = not up and _between_restarts(owner)
    else:
        up, exited = _spawn_detached(wait)
    if up:
        return None
    words = _last_words(offset)
    return "%s%s\n  log: %s" % ("it stopped right after starting" if exited else "no answer within %d s" % wait,
                               ": " + words if words else "", log_path())


def _wait_for_other(lock, wait):
    """Someone else is starting the coordinator: they hold the lock until it answers or has exited."""
    return wait_healthy(wait, until=lambda: not os.path.isdir(lock)), not os.path.isdir(lock)


def _spawn_detached(wait):
    """Start the coordinator without a service. -> (it answers, it exited by itself). A lock directory (mkdir is
    atomic) keeps two callers from each starting one; a lock older than a minute, or whose owner is gone, is stale."""
    run_dir = os.path.join(home(), "run")
    os.makedirs(run_dir, exist_ok=True)
    os.makedirs(os.path.dirname(log_path()), exist_ok=True)
    lock = os.path.join(run_dir, "start.lock")
    try:
        os.mkdir(lock)
    except FileExistsError:
        try:
            age = time.time() - os.stat(lock).st_mtime
            with open(os.path.join(lock, "pid")) as f:
                owner = int(f.read().strip() or 0)
        except (OSError, ValueError):
            age, owner = 999, 0
        alive = False
        if owner:
            alive = system.pid_exists(owner)
        if age < 60 and alive:
            return _wait_for_other(lock, wait)
        shutil.rmtree(lock, ignore_errors=True)
        try:
            os.mkdir(lock)
        except FileExistsError:
            return _wait_for_other(lock, wait)
    try:
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(os.getpid()))
        with open(log_path(), "ab") as log:     # (the child keeps its own copy)
            p = system.spawn_detached(server_argv(), cwd=home(), env=server_env(), stdin=subprocess.DEVNULL, stdout=log,
                                      stderr=log)
        with open(pid_file(), "w") as f:
            f.write(str(p.pid))
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(p.pid))
        return wait_healthy(wait, until=lambda: p.poll() is not None), p.poll() is not None
    finally:
        shutil.rmtree(lock, ignore_errors=True)


def stop(quiet=False):
    """Stop the coordinator: through the service if one owns it, else only a process that provably is
    our coordinator (pid file + its command line). Waits up to 5 s for it to exit, then SIGKILL."""
    say = (lambda *a: None) if quiet else print
    owner = _service_owns_default()
    stopped = False
    if owner == "launchd" and launchd_loaded():
        launchd_unload()
        say("stopped (launchd agent unloaded until the next `loadcap start` or login)")
        stopped = True
    elif owner == "systemd":
        subprocess.run(["systemctl", "--user", "stop", UNIT], capture_output=True, timeout=20)
        say("stopped (systemd user unit)")
        stopped = True
    stopped = stop_detached(say) or stopped
    if not stopped and healthy():
        say("something answers on %s but it is not a coordinator this command started; left it alone" % url())
        return False
    if not stopped:
        say("the coordinator was not running")
    return True


def stop_detached(say=lambda *a: None):
    """Stop the coordinator that was started without a service, if there is one. -> was there one?"""
    stopped, pid = False, None
    try:
        with open(pid_file()) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        pid = None
    if pid and is_our_coordinator(pid):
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
        say("stopped pid %d" % pid)
        stopped = True
    try:
        os.remove(pid_file())
    except OSError:
        pass
    return stopped


def status():
    return {"url": url(), "healthy": healthy(), "home": home(), "service": _service_owns_default(),
            "launchd_loaded": launchd_loaded() if is_mac() else None}


if __name__ == "__main__":
    print(json.dumps(status(), indent=2))
