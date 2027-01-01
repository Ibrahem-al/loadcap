"""What `loadcap leftovers` knows by name: the programs that coding agents leave running, the agents themselves, and the
programs around both. Only a command line is looked at here; whether it is left over is decided in leftovers.py."""
import os
import re

from .run_sizes import SHELLS, program, unwrap
from .system import WINDOWS

DEV, WATCH, BROWSER, TEST, TEST_WATCH, TYPES, MCP, HELPER, LANGUAGE = (
    "dev server", "build watcher", "headless browser", "test run", "test watcher", "type checker", "MCP server", "build helper",
    "language server")
# These work for one client only, through the pipe that it holds: when that is closed, nobody can use them any more
PIPED = {MCP, HELPER, LANGUAGE}

INTERPRETERS = {"node", "python", "Python", "bun", "deno", "ruby", "php", "tsx", "ts-node"}
SERVERS = {"vite", "next-server", "webpack-dev-server", "live-server", "http-server", "browser-sync", "uvicorn", "hypercorn",
           "react-scripts", "start-storybook", "metro", "http.server", "puma", "rackup", "parcel", "gunicorn", "sphinx-autobuild"}
# program -> the words of which one must follow
SERVER_COMMANDS = {"next": ("dev", "start"), "nuxt": ("dev",), "nuxi": ("dev",), "astro": ("dev", "preview"), "ng": ("serve",),
                   "remix": ("dev",), "react-router": ("dev",), "vercel": ("dev",), "netlify": ("dev",),
                   "trunk": ("serve",), "zola": ("serve",), "quarto": ("preview",), "artisan": ("serve",),
                   "gatsby": ("develop",), "vue-cli-service": ("serve",), "webpack": ("serve", "server", "s"),
                   "rspack": ("serve", "server", "s", "dev"), "rsbuild": ("dev", "preview"), "vp": ("dev", "preview"),
                   "storybook": ("dev",), "expo": ("start",), "react-native": ("start",), "wrangler": ("dev",),
                   "hugo": ("server", "serve"), "jekyll": ("serve", "server", "s"), "mkdocs": ("serve",), "flask": ("run",),
                   "docusaurus": ("start", "serve"), "vitepress": ("dev", "serve", "preview"),
                   "rails": ("server", "s"), "manage.py": ("runserver",), "fastapi": ("dev", "run"), "php": ("-S",)}
SERVER_FLAGS = {"--ansi", "--debug", "--help", "--no-ansi", "--no-interaction", "--quiet", "--verbose", "--version",
                "-h", "-n", "-q", "-v", "-V", "-vv", "-vvv"}
SERVER_EXIT_FLAGS = {"--help", "--version", "-h", "-V"}
SERVER_VALUE_OPTIONS = {"artisan": {"--env"}, "react-router": {"--config", "--mode"}, "trunk": {"--config"},
                        "vercel": {"--cwd", "--scope"}}
BUILDERS = {"webpack", "rollup", "esbuild", "tailwindcss", "tsup", "parcel", "sass", "rspack", "rsbuild", "tsdown", "rolldown", "vite", "jekyll"}
TESTS = {"vitest", "jest", "mocha", "ava", "karma", "pytest", "cypress", "rspec"}
CHECKERS = {"tsc", "vue-tsc", "tsgo", "mypy", "pyright"}
BROWSERS = re.compile(r"(?:google[ -]chrome|chrome|chromium|msedge|microsoft edge|firefox)\b|(?:chrome-)?headless[_-]shell$", re.I)
SCRIPT_NAMES = re.compile(r"(?:dev|start|serve|develop)(?:[:._-].*)?$")     # npm run dev, pnpm dev:web, yarn start
RUNNERS = {"npm", "pnpm", "yarn", "bun"}
LANGUAGE_SERVER = re.compile(r".*(?:language-?server|langserver|-lsp|-ls)$", re.I)      # (only with --stdio)
MCP_WORD = re.compile(r"(?:.*[-_.@/])?mcp(?:[-_.@].*)?$", re.I)
# programs that are there only to run others (besides those run_sizes.unwrap knows, and shells with -c)
STARTERS = {"npm-cli", "npx-cli", "npm", "npx", "pnpm", "yarn", "corepack", "uvx", "make", "gmake", "just", "concurrently",
            "nodemon", "turbo", "nx", "lerna", "cross-env", "dotenv", "npm-run-all", "run-p", "run-s"}

# programs that lose nothing when they are ended
HARMLESS = {"sleep", "tail", "head", "tee", "cat", "grep", "sed", "awk", "caffeinate"}

# programs that start their command again when it has ended or a file has changed
RESTARTERS = {"nodemon", "pm2", "forever", "supervisord", "circusd", "watchexec", "entr", "cargo-watch", "onchange", "chokidar", "watch",
              "runsv", "s6-supervise"}
LOOP = re.compile(r"""(?:^|[\s;&|({'"])(?:while|until)\s.*?[\s;]do\s(.*?)[\s;]done\b""", re.S)
# ...and what a loop that only waits for something has between `do` and `done`
WAITING = {"", "sleep", "echo", "printf", "true", ":", "date", "break", "exit", "if", "[", "[[", "then", "fi", "curl", "grep", "tail", "kill"}

EXTENSION = re.compile(r"\.(?:exe|com|bat|cmd)$", re.I)          # of a program on Windows
# A file that only starts a program of its own name: npm.cmd, node_modules\.bin\vite.cmd, and those of `npm install --global`. Beside each
# is one without .cmd, a script for Git Bash.
SHIM = re.compile(r"(?:/\.bin|/npm)/[^/]+$")

AGENTS = {"claude": "claude", "claude-code": "claude", "claude-agent-sdk": "claude", "codex": "codex", "codex-acp": "codex",
          "gemini": "gemini", "gemini-cli": "gemini",
          "opencode": "opencode", "cursor-agent": "cursor", "agy": "antigravity", "antigravity": "antigravity",
          "aider": "aider", "goose": "goose", "amp": "amp", "copilot": "copilot", "droid": "droid", "qwen": "qwen",
          "crush": "crush", "pi": "pi", "pi-coding-agent": "pi", "kiro-cli": "kiro", "junie": "junie", "grok": "grok"}
# Cursor's own command is called `agent`, as other programs are too: it is known by the file that it runs
CURSOR_CLI = re.compile(r"[/\\]cursor-agent[/\\]versions[/\\].*index\.js$")
AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI", "opencode": "OpenCode", "cursor": "Cursor",
               "antigravity": "Antigravity", "droid": "Droid", "crush": "Crush", "pi": "Pi", "kiro": "Kiro", "junie": "Junie",
               "grok": "Grok Build"}
# What an agent puts into the environment of the commands it runs. (Not CURSOR_TRACE_ID and the like: an editor's own
# terminals have those too.) CLAUDE_PID is the one that names the agent's process.
MARKERS = {"CLAUDECODE": "claude", "CLAUDE_PID": "claude", "CODEX_THREAD_ID": "codex", "CODEX_CI": "codex",
           "GEMINI_CLI": "gemini", "OPENCODE": "opencode", "CURSOR_AGENT": "cursor", "ANTIGRAVITY_AGENT": "antigravity",
           "CRUSH": "crush", "PI_SESSION_ID": "pi"}
MULTIPLEXERS = {"tmux", "screen", "zellij", "dtach", "abduco", "tmate", "byobu"}


def words(argv):
    """argv as a list of words. A program that renames itself (`npm run dev`, `next-server (v16)`) has them all in one."""
    argv = [a for a in argv or [] if a]
    if len(argv) == 1 and " " in argv[0] and not argv[0].startswith("/") and not WINDOWS:
        argv = argv[0].split()
    return argv


def _slashes(argv):
    """Windows: the same words with / in their paths, and the program's name as elsewhere: `C:\\x\\Node.EXE` is C:/x/node. And the file that
    npm's node_modules\\.bin\\vite.cmd starts is called node_modules\\.bin\\..\\vite\\bin\\vite.js."""
    if not (WINDOWS and argv):
        return argv
    argv = [re.sub(r"/\.bin/+\.\./", "/", a.replace("\\", "/")) for a in argv]
    folder, slash, name = argv[0].rpartition("/")
    return [folder + slash + EXTENSION.sub("", name).lower()] + argv[1:]


def _read(argv):
    return _slashes(words(argv))


def _file_name(path):
    return EXTENSION.sub("", re.split(r"[\\/]", path)[-1]) if WINDOWS else os.path.basename(path)


def as_typed(argv):
    """argv for the screen. npm's commands on Windows: `node "C:\\Program Files\\nodejs\\node_modules\\npm\\bin\\npm-cli.js" run dev` is npm run dev."""
    argv = words(argv)
    npm = re.search(r"/npm/bin/(np[mx])-cli\.js$", _slashes(argv)[1]) if WINDOWS and len(argv) > 1 else None
    return [npm.group(1)] + argv[2:] if npm else argv


def has_option(argv, *starts):
    """(Chrome on Linux can have all its options in one word.)"""
    return any((" " + a).find(" " + s) >= 0 for a in argv or [] for s in starts)


def script(argv):
    """(the name of the program that really runs, the words after it): `node …/node_modules/.bin/vite --port 3000` is
    vite, `python -m http.server` is http.server. A package's own file (vite/bin/vite.js) is known by its file name."""
    argv = unwrap(_slashes(list(argv)))
    if not argv:
        return "", []
    name, rest = argv[0] if argv[0].startswith("@") else program(argv[0]), argv[1:]
    if name in INTERPRETERS:
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if name == "php" and rest[i] == "-c" and i + 1 < len(rest):
                i += 2
                continue
            if rest[i] == "-m" and i + 1 < len(rest):
                return rest[i + 1], rest[i + 2:]
            if rest[i] in ("-e", "-c", "-p", "--eval", "-S"):
                return name, rest[i:]
            i += 2 if rest[i] in ("-r", "--require", "--import", "--loader", "-X", "-W") else 1
        if i < len(rest) and rest[i] != "run":
            path, rest = rest[i], rest[i + 1:]
            name = re.sub(r"\.(?:[cm]?js|ts|py|rb|exe)$", "", os.path.basename(path)) if "manage.py" not in path else "manage.py"
            package = re.search(r".*/node_modules/((?:@[^/]+/)?[^/]+)/", path)
            if package and name in ("cli", "index", "main", "server", "bin", "dev", "run"):
                name = package.group(1)
    return re.sub(r"(?<=.)@[\w.^~-]+$", "", name), rest       # (vite@latest)


def kind(argv, exe=""):
    """Which kind of program that agents leave behind this is, or None."""
    argv = _read(argv)
    if not argv:
        return None
    # (a browser's name can hold a space, so its path is one word only when argv is whole)
    if any(BROWSERS.match(n) and not MCP_WORD.match(n) for n in (_file_name(exe or argv[0]), _file_name(argv[0]))):
        automated = has_option(argv, "--headless", "-headless", "--remote-debugging-p", "--enable-automation")
        return BROWSER if automated or "headless" in _file_name(exe or argv[0]).lower() else None
    if "(vitest" in argv[1:2] or any("/jest-worker/" in a for a in argv[1:2]):        # what a test runner's workers call themselves
        return TEST
    if runs_dev_script(argv):
        return DEV
    name, rest = script(argv)
    low, watch = name.lower(), any(a in ("--watch", "-w", "--watchAll", "watch") for a in rest)
    if low in BUILDERS and (watch or any(a.startswith(("--watch", "--serve")) or a in ("-cw", "-wc") for a in rest)):
        return WATCH
    if low.startswith(("agent-browser", "chromedriver", "geckodriver")):
        return BROWSER
    if _is_mcp(name, rest):
        return MCP
    if (low == "esbuild" and has_option(rest, "--service=")) or (
            "--embedded" in rest and (low == "sass" or os.path.basename(rest[0]) == "sass.snapshot")):
        return HELPER               # (Vite and others start these and talk to them)
    if LANGUAGE_SERVER.match(low) and "--stdio" in rest:
        return LANGUAGE
    if low in SERVERS:
        return None if rest[:1] in (["build"], ["help"], ["--version"]) or any(
            word in SERVER_EXIT_FLAGS for word in rest) else DEV
    if low == "php" and rest[:1] == ["-S"]:
        return DEV
    if low in SERVER_COMMANDS and server_subcommand(rest, low) in SERVER_COMMANDS[low]:
        return DEV
    if low in TESTS or (low in ("playwright", "@playwright/test") and rest[:1] == ["test"]):
        return TEST_WATCH if watch else TEST
    if low in CHECKERS:
        return TYPES
    return None


def server_subcommand(rest, program):
    """Return the first positional word, without mistaking an option's value for the command."""
    if any(word in SERVER_EXIT_FLAGS for word in rest):
        return None
    valued_options = SERVER_VALUE_OPTIONS.get(program, set())
    index = 0
    while index < len(rest):
        word = rest[index]
        if not word.startswith("-"):
            return word
        option, equals, _ = word.partition("=")
        if word in SERVER_FLAGS:
            index += 1
        elif option in valued_options and (equals or index + 1 < len(rest)):
            index += 1 if equals else 2
        else:
            return None
    return None


def runs_dev_script(argv):
    """`npm run dev`, `yarn start`: only the script's name says what it is, and it can be anything."""
    argv = _read(argv)
    if WINDOWS and argv and program(argv[0]) == "node":         # (npm calls itself `npm run dev` elsewhere, not there)
        name, rest = script(argv)
        argv = [re.sub("-cli$", "", name)] + rest
    if program(argv[0]) == "yarn":
        top_level = next((i for i, word in enumerate(argv[:-1])
                          if word == "run" and argv[i + 1] in ("-T", "-B", "--top-level")), None)
        if top_level is not None:
            script_words = argv[top_level + 2:]
            return bool(script_words and SCRIPT_NAMES.match(script_words[0]))
    argv = unwrap(argv)
    if len(argv) < 2 or program(argv[0]) not in RUNNERS:
        return False
    rest = argv[2:] if argv[1] in ("run", "run-script") else argv[1:]
    return bool(rest and SCRIPT_NAMES.match(rest[0]))


def _is_mcp(name, rest):
    """`playwright-mcp`, `@modelcontextprotocol/server-github`, `dart mcp-server`, `tool mcp`: the program's name or its
    first word. Not a folder's name, and not `claude mcp list`."""
    if "modelcontextprotocol" in name or MCP_WORD.match(name):
        return True
    return bool(rest) and rest[0] in ("mcp", "mcp-server", "mcp-serve") and not any(w in ("list", "add", "get") for w in rest[1:2])


def _is_shell(argv):
    return program(argv[0]).lstrip("-") in SHELLS           # (a login shell is `-zsh`)


def _only_starts(path):
    return path.rsplit("/", 1)[-1].lower() in STARTERS or bool(SHIM.search(path))


def _told(argv):
    """What a shell of Windows was told to run: ("line", "") or ("file", its path). None: it is another program, or waits for input."""
    name, rest = program(argv[0]).lower() if WINDOWS and argv else "", argv[1:]
    if name == "cmd":
        at = next((i for i, a in enumerate(rest) if a[:2].lower() == "/c"), None)
        if at is None:
            return None
        batch = re.match(r"""["\s]*([^"&|<>]*?)\.(?:bat|cmd)\b""", " ".join([rest[at][2:]] + rest[at + 1:]), re.I)
        if batch and not _only_starts(batch.group(1)):
            return "file", batch.group(1).strip() + batch.group(0)[batch.end(1) - batch.start():]
        return "line", ""
    if name in SHELLS and rest and _only_starts(rest[0]):           # (Git Bash: `bash /c/Program Files/nodejs/npm run dev`)
        return "line", ""
    if name not in ("powershell", "pwsh"):
        return None
    while rest:
        option = rest[0].lstrip("-/").lower()
        if rest[0][:1] not in "-/":
            return ("file", rest[0]) if rest[0].lower().endswith(".ps1") else ("line", "")
        if option and ("command".startswith(option) or "encodedcommand".startswith(option) or option == "ec"):
            return "line", ""
        if option and "file".startswith(option):
            return ("file", rest[1]) if rest[1:] else None
        rest = rest[1 if option.startswith(("no", "sta", "mta", "login", "interactive")) else 2:]
    return None


def is_prompt(argv):
    """A shell that waits for what somebody types."""
    argv = _read(argv)
    shell = bool(argv) and (_is_shell(argv) or WINDOWS and program(argv[0]) in ("cmd", "powershell", "pwsh"))
    return shell and not is_wrapper(argv) and not shell_script(argv)


def is_wrapper(argv):
    """A program that is there only to run another one: a shell with -c, `npm run`, `npx`, `timeout`, ..."""
    argv = _read(argv)
    if not argv:
        return False
    name, told = program(argv[0]), _told(argv)
    if told:
        return told[0] == "line"
    if _is_shell(argv):
        return len(argv) > 1 and bool(re.match(r"-[a-z]*c$", argv[1]))
    if WINDOWS and name == "py":
        return True
    return name in STARTERS or script(argv)[0] in STARTERS or (name not in INTERPRETERS and unwrap(list(argv)) != argv)


def restarts(argv, run=None):
    """Does this program start its command again and again: nodemon, pm2, or a shell with a `while` loop?
    run: the argvs of a run and of what is between it and this program. Then only a loop that starts one of them counts: an
    agent's shell line often has a test run and, elsewhere in it, a loop that waits for something."""
    argv = _read(argv)
    if not argv:
        return False
    if _is_shell(argv):
        bodies = LOOP.findall(argv[2]) if is_wrapper(argv) and len(argv) > 2 else []
        bodies = [b for b in bodies if any((c.split() or [""])[0] not in WAITING for c in re.split(r"[;&|\n]+", b))]
        return any(_starts(b, run) for b in bodies)
    return bool({script(argv)[0].lower(), program(argv[0]).lower()} & RESTARTERS)


def _starts(body, run):
    if run is None or "$" in body:          # (`$CMD`: it can't be told, so it may)
        return True
    names = {n for argv in run for a in [_read(argv)] if a for n in (program(a[0]), script(a)[0], os.path.basename(shell_script(a) or ""))}
    return any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(n), body) for n in names if n)


def shell_script(argv):
    """The file a shell runs (`bash scripts/dev.sh`), or None."""
    argv = _read(argv)
    told = _told(argv)
    if told:
        return told[1] if told[0] == "file" else None
    if len(argv) > 1 and _is_shell(argv) and not is_wrapper(argv):
        return next((a for a in argv[1:] if not a.startswith("-")), None)
    return None


def agent(argv, exe=""):
    """Which agent this process is ("claude", "codex", ...), or None."""
    argv = _read(argv)
    if any(CURSOR_CLI.search(a) for a in argv[1:6]):
        return "cursor"
    name, _ = script(argv)
    package = name.rsplit("/", 1)[-1]
    for n in (package, program(argv[0]) if argv else "", _file_name(exe or "")):
        if n.lower() in AGENTS and not any(os.path.basename(a) == n + ".py" for a in argv[1:]):      # (`python pi.py` is no agent)
            return AGENTS[n.lower()]
    return None


def is_cursor_app(argv, exe=""):
    """The editor, which has an agent in it. Not in agent(): what runs in its terminals can also be the user's own."""
    return any(_file_name(p or "").lower() == "cursor" for p in (exe, (argv or [""])[0]))


def is_loadcap(argv):
    return script(_read(argv))[0].split(".")[0] == "loadcap" or any(a.endswith("/loadcap/__main__.py") for a in _read(argv)[:4])


def is_multiplexer(argv, exe=""):
    argv = _read(argv)
    names = [program(argv[0]).lstrip("-").rstrip(":").lower()] if argv else []
    return any(n in MULTIPLEXERS for n in names + [_file_name(exe or "").lower()])
