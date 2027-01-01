"""Which lease `loadcap run` asks for, and the keys under which the coordinator remembers what a command used.

The coordinator's half (measuring, remembering, fitting a guess to the machine) is in core/learned.py. The keys are
made here because this process is in the project folder and may read it: they are hashes, so the table of learned
sizes holds neither a path nor a command line.
"""
import hashlib
import os
import re
import shlex
import time

from . import run_wait, system

PLAIN = {"cpu_cores": 2.0, "ram_gb": 2.0}       # when nobody knows more about a command


# ------------------------------------------------------------------------------------------- choosing
class Sizes(object):
    """The lease of one run: cpu, ram, won ({a size loadcap chose itself: which source it is from}), and why in one text."""

    def __init__(self, cpu, ram, won, why):
        self.cpu, self.ram, self.won, self.guessed, self.why = cpu, ram, won, list(won), why

    def line(self, lease):
        """What it asks for and why, or None when the user gave both sizes. ("leasing 4 cores", as it was up to 0.7.1, sounds like a
        limit. Nothing here about when it starts: this line comes also when it starts at once, or waits for something else.)
        lease: the answer to POST /leases, with the sizes after the coordinator has cut a guess to fit (an older one does not say)."""
        if self.why is None:
            return None
        cpu, ram = lease.get("cpu_cores", self.cpu), lease.get("ram_gb", self.ram)
        cut = "; cut to what your limits and this machine allow" if (cpu, ram) != (self.cpu, self.ram) else ""
        return "loadcap run: asks the queue for %s and %s (%s%s)" % (run_wait.cores(cpu), run_wait.memory(ram), self.why, cut)


# Programs that hand their work to a daemon outside their process group: what was measured may be only a part of it
DAEMONS = {"docker", "docker-compose", "podman", "podman-compose", "nerdctl", "container", "act", "devcontainer", "dagger", "gradle", "gradlew",
           "mvnd", "sbt", "sccache", "bazel", "bazelisk", "buck2", "dotnet", "flutter", "psql", "pg_restore"}
# ...for these it is so little that Pause and limits of the job do next to nothing, once the daemon runs
AWAY = DAEMONS - {"dotnet", "flutter"}


def choose(cpu, ram, learned, estimate=None, program="", usual=(), project=(), whole=False):
    """The one place that decides. Per size: --cpu or --ram (None when not given), then the first of `sources` that knows it.
    A source is (sizes, why); each one is a guess, so that the coordinator cuts it to fit and never refuses it.
    estimate: {cpu_cores, ram_gb} from an agents' hook up to 0.5.0 (--approx-cpu/--approx-ram). usual: usual_sizes.usual(command).
    project: project_file.Wanted.sources. whole: whole_suite(command)."""
    guesses = [({k: v for k, v in (estimate or {}).items() if v is not None}, "estimated from the command")] + list(usual)
    measured, larger = [], []
    if learned:
        n = learned["runs"]
        measured = [(learned, "learned from %d %s run%s" % (n, "similar" if learned.get("similar") else "earlier", "" if n == 1 else "s"))]
        if program in DAEMONS or learned.get("minimum") or (whole and learned.get("similar")):      # it may have been only a part
            best = {}                   # (`jest --maxWorkers=2`: its 2, and not the usual size behind that)
            for s, why in guesses:
                for k, v in s.items():
                    best.setdefault(k, (v, why))
            larger = [({k: v}, why) for k, (v, why) in best.items() if v > learned[k]]
    sources = list(project) + larger + measured + guesses + [(PLAIN, "the default; no earlier run of 10 s or more known")]
    size, won = {"cpu_cores": cpu, "ram_gb": ram}, {}
    for name in [k for k in size if size[k] is None]:
        size[name], won[name] = next((float(s[name]), why) for s, why in sources if s.get(name) is not None)
    why = "; ".join(dict.fromkeys(won.values())) or None
    if len(won) == 1:
        why = "%s: %s" % ("cores" if "cpu_cores" in won else "memory", why)
    return Sizes(size["cpu_cores"], size["ram_gb"], won, why)


class Usage(object):
    """CPU time and duration of the one command this process runs, for the coordinator to learn from. The kernel adds
    up the CPU time of the command and of everything below it that was waited for, so short processes count too."""

    def __init__(self):
        self.t0, self.cpu0 = time.monotonic(), system.children_cpu()

    def fields(self):
        run_s = max(0.01, round(time.monotonic() - self.t0, 2))         # (0 would mean that it isn't known)
        return {"cpu_s": round(system.children_cpu() - self.cpu0, 2), "run_s": run_s}


# ------------------------------------------------------------------------------------------- the keys
UV = ("--with", "--group", "--extra", "-p", "--python", "--package", "--directory", "--project", "--env-file", "--only-group", "--no-group",
      "--no-extra", "--with-requirements", "--with-editable", "--from")
# Programs that only start the command behind them: (options that take a value, how many plain words come first)
WRAPPERS = {"env": (("-u", "-C", "-S"), 0), "nice": (("-n",), 0), "nohup": ((), 0),
            "timeout": (("-s", "-k"), 1), "gtimeout": (("-s", "-k"), 1), "caffeinate": (("-t", "-w"), 0),
            "npx": (("-p", "--package"), 0), "npx-cli": (("-p", "--package"), 0),
            "bunx": (("-p", "--package"), 0), "pnpx": ((), 0), "pnx": ((), 0), "corepack": ((), 0),
            "dotenv": (("-e", "-v", "-p"), 0), "xcrun": (("--sdk", "--toolchain", "-sdk", "-toolchain"), 0), "arch": ((), 0),
            "time": (("-o", "-f"), 0), "uvx": (UV, 0)}
RUNS = {"uv": ("run",), "poetry": ("run",), "pdm": ("run",), "pipenv": ("run",), "bundle": ("exec",), "rbenv": ("exec",), "direnv": ("exec",),
        "pnpm": ("exec", "dlx"), "yarn": ("exec", "dlx"), "npm": ("exec", "x"),
        "bun": ("x",)}
RUN_OPTIONS = {"npm": ("--prefix", "--workspace", "--package", "-w", "-p", "--loglevel"),
               "pnpm": ("--filter", "--package", "-F", "-p", "-C", "--reporter"),
               "yarn": ("--cwd",),
               "bun": ("--filter", "-F", "--cwd")}
RUN_FLAGS = {"npm": ("--yes", "-y", "--silent", "--no-fund"),
             "pnpm": ("--silent",), "yarn": ("--silent",), "bun": ("--silent", "--bun")}
# ...or, with one of these first words, the command behind one of these marks: `mise x -- npm test`, `nix develop -c make`
MARKS = {"mise": (("exec", "x"), ("--",)), "nix": (("develop",), ("-c", "--command")), "coverage": (("run",), ("-m",))}
# `node node_modules/jest/bin/jest.js`, `php vendor/bin/phpstan`: the file is the program (as in agents/hooks/heavy_commands.py)
FILES = {"node": re.compile(r"(?:.*/)?node_modules/(?:\.bin/|.+/)(?!(?:cli|index|main|server|bin|dev)\.)([\w-]+)(?:\.[cm]?js)?$"),
         "php": re.compile(r"(?:.*/)?(?:vendor/bin/([\w-]+)|(artisan))$")}
NODE_PACKAGE_ENTRYPOINTS = {("vercel", "vc"): "vercel", ("netlify-cli", "run"): "netlify",
                            ("@react-router/dev", "bin"): "react-router", ("@react-router/dev", "cli"): "react-router"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
# Test runners: everything but the number of workers is a filter, a report format or the like
RUNNERS = {"pytest", "jest", "vitest", "mocha", "ava", "rspec", "phpunit", "ctest", "cypress", "tox", "nox", "unittest"}
# ...and programs with a test command of their own: `cargo test`, `npm run test:unit`, `gradle connectedTest`
TEST_WORD = re.compile(r"(?:.*[:._-])?(?:test|tests|nextest|t)(?:[:._-].*)?$|.*Tests?$")
SUBCOMMANDS = {"playwright", "cargo", "go", "swift", "dotnet", "flutter", "dart", "deno", "bun", "npm", "pnpm", "yarn", "gradle", "gradlew",
               "mvn", "mvnw", "make", "gmake", "bazel", "turbo", "nx", "xcodebuild", "mix", "rake", "rails", "zig", "just", "meson"}
# Words behind the test command that choose no tests: options, their numbers, and what stands for all of them
ALL_TESTS = re.compile(r"-|(\d+%?|auto|logical|run|\.|(\./)?(tests?|spec)/?|(\./)?\.\.\.)$")
PYTEST_BUT = re.compile(r"not \w+( and not \w+)*$")         # `-m "not slow"`: nearly all of them
WORKERS = re.compile(r"(-n|-j|-w|-p|--workers|--maxWorkers|--max-workers|--num-?processes|--jobs|--parallel|--concurrency|--test-threads|--maxprocesses|--max-cases)(?:=?(\d+%?|auto|logical))?$")
ONE_WORKER = re.compile(r"--(runInBand|run-in-band|detectOpenHandles|no-file-?[pP]arallelism|file-?[pP]arallelism=false)$")
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Parts of a word that are new in every run: a commit or build id, a date or time stamp, a random id. (Not `--rows 5000000`)
CHANGING = re.compile(r"(?<![0-9A-Za-z])(?!\d{4,9}000(?![0-9A-Za-z]))(?:(?=[a-f]*[0-9])[0-9a-f]{7,}(?:-[0-9a-f]{4,})*|\d{4}-\d\d-\d\d(?:[T_ -][\d:.-]+Z?)?)(?![0-9A-Za-z])")
TEMP = re.compile(r"(?:/private)?(?:/var/folders/[^/]+/[^/]+/[^/]+|/tmp|/var/tmp)(?:/[^\s=:,]*)?")
SCRIPT = re.compile(r"/([^/]+\.(?:py|sh|[cm]?[jt]s|rb|php|sql))[;&|)\"']*$")       # (the end: in a line for `sh -c`)


def _temp(m):
    """A script keeps its name: `python /tmp/a.py` and `python /tmp/b.py` are two programs."""
    script = SCRIPT.search(m.group())
    return "<tmp>/" + script.group(1) if script else "<tmp>"


def program(word):
    """`/opt/homebrew/bin/python3.12` -> `python`: the short name, also what the table shows."""
    name = system.program_name(os.path.basename(word))
    if name == "npm-cli":
        return "npm"
    if name == "Blender":           # (in Blender.app)
        return "blender"
    if re.match(r"php[\d.]*$", name):
        return "php"
    return "python" if re.match(r"python[\d.]*$", name) else "pytest" if name == "py.test" else name


def _python(argv):
    """`python -X dev -m pytest` -> `pytest`, `python -u a.py` -> `python a.py`, `python manage.py test` -> `./manage.py test`."""
    rest = argv[1:]
    while rest and re.match(r"-([BEIOsSu]+|[XW].*)$", rest[0]):
        rest = rest[2 if rest[0] in ("-X", "-W") else 1:]
    return rest[1:] if rest[:1] == ["-m"] else ["./" + rest[0]] + rest[1:] if rest[:1] == ["manage.py"] else argv[:1] + rest


def _plain(words, valued):
    """The words that are neither an option nor the value of one of these."""
    return [w for i, w in enumerate(words) if w[:1] != "-" and not (i and words[i - 1] in valued)]


def _inside(prog, argv, rest):
    """The command that this one only starts, or None. prog, rest: its program and the words behind that."""
    if prog == "yarn" and rest[:1] == ["run"] and rest[1:2] in (["-T"], ["--top-level"], ["-B"]):
        return rest[2:]
    if prog in RUN_OPTIONS:
        index = 0
        while index < len(rest):
            word = rest[index]
            if word in RUNS[prog]:
                command = rest[index + 1:]
                while command and (command[0] == "--" or command[0] in RUN_FLAGS.get(prog, ()) or
                                   ASSIGN.match(command[0]) or command[0].partition("=")[0] in RUN_OPTIONS.get(prog, ())):
                    if command[0] == "--":
                        command = command[1:]
                        break
                    option = command[0].partition("=")[0]
                    command = command[2 if "=" not in command[0] and option in RUN_OPTIONS.get(prog, ()) else 1:]
                return command or None
            if index and word in ("run", "run-script"):
                return [prog, *rest[index:]]
            if word.startswith("-"):
                if word in RUN_FLAGS.get(prog, ()):
                    index += 1
                    continue
                option = word.partition("=")[0]
                if option in RUN_OPTIONS.get(prog, ()):
                    index += 2 if "=" not in word else 1
                    continue
                if "=" in word:
                    index += 1
                    continue
            if index and prog in ("pnpm", "yarn", "bun"):
                return [prog, *rest[index:]]
            break
        return None
    if prog in WRAPPERS or rest and rest[0] in RUNS.get(prog, ()):
        valued, plain = WRAPPERS.get(prog) or (UV, int(prog == "direnv"))
        rest = rest if prog in WRAPPERS else rest[1:]
        while rest and (rest[0].startswith("-") or ASSIGN.match(rest[0])):
            rest = rest[2 if rest[0] in valued else 1:]
        return rest[plain:] or None
    first, marks = MARKS.get(prog, ((), ()))
    if rest and rest[0] in first and set(marks) & set(rest):
        return rest[min(rest.index(m) for m in marks if m in rest) + 1:]
    if prog == "fvm" and rest[:1] in (["flutter"], ["dart"]):
        return rest
    if prog == "bun" and rest[:1] == ["--bun"]:
        return argv[:1] + rest[1:]
    if prog == "uv" and rest[:2] == ["tool", "run"]:
        return ["uvx"] + rest[2:]
    if prog == "uv" and _plain(rest, UV)[:1] == ["run"]:        # (`uv --directory api run pytest`)
        return ["uv"] + rest[rest.index("run"):]
    if prog in FILES:
        script = next(iter(_plain(rest, ("-d", "--import", "--require", "--loader", "-r"))), "")
        package = re.search(r".*/node_modules/((?:@[^/]+/)?[^/]+)/", script)
        name = re.sub(r"\.[cm]?js$", "", os.path.basename(script))
        command = NODE_PACKAGE_ENTRYPOINTS.get((package.group(1), name)) if package else None
        if command:
            return [command] + rest[rest.index(script) + 1:]
        m = FILES[prog].match(script)
        return [m.group(m.lastindex)] + rest[rest.index(script) + 1:] if m else None
    if prog == "python":
        return _python(argv) if _python(argv) != argv else None
    if prog in SHELLS and len(rest) == 2 and re.match(r"-[a-z]*c$", rest[0]) and not re.search(r"[;&|<>()$`\n#*?]", rest[1]):
        try:
            return shlex.split(rest[1])         # one plain command in a string
        except ValueError:
            return None
    return None


def unwrap(argv):
    """argv without the programs in front that only start another one."""
    for _ in range(8):
        while argv and ASSIGN.match(argv[0]):
            argv = argv[1:]
        inside = _inside(program(argv[0]), argv, argv[1:]) if argv else None
        if inside is None:
            break
        argv = inside
    return argv


def workers(words, prog=None):
    """The options that set how many things run at once, spelled one way: they change what a test run needs."""
    out, last = [], None
    go_test = prog == "go" and _plain(words, ("-C",))[:1] == ["test"]
    harness = False          # cargo test -- --test-threads N sets test threads, not build jobs
    for i, w in enumerate(words):
        if w == "--" and prog in ("pytest", "jest", "vitest", "playwright"):
            break
        if prog == "cargo" and w == "--":
            harness = True
        if harness and w.partition("=")[0] != "--test-threads":
            continue
        if go_test:
            if w in ("-args", "--"):
                break
            if w == "-parallel" and i + 1 < len(words):
                w += "=" + words[i + 1]
            if re.fullmatch(r"-parallel=[0-9]+", w):    # tests within a package, independent of -p
                last = w
        if prog == "pytest":
            w = re.sub(r"^-[xqvsl]+n", "-n", w)
        if ONE_WORKER.match(w) or (prog == "jest" and w in ("-i", "--detect-open-handles")):
            out.append("one worker")
        m = WORKERS.match(w)
        if m:
            value = m.group(2) or (words[i + 1] if i + 1 < len(words) and re.match(r"(\d+%?|auto|logical)$", words[i + 1]) else "")
            if value:
                if prog == "pytest" and m.group(1) in ("-n", "--numprocesses"):
                    last = "-n=" + value
                else:
                    out.append("%s=%s" % (m.group(1), value))
    if last:                 # pytest -n and go test -parallel take the last value
        out.append(last)
    return sorted(out)


def normalise(argv, root=""):
    """-> (the command, the same without its test filter or None), as lists of words.

    The first keeps every word that says what is done: `npm run build` and `npm run dev`, or two builds with other
    options, are different commands. Only what is new in every run goes (commit ids, dates, temporary paths) and the
    project's own path. The second exists for test commands only."""
    return _normalise(unwrap(list(argv)), root)


def _normalise(argv, root):
    if not argv:
        return [], None
    words = [program(argv[0])] + argv[1:]
    exact = words[:1] + [CHANGING.sub("#", TEMP.sub(_temp, w.replace(root, ".") if root else w)) for w in words[1:]]
    family = None
    if words[0] in RUNNERS:
        family = [words[0]]
    elif words[0] in SUBCOMMANDS:
        # up to the word that says "test"; an option in front of it (`make -C web test`) is kept
        at = next((i for i, w in enumerate(exact) if i and w[0:1] != "-" and TEST_WORD.match(w)), None)
        if at and "--" not in exact[:at]:
            family = exact[:at + 1]
    return exact, family + workers(words[1:], words[0]) if family else None


def from_stdin(argv):
    """Is the program itself read from stdin: `python - <<EOF`, `bash -s`, `duckdb shop.db < report.sql`? argv: from unwrap()"""
    prog, rest = program(argv[0]), argv[1:]
    if prog == "duckdb":
        return len(_plain(rest, ("-init", "-cmd"))) < 2 and not {"-c", "-s", "-f"} & set(rest)
    while prog in SHELLS and rest and re.match(r"-[abd-z]+$", rest[0]):         # `bash -euo pipefail <<EOF`
        if "s" in rest[0]:
            return True
        rest = rest[2 if rest[0].endswith("o") else 1:]
    return prog in SHELLS | {"python", "node", "ruby"} and rest[:1] in ([], ["-"])


def whole_suite(argv):
    """Is this a test command without a filter? What some of its tests needed says nothing about all of them."""
    exact, family = normalise(argv)
    return family is not None and all(ALL_TESTS.match(w) or exact[0] == "pytest" and PYTEST_BUT.match(w) or exact[0] == "rspec" and w[:1] == "~"
                                      for w in exact[len(family) - len(workers(exact[1:], exact[0])):])


def behind_run(argv):
    """argv without the `loadcap run -q --ram 8 --max-ram 8 --` that Core.relaunch_cmd puts in front (--max-ram alone: before 0.6.0)."""
    at = next((i for i in range(len(argv)) if argv[i:i + 2] == ["run", "-q"] and "--max-ram" in argv[i + 2:i + 5:2]), None)
    return argv if at is None or "--" not in argv[at:] else argv[argv.index("--", at) + 1:]


def by_daemon(line, among=DAEMONS):
    """The program in this command line that hands its work to a daemon, or "". `cd web && docker build .`: docker, also behind `sh -c`."""
    try:
        argv = unwrap(behind_run(system.split_line(line)))
    except ValueError:
        argv = []
    if len(argv) == 3 and program(argv[0]) in SHELLS and re.match(r"-[a-z]*c$", argv[1]):
        return by_daemon(argv[2], among)
    for part in re.split(r"&&|[;|\n]", line):
        try:
            argv = system.split_line(part)
        except ValueError:          # (a label is cut off somewhere)
            argv = part.split()
        name = (normalise(behind_run(argv))[0] or [""])[0]
        if name in among:
            return name
    return ""


def not_held(cmd, options):
    """What the user is told at the start when these limits (["--max-ram"]) won't hold what the command does, or None."""
    name = options and by_daemon(system.command_line(cmd), AWAY)
    return "loadcap run: %s works in a daemon: when that was started before this job, it is out of reach of %s" % (
        name, " and ".join(options)) if name else None


GIT_TEXT = {"encoding": "utf-8", "errors": "surrogateescape"}       # (how Git writes paths, also on Windows)


def project(cwd):
    """(what names the project of this folder, its top folder). In a Git repository that is the repository and the
    folder inside it, so all worktrees of one repository share what was learned; elsewhere it is the folder."""
    cwd = top = os.path.realpath(cwd)
    repo = os.path.join(top, ".git")
    while not os.path.isdir(repo) and not os.path.isfile(repo):       # (a sandbox can put a device there, which is no repository)
        if os.path.dirname(top) == top:
            return cwd, cwd
        top = os.path.dirname(top)
        repo = os.path.join(top, ".git")
    if os.path.isfile(repo):                    # a worktree or a submodule: "gitdir: <folder>"
        try:
            with open(repo, **GIT_TEXT) as f:
                repo = os.path.join(top, f.read(4096).split("gitdir:", 1)[1].strip())
            common = os.path.join(repo, "commondir")
            if os.path.isfile(common):
                with open(common, **GIT_TEXT) as f:
                    repo = os.path.join(repo, f.read(4096).strip())
        except (OSError, ValueError, IndexError):
            return cwd, cwd
    return "%s\0%s" % (os.path.realpath(repo), os.path.relpath(cwd, top)), top


def job_fields(cmd, cwd, limited=None):
    """What POST /jobs gets, so that the coordinator can measure this command and say what it learned before.
    limited: run_workers.Workers.size_word(), a part of what the command is, like an option."""
    try:
        where, top = project(cwd)
        argv = unwrap(list(cmd))
        exact, family = _normalise(argv, top if len(top) > 1 else "")
        if not exact:
            return {}
        if from_stdin(argv):        # another program each time, perhaps, and nobody can tell from the command
            return {"size_name": exact[0][:40]}
        if limited:
            exact, family = exact + [limited], family and family + [limited]
        # Project init looks up direct scripts separately, even when two have the same basename.
        command = "command"
        if argv[0].endswith((".sh", ".py")) and os.path.dirname(argv[0]):
            path = os.path.normpath(argv[0])
            if os.path.isabs(path):
                try:
                    path = os.path.relpath(path, cwd)
                except ValueError:      # another drive on Windows
                    pass
            command = "script:" + path
        keys = [hashlib.sha256("\0".join([where, kind] + words).encode("utf-8", "surrogatepass")).hexdigest()[:32]
                for kind, words in ((command, exact), ("tests", family)) if words]
        return {"size_keys": keys, "size_name": exact[0][:40]}
    except Exception:       # a guess is never a reason not to run the command
        return {}
