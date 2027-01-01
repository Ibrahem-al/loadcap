"""PreToolUse hook for Codex CLI and Claude Code: heavy shell commands go through `loadcap run`.

    python3 -S -E pre_tool_use.py codex|claude      # the agent's hook JSON on stdin, its answer on stdout

The agent runs this before every shell command, so it uses the standard library only and imports little.

What it does: when a command is on the list of heavy ones (heavy_programs.py: HEAVY, documented in
docs/agent-integration.md) it puts `loadcap run -- ` in front of that command, or `loadcap run -q -- ` where its output goes
into a pipe or file. Never more, so that a permission rule can name the new line exactly: `loadcap run` finds sizes and label
itself, with the same list (project_file.heavy).
The rest of the text is never re-quoted or moved: `cd web && next build 2>&1 | tail` becomes
`cd web && loadcap run -q -- next build 2>&1 | tail`.

What it leaves alone: every command it does not recognise, anything it cannot parse with certainty
(heredocs, subshells, loops, background jobs, ...), commands the user has permission rules for, and
everything when loadcap is not installed or its coordinator does not answer. It fails open: any error
means no output and exit status 0, and the agent runs the command as it was.

A project's .loadcap.json can list more commands to queue, and some to leave alone: see listed().

What it says, it says to the person and not to the model (systemMessage), and seldom: as a plugin that loadcap is not
installed (once per session, see hint()), that it wasn't running (the same, see not_running()), and that one of the user's
rules or the app keeps a command out of the queue (once per project, see kept_out() and LEFT_ALONE). Each time, but only while the queue is busy: what
the command waits for (see waits_for()), and with the first of these lines, once, where to see it earlier (see earlier()). LOADCAP_HOOK=quiet: nothing.
"""
import sys


def _bytecode_of_apple():
    """Apple's Python has its standard library without bytecode, and keeps that in the user's cache folder, except when it
    is started with -E: then it compiled json, re and all they need again for every command, half of this hook's time."""
    if sys.platform != "darwin" or "/Python3.framework/" not in sys.base_prefix + "/" or sys.pycache_prefix or not sys.dont_write_bytecode:
        return
    import posix                            # (built in; os would have to be compiled first)
    home = posix.environ.get(b"HOME", b"").decode("utf-8", "surrogateescape")
    if home.startswith("/"):
        sys.pycache_prefix = home + "/Library/Caches/com.apple.python"      # (where Apple's Python has it itself)
        sys.dont_write_bytecode = False


_bytecode_of_apple()

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))      # (other programs load this file from elsewhere)
from heavy_commands import _composer_script, _package_scripts, _timed, _waits_for_somebody, heavy, unwrap  # noqa: E402
from heavy_programs import ALL, HEAVY, MAY_BE_SHORT, _endless, _half, never  # noqa: E402
from permission_rules import RULES, _project_dirs, _repository, allows_only, behind_loadcap, may_mean, misses, rules_for, session_in, with_home  # noqa: E402
from shell_line import ASSIGN, UNREADABLE, Unsure, parse  # noqa: E402
import permission_rules  # noqa: E402
import started_by  # noqa: E402
# (only for those that use this file as a module)
from heavy_programs import _program  # noqa: E402,F401
from permission_rules import Rule, _claude_rules, _rule_dirs, _same_prefix, _session, changed, fits, has_rule, pattern_rule, windows_names  # noqa: E402,F401
from shell_line import without_variables  # noqa: E402,F401
WINDOWS = os.name == "nt"
if WINDOWS:
    import git_bash  # noqa: E402
sys.path.pop(0)

# After one of these the PATH may differ from the one this hook sees.
CHANGES_PATH = {"source", ".", "export", "eval", "conda", "mamba", "micromamba", "nvm", "workon", "module"}
# Variables that would change loadcap itself (a Python program), not only the command behind it.
OURS_TOO = ("PYTHON", "LOADCAP_", "LD_", "DYLD_")
QUEUED = re.compile(r"(^|[\s/])loadcap(\.exe)?\s+run(\s|$)")        # `loadcap run`, also behind `time` or in `bash -c "..."`
IN_HOME = re.compile(r"(~|\$HOME|\$\{HOME\})(/[A-Za-z0-9_.@+-]+)+/?$")


class NotInstalled(Unsure):
    """There is something to queue, but no loadcap command."""


class NotRunning(Unsure):
    """There is something to queue, but no coordinator. why: a key of NOT_RUNNING."""


# ------------------------------------------------------------------------------- the project's .loadcap.json
# Of the commands that a project lists, only these are queued besides the heavy ones, its own scripts and its package
# scripts. The file is part of a repository that may be hostile, and behind `loadcap run` neither the agent's own checks
# (of `rm -rf`, say) nor rules given as options (--disallowedTools) see a command: so never `rm`, `git`, `curl`, `cd`.
LISTED_TOO = (set(HEAVY) - {"docker", "podman", "docker-compose"}) | {
    "jest", "vitest", "mocha", "ava", "karma", "rspec", "phpunit", "ctest", "tox", "nox", "tsc", "eslint", "mypy", "pyright",
    "esbuild", "ant", "just", "task", "go-task", "mise", "pre-commit", "lefthook", "rubocop", "jekyll", "mkdocs", "sphinx-build", "dbt",
    "rebar3", "cabal", "stack", "nimble", "crystal", "shards"}
STARTS_ANY = {"exec", "cmd", "eval"}           # `stack exec rm`, `mix cmd rm`: again any program
STAYS = re.compile(r"--(watch|file-watch|no-halt|fuzz|webui|listen-on-stdin)")


def listed(argv, cwd):
    """(entry, label if the hook may queue it) for a command in .loadcap.json. entry: "never", its sizes, or None: it is
    not listed, the file can't be used, or the user hasn't agreed to its "never" (`loadcap run` says so)."""
    if cwd is None or not any(os.path.lexists(os.path.join(d, ".loadcap.json")) for d in _project_dirs(cwd)):
        return None, None                   # (the usual case costs no import)
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    sys.dont_write_bytecode = True          # (a plugin's folder stays as it was installed)
    import project_commands as project
    path = project.find(cwd)
    try:
        file = project.read(path) if path else None
    except project.Ignored:
        return None, None
    if file is None or file.problems:
        return None, None
    folder, cwd = os.path.dirname(path), os.path.realpath(cwd)
    name = project.match(file.commands, argv, folder, cwd, unwrap)
    if name is None or (file.commands[name] == project.NEVER and not project.agreed(file)):
        return None, None
    forms = project.spellings(unwrap(argv), folder, cwd)
    words = forms[-1] if forms[-1][0] == "npm run" else forms[0]        # (the last one is without `--filter web`)
    ours, label = words[0][:2] == "./" or words[0] in LISTED_TOO, os.path.basename(words[0])
    if words[0] == "npm run":               # (`pnpm publish` looks like a script)
        ours, label = words[1] in _package_scripts(cwd)[1], " ".join(words[:2])
    elif label == "composer":
        ours, label = bool(_composer_script(words[1:], cwd)), " ".join(words[:2])
    elif label in LISTED_TOO and words[0][:2] != "./":
        # `"mix": "heavy"` is for `mix phx.server` too, which only the hook can know: words that the entry doesn't have. (With a
        # slot it is meant to be held for as long as the command runs. `lefthook run` runs what it is told to. Of dbt only `docs serve` stays;
        # `--target dev` is where it builds.)
        more = [a for a in unwrap(argv)[1:] if a not in name.split() and not re.search(r"^-|/|\.\w{1,4}$", a)]
        runs = {"run"} if label in ("mise", "pre-commit", "lefthook") else set(more) - {"serve"} if label == "dbt" else set()
        ours = not STARTS_ANY & set(unwrap(argv)) and (label != "mise" or words[1:2] in (["run"], ["r"])) and (
            "slot" in file.commands[name] or not any(_endless(a.replace(".", "-")) for a in more if a not in runs))
    if not ours or _timed(argv) or never(os.path.basename(unwrap(argv)[0])) & set(argv) or any(STAYS.match(a) for a in argv):
        label = None
    return file.commands[name], label


def to_queue(argv, cwd, entry, label):
    """What heavy() says about a command, with what the project says about it. entry, label: from listed()."""
    sizes = entry if isinstance(entry, dict) else {}        # ("never": `loadcap project` asks about such a command too)
    ours = isinstance(entry, dict) and label
    try:
        hit = heavy(argv, cwd)
    except UNREADABLE:
        if not ours:
            raise
        hit = None                          # (a package script that this small parser can't read, but the project lists it)
    if not hit and ours:
        hit = (label, 2, 2)
    if not hit:
        return None
    more = () if {"slot", "disk", "max_cpu", "max_ram"} & set(sizes) else hit[3:]       # (they hold for a short run too)
    return (hit[0], sizes.get("cpu", hit[1]), sizes.get("ram", hit[2])) + more


def wants_the_queue(agent, cwd, *spellings):
    """Does a permission rule of the user name this command behind `loadcap run`? Then it has to stay there, whatever the
    project says: a deny rule would no longer match."""
    names = {os.path.basename(s[0]) for s in spellings if s}
    for rule in RULES[agent](cwd or "/", True):
        rest = " ".join(behind_loadcap(rule) or ())
        if any(re.search(r"(?<![\w.-])%s(?![\w.-])" % re.escape(n), rest) for n in names):
            return True
    return False


# ----------------------------------------------------------------------------------------- loadcap itself
def find_loadcap():
    """The absolute path of the loadcap command, or None. The agent's shell may have another PATH than this
    hook, so the rewritten command uses the full path."""
    dirs = os.environ.get("PATH", "").split(os.pathsep) + _installed_in()
    if os.name == "nt":
        return _which("loadcap.exe", [os.path.normpath(d.strip('"')) for d in dirs if d])
    return _which("loadcap", dirs)


def _installed_in():
    """Where installers put the loadcap command, whatever PATH says."""
    ours, mine = os.path.dirname(sys.executable or ""), os.path.expanduser("~/.local/bin")
    if os.name == "nt":                     # (/usr/local/bin would be a folder on C: that every user of the computer can make)
        return [ours, os.path.join(ours, "Scripts"), mine]
    return [ours, mine, "/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]          # (the last: MacPorts)


def _starts_with():
    """(program, environment) to start the coordinator with, or (None, None). The command that the agent runs may be in a sandbox;
    this hook and what it starts are not. PATH often has a folder that the sandbox can write to (.venv/bin of the project), and
    PYTHONPATH too, so neither goes in here. The rest of the environment is what a coordinator needs (as in loadcap/run_ci.py):
    it goes on when the agent has ended, and the agent's keys are none of its business."""
    exe = _which("loadcap.exe" if os.name == "nt" else "loadcap", _installed_in())
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP or k.startswith(("LOADCAP_", "LC_", "XDG_"))}
    root = os.environ.get("SYSTEMROOT") or "C:\\Windows"
    env["PATH"] = os.pathsep.join(_installed_in()[1:] + (
        [os.path.join(root, "System32"), root] if os.name == "nt" else ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
    return (exe, env) if exe else (None, None)


def _which(name, dirs=None):
    for d in dirs if dirs is not None else os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if os.path.isabs(d) and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def coordinator_settings(timeout=3.0):
    """GET /settings from the coordinator, or None when it does not answer like one within 3 seconds. (Not running is
    noticed at once. An overloaded machine, where the queue matters most, can take over a second to answer.)"""
    st = _get("/settings", timeout)
    return st if isinstance(st, dict) and "max_cpu_cores" in st and "ram_headroom_gb" in st else None


def _get(path, timeout):
    import socket
    url = os.environ.get("LOADCAP_URL", "").rstrip("/") or "http://127.0.0.1:%s" % (os.environ.get("LOADCAP_PORT") or 7777)
    m = re.match(r"http://([A-Za-z0-9.-]+):(\d+)$", url)
    if not m:
        return None
    # Windows asks a port where nobody listens again and again, for 2 s, before it says so: every heavy command would wait for that
    # while loadcap is off. Where a program does listen on this machine, Windows takes the connection at once, however busy it is.
    here = WINDOWS and (m.group(1) == "localhost" or m.group(1).startswith("127."))
    try:
        s = socket.create_connection((m.group(1), int(m.group(2))), timeout=min(timeout, CONNECT_S) if here else timeout)
    except socket.timeout:
        if here:
            raise ConnectionRefusedError()
        raise
    with s:
        s.settimeout(timeout)
        s.sendall(("GET %s HTTP/1.0\r\nHost: %s:%s\r\n\r\n" % ((path,) + m.groups())).encode("ascii"))
        raw = b""
        while len(raw) < 1000000:
            part = s.recv(65536)
            if not part:
                break
            raw += part
    head, _, body = raw.partition(b"\r\n\r\n")
    return json.loads(body) if b" 200 " in head.split(b"\r\n")[0] else None


def run_folder():
    return os.path.join(os.path.expanduser(os.environ.get("LOADCAP_HOME") or "~/.loadcap"), "run")


def settings_started():
    """coordinator_settings(), and when nothing listens there (after a restart of the computer, say) the coordinator is started
    first, as `loadcap run` does it. That may take START_S; if it takes longer, the command at hand runs without it."""
    try:
        return coordinator_settings()
    except ConnectionRefusedError:
        pass
    env, run = os.environ, run_folder()
    if any(env.get(k, "").lower() not in ("", "0", "false") for k in CI):
        return None                         # (an agent in a step of a CI runner: none is started from there, see run_ci.py)
    if env.get("LOADCAP_URL") or env.get("LOADCAP_NO_START") or not os.path.isdir(run) or os.path.exists(os.path.join(run, "stopped")):
        return None                         # (somebody else's, never used here, or `loadcap shutdown`: it stays off)
    if env.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1" or env.get("SANDBOX_RUNTIME") == "1":
        raise NotRunning("sandbox")
    st = settings_outside(run)
    if st:
        return st
    import subprocess
    import time
    tried, end, p = os.path.join(run, "hook-start"), time.time() + START_S, None
    ago = time.time() - os.path.getmtime(tried) if os.path.exists(tried) else START_AGAIN_S
    if START_S < ago < START_AGAIN_S:
        # (it didn't work just now, or takes long: don't let every command wait for it)
        raise NotRunning("starting" if ago < 20 else "off")
    if ago >= START_AGAIN_S or ago < 0:     # (else another command is starting it at this moment)
        exe, clean = _starts_with()
        if not exe:
            raise NotRunning("off")
        with open(tried, "w"):
            os.utime(tried)
        p = subprocess.Popen([exe, "start"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=run, env=clean, start_new_session=True, creationflags=NO_WINDOW if os.name == "nt" else 0)
    while time.time() < end:
        try:
            st = coordinator_settings(max(0.1, end - time.time()))
            if os.path.exists(tried):
                os.unlink(tried)
            return st
        except OSError:
            if p and p.poll():
                raise NotRunning("off")
            time.sleep(0.05)
    raise NotRunning("starting")


def settings_outside(run):
    """The agent and this hook are in a container that is shown the `run` folder of a loadcap outside (Linux): `loadcap run` reaches that
    one through files (loadcap/sandbox_queue.py), and its short status has the numbers that are needed here. None: it isn't so."""
    try:
        with open(os.path.join(run, "network")) as f:
            if int(f.read(40)) == os.stat("/proc/self/ns/net").st_ino:
                return None
        with open(os.path.join(run, "sandbox-%s" % (os.environ.get("LOADCAP_PORT") or 7777), "status.json")) as f:
            doc = json.load(f)
        import time
        if not -5 < time.time() - doc["at"] < STALE_S:
            return None                     # (left behind by one that is gone)
        now = doc["limits"]
        return {"max_cpu_cores": now["cores_limit"], "max_ram_gb": now["ram_limit"], "ram_total_gb": now["ram_gb"],
                "ram_headroom_gb": now["keep_free_gb"], "finds_sizes": True}
    except (OSError, ValueError, KeyError, TypeError):
        return None


STALE_S = 60                                # as in loadcap/sandbox_status.py
START_S, START_AGAIN_S = 2.0, 300.0
CONNECT_S = 0.1                             # as in loadcap/service.py
NO_WINDOW = 0x08000000                      # (subprocess.CREATE_NO_WINDOW, which only Windows has)
KEEP = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TMPDIR", "DBUS_SESSION_BUS_ADDRESS",
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "USERNAME", "USERDOMAIN", "HOMEDRIVE",
        "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS"}
CI = ("FORGEJO_ACTIONS", "GITEA_ACTIONS", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "TF_BUILD",
      "JENKINS_SERVER_COOKIE")          # as in loadcap/run_ci.py
NOT_RUNNING = {
    "starting": "loadcap wasn't running and is starting now. This command doesn't wait for that and runs outside the queue; the next "
                "heavy ones take their turn.",
    "off": "loadcap isn't running and couldn't be started, so heavy commands don't wait for their turn. `loadcap start` says why.",
    "sandbox": "loadcap isn't running and can't be started from inside this sandbox, so heavy commands don't wait for their turn. In a "
               "terminal: loadcap start, or loadcap init to start it at every login."}


def lease_size(cpu, ram, st):
    """(cores, GB) that the command will ask for, or None when no lease is given here. `finds_sizes` (a coordinator since 0.6.0):
    `loadcap run` finds them itself, as a guess that is cut to what fits. Else they stand in the line and count as given: a lease that
    can never fit is refused, and `loadcap run` then does not run the command. So stay well within a small machine: at most an
    eighth of its RAM (at least 1 GB)."""
    if not (st.get("backends") or {}).get("mac", True):
        return None
    cores = os.cpu_count() or 1
    if os.name == "nt":
        import powershell_line
        total = powershell_line.total_gb()
    else:
        try:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024.0 ** 3
        except ValueError:      # (python.org's Python 3.9 for Intel Macs doesn't have the second name)
            total = st["ram_total_gb"]
    total = min(total, st.get("ram_total_gb") or total)         # (a container's limit)
    cpu = min(_half() if cpu == ALL else cpu, cores, st["max_cpu_cores"] or cores)
    ram = min(ram, st.get("max_ram_gb") or total)
    if st.get("finds_sizes"):
        return max(1, int(cpu)), round(ram, 1)
    ram = min(ram, max(1.0, total / 8))
    if ram + st["ram_headroom_gb"] > total * 0.95:
        return None
    return max(1, int(cpu)), round(ram, 1)


def front(exe, options, hit, st, rest="", rules=()):
    """What stands before the command `rest`, as words. With sizes for an older coordinator, before the restart after an upgrade: the loadcap
    command may be as old, and wouldn't find them by itself. And where one of the user's rules for `loadcap run` fits only the line with
    sizes, which the hook wrote up to 0.5.0 (`Bash(*loadcap run * -- cargo build *)`): an ask or deny rule must not be passed by."""
    def line(*size):
        return [exe, "run"] + options + list(size) + ["--"]

    def text(words):
        return " ".join(map(quote, words)) + " " + rest
    sized = [line("--%scpu" % a, "%d" % hit[1], "--%sram" % a, "%g" % hit[2], "--label", " ".join(hit[0].split())) for a in ("approx-", "")]
    new = line() if st.get("finds_sizes") else sized[1]
    return next((s for s in sized if any(misses(r, text(s), text(new)) for r in rules)), new)


def quote(s):
    # (`C:/Users/me/.local/bin/loadcap` in Git Bash)
    return s if re.match(r"([A-Za-z]:/)?[A-Za-z0-9_./+-]+$", s) else "'" + s.replace("'", "'\"'\"'") + "'"


def _insertion(cmd, line, cwd, path_changed, agent, kept, added=()):
    """(position, text to put after `--`, what to_queue() says) for one heavy command of a line, else None. kept: gets the
    rules of the user that keep it out of the queue. added: folders that the line has put in front of the PATH (Git Bash on Windows)."""
    words = cmd.words
    k = 1 if words and words[0].text == "time" else 0
    first = k
    while k < len(words) and ASSIGN.match(words[k].text):
        k += 1
    if k >= len(words) or not (words[k].static or IN_HOME.match(words[k].text)):        # (`~/.cargo/bin/cargo build`)
        return None
    argv = [w.text for w in words[k:]]
    kind = None
    if WINDOWS:
        # (`PATH=... cargo build`: looked up elsewhere)
        moved = path_changed or any(w.text.startswith(("PATH=", "PATH+=")) for w in words[first:k])
        kind = None if moved else git_bash.program(argv[0], cwd, added)
        if not git_bash.takes(kind, words[k + 1:]):
            return None
        argv[0] = git_bash.short(argv[0])
    entry, label = listed(argv, cwd)
    forms = []                              # (a rule can name any of them: `npx next build`, `next build`, ...)
    forms.append(unwrap(argv, forms))
    if entry == "never" and not wants_the_queue(agent, cwd, *forms):
        return None
    hit = to_queue(argv, cwd, None if entry == "never" else entry, label)
    if not hit:
        return None
    names = [w.text.split("=")[0] for w in words[first:k]]
    if any(n.startswith(OURS_TOO) and not n.startswith("PYTHON") for n in names) or _waits_for_somebody(w.text for w in words[first:k]):
        return None
    if not kind and not path_changed and "/" not in argv[0] and not {"PATH", "PATH+"} & set(names) and not _which(argv[0]):
        return None                         # an alias, a shell function or a typo: loadcap could not run it
    # (...and `time CI=1 npx next build`, `CI=1 npx next build`)
    forms += [[w.text for w in words], [w.text for w in words[first:]]]
    if agent == "claude":                   # (`$HOME/.cargo/bin/cargo build`: a rule can name the program by its full path)
        forms += [[with_home(w) for w in f] for f in forms if any("$HOME" in w for w in f)]
    # (`cargo` is /opt/homebrew/bin/cargo too. In Claude Code `gradlew` is also ./gradlew)
    forms += [[os.path.basename(f[0])] + f[1:] for f in forms if f and not ASSIGN.match(f[0]) and "/" in f[0][:None if agent == "claude" else 1]]
    # (`cargo test "a b"` also as Claude Code compares it, without the quotes, and as the others do, with them)
    texts = [line[words[-len(f)].start:end] for f in forms if f and f == [w.text for w in words[-len(f):]] for end in (words[-1].end, cmd.end)]
    forms += [" ".join(f).split() for f in forms]           # (without empty words, as in `cargo build "" --release`)
    rules = list(rules_for(agent, cwd, *forms, texts=texts + [line[cmd.start:cmd.end]]))
    every = list(RULES[agent](cwd or "/"))
    rules += [r for r in every if r.kind != "allow" and may_mean(r, words)]
    if agent == "claude":                   # (`xcodebuild -scheme "My *` cuts a word, so only the text itself shows that it fits)
        new = "\0 run -- " + line[words[k].start:cmd.end]           # (whatever loadcap is called here, only a `*` at the start fits it)
        rules += [r for r in every if r.line and any(misses(r, t, new) for t in texts)]
    if rules:
        kept += rules
        return None
    if any(n.startswith("PYTHON") for n in names):
        # PYTHONPATH=src pytest: meant for the command, not for loadcap, which is a Python program too
        if not all(w.static for w in words[first:k]) or any(n.endswith("+") for n in names):
            return None                     # (`A+=x` adds to the shell's variable; for env it is a variable named `A+`)
        if WINDOWS and not git_bash.takes("own", words[first:k] + words[k + 1:]):
            return None                     # (env is a program of Git Bash)
        return words[first].start, "env ", hit
    return words[k].start, "", hit


def rewrite(command, cwd, agent, env=os.environ, options="", settings=None, kept=None, sizes=None):
    """The command with its heavy parts behind `loadcap run`, or None to leave it alone. options: more for `loadcap run`.
    settings: to be called instead of settings_started(). kept: a list, see _insertion(). sizes: a
    list that gets (label, cores, GB) for each command that is queued now, with MAY_BE_SHORT behind it for some."""
    if env.get("LOADCAP_HOOK", "").lower() in ("0", "off", "no", "false"):
        return None                         # switched off (inside a loadcap job `loadcap run` knows itself what to do)
    session_in(cwd, env)
    kept = [] if kept is None else kept
    line, folder, cmds = command, cwd, parse(command)
    path_changed, found, unread, added = False, [], [], []
    for c in cmds:
        name = c.words[0].text if c.words else ""
        try:
            hit = _insertion(c, line, cwd, path_changed, agent, kept, added)
        except UNREADABLE:                  # (a package script with a loop, say: that command stays as it is, the others don't mind)
            hit = None
            unread.append(c.pipeline)
        if hit:
            found.append((c, hit))
        if name == "cd":
            target = c.words[1] if len(c.words) == 2 else None
            at_home = target and not target.static and IN_HOME.match(target.text)          # (`cd ~/web && npm run build`)
            to = os.path.expanduser("~") + target.text[at_home.end(1):] if at_home else target.text if target and target.static else "-"
            to = git_bash.folder(to) or "-" if WINDOWS else to
            cwd = os.path.normpath(os.path.join(cwd or "", to)) if to != "-" and (cwd or os.path.isabs(to)) else None
        elif name in ("pushd", "popd"):
            cwd = None
        elif name == "export" and any(w.text.startswith(OURS_TOO) for w in c.words[1:]):
            return None
        venv = WINDOWS and git_bash.activated(c.words, cwd)
        added = [venv] + added if venv else added
        path_changed = path_changed or (name in CHANGES_PATH and not venv) or name.startswith(("PATH=", "PATH+="))
    pipelines = [c.pipeline for c, _ in found]
    pipelines += {c.pipeline for c in cmds if QUEUED.search(" ".join(w.text for w in c.words))} & set(pipelines)
    pipelines += set(unread) & set(pipelines)       # (it may have a lease of its own)
    if not found or len(set(pipelines)) < len(pipelines):
        return None     # (two leases in one pipeline could wait for each other for ever)
    exe = find_loadcap()
    if not exe:
        raise NotInstalled()
    exe = git_bash.call(exe) if WINDOWS else exe
    st = settings() if settings else settings_started()
    if not st:
        return None
    ours, others = (list(RULES[agent](folder or "/", queued)) for queued in (True, False))
    rules = []
    for c, (pos, prefix, hit) in reversed(found):
        size = lease_size(hit[1], hit[2], st)
        if not size:
            return None
        hit = hit[:1] + size + (hit[3:] if st.get("finds_sizes") else ())
        if sizes is not None:
            sizes.insert(0, hit)
        # no "queued" line on stderr where the command's own output is captured or filtered. (Behind `time` it stays: that
        # counts the waiting too, and nothing else would say so.)
        piped = c.redirected or sum(1 for x in cmds if x.pipeline == c.pipeline) > 1
        quiet = ["-q"] if piped and c.words[0].text != "time" else []
        words = front(exe, options.split() + quiet, hit, st, prefix + command[pos:c.end], ours)
        head = " ".join(map(quote, words)) + " " + prefix
        rules += [r for r in others if allows_only(r, head + command[pos:c.end], command[pos:c.end])]
        command = command[:pos] + head + command[pos:]
    rules += [r for r in others if misses(r, line, command)]
    kept += rules
    return None if rules else command


def nobody_to_ask(mode, env=os.environ):
    """Why this hook leaves the commands of Claude Code alone, or None. "nobody": a permission prompt becomes a denial (`claude -p`,
    dontAsk mode), so a command allowed there would be denied in its new form. "app" and "auto" are keys of LEFT_ALONE."""
    if mode == "bypassPermissions" or (mode != "dontAsk" and env.get("LOADCAP_HOOK", "").lower() == "on"):
        return None
    attended = env.get("CLAUDE_CODE_SESSION_ATTENDED") or ("0" if env.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli" else "1")
    if mode == "dontAsk" or attended != "0":
        return "nobody" if mode == "dontAsk" else None
    # An app without a terminal looks like `claude -p` up to here, though it shows the prompts to a person.
    who = started_by.who_answers(env)
    return ("auto" if mode == "auto" else None) if who == "person" else who


LEFT_ALONE = {
    "app": "loadcap: this command doesn't wait in the queue, because the hook can't tell whether a person answers Claude Code's questions "
           "here. If you do, in an app, set LOADCAP_HOOK=on in the environment that it gives Claude Code: "
           "https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md#apps-that-run-several-agents (This is said once per project.)",
    # (https://code.claude.com/docs/en/hooks#pretooluse-updatedinput-in-auto-mode: not so in a terminal and in VS Code)
    "auto": "loadcap: this command doesn't wait in the queue. In auto mode Claude Code can refuse a command that a hook has changed. In the "
            "app's other modes heavy commands take their turn. To try it in auto mode too, set LOADCAP_HOOK=on in the environment that the "
            "app gives Claude Code. (This is said once per project.)"}


def may_talk(agent):
    """Is there a person at this computer who reads it, and who wants to?"""
    return os.environ.get("LOADCAP_HOOK", "").lower() != "quiet" and os.environ.get("CLAUDE_CODE_REMOTE") != "true" and not (
        agent == "claude" and nobody_to_ask(None) == "nobody")         # (CLAUDE_CODE_REMOTE: a session in the cloud)


def first_time(*names):
    """Has this not been said yet? An empty file in loadcap's data folder stands for it. When it can't be written: False, for
    nothing may be said again and again."""
    import hashlib
    import time
    folder = os.path.join(run_folder(), "hook")
    name = names[0] + "-" + hashlib.sha256("\0".join(names).encode("utf-8", "surrogatepass")).hexdigest()[:24]
    try:
        if not os.path.isdir(folder):
            os.mkdir(folder, 0o777 if WINDOWS else 0o700)       # (as private_folder() in system.py. No `run`: loadcap has never run here)
        for n in os.listdir(folder):
            if n.startswith("session-") and os.path.getmtime(os.path.join(folder, n)) < time.time() - 7 * 86400:
                os.unlink(os.path.join(folder, n))
        os.close(os.open(os.path.join(folder, name), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        return True
    except OSError:
        return False


def kept_out(agent, cwd, rules):
    """One line, once per project: a rule of the user keeps a heavy command out of the queue. Otherwise nobody would ever
    know why it doesn't wait. (Not for a deny rule: the command isn't to run at all.)"""
    if not rules or any(r.kind == "deny" for r in rules) or not rules[0].text or not may_talk(agent):
        return None
    if not first_time("rule", _repository(cwd or "/")):
        return None
    names = "%s in sandbox.excludedCommands" if rules[0].kind == "sandbox" else "your permission rule %s"
    if str(rules[0].path).startswith("--"):         # (`loadcap doctor` can't see it)
        return "loadcap: this command doesn't wait in the queue, because of %s in Claude Code's option %s. (This is said once per project.)" % (
            rules[0].text, rules[0].path)
    return "loadcap: this command doesn't wait in the queue, because of %s. `loadcap doctor`, run in " \
           "this folder, says what to write instead. (This is said once per project.)" % (names % rules[0].text)


def _ago(seconds):
    return "%d s" % seconds if seconds < 60 else "%d min" % (seconds // 60) if seconds < 7200 else "%d h" % (seconds // 3600)


def _elsewhere(there, here):
    """" in shop-login": the part of the holder's folder that differs from ours, as with worktrees. "" when it is the same folder."""
    there, here = (os.path.normpath(p).split(os.sep) if isinstance(p, str) and os.path.isabs(p) else [] for p in (there, here))
    if not there or not here or there == here:
        return ""
    same = next((i for i, (a, b) in enumerate(zip(there, here)) if a != b), min(len(there), len(here)))
    name = "".join(c if c.isprintable() else " " for c in (there[same:] or there)[0 if there[same:] else -1])
    return " in " + (name if len(name) <= 40 else name[:37] + "...") if name else ""


def waits_for(agent, hit, cwd=None):
    """One line while the queue is busy: what this command waits for and how many are ahead. (Its own `loadcap run` says that
    too, but into the command's output: a person sees it late, and not at all behind `| tail`.) It may: this asks with a guess, and
    `loadcap run` can know from earlier runs that the command needs less, so that it starts at once. The command is queued with or without this line, so any error means: nothing is said."""
    if not may_talk(agent):
        return None
    try:
        r = _get("/leases/ahead?cpu_cores=%d&ram_gb=%g&guessed=1" % hit[1:3], 1.0)
        if not r or not r["waits"]:
            return None
        holder, more = r.get("holder"), int(r["ahead"])
        label = " ".join("".join(c if c.isprintable() else " " for c in str((holder or {}).get("label") or "a job")).split())
        label = label if len(label) <= 40 else label[:37] + "..."
        # (two worktrees with the same build: "'npm run build' has run for 2 s" alone would sound as if it waited for itself. Always, as
        # hit[0] can be what the script starts, and not the label)
        where = _elsewhere(holder.get("cwd"), cwd) if holder else ""
        why = "'%s'%s has run for %s" % (label, where, _ago(int(holder["for_s"]))) if holder else str(r["reason"])[:200]
        most = "up to " if "agents take turns" in str(r["reason"]) else ""      # (it may pass some of another agent's: core/order.py)
        ahead = ", and %s%d %s ahead in the queue" % (most, more, "job is" if more == 1 else "jobs are") if more else ""
        return "loadcap: this command may wait for its turn%s: %s%s." % (" unless its last runs took only seconds" if hit[3:] == MAY_BE_SHORT else "", why, ahead)
    except Exception:
        return None


def earlier(agent):
    """Once, below the first line of waits_for(): where a person sees it while the command waits. Claude Code (2.1.358) shows what a hook says
    only when the command has ended, so that a wait looks like a slow build. Nothing is changed for them. Only in a terminal: its
    window in an editor or app has no such status line."""
    if agent != "claude" or os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "cli":
        return None
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(base, "settings.json"), encoding="utf-8") as f:
            if "loadcap" in json.dumps(json.load(f).get("statusLine") or ""):
                return None
    except (OSError, ValueError, AttributeError):
        pass                                # (no settings, so no status line)
    if not first_time("status-line"):
        return None
    return "Claude Code shows this only when the command has ended. To see the queue while a command waits, put it into the status line: " \
           "https://github.com/Ibrahem-al/loadcap/blob/main/docs/look.md#claude-code (This is said once.)"


def not_running(agent, event, why):
    """One line, once per session: the queue isn't there. After a restart of the computer nobody would notice."""
    if not may_talk(agent) or not first_time("session", str(event.get("session_id") or "")):
        return None
    return {"systemMessage": NOT_RUNNING[why]}


def install_line():
    """The line of README.md that installs and starts loadcap with what is here, or None."""
    at = os.environ.get("PATH", "").split(os.pathsep) + _installed_in()
    pipx, uv, brew = ("pipx", "pipx install git+https://github.com/Ibrahem-al/loadcap"), \
        ("uv", "uv tool install git+https://github.com/Ibrahem-al/loadcap"), ("brew", "brew install ibrahem-al/tap/loadcap")
    for name, line in (brew, pipx, uv) if sys.platform == "darwin" else (pipx, uv, brew):
        if _which(name, at):
            # (both put it into ~/.local/bin, which a new computer doesn't have in PATH)
            there = name == "brew" or os.path.expanduser("~/.local/bin") in at[:-len(_installed_in())]
            return "%s && %s init" % (line, "loadcap" if there else "~/.local/bin/loadcap")
    return None


def hint(agent, event):
    """One line for the person (systemMessage: the model doesn't get it) when a heavy command runs and loadcap is not
    installed. At most once per session and three times in all: an empty file in the plugin's own data folder stands for
    each. Without that folder this is not the plugin, and nothing is said."""
    data, session = os.environ.get("CLAUDE_PLUGIN_DATA"), str(event.get("session_id") or "")
    if not data or not re.match(r"[A-Za-z0-9_-]+$", session) or not may_talk(agent):
        return None
    os.makedirs(data, exist_ok=True)
    if len([n for n in os.listdir(data) if n.startswith("hint-")]) >= 3:
        return None
    os.close(os.open(os.path.join(data, "hint-" + session), os.O_CREAT | os.O_EXCL))      # (there already: an error, so no output)
    line, ask = install_line(), "type %sloadcap:setup" % ("$" if agent == "codex" else "/")
    return {"systemMessage": "loadcap is not installed on this computer, so heavy commands don't wait for their turn. To set it up, " +
                             ("run this in a terminal: `%s`. Or %s and the agent helps you" % (line, ask) if line else ask)}


def answer(agent, event):
    """The hook's answer to one PreToolUse event, or None for "no opinion"."""
    tool_input = event.get("tool_input")
    # (Codex says Bash whatever the shell. Claude Code has two tools on Windows: PowerShell, and Bash, which is Git Bash there.
    # Its Monitor is left alone: it ends the command after a time that Claude chose, and waiting would use that up)
    tools = ("PowerShell", "Bash") if WINDOWS and agent == "claude" else ("Bash",)
    if event.get("tool_name") not in tools or not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return None
    if event.get("tool_target_is_remote") or event.get("review_only"):
        return None                         # (Codex) runs on another machine, or is only being reviewed

    def alone():        # (in an app it reads the programs above this one. Most commands are light, and stay as they are without that)
        return nobody_to_ask(event.get("permission_mode")) if agent == "claude" else None

    def settings():     # (nothing is started for a command that stays as it is)
        who = alone()
        return None if who == "nobody" else coordinator_settings() if who else settings_started()
    permission_rules._more[:] = [started_by.settings, lambda: permission_rules.skill_denies(event.get("transcript_path"))] if agent == "claude" else []
    import time
    kept, sizes, cwd, began = [], [], event.get("cwd") or None, time.time()
    try:
        if WINDOWS and not (agent == "claude" and event["tool_name"] == "Bash"):
            if alone() == "nobody":
                return None
            import powershell_line
            new = powershell_line.rewrite(tool_input["command"], cwd, sys.modules[__name__], agent, sizes=sizes)
        else:
            new = rewrite(tool_input["command"], cwd, agent, settings=settings, kept=kept, sizes=sizes)
    except NotInstalled:
        return None if alone() == "nobody" else hint(agent, event)
    except NotRunning as e:
        return not_running(agent, event, str(e))
    if not new and not kept:
        return None                         # (the usual case)
    who = alone()
    if who == "nobody":
        return None
    if who and new:
        told = may_talk(agent) and first_time(who, _repository(cwd or "/"))
        return {"systemMessage": LEFT_ALONE[who]} if told else None
    says = [kept_out(agent, cwd, kept)]
    if new and time.time() - began < 1.5:           # (else it is too busy to be asked again: respond() has 5 seconds)
        waits = [waits_for(agent, hit, cwd) for hit in sizes[:1]]
        says += waits + ([earlier(agent)] if any(waits) else [])
    says = {"systemMessage": "\n".join(s for s in says if s)} if any(says) else {}
    if not new:
        return says or None
    out = {"hookEventName": "PreToolUse", "updatedInput": dict(tool_input, command=new)}
    if agent == "codex":
        # Codex takes updatedInput only together with "allow". Its approvals and sandbox still apply to the new
        # command. In Claude Code "allow" would skip the permission prompt, so there it is left out.
        out["permissionDecision"] = "allow"
    return dict(says, hookSpecificOutput=out)


def respond(handler):
    """The agent's JSON on stdin, what handler makes of it on stdout. Whatever goes wrong: no output."""
    try:
        if os.name == "nt":                 # never hold up the agent
            import threading
            t = threading.Timer(5, os._exit, (0,))
            t.daemon = True
            t.start()
        else:
            import signal
            signal.alarm(5)
        out = handler(json.loads(sys.stdin.buffer.read().decode("utf-8")))
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    except Exception:
        pass


def main(argv):
    # (on Windows another argument follows, the marker of agent_hooks.py)
    respond(lambda event: answer("codex" if argv[1:2] == ["codex"] else "claude", event))


if __name__ == "__main__":
    main(sys.argv)
