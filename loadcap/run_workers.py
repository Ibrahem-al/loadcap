"""`loadcap run --cpu N`: tell the command's own tools to start about N workers, through their documented variables.

A variable is on this list only if a wrong guess about the command costs time and never its result: it must lower a
default that follows the number of cores, and leave alone what is serial by default or what a project made serial.
docs/run.md has the links and the variables that were left out, with the reason for each.

Only for cores the user named: --cpu, or a limit (--max-cpu, job_max_cpu_cores, the total of `loadcap limits --cpu`). A size
loadcap chose itself is measured to choose the next one: a command held to the guess would always confirm it.
"""
import os
import re

from . import run_sizes, system

OFF = "LOADCAP_WORKER_LIMITS"           # "0": never limit
SET = "LOADCAP_WORKERS_SET"             # for the command: what loadcap set, "NAME=N NAME=N"

# the variable -> the programs that read it (for the note, and for what is remembered about a run)
TOOLS = {"CARGO_BUILD_JOBS": ("cargo",), "GOMAXPROCS": ("go", "golangci-lint", "gotestsum", "bun"), "CMAKE_BUILD_PARALLEL_LEVEL": ("cmake",),
         "PYTEST_XDIST_AUTO_NUM_WORKERS": ("pytest",), "DENO_JOBS": ("deno",), "DJANGO_TEST_PROCESSES": ("manage.py", "django-admin"),
         "PARALLEL_PROCESSOR_COUNT": ("parallel_rspec", "parallel_test", "rubocop", "rake", "rails"), "DOTNET_PROCESSOR_COUNT": ("dotnet",),
         "GRADLE_OPTS": ("gradle", "gradlew"), "MESON_TESTTHREADS": ("meson",)}
WITH_PARALLEL = ("deno", "bun", "manage.py", "django-admin")       # (one process unless this option is there)
GRADLE = "org.gradle.workers.max"


def _cores():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


class AllCores(float):
    """`--cpu all`: as many as the coordinator counts here (sysmon.py), and once `total` is known no more than that: all that jobs may
    have. Whoever has them all runs alone."""

    def __new__(cls, total=None):
        import psutil
        n = psutil.cpu_count(logical=True) or 1
        return float.__new__(cls, min(n, total or n))


def named(cpu, limit, source, total):
    """The cores that the user named for a run. -> (cores or None, where they are from, for the note)
    cpu: --cpu. limit, source: run_limits.Cpu. total: what all jobs together may have now, 0 or None without one (also from an
    older coordinator, which doesn't say it)."""
    if cpu:
        return cpu, "--cpu"
    if total and not (limit and limit <= total):
        return total, "your limit of %g core%s" % (total, "" if total == 1 else "s")
    return limit, source


def limit(cpu):
    """Workers for a lease of cpu cores, or None: nothing was reserved, or all there is."""
    if not cpu or cpu <= 0:
        return None
    n = max(1, int(cpu))
    return n if n < _cores() else None


def value(name, n):
    """What the variable says for n workers: a number, but Gradle has only a property for it."""
    return "-D%s=%d" % (GRADLE, n) if name == "GRADLE_OPTS" else str(n)


def _cargo_config_sets_jobs(cwd, env):
    """Does a Cargo config file say `jobs`? The variable would win over it. (A `jobs` that means something else only leaves
    the variable out.)"""
    return _cargo_config_has(r"\bjobs[\"']?\s*=", cwd, env)


def sizing_program(program, cwd):
    """For run_sizes.choose(): a Cargo build through sccache keeps at least its usual size."""
    return "sccache" if program == "cargo" and through_sccache(cwd, os.environ) else program


def through_sccache(cwd, env):
    """Does cargo hand its compiling to sccache? Then a server outside the job does it, and next to nothing is measured."""
    wrapper = env.get("RUSTC_WRAPPER") or env.get("CARGO_BUILD_RUSTC_WRAPPER")
    if wrapper:
        return os.path.basename(wrapper).startswith("sccache")
    return "RUSTC_WRAPPER" not in env and _cargo_config_has(r"\brustc-wrapper[\"']?\s*=.*\bsccache", cwd, env)


def _cargo_config_has(setting, cwd, env):
    """(Python 3.9 has no TOML parser.)"""
    folders = [os.path.join(d, ".cargo") for d in _up_from(cwd)]
    folders.append(env.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo"))
    # (only the first place in a line where the setting may be, \1: a line can name it a thousand times)
    name, equals, value = setting.partition("=")
    return _in_a_file(r"^(?=([^#\n]*?%s))\1%s" % (name + equals, value),
                      [os.path.join(d, name) for d in folders for name in ("config.toml", "config")])


def _up_from(folder):
    """The folder and all above it."""
    out = [os.path.abspath(folder)]
    while os.path.dirname(out[-1]) != out[-1]:
        out.append(os.path.dirname(out[-1]))
    return out


def _in_a_file(line, paths):
    """Does one of these files have a line that matches?"""
    for path in paths:
        try:
            if re.search(line, system.start_of(path), re.M):
                return True
        except OSError:
            pass
    return False


def _limits_gradle(argv, cwd, env):
    """The property would win over the one in a gradle.properties."""
    if run_sizes.program(argv[0]) not in TOOLS["GRADLE_OPTS"] or any(GRADLE in w for w in argv):
        return False
    folders = [env.get("GRADLE_USER_HOME") or os.path.join(os.path.expanduser("~"), ".gradle")] + _up_from(cwd)[:-1]      # (not /)
    return not _in_a_file(r"^[ \t]*" + re.escape(GRADLE), [os.path.join(d, "gradle.properties") for d in folders])


def _builds_dotnet(argv):
    """Not `dotnet run`, nor for other commands: every .NET program sees this number as that of the cores."""
    return run_sizes.program(argv[0]) == "dotnet" and argv[1:2] and argv[1] in ("build", "test", "publish", "pack", "msbuild")


def _cmake_generator(argv, cwd):
    """What `cmake --build DIR` builds with: "Ninja", "Unix Makefiles", ... or "" where that can't be read."""
    if argv[1:2] != ["--build"] or len(argv) < 3:
        return ""
    try:
        m = re.search(r"^CMAKE_GENERATOR:INTERNAL=(.*)", system.start_of(os.path.join(cwd, argv[2], "CMakeCache.txt"), 1 << 24), re.M)
        return m.group(1).strip() if m else ""
    except OSError:
        return ""


def _cmake_is_parallel(argv, cwd):
    """Is its build tool parallel by default? make is not: the variable would turn a serial build into a parallel one."""
    return _cmake_generator(argv, cwd).startswith(("Ninja", "Xcode"))


def cmake_is_serial(cmd, argv, cwd, env):
    """Does it hand the build to a make that nothing tells to do several things at once? (An option of cmake itself is the
    caller's to look for; those behind `--` are not read here.) cmd: argv with what is in front, such as `env MAKEFLAGS=-j8`."""
    told = any(env.get(k) or k + "=" in " ".join(cmd) for k in ("CMAKE_BUILD_PARALLEL_LEVEL", "MAKEFLAGS"))
    return not told and "--" not in argv and _cmake_generator(argv, cwd).endswith(" Makefiles")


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
    if "MESON_NUM_PROCESSES" not in env:        # (Meson reads it too, and it would win)
        out.append("MESON_TESTTHREADS")
    out += ["DENO_JOBS", "DJANGO_TEST_PROCESSES", "PARALLEL_PROCESSOR_COUNT"]
    if argv and _builds_dotnet(argv):
        out.append("DOTNET_PROCESSOR_COUNT")
    if argv and _limits_gradle(argv, cwd, env):
        out.append("GRADLE_OPTS")
    return {k: value(k, n) for k in out if k not in env}


class Workers(object):
    """What one run changes in the environment of its command. cpu, flag: see named()."""

    def __init__(self, cpu, cmd, cwd, off=False, environ=None, flag="--cpu"):
        self.flag = flag        # what the number comes from, for the note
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
            self.tool = self._tool(argv, env)
        except Exception:       # never a reason not to run the command
            self.set, self.tool = {}, None

    def _tool(self, argv, env):
        """The variable that decides how many workers this very command starts, if one of ours does."""
        program = run_sizes.program(argv[0]) if argv else ""
        # These change the test family, but only say how many tests run at once: Go's packages and Cargo's build still follow our variable.
        tests = ("-parallel=", "--test-threads=")
        if program == "cargo" and [w for w in argv[1:3] if w[:1] not in "+-"][:1] == ["nextest"]:
            if any(w.partition("=")[0] == "--build-jobs" for w in argv):
                return None
            tests += ("-j=", "--jobs=")
        own = [w.partition("=")[2] for w in run_sizes.workers(argv[1:], program) if not w.startswith(tests)]
        if (own not in (["auto"], ["logical"])) if program == "pytest" else own and own != ["auto"]:
            return None
        if program in WITH_PARALLEL and "--parallel" not in argv or any(re.match(r"[-/]+(m|maxcpucount):", w, re.I) for w in argv):
            return None
        if program in ("rake", "rails") and not any(re.match(r"parallel:(spec|test)(\[\D|$)", w) for w in argv):       # (`parallel:spec[4]` says it itself)
            return None
        if program in ("parallel_rspec", "parallel_test", "rake", "rails") and "PARALLEL_TEST_PROCESSORS" in env:      # (it wins there; RuboCop doesn't read it)
            return None
        if program == "meson" and "test" not in argv:       # (`meson compile` reads no variable)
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
        return "loadcap run: %s=%s, to stay within %s (--no-worker-limits leaves it out)" % (self.tool, self.set[self.tool], self.flag)
