"""Does the queue work, and will the agents' builds really go through it? (`loadcap doctor`, and the end of `loadcap init`)

It tries things instead of looking whether they are written down: two tiny jobs that cannot run at the same time, and
each agent's hook, started the way the agent starts it. One thing only Codex knows, whether the user has trusted the
hook: until then Codex skips it without a word. That is read from Codex's config.toml."""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from queue import Empty, Queue

from . import __version__, agent_hooks, agents, job_words, kept_out, project_file, run_max_wait, run_wait, service, shims, system

# ok: works. note: optional, or it can't be told. TO DO: something that was set up does not work (exit code 1)
OK, NOTE, TODO = "ok", "note", "TO DO"
UNCHECKED = "could not be checked"
NAMES = {"codex": "Codex", "claude": "Claude Code", "gemini": "Gemini CLI"}
# (those of `loadcap hook`)
OTHERS = {"antigravity": "Antigravity", "cline": "Cline", "copilot": "Copilot CLI", "crush": "Crush", "cursor": "Cursor", "kilo": "Kilo Code",
          "opencode": "opencode", "pi": "Pi", "qwen": "Qwen Code"}
# (Codex 0.180: "Hooks need review", with "Review hooks" chosen. Enter opens a list of events: t there trusts every hook that
# waits, also those of others. Enter again opens the hooks of one event, ours as agent_hooks.TITLE: t there trusts the chosen one, Enter none)
TRUST = 'start codex, choose "Review hooks", open PreToolUse and press t on the hook whose command names loadcap (in the desktop app: Settings > Hooks)'
UPDATE_PLUGIN = {"codex": "codex plugin marketplace upgrade loadcap; codex plugin add loadcap@loadcap",
                 "claude": "claude plugin marketplace update loadcap; claude plugin update loadcap@loadcap"}
ASK_WAIT_S = 30.0           # the first start of a cold Python can take many seconds
GRANT_WAIT_S = 3.0
SECOND_WAIT_S = 20.0        # the first job takes 2 s; memory can run short or a cap be lowered just then
END_WAIT_S = 10.0
GONE = "loadcap has stopped during the test: loadcap start"
# heavy for the hook, and hardly in anybody's permission rules (the hook leaves commands alone that are)
SAMPLE = "HandBrakeCLI -i in.mkv -o out.mp4"
# set by a surrounding `loadcap run`, or meant for one: the two jobs are to be like any other
NOT_OURS = ("LOADCAP_JOB_ID", "LOADCAP_RUN", "LOADCAP_SESSION_ID", "LOADCAP_MAX_WAIT")


def short_home(words):
    """Write the home folder as ~: people paste these lines into bug reports. (Not in a rule to copy: there it has to be
    the path.)"""
    home = os.path.expanduser("~")
    return re.sub(r"(?<!Bash\()(?<!with \[\")(?<!such as \[\")" + re.escape(home + os.sep), lambda m: "~" + os.sep, words) if len(home) > 1 else words


def line(state, name, words):
    """One line of the report."""
    return "%-6s %-12s %s" % (state, name, short_home(words))


def guarded(name, what, failed=NOTE):
    """[(state, name, words), ...] of one look, whatever happens in it: one that fails must not end the report.
    what() -> (state, words), (state, name, words), a list of those, or None. failed: the state of a look that fails."""
    try:
        got = what()
    except Exception as e:
        why = " ".join(str(e).split())[:200]
        return [(failed, name, UNCHECKED + " (%s%s)" % (type(e).__name__, ": " + why if why else ""))]
    return got if isinstance(got, list) else [(got[0], name, got[-1])] if got else []


# ------------------------------------------------------------------------------------------------ the queue
def _get(path, timeout=10):
    with service.urlopen(service.url() + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _gone():
    """Has the coordinator stopped? One that is only slow, on a busy computer, still has its port: that one is waited for."""
    return not service.wait_healthy(10, until=lambda: not service.port_busy())


def _run(cores, label, *cmd, max_wait=0):
    """A real `loadcap run`, and the line that shows it. It needs the coordinator that is there: if that has gone, no other
    is started (LOADCAP_NO_START), and the job does not run without the queue (--strict)."""
    args = ["run", "--strict", "--cpu", "%d" % cores, "--ram", "0.1", "--label", label]
    args += (["--max-wait", "%g" % max_wait] if max_wait else []) + ["--"] + list(cmd)
    env = {k: v for k, v in service.server_env().items() if k not in NOT_OURS}
    env["LOADCAP_NO_START"] = "1"
    if system.WINDOWS:          # (else it writes what the console is set to)
        env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.Popen([sys.executable, "-m", "loadcap"] + args, cwd=service.home(), env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8" if system.WINDOWS else None)
    return p, "  $ " + system.command_line(["loadcap"] + args)


def _end(*started):
    """End what still runs, all within one deadline."""
    running = [p for p in started if p is not None and p.poll() is None]
    for p in running:
        p.terminate()       # (it ends its job itself)
    end = time.monotonic() + END_WAIT_S
    for p in running:
        try:
            p.wait(max(0.1, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(END_WAIT_S)


def _lines(p, end):
    """What p prints, line by line as it comes. TimeoutExpired when that goes on after `end`."""
    got = Queue()

    def read():
        for out in p.stdout:
            got.put(out)
        got.put(None)
    threading.Thread(target=read, daemon=True).start()
    while True:
        try:
            out = got.get(timeout=max(0.0, end - time.monotonic()))
        except Empty:
            raise subprocess.TimeoutExpired(p.args, 0)
        if out is None:
            return
        yield out


def _number(version):
    return [int(n) for n in re.findall(r"\d+", version)]


def other_version(running):
    """What to do when the coordinator that runs has another version than this command."""
    running = run_wait.plain(running)
    if _number(running) > _number(__version__):       # (`init` would put the older one in its place)
        return "loadcap %s is running, but this command is an older one, %s (%s): upgrade or remove it. To go back to %s: %s" % (
            running, __version__, os.path.abspath(sys.argv[0]), __version__, service.how_to_restart())
    return "loadcap %s is still running, and %s is installed: %s" % (running, __version__, service.how_to_restart())


def _no_turn(first, cores):
    """Wait until the first job runs. -> None, or (NOTE/TODO, words) when it doesn't."""
    end, lease = time.monotonic() + ASK_WAIT_S, None
    while first.poll() is None and time.monotonic() < end and (lease or {}).get("status") != "granted":
        now = next((l for l in _get("/leases") if l["cpu_cores"] == cores and l["ram_gb"] == 0.1), lease)
        if now and not lease:
            end = time.monotonic() + GRANT_WAIT_S       # (longer in line, it would hold up real jobs)
        lease = now
        time.sleep(0.1)
    if first.poll() is not None:
        if first.returncode == run_max_wait.EX_NO_QUEUE:
            return TODO, GONE
        said = "".join(_lines(first, time.monotonic() + GRANT_WAIT_S)).strip()
        return TODO, "a test job did not run: %s" % (said or "exit code %d" % first.returncode)
    if not lease:
        return TODO, "a test job did not ask for its turn within %d s" % ASK_WAIT_S
    if lease.get("status") != "granted":
        # (that it "starts alone" soon is true of the tiny test job; a build needs more, and may not)
        why, alone, _ = run_wait.said(lease["reason"]).partition("; it starts alone if")
        return NOTE, "nothing can start at this moment, a build would wait too: %s" % why + (
            ". Free some memory, then run `loadcap doctor` again" if alone or run_wait.ends(lease["reason"]) else "")
    return None


def queue(say=print):
    """Two tiny jobs, the first of which asks for every core. -> (OK/NOTE/TODO, words)"""
    st = _get("/state")
    old = st["server"].get("version")
    if old != __version__:
        return TODO, other_version(str(old))
    busy = [l for l in _get("/leases") if l["backend"] == "mac"]
    if busy:        # (a job that asks for every core would hold up all that come after it)
        return NOTE, "in use: %s (`loadcap status`). To see two test jobs take turns, run `loadcap doctor` again when it is idle" % (
            job_words.count_line(job_words.counts(st.get("jobs") or [], busy)))
    most = ((st.get("limits") or {}).get("now") or st["settings"])["max_cpu_cores"] or st["mac"]["cores"]
    cores = int(min(st["mac"]["cores"], most))
    first, line = _run(cores, job_words.TEST_LABELS[0], *system.TEST_JOBS[0])
    second = None
    try:
        found = _no_turn(first, cores)
        if found:
            return found
        say("Two tiny jobs. The first asks for %s%s, so the second has to wait for it:" % (
            "all %d cores" % cores if cores > 1 else "the only core", " that your limits allow" if cores < st["mac"]["cores"] else ""))
        say(line)
        t0, waited, gave_up = time.monotonic(), False, ""
        second, line = _run(1, job_words.TEST_LABELS[1], *system.TEST_JOBS[1], max_wait=SECOND_WAIT_S)
        say(line)
        end = t0 + ASK_WAIT_S + SECOND_WAIT_S
        for out in _lines(second, end):
            if "gave up after waiting" in out:
                gave_up = out.partition("; ")[2].strip() or "no reason given"
            if not gave_up:         # (what follows is advice for real commands)
                say("    " + out.rstrip())
            waited = waited or "queued" in out
        code = second.wait(max(0.1, end - time.monotonic()))
        if code == run_max_wait.EX_NO_QUEUE or code == run_max_wait.EX_GAVE_UP and _gone():
            return TODO, GONE
        if code == run_max_wait.EX_GAVE_UP:
            return NOTE, "the second job waited, but could not start within %g s, a build would wait too: %s" % (SECOND_WAIT_S, gave_up)
        codes = (first.wait(max(0.1, end - time.monotonic())), code)
        if codes == (0, 0) and waited:
            return OK, "works: the second job waited %.0f s, until the first had ended" % (time.monotonic() - t0)
        if waited:
            return TODO, "the second job waited, but the test jobs ended with exit codes %d and %d" % codes
    except subprocess.TimeoutExpired:
        return TODO, GONE if _gone() else "a test job did not end"
    finally:
        _end(second, first)
    return TODO, "the second test job did not wait for the first"


# ----------------------------------------------------------------------------------------------- the agents
def toml_tables(text):
    """{table header: {key: value as written}} of a config.toml, as far as is needed here (Python 3.9 has no parser)."""
    out, table = {"": {}}, ""
    for line in text.splitlines():
        m = re.match(r"\s*\[([^\[].*)\]\s*(?:#.*)?$", line)
        if m:
            table = m.group(1).strip()
            out.setdefault(table, {})
            continue
        m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*=\s*(.*?)\s*$", line)
        if m:
            out[table][m.group(1)] = m.group(2)
    return out


def hook_hash(hook):
    """What Codex stores when the user trusts this hook (codex-rs/hooks/src/engine/discovery.rs, hook_hash)."""
    what = {"event_name": "pre_tool_use", "matcher": hook["matcher"], "hooks": [dict({"async": False}, **hook["handler"])]}
    raw = json.dumps({k: v for k, v in what.items() if v is not None}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _codex_hooks_off(tables):
    return any(tables.get(table, {}).get(prefix + k, "").startswith("false")
               for table, prefix in (("", "features."), ("features", "")) for k in ("hooks", "codex_hooks"))


def codex_trust(hook, config):
    """Will Codex run this hook? hook: agent_hooks.installed(). config: the text of config.toml, where Codex keeps the hash of what the
    user has trusted, per hooks.json and place in it.
    -> trusted, unsure (another hash: the hook has changed, or this Codex works it out differently; or ours under another file),
    untrusted or off"""
    tables, now, mine = toml_tables(config), hook_hash(hook), {}
    if _codex_hooks_off(tables):
        return "off"
    end = ":pre_tool_use:%d:%d" % (hook["group"], hook["index"])
    for name, t in tables.items():
        key = name[len("hooks.state."):].strip("\"'") if name.startswith("hooks.state.") else ""
        if key.endswith(end) and os.path.realpath(key[:-len(end)]) == os.path.realpath(hook["path"]):     # (not another project's)
            mine.update(t)
    if mine.get("enabled", "").startswith("false"):
        return "off"
    if now in mine.get("trusted_hash", ""):
        return "trusted"
    return "unsure" if "trusted_hash" in mine or now in config else "untrusted"


def codex_trust_now():
    """codex_trust() of the hook that is installed now. (One that another program has moved to config.toml counts as untrusted.)"""
    hook, config = agent_hooks.installed("codex"), _read(_config("codex"))
    return codex_trust(hook, config) if hook else "off" if _codex_hooks_off(toml_tables(config)) else "untrusted"


def for_shell_commands(matcher, tool="Bash"):
    """Does the agent call a hook with this matcher for its shell tool? A list of names, or a regular expression."""
    if matcher in (None, "", "*"):
        return True
    if re.match(r"[\w|, ]+$", str(matcher)):
        return tool in re.split(r"[|, ]+", str(matcher))
    try:
        return bool(re.search(str(matcher), tool))
    except re.error:
        return False


def plugin(name, config, market=""):
    """The loadcap plugin in an agent's settings: None (not there), "on", or what switches it off. market: only the one from there."""
    if name == "codex":
        tables = toml_tables(config)
        mine = [t for k, t in tables.items() if k.startswith('plugins."loadcap@' + market)]      # (@ the marketplace it came from)
        if not mine:
            return None
        return "it is switched off in Codex" if all(t.get("enabled", "").startswith("false") for t in mine) else \
            "hooks are switched off in Codex" if _codex_hooks_off(tables) else "on"
    try:
        doc = json.loads(config)
        mine = [v for k, v in doc["enabledPlugins"].items() if k.startswith("loadcap@" + market)]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not mine:
        return None
    return "it is switched off (/plugin in Claude Code)" if all(v is False for v in mine) else \
        '"disableAllHooks" in the settings turns its hook off' if doc.get("disableAllHooks") is True else "on"


def _plugin_trusted(config):
    """Has the user trusted the hook of the Codex plugin? (Seen with Codex 0.180: hooks.state."loadcap@loadcap:hooks/codex.json:pre_tool_use:0:0".
    Whether it is this version's hook isn't looked at: after an update Codex asks again.)"""
    return any(k.startswith('hooks.state."loadcap@') and ":pre_tool_use:" in k and "trusted_hash" in t for k, t in toml_tables(config).items())


def _why_left_alone(name):
    """The hook had no answer. It never says why (the agent would show that at every command): ask its parts."""
    hook = project_file.hook_part("pre_tool_use")
    if not hook.find_loadcap():
        return "it finds no `loadcap` command. Install loadcap with Homebrew, pipx or uv, or put the folder of the command on the PATH"
    if system.WINDOWS and name == "codex" and not project_file.hook_part("powershell_line").on_path(hook.find_loadcap()):
        return "Codex can only start loadcap by its name, and that is not on the PATH, or something else of that name comes first"
    if not hook.lease_size(4, 2, _get("/settings")):
        return "a build of 4 cores and 2 GB can never start here (RAM headroom, caps, or jobs switched off in the settings)"
    return "it left a heavy command (`%s`) as it was" % SAMPLE


def _program(line, tool="PowerShell"):
    """The program that a line from the hook starts."""
    if system.WINDOWS and tool != "Bash":   # (PowerShell: a path, or & 'a path')
        m = re.match(r"& '((?:[^']|'')+)'|(\S+)", line)
        return m.group(2) or m.group(1).replace("''", "'")
    return shlex.split(line)[0]


def _as_started(handler):
    """What starts a hook as the agent does."""
    if "args" in handler:
        return [handler["command"]] + handler["args"]
    # (a line and not a list: Python would put a backslash before each quote. Codex takes PowerShell; the line suits both)
    return '"%s" /d /s /c "%s"' % (system.CMD_EXE, handler["command"]) if system.WINDOWS else ["sh", "-c", handler["command"]]


def try_hook(name, handler, tool="Bash"):
    """Start the hook as the agent does, with a heavy command for this tool. -> (what it makes of the command or "", why not)"""
    # (CLAUDE_CODE_*: they can say that nobody is there to answer a prompt)
    env = {k: v for k, v in os.environ.items() if k not in NOT_OURS and not k.startswith("CLAUDE_CODE_")}
    with tempfile.TemporaryDirectory() as d:
        prog = os.path.join(d, SAMPLE.split()[0] + (".exe" if system.WINDOWS else ""))      # (the hook leaves programs alone that are not there)
        with open(prog, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(prog, 0o755)
        env["LOADCAP_NO_START"] = "1"
        env["PATH"] = d + os.pathsep + env.get("PATH", "")
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": SAMPLE}, "cwd": d,
                 "permission_mode": "default"}
        try:
            r = subprocess.run(_as_started(handler), input=json.dumps(event), env=env, cwd=d, capture_output=True, text=True,
                               timeout=15)
            new = json.loads(r.stdout)["hookSpecificOutput"]["updatedInput"]["command"] if r.stdout.strip() else ""
            if not new:
                return "", _why_left_alone(name)
            exe = _program(new, "PowerShell" if name == "codex" else tool)
            if subprocess.run(system.tool([exe, "--version"]), env=env, cwd=d, capture_output=True, timeout=30).returncode:
                return "", "it uses %s, which does not start" % exe
            return new, ""
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as e:
            return "", "it failed: %s" % e


def _config(name):
    """The settings file of an agent, in which its hook can be switched off."""
    return os.path.join(agents.config_dir(name), "config.toml" if name == "codex" else "settings.json")


def _read(path, errors="replace"):
    if os.path.exists(path) and not os.path.isfile(path):       # (a pipe would keep us waiting; a link to a file is fine)
        raise ValueError("%s is not a file" % path)
    try:
        with open(path, encoding="utf-8", errors=errors) as f:
            return f.read()
    except OSError:
        return ""


def _off_in_claude(text):
    try:
        return json.loads(text).get("disableAllHooks") is True
    except (ValueError, AttributeError):
        return False


def agent(name, up=True):
    """One agent. up: the coordinator runs, without which no hook does anything. -> (OK/NOTE/TODO, words), or None when
    it is not there."""
    path = agents.target_path(name)
    rules = _read(path, "surrogateescape")  # We can still recognize the rules, but install needs UTF-8 throughout.
    cannot_install = None
    if re.search(r"[\udc80-\udcff]", rules):
        cannot_install = "the installer can't read %s as UTF-8" % path
    has_rules, has_hooks = agents.BEGIN in rules, name in agent_hooks.AGENTS
    extension = name == "gemini" and os.path.isdir(agents.extension_dir())
    config = _read(_config(name)) if has_hooks else ""
    try:
        hook = agent_hooks.installed(name) if has_hooks else None
    except agent_hooks.HookFileError as e:
        return TODO, str(e)
    has = plugin(name, config)
    moved = agent_hooks.moved(name) if has_hooks and hook is None else None
    if not has_rules and hook is None and not moved:
        if has == "on" and name == "codex" and not _plugin_trusted(config):
            return TODO, "has the loadcap plugin, but Codex skips its hook until you trust it: " + TRUST
        if has == "on":
            return NOTE, "has the loadcap plugin; its hook is not tried here (/hooks in %s lists it)" % NAMES[name]
        if has:
            return NOTE, "has the loadcap plugin, but %s" % has
        if extension:
            return NOTE, "has the loadcap extension; its hook is not tried here"
        if not os.path.isdir(agents.config_dir(name)):
            return None
        if cannot_install:
            return NOTE, cannot_install
        return NOTE, "does not know about loadcap yet: loadcap agents install --%s%s" % (name, " --hooks" if has_hooks else "")
    again = "loadcap agents install --%s%s" % (name, " --hooks" if hook else "")
    if name == "claude" and has_rules and not os.path.isfile(os.path.join(agents.skill_dir(), "SKILL.md")):
        again += " --no-skill"       # the rules may have been installed without the skill
    if has_rules and agents.block().strip() not in rules:
        if extension:       # (install adds nothing next to the extension)
            again = "loadcap agents uninstall --gemini (the loadcap extension has them too)"
        elif cannot_install:
            return TODO, cannot_install
        return TODO, "has the rules of another loadcap version or port: %s" % again
    if moved:
        return NOTE, "another program has moved the hook to %s, where it is not tried here. Codex skips it there until you trust it: " \
                     "/hooks in Codex" % moved
    if has_rules and name == "codex" and agents.codex_override():
        return TODO, "Codex reads %s instead of the file with loadcap's rules: copy the output of `loadcap agents show` into it" \
            % agents.codex_override()
    if hook is None:
        return OK, "its instructions have loadcap's rules%s" % ("; the hook, which catches builds the agent forgets to queue, is not installed (%s)"
                                        % (cannot_install or again + " --hooks") if has_hooks and has != "on" else "")
    return _hook(name, hook, config, has_rules, up, cannot_install or again)


def _hook(name, hook, config, has_rules, up, again):
    """The same for the hook that is installed."""
    if os.environ.get("LOADCAP_HOOK", "").lower() in ("0", "off", "no", "false"):
        return TODO, "the hook is switched off by LOADCAP_HOOK=%s in this shell" % os.environ["LOADCAP_HOOK"]
    if not agent_hooks.is_current(name, hook["handler"], hook["depth"]):
        return TODO, "the hook is of another loadcap version or installation: %s" % again
    tools = agent_hooks.tools(name)
    called = [t for t in tools if for_shell_commands(hook["matcher"], t)]
    if not called:
        return TODO, 'the hook is set to run for "%s", not for shell commands: set its "matcher" to "%s" in %s' % (
            hook["matcher"], agent_hooks.group(name, 0)["matcher"] if system.WINDOWS else tools[0], hook["path"])
    closed = project_file.hook_part("powershell_line").out_of_reach(config) if system.WINDOWS and name == "codex" else None
    if closed:
        return NOTE, "the hook is installed, but leaves every command alone: with %s, Codex lets no command without network access " \
                     "reach loadcap (docs/agent-integration.md, On Windows)" % closed
    for tool in called:
        new, why = try_hook(name, hook["handler"], tool) if up else ("", "")
        if not new:
            break
    works = "the hook works" if up else "the hook is installed"
    if up and not new:
        return TODO, "the hook does nothing%s: %s" % (" for the tool " + tool if len(tools) > 1 else "", why)
    if name == "claude" and _off_in_claude(config):
        return TODO, "%s, but \"disableAllHooks\" in %s turns it off" % (works, _config(name))
    trust = codex_trust(hook, config) if name == "codex" else "trusted"
    if trust == "off":
        return TODO, "%s, but it is switched off in Codex (/hooks, or [features] in %s)" % (works, _config(name))
    if trust == "unsure":
        return TODO, works + ", but loadcap can't confirm that Codex trusts it: it has changed since you trusted it, or this " \
                     "version of Codex records that differently. Look under /hooks in Codex (in the desktop app: Settings > Hooks) and trust it if it asks; if it is " \
                     "trusted there, it runs, and you can ignore this line"
    if trust != "trusted":
        return TODO, works + ", but Codex skips it until you trust it: %s, then run `loadcap doctor` again" % TRUST
    if not up:
        return NOTE, "%s. It can only be tried while this version of loadcap runs" % works
    # (an agent runs `loadcap doctor` in an app that doesn't say who answers there)
    if name == "claude" and os.environ.get("CLAUDECODE") and project_file.hook_part("pre_tool_use").nobody_to_ask(None) == "app":
        return TODO, works + ", but in this app it leaves commands alone when Claude Code asks for permission: set LOADCAP_HOOK=on in the " \
                     "environment that the app gives Claude Code (docs/works-with.md, Apps that run several agents)"
    if len(called) < len(tools):            # (installed by 0.6.1 or older, which left Git Bash alone)
        return NOTE, "%s for commands of its tool %s, but isn't called for those of %s: %s" % (
            works, called[0], next(t for t in tools if t not in called), again)
    return OK, "ready: %sthe hook that queues heavy commands works%s" % (
        "its instructions have loadcap's rules, and " if has_rules else "", " and is trusted" if name == "codex" else
        ", in PowerShell and in Git Bash" if len(tools) > 1 else "")


def rule_lines(name):
    """The user's rules that keep commands out of the queue, if the agent has the hook."""
    if name not in agent_hooks.AGENTS or system.WINDOWS and name != "claude":       # (there only those for Bash, not for PowerShell)
        return []
    if plugin(name, _read(_config(name))) != "on" and agent_hooks.installed(name) is None:
        return []
    return [(NOTE, NAMES[name], words) for words in kept_out.lines(name, project_file.hook_part("pre_tool_use"))]


def plugin_line(name):
    """The lines that update the plugin, if it is older than loadcap. Both agents keep it in a folder that is named after its version;
    Claude Code leaves older ones there for a while. (Only from loadcap's own marketplace: another one may not have the new version yet.)"""
    if name not in UPDATE_PLUGIN or plugin(name, _read(_config(name)), "loadcap") != "on":
        return None
    try:
        there = os.listdir(os.path.join(agents.config_dir(name), "plugins", "cache", "loadcap", "loadcap"))
    except OSError:
        return None
    newest = max((v for v in there if re.match(r"\d+(\.\d+)+$", v)), key=_number, default=None)
    if not newest or _number(newest) >= _number(__version__):
        return None
    return NOTE, "its loadcap plugin is %s, older than loadcap %s. To update it: %s" % (newest, __version__, UPDATE_PLUGIN[name])


def copilot_plugin():
    """Copilot CLI, when it has loadcap's plugin. (Seen with 1.0.129: config.json lists the plugins, below two lines of comment.)"""
    text = _read(os.path.join(os.environ.get("COPILOT_HOME") or os.path.join(os.path.expanduser("~"), ".copilot"), "config.json"))
    try:
        plugins = json.loads(re.sub(r"(?m)^\s*//.*$", "", text))["installedPlugins"]
        mine = [p for p in plugins if p["name"] == "loadcap"]
    except (ValueError, KeyError, TypeError):
        return None
    if not mine:
        return None
    if all(p.get("enabled") is False for p in mine):
        return NOTE, "has the loadcap plugin, but it is switched off: copilot plugin enable loadcap@%s" % (mine[0].get("marketplace") or "loadcap")
    return NOTE, "has the loadcap plugin; its hook is not tried here"


def hook_file(name):
    """The files of `loadcap hook NAME` that an older loadcap wrote: the user's own, and those in the project around this folder. For one
    that was changed or has other hooks in it too: what to replace, as --write leaves it alone."""
    if system.refuse("hook_command"):       # (Windows)
        return None
    other = shims.other_agents()
    path, write = other.place(name), "loadcap hook %s --write" % name
    found = [(path, other.out_of_date(name, path), write)] if os.path.isfile(path) else []
    try:
        cwd = os.path.realpath(os.getcwd())
    except OSError:                         # (it was deleted)
        cwd = None
    for path in other.in_projects(name, cwd) if cwd else ():
        here = os.path.relpath(path, cwd)
        found.append((here, other.out_of_date(name, path), "loadcap hook %s --file > %s" % (name, here)))
    lines = []
    for shown, what, again in found:
        if what == "older":                 # (a project's: its other people may have another version)
            lines.append((TODO if again == write else NOTE, OTHERS[name], "the hook in %s is from an older loadcap: %s" % (shown, again)))
        elif what == "older, with more":
            lines.append((TODO if again == write else NOTE, OTHERS[name], "%s has more in it than what loadcap saved, and %s" % (shown, other.REPLACE_PART % (name, name))))
        elif what:
            lines.append((TODO, OTHERS[name], "Cursor refuses every command because of loadcap's command in %s: %s" % (
                shown, again if what == "cut" else "replace only that command, the one with `hook cursor`, with the one that `loadcap hook cursor --file` prints")))
    return lines


def agent_lines(up=True):
    """[(state, name, words), ...] of all agents that are there."""
    found = [ln for n in agents.TARGETS for look in (lambda: agent(n, up), lambda: plugin_line(n), lambda: rule_lines(n)) for ln in guarded(NAMES[n], look)]
    found = found + guarded("Copilot CLI", copilot_plugin) or [
        (NOTE, "agents", "found no settings of Codex, Claude Code or Gemini CLI for this user")]
    return found + [ln for n in OTHERS for ln in guarded(OTHERS[n], lambda: hook_file(n))]


def queue_line(say):
    try:
        return queue(say)
    except Exception as e:          # (whatever it is: a queue that could not be tried is not one that works)
        if isinstance(e, OSError) and _gone():
            return TODO, GONE
        return TODO, "the coordinator at %s does not answer as it should: %s" % (service.url(), " ".join(str(e).split())[:200])


# ------------------------------------------------------------------------------------------------ for `loadcap init`
def new_sessions(lines):
    """What to say below the lines of the agents, or None."""
    return "Agent sessions that are already open don't know about new rules and hooks: start a new one." if any(
        ln[0] == OK for ln in lines) else None


def first_day(say, queue_lines, always=False):
    """What a new user will see of loadcap on this computer. Nothing, if the queue doesn't work or that can't be told."""
    if any(ln[0] == OK for ln in queue_lines):
        from . import first_day
        try:
            found = first_day.lines(_get("/state"), always)
        except Exception:       # (only an extra: it must not end the report)
            return
        for words in found:
            say(words)


def show(say=print):
    """The queue and the agents. `loadcap doctor` has the whole list (doctor.py)."""
    tried = guarded("queue", lambda: queue_line(say))
    for ln in tried:
        say(line(*ln))
    found = agent_lines()
    for ln in found:
        say(line(*ln))
    if new_sessions(found):
        say(new_sessions(found))
    first_day(say, tried, always=True)
