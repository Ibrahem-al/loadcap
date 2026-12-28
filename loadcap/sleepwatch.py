"""The sleep watcher on Linux, what helpers/sleepwatch.swift is on macOS: python -m loadcap.sleepwatch <coordinator pid> <port>

systemd-logind says PrepareForSleep(true) before the machine sleeps and waits for those who hold a "delay" lock, at most
InhibitDelayMaxSec (5 s unless logind.conf says otherwise). loadcap has no D-Bus library: gdbus hears the signal (`busctl monitor`
is refused to a normal user) and systemd-inhibit holds the lock. Both end with this process, which ends with the coordinator."""
import os
import select
import shutil
import subprocess
import sys
import time
import urllib.request

# gdbus notices only at its next line that nobody reads it, so the shell ends it when this process is gone (its stdin closes)
MONITOR = ("gdbus monitor --system --dest org.freedesktop.login1 --object-path /org/freedesktop/login1 & "
           "exec >&-; read -r _; kill $! 2>/dev/null")
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def present():
    """Whether sleep can be watched here: logind runs, and both tools are installed."""
    return os.path.isdir("/run/systemd/seats") and all(shutil.which(tool) for tool in ("gdbus", "systemd-inhibit"))


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


def post(port, path, timeout):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), b"{}", {"Content-Type": "application/json"})
    try:
        with _direct.open(req, timeout=timeout) as r:
            log("%s -> %s" % (path, r.read(300).decode("utf-8", "replace")))
    except Exception as e:          # the machine sleeps and wakes all the same
        log("%s failed: %s" % (path, e))


def take_lock():
    """Sleep waits for this process: until its stdin closes, or it is gone."""
    return subprocess.Popen(["systemd-inhibit", "--what=sleep", "--mode=delay", "--who=loadcap", "--why=pausing jobs", "cat"],
                            stdin=subprocess.PIPE)


def main(argv=None):
    parent, port = (int(a) for a in (sys.argv[1:] if argv is None else argv))
    # (a session of its own: Ctrl-C on the coordinator would end the shell alone)
    monitor = subprocess.Popen(["sh", "-c", MONITOR], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    lock = take_lock()
    log("sleepwatch running (parent %d)" % parent)
    rest = b""
    while os.getppid() == parent:
        if not select.select([monitor.stdout], [], [], 5)[0]:
            continue
        got = os.read(monitor.stdout.fileno(), 65536)
        if not got:
            log("gdbus ended")
            return 1
        *lines, rest = (rest + got).split(b"\n")
        for line in lines:
            if b".PrepareForSleep (true" in line:
                log("will sleep: asking coordinator to checkpoint and pause jobs")
                post(port, "/system/sleep", timeout=22)
                lock.communicate()
                log("sleep allowed")
            elif b".PrepareForSleep (false" in line:
                log("woke up")
                lock = take_lock()
                post(port, "/system/wake", timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
