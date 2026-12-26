"""`loadcap run --cpu N`: tell the command's own tools to start about N workers, through their documented variables.

A variable is on this list only if a wrong guess about the command costs time and never its result: it must lower a
default that follows the number of cores, and leave alone what is serial by default or what a project made serial.
docs/agent-integration.md has the links and the variables that were left out, with the reason for each.

Only for cores the user named (--cpu). A size loadcap chose itself is measured to choose the next one: a command held to
the guess would always confirm it.
"""
import os
import re

from . import run_sizes

OFF = "LOADCAP_WORKER_LIMITS"           # "0": never limit
SET = "LOADCAP_WORKERS_SET"             # for the command: what loadcap set, "NAME=N NAME=N"

# the variable -> the programs that read it (for the note, and for what is remembered about a run)
TOOLS = {"CARGO_BUILD_JOBS": ("cargo",), "GOMAXPROCS": ("go",), "CMAKE_BUILD_PARALLEL_LEVEL": ("cmake",),
         "PYTEST_XDIST_AUTO_NUM_WORKERS": ("pytest",)}


def _cores():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def limit(cpu):
    """Workers for a lease of cpu cores, or None: nothing was reserved, or all there is."""
    if not cpu or cpu <= 0:
        return None
    n = max(1, int(cpu))
    return n if n < _cores() else None


def _cargo_config_sets_jobs(cwd, env):
    """Does a Cargo config file say `jobs`? The variable would win over it. (Python 3.9 has no TOML parser; a `jobs` that
    means something else only leaves the variable out.)"""
    folders, at = [], os.path.abspath(cwd)
    while True:
        folders.append(os.path.join(at, ".cargo"))
        if os.path.dirname(at) == at:
            break
        at = os.path.dirname(at)
    folders.append(env.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo"))
    for folder in folders:
        for name in ("config.toml", "config"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                    if re.search(r"^[^#\n]*\bjobs[\"']?\s*=", f.read(1 << 20), re.M):
                        return True
            except OSError:
                pass
    return False


def _cmake_is_parallel(argv, cwd):
    """Is this `cmake --build DIR` with a build tool that is parallel by default? make is not: the variable would turn a
    serial build into a parallel one."""
    if argv[1:2] != ["--build"] or len(argv) < 3:
        return False
    try:
        with open(os.path.join(cwd, argv[2], "CMakeCache.txt"), encoding="utf-8", errors="replace") as f:
            return any(re.match(r"CMAKE_GENERATOR:INTERNAL=(Ninja|Xcode)", line) for line in f)
    except OSError:
        return False


def _variables(cpu, argv, env, cwd):
    n = limit(cpu)
    if n is None:
        return {}
    out = []
    if not _cargo_config_sets_jobs(cwd, env):
        out.append("CARGO_BUILD_JOBS")
    if not any(re.match(r"--?(test\.)?bench(=|$)", w) for w in argv):       # (it is part of a Go benchmark's name and result)
        out.append("GOMAXPROCS")
    if _cmake_is_parallel(argv, cwd):
        out.append("CMAKE_BUILD_PARALLEL_LEVEL")
    if "PYTHON_CPU_COUNT" not in env:           # (pytest-xdist reads it too, but only after its own variable)
        out.append("PYTEST_XDIST_AUTO_NUM_WORKERS")
    return {k: str(n) for k in out if k not in env}


class Workers(object):
    """What one run changes in the environment of its command. cpu: --cpu, or None when it was not given."""

    def __init__(self, cpu, cmd, cwd, off=False, environ=None):
        env = dict(os.environ if environ is None else environ)
        # Left over from another job (a tmux server started in one keeps its variables): ours, not the user's.
        self.stale = [k for k, _, v in (w.partition("=") for w in env.get(SET, "").split()) if k in TOOLS and env.get(k) == v]
        for k in self.stale:
            del env[k]
        env.pop(SET, None)
        self.set, self.tool = {}, None
        if off or env.get(OFF, "").strip().lower() in ("0", "false", "no", "off"):
            return
        try:
            argv = run_sizes.unwrap(list(cmd))
            self.set = _variables(cpu, argv, env, cwd)
            self.tool = self._tool(argv)
        except Exception:       # never a reason not to run the command
            self.set, self.tool = {}, None

    def _tool(self, argv):
        """The variable that decides how many workers this very command starts, if one of ours does."""
        program = run_sizes.program(argv[0]) if argv else ""
        own = [w.partition("=")[2] for w in run_sizes.workers(argv[1:])]        # its own -j N goes first
        if (own not in (["auto"], ["logical"])) if program == "pytest" else own:
            return None
        return next((k for k in self.set if program in TOOLS[k]), None)

    def apply(self, env):
        """env (a dict for the command), changed in place."""
        for k in self.stale + [SET]:
            env.pop(k, None)
        env.update(self.set)
        if self.set:
            env[SET] = " ".join("%s=%s" % kv for kv in sorted(self.set.items()))
        return env

    def size_word(self):
        """For the key under which the run is remembered: a command held to N workers needs less than the same one without
        a limit, just as one with `-j N` does. None when the command itself reads none of the variables."""
        return "%s=%s" % (self.tool, self.set[self.tool]) if self.tool else None

    def line(self):
        """What the user is told: only when it is about the command itself."""
        if not self.tool:
            return None
        return "loadcap run: %s=%s, to stay within --cpu (--no-worker-limits leaves it out)" % (self.tool, self.set[self.tool])
