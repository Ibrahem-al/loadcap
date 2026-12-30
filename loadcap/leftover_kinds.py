"""What `loadcap leftovers` knows by name: the programs that coding agents leave running, the agents themselves, and the
programs around both. Only a command line is looked at here; whether it is left over is decided in leftovers.py."""
import os
import re

from .run_sizes import SHELLS, program, unwrap

DEV, WATCH, BROWSER, TEST, TEST_WATCH, TYPES, MCP = (
    "dev server", "build watcher", "headless browser", "test run", "test watcher", "type checker", "MCP server")

INTERPRETERS = {"node", "python", "Python", "bun", "deno", "ruby", "php", "tsx", "ts-node"}
SERVERS = {"vite", "next-server", "webpack-dev-server", "live-server", "http-server", "browser-sync", "uvicorn", "hypercorn",
           "react-scripts", "start-storybook", "metro", "http.server", "gunicorn"}
# program -> the words of which one must follow
SERVER_COMMANDS = {"next": ("dev", "start"), "nuxt": ("dev",), "nuxi": ("dev",), "astro": ("dev", "preview"), "ng": ("serve",),
                   "remix": ("dev",), "gatsby": ("develop",), "vue-cli-service": ("serve",), "webpack": ("serve",),
                   "storybook": ("dev",), "expo": ("start",), "react-native": ("start",), "wrangler": ("dev",),
                   "hugo": ("server", "serve"), "jekyll": ("serve",), "mkdocs": ("serve",), "flask": ("run",),
                   "rspack": ("dev", "serve"), "rsbuild": ("dev", "preview"), "docusaurus": ("start", "serve"),
                   "rails": ("server", "s"), "manage.py": ("runserver",), "fastapi": ("dev", "run"), "php": ("-S",)}
BUILDERS = {"webpack", "rollup", "esbuild", "tailwindcss", "tsup", "parcel", "sass"}
TESTS = {"vitest", "jest", "mocha", "ava", "karma", "pytest", "cypress"}
CHECKERS = {"tsc", "vue-tsc", "tsgo", "mypy", "pyright"}
BROWSERS = re.compile(r"(?:google[ -]chrome|chrome|chromium|msedge|microsoft edge|firefox)\b|(?:chrome-)?headless[_-]shell$", re.I)
SCRIPT_NAMES = re.compile(r"(?:dev|start|serve|develop)(?:[:._-].*)?$")     # npm run dev, pnpm dev:web, yarn start
RUNNERS = {"npm", "pnpm", "yarn", "bun"}
MCP_WORD = re.compile(r"(?:.*[-_.@/])?mcp(?:[-_.@].*)?$", re.I)
# programs that are there only to run others (besides those run_sizes.unwrap knows, and shells with -c)
STARTERS = {"npm-cli", "npx-cli", "npm", "npx", "pnpm", "yarn", "corepack", "uvx", "make", "gmake", "just", "concurrently",
            "nodemon", "turbo", "nx", "lerna", "cross-env", "dotenv", "npm-run-all", "run-p", "run-s"}

# programs that lose nothing when they are ended
HARMLESS = {"sleep", "tail", "head", "tee", "cat", "grep", "sed", "awk", "caffeinate"}

AGENTS = {"claude": "claude", "claude-code": "claude", "codex": "codex", "gemini": "gemini", "gemini-cli": "gemini",
          "opencode": "opencode", "cursor-agent": "cursor", "agy": "antigravity", "antigravity": "antigravity",
          "aider": "aider", "goose": "goose", "amp": "amp", "copilot": "copilot", "droid": "droid", "qwen": "qwen"}
# Cursor's own command is called `agent`, as other programs are too: it is known by the file that it runs
CURSOR_CLI = re.compile(r"[/\\]cursor-agent[/\\]versions[/\\].*index\.js$")
AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI", "opencode": "OpenCode", "cursor": "Cursor",
               "antigravity": "Antigravity"}
# What an agent puts into the environment of the commands it runs. (Not CURSOR_TRACE_ID and the like: an editor's own
# terminals have those too.) CLAUDE_PID is the one that names the agent's process.
MARKERS = {"CLAUDECODE": "claude", "CLAUDE_PID": "claude", "CODEX_THREAD_ID": "codex", "CODEX_CI": "codex",
           "GEMINI_CLI": "gemini", "OPENCODE": "opencode", "CURSOR_AGENT": "cursor", "ANTIGRAVITY_AGENT": "antigravity"}
MULTIPLEXERS = {"tmux", "screen", "zellij", "dtach", "abduco", "tmate", "byobu"}


def words(argv):
    """argv as a list of words. A program that renames itself (`npm run dev`, `next-server (v16)`) has them all in one."""
    argv = [a for a in argv or [] if a]
    if len(argv) == 1 and " " in argv[0] and not argv[0].startswith("/"):
        argv = argv[0].split()
    return argv


def has_option(argv, *starts):
    """(Chrome on Linux can have all its options in one word.)"""
    return any((" " + a).find(" " + s) >= 0 for a in argv or [] for s in starts)


def script(argv):
    """(the name of the program that really runs, the words after it): `node …/node_modules/.bin/vite --port 3000` is
    vite, `python -m http.server` is http.server. A package's own file (vite/bin/vite.js) is known by its file name."""
    argv = unwrap(list(argv))
    if argv and program(argv[0]) == "uvx":
        argv = argv[1:]
        while argv and argv[0].startswith("-"):
            argv = argv[2 if argv[0] in ("--from", "--with", "-p", "--python") else 1:]
    if not argv:
        return "", []
    name, rest = argv[0] if argv[0].startswith("@") else program(argv[0]), argv[1:]
    if name in INTERPRETERS:
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if rest[i] == "-m" and i + 1 < len(rest):
                return rest[i + 1], rest[i + 2:]
            if rest[i] in ("-e", "-c", "-p", "--eval", "-S"):
                return name, rest[i:]
            i += 2 if rest[i] in ("-r", "--require", "--import", "--loader", "-X", "-W") else 1
        if i < len(rest) and rest[i] != "run":
            path, rest = rest[i], rest[i + 1:]
            name = re.sub(r"\.(?:[cm]?js|ts|py|rb)$", "", os.path.basename(path)) if "manage.py" not in path else "manage.py"
            package = re.search(r".*/node_modules/((?:@[^/]+/)?[^/]+)/", path)
            if package and name in ("cli", "index", "main", "server", "bin", "dev"):
                name = package.group(1)
    return re.sub(r"(?<=.)@[\w.^~-]+$", "", name), rest       # (vite@latest)


def kind(argv, exe=""):
    """Which kind of program that agents leave behind this is, or None."""
    argv = words(argv)
    if not argv:
        return None
    # (a browser's name can hold a space, so its path is one word only when argv is whole)
    if BROWSERS.match(os.path.basename(exe or argv[0])) or BROWSERS.match(os.path.basename(argv[0])):
        automated = has_option(argv, "--headless", "-headless", "--remote-debugging-p", "--enable-automation")
        return BROWSER if automated or "headless" in os.path.basename(exe or argv[0]).lower() else None
    if "(vitest" in argv[1:2] or any("/jest-worker/" in a for a in argv[1:2]):        # what a test runner's workers call themselves
        return TEST
    if runs_dev_script(argv):
        return DEV
    name, rest = script(argv)
    low, watch = name.lower(), any(a in ("--watch", "-w", "--watchAll", "watch") for a in rest)
    if low.startswith(("agent-browser", "chromedriver", "geckodriver")):
        return BROWSER
    if _is_mcp(name, rest):
        return MCP
    if low in SERVERS:
        return None if "build" in rest[:1] else DEV
    if low in SERVER_COMMANDS and any(w in SERVER_COMMANDS[low] for w in rest):
        return DEV
    if low in TESTS or (low in ("playwright", "@playwright/test") and rest[:1] == ["test"]):
        return TEST_WATCH if watch else TEST
    if low in CHECKERS:
        return TYPES
    if low in BUILDERS and any(a.startswith(("--watch", "--serve")) or a == "-w" for a in rest):
        return WATCH
    return None


def runs_dev_script(argv):
    """`npm run dev`, `yarn start`: only the script's name says what it is, and it can be anything."""
    argv = words(argv)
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


def is_wrapper(argv):
    """A program that is there only to run another one: a shell with -c, `npm run`, `npx`, `timeout`, ..."""
    argv = words(argv)
    if not argv:
        return False
    name = program(argv[0])
    if name.lstrip("-") in SHELLS:
        return len(argv) > 1 and bool(re.match(r"-[a-z]*c$", argv[1]))
    return name in STARTERS or script(argv)[0] in STARTERS or (name not in INTERPRETERS and unwrap(list(argv)) != argv)


def shell_script(argv):
    """The file a shell runs (`bash scripts/dev.sh`), or None."""
    argv = words(argv)
    if len(argv) > 1 and program(argv[0]).lstrip("-") in SHELLS:
        return next((a for a in argv[1:] if not a.startswith("-")), None) if not is_wrapper(argv) else None
    return None


def agent(argv, exe=""):
    """Which agent this process is ("claude", "codex", ...), or None."""
    argv = words(argv)
    if any(CURSOR_CLI.search(a) for a in argv[1:6]):
        return "cursor"
    name, _ = script(argv)
    package = name.rsplit("/", 1)[-1]
    for n in (package, program(argv[0]) if argv else "", os.path.basename(exe or "")):
        if n.lower() in AGENTS:
            return AGENTS[n.lower()]
    return None


def is_cursor_app(argv, exe=""):
    """The editor, which has an agent in it. Not in agent(): what runs in its terminals can also be the user's own."""
    return any(os.path.basename(p or "").lower() == "cursor" for p in (exe, (argv or [""])[0]))


def is_loadcap(argv):
    return script(words(argv))[0].split(".")[0] == "loadcap" or any(a.endswith("/loadcap/__main__.py") for a in (argv or [])[:4])


def is_multiplexer(argv, exe=""):
    argv = words(argv)
    names = [program(argv[0]).lstrip("-").rstrip(":").lower()] if argv else []
    return any(n in MULTIPLEXERS for n in names + [os.path.basename(exe or "").lower()])
