"""`loadcap doctor`: does everything work, and what is left to do?

First what is installed: files are only read, the coordinator and the service manager only asked. Then the agents and two tiny
test jobs (check.py). It changes no setting and starts no coordinator. One line per finding, in words that need no knowledge of
loadcap; what is always there (taskpolicy on macOS) is only named when it is missing.
"""
import json
import os
import platform
import shutil
import sqlite3
import stat
import subprocess
import urllib.request

from . import __version__, agents, check, install, run_memory, run_wait, service, shims, system
from .check import NOTE, OK, TODO
from .core import settings_table
from .core.config import ISOLATED, TASKPOLICY

PSI_MEMORY = "/proc/pressure/memory"


def _database():
    return os.environ.get("LOADCAP_DB") or os.path.join(service.home(), "state.db")


def _state():
    try:
        return check._get("/state", 5)
    except Exception:
        return None


def _server_version():
    """The version of the coordinator there, or None: many other servers answer "ok" on /health as well."""
    st = _state()
    srv = st.get("server") if isinstance(st, dict) else None
    version = srv.get("version") if isinstance(srv, dict) else None
    return version if isinstance(version, str) and version else None


def _settings():
    """The coordinator's settings: from it when it runs, else read-only from its database. -> dict or None."""
    if service.healthy(timeout=0.5):
        try:
            doc = check._get("/settings", 5)
            if isinstance(doc, dict):
                return doc
        except Exception:
            pass
    return _stored_settings()


def _stored_settings():
    """The settings as they are in the database, right or wrong. -> dict or None."""
    if not os.path.isfile(_database()):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(_database()), uri=True, timeout=1)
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
            out[k] = v                  # (text is stored as it is, without quotes)
    return out


def _systemd_active():
    if not shutil.which("systemctl"):
        return False
    try:
        return service.systemctl("is-active", "--quiet", service.UNIT, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ------------------------------------------------------------------------------- what is installed: (state, name, words)
def check_coordinator():
    name, url = "coordinator", service.url()
    if service.healthy(timeout=3.0):
        version = _server_version()
        st = (_state() or {}) if version else {}
        full, locked = run_wait.disk_full(st), (st.get("server") or {}).get("database_locked")
        if full:
            return TODO, name, "the disk is full: " + full
        if locked:
            return TODO, name, run_wait.locked(locked, service.locked_by())
        if version == __version__:
            return OK, name, "loadcap runs in the background (version %s, %s)" % (version, url)
        if version:
            return TODO, name, check.other_version(version)
    elif service.sandboxed():
        return TODO, name, "can't be reached from inside this agent's sandbox: run `loadcap doctor` in a terminal"
    elif os.environ.get("LOADCAP_URL") and not service.own_url():
        return TODO, name, "nothing answers at LOADCAP_URL=%s" % url
    elif not service.port_busy():
        return TODO, name, "loadcap is not running: loadcap start%s" % (
            "" if os.path.exists(_database()) else " (to have it start at every login: loadcap init)")
    if service._seems_there():
        return TODO, name, "loadcap is running, but could not be checked at %s. Please try again in a few seconds" % url
    return TODO, name, "what answers at %s does not look like loadcap. If it is another program, stop it, or move loadcap: `loadcap start` shows how" % url


def check_service():
    name, on_demand = "login", "`loadcap run` starts loadcap when it is needed"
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
    gone = service.missing_python()
    if gone:
        return TODO, name, "the login service would start %s, which is gone: loadcap init" % gone
    if not (service.launchd_loaded() and not service._between_restarts("launchd") if service.is_mac() else _systemd_active()):
        manager = "launchd" if service.is_mac() else "systemd"
        if service.healthy():       # (`loadcap start` has done without it)
            return NOTE, name, "loadcap runs, but %s does not run its login service. To try that again: loadcap init" % manager
        return TODO, name, "loadcap is set to start when you log in, but %s does not run it: loadcap start" % manager
    return OK, name, "loadcap's login service is installed and active"


def check_helpers():
    """The two small Swift programs of macOS, and the compiler they need."""
    name, gone, old = "helpers", [], []
    if ISOLATED:        # (app.py starts neither of them)
        return NOTE, name, "with a port or data folder of its own, loadcap does not prepare jobs for sleep or read the fan speed"
    does = {"sleepwatch": "prepare jobs for sleep", "fanwatch": "read the fan speed"}
    for h in install.HELPERS:
        src, dst = os.path.join(install.SRC, h + ".swift"), os.path.join(install.bin_dir(), h)
        if not install.runnable(dst):
            gone.append(h)
        elif os.path.exists(src) and not install.helper_current(src, dst):
            old.append(h)
    if not gone and not old:
        return OK, name, "the helpers for sleep and fan speed are installed"
    todo = "loadcap init" if install.find_swiftc() else "xcode-select --install, then loadcap init"
    those = " and ".join(gone or old) + (" is" if len(gone or old) == 1 else " are")
    if gone:
        return NOTE, name, "loadcap can't %s, as %s not built. To add this: %s" % (" or ".join(does[h] for h in gone), those, todo)
    return TODO, name, "%s left from an older version: %s" % (those, todo)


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


def check_settings():
    """What was set and is not in force. None: nothing."""
    return [(TODO, "settings", w + ". Set it again in the dashboard or with PUT /settings")
            for w in settings_table.stored((_stored_settings() or {}).items())[1]] + \
           [(TODO, "config.json", "%s: %s" % (run_memory.config_path(), p)) for p in run_memory.config_problems()]


def check_relay():
    """The optional relay: one line for its address and one for its token. None: there is no relay."""
    url = str((_settings() or {}).get("public_site_url") or "").strip()
    if not url:
        return None
    url = run_wait.plain(url, 300)
    address = (OK, "its address is %s" % url) if url.lower().startswith("https://") else \
        (TODO, "%s is not https, and the token is sent there: use an https:// address" % url)
    return [(state, name, words) for name, (state, words) in (("relay", address), ("relay token", _relay_token()))]


def _relay_token():
    token = os.path.join(service.home(), "relay.token")
    if os.environ.get("LOADCAP_RELAY_TOKEN", "").strip():       # (blank is no token for the coordinator either)
        return NOTE, "LOADCAP_RELAY_TOKEN is set in this shell; whether the coordinator has it too can't be seen from here"
    if not os.path.exists(token):
        return TODO, "%s is missing: write the token there%s, or set LOADCAP_RELAY_TOKEN" % (token, "" if system.WINDOWS else " with mode 600")
    if not os.path.isfile(token):
        return TODO, "%s is not a file: write the token there" % token
    mode = stat.S_IMODE(os.stat(token).st_mode)
    try:
        with open(token, "rb") as f:
            empty = not f.read().strip()
    except OSError as e:
        return TODO, "%s cannot be read (%s)%s" % (token, e.strerror, "" if system.WINDOWS else ": chmod 600 " + token)
    if empty:
        return TODO, "%s is empty: write the token there, or set LOADCAP_RELAY_TOKEN" % token
    if system.WINDOWS:          # (the mode says nothing there; the user's folder is private)
        return OK, "is in %s" % token
    if mode & 0o077:
        return TODO, "other users can read %s (mode %03o): chmod 600 %s" % (token, mode, token)
    return OK, "is in %s, and only you can read it" % token


def check_shims():
    """One line for all of them. None: there are none."""
    found = shims.lines()
    broken = ["%s: %s" % (name, words) for state, name, words in found if state == "broken"]
    if broken:
        return TODO, "shims", "; ".join(broken)
    away = [name for state, name, _ in found if state]
    if away:
        return NOTE, "shims", "the shims for %s are not first in PATH here. That is right if only one agent or project uses them; " \
                              "else see `loadcap shims`" % ", ".join(away)
    return (OK, "shims", "heavy calls of %s wait for their turn" % ", ".join(name for _, name, _ in found)) if found else None


def check_cursor():
    """The Cursor rule of the project in this folder. (A note: the project's other people may have another version or system.)"""
    rule = None if os.path.islink(agents.CURSOR_RULE) else agents._read(agents.CURSOR_RULE)
    if rule not in (None, agents.cursor_rule_text()):
        return NOTE, "the rule in this folder differs from the one of this version: loadcap agents install --cursor ."
    return None


# ------------------------------------------------------------------------------------------------ all of it
def installed():
    todo = [("coordinator", check_coordinator), ("login", check_service)]
    if service.is_mac():
        todo += [("helpers", check_helpers), ("priority", check_priority)]
    if platform.system() == "Linux":
        todo.append(("memory", check_memory_pressure))
    todo += [("settings", check_settings), ("relay", check_relay), ("shims", check_shims), ("Cursor", check_cursor)]
    for name, look in todo:
        yield from check.guarded(name, look, TODO if name == "coordinator" else NOTE)


def run(say=print, quick=False, as_json=False):
    """-> exit code: 1 when something is left to do."""
    lines = []
    out = (lambda *_: None) if as_json else say

    def told(found):
        for ln in found:
            lines.append(ln)
            out(check.line(*ln))
    told(installed())
    up = any(ln[:2] == (OK, "coordinator") for ln in lines)
    found = check.agent_lines(up)
    told(found)
    tried = check.guarded("queue", lambda: check.queue_line(out)) if up and not quick else []
    told(tried)
    n = sum(ln[0] == TODO for ln in lines)
    if as_json:
        say(json.dumps({
            "schema": 1,
            "version": __version__,
            "todo": n,
            "checks": [
                {"name": name, "state": "todo" if state == TODO else state, "words": check.short_home(words)}
                for state, name, words in lines
            ],
        }, indent=2))
        return 1 if n else 0
    if check.new_sessions(found):
        say(check.new_sessions(found))
    check.first_day(say, tried)
    if n:
        say("%d thing%s left to do: see TO DO above." % (n, "" if n == 1 else "s"))
    else:
        say("Everything that %s works%s. Of the agents, only Codex, Claude Code and Gemini CLI are checked." % (
            "could be checked" if any(ln[2].startswith(check.UNCHECKED) for ln in lines) else "is set up",
            "" if any(ln[:2] == (OK, "queue") for ln in lines) else " (the queue was not tried)"))
    return 1 if n else 0
