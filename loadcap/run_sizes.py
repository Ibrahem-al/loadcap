"""Which lease `loadcap run` asks for, and the keys under which the coordinator remembers what a command used.

The coordinator's half (measuring, remembering, fitting a guess to the machine) is in core/learned.py. The keys are
made here because this process is in the project folder and may read it: they are hashes, so the table of learned
sizes holds neither a path nor a command line.
"""
import hashlib
import os
import re
import resource
import shlex
import time

DEFAULT_CPU = 2.0
DEFAULT_RAM = 2.0


# ------------------------------------------------------------------------------------------- choosing
class Sizes(object):
    """The lease of one run: cpu, ram, the names of the sizes loadcap chose itself, and why."""

    def __init__(self, cpu, ram, guessed, why):
        self.cpu, self.ram, self.guessed, self.why = cpu, ram, guessed, why

    def line(self, lease):
        """What is leased and why, or None when the user gave both sizes. lease: the answer to POST /leases, with the
        sizes after the coordinator has cut a guess to fit (an older one does not say)."""
        if self.why is None:
            return None
        cpu, ram = lease.get("cpu_cores", self.cpu), lease.get("ram_gb", self.ram)
        cut = "; cut to what fits this machine now" if (cpu, ram) != (self.cpu, self.ram) else ""
        return "loadcap run: leasing %g core%s and %g GB (%s%s)" % (cpu, "" if cpu == 1 else "s", ram, self.why, cut)


# Programs that hand their work to a daemon outside their process group: what was measured may be only a part of it
DAEMONS = {"docker", "podman", "gradle", "gradlew", "mvnd", "bazel", "bazelisk", "buck2", "dotnet", "flutter"}


def choose(cpu, ram, learned, estimate=None, program=""):
    """The one place that decides. Per size: the explicit flag (cpu, ram: None when not given), then the first source
    below that knows it. A source is (sizes, why). To add one (a table of well-known commands), add a line.
    estimate: {cpu_cores, ram_gb} from the agents' hook (--approx-cpu/--approx-ram)."""
    sources = []
    estimate = {k: v for k, v in (estimate or {}).items() if v is not None}
    if learned:
        if program in DAEMONS:          # the larger of the two
            sources.append(({k: v for k, v in estimate.items() if v > learned[k]}, "estimated from the command"))
        n = learned["runs"]
        sources.append((learned, "learned from %d %s run%s" % (
            n, "similar" if learned.get("similar") else "earlier", "" if n == 1 else "s")))
    sources.append((estimate, "estimated from the command"))
    sources.append(({"cpu_cores": DEFAULT_CPU, "ram_gb": DEFAULT_RAM}, "the default; no earlier runs known"))
    given, out, whys, guessed = {"cpu_cores": cpu, "ram_gb": ram}, {}, [], []
    for name in ("cpu_cores", "ram_gb"):
        if given[name] is not None:
            out[name] = given[name]
            continue
        sizes, why = next(s for s in sources if s[0].get(name) is not None)
        out[name] = float(sizes[name])
        if why not in whys:
            whys.append(why)
        if sizes is not sources[-1][0]:     # (the plain default is asked for as it is, as it always was)
            guessed.append(name)
    why = "; ".join(whys) or None
    if why and (cpu is not None or ram is not None):
        why = "%s: %s" % ("memory" if cpu is not None else "cores", why)
    return Sizes(out["cpu_cores"], out["ram_gb"], guessed, why)


class Usage(object):
    """CPU time and duration of the one command this process runs, for the coordinator to learn from. The kernel adds
    up the CPU time of the command and of everything below it that was waited for, so short processes count too."""

    def __init__(self):
        self.t0, self.cpu0 = time.monotonic(), self._cpu()

    @staticmethod
    def _cpu():
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime + r.ru_stime

    def fields(self):
        return {"cpu_s": round(self._cpu() - self.cpu0, 2), "run_s": round(time.monotonic() - self.t0, 2)}


# ------------------------------------------------------------------------------------------- the keys
# Programs that only start the command behind them: (options that take a value, how many plain words come first)
WRAPPERS = {"env": (("-u", "-C", "-S"), 0), "nice": (("-n",), 0), "nohup": ((), 0), "time": ((), 0),
            "timeout": (("-s", "-k"), 1), "gtimeout": (("-s", "-k"), 1), "caffeinate": (("-t", "-w"), 0),
            "npx": (("-p", "--package"), 0), "bunx": ((), 0), "pnpx": ((), 0)}
RUNS = {"uv": ("run",), "poetry": ("run",), "pdm": ("run",), "pipenv": ("run",), "bundle": ("exec",),
        "pnpm": ("exec", "dlx"), "yarn": ("exec", "dlx"), "npm": ("exec", "x")}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
# Test runners: everything but the number of workers is a filter, a report format or the like
RUNNERS = {"pytest", "jest", "vitest", "mocha", "ava", "rspec", "phpunit", "ctest", "playwright", "cypress", "tox", "nox", "unittest"}
# ...and programs with a test command of their own: `cargo test`, `npm run test:unit`, `gradle connectedTest`
TEST_WORD = re.compile(r"(?:.*[:._-])?(?:test|tests|nextest|t)(?:[:._-].*)?$|.*Tests?$")
SUBCOMMANDS = {"cargo", "go", "swift", "dotnet", "flutter", "dart", "deno", "bun", "npm", "pnpm", "yarn", "gradle", "gradlew",
               "mvn", "mvnw", "make", "gmake", "bazel", "turbo", "nx", "xcodebuild", "mix", "rake", "rails", "zig", "just"}
WORKERS = re.compile(r"(-n|-j|-w|-p|--workers|--maxWorkers|--max-workers|--numprocesses|--jobs|--parallel|--test-threads)(?:=?(\d+%?|auto|logical))?$")
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Parts of a word that are new in every run: a commit or build id, a date or time stamp, a random id
CHANGING = re.compile(r"(?<![0-9A-Za-z])(?:(?=[a-f]*[0-9])[0-9a-f]{7,}(?:-[0-9a-f]{4,})*|\d{4}-\d\d-\d\d(?:[T_ -][\d:.-]+Z?)?)(?![0-9A-Za-z])")
TEMP = re.compile(r"(?:/private)?(?:/var/folders/[^/]+/[^/]+/[^/]+|/tmp|/var/tmp)(?:/[^\s=:,]*)?")


def program(word):
    """`/opt/homebrew/bin/python3.12` -> `python`: the short name, also what the table shows."""
    name = os.path.basename(word)
    return "python" if re.match(r"python[\d.]*$", name) else "pytest" if name == "py.test" else name


def unwrap(argv):
    """argv without the programs in front that only start another one."""
    for _ in range(8):
        while argv and ASSIGN.match(argv[0]):
            argv = argv[1:]
        if not argv:
            break
        prog, rest = program(argv[0]), argv[1:]
        if prog in WRAPPERS:
            valued, plain = WRAPPERS[prog]
        elif rest and rest[0] in RUNS.get(prog, ()):
            rest, valued, plain = rest[1:], ("--with", "--group", "--extra", "-p", "--python"), 0
        elif prog == "python" and len(rest) > 1 and rest[0] == "-m":
            argv = rest[1:]
            continue
        elif prog in SHELLS and len(rest) == 2 and re.match(r"-[a-z]*c$", rest[0]) and not re.search(r"[;&|<>()$`\n#*?]", rest[1]):
            try:
                argv = shlex.split(rest[1])     # one plain command in a string
            except ValueError:
                break
            continue
        else:
            break
        while rest and (rest[0].startswith("-") or ASSIGN.match(rest[0])):
            rest = rest[2 if rest[0] in valued else 1:]
        if len(rest) <= plain:
            break
        argv = rest[plain:]
    return argv


def workers(words):
    """The options that set how many things run at once, spelled one way: they change what a test run needs."""
    out = []
    for i, w in enumerate(words):
        m = WORKERS.match(w)
        if m:
            value = m.group(2) or (words[i + 1] if i + 1 < len(words) and re.match(r"(\d+%?|auto|logical)$", words[i + 1]) else "")
            if value:
                out.append("%s=%s" % (m.group(1), value))
    return sorted(out)


def normalise(argv, root=""):
    """-> (the command, the same without its test filter or None), as lists of words.

    The first keeps every word that says what is done: `npm run build` and `npm run dev`, or two builds with other
    options, are different commands. Only what is new in every run goes (commit ids, dates, temporary paths) and the
    project's own path. The second exists for test commands only."""
    argv = unwrap(list(argv))
    if not argv:
        return [], None
    words = [program(argv[0])] + argv[1:]
    exact = [words[0]]
    for w in words[1:]:
        if root:
            w = w.replace(root, ".")
        exact.append(CHANGING.sub("#", TEMP.sub("<tmp>", w)))
    family = None
    if words[0] in RUNNERS:
        family = [words[0]]
    elif words[0] in SUBCOMMANDS:
        # up to the word that says "test"; an option in front of it (`make -C web test`) is kept
        at = next((i for i, w in enumerate(exact) if i and w[0:1] != "-" and TEST_WORD.match(w)), None)
        if at and "--" not in exact[:at]:
            family = exact[:at + 1]
    return exact, family + workers(words[1:]) if family else None


def project(cwd):
    """(what names the project of this folder, its top folder). In a Git repository that is the repository and the
    folder inside it, so all worktrees of one repository share what was learned; elsewhere it is the folder."""
    cwd = top = os.path.realpath(cwd)
    while True:
        dot = os.path.join(top, ".git")
        try:
            if os.path.isdir(dot):
                repo = dot
                break
            if os.path.isfile(dot):             # a worktree or a submodule: "gitdir: <folder>"
                with open(dot) as f:
                    repo = os.path.join(top, f.read(4096).split("gitdir:", 1)[1].strip())
                common = os.path.join(repo, "commondir")
                if os.path.isfile(common):
                    with open(common) as f:
                        repo = os.path.join(repo, f.read(4096).strip())
                break
        except (OSError, ValueError, IndexError):
            return cwd, cwd
        if os.path.dirname(top) == top:
            return cwd, cwd
        top = os.path.dirname(top)
    return "%s\0%s" % (os.path.realpath(repo), os.path.relpath(cwd, top)), top


def job_fields(cmd, cwd, limited=None):
    """What POST /jobs gets, so that the coordinator can measure this command and say what it learned before.
    limited: run_workers.Workers.size_word(), a part of what the command is, like an option."""
    try:
        where, top = project(cwd)
        exact, family = normalise(cmd, top if len(top) > 1 else "")
        if not exact:
            return {}
        if limited:
            exact, family = exact + [limited], family and family + [limited]
        keys = [hashlib.sha256("\0".join([where, kind] + words).encode("utf-8", "surrogatepass")).hexdigest()[:32]
                for kind, words in (("command", exact), ("tests", family)) if words]
        return {"size_keys": keys, "size_name": exact[0][:40]}
    except Exception:       # a guess is never a reason not to run the command
        return {}
