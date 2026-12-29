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
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
# $(nproc), $(sysctl -n hw.ncpu): plain words only, so the first ")" is the end
SIMPLE_SUBST = re.compile(r"\$\([A-Za-z0-9_ ./=:-]*\)")
SIMPLE_VAR = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\}|[0-9?#@*$-])")


class Unsure(Exception):
    """Something this small parser does not handle: leave the whole command alone."""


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
    pipeline = 0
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
        elif two in ("&&", "||") or c in ";\n":
            if two == ";;":
                raise Unsure("case")
            pipeline += 1
            cmds.append(Command(pipeline))
            i += 2 if two in ("&&", "||") else 1
        elif c == "|":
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


def _subcommand(names, cpu, ram):
    def rule(prog, args):
        name = _sub(args, *names)
        return name and (prog + " " + name, cpu, ram)
    return rule


def _webpack(prog, args):
    return not _sub(args, "serve", "s", "watch", "w", "configtest", "info", "init") and ("webpack", 4, 4)


def _monorepo(prog, args):
    names = ("build", "test", "run-many", "affected")
    name = _sub(args, *names) or (_sub(args, "run") and _sub(_after(args, "run"), "build", "test"))
    return name and (prog + " " + name, ALL, 4)


def _cargo(prog, args):
    if _sub(args, "nextest"):
        return _sub(_after(args, "nextest"), "run") and ("cargo nextest", ALL, 4)
    name = _sub(args, "build", "b", "test", "t", "bench", "check", "c", "clippy", "doc", "install")
    return name and ("cargo " + {"b": "build", "t": "test", "c": "check"}.get(name, name), ALL, 4)


def _go(prog, args):
    name = _sub(args, "build", "test")
    return name and any(a.endswith("...") for a in args) and ("go " + name, ALL, 2)


def _xcodebuild(prog, args):
    light = ("-list", "-showsdks", "-showBuildSettings", "-showdestinations", "-usage", "-checkFirstLaunchStatus",
             "-runFirstLaunch", "-license", "-downloadPlatform", "-showComponent", "clean")
    actions = ("build", "test", "archive", "analyze", "build-for-testing", "test-without-building", "docbuild", "install")
    name = next((a for a in args if a in actions), "")
    if not name and any(a in light or a.startswith("-export") or a.startswith("-create") for a in args):
        return None
    return ("xcodebuild " + name).strip(), ALL, 4


GRADLE_TASK = re.compile(r"(?:.*:)?(assemble|build|bundle|check|compile|connected|install|lint|package|test)(?!Environment)\w*$")


def _gradle(prog, args):
    task = next((a for a in args if a[:1] != "-" and GRADLE_TASK.match(a)), "")
    return task and not {"-t", "--continuous", "-m"} & set(args) and ("gradle " + task.split(":")[-1], ALL, 4)


def _maven(prog, args):
    goal = next((a for a in args if a in ("compile", "test", "package", "verify", "install", "deploy")), "")
    return goal and ("mvn " + goal, 4, 4)


def _make(prog, args):
    n = _count(args, "-j", "--jobs")
    if n is None or (n != ALL and n <= 2) or {"-n", "--just-print", "--recon", "-q", "--question"} & set(args):
        return None
    return prog + " -j", n, 4 if n == ALL else max(2, n * 0.5)


def _ninja(prog, args):
    return not {"-t", "-n"} & set(args) and ("ninja", ALL, 4)


def _cmake(prog, args):
    return args[:1] == ["--build"] and ("cmake --build", ALL, 4)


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
    return "pytest -n", n, 4 if n == ALL else max(2, n * 0.5)


def _docker(prog, args):
    name = _sub(args, "build", "buildx", "compose", "image", "builder")
    if name in ("buildx", "compose", "image", "builder"):
        kind = _sub(_after(args, name), "build", "bake")
        name = kind and name + " " + kind
    return name and (prog + " " + name, 4, 4)


def _ffmpeg(prog, args):
    return "-i" in args and len(args) > 2 and (prog, 4, 2)


def _blender(prog, args):
    return ({"-b", "--background"} & set(args)) and ("blender render", ALL, 4)


HEAVY = {
    "next": _subcommand(("build",), 4, 4), "vite": _subcommand(("build",), 4, 4),
    "nuxt": _subcommand(("build", "generate"), 4, 4), "nuxi": _subcommand(("build", "generate"), 4, 4),
    "astro": _subcommand(("build",), 4, 4), "gatsby": _subcommand(("build",), 4, 4),
    "ng": _subcommand(("build",), 4, 4), "webpack": _webpack, "turbo": _monorepo, "nx": _monorepo,
    "playwright": _subcommand(("test",), 4, 4), "cypress": _subcommand(("run",), 4, 4),
    "cargo": _cargo, "go": _go, "swift": _subcommand(("build", "test"), ALL, 4), "xcodebuild": _xcodebuild,
    "gradle": _gradle, "gradlew": _gradle, "mvn": _maven, "mvnw": _maven,
    "dotnet": _subcommand(("build", "test", "publish"), 4, 4), "flutter": _subcommand(("build", "test"), 4, 4),
    "make": _make, "gmake": _make, "ninja": _ninja, "cmake": _cmake,
    "bazel": _subcommand(("build", "test"), ALL, 4), "bazelisk": _subcommand(("build", "test"), ALL, 4),
    "pytest": _pytest, "py.test": _pytest,
    "docker": _docker, "podman": _docker, "docker-compose": _subcommand(("build",), 4, 4),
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


def unwrap(argv):
    """argv from the program that does the work on: `timeout 60 npx next build` -> `next build`."""
    for _ in range(6):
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


def _eval_script(script, d, depth):
    hits = []
    for c in parse(script):
        words = [w.text for w in c.words]
        while words and ASSIGN.match(words[0]):
            words = words[1:]
        hit = heavy(words, d, depth + 1)
        if hit:
            hits.append(hit)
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
                hits.extend(_eval_script(scripts[name], d, depth))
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
    script = scripts.get(name)
    if not script:
        return None if ran else heavy(args, cwd, depth + 1)       # `yarn next build`: a program, not a script
    return _combine("%s %s%s" % (prog, "run " if ran else "", name), _eval_script(script, d, depth))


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
    for r, w in zip(rule, words):
        if isinstance(r, str) and "*" in r:
            return True
        if w != r and not (isinstance(r, (list, tuple)) and w in r):
            return False
    return True


def _project_dirs(cwd):
    """cwd and its parents up to the repository root; never the home folder (that is the user level)."""
    home, d = os.path.realpath(os.path.expanduser("~")), os.path.realpath(cwd)
    while d != home and os.path.dirname(d) != d:
        yield d
        if os.path.exists(os.path.join(d, ".git")):
            return
        d = os.path.dirname(d)


def _claude_rules(cwd):
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    files = [os.path.join(base, "settings.json"), "/etc/claude-code/managed-settings.json",
             "/Library/Application Support/ClaudeCode/managed-settings.json"]
    for d in _project_dirs(cwd):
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
                    text = m.group(1)
                    yield (text[:-2] if text.endswith(":*") else text).split()


def _codex_rules(cwd):
    import ast
    import glob
    base = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    for d in [base, "/etc/codex"] + [os.path.join(p, ".codex") for p in _project_dirs(cwd)]:
        for path in glob.glob(os.path.join(glob.escape(d), "rules", "*.rules")):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for m in re.finditer(r"pattern\s*=\s*(\[(?:[^\[\]]|\[[^\[\]]*\])*\])", text):
                yield ast.literal_eval(m.group(1))


def has_rule(agent, cwd, *spellings):
    """Does a permission rule of the user name this command? Then it stays as it is: behind `loadcap run`
    a deny rule would no longer match, an allow rule would turn into a prompt (Claude Code), and a command
    allowed outside the sandbox would run inside it (Codex)."""
    for rule in (_codex_rules if agent == "codex" else _claude_rules)(cwd):
        if not rule or rule == ["*"]:
            continue
        if isinstance(rule[0], str) and "*" in rule[0]:         # `Bash(*docker*)`
            if any(os.path.basename(s[0]) in " ".join(rule) for s in spellings if s):
                return True
        elif any(s and _same_prefix(rule, s) for s in spellings):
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


def lease_size(cpu, ram, st):
    """(cores, GB) to ask for, or None. A lease that can never fit is refused, and `loadcap run` then does
    not run the command: stay within the machine and the user's caps. The RAM estimates are for a big
    machine; a small one asks for at most an eighth of its RAM (at least 1 GB)."""
    if not (st.get("backends") or {}).get("mac", True):
        return None
    cores = os.cpu_count() or 1
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024.0 ** 3
    cpu = min(max(4, cores // 2) if cpu == ALL else cpu, cores, st["max_cpu_cores"] or cores)
    ram = min(ram, max(1.0, total / 8), st.get("max_ram_gb") or total)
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
    if has_rule(agent, cwd or "/", argv, unwrap(argv)):
        return None
    if any(n.startswith("PYTHON") for n in names):
        # PYTHONPATH=src pytest: meant for the command, not for loadcap, which is a Python program too
        if not all(w.static for w in words[first:k]):
            return None
        return (words[first].start, "env ") + hit
    return (words[k].start, "") + hit


def rewrite(command, cwd, agent, env=os.environ):
    """The command with its heavy parts behind `loadcap run`, or None to leave it alone."""
    if env.get("LOADCAP_HOOK", "").lower() in ("0", "off", "no", "false"):
        return None                         # switched off (inside a loadcap job `loadcap run` knows itself what to do)
    cmds = parse(command)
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
    if not found or len(set(pipelines)) < len(pipelines):
        return None     # (two leases in one pipeline could wait for each other for ever)
    exe = find_loadcap()
    st = exe and coordinator_settings()
    if not st:
        return None
    approx = "approx-" if takes_estimates(exe, st, env) else ""
    for c, (pos, prefix, label, cpu, ram) in reversed(found):
        size = lease_size(cpu, ram, st)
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


def answer(agent, event):
    """The hook's answer to one PreToolUse event, or None for "no opinion"."""
    tool_input = event.get("tool_input")
    if event.get("tool_name") != "Bash" or not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return None
    if event.get("tool_target_is_remote") or event.get("review_only"):
        return None                         # (Codex) runs on another machine, or is only being reviewed
    if agent == "claude" and nobody_to_ask(event.get("permission_mode")):
        return None
    new = rewrite(tool_input["command"], event.get("cwd") or None, agent)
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
