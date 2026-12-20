"""`loadcap doctor`: read-only checks of the installation, the service, the helpers and the setup.

Every check prints one line with ok / warning / problem and, when something can be done about it, a
hint. Nothing here changes anything: files are only read, the coordinator only asked, and the service
manager only queried. Exit status: 0 when there are no problems, 1 otherwise (warnings do not count).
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
from collections import namedtuple

from . import __version__, agents, install, service

OK = "ok"
WARNING = "warning"
PROBLEM = "problem"

Check = namedtuple("Check", "status name detail hint")

PSI_MEMORY = "/proc/pressure/memory"


def _check(status, name, detail, hint=""):
    return Check(status, name, detail, hint)


def _get_json(path, timeout=5):
    with urllib.request.urlopen(service.url() + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def _server_version():
    try:
        st = _get_json("/state")
    except Exception:
        return None
    srv = st.get("server") if isinstance(st, dict) else None
    return srv.get("version") if isinstance(srv, dict) else None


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
    if not os.path.exists(path):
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


# ----------------------------------------------------------------------------------------------- checks
def check_coordinator():
    url = service.url()
    if not service.healthy(timeout=1.0):
        return _check(PROBLEM, "coordinator", "not answering at %s" % url,
                      "start it with `loadcap start` (or `loadcap install` to set up the service)")
    version = _server_version()
    if not version:
        return _check(WARNING, "coordinator", "healthy at %s, version unknown" % url,
                      "the coordinator did not report its version")
    if version != __version__:
        return _check(WARNING, "coordinator", "healthy at %s, version %s but the CLI is %s" % (url, version, __version__),
                      "restart it after an upgrade: `loadcap shutdown && loadcap start`")
    return _check(OK, "coordinator", "healthy at %s, version %s" % (url, version))


def check_service():
    if service.is_mac():
        path = service.plist_path()
        if not os.path.exists(path):
            return _check(WARNING, "service", "no launchd agent installed", "`loadcap install` sets it up")
        if not service.launchd_loaded():
            return _check(WARNING, "service", "launchd agent installed but not loaded",
                          "`loadcap start` loads and starts it")
        return _check(OK, "service", "launchd agent %s loaded" % service.LABEL)
    path = service.unit_path()
    if not os.path.exists(path):
        return _check(WARNING, "service", "no systemd user unit installed",
                      "`loadcap install` sets it up (or use `loadcap start` without a service)")
    if not service.systemd_available():
        return _check(WARNING, "service", "unit installed but no systemd user session", "start it with `loadcap start`")
    if not _systemd_active():
        return _check(WARNING, "service", "systemd user unit installed but not running",
                      "`systemctl --user start %s` or `loadcap start`" % service.UNIT)
    return _check(OK, "service", "systemd user unit %s running" % service.UNIT)


def check_helpers():
    missing, stale, fresh = [], [], []
    for h in install.HELPERS:
        src = os.path.join(install.SRC, h + ".swift")
        dst = os.path.join(install.bin_dir(), h)
        if not os.path.exists(dst):
            missing.append(h)
        elif os.path.exists(src) and os.path.getmtime(dst) < os.path.getmtime(src):
            stale.append(h)
        else:
            fresh.append(h)
    if missing or stale:
        parts = []
        if missing:
            parts.append("missing: " + ", ".join(missing))
        if stale:
            parts.append("older than their sources: " + ", ".join(stale))
        return _check(WARNING, "helpers", "; ".join(parts), "`loadcap install` recompiles them")
    return _check(OK, "helpers", "%s compiled and up to date" % ", ".join(fresh))


def check_swiftc():
    found = shutil.which("swiftc")
    if found:
        return _check(OK, "swiftc", "found at %s" % found)
    return _check(WARNING, "swiftc", "not found", "install the Xcode Command Line Tools: `xcode-select --install`")


def check_priority():
    """taskpolicy on macOS; the Linux equivalent is nice/renice (there is no background-priority backend yet)."""
    if service.is_mac():
        found = shutil.which("taskpolicy") or ("/usr/sbin/taskpolicy" if os.path.exists("/usr/sbin/taskpolicy") else None)
        if found:
            return _check(OK, "priority", "taskpolicy found at %s" % found)
        return _check(WARNING, "priority", "taskpolicy not found", "throttling still works with signal slices")
    missing = [t for t in ("nice", "renice") if not shutil.which(t)]
    if missing:
        return _check(WARNING, "priority", "%s not found" % ", ".join(missing), "throttling still works with signal slices")
    return _check(OK, "priority", "nice/renice present (Linux has no background-priority backend: level 1 and Tier 3 "
                                 "are no-ops, slicing still works)")


def check_memory_pressure():
    try:
        with open(PSI_MEMORY) as f:
            f.readline()
    except OSError:
        return _check(WARNING, "pressure", "no PSI memory pressure source (%s)" % PSI_MEMORY,
                      "loadcap treats memory pressure as normal; enable CONFIG_PSI in the kernel")
    return _check(OK, "pressure", "PSI memory pressure available (%s)" % PSI_MEMORY)


def check_port():
    port = service.port()
    if not _port_busy(port):
        return _check(OK, "port", "%d is free" % port)
    if service.healthy(timeout=0.5, base="http://127.0.0.1:%d" % port):
        return _check(OK, "port", "%d is used by the loadcap coordinator" % port)
    return _check(PROBLEM, "port", "%d is used by another program" % port,
                  "free it, or run loadcap on another port with LOADCAP_PORT")


def check_relay(settings=None):
    """-> one Check for the relay URL and one for its token (or a single ok line when no relay is set)."""
    st = _settings() if settings is None else settings
    if st is None:
        return [_check(WARNING, "relay", "settings unreadable (the coordinator is not running)",
                       "start the coordinator to check the relay settings")]
    url = str(st.get("public_site_url") or "").strip()
    if not url:
        return [_check(OK, "relay", "no relay configured (public_site_url is empty)")]
    out = []
    if url.lower().startswith("https://"):
        out.append(_check(OK, "relay url", "%s (https)" % url))
    else:
        out.append(_check(PROBLEM, "relay url", "%s is not https" % url,
                          "the publish token is sent there: use an https:// address"))
    token = os.path.join(service.home(), "relay.token")
    if os.environ.get("LOADCAP_RELAY_TOKEN"):
        out.append(_check(OK, "relay token", "set in LOADCAP_RELAY_TOKEN (no token file needed)"))
    elif not os.path.exists(token):
        out.append(_check(PROBLEM, "relay token", "%s is missing" % token,
                          "write the relay token there with mode 600, or set LOADCAP_RELAY_TOKEN"))
    else:
        mode = stat.S_IMODE(os.stat(token).st_mode)
        if mode != 0o600:
            out.append(_check(WARNING, "relay token", "%s has mode %03o" % (token, mode),
                              "`chmod 600 %s` (other users can read the token)" % token))
        else:
            out.append(_check(OK, "relay token", "%s exists with mode 600" % token))
    return out


def check_agents():
    out = []
    detected = set(agents.detected())
    for name in agents.TARGETS:
        path = agents.target_path(name)
        try:
            with open(path) as f:
                text = f.read()
        except OSError:
            text = ""
        if agents.BEGIN in text and agents.END in text:
            out.append(_check(OK, "agent %s" % name, "rules block in %s" % path))
        elif name in detected:
            out.append(_check(WARNING, "agent %s" % name, "detected but no rules block in %s" % path,
                              "`loadcap agents install --%s`" % name))
        else:
            out.append(_check(OK, "agent %s" % name, "not detected"))
    return out


def checks():
    out = [check_coordinator(), check_service()]
    if service.is_mac():
        out.extend([check_helpers(), check_swiftc()])
    out.append(check_priority())
    if platform.system() == "Linux":
        out.append(check_memory_pressure())
    out.append(check_port())
    out.extend(check_relay())
    out.extend(check_agents())
    return out


def format_check(c):
    line = "%-7s %-12s %s" % (c.status, c.name, c.detail)
    if c.hint:
        line += "  -> " + c.hint
    return line


def run(say=print):
    cs = checks()
    for c in cs:
        say(format_check(c))
    return 1 if any(c.status == PROBLEM for c in cs) else 0
