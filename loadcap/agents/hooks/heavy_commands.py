"""Which commands are heavy, and what they usually need: heavy(). It looks through wrappers and package scripts, down to the
programs in heavy_programs.py. For the hook (pre_tool_use.py) and the shims (shim.py)."""
import json
import os
import re
import stat
import sys

from heavy_programs import (ALL, COMPOSE_VALUED, ENDLESS, FILES_BEHIND, HEAVY, MAY_BE_SHORT, TURBO_VALUED, TYPE_CHECKERS, _after, _bun_test, _endless,
                            _half, _program, _spelled, _sub, _vitest_watches, _watches, _words, never, usual)
from shell_line import UNREADABLE, Pattern, Unsure, parse, without_variables


# The files of a project may be written by somebody who wants this to hang or to fill the memory: before the user has agreed to anything
# (the hook), and in `loadcap run` with nobody to end it. So a file has an end, and so has all that is done for one command: a large
# workspace needs some hundred of these steps (each about 0.1 ms).
MOST_TEXT, MOST_STEPS = 1 << 20, 20000
_steps_left = [MOST_STEPS]


def _spend(steps):
    _steps_left[0] -= steps
    if _steps_left[0] < 0:
        raise Unsure("too much to look at")


def read_text(path):
    """A file that may come with a project. Raises Unsure for one without an end (a link to /dev/zero), a pipe that nobody writes to,
    or a huge one, and FileNotFoundError."""
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), encoding="utf-8") as f:
        text = f.read(MOST_TEXT + 1) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None
    if text is None or len(text) > MOST_TEXT:
        raise Unsure("not a file of the usual kind")
    _spend(1 + len(text) // 5000)
    return text


class RunsOn(Unsure):
    """A package script that starts a server or a watcher: it would keep its lease for as long as that runs."""


# Wrappers and runners looked through to find the program that does the work.
# name -> (options without a value, options with one)
PACKAGE_RUN = (("-y", "--yes", "--no", "--no-install", "-q", "--quiet", "-s", "--silent", "--bun", "-b", "--"),
               ("-p", "--package", "-w", "--workspace"))          # (npx, npm exec, pnpm dlx, bun x)
RUNNERS = {
    "nohup": ((), ()),
    "nice": (("--",), ("-n", "--adjustment")),
    "stdbuf": ((), ("-o", "-e", "-i")),
    "caffeinate": (("-d", "-i", "-m", "-s", "-u", "--"), ("-t",)),
    "env": (("-i", "--ignore-environment", "-", "--"), ("-u", "--unset")),
    "npx": PACKAGE_RUN, "bunx": PACKAGE_RUN, "pnpx": PACKAGE_RUN, "pnx": PACKAGE_RUN, "corepack": ((), ()),
    "time": (("-l", "-v", "-p", "-h"), ("-o", "-f")),               # (the program: `/usr/bin/time -l cargo build`)
    "dotenv": (("-c", "--override", "-o", "--"), ("-e", "-v", "-p")),
    "xcrun": ((), ("--sdk", "--toolchain", "-sdk", "-toolchain")),
    "arch": (("-arm64", "-x86_64"), ()),
    "timeout": (("--foreground", "--preserve-status", "-v", "--verbose"), ("-k", "-s", "--kill-after", "--signal")),
}
RUNNERS["gtimeout"] = RUNNERS["timeout"]
STARTERS = [("bundle", ["exec"]), ("rbenv", ["exec"])] + [(p, ["run"]) for p in ("poetry", "pipenv", "pdm", "rye")]
UV_RUN = (("--frozen", "--locked", "--no-sync", "--isolated", "--all-extras", "--all-groups", "--dev", "--no-dev", "--only-dev", "--active", "--no-project",
           "--all-packages", "--no-default-groups", "--no-editable", "--exact", "--upgrade", "--no-cache", "-n", "--offline", "-q", "--quiet", "--no-env-file", "-m", "--module", "--"),
          ("--with", "--extra", "--group", "-p", "--python", "--package", "--directory", "--project", "--env-file", "--only-group", "--no-group",
           "--no-extra", "--with-requirements", "--with-editable", "--from"))
# `node node_modules/jest/bin/jest.js`, `php vendor/bin/phpstan`, `python manage.py`, `php artisan`: the file is the program
NODE_FILE = Pattern(r"(?:.*/)?node_modules/(?:\.bin/|.+/)(?!(?:cli|index|main|server|bin|dev)\.)([\w-]+)(?:\.[cm]?js)?$")
PHP_FILE = Pattern(r"(?:.*/)?(?:vendor/bin/([\w-]+)|(artisan))$")
# Subcommands and programs that run until somebody ends them (see RunsOn)
SERVES = ("start", "dev", "develop", "serve", "server", "preview", "watch", "studio", "show-report", "runserver")
SERVERS = {"nodemon", "serve", "http-server", "http.server", "webpack-dev-server", "live-server", "ts-node-dev", "uvicorn", "gunicorn", "sirv",
           "browser-sync", "json-server", "react-router-serve", "remix-serve", "onchange", "chokidar", "electron", "sphinx-autobuild"}
# `node dist/server.js`, `node .output/server/index.mjs`: the name of the file says it
SERVER_FILE = Pattern(r"(?:.*[/._-])?(server|serve|watch)(/(index|entry|main))?\.(?:[cm]?[jt]s|py|sh)$")
INTERPRETERS = {"node", "tsx", "ts-node", "bun", "deno", "sh", "bash"}
# Programs that start what somebody has given a name: `just serve`, `mise run dev-api`
TASKS = {"make", "gmake", "just", "task", "go-task", "mise", "rake"}
# ...and what may stand next to `tsc` or tests in a package script: programs that surely end (see _ends)
ENDS = {"eslint", "prettier", "biome", "oxlint", "stylelint", "tsc-alias", "rimraf", "shx", "copyfiles", "cpx", "cpy",
        "phpunit", "pest", "paratest", "phpstan", "psalm", "rector", "pint", "php-cs-fixer", "phpcs", "start-server-and-test", "rm", "cp", "mv", "mkdir", "echo", "cd", "true", "cat", "tee", "touch", "chmod", "ls", "tar", "zip", "gzip", "next-sitemap"}
# these too, unless they are told to watch or serve
BUNDLERS = {"tsup", "tsdown", "rollup", "esbuild", "unbuild", "babel", "swc", "sass", "postcss", "tailwindcss"}
ENDS_WITH = {"next": ("export", "lint"), "astro": ("check", "sync"), "playwright": ("test", "install"), "cypress": ("run",),
             "bun": ("test",), "artisan": ("test",), "deno": ("test", "check", "lint", "fmt", "compile", "install", "cache", "coverage")}
SHELLS = ("sh", "bash", "zsh")
DENO_NPM = Pattern(r"(run )?(-\S+ )*npm:")
YARN_BIN = ("-T", "--top-level", "-B", "--binaries-only")       # a program of the workspace's root, and never a script
# Bun's own commands: they win over a package script of that name. (`bun typecheck` is the script)
BUN_OWN = {"build", "install", "i", "ci", "add", "a", "remove", "rm", "update", "upgrade", "outdated", "audit", "link", "unlink", "publish",
           "patch", "patch-commit", "pm", "info", "why", "init", "create", "c", "repl", "exec", "dedupe", "prune", "deploy"}
PM_EXEC = {"npm": ("exec", "x"), "pnpm": ("exec", "dlx"), "yarn": ("exec", "dlx"), "bun": ("x",)}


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


def _known_file(prog, args):
    """What `node` or `php` starts, when the file is a program known by its name (NODE_FILE, PHP_FILE), else None."""
    i = 0
    while i < len(args) and args[i][:1] == "-":
        if re.match(r"--?(inspect|watch|test|eval|print|run|[eprSat]$)", args[i]) and prog == "node" or args[i] in ("-S", "-r", "-a"):
            return None
        i += 2 if args[i] in ("-d", "--import", "--require", "--loader") else 1
    m = (NODE_FILE if prog == "node" else PHP_FILE).match(args[i]) if i < len(args) else None
    return m and [m.group(m.lastindex)] + args[i + 1:]


def unwrap(argv, seen=None):
    """argv from the program that does the work on: `timeout 60 npx next build` -> `next build`. seen: gets each form on the way."""
    for _ in range(6):
        if seen is not None:
            seen.append(argv)
        if not argv:
            return argv
        prog, rest = os.path.basename(argv[0]), argv[1:]
        name = _program(prog)
        if prog == "nice" and rest and re.match(r"--?[0-9]+$", rest[0]):
            argv = rest[1:]
        elif prog in RUNNERS:
            argv = _skip_options(rest, RUNNERS[prog])
            if prog in ("timeout", "gtimeout"):
                argv = argv[1:]             # the duration
            elif prog == "env":
                argv = without_variables(argv)
        elif name == "cross-env":
            argv = without_variables(rest)
        elif prog == "uv" and _skip_options(rest, UV_RUN)[:1] == ["run"]:
            argv = _skip_options(_skip_options(rest, UV_RUN)[1:], UV_RUN)
        elif prog == "uvx" or (prog == "uv" and rest[:2] == ["tool", "run"]):
            argv = _skip_options(rest if prog == "uvx" else rest[2:], UV_RUN)
        elif (prog, rest[:1]) in STARTERS:
            argv = rest[1:]
        elif prog == "fvm" and rest[:1] in (["flutter"], ["dart"]):
            argv = rest
        elif prog == "mise" and rest[:1] in (["exec"], ["x"]) and "--" in rest:
            argv = _after(rest, "--")
        elif prog == "direnv" and rest[:1] == ["exec"]:
            argv = rest[2:]
        elif prog == "nix" and rest[:1] == ["develop"] and {"-c", "--command"} & set(rest):
            argv = rest[min(rest.index(c) for c in ("-c", "--command") if c in rest) + 1:]
        elif prog == "coverage" and rest[:1] == ["run"] and "-m" in rest:
            argv = _after(rest, "-m")
        elif prog in SHELLS and len(rest) == 2 and re.match(r"-[a-z]*c$", rest[0]) and not re.search(r"[;&|<>()$`\n#*?]", rest[1]):
            import shlex
            argv = shlex.split(rest[1])     # one plain command in a string
        elif prog == "node" or prog == "php":
            started = _known_file(prog, rest)
            if not started:
                return argv
            argv = started
        elif re.match(r"python[0-9.]*$", prog) or prog == "py":
            while prog == "py" and rest and re.match(r"-[23](\.[0-9]+)?(-(32|64|arm64))?$|-V:", rest[0]):
                rest = rest[1:]             # (`py -3.12 -m pytest`: Windows' own way to choose a Python)
            while rest and re.match(r"-([BEIOsSu]+|[XW].*)$", rest[0]):
                rest = rest[2 if rest[0] in ("-X", "-W") else 1:]
            if rest[:1] == ["-m"]:
                argv = rest[1:]
                continue
            return ["./" + rest[0]] + rest[1:] if rest[:1] == ["manage.py"] else [argv[0]] + rest
        elif name in PM_EXEC and rest and rest[0] in PM_EXEC[name]:
            argv = _skip_options(rest[1:], PACKAGE_RUN)
        elif prog == "bun" and rest[:1] == ["--bun"]:
            argv = [prog] + rest[1:]        # (`bun --bun next build`: which runtime it is to use)
        elif prog == "deno" and DENO_NPM.match(" ".join(rest)):         # `deno run -A npm:vite build`
            at = next(i for i, w in enumerate(rest) if w.startswith("npm:"))
            argv = [rest[at][len("npm:"):]] + rest[at + 1:]
        elif (prog == "yarn" and rest[:1] == ["run"] and rest[1:2] and rest[1] in YARN_BIN) or (prog == "run" and rest and rest[0] in YARN_BIN):
            argv = rest[2:] if prog == "yarn" else rest[1:]         # `yarn run -T tsc`, in a script also `run -T tsc`
        else:
            return argv
    return argv


def _trusted(name):
    """A package script called `build` or `test` ends (`build:web`, `postbuild`), or no CI could run it: there a step that isn't known
    (`next build && node scripts/copy.js`) counts as one that ends. Not `build:watch`, `test:ui`, `build-and-serve`."""
    parts = set(re.split(r"[:_.-]+", re.sub(r"^(pre|post)(?=build|test)", "", name)))
    return bool({"build", "test"} & parts) and not (ENDLESS | {"debug", "open", "hot", "live", "headed"}) & parts


def _timed(argv):
    """`timeout 60 npm test`: queued as a whole it could wait for hours, and queued inside it would lose its time to the
    waiting. Whoever writes this wants an answer by then, so it stays as it is."""
    return any(os.path.basename(a) in ("timeout", "gtimeout") for a in argv[:len(argv) - len(unwrap(argv))])


def _waits_for_somebody(words):
    """`PWDEBUG=1 playwright test` opens Playwright's inspector and stands still."""
    return any(re.match(r"PWDEBUG=(?!0?$)", w) for w in words)


def _runs_on(words, cwd):
    """Does this command of a package script start a server or a watcher, which runs until somebody ends it?"""
    argv = unwrap(words)
    if not argv:
        return False
    prog = _program(argv[0])
    args = _spelled(prog, argv[1:])
    if prog in SERVERS or (prog == "vite" and not _sub(args, "build", "optimize")) or (prog == "vitest" and _vitest_watches(args, cwd)):
        return True
    if prog == "webpack-bundle-analyzer":
        return not {"static", "json"} & {w for a in args for w in a.split("=")}
    if any(re.match(r"--(watch(All)?(=true)?|hot|ui(-host|-port)?(=.*)?)$", a) for a in args) and not (prog == "turbo" and "--ui" in args):
        return True
    if (prog in BUNDLERS and _watches(args)) or ("-w" in args and "-w" in never(prog) and prog in HEAVY and "docker" not in prog):
        return True
    if (prog in INTERPRETERS or prog.startswith("python")) and SERVER_FILE.match(_sub(args, *args)):
        return True
    if {"-f", "-F", "--follow"} & set(args) and (prog == "tail" or "logs" in args):
        return True
    if prog == "docker-compose" or (prog in ("docker", "podman") and _sub(args, "compose")):
        up = {"up", "watch"} & set(_words(args, COMPOSE_VALUED))
        return bool(up) and not any(re.match(r"(-d|--(detach|wait|abort-on-.*|exit-code-from.*))$", a) for a in args)
    if prog in ("turbo", "nx") and set(SERVES) & {t for w in _words(args, TURBO_VALUED) for t in re.split("[:#,]", w)}:
        return True
    if prog == "cpx" and "-w" in args:
        return True
    if prog in PM_EXEC or prog in ("turbo", "nx", "lerna", "composer"):
        args = _behind_run(args)
    if prog in PM_EXEC and args and args[0][:1] != "-" and _runs_on(args, cwd):      # (`bun run vite`)
        return True
    if prog in TASKS and any(_endless(a) for a in _words(args, ("-C", "-f"))[1 if prog == "mise" else 0:]):
        return True
    # Whatever the program is: nobody calls something else `serve` or `dev` (`expo start`, `wrangler dev`, `tsx watch a.ts`)
    return prog not in ENDS and bool(_sub(args, *SERVES))


def _behind_run(args):
    """`npm run build` is `build`."""
    return args[1:] if args[:1] in (["run"], ["run-script"]) else args


def _script_commands(script, extra=()):
    """The words of each command in a package script. extra: words from the command line, which go to the last one."""
    out = []
    _spend(1 + len(script) // 50)
    for c in parse(script):
        words = [w.text for w in c.words]
        if _waits_for_somebody(words):
            raise RunsOn()
        out.append(without_variables(words))
    return out[:-1] + [out[-1] + list(extra)] if out else out


def _steps(script, cwd, depth, extra=(), trusted=False):
    """(what heavy() says about each command of a package script that is heavy, does the script surely end?) trusted: its name says so."""
    hits, ends = [], True
    for words in _script_commands(script, extra):
        if words[:1] == ["cd"] and len(words) == 2 and cwd is not None and os.path.isdir(os.path.join(cwd, words[1])):
            cwd = os.path.normpath(os.path.join(cwd, words[1]))         # (`cd web && npm run build`)
            continue
        if _runs_on(words, cwd):
            raise RunsOn()
        hit = heavy(words, cwd, depth + 1, trusted)
        if hit:
            hits.append(hit)
        # What comes before a build has to end, or nobody would ever get the build. What comes after it may be a server
        # (`vite build && node server.js`), which would hold its place for as long as it runs.
        ends = True if hit else ends and _ends(words, cwd, depth + 1)
    return hits, ends


def _ends(words, cwd, depth):
    """Does this command of a package script surely end by itself? Also `npm run lint`, when all that it starts does."""
    argv = unwrap(words)
    if not argv:
        return True
    prog, args = _program(argv[0]), argv[1:]
    if any(re.match(r"--(ui|debug)\b", a) for a in args):
        return False                        # (`playwright test --ui` waits for somebody to close it)
    if prog in BUNDLERS:
        return not _watches(args)
    if prog in RUN_ALL and depth <= 3 and not {"-k", "--kill-others"} & set(args):
        started = _started_by(prog, args, cwd)
        return bool(started) and all(_ends(w, cwd, depth + 1) for w in started)
    if _sub(args, *ENDS_WITH.get(prog, ())):
        return True
    if prog == "deno" and depth <= 3:
        name, d, command, before = _deno_task(args, cwd) or ("", cwd, None, ())
        return bool(name) and (_trusted(name) or all(_ends(w, d, depth + 1) for w in before + _script_commands(command)))
    if prog == "composer" and depth <= 3:
        name, commands = _composer_script(args, cwd) or ("", "")
        return bool(name) and (_trusted(name) or all(_ends(w, cwd, depth + 1) for w in _script_commands(commands)))
    if prog in RECIPES and depth <= 3:
        return _recipe(prog, args, cwd, depth + 1)[1]
    if prog not in PM_EXEC or depth > 3:
        return prog in ENDS or prog in ("jest", "vitest", "pytest", "svelte-check") + TYPE_CHECKERS       # (also `jest src/a`, which isn't heavy)
    args = _behind_run(args)
    d, scripts = _package_scripts(cwd)
    script = scripts.get(args[0]) if args else None
    # (a known server in it is no question here: heavy() has looked into it before and said RunsOn)
    return bool(script) and (_trusted(args[0]) or all(_ends(w, d, depth + 1) for w in _script_commands(script)))


# In a script called `build` or `test` these take a moment. (ENDS has more of them, and `node -e "..."` is one too)
MOMENT = {"exit", "test", "[", "export", "set", "unset", "sleep", "printf", "git", "find", "sed", "ln", "node-gyp-build", "husky", "publint"}


def _unknown_work(words, cwd, depth):
    """Does this command of a package script start something that nobody here knows: `node scripts/build.js`, `./build.sh`, `mocha`?"""
    argv = unwrap(words)
    if not argv or depth > 3:
        return False
    prog, args = _program(argv[0]), argv[1:]
    if prog in RUN_ALL or prog in PM_EXEC:
        name = (_behind_run(args) or [""])[0]
        if prog == "bun" and re.search(r"\w\.[cm]?[jt]sx?$", name):
            return True                     # (`bun run build.ts`)
        started = _started_by(prog, args, cwd) if prog in RUN_ALL else _script_commands(_package_scripts(cwd)[1].get(name) or "")
        return any(_unknown_work(w, cwd, depth + 1) for w in started or ())
    if prog in SHELLS:
        return bool(args) and not any(re.match(r"-[a-z]*c$", a) for a in args)
    if prog in INTERPRETERS or prog.startswith("python"):
        return "--test" in args or bool(_words(args)) and not {"-e", "--eval", "-p", "--print", "-c"} & set(args)
    return prog not in ENDS and argv[0] not in MOMENT and prog not in BUNDLERS and prog not in HEAVY and prog not in ENDS_WITH and prog != "composer"


def _up(folder):
    """The folder and all above it."""
    yield folder
    while os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
        yield folder


def _package_json(folder):
    try:
        return json.loads(read_text(os.path.join(folder, "package.json")))
    except FileNotFoundError:
        return None


def _package_scripts(cwd):
    """(folder, scripts) of the nearest package.json."""
    for d in _up(cwd):
        if os.path.isfile(os.path.join(d, "package.json")):
            return d, _package_json(d).get("scripts") or {}
    return d, {}


# Package manager -> its options for: the folder to run in, one package of the workspace, every package
SELECTS = {"npm": (("--prefix", "-C"), ("-w", "--workspace"), ("-ws", "--workspaces")),
           "pnpm": (("-C", "--dir"), ("-F", "--filter"), ("-r", "--recursive")),
           "yarn": (("--cwd",), (), ()), "bun": (("--cwd",), ("-F", "--filter"), ("--workspaces",))}
PM_PLAIN = {"-s", "--silent", "--if-present", "--stream", "--parallel", "--no-bail", "--bail", "--no-sort", "--sort", "--aggregate-output",
            "--color", "--no-color", "--bun", "-b"}
PM_VALUED = {"--workspace-concurrency", "--reporter", "--loglevel"}
# (all packages, or fewer: whatever is left out, if the script of each one ends, so does this)
FOREACH = Pattern(r"-[AWptvi]+$|--(all|worktree|parallel|topological|topological-dev|verbose|interlaced|no-private|(jobs|exclude)=.*)$")
MOST_PACKAGES = 300         # (each is a file to read, before every such command)


def _workspace(cwd):
    """(folder, patterns) of the workspace around cwd, or None."""
    for d in _up(cwd):
        try:
            text = read_text(os.path.join(d, "pnpm-workspace.yaml"))
            block = re.search(r"^packages:[ \t]*\n((?:[ \t]*(?:-.*|#.*)?(?:\n|$))+)", text, re.M)
            return d, re.findall(r"^[ \t]*-[ \t]*['\"]?([^'\"#\s]+)", block.group(1) if block else "", re.M)
        except FileNotFoundError:
            found = (_package_json(d) or {}).get("workspaces")
        if found:
            return d, found.get("packages") or [] if isinstance(found, dict) else found
    return None


def _npm_child(folder, cwd, selector, from_root):
    """npm compares selector/* with the path from cwd. From packages/api, '..' matches ../ui but not api itself."""
    relative = os.path.relpath(folder, cwd).replace(os.sep, "/")
    if selector.startswith("./"):
        relative = "./" + relative
    parent, _, child = relative.rpartition("/")
    return bool(parent) and not child.startswith(".") and parent in (re.sub(r"/+", "/", selector.rstrip("/")), from_root)


def _folders(root, pattern):
    """The folders with a package.json that a pattern of the workspace names, one level after another. (glob.glob() for the whole of
    `*/../*/../*`, or of `*/*/*` where a link leads back, can go on for ever.)"""
    import glob
    found = [root]
    for part in os.path.normpath(pattern).split(os.sep) + ["package.json"]:
        some = []
        for d in found:
            some += glob.glob(os.path.join(glob.escape(d), part))
            _spend(1 + len(some) // 100)
        found = some
    return map(os.path.dirname, found)


def _chosen(prog, names, cwd):
    """(folder, scripts) of the packages with these names, folders or simple patterns (names None: of all), or None when
    that can't be said for sure."""
    import fnmatch
    root, patterns = _workspace(cwd) or (None, ())
    if not patterns or any("**" in p for p in patterns if p[:1] != "!"):        # (`**` could mean to search node_modules)
        return None
    found = [f for p in patterns if p[:1] != "!" for f in _folders(root, p)]
    found = sorted({os.path.normpath(f) for f in found if not any(
        fnmatch.fnmatchcase(os.path.relpath(f, root).replace(os.sep, "/"), p[1:]) for p in patterns if p[:1] == "!")})
    if len(found) > MOST_PACKAGES:
        return None
    packages = [(f, _package_json(f)) for f in found]
    if names is not None:
        some = []
        for n in names:
            around = prog == "pnpm" and re.match(r"(\.\.\.\^?)?([@\w./*-]+?)(\^?\.\.\.)?$", n)
            if around and around.group(1, 3) != (None, None):
                some += packages            # (`web...`: with all that it depends on. As for FOREACH: fewer, if each one ends)
                continue
            if not re.match(r"[@\w./*-]+$", n):
                return None
            path = os.path.normpath(os.path.join(cwd, n))
            # npm also tries the selector relative to the workspace root.
            from_root = os.path.relpath(path, root).replace(os.sep, "/") if prog == "npm" and path != root else None
            got = [p for p in packages if fnmatch.fnmatchcase(p[1].get("name") or "", n) or p[0] == path
                   or (prog == "npm" and _npm_child(p[0], cwd, n, from_root))
                   or (n[:1] == "." and fnmatch.fnmatchcase(p[0], path))]
            got = got or [p for p in packages if (p[1].get("name") or "").endswith("/" + n)]        # (pnpm: `web` for `@acme/web`)
            if not got:
                return None
            some += got
        packages = some
    return [(f, p.get("scripts") or {}) for f, p in packages]


def _where(prog, args, cwd):
    """(args without the options that say where, the folder, its packages or None, how many of them run at once) for
    `pnpm --filter web build`, `npm run build -w web`, `yarn workspace web build`. None: there is an option that isn't known here."""
    folder, package, every = SELECTS[prog]
    out, names, every_one, i, at_once = [], [], False, 0, 1
    if prog == "yarn" and args[:1] == ["workspace"]:
        names, args = args[1:2], args[2:]
    elif prog == "yarn" and args[:1] == ["workspaces"]:
        every_one, args = True, args[1:]
        if args[:1] == ["foreach"]:
            args = args[1:]
            while args and (FOREACH.match(args[0]) or args[0] in ("-j", "--jobs", "--exclude")):
                option, _, value = args[0].partition("=")
                if option in ("-j", "--jobs", "--exclude") and not value:
                    value, args = args[1] if len(args) > 1 else "", args[1:]
                if option in ("-j", "--jobs"):
                    at_once = int(value) if value.isdigit() else ALL
                elif option == "--parallel" or re.match(r"-\w*p", option):
                    at_once = ALL if at_once == 1 else at_once
                args = args[1:]
        if args[:1] != ["run"]:
            return None
    while i < len(args):
        a, (option, equals, value) = args[i], args[i].partition("=")
        if a == "--" or (prog != "npm" and out and out[-1] not in ("run", "run-script")):
            out += args[i:]                 # (behind the script's name npm still reads options, the others pass them on)
            break
        if a[:1] != "-":
            out.append(a)
        elif option in folder + package:
            if not equals:
                i += 1
                value = args[i] if i < len(args) else ""
            if option in folder:
                cwd = os.path.normpath(os.path.join(cwd, value))
                if not os.path.isdir(cwd):
                    return None
            else:
                names.append(value)
        elif a in every:
            every_one = True
        elif prog == "pnpm" and a in ("-w", "--workspace-root"):
            cwd = (_workspace(cwd) or (cwd,))[0]
        elif option in PM_VALUED:
            i += not equals
        elif a not in PM_PLAIN:
            return None
        i += 1
    if not names and not every_one:
        return out, cwd, None, 1
    packages = _chosen(prog, names or None, cwd)
    return packages and (out, cwd, packages, at_once)


def _package_script(argv, cwd, depth):
    """`npm run build`, `yarn build`, `npm test`: is the package.json script behind it heavy?"""
    prog = _program(argv[0])
    where = _where(prog, argv[1:], cwd) if cwd is not None and depth <= 3 else None
    if not where:
        if prog == "bun" and argv[1:2] == ["test"]:
            return _bun_test(argv[2:])      # (needs no package.json)
        return None
    args, cwd, packages, at_once = where
    given, args = args, _behind_run(args)
    ran = given != args
    if not ran and args and args[0] in PM_EXEC[prog]:               # `pnpm --filter web exec vite build`
        return heavy([prog] + args, packages[0][0] if packages else cwd, depth + 1)
    if not args:
        return None
    name, extra = args[0], args[1:]
    if not ran and prog == "npm":
        if name not in ("test", "t"):
            return None
        name = "test"
    if not ran and prog == "pnpm" and name == "ci":
        return None                         # (a clean install)
    if not ran and prog == "bun" and packages is None:
        if name == "test":
            return _bun_test(extra)
        if name in BUN_OWN:
            return None
    if prog == "bun" and extra and {"--parallel", "--sequential"} & set(argv):
        return None                         # (`bun run --parallel build dev`: more scripts)
    if packages is None:
        packages = [_package_scripts(cwd)]
    if not any(scripts.get(name) for _, scripts in packages):
        # `yarn next build`, `bun run next build`: a program, not a script
        return None if (ran and prog in ("npm", "pnpm")) or len(packages) > 1 else heavy(args, packages[0][0], depth + 1)
    if prog != "pnpm" and "--" in extra:    # (pnpm passes on that one too)
        extra.remove("--")
    hits = []
    try:
        for d, scripts in packages:
            if scripts.get(name):
                more, ends = _steps(scripts[name], d, depth, extra, _trusted(name))
                before, after = _around(scripts, name, d, depth)
                if not (after and ends) and not _trusted(name):
                    return None
                hit = _largest(name, more + before)
                if not hit and name in ("build", "test") and not extra and any(
                        _unknown_work(w, d, depth) for w in _script_commands(scripts[name])):
                    hit = (name,) + usual("npm run build") + MAY_BE_SHORT       # (a guess by its name: a quick one starts at once)
                hits.append(hit)
    except RunsOn:
        if depth:
            raise                           # (the script that runs this one must not be queued either)
        return None
    return _largest("%s %s%s" % (prog, "run " if ran else "", name), [h for h in hits if h], at_once)


def _largest(label, hits, at_once=1):
    """What several heavy commands need that run one after another, or some of them at once."""
    if not hits:
        return None
    cores = sorted((_half() if h[1] == ALL else h[1] for h in hits), reverse=True)
    cpu = ALL if any(h[1] == ALL for h in hits) else cores[0]
    ram = max(h[2] for h in hits)
    if at_once != 1 and len(hits) > 1:      # `yarn workspaces foreach -p run build`: up to one package for every two cores
        some = sum(cores if at_once == ALL else cores[:at_once])
        cpu, ram = ALL if cpu == ALL or some >= _half() else some, max(4, ram)
    return (label, cpu, ram) + (MAY_BE_SHORT if all(h[3:] == MAY_BE_SHORT for h in hits) else ())


def _started_by(prog, args, cwd):
    """The commands that `run-p type-check "build-only {@}" --` or `concurrently "npm:build" "tsc"` starts, each as words.
    None: that can't be said."""
    out, scripts = [], _package_scripts(cwd)[1]
    if prog == "concurrently":
        names = _words(args, ("-n", "--names", "-c", "--prefix-colors", "-p", "--prefix", "-m", "--max-processes"))
    else:
        names = _words(args[:args.index("--")] if "--" in args else args, ("--max-parallel",))
    for line in names:
        words = line.split()
        task = re.match(r"(?:npm|pnpm|yarn|bun):(.*)", words[0]) if words else None
        if prog == "concurrently" and not task:
            out += _script_commands(line)
            continue
        task = task.group(1) if task else words[0] if words else ""
        like = re.escape(task).replace(r"\*\*", ".*").replace(r"\*", "[^:]*") + r"\Z"
        tasks = [task] if scripts.get(task) else [s for s in scripts if re.match(like, s)]
        if not tasks:
            return None
        given = args[args.index("--") + 1:] if "--" in args else []
        more = [w for word in words[1:] for w in (given if word == "{@}" else [] if word[:1] == "{" else [word])]
        out += [["yarn", "run", t] + more for t in tasks]       # (yarn: it passes everything on to the script)
    return out


RUN_ALL = {"run-s", "run-p", "npm-run-all", "npm-run-all2", "concurrently"}


def _run_all(prog, args, cwd, depth, trusted=False):
    """Several scripts one after another or at once. Heavy when one is and all of them surely end, or when the script around them
    is trusted to: `"build": "run-s db:migrate build:next"` is `npm run db:migrate && npm run build:next`."""
    if cwd is None or depth > 3 or (prog == "concurrently" and {"-k", "--kill-others"} & set(args)):
        return None                         # (-k: it ends when the first one does, `concurrently -k -s first "vite preview" "playwright test"`)
    started, hits = _started_by(prog, args, cwd), []
    for words in started or ():
        if _runs_on(words, cwd):
            raise RunsOn()
        hits.append(heavy(words, cwd, depth + 1) or (None if trusted or _ends(words, cwd, depth + 1) else False))
    return None if False in hits else _largest(prog, [h for h in hits if h])


def _deno_json(folder):
    """The deno.json or deno.jsonc of a folder. Both may have comments, and a comma behind the last entry."""
    for name in ("deno.json", "deno.jsonc"):
        try:
            # (a text or comment without an end goes on to the end of the file: else every other quote would be tried up to there)
            text = re.sub(r'("(?:\\.|[^"])*"?)|//[^\n]*|/\*.*?(?:\*/|\Z)', lambda m: m.group(1) or " ",
                          read_text(os.path.join(folder, name)), flags=re.S)
        except FileNotFoundError:
            continue
        return json.loads(re.sub(r'("(?:\\.|[^"])*"?)|,(?=\s*[}\]])', lambda m: m.group(1) or "", text))
    return {}


def _deno_task(args, cwd):
    """(name, folder, command, the tasks before it as commands) of `deno task build`, or None. Deno also runs the scripts of a
    package.json. Options of `deno task` itself (another folder, all packages) are left alone."""
    if args[:1] != ["task"] or args[1:2] in ([], ["--eval"]) or args[1][:1] == "-":
        return None
    name = args[1]
    for d in _up(cwd):
        task = (_deno_json(d).get("tasks") or {}).get(name)
        if task:
            task = task if isinstance(task, dict) else {"command": task}
            return name, d, task.get("command") or "", [["deno", "task", t] for t in task.get("dependencies") or []]
        if ((_package_json(d) or {}).get("scripts") or {}).get(name):
            return name, d, "yarn run " + name, []          # (yarn: it passes everything on to the script)
    return None


def _deno(args, cwd, depth):
    """`deno task build`: is the task heavy, or one that it depends on? As with a package script, all of it has to end."""
    found = _deno_task(args, cwd) if cwd is not None and depth <= 3 else None
    if not found:
        return None
    name, d, command, before = found
    try:
        if any(_runs_on(w, d) for w in before):
            raise RunsOn()
        first = [heavy(w, d, depth + 1) for w in before]
        hits, ends = _steps(command, d, depth, args[2:])
        ends = ends and (bool(hits) or all(h or _ends(w, d, depth + 1) for h, w in zip(first, before)))
    except RunsOn:
        if depth:
            raise
        return None
    if not ends and not _trusted(name):
        return None
    return _largest("deno task " + name, [h for h in first if h] + hits, ALL if len(before) > 1 else 1)        # (those before it run at once)


COMPOSER = (("-n", "--no-interaction", "-q", "--quiet", "-v", "-vv", "-vvv", "--ansi", "--no-ansi", "--dev", "--no-dev", "--"), ("--timeout",))
COMPOSER_PHP = Pattern(r"@putenv |(?=\S*(::|\\))[\w\\:]+$")          # (`Composer\\Config::disableProcessTimeout`: no command)


def _composer_script(args, cwd):
    """(name, its commands as one shell line) of `composer test` and `composer run test`, or None. Words behind the name go to each command."""
    args = _skip_options(_behind_run(_skip_options(args, COMPOSER)), COMPOSER)
    try:
        script = (json.loads(read_text(os.path.join(cwd, "composer.json"))).get("scripts") or {}).get(args[0]) if args else None
    except FileNotFoundError:
        return None
    if not script:
        return None
    import shlex
    extra = args[1:]
    if "--" in extra:
        extra.remove("--")
    lines = []
    for c in [script] if isinstance(script, str) else script:
        if COMPOSER_PHP.match(c):
            continue
        given = [] if "@no_additional_args" in c else extra
        c = re.sub(r"\s*@(no_)?additional_args\b", "", c)
        c = re.sub(r"^@(?!php |composer )", "composer run ", c)        # (`@test`: another script)
        lines.append(" ".join([c.lstrip("@")] + [shlex.quote(w) for w in given]))
    return args[0], " && ".join(lines)


def _composer(args, cwd, depth):
    """`composer test`: is something in the script heavy? As with a package script, all of it has to end."""
    found = _composer_script(args, cwd) if cwd is not None and depth <= 3 else None
    if not found:
        return None
    try:
        hits, ends = _steps(found[1], cwd, depth)
    except RunsOn:
        if depth:
            raise
        return None
    return _largest("composer " + found[0], hits) if ends or _trusted(found[0]) else None


RECIPES = ("make", "gmake", "just")
CHECKS = {"check", "ci", "lint", "verify"}      # names of targets that end too, as `make test` does (see _trusted)


def _recipe(prog, args, cwd, depth):
    """(what heavy() says about `make test` or `just build`, does it surely end?), from the lines of the target and of all that it
    depends on. As with a package script, something after the heavy part that may run for ever keeps all of it out."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import recipes                          # (only now: most commands need none of it)
    if not depth:
        recipes.reads = 0
        recipes.files.clear()
    found = recipes.read(prog, args, cwd) if cwd is not None and depth <= 3 else None
    if not found:
        return None, False
    label, names, lines, at_once = found
    if any("loadcap" in (line or "") for _, line in lines):
        return None, False                  # (it takes its places in the queue itself)
    hits, ends = [], True
    for folder, line in lines:
        try:
            more, end = _steps(line, folder, depth) if line is not None else ([], False)
        except RunsOn:
            raise
        except UNREADABLE:
            more, end = [], False
        hits += more
        ends = end if more else ends and end
    ends = ends or bool(names) and all(_trusted(n) or CHECKS & set(re.split(r"[:_.-]+", n)) and not _endless(n) for n in names)
    return _largest(label, hits, ALL if at_once is None else at_once) if ends else None, ends


def _around(scripts, name, cwd, depth):
    """(what is heavy in the script that npm runs before this one, does the one after it end?) As in _steps(): the one before
    has to end, unless it is a server."""
    def steps(script):
        try:
            return _steps(scripts.get(script) or "", cwd, depth)
        except RunsOn:
            raise
        except UNREADABLE:
            return [], False
    return steps("pre" + name)[0], steps("post" + name)[1]


def heavy(argv, cwd, depth=0, trusted=False):
    """(label, cores, GB) when argv is a heavy command, with MAY_BE_SHORT behind it for some, else None. The label never
    quotes the arguments. trusted: it stands in a package script that _trusted() knows."""
    if not depth:
        _steps_left[0] = MOST_STEPS
    if (not depth and _timed(argv)) or _waits_for_somebody(argv):       # (inside a package script it only counts what runs)
        return None
    argv = unwrap(argv)
    if not argv:
        return None
    prog = _program(argv[0])
    args = _spelled(prog, argv[1:])
    if prog in FILES_BEHIND:
        # Keep the boundary for worker counts, and the filenames after it for suite detection.
        mine = args if prog in ("pytest", "py.test", "jest", "playwright") else [a for a in args if a != "--"]
    else:
        mine = args[:args.index("--")] if "--" in args and prog not in PM_EXEC else args
    if never(prog) & set(mine) or any(a.startswith("--watch") and not a.endswith("=false") for a in args):
        return None
    if prog in PM_EXEC:
        return _package_script(argv, cwd, depth)
    if prog == "deno" and args[:1] == ["task"]:
        return _deno(args, cwd, depth)
    if prog == "composer":
        return _composer(args, cwd, depth)
    if prog in RUN_ALL:
        try:
            return _run_all(prog, args, cwd, depth, trusted)
        except RunsOn:
            if depth:
                raise
            return None
    if prog == "vitest" and _vitest_watches(mine, cwd):
        return None
    rule = HEAVY.get(prog)
    hit = rule(prog, mine) or None if rule else None
    if not hit and prog in RECIPES:         # (`make -j8 test` is heavy whatever is in the Makefile)
        try:
            hit = _recipe(prog, args, cwd, depth)[0]
        except RunsOn:
            if depth:
                raise
    return hit
