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
import subprocess
import sys
import time
import urllib.parse
import urllib.request

LABEL = "dev.loadcap.coordinator"
UNIT = "loadcap.service"
DEFAULT_PORT = 7777


def home():
    return os.path.abspath(os.path.expanduser(os.environ.get("LOADCAP_HOME") or "~/.loadcap"))


def port():
    return int(os.environ.get("LOADCAP_PORT") or DEFAULT_PORT)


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


def wait_healthy(seconds, base=None):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if healthy(base=base):
            return True
        time.sleep(0.25)
    return False


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), capture_output=True, text=True, timeout=20)


def launchd_loaded():
    if not is_mac():
        return False
    return _launchctl("print", "gui/%d/%s" % (os.getuid(), LABEL)).returncode == 0


def systemd_available():
    return (not is_mac()) and shutil.which("systemctl") is not None and \
        subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=10).returncode == 0


def _service_owns_default():
    """Does an installed service own this instance (the default port and home)?"""
    if port() != DEFAULT_PORT or os.environ.get("LOADCAP_HOME"):
        return None
    if is_mac() and os.path.exists(plist_path()):
        return "launchd"
    if not is_mac() and os.path.exists(unit_path()) and shutil.which("systemctl"):
        return "systemd"
    return None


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
        return p.uids().real == os.getuid() and "loadcap.server" in cmd and "-m" in cmd
    except Exception:
        return False


def start(quiet=False, wait=10.0):
    """Make sure the coordinator answers. Idempotent and fast when it already runs. -> True when up."""
    say = (lambda *a: None) if quiet else print
    if healthy():
        say("loadcap coordinator is running: %s" % url())
        return True
    owner = _service_owns_default()
    if owner == "launchd":
        target = "gui/%d/%s" % (os.getuid(), LABEL)
        if _launchctl("print", target).returncode == 0:
            _launchctl("kickstart", target)
        else:
            _launchctl("bootstrap", "gui/%d" % os.getuid(), plist_path())
    elif owner == "systemd":
        subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True, timeout=20)
    else:
        _spawn_detached()
    if wait_healthy(wait):
        say("loadcap coordinator started: %s" % url())
        return True
    say("the coordinator did not answer within %d s; see %s" % (wait, os.path.join(home(), "logs", "coordinator.log")))
    return False


def _spawn_detached():
    """Start the coordinator without a service. A lock directory (mkdir is atomic) keeps two callers from
    each starting one; a lock older than a minute, or whose owner is gone, is stale."""
    run_dir, log_dir = os.path.join(home(), "run"), os.path.join(home(), "logs")
    os.makedirs(run_dir, exist_ok=True)
    os.makedirs(log_dir, exist_ok=True)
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
            try:
                os.kill(owner, 0)
                alive = True
            except OSError:
                alive = False
        if age < 60 and alive:
            return          # someone else is starting it; the caller waits for /health
        shutil.rmtree(lock, ignore_errors=True)
        try:
            os.mkdir(lock)
        except FileExistsError:
            return
    try:
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(os.getpid()))
        with open(os.path.join(log_dir, "coordinator.log"), "ab") as log:     # (the child keeps its own copy)
            p = subprocess.Popen(server_argv(), cwd=home(), env=server_env(), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, start_new_session=True, close_fds=True)
        with open(pid_file(), "w") as f:
            f.write(str(p.pid))
        with open(os.path.join(lock, "pid"), "w") as f:
            f.write(str(p.pid))
        wait_healthy(10)
    finally:
        shutil.rmtree(lock, ignore_errors=True)


def stop(quiet=False):
    """Stop the coordinator: through the service if one owns it, else only a process that provably is
    our coordinator (pid file + its command line). Waits up to 5 s for it to exit, then SIGKILL."""
    say = (lambda *a: None) if quiet else print
    owner = _service_owns_default()
    stopped = False
    if owner == "launchd" and launchd_loaded():
        _launchctl("bootout", "gui/%d/%s" % (os.getuid(), LABEL))
        say("stopped (launchd agent unloaded until the next `loadcap start` or login)")
        stopped = True
    elif owner == "systemd":
        subprocess.run(["systemctl", "--user", "stop", UNIT], capture_output=True, timeout=20)
        say("stopped (systemd user unit)")
        stopped = True
    pid = None
    try:
        with open(pid_file()) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        pid = None
    if pid and is_our_coordinator(pid):
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            if not is_our_coordinator(pid):
                break
            time.sleep(0.25)
        else:
            if is_our_coordinator(pid):
                os.kill(pid, signal.SIGKILL)
                say("pid %d was still running 5 s after SIGTERM: killed" % pid)
        say("stopped pid %d" % pid)
        stopped = True
    try:
        os.remove(pid_file())
    except OSError:
        pass
    if not stopped and healthy():
        say("something answers on %s but it is not a coordinator this command started; left it alone" % url())
        return False
    if not stopped:
        say("the coordinator was not running")
    return True


def status():
    return {"url": url(), "healthy": healthy(), "home": home(), "service": _service_owns_default(),
            "launchd_loaded": launchd_loaded() if is_mac() else None}


if __name__ == "__main__":
    print(json.dumps(status(), indent=2))
