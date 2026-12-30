"""`loadcap doctor`: does everything work, and what is left to do?

First what is installed: files are only read, the coordinator and the service manager only asked. Then the agents, whose
hooks are tried, and at last two tiny jobs that show the queue working (check.py; not with --quick). It changes no setting
and starts no coordinator. One line per finding, in words that need no knowledge of loadcap; what is always there (taskpolicy
on macOS) is only named when it is missing. States and exit code: check.py.
"""
import json
import os
import platform
import shutil
import socket
import sqlite3
import stat
import subprocess
import urllib.request

from . import __version__, check, install, service, system
from .check import NOTE, OK, TODO
from .core.config import TASKPOLICY

PSI_MEMORY = "/proc/pressure/memory"


def _get_json(path, timeout=5, base=None):
    with service.urlopen((base or service.url()) + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def _server_version(base=None):
    """The version of the coordinator there, or None: many other servers answer "ok" on /health as well."""
    try:
        st = _get_json("/state", base=base)
    except Exception:
        return None
    srv = st.get("server") if isinstance(st, dict) else None
    version = srv.get("version") if isinstance(srv, dict) else None
    return version if isinstance(version, str) and version else None


def _settings():
    """The coordinator's settings: from it when it runs, else read-only from its database. -> dict or None."""
    if service.healthy(timeout=0.5):
        try:
            doc = _get_json("/settings")
            if isinstance(doc, dict):
                return doc
        except Exception:
            pass
    path = os.environ.get("LOADCAP_DB") or os.path.join(service.home(), "state.db")
    if not os.path.isfile(path):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(path), uri=True, timeout=1)
        try:
            rows = con.execute("SELECT key, value FROM settings").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    out = {}
    for k, v in rows:
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            pass
    return out


def _port_busy(port):
    sock = socket.socket()
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def _systemd_active():
    if not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", service.UNIT],
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ------------------------------------------------------------------------------- what is installed: (state, name, words)
def check_coordinator():
    name, url = "coordinator", service.url()
    if service.healthy(timeout=3.0):
        version = _server_version()
        if version == __version__:
            return OK, name, "loadcap runs in the background (version %s, %s)" % (version, url)
        if version:
            return TODO, name, "loadcap %s is still running, and %s is installed: %s" % (version, __version__, service.how_to_restart())
    elif service.sandboxed():
        return TODO, name, "can't be reached from inside this agent's sandbox: run `loadcap doctor` in a terminal"
    elif os.environ.get("LOADCAP_URL"):
        return TODO, name, "nothing answers at LOADCAP_URL=%s" % url
    elif not _port_busy(service.port()):
        never = not os.path.exists(os.environ.get("LOADCAP_DB") or os.path.join(service.home(), "state.db"))
        return TODO, name, "loadcap is not running: loadcap start%s" % (
            " (to have it start at every login: loadcap init)" if never else "")
    return TODO, name, "what answers at %s does not look like loadcap. If it is another program, stop it, or move loadcap: `loadcap start` shows how" % url


def check_service():
    name, on_demand = "login", ("after a restart nothing is queued until `loadcap start` or a `loadcap run` in a terminal: "
                               "an agent's hook or sandbox can't start it")
    if not service.is_default():
        return NOTE, name, "with LOADCAP_PORT or LOADCAP_HOME set, nothing is started when you log in; " + on_demand
    if system.login_there is not None:
        return (OK, name, "loadcap is among the programs that start when you log in") if system.login_there(service.home()) else \
            (NOTE, name, "loadcap does not start when you log in; %s. To change that: loadcap init" % on_demand)
    if not os.path.exists(service.plist_path() if service.is_mac() else service.unit_path()):
        return NOTE, name, "loadcap does not start when you log in; %s%s" % (
            on_demand, ". To change that: loadcap init" if service.is_mac() or service.systemd_available() else "")
    if not service.is_mac() and not service.systemd_available():
        return NOTE, name, "there is no systemd session here to start loadcap at login; " + on_demand
    if not (service.launchd_loaded() if service.is_mac() else _systemd_active()):
        return TODO, name, "loadcap is set to start when you log in, but %s does not run it: loadcap start" % (
            "launchd" if service.is_mac() else "systemd")
    return OK, name, "loadcap's login service is installed and active"


def check_helpers():
    """The two small Swift programs of macOS, and the compiler they need."""
    name, state = "helpers", {}
    does = {"sleepwatch": "prepare jobs for sleep", "fanwatch": "read the fan speed"}
    for h in install.HELPERS:
        src, dst = os.path.join(install.SRC, h + ".swift"), os.path.join(install.bin_dir(), h)
        state[h] = "missing" if not install.runnable(dst) else \
            "old" if os.path.exists(src) and os.path.getmtime(dst) < os.path.getmtime(src) else "fine"
    if all(v == "fine" for v in state.values()):
        return OK, name, "the helpers for sleep and fan speed are installed"
    todo = "loadcap init" if install.find_swiftc() else "xcode-select --install, then loadcap init"
    gone = [h for h in state if state[h] == "missing"]
    if gone:
        return NOTE, name, "loadcap can't %s, as %s %s not built. To add this: %s" % (
            " or ".join(does[h] for h in gone), " and ".join(gone), "is" if len(gone) == 1 else "are", todo)
    return TODO, name, "%s left from an older version: %s" % (
        " and ".join(h for h in state if state[h] == "old") + (" is" if list(state.values()).count("old") == 1 else " are"), todo)


def check_priority():
    if not os.path.exists(TASKPOLICY):
        return NOTE, "priority", "%s is missing, so loadcap can't move jobs to the background; `loadcap cap` still works" % TASKPOLICY
    return None


def check_memory_pressure():
    try:
        with open(PSI_MEMORY) as f:
            f.readline()
    except OSError:
        return NOTE, "memory", "this Linux does not report memory pressure (PSI), so loadcap notices later when memory runs short"
    return None


def check_relay(settings=None):
    """The optional relay: one line for its address and one for its token. None: there is no relay."""
    st = _settings() if settings is None else settings
    url = str((st or {}).get("public_site_url") or "").strip()
    if not url:
        return None
    if url.lower().startswith("https://"):
        out = [(OK, "relay", "its address is %s" % url)]
    else:
        out = [(TODO, "relay", "%s is not https, and the token is sent there: use an https:// address" % url)]
    token, name = os.path.join(service.home(), "relay.token"), "relay token"
    if os.environ.get("LOADCAP_RELAY_TOKEN", "").strip():       # (blank is no token for the coordinator either)
        return out + [(NOTE, name, "LOADCAP_RELAY_TOKEN is set in this shell; whether the coordinator has it too can't be seen from here")]
    if not os.path.exists(token):
        return out + [(TODO, name, "%s is missing: write the token there%s, or set LOADCAP_RELAY_TOKEN" % (
            token, "" if system.WINDOWS else " with mode 600"))]
    if not os.path.isfile(token):
        return out + [(TODO, name, "%s is not a file: write the token there" % token)]
    mode = stat.S_IMODE(os.stat(token).st_mode)
    try:
        with open(token, "rb") as f:
            empty = not f.read().strip()
    except OSError as e:
        return out + [(TODO, name, "%s cannot be read (%s)%s" % (token, e.strerror, "" if system.WINDOWS else ": chmod 600 " + token))]
    if empty:
        return out + [(TODO, name, "%s is empty: write the token there, or set LOADCAP_RELAY_TOKEN" % token)]
    if system.WINDOWS:          # (the mode says nothing there; the user's folder is private)
        return out + [(OK, name, "is in %s" % token)]
    if mode & 0o077:
        return out + [(TODO, name, "other users can read %s (mode %03o): chmod 600 %s" % (token, mode, token))]
    return out + [(OK, name, "is in %s, and only you can read it" % token)]


# ------------------------------------------------------------------------------------------------ all of it
def _listed(got):
    return got if isinstance(got, list) else [got] if got else []


def installed():
    todo = [("coordinator", check_coordinator), ("login", check_service)]
    if service.is_mac():
        todo += [("helpers", check_helpers), ("priority", check_priority)]
    if platform.system() == "Linux":
        todo.append(("memory", check_memory_pressure))
    todo.append(("relay", check_relay))
    for name, look in todo:
        yield from check.guarded(name, lambda: _listed(look()), TODO if name == "coordinator" else NOTE)


def run(say=print, quick=False):
    """-> exit code: 1 when something is left to do."""
    lines = []

    def told(found):
        for ln in found:
            lines.append(ln)
            say(check.line(*ln))
    told(installed())
    up = any(ln[:2] == (OK, "coordinator") for ln in lines)
    found = check.agent_lines(up)
    told(found)
    if up and not quick:
        told(check.guarded("queue", lambda: check.queue_line(say)))
    if check.new_sessions(found):
        say(check.new_sessions(found))
    n = sum(ln[0] == TODO for ln in lines)
    if n:
        say("%d thing%s left to do: see TO DO above." % (n, "" if n == 1 else "s"))
    else:
        say("Everything that %s works%s." % (
            "could be checked" if any(ln[2].startswith(check.UNCHECKED) for ln in lines) else "is set up",
            "" if any(ln[:2] == (OK, "queue") for ln in lines) else " (the queue was not tried)"))
    return 1 if n else 0
