"""`loadcap install` / `loadcap uninstall`: the home folder, the macOS helpers and the background service.

Idempotent: running install again rewrites the same files and reloads the service. Nothing here needs
root. uninstall leaves the data in the loadcap home unless --purge is given.
"""
import os
import platform
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

from . import service, system

HELPERS = ("sleepwatch", "fanwatch")
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helpers")


def bin_dir():
    return os.path.join(service.home(), "bin")


def make_home():
    for d in ("", "logs", "run", "bin"):
        os.makedirs(os.path.join(service.home(), d), exist_ok=True)


def find_swiftc():
    """The Swift compiler, or None. Without the Command Line Tools /usr/bin/swiftc is a stub that opens a dialog to install them."""
    swiftc = shutil.which("swiftc")
    if swiftc == "/usr/bin/swiftc" and subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode != 0:
        return None
    return swiftc


def runnable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def compile_helpers(say=print, force=False):
    """Build the Swift helpers into $LOADCAP_HOME/bin with swiftc. Skipped (with a message) when this is
    not macOS or swiftc is missing: the coordinator then runs without sleep/wake handling and fan readings.
    -> {name: "built" | "up to date" | "skipped: why" | "failed: why"}"""
    out = {}
    if platform.system() != "Darwin":
        return {h: "skipped: macOS only" for h in HELPERS}
    swiftc = find_swiftc()
    if not swiftc:
        say("swiftc not found (install the Xcode Command Line Tools: xcode-select --install); "
            "skipping the sleep/wake and fan helpers")
        return {h: "skipped: no swiftc" for h in HELPERS}
    procs = {}
    for h in HELPERS:
        src, dst = os.path.join(SRC, h + ".swift"), os.path.join(bin_dir(), h)
        if not force and runnable(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            out[h] = "up to date"
            continue
        tmp = dst + ".tmp%d" % os.getpid()
        procs[h] = (subprocess.Popen([swiftc, "-O", "-o", tmp, src], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True), tmp, dst)
    for h, (p, tmp, dst) in procs.items():       # both compile at once: init stays well under a minute
        log, _ = p.communicate(timeout=300)
        if p.returncode == 0 and os.path.exists(tmp):
            os.replace(tmp, dst)
            out[h] = "built"
        else:
            try:
                os.remove(tmp)
            except OSError:
                pass
            out[h] = "failed: " + (log or "").strip().splitlines()[-1:][0] if (log or "").strip() else "failed"
    return out


def _path_env():
    dirs = ["/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin", "/usr/local/bin",
            os.path.dirname(service.stable_path(sys.executable))]
    seen, keep = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            keep.append(d)
    return ":".join(keep)


def _service_env():
    env = {"PATH": _path_env(), "PYTHONUNBUFFERED": "1"}
    pp = service.package_parent()
    if not any(pp == p for p in sys.path if "site-packages" in p):
        env["PYTHONPATH"] = pp           # a source checkout, not an installed package
    for k in ("LOADCAP_HOME", "LOADCAP_PORT", "LOADCAP_ALLOW_RELAUNCH"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def plist_text():
    log = os.path.join(service.home(), "logs", "coordinator.log")
    args = "".join("\n    <string>%s</string>" % escape(a) for a in service.server_argv())
    env = "".join("\n    <key>%s</key><string>%s</string>" % (escape(k), escape(v)) for k, v in sorted(_service_env().items()))
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>{args}
  </array>
  <key>WorkingDirectory</key><string>{home}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>AbandonProcessGroup</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>EnvironmentVariables</key>
  <dict>{env}
  </dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
""".format(label=service.LABEL, args=args, home=escape(service.home()), env=env, log=escape(log))


def _sd_escape(s):
    """A value for a systemd unit file: % starts a specifier there (%h, %u, ...), so it is doubled."""
    return str(s).replace("%", "%%")


def _sd_quote(arg):
    """One ExecStart= word: quoted (with \\ and \" escaped) unless it is plain, so a path with spaces stays
    one argument. $ would expand an environment variable, so it is doubled."""
    s = _sd_escape(arg).replace("$", "$$")
    if s and all(c.isalnum() or c in "/._-+=:,@" for c in s):
        return s
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


def unit_text():
    env = "".join('Environment="%s=%s"\n' % (k, _sd_escape(v).replace("\\", "\\\\").replace('"', '\\"'))
                  for k, v in sorted(_service_env().items()))
    argv = " ".join(_sd_quote(a) for a in service.server_argv())
    return """[Unit]
Description=loadcap compute coordinator (127.0.0.1:{port})

[Service]
ExecStart={argv}
WorkingDirectory={home}
{env}StandardOutput=append:{log}
StandardError=append:{log}
Restart=always
RestartSec=10
# a job loadcap launched keeps running when the coordinator restarts
KillMode=process

[Install]
WantedBy=default.target
""".format(port=service.port(), argv=argv, home=_sd_escape(service.home()), env=env,
           log=_sd_escape(os.path.join(service.home(), "logs", "coordinator.log")))


def _write_if_changed(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


def install_service(say=print, load=True):
    """-> a short description of what was done."""
    if not service.is_default():
        return ("skipped: only the default port (7777) and data folder (~/.loadcap) get one; "
                "`loadcap run` starts the coordinator when it is needed")
    if load and not service.healthy() and service.port_busy():
        return "skipped: port %d is already used by another program" % service.port()
    if system.login_start is not None:
        return system.login_start(service.home(), service.package_parent())
    if platform.system() == "Darwin":
        path = service.plist_path()
        _write_if_changed(path, plist_text())
        if not load:
            return "wrote %s (not loaded)" % path
        if service.launchd_loaded():        # always a restart: after an upgrade the file is often the same
            service.launchd_unload()
        r = service._launchctl("bootstrap", "gui/%d" % os.getuid(), path)
        if r.returncode != 0 and not service.launchd_loaded():
            return "wrote %s but launchctl bootstrap failed: %s" % (path, (r.stderr or r.stdout).strip())
        return "launchd agent %s (%s)" % (service.LABEL, path)
    if shutil.which("systemctl"):
        path = service.unit_path()
        if load and not service.systemd_available():
            return ("skipped: no systemd user session here (a container, WSL without systemd, su); "
                    "`loadcap run` starts the coordinator when it is needed")
        _write_if_changed(path, unit_text())
        if not load:
            return "wrote %s (not enabled)" % path
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=20)
        r = subprocess.run(["systemctl", "--user", "enable", "--now", service.UNIT], capture_output=True, text=True,
                           timeout=30)
        if r.returncode != 0:
            return "wrote %s but `systemctl --user enable --now` failed: %s" % (path, r.stderr.strip())
        subprocess.run(["systemctl", "--user", "restart", service.UNIT], capture_output=True, timeout=30)
        return "systemd user unit %s (%s)" % (service.UNIT, path)
    return "skipped: no launchd or systemd here; `loadcap run` starts the coordinator when it is needed"


def install(say=print, load=True, helpers=True):
    try:
        make_home()
    except OSError as e:
        print("loadcap: %s" % service.home_unusable(e), file=sys.stderr)
        return False
    say("home:     %s" % service.home())
    if helpers:
        for h, st in compile_helpers(say).items():
            say("helper:   %-10s %s" % (h, st))
    if load:        # one started by `loadcap run` would keep the port from the service, or be an older version
        service.stop_detached()
    say("service:  %s" % install_service(say, load=load))
    if load:
        up = service.start(quiet=True, wait=30)
        say("running:  %s" % ("yes, " + service.url() if up else "no: " + service.problem))
        return up
    return True


def not_ours():
    """What else is in a data folder that LOADCAP_HOME names: with LOADCAP_HOME=~ it would be everything the user has."""
    path = service.home()
    if path == os.path.expanduser("~/.loadcap") or not os.path.isdir(path):
        return []
    return sorted(n for n in os.listdir(path) if not n.startswith("state.db") and n not in (
        "logs", "run", "bin", "config.json", "relay.token", ".DS_Store"))


def uninstall(say=print, purge=False):
    up = service.healthy()
    if not service.is_default():
        pass                                # the service belongs to the default instance: leave it alone
    elif system.login_start is not None:
        done = system.login_remove(service.home())
        if done:
            say(done)
    elif platform.system() == "Darwin":
        if service.launchd_loaded():
            service.launchd_unload()
            say("unloaded launchd agent %s" % service.LABEL)
        if os.path.exists(service.plist_path()):
            os.remove(service.plist_path())
            say("removed %s" % service.plist_path())
    elif os.path.exists(service.unit_path()):
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "disable", "--now", service.UNIT], capture_output=True, timeout=30)
        os.remove(service.unit_path())
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=20)
        say("removed %s" % service.unit_path())
    service.stop(quiet=True)
    if up and not service.healthy():
        say("stopped the coordinator")
    ok = True
    others = not_ours() if purge else []
    if others:                  # (its bin or logs may be the user's too, so nothing in there is deleted)
        say("kept %s: loadcap did not make everything in it (%s%s). Delete what you don't need yourself" % (
            service.home(), ", ".join(others[:3]), ", ..." if len(others) > 3 else ""))
        ok = False
    elif purge:
        path = service.home()
        shutil.rmtree(path, ignore_errors=True)
        try:
            os.lstat(path)                   # unlike exists(), also detects a dangling symlink
        except (FileNotFoundError, NotADirectoryError):
            say("removed %s" % path)
        except OSError:
            say("could not verify removal of %s" % path)
            ok = False
        else:
            say("could not remove all of %s" % path)
            ok = False
    else:
        say("kept %s (job history and settings); `loadcap uninstall --purge` removes it" % service.home())
    say("If you set up agents, undo that before you remove the package: `loadcap agents uninstall --all` "
        "and, for each Cursor project, `loadcap agents uninstall --cursor DIR`.\n"
        "Then remove it the way you installed it: `brew uninstall loadcap`, `pipx uninstall loadcap` or "
        "`uv tool uninstall loadcap`.")
    return ok
