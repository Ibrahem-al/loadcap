"""The memory of a Gradle daemon that waits for the next build.

Gradle leaves its daemon, and the Kotlin compiler's, running after a build, for up to three hours. They keep several GB, and no job
of ours ends with them, so on a small machine they looked like other programs that leave no room, and the next Gradle build waited
for memory that it was about to use itself. So a Gradle job that would start alone (alone.py) may count what such a daemon holds.

Only a daemon that does nothing (a busy one makes Gradle start another), and only one of the Gradle version that the project's
wrapper names. That its Java and its options fit too can't be told from outside: if they don't, the guard is still there."""
import os
import re
import time

import psutil

from .. import run_sizes, system
from .config import GB
from .procs import PROC_ERRORS, proc_footprint

GRADLE, KOTLIN = "org.gradle.launcher.daemon.bootstrap.GradleDaemon", "org.jetbrains.kotlin.daemon.KotlinCompileDaemon"
LOOK_EVERY_S = 5
OLD_S = 30          # an older look says nothing: a build may have begun just now
IDLE = 0.1          # of a core, on average since the look before
LEAST_GB = 0.5      # a build needs some memory besides, for its tests and for the daemon to grow


def daemons():
    """{(pid, start) of a daemon of this user: (Gradle version, [(pid, start, CPU seconds) of it and of its Kotlin daemons])}"""
    found = {}
    for p in psutil.process_iter(["name"]):
        try:
            if not (p.info["name"] or "").startswith("java") or hasattr(os, "getuid") and p.uids().real != os.getuid():
                continue
            argv = p.cmdline()
            if GRADLE in argv:
                family = [p] + [k for k in p.children(recursive=True) if KOTLIN in k.cmdline()]
                found[p.pid, p.create_time()] = argv[-1], [(k.pid, k.create_time(), sum(k.cpu_times()[:2])) for k in family]
        except PROC_ERRORS:
            pass
    return found


def held_gb(pids):
    """Memory of these processes' own, as for a job's (scheduler._job_rss_gb)."""
    total = 0
    for pid in pids:
        try:
            own = proc_footprint(pid)
            total += psutil.Process(pid).memory_full_info().uss if own is None else own
        except (AttributeError,) + PROC_ERRORS:     # (ended meanwhile, or no USS on this system)
            pass
    return total / GB


def wrapper_version(folder):
    """The Gradle version that the wrapper of the project around this folder downloads, or None."""
    while folder:
        try:
            with open(os.path.join(folder, "gradle", "wrapper", "gradle-wrapper.properties"), encoding="utf-8", errors="replace") as f:
                m = re.search(r"^\s*distributionUrl\s*[=:].*/gradle-(.+?)-(?:bin|all)\.zip", f.read(), re.M)
            return m and m.group(1)
        except OSError:
            folder = os.path.dirname(folder) if os.path.dirname(folder) != folder else None
    return None


class GradleMixin(object):
    _gradle_seen = (None, {}, {})       # when, {(pid, start): CPU seconds}, {(pid, start) of a daemon: (version, GB)}

    def _gradle_look(self):
        """{(pid, start) of an idle daemon: (version, GB that it and its Kotlin daemons hold)}. The first look knows of none that is idle."""
        at, before, idle = self._gradle_seen
        t = time.monotonic()
        if at is not None and t - at < LOOK_EVERY_S:
            return idle
        before = before if at is not None and t - at < OLD_S else {}
        spent, idle = {}, {}
        for key, (version, family) in daemons().items():
            spent.update({(pid, start): cpu for pid, start, cpu in family})
            if all(k in before and spent[k] - before[k] < IDLE * (t - at) for k in [(pid, start) for pid, start, _cpu in family]):
                idle[key] = version, held_gb([pid for pid, _start, _cpu in family])
        self._gradle_seen = (t, spent, idle)
        return idle

    def _daemon_gb(self, l):
        """What an idle daemon holds that the Gradle job of lease l will use, in GB. 0: there is none, or it is another program's job."""
        j = self.job(l.get("job_id"), must=False)
        if j is None or system.WINDOWS:             # (there the daemon ends with its job)
            return 0
        name = self._learning[j["id"]]["name"] if j["id"] in self._learning else run_sizes.by_daemon(j["label"] or "")
        if name not in ("gradle", "gradlew"):
            return 0
        wants = wrapper_version(j["cwd"])
        return max([gb for version, gb in self._gradle_look().values() if wants in (None, version)] or [0])

    def _still_needs_gb(self, l):
        """How much of the free memory lease l needs: its ram_gb, less what its daemon holds already."""
        ram, ready = l["ram_gb"] or 0, self._daemon_gb(l)
        return max(ram - ready, min(ram, LEAST_GB)) if ready else ram
