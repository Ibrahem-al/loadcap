"""PreToolUse hook for Codex CLI and Claude Code: heavy shell commands go through `loadcap run`.

    python3 -S -E pre_tool_use.py codex|claude      # the agent's hook JSON on stdin, its answer on stdout

The agent runs this before every shell command, so it uses the standard library only and imports little.

What it does: when a command is on the list of heavy ones (HEAVY below, documented in
docs/agent-integration.md) it puts `loadcap run --cpu N --ram G --label L -- ` in front of that command
(--approx-cpu and --approx-ram where they are known: these numbers are estimates, and a learned size is better).
The rest of the text is never re-quoted or moved: `cd web && next build 2>&1 | tail` becomes
`cd web && loadcap run ... -- next build 2>&1 | tail`.

What it leaves alone: every command it does not recognise, anything it cannot parse with certainty
(heredocs, subshells, loops, background jobs, ...), commands the user has permission rules for, and
everything when loadcap is not installed or its coordinator does not answer. It fails open: any error
means no output and exit status 0, and the agent runs the command as it was.

As a plugin it says once per session, to the person and not to the model, that loadcap is not installed: see hint().
"""
import json
import os
import re
import sys

WORD_END = " \t\n;&|<>()"
# At the start of a command these mean shell syntax, or change what later words mean: hands off.
SYNTAX = {"if", "then", "elif", "else", "fi", "for", "foreach", "while", "until", "repeat", "do", "done", "end", "case",
          "esac", "select", "function", "coproc", "{", "}", "[[", "!", "alias", "unalias", "exec", "trap", "enable"}
# After one of these the PATH may differ from the one this hook sees.
CHANGES_PATH = {"source", ".", "export", "eval", "conda", "mamba", "micromamba", "nvm", "workon", "module"}
# Variables that would change loadcap itself (a Python program), not only the command behind it.
OURS_TOO = ("PYTHON", "LOADCAP_", "LD_", "DYLD_")
QUEUED = re.compile(r"(^|[\s/])loadcap(\.exe)?\s+run(\s|$)")        # `loadcap run`, also behind `time` or in `bash -c "..."`
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
# $(nproc), $(sysctl -n hw.ncpu): plain words only, so the first ")" is the end
SIMPLE_SUBST = re.compile(r"\$\([A-Za-z0-9_ ./=:-]*\)")
SIMPLE_VAR = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\}|[0-9?#@*$-])")


class Unsure(Exception):
    """Something this small parser does not handle: leave the whole command alone."""


class RunsOn(Unsure):
    """A package script that starts a server or a watcher: it would keep its lease for as long as that runs."""


class NotInstalled(Unsure):
    """There is something to queue, but no loadcap command."""


# ------------------------------------------------------------------------------------- reading the command
class Word(object):
    def __init__(self, start, end, text, static):
        self.start, self.end, self.text, self.static = start, end, text, static     # static: no expansion in it


class Command(object):
    """One simple command: its words, whether it has redirections, and the pipeline it belongs to."""

    def __init__(self, pipeline):
        self.words, self.redirected, self.pipeline = [], False, pipeline


def _expansion(s, i):
    """The end of the $... at s[i], or None when the $ is a literal dollar sign."""
    m = SIMPLE_VAR.match(s, i) or SIMPLE_SUBST.match(s, i)
    if m:
        return m.end()
    if s[i + 1:i + 2] in ("(", "{", "[", "'"):
        raise Unsure("expansion")
    return None


def _read_word(s, i):
    start, out, static = i, [], True
    while i < len(s) and s[i] not in WORD_END:
        c = s[i]
        if c == "'":
            j = s.index("'", i + 1)         # (ValueError when it is not closed: also "leave it alone")
            out.append(s[i + 1:j])
            i = j + 1
        elif c == '"':
            i += 1
            while s[i] != '"':              # (IndexError when it is not closed)
                if s[i] == "`":
                    raise Unsure("backquote")
                if s[i] == "\\":
                    if s[i + 1] == "\n":
                        pass
                    elif s[i + 1] in '"\\$`':
                        out.append(s[i + 1])
                    else:
                        out.append(s[i:i + 2])
                    i += 2
                    continue
                j = _expansion(s, i) if s[i] == "$" else None
                if j:
                    static = False
                    out.append(s[i:j])
                    i = j
                else:
                    out.append(s[i])
                    i += 1
            i += 1
        elif c == "\\":
            if s[i + 1] != "\n":
                out.append(s[i + 1])
            i += 2
        elif c == "`":
            raise Unsure("backquote")
        elif c == "$":
            if s[i + 1:i + 2] == '"':
                raise Unsure("$ quoting")
            j = _expansion(s, i)
            static = static and not j
            out.append(s[i:j or i + 1])
            i = j or i + 1
        else:
            if c in "*?[{}~" or (c == "=" and i == start):
                static = False
            out.append(c)
            i += 1
    return Word(start, i, "".join(out), static)


def parse(s):
    """The simple commands of a shell command line, in order. Raises Unsure (or ValueError/IndexError)
    for anything but simple commands joined by && || ; | and newlines, with ordinary redirections."""
    pipeline, piped = 0, False
    cmds = [Command(pipeline)]
    i = 0
    while i < len(s):
        c, two = s[i], s[i:i + 2]
        if c in " \t":
            i += 1
        elif two == "\\\n":
            i += 2
        elif c == "#":
            while i < len(s) and s[i] != "\n":
                i += 1
        elif c == "\n" and piped and not cmds[-1].words and not cmds[-1].redirected:
            i += 1                          # (after `|` the pipeline goes on in the next line)
        elif two in ("&&", "||") or c in ";\n":
            if two == ";;":
                raise Unsure("case")
            pipeline += 1
            piped = False
            cmds.append(Command(pipeline))
            i += 2 if two in ("&&", "||") else 1
        elif c == "|":
            piped = True
            cmds.append(Command(pipeline))
            i += 2 if two == "|&" else 1
        elif c in "<>" or two == "&>":
            if two in ("<<", "<>", "<(", ">("):
                raise Unsure("heredoc or process substitution")
            i += 1
            while i < len(s) and s[i] in ">&|":
                i += 1
            while i < len(s) and s[i] in " \t":
                i += 1
            target = _read_word(s, i)
            if target.end == i:
                raise Unsure("redirection")
            cmds[-1].redirected = True
            i = target.end
        elif c in "&()":
            raise Unsure("background job or subshell")
        else:
            w = _read_word(s, i)
            i = w.end
            if s[i:i + 1] in ("<", ">") and re.match(r"(\d+|\{\w+\})$", s[w.start:w.end]):
                if w.text not in ("0", "1", "2"):       # loadcap run passes on only these three
                    raise Unsure("extra file descriptor")
                continue
            cmds[-1].words.append(w)
    cmds = [c for c in cmds if c.words or c.redirected]
    for c in cmds:
        if c.words and s[c.words[0].start:c.words[0].end] in SYNTAX:
            raise Unsure("shell syntax")
    return cmds


# ----------------------------------------------------------------------------------- what counts as heavy
ALL = "all"         # keeps every core busy: half of the machine's cores are asked for, at least 4
GB_PER_WORKER = 0.5 # (both as in loadcap/usual_sizes.py)
_sizes = None
NEVER = {"--help", "-h", "--version", "-version", "help", "--watch", "-w", "--dry-run", "--list", "--list-tests",
         "--collect-only", "--co", "--ui", "--debug"}


def _sub(args, *names):
    """Is the first word that is not an option one of names? (`cargo +nightly --locked build`)"""
    first = next((a for a in args if a[:1] not in ("-", "+")), "")
    return first if first in names else ""


def _after(args, name):
    return args[args.index(name) + 1:]


def _count(args, short, long):
    """N of `-j N`, `-jN`, `--jobs N`, `--jobs=N`. None: not given. ALL: no number, or one we can't read."""
    for i, a in enumerate(args):
        if a == "--":
            break
        if a in (short, long):
            v = args[i + 1] if i + 1 < len(args) else ""
        elif a.startswith(long + "="):
            v = a[len(long) + 1:]
        elif a.startswith(short) and not a.startswith("--"):
            v = a[len(short):].lstrip("=")
        else:
            continue
        return int(v) if v.isdigit() else ALL
    return None


def usual(command, workers=None):
    """(cores, GB) from the table that `loadcap run` uses too. workers: the number the command itself gives, or ALL."""
    global _sizes
    if _sizes is None:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sizes.json"), encoding="utf-8") as f:
            _sizes = json.load(f)["sizes"]
    cpu, ram = _sizes.get(command) or _sizes.get(command.split()[0]) or (4, 4)
    if workers in (None, ALL):
        return workers or cpu, ram
    return workers, max(ram, min(workers, os.cpu_count() or 1) * GB_PER_WORKER)


def _subcommand(*names):
    def rule(prog, args):
        name = _sub(args, *names)
        return name and (prog + " " + name,) + usual(prog + " " + name)
    return rule


def _webpack(prog, args):
    return not _sub(args, "serve", "s", "watch", "w", "configtest", "info", "init") and ("webpack",) + usual("webpack")


def _monorepo(prog, args):
    if prog == "nx" and re.search(r"\s(-t|--targets?)[ =](\S+,)?(%s)[, ]" % "|".join(SERVES), " %s " % " ".join(args)):
        return None                         # `nx run-many -t serve`
    names = ("build", "test", "run-many", "affected")
    name = _sub(args, *names) or (_sub(args, "run") and _sub(_after(args, "run"), "build", "test"))
    return name and (prog + " " + name,) + usual(prog + " " + name)


def _cargo(prog, args):
    n = _count(args, "-j", "--jobs")
    if _sub(args, "nextest"):
        return _sub(_after(args, "nextest"), "run") and ("cargo nextest",) + usual("cargo nextest", n)
    name = _sub(args, "build", "b", "test", "t", "bench", "check", "c", "clippy", "doc", "install")
    label = "cargo " + {"b": "build", "t": "test", "c": "check"}.get(name, name)
    return name and (label,) + usual(label, n)


def _go(prog, args):
    name = _sub(args, "build", "test")
    return name and any(a.endswith("...") for a in args) and ("go " + name,) + usual("go " + name)


def _xcodebuild(prog, args):
    light = ("-list", "-showsdks", "-showBuildSettings", "-showdestinations", "-usage", "-checkFirstLaunchStatus",
             "-runFirstLaunch", "-license", "-downloadPlatform", "-showComponent", "clean")
    actions = ("build", "test", "archive", "analyze", "build-for-testing", "test-without-building", "docbuild", "install")
    name = next((a for a in args if a in actions), "")
    if not name and any(a in light or a.startswith("-export") or a.startswith("-create") for a in args):
        return None
    return (("xcodebuild " + name).strip(),) + usual("xcodebuild")


GRADLE_TASK = re.compile(r"(?:.*:)?(assemble|build|bundle|check|compile|connected|install|lint|package|test)(?!Environment)\w*$")


def _gradle(prog, args):
    task = next((a for a in args if a[:1] != "-" and GRADLE_TASK.match(a)), "")
    return task and not {"-t", "--continuous", "-m"} & set(args) and ("gradle " + task.split(":")[-1],) + usual("gradle")


def _maven(prog, args):
    goal = next((a for a in args if a in ("compile", "test", "package", "verify", "install", "deploy")), "")
    return goal and ("mvn " + goal,) + usual("mvn")


def _make(prog, args):
    n = _count(args, "-j", "--jobs")
    if n is None or (n != ALL and n <= 2) or {"-n", "--just-print", "--recon", "-q", "--question"} & set(args):
        return None
    return (prog + " -j",) + usual(prog, n)


def _ninja(prog, args):
    return not {"-t", "-n"} & set(args) and ("ninja",) + usual("ninja", _count(args, "-j", "--jobs"))


def _cmake(prog, args):
    return args[:1] == ["--build"] and ("cmake --build",) + usual("cmake", _count(args, "-j", "--jobs"))


def _ctest(prog, args):
    n = _count(args, "-j", "--parallel")
    if n is None or (n != ALL and n <= 2) or any(a == "-N" or a == "--show-only" or a.startswith("--show-only=") for a in args):
        return None
    return "ctest -j", n, 4 if n == ALL else max(2, n * 0.5)


def _meson(prog, args):
    if not _sub(args, "compile"):
        return None
    n = _count(_after(args, "compile"), "-j", "--jobs")
    if n is not None and n != ALL and n <= 2:
        return None
    n = ALL if n is None else n
    return "meson compile", n, 4 if n == ALL else max(2, n * 0.5)


def _pytest(prog, args):
    n = _count(args, "-n", "--numprocesses")
    if n is None or (n != ALL and n <= 1):
        return None
    return ("pytest -n",) + usual("pytest", n)


def _docker(prog, args):
    name = _sub(args, "build", "buildx", "compose", "image", "builder")
    if name in ("buildx", "compose", "image", "builder"):
        kind = _sub(_after(args, name), "build", "bake")
        name = kind and name + " " + kind
    return name and (prog + " " + name,) + usual(prog + " " + name)


def _ffmpeg(prog, args):
    return "-i" in args and len(args) > 2 and (prog,) + usual(prog)


def _blender(prog, args):
    return ({"-b", "--background"} & set(args)) and ("blender render",) + usual("blender")


HEAVY = {
    "next": _subcommand("build"), "vite": _subcommand("build"),
    "nuxt": _subcommand("build", "generate"), "nuxi": _subcommand("build", "generate"),
    "astro": _subcommand("build"), "gatsby": _subcommand("build"),
    "ng": _subcommand("build"), "webpack": _webpack, "turbo": _monorepo, "nx": _monorepo,
    "playwright": _subcommand("test"), "cypress": _subcommand("run"),
    "cargo": _cargo, "go": _go, "swift": _subcommand("build", "test"), "xcodebuild": _xcodebuild,
    "gradle": _gradle, "gradlew": _gradle, "mvn": _maven, "mvnw": _maven,
    "dotnet": _subcommand("build", "test", "publish"), "flutter": _subcommand("build", "test"),
    "make": _make, "gmake": _make, "ninja": _ninja, "cmake": _cmake,
    "bazel": _subcommand("build", "test"), "bazelisk": _subcommand("build", "test"),
    "pytest": _pytest, "py.test": _pytest,
    "docker": _docker, "podman": _docker, "docker-compose": _subcommand("build"),
    "ffmpeg": _ffmpeg, "HandBrakeCLI": _ffmpeg, "blender": _blender,
    "ctest": _ctest, "meson": _meson,
}

# Wrappers and runners looked through to find the program that does the work.
# name -> (options without a value, options with one)
RUNNERS = {
    "nohup": ((), ()),
    "nice": (("--",), ("-n", "--adjustment")),
    "stdbuf": ((), ("-o", "-e", "-i")),
    "caffeinate": (("-d", "-i", "-m", "-s", "-u", "--"), ("-t",)),
    "env": (("-i", "--ignore-environment", "-", "--"), ("-u", "--unset")),
    "npx": (("-y", "--yes", "--no", "--no-install", "-q", "--quiet", "--"), ()),
    "bunx": (("--bun",), ()),
    "pnpx": ((), ()),
    "timeout": (("--foreground", "--preserve-status", "-v", "--verbose"), ("-k", "-s", "--kill-after", "--signal")),
}
RUNNERS["gtimeout"] = RUNNERS["timeout"]
UV_RUN = (("--frozen", "--locked", "--no-sync", "--isolated", "--all-extras", "--all-groups", "--dev", "--no-dev", "--"),
          ("--with", "--extra", "--group", "-p", "--python", "--package"))
# Subcommands and programs that run until somebody ends them (see RunsOn)
SERVES = ("start", "dev", "develop", "serve", "preview")
SERVE_TOOLS = {"next", "vite", "nuxt", "nuxi", "astro", "gatsby", "ng", "webpack", "turbo", "nx"}
SERVERS = {"nodemon", "serve", "http-server", "webpack-dev-server"}
PM_EXEC = {"npm": ("exec", "x"), "pnpm": ("exec", "dlx"), "yarn": ("exec", "dlx"), "bun": ("x",)}
NPM_RUN_ALL = {"run-p", "run-s", "npm-run-all"}


def _skip_options(argv, spec):
    """argv without its leading options, or [] when one of them is not in spec."""
    flags, valued = spec
    short_flags = {f[1] for f in flags if len(f) == 2 and f[0] == "-" and f != "--"}
    i = 0
    while i < len(argv) and argv[i][:1] == "-":
        a = argv[i]
        if a == "--" and "--" in flags:
            return argv[i + 1:]
        if a in flags:
            i += 1
        elif a in valued:
            i += 2
        elif any(a.startswith(v + "=") if v.startswith("--") else a.startswith(v) for v in valued):
            i += 1
        elif len(a) > 2 and a[1] != "-" and short_flags and all(c in short_flags for c in a[1:]):
            i += 1
        else:
            return []
    return argv[i:]


def unwrap(argv, seen=None):
    """argv from the program that does the work on: `timeout 60 npx next build` -> `next build`. seen: gets each form on the way."""
    for _ in range(6):
        if seen is not None:
            seen.append(argv)
        if not argv:
            return argv
        prog, rest = os.path.basename(argv[0]), argv[1:]
        name = re.sub(r"(?<=.)@.*$", "", prog)
        if prog == "nice" and rest and re.match(r"--?[0-9]+$", rest[0]):
            argv = rest[1:]
        elif prog in RUNNERS:
            argv = _skip_options(rest, RUNNERS[prog])
            if prog in ("timeout", "gtimeout"):
                argv = argv[1:]             # the duration
            elif prog == "env":
                while argv and ASSIGN.match(argv[0]):
                    argv = argv[1:]
        elif name == "cross-env":
            while rest and ASSIGN.match(rest[0]):
                rest = rest[1:]
            argv = rest
        elif prog == "uv" and rest[:1] == ["run"]:
            argv = _skip_options(rest[1:], UV_RUN)
        elif prog in ("poetry", "pipenv", "pdm", "rye") and rest[:1] == ["run"]:
            argv = rest[1:]
        elif re.match(r"python[0-9.]*$", prog):
            while rest and re.match(r"-[BEIOsSu]+$", rest[0]):
                rest = rest[1:]
            if rest[:2] != ["-m", "pytest"]:
                return argv
            argv = rest[1:]
        elif prog in PM_EXEC and rest and rest[0] in PM_EXEC[prog]:
            argv = rest[2:] if rest[1:2] == ["--"] else rest[1:]
        else:
            return argv
    return argv


def _find_scripts(cwd):
    d = cwd
    while not os.path.isfile(os.path.join(d, "package.json")):
        if os.path.dirname(d) == d:
            return None, {}
        d = os.path.dirname(d)
    with open(os.path.join(d, "package.json"), encoding="utf-8") as f:
        return d, json.load(f).get("scripts") or {}


def _runs_on(words):
    """Does this command of a package script start a server or a watcher, which runs until somebody ends it?"""
    argv = unwrap(words)
    if not argv:
        return False
    prog, args = re.sub(r"(?<=.)@.*$", "", os.path.basename(argv[0])), argv[1:]
    if prog in SERVERS or (prog == "vite" and not _sub(args, "build", "optimize")):
        return True
    if any(a in ("--watch", "--watchAll", "--watch=true", "--watchAll=true") for a in args):
        return True
    if prog in PM_EXEC or prog in ("turbo", "nx"):
        args = args[1:] if args[:1] in (["run"], ["run-script"]) else args
    return (prog in PM_EXEC or prog in SERVE_TOOLS) and bool(_sub(args, *SERVES))


def _steps(script, cwd, depth):
    """What heavy() says about each command of a package script that is heavy."""
    hits = []
    for c in parse(script):
        words = [w.text for w in c.words]
        while words and ASSIGN.match(words[0]):
            words = words[1:]
        if _runs_on(words):
            raise RunsOn()
        hit = heavy(words, cwd, depth + 1)
        if hit:
            hits.append(hit)
    return hits


def _script(scripts, name, d, depth):
    """The heavy commands of the package script `name`. RunsOn when it, or the pre and post script run with it, starts a server."""
    hits = _steps(scripts.get(name) or "", d, depth)
    for around in ("pre" + name, "post" + name):
        try:
            _steps(scripts.get(around) or "", d, depth)
        except RunsOn:
            raise
        except (Unsure, ValueError, IndexError):
            pass
    return hits


def _combine(label, hits):
    if not hits:
        return None
    return (label, ALL if any(h[1] == ALL for h in hits) else max(h[1] for h in hits), max(h[2] for h in hits))


def _match_scripts(pattern, scripts):
    if "*" not in pattern:
        return [pattern] if pattern in scripts else []
    rx = ".*".join("[^:]*".join(re.escape(p) for p in part.split("*")) for part in pattern.split("**"))
    return [name for name in scripts if re.fullmatch(rx, name)]


def _npm_run_all(prog, args, cwd, depth):
    """`run-p`, `run-s`, `npm-run-all`: is any package.json script they name heavy?"""
    if cwd is None or depth > 3:
        return None
    d, scripts = _find_scripts(cwd)
    if not scripts:
        return None
    i, seen, hits = 0, set(), []
    try:
        while i < len(args):
            a = args[i]
            if a in ("--npm-path", "--max-parallel"):
                i += 2
                continue
            i += 1
            if a[:1] == "-" or not a.strip():
                continue
            for name in _match_scripts(a.split()[0], scripts):
                if name not in seen:
                    seen.add(name)
                    hits.extend(_script(scripts, name, d, depth))
    except RunsOn:
        if depth:
            raise
        return None
    return _combine(prog, hits)


def _package_script(argv, cwd, depth):
    """`npm run build`, `yarn build`, `npm test`: is the package.json script behind it heavy?"""
    prog, args = os.path.basename(argv[0]), argv[1:]
    ran = args[:1] in (["run"], ["run-script"])
    if ran:
        args = args[1:]
    if not args or cwd is None or depth > 3:
        return None
    name, extra = args[0], args[1:]
    if not ran and prog == "npm":
        if name not in ("test", "t"):
            return None
        name = "test"
    if not ran and prog == "bun":
        return None                         # `bun test` / `bun build` are bun's own commands
    own = extra[:extra.index("--")] if "--" in extra else (extra if prog in ("npm", "pnpm") else [])
    if any(a[:1] == "-" and a not in ("-s", "--silent", "--if-present") for a in own):
        return None                         # (--workspace, --filter, --prefix: another package.json)
    d, scripts = _find_scripts(cwd)
    if not scripts.get(name):
        return None if ran else heavy(args, cwd, depth + 1)       # `yarn next build`: a program, not a script
    try:
        hits = _script(scripts, name, d, depth)
    except RunsOn:
        if depth:
            raise                           # (the script that runs this one must not be queued either)
        return None
    return _combine("%s %s%s" % (prog, "run " if ran else "", name), hits)


def heavy(argv, cwd, depth=0):
    """(label, cores, GB) when argv is a heavy command, else None. The label never quotes the arguments."""
    argv = unwrap(argv)
    if not argv:
        return None
    prog, args = re.sub(r"(?<=.)@.*$", "", os.path.basename(argv[0])), argv[1:]        # (npx playwright@latest)
    mine = args[:args.index("--")] if "--" in args and prog not in PM_EXEC else args
    if NEVER & set(mine) or any(a.startswith("--watch") for a in args):
        return None
    if prog in PM_EXEC:
        return _package_script(argv, cwd, depth)
    if prog in NPM_RUN_ALL:
        return _npm_run_all(prog, mine, cwd, depth)
    rule = HEAVY.get(prog)
    return (rule(prog, mine) or None) if rule else None


# ---------------------------------------------------------------------------- the user's own permission rules
def _same_prefix(rule, words):
    """rule: words, lists of words, or None for one that this hook could not read (it may be any word)."""
    for r, w in zip(rule, words):
        if r is None:
            continue
        if isinstance(r, str) and "*" in r:
            return True
        if w != r and not (isinstance(r, (list, tuple)) and w in r):
            return False
    return True


_session = []       # the folders of the agent's session: its rules count wherever the command does its `cd`


def _project_dirs(cwd):
    """cwd, the session's folders, and the parents of each up to its repository root; never the home folder (that is the user level)."""
    home, seen = os.path.realpath(os.path.expanduser("~")), set()
    for d in [cwd] + _session:
        d = os.path.realpath(d)
        while d != home and os.path.dirname(d) != d and d not in seen:
            seen.add(d)
            yield d
            if os.path.exists(os.path.join(d, ".git")):
                break
            d = os.path.dirname(d)


def _rule_words(text):
    """`xcodebuild -scheme "My App"` in a rule: without the quotes, as parse() gives the words of a command."""
    if re.search(r"[\"'\\]", text):
        import shlex
        try:
            return shlex.split(text)
        except ValueError:                  # (`xcodebuild -scheme "My *`: any text from the quote on)
            text = re.split(r"[\"'\\]", text)[0] + "*"
    return text.split()


MANAGED = ["/etc/claude-code", "/Library/Application Support/ClaudeCode", "/etc/codex"]        # (where an administrator sets rules)


def _claude_rules(cwd):
    import glob
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    files = [os.path.join(base, n) for n in ("settings.json", "remote-settings.json")]          # (the second from Anthropic's server)
    for d in MANAGED:
        files += [os.path.join(d, "managed-settings.json")] + glob.glob(os.path.join(glob.escape(d), "managed-settings.d", "*.json"))
    home = os.path.realpath(os.path.expanduser("~"))
    for d in list(_project_dirs(cwd)) + [d for d in _session if os.path.realpath(d) == home]:       # (a session in the home folder)
        files += [os.path.join(d, ".claude", n) for n in ("settings.json", "settings.local.json")]
    for path in files:
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            perms = json.load(f).get("permissions") or {}
        for kind in ("allow", "ask", "deny"):
            for r in perms.get(kind) or []:
                m = re.match(r"Bash\((.*)\)$", r, re.S)
                if m and "loadcap" not in m.group(1):
                    text = re.sub(r"\\([\\()])", r"\1", m.group(1))       # (it writes `(`, `)` and `\` with a backslash in front)
                    if "*" in text:         # (`cargo 2>/dev/null b*`: parse() has no redirections among the words)
                        text = re.sub(r"\d*[<>].*", "*", text, flags=re.S)
                    yield _rule_words(text[:-2] if text.endswith(":*") else text)


def _codex_patterns(text):
    """The patterns of the prefix_rule()s in a Codex rule file, which is Starlark, so Python can read it. What only running it
    would tell is None (any word), or [None] (any command)."""
    import ast

    def literal(node):
        try:
            v = ast.literal_eval(node)
        except (ValueError, TypeError):
            return None
        return v if isinstance(v, (str, list, tuple)) else None
    try:
        nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError):
        return [[None]]
    bound = [n.arg for n in nodes if isinstance(n, ast.arg)]
    bound += [n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    names = {n.targets[0].id: literal(n.value) for n in nodes
             if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and bound.count(n.targets[0].id) == 1}
    calls = [n for n in nodes if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "prefix_rule"]
    inside = {id(n) for call in calls for n in ast.walk(call)}
    for n in nodes:                         # (`HEAVY.append("cargo")`, `MORE = HEAVY`: that list may have more words by then)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in inside and not isinstance(names.get(n.id), str):
            names.pop(n.id, None)
    out = []
    for call in calls:
        node = ([k.value for k in call.keywords if k.arg == "pattern"] + call.args + [None])[0]
        words = names.get(node.id) if isinstance(node, ast.Name) else None
        if isinstance(node, (ast.List, ast.Tuple)) and not any(isinstance(e, ast.Starred) for e in node.elts):
            words = [names.get(e.id) if isinstance(e, ast.Name) else literal(e) for e in node.elts]
        out.append(list(words) if isinstance(words, (list, tuple)) else [None])
    # (`deny = prefix_rule`: called by another name)
    return out + [[None]] * (sum(getattr(n, "id", "") == "prefix_rule" for n in nodes) > len(calls))


def _codex_rules(cwd):
    import glob
    base = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    for d in MANAGED:
        path = os.path.join(d, "requirements.toml")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                if "prefix_rules" in f.read():
                    yield [None]            # (Python 3.9 can't read TOML: they could name any command)
    for d in [base] + MANAGED + [os.path.join(p, ".codex") for p in _project_dirs(cwd)]:
        for path in glob.glob(os.path.join(glob.escape(d), "rules", "*.rules")):
            with open(path, encoding="utf-8") as f:
                for pattern in _codex_patterns(f.read()):
                    yield pattern


RULES = {"codex": _codex_rules, "claude": _claude_rules}       # (gemini.py adds its own)


def has_rule(agent, cwd, *spellings):
    """Does a permission rule of the user name this command? Then it stays as it is: behind `loadcap run`
    a deny rule would no longer match, an allow rule would turn into a prompt (Claude Code), and a command
    allowed outside the sandbox would run inside it (Codex)."""
    for rule in RULES[agent](cwd):
        if not rule or rule == ["*"]:
            continue
        if isinstance(rule[0], str) and "*" in rule[0]:         # `Bash(*docker*)`, `Bash(dock*)`
            head = rule[0].partition("*")[0]
            if any((not ASSIGN.match(s[0]) and os.path.basename(s[0]) in " ".join(rule)) or (head and s[0].startswith(head))
                   for s in spellings if s):
                return True
        elif any(s and _same_prefix(rule, s) for s in spellings):
            return True
    return False


def line_has_rule(agent, cwd, line):
    """Is there a rule for the whole line, `Bash(cd web && cargo build)`? It would no longer fit the new line."""
    whole = [_rule_words(line), line.split()]
    for rule in RULES[agent](cwd or "/"):
        if len(rule) == 3 and rule[1] in ("-lc", "-c") and isinstance(rule[2], str):    # (so Codex saves a line it can't take apart)
            rule = rule[2].split()
        several = any(isinstance(r, str) and re.search("[;&|]", r) for r in rule)
        if list(rule) in whole or (several and any(_same_prefix(rule, w + [""]) for w in whole)):
            return True
    return False


# ----------------------------------------------------------------------------------------- loadcap itself
def find_loadcap():
    """The absolute path of the loadcap command, or None. The agent's shell may have another PATH than this
    hook, so the rewritten command uses the full path."""
    dirs = os.environ.get("PATH", "").split(os.pathsep) + [os.path.dirname(sys.executable or "")]
    dirs += [os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    return _which("loadcap", dirs)


def _which(name, dirs=None):
    for d in dirs if dirs is not None else os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if os.path.isabs(d) and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def coordinator_settings():
    """GET /settings from the coordinator, or None when it does not answer like one within 3 seconds. (Not running is
    noticed at once. An overloaded machine, where the queue matters most, can take over a second to answer.)"""
    import socket
    url = os.environ.get("LOADCAP_URL", "").rstrip("/") or "http://127.0.0.1:%s" % (os.environ.get("LOADCAP_PORT") or 7777)
    m = re.match(r"http://([A-Za-z0-9.-]+):(\d+)$", url)
    if not m:
        return None
    with socket.create_connection((m.group(1), int(m.group(2))), timeout=3.0) as s:
        s.sendall(("GET /settings HTTP/1.0\r\nHost: %s:%s\r\n\r\n" % m.groups()).encode("ascii"))
        raw = b""
        while len(raw) < 1000000:
            part = s.recv(65536)
            if not part:
                break
            raw += part
    head, _, body = raw.partition(b"\r\n\r\n")
    st = json.loads(body) if b" 200 " in head.split(b"\r\n")[0] else None
    return st if isinstance(st, dict) and "max_cpu_cores" in st and "ram_headroom_gb" in st else None


def lease_size(cpu, ram, st, estimate=False):
    """(cores, GB) to ask for, or None. estimate: the coordinator knows that this is one and cuts the memory to what fits.
    Else the size counts as given: a lease that can never fit is refused, and `loadcap run` then does not run the
    command. So stay well within a small machine: at most an eighth of its RAM (at least 1 GB)."""
    if not (st.get("backends") or {}).get("mac", True):
        return None
    cores = os.cpu_count() or 1
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024.0 ** 3
    cpu = min(max(4, cores // 2) if cpu == ALL else cpu, cores, st["max_cpu_cores"] or cores)
    ram = min(ram, st.get("max_ram_gb") or total)
    if estimate:
        return max(1, int(cpu)), round(ram, 1)
    ram = min(ram, max(1.0, total / 8))
    if ram + st["ram_headroom_gb"] > total * 0.95:
        return None
    return max(1, int(cpu)), round(ram, 1)


def takes_estimates(exe, st, env=os.environ):
    """Does this loadcap command know --approx-cpu/--approx-ram? Any other would not run the user's command at all, so
    only the one that the coordinator names as its own counts (and not when PYTHONPATH may make it load other code)."""
    own = st.get("approx_command")
    return isinstance(own, str) and os.path.realpath(exe) == own and not env.get("PYTHONPATH")


def quote(s):
    return s if re.match(r"[A-Za-z0-9_./+-]+$", s) else "'" + s.replace("'", "'\"'\"'") + "'"


def _insertion(cmd, cwd, path_changed, agent):
    """(position, text to put after `--`, label, cores, GB) for one heavy command, else None."""
    words = cmd.words
    k = 1 if words and words[0].text == "time" else 0
    first = k
    while k < len(words) and ASSIGN.match(words[k].text):
        k += 1
    if k >= len(words) or not words[k].static:
        return None
    argv = [w.text for w in words[k:]]
    hit = heavy(argv, cwd)
    if not hit:
        return None
    names = [w.text.split("=")[0] for w in words[first:k]]
    if any(n.startswith(OURS_TOO) and not n.startswith("PYTHON") for n in names):
        return None
    if not path_changed and "/" not in argv[0] and not {"PATH", "PATH+"} & set(names) and not _which(argv[0]):
        return None                         # an alias, a shell function or a typo: loadcap could not run it
    # (a rule can name any of them: `time CI=1 npx next build`, `CI=1 npx next build`, `npx next build`, ...)
    forms = [[w.text for w in words], [w.text for w in words[first:]]]
    forms.append(unwrap(argv, forms))
    forms += [" ".join(f).split() for f in forms]       # (Claude Code takes the rule `cargo test a b` for `cargo test "a b"` too)
    forms += [[os.path.basename(f[0])] + f[1:] for f in forms if f and not ASSIGN.match(f[0])]     # (and `gradlew build` for `./gradlew build`)
    if has_rule(agent, cwd or "/", *forms):
        return None
    if any(n.startswith("PYTHON") for n in names):
        # PYTHONPATH=src pytest: meant for the command, not for loadcap, which is a Python program too
        if not all(w.static for w in words[first:k]) or any(n.endswith("+") for n in names):
            return None                     # (`A+=x` adds to the shell's variable; for env it is a variable named `A+`)
        return (words[first].start, "env ") + hit
    return (words[k].start, "") + hit


def rewrite(command, cwd, agent, env=os.environ):
    """The command with its heavy parts behind `loadcap run`, or None to leave it alone."""
    if env.get("LOADCAP_HOOK", "").lower() in ("0", "off", "no", "false"):
        return None                         # switched off (inside a loadcap job `loadcap run` knows itself what to do)
    _session[:] = [d for d in (cwd, env.get("CLAUDE_PROJECT_DIR")) if d]       # (Gemini CLI sets that too)
    cmds, folder = parse(command), cwd
    path_changed, found = False, []
    for c in cmds:
        name = c.words[0].text if c.words else ""
        hit = _insertion(c, cwd, path_changed, agent)
        if hit:
            found.append((c, hit))
        if name == "cd":
            target = c.words[1] if len(c.words) == 2 else None
            known = cwd and target and target.static and target.text != "-"
            cwd = os.path.normpath(os.path.join(cwd, target.text)) if known else None
        elif name in ("pushd", "popd"):
            cwd = None
        elif name == "export" and any(w.text.startswith(OURS_TOO) for w in c.words[1:]):
            return None
        path_changed = path_changed or name in CHANGES_PATH or name.startswith(("PATH=", "PATH+="))
    pipelines = [c.pipeline for c, _ in found]
    pipelines += {c.pipeline for c in cmds if QUEUED.search(" ".join(w.text for w in c.words))} & set(pipelines)
    if not found or len(set(pipelines)) < len(pipelines):
        return None     # (two leases in one pipeline could wait for each other for ever)
    if line_has_rule(agent, folder, command):
        return None
    exe = find_loadcap()
    if not exe:
        raise NotInstalled()
    st = coordinator_settings()
    if not st:
        return None
    approx = "approx-" if takes_estimates(exe, st, env) else ""
    for c, (pos, prefix, label, cpu, ram) in reversed(found):
        size = lease_size(cpu, ram, st, bool(approx))
        if not size:
            return None
        # no "queued" line on stderr where the command's own output is captured or filtered
        quiet = "-q " if c.redirected or sum(1 for x in cmds if x.pipeline == c.pipeline) > 1 else ""
        command = "%s%s run %s--%scpu %d --%sram %g --label %s -- %s%s" % (
            command[:pos], quote(exe), quiet, approx, size[0], approx, size[1], quote(label), prefix, command[pos:])
    return command


def nobody_to_ask(mode, env=os.environ):
    """Claude Code, in a run where a permission prompt becomes a denial (`claude -p`, dontAsk mode). A command
    allowed there by a flag this hook cannot see (--allowedTools) would be denied in its new form."""
    if mode == "bypassPermissions":
        return False
    attended = env.get("CLAUDE_CODE_SESSION_ATTENDED") or ("0" if env.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli" else "1")
    return mode == "dontAsk" or attended == "0"


def hint(agent, event, env=os.environ):
    """One line for the person (systemMessage: the model doesn't get it) when a heavy command runs and loadcap is not
    installed. At most once per session and three times in all: an empty file in the plugin's own data folder stands for
    each. Without that folder this is not the plugin, and nothing is said."""
    data, session = env.get("CLAUDE_PLUGIN_DATA"), str(event.get("session_id") or "")
    if not data or not re.match(r"[A-Za-z0-9_-]+$", session) or env.get("CLAUDE_CODE_REMOTE") == "true":
        return None                         # (a cloud session: not the person's computer)
    if agent == "claude" and nobody_to_ask(None, env):
        return None
    os.makedirs(data, exist_ok=True)
    if len([n for n in os.listdir(data) if n.startswith("hint-")]) >= 3:
        return None
    os.close(os.open(os.path.join(data, "hint-" + session), os.O_CREAT | os.O_EXCL))      # (there already: an error, so no output)
    return {"systemMessage": "loadcap is not installed on this computer, so heavy commands don't wait for their turn. "
                             "To set it up, type %sloadcap:setup" % ("$" if agent == "codex" else "/")}


def answer(agent, event):
    """The hook's answer to one PreToolUse event, or None for "no opinion"."""
    tool_input = event.get("tool_input")
    if event.get("tool_name") != "Bash" or not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return None
    if event.get("tool_target_is_remote") or event.get("review_only"):
        return None                         # (Codex) runs on another machine, or is only being reviewed
    if agent == "claude" and nobody_to_ask(event.get("permission_mode")):
        return None
    try:
        new = rewrite(tool_input["command"], event.get("cwd") or None, agent)
    except NotInstalled:
        return hint(agent, event)
    if not new:
        return None
    out = {"hookEventName": "PreToolUse", "updatedInput": dict(tool_input, command=new)}
    if agent == "codex":
        # Codex takes updatedInput only together with "allow". Its approvals and sandbox still apply to the new
        # command. In Claude Code "allow" would skip the permission prompt, so there it is left out.
        out["permissionDecision"] = "allow"
    return {"hookSpecificOutput": out}


def main(argv):
    try:
        import signal
        signal.alarm(5)                     # never hold up the agent
        out = answer("codex" if argv[1:] == ["codex"] else "claude", json.loads(sys.stdin.buffer.read().decode("utf-8")))
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    except Exception:
        pass


if __name__ == "__main__":
    main(sys.argv)
