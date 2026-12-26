"""Linux background priority: the nice value of a session's scheduler autogroup.

An unprivileged user cannot take back a higher nice value or SCHED_IDLE, and ionice and CPU affinity are
inherited by every child, also by one that leaves the job. An autogroup belongs to the session: its value
goes up and down again without root, everything in the session shares it, and a process that calls setsid()
gets a new one at 0. It moves CPU time only for processes in the root CPU cgroup (see docs/architecture.md).

An autogroup's name ("/autogroup-12") is never used again until the next boot, so it says exactly which
object was changed, whatever has become of the pids in it."""
import os
import time

NICE = 19
ENABLED = "/proc/sys/kernel/sched_autogroup_enabled"
ROOT_CONTROL = "/sys/fs/cgroup/cgroup.subtree_control"
# the kernel lets an unprivileged user write autogroup values once per 100 ms, machine-wide
TRIES, RETRY_S = 4, 0.11


def _text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _parse(text):
    """(name, nice) from the contents of /proc/<pid>/autogroup, or None."""
    words = (text or "").split()
    if len(words) != 3 or words[1] != "nice":
        return None
    name, nice = words[0], words[2]
    if not name.startswith("/autogroup-") or not name[11:].isdigit():      # (it also goes into the watchdog's script)
        return None
    try:
        return name, int(nice)
    except ValueError:
        return None


def read(pid):
    """(name, nice) of the autogroup the process is in, or None."""
    return _parse(_text("/proc/%d/autogroup" % int(pid)))


def effective(pid):
    """Would the autogroup's nice value move any CPU time for this process? Only with autogroups on and the
    process in the root CPU cgroup: inside any other (systemd's user.slice with the cpu controller, most
    containers) the kernel does not look at them."""
    if (_text(ENABLED) or "").strip() != "1":
        return False
    v2 = None
    for line in (_text("/proc/%d/cgroup" % int(pid)) or "").splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        if "cpu" in parts[1].split(","):        # a cgroup v1 (or hybrid) CPU hierarchy decides
            return parts[2] == "/"
        if not parts[1]:
            v2 = parts[2]
    if v2 == "/":
        return True
    control = _text(ROOT_CONTROL)
    return v2 is not None and control is not None and "cpu" not in control.split()


def write(pid, name, nice):
    """Set the nice value of autogroup `name` through its member `pid`. The open file stays bound to that
    process (never to a later one with the same pid), and nothing is written if it is in another autogroup.
    -> written. Raises BlockingIOError if the kernel's 100 ms limit never let up."""
    try:
        fd = os.open("/proc/%d/autogroup" % int(pid), os.O_RDWR)
    except OSError:                             # gone, or not ours to write
        return False
    try:
        got = _parse(os.read(fd, 64).decode("ascii", "replace"))
        if got is None or got[0] != name:
            return False
        for attempt in range(1, TRIES + 1):
            try:
                os.write(fd, b"%d" % int(nice))
                return True
            except BlockingIOError:
                if attempt == TRIES:
                    raise
                time.sleep(RETRY_S)
    except BlockingIOError:
        raise
    except OSError:
        return False
    finally:
        os.close(fd)


def _candidates(pid):
    yield pid                                   # nearly always enough: /proc is listed only when it is not
    for name in os.listdir("/proc"):
        if name.isdigit() and int(name) != pid:
            yield int(name)


def restore(name, pid):
    """Nice 0 again for autogroup `name`, through `pid` or any other process still in it (the one it was
    set through may be gone while its children run on). A value that is no longer ours is left alone.
    -> True: nothing is left to do (restored, changed by somebody else, or no process is in it any more).
    False: try again."""
    left = False
    try:
        for p in _candidates(pid):
            got = read(p)
            if got is None or got[0] != name:
                continue
            if got[1] != NICE or write(p, name, 0):
                return True
            left = True                         # gone meanwhile, or another user's: another member may do
    except OSError:                             # (BlockingIOError too: the next try is with the next tick)
        return False
    return not left
