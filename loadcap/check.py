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

from . import __version__, agent_hooks, agents, run_max_wait, service, system

# ok: works. note: optional, or it can't be told. TO DO: something that was set up does not work (exit code 1)
OK, NOTE, TODO = "ok", "note", "TO DO"
UNCHECKED = "could not be checked"
NAMES = {"codex": "Codex", "claude": "Claude Code", "gemini": "Gemini CLI"}
ASK_WAIT_S = 30.0           # the first start of a cold Python can take many seconds
GRANT_WAIT_S = 3.0
SECOND_WAIT_S = 20.0        # the first job takes 2 s; memory can run short or a cap be lowered just then
END_WAIT_S = 10.0
GONE = "loadcap has stopped during the test: loadcap start"
# heavy for the hook, and hardly in anybody's permission rules (the hook leaves commands alone that are)
SAMPLE = "HandBrakeCLI -i in.mkv -o out.mp4"
# set by a surrounding `loadcap run`, or meant for one: the two jobs are to be like any other
NOT_OURS = ("LOADCAP_JOB_ID", "LOADCAP_SESSION_ID", "LOADCAP_MAX_WAIT")


def line(state, name, words):
    """One line of the report. The home folder is written as ~: people paste these lines into bug reports."""
    home = os.path.expanduser("~")
    return "%-6s %-12s %s" % (state, name, words.replace(home + os.sep, "~" + os.sep) if len(home) > 1 else words)


def guarded(name, what, failed=NOTE):
    """[(state, name, words), ...] of one look, whatever happens in it: one that fails must not end the report.
    what() -> (state, words), a list of (state, name, words), or None. failed: the state of a look that fails."""
    try:
        got = what()
    except Exception as e:
        why = " ".join(str(e).split())[:200]
        return [(failed, name, UNCHECKED + " (%s%s)" % (type(e).__name__, ": " + why if why else ""))]
    return got if isinstance(got, list) else [(got[0], name, got[1])] if got else []


# ------------------------------------------------------------------------------------------------ the queue
def _get(path):
    with service.urlopen(service.url() + path, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def _run(cores, label, *cmd, max_wait=0):
    """A real `loadcap run`, and the line that shows it. It needs the coordinator that is there: if that has gone, no other
    is started (LOADCAP_NO_START), and the job does not run without the queue (--strict)."""
    args = ["run", "--strict", "--cpu", "%d" % cores, "--ram", "0.1", "--label", label]
    args += (["--max-wait", "%g" % max_wait] if max_wait else []) + ["--"] + list(cmd)
    env = {k: v for k, v in service.server_env().items() if k not in NOT_OURS}
    env["LOADCAP_NO_START"] = "1"
    p = subprocess.Popen([sys.executable, "-m", "loadcap"] + args, cwd=service.home(), env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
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


def queue(say=print):
    """Two tiny jobs, the first of which asks for every core. -> (OK/NOTE/TODO, words)"""
    st = _get("/state")
    old = st["server"].get("version")
    if old != __version__:
        return TODO, "loadcap %s is still running, and %s is installed: %s" % (old, __version__, service.how_to_restart())
    busy = [l for l in _get("/leases") if l["backend"] == "mac"]
    if busy:        # (a job that asks for every core would hold up all that come after it)
        n = sum(l["status"] == "queued" for l in busy)
        return NOTE, "in use: %d running, %d waiting (`loadcap status`). To see two test jobs take turns, run " \
                     "`loadcap doctor` again when it is idle" % (len(busy) - n, n)
    cores = int(min(st["mac"]["cores"], st["settings"]["max_cpu_cores"] or st["mac"]["cores"]))
    first, line = _run(cores, "test job 1", *system.TEST_JOBS[0])
    second = None
    try:
        end, lease = time.monotonic() + ASK_WAIT_S, None
        while first.poll() is None and time.monotonic() < end and (lease or {}).get("status") != "granted":
            now = next((l for l in _get("/leases") if l["cpu_cores"] == cores and l["ram_gb"] == 0.1), lease)
            if now and not lease:
                end = time.monotonic() + GRANT_WAIT_S       # (longer in line, it would hold up real jobs)
            lease = now
            time.sleep(0.1)
        if first.poll() is None and (lease or {}).get("status") != "granted":
            if not lease:
                return TODO, "a test job did not ask for its turn within %d s" % ASK_WAIT_S
            return NOTE, "nothing can start at this moment, a build would wait too: %s" % lease["reason"]
        if first.poll() is not None:
            if first.returncode == run_max_wait.EX_NO_QUEUE:
                return TODO, GONE
            said = "".join(_lines(first, time.monotonic() + GRANT_WAIT_S)).strip()
            return TODO, "a test job did not run: %s" % (said or "exit code %d" % first.returncode)
        say("Two tiny jobs. The first asks for every core, so the second has to wait for it:")
        say(line)
        t0, waited, gave_up = time.monotonic(), False, ""
        second, line = _run(1, "test job 2", *system.TEST_JOBS[1], max_wait=SECOND_WAIT_S)
        say(line)
        end = t0 + ASK_WAIT_S + SECOND_WAIT_S
        for out in _lines(second, end):
            if "gave up after waiting" in out:
                gave_up = out.partition("; ")[2].strip() or "no reason given"
            if not gave_up:         # (what follows is advice for real commands)
                say("    " + out.rstrip())
            waited = waited or "queued" in out
        code = second.wait(max(0.1, end - time.monotonic()))
        if code == run_max_wait.EX_NO_QUEUE or code == run_max_wait.EX_GAVE_UP and not service.healthy():
            return TODO, GONE
        if code == run_max_wait.EX_GAVE_UP:
            return NOTE, "the second job waited, but could not start within %g s, a build would wait too: %s" % (SECOND_WAIT_S, gave_up)
        codes = (first.wait(max(0.1, end - time.monotonic())), code)
        if codes == (0, 0) and waited:
            return OK, "works: the second job waited %.0f s, until the first had ended" % (time.monotonic() - t0)
        if waited:
            return TODO, "the second job waited, but the test jobs ended with exit codes %d and %d" % codes
    except subprocess.TimeoutExpired:
        return TODO, "a test job did not end" if service.healthy() else GONE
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
    """Will Codex run this hook? hook: agent_hooks.installed(). config: the text of config.toml. Codex keeps there, per
    hooks.json and place in it, the hash of what the user has trusted. That format is Codex's own: another hash than ours
    can mean that the hook has changed, or that this Codex works it out differently.
    -> trusted, unsure (another hash, or ours under another file), untrusted or off"""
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


def for_shell_commands(matcher):
    """Does the agent call a hook with this matcher for its shell tool, Bash? A list of names, or a regular expression."""
    if matcher in (None, "", "*"):
        return True
    if re.match(r"[\w|, ]+$", str(matcher)):
        return "Bash" in re.split(r"[|, ]+", str(matcher))
    try:
        return bool(re.search(str(matcher), "Bash"))
    except re.error:
        return False


def plugin(name, config):
    """The loadcap plugin in an agent's settings: None (not there), "on", or what switches it off."""
    if name == "codex":
        tables = toml_tables(config)
        mine = [t for k, t in tables.items() if k.startswith('plugins."loadcap@')]      # (@ the marketplace it came from)
        if not mine:
            return None
        t = next((t for t in mine if not t.get("enabled", "").startswith("false")), mine[0])
        return "it is switched off in Codex" if t.get("enabled", "").startswith("false") else \
            "hooks are switched off in Codex" if _codex_hooks_off(tables) else "on"
    try:
        doc = json.loads(config)
        mine = [v for k, v in doc["enabledPlugins"].items() if k.startswith("loadcap@")]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not mine:
        return None
    return "it is switched off (/plugin in Claude Code)" if all(v is False for v in mine) else \
        '"disableAllHooks" in the settings turns its hook off' if doc.get("disableAllHooks") is True else "on"


def _why_left_alone():
    """The hook had no answer. It never says why (the agent would show that at every command): ask its parts."""
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("loadcap_hook", agent_hooks.SCRIPT)
    hook = module_from_spec(spec)
    spec.loader.exec_module(hook)
    if not hook.find_loadcap():
        return "it finds no `loadcap` command. Install loadcap with Homebrew, pipx or uv, or put the folder of the command on the PATH"
    if not hook.lease_size(4, 2, _get("/settings")):
        return "a build of 4 cores and 2 GB can never start here (RAM headroom, caps, or jobs switched off in the settings)"
    return "it left a heavy command (`%s`) as it was" % SAMPLE


def try_hook(command):
    """Start the hook as the agent does, with a heavy command. -> (what it makes of the command or "", why not)"""
    env = {k: v for k, v in os.environ.items() if k not in NOT_OURS and
           (not k.startswith("CLAUDE_CODE_"))}      # (these can say that nobody is there to answer a prompt)
    with tempfile.TemporaryDirectory() as d:
        prog = os.path.join(d, SAMPLE.split()[0])       # (the hook leaves programs alone that are not there)
        with open(prog, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(prog, 0o755)
        env["PATH"] = d + os.pathsep + env.get("PATH", "")
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": SAMPLE}, "cwd": d,
                 "permission_mode": "default"}
        try:
            r = subprocess.run(["sh", "-c", command], input=json.dumps(event), env=env, cwd=d, capture_output=True, text=True,
                               timeout=15)
            new = json.loads(r.stdout)["hookSpecificOutput"]["updatedInput"]["command"] if r.stdout.strip() else ""
            if not new:
                return "", _why_left_alone()
            exe = shlex.split(new)[0]
            if subprocess.run([exe, "--version"], env=env, cwd=d, capture_output=True, timeout=30).returncode:
                return "", "it uses %s, which does not start" % exe
            return new, ""
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as e:
            return "", "it failed: %s" % e


def _read(path):
    if os.path.exists(path) and not os.path.isfile(path):       # (a pipe would keep us waiting; a link to a file is fine)
        raise ValueError("%s is not a file" % path)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:       # (what is looked for is plain ASCII)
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
    folder = agents.config_dir(name)
    rules = _read(agents.target_path(name))
    has_rules, has_hooks = agents.BEGIN in rules, name in agent_hooks.AGENTS and not system.refuse("hooks")
    config = _read(os.path.join(folder, "config.toml" if name == "codex" else "settings.json")) if has_hooks else ""
    try:
        hook = agent_hooks.installed(name) if has_hooks else None
    except agent_hooks.HookFileError as e:
        return TODO, str(e)
    has = plugin(name, config)
    if not has_rules and hook is None:
        if has == "on":
            return NOTE, "has the loadcap plugin; its hook is not tried here (/hooks in %s lists it)" % NAMES[name]
        if has:
            return NOTE, "has the loadcap plugin, but %s" % has
        if name == "gemini" and os.path.isdir(agents.extension_dir()):
            return NOTE, "has the loadcap extension; its hook is not tried here"
        if not os.path.isdir(folder):
            return None
        return NOTE, "does not know about loadcap yet: loadcap agents install --%s%s" % (name, " --hooks" if has_hooks else "")
    again = "loadcap agents install --%s%s" % (name, " --hooks" if hook else "")
    if has_rules and agents.block().strip() not in rules:
        if name == "gemini" and os.path.isdir(agents.extension_dir()):      # (install adds nothing next to the extension)
            again = "loadcap agents uninstall --gemini (the loadcap extension has them too)"
        return TODO, "has the rules of another loadcap version or port: %s" % again
    if hook is None:
        return OK, "its instructions have loadcap's rules%s" % ("; the hook, which catches builds the agent forgets to queue, is not installed (%s --hooks)"
                                        % again if has_hooks and has != "on" else "")
    if os.environ.get("LOADCAP_HOOK", "").lower() in ("0", "off", "no", "false"):
        return TODO, "the hook is switched off by LOADCAP_HOOK=%s in this shell" % os.environ["LOADCAP_HOOK"]
    if hook["handler"].get("command") != agent_hooks.hook_command(name, hook["depth"]):
        return TODO, "the hook is of another loadcap version or installation: %s" % again
    if not for_shell_commands(hook["matcher"]):
        return TODO, 'the hook is set to run for "%s", not for shell commands: set its "matcher" to "Bash" in %s' % (
            hook["matcher"], hook["path"])
    new, why = try_hook(hook["handler"]["command"]) if up else ("", "")
    works = "the hook works" if up else "the hook is installed"
    if up and not new:
        return TODO, "the hook does nothing: %s" % why
    if name == "claude" and _off_in_claude(config):
        return TODO, "%s, but \"disableAllHooks\" in %s turns it off" % (works, os.path.join(folder, "settings.json"))
    trust = codex_trust(hook, config) if name == "codex" else "trusted"
    if trust == "off":
        return TODO, "%s, but it is switched off in Codex (/hooks, or [features] in %s)" % (works, os.path.join(folder, "config.toml"))
    if trust == "unsure":
        return TODO, works + ", but loadcap can't confirm that Codex trusts it: it has changed since you trusted it, or this " \
                     "version of Codex records that differently. Look under /hooks in Codex and trust it if it asks; if it is " \
                     "trusted there, it runs, and you can ignore this line"
    if trust != "trusted":
        return TODO, works + ", but Codex skips it until you trust it: start codex, choose to trust the hook, then run " \
                     "`loadcap doctor` again"
    if not up:
        return NOTE, "%s. It can only be tried while loadcap runs" % works
    return OK, "ready: %sthe hook that queues heavy commands works%s" % (
        "its instructions have loadcap's rules, and " if has_rules else "", " and is trusted" if name == "codex" else "")


def agent_lines(up=True):
    """[(state, name, words), ...] of all agents that are there."""
    return [ln for n in agents.TARGETS for ln in guarded(NAMES[n], lambda: agent(n, up))] or [
        (NOTE, "agents", "found no settings of Codex, Claude Code or Gemini CLI for this user")]


def queue_line(say):
    try:
        return queue(say)
    except Exception as e:          # (whatever it is: a queue that could not be tried is not one that works)
        if isinstance(e, OSError) and not service.healthy():
            return TODO, GONE
        return TODO, "the coordinator at %s does not answer as it should: %s" % (service.url(), " ".join(str(e).split())[:200])


# ------------------------------------------------------------------------------------------------ for `loadcap init`
def new_sessions(lines):
    """What to say below the lines of the agents, or None."""
    return "Agent sessions that are already open don't know about new rules and hooks: start a new one." if any(
        ln[0] == OK for ln in lines) else None


def show(say=print):
    """The queue and the agents. `loadcap doctor` has the whole list (doctor.py)."""
    for ln in guarded("queue", lambda: queue_line(say)):
        say(line(*ln))
    found = agent_lines()
    for ln in found:
        say(line(*ln))
    if new_sessions(found):
        say(new_sessions(found))
