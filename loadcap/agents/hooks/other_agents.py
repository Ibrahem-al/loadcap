"""`loadcap hook NAME`: heavy shell commands of the agents in FILES go through `loadcap run`.

    loadcap hook cline       # the agent's own hook JSON on stdin; its answer, or nothing, on stdout (most of them)
    loadcap hook opencode    # {"command": ..., "cwd": ..., "rules": [patterns of the user]} -> {"command": ...}, or nothing (kilo too)
    loadcap hook pi          # {"command": ..., "cwd": ..., "timeout": seconds, if the call has one} -> the same

pre_tool_use.py does the work, and agent_rules.py finds the user's permission rules. The small
files that call this are next to it (FILES; `loadcap hook cline --file` prints them, --write saves them). Fails open like pre_tool_use.py: any error means no
output, and the command runs as it was. macOS and Linux only: cli.py refuses it on Windows ("hook_command").
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_rules  # noqa: E402
import pre_tool_use as hook  # noqa: E402  (first: see _bytecode_of_apple())
import heavy_programs  # noqa: E402
sys.path.pop(0)

# Cline's CLI ends every command after 30 seconds, also one that still waits, and then says only "timed out". So give up
# before that: the agent reads why, and the same command gets its place in the queue back when it is run again.
CLINE_WAIT = "--max-wait 20 "
# So Cline tells its model to run long commands in the background, with the output in a file. `cargo build > log 2>&1 &` is
# one command (`;` or a new line would leave a part of it in the foreground), and only an `echo` may come behind it.
BACKGROUND = re.compile(r"([^;\n]*[^;\n&|<>\\\s])(\s*&(?:\s*echo\s[^;&|<>\n]*)?\s*)")
# Copilot asks (and with -p refuses, also with --allow-all-tools) when a command names a file outside the project, such as
# /home/me/.local/bin/loadcap. So it gets the bare name, and only when its own PATH has it: that is PATH without what copilot.json adds.
COPILOT_ADDS = ":%s/.local/bin:/opt/homebrew/bin:/usr/local/bin:/opt/local/bin"
# What Crush asks about by itself, or refuses with --yolo, and loadcap would queue (1.2.1): it would not see it behind `loadcap run`.
# (`env PATH=...` and /usr/bin/nice: there it cannot tell which program will run.)
CRUSH_ASKS = [re.compile(r"(cargo|go)\s(.*\s)?(install|--?exec)\b.*|(env|nice)\s+-.*|\S*/(env|nice|nohup|timeout)\s.*"
                         r"|env\s(.*\s)?[\"']?(?i:PATH|PATHEXT)=.*", re.S)]
# Cursor deletes `/* ... */` and `// ...` from its hooks.json before it reads it, also inside a text. As \u002a they stay.
COMMENT_SIGNS = re.compile(r"(?<=/)[*/]|\*(?=/)")
FILES = {               # (the names are also in cli.py; each has a function here that answers its agent; text() fills in the blanks)
    "antigravity": "antigravity.json",
    "cline": "cline.sh",
    "copilot": "copilot.json",
    "crush": "crush.sh",
    "cursor": "cursor.json",
    "kilo": "kilo.js",
    "opencode": "opencode.js",
    "pi": "pi.js",
    "qwen": "qwen-extension.json",
}


def _part(name):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), encoding="utf-8") as f:
        return f.read()


def text(agent):
    """The agent's file, complete: `@...@` in it stands for what several of them have in common, above all how they find loadcap."""
    find = _part("find_loadcap.sh").rstrip("\n")
    # (in a JSON file the same has to be one line)
    line = " ".join(s.strip() + ("" if s.endswith(("{", " do")) else ";") for s in find.splitlines())
    run = line + ' PATH="$PATH%s" PYTHONPATH= PYTHONHOME= "$l" hook %s 2>/dev/null; exit 0' % (
        COPILOT_ADDS % "$HOME", agent)
    run = json.dumps(run)[1:-1]
    if agent == "cursor":
        run = COMMENT_SIGNS.sub(lambda m: "\\u%04x" % ord(m.group()), run)
    return re.sub(r"@QUEUED (.+)@\n", lambda m: _part("queued.js").replace("@AGENT@", agent).replace("@MORE@", m.group(1)),
                  _part(FILES[agent]).replace("@RUN@", run).replace("@FIND@", find))


def cursor_cut(old):
    """Has the hooks.json of Cursor loadcap's line as 0.6.0 to 0.7.0 saved it? Cursor cuts it at the comment signs, and then
    refuses every command of the agent, with "syntax error"."""
    return any("hook cursor" in line and COMMENT_SIGNS.search(line) for line in old.splitlines())


def _only_cut(agent, old):
    """Such a file with nothing else in it: write() may replace it, and remove() delete it."""
    if agent != "cursor" or not cursor_cut(old):
        return False
    try:
        found, new = json.loads(old), json.loads(text(agent))
        found["hooks"]["preToolUse"][0]["command"] = new["hooks"]["preToolUse"][0]["command"]
    except (ValueError, LookupError, TypeError):
        return False
    return found == new


def place(agent):
    """Where the agent looks for its file."""
    env, home, home_of = os.environ, os.path.expanduser("~"), agent_rules.home_of
    config = env.get(agent.upper() + "_CONFIG_DIR") or os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), agent)
    pi = os.path.abspath(os.path.expanduser(env.get("PI_CODING_AGENT_DIR") or os.path.join("~", ".pi", "agent")))
    return os.path.join(*{
        "antigravity": (home, ".gemini", "config", "hooks.json"),       # (the app, the CLI and the IDE read the same file)
        "cline": (home_of("cline"), "hooks", "PreToolUse.sh"),
        "copilot": (home_of("copilot"), "hooks", "loadcap.json"),
        "crush": (agent_rules.crush_home(), "plugins", "loadcap.sh"),
        "cursor": (home, ".cursor", "hooks.json"),                      # (one file for all hooks, wherever the settings are)
        "pi": (pi, "extensions", "zz-loadcap.js"),
        "qwen": (agent_rules.qwen_home(), "extensions", "loadcap", "qwen-extension.json"),
    }.get(agent, (config, "plugins", "loadcap.js")))


def write(agent):
    """Save the agent's file, but never over another one."""
    path, new = place(agent), text(agent)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        f = open(path, "x", encoding="utf-8")
        try:
            with f:
                f.write(new)
        except BaseException:           # (a full disk: the agent would load half a file, and the next --write not change it)
            os.unlink(path)
            raise
        # (Qwen Code would complain about an extension folder that is empty)
        print("wrote %s (to undo: delete %s)" % (path, "the folder " + os.path.dirname(path) if agent == "qwen" else "it"))
    except FileExistsError:
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
            if _only_cut(agent, old):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(new)
                print("renewed %s: with the one of an older loadcap, Cursor refused every command" % path)
                return 0
        except (OSError, ValueError):
            old = None
        if agent == "cursor" and cursor_cut(old or ""):
            print("%s was not changed, as it has more in it than loadcap's hook. But Cursor refuses every command because of loadcap's line there: "
                  "replace that line, the one with `hook cursor`, with the one that `loadcap hook cursor --file` prints" % path, file=sys.stderr)
            return 1
        if old != new:
            print("%s is there already and was not changed. `loadcap hook %s --file` prints loadcap's" % (path, agent), file=sys.stderr)
            return 1
        print("%s is there already" % path)
    except OSError as e:
        print("could not write %s: %s" % (path, e.strerror), file=sys.stderr)
        return 1
    return 0


def remove():
    """For `loadcap agents uninstall --all`: delete the files that are still as write() saved them, and the folders that are empty
    then. -> what was deleted. (Another one may have hooks of the user's own: left() names it.)"""
    gone, home = [], os.path.expanduser("~")
    for agent in FILES:
        path = place(agent)
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
            if os.path.islink(path) or (old != text(agent) and not _only_cut(agent, old)):
                continue
            os.unlink(path)
            gone.append(path)
            folder = os.path.dirname(path)
            # (one that a variable names stays, and ~/.config)
            while folder.startswith(os.path.join(home, "")) and folder != os.path.join(home, ".config") and folder not in os.environ.values():
                os.rmdir(folder)
                folder = os.path.dirname(folder)
        except (OSError, ValueError):       # (not there, not empty)
            pass
    return gone


def left():
    """For `loadcap agents uninstall --all` and `loadcap uninstall`: a line about the files that stay, or None. (remove() leaves those
    that were changed or are of another version: the user's own hooks may be in there too.)"""
    found = []
    for path in map(place, FILES):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                if "loadcap" in f.read():
                    found.append(os.path.dirname(path) if path.endswith("qwen-extension.json") else path)
        except OSError:
            pass
    return "Delete what `loadcap hook` saved (if it has hooks of your own, only loadcap's): %s" % ", ".join(found) if found else None


def _settings_once():
    """The coordinator's settings, asked for at most once per event, also when that fails: a busy coordinator may take
    seconds to answer, and all commands of the event share the 5 seconds of main()."""
    got = []

    def settings():
        if not got:
            got.append(None)
            got[0] = hook.settings_started()
        return got[0]
    return settings


def _rewrite(command, cwd, agent, settings, rules=(), options=""):
    """The command as it is to run: the new one, or the same. An error in one command does not touch the others."""
    rules = [hook.pattern_rule(r) for r in rules]
    hook.RULES[agent] = lambda _cwd, queued=False: [r for r in rules if (hook.behind_loadcap(r) is not None) == queued]
    try:
        return hook.rewrite(command, cwd, agent, options=options, settings=settings) or command
    except Exception:
        return command


def _limit_own(command, wait):
    """The same limit for a `loadcap run` that the agent wrote itself, as the rules ask it to: ended by Cline while it waits,
    it would say nothing and lose its place. One with a --max-wait keeps that."""
    try:
        for c in reversed(hook.parse(command)):
            words = [w.text for w in c.words]
            if words[1:2] == ["run"] and os.path.basename(words[0]) == "loadcap" and not any(
                    w.startswith("--max-wait") for w in words[:words.index("--") if "--" in words else None]):
                command = command[:c.words[1].end] + " " + wait.strip() + command[c.words[1].end:]
    except hook.UNREADABLE:
        pass
    return command


def _cline_command(command, cwd, settings, wait):
    """In the background nothing ends it after 30 seconds: then it waits for as long as it takes, and says so in its log.
    (What stands in front of the `&` has to be readable by itself, or it stays as it is: so the `&` is in no quotes.)"""
    background = BACKGROUND.fullmatch(command)
    if not background:
        return _limit_own(_rewrite(command, cwd, "cline", settings, options=wait), wait) if wait else _rewrite(command, cwd, "cline", settings)
    front, rest = background.groups()
    new = _rewrite(front, cwd, "cline", settings)
    return command if new == front else new.replace("loadcap run -q ", "loadcap run ") + rest


def cline(event):
    """`run_commands` has a list of commands. (Cline has no rules for single commands that a new form could miss.)"""
    call = event.get("tool_call") or {}
    tool_input = call.get("input")
    if call.get("name") != "run_commands" or not isinstance(tool_input, dict) or not isinstance(tool_input.get("commands"), list):
        return None
    cwd = (event.get("workspaceRoots") or [None])[0]
    wait = "" if os.environ.get("LOADCAP_MAX_WAIT") else CLINE_WAIT
    old, settings = tool_input["commands"], _settings_once()
    new = [_cline_command(c, cwd, settings, wait) if isinstance(c, str) else c for c in old]
    return {"overrideInput": dict(tool_input, commands=new)} if new != old else None


def _unless_ruled(command, cwd, agent, find_rules):
    """The new command, or None: also when one of the user's rules names the heavy command or the whole line. Behind
    `loadcap run` a "deny" would not match any more, and an "allow" would turn into a question."""
    settings = _settings_once()
    # (as if a rule named it behind `loadcap run`: only then a "never" in the project's .loadcap.json doesn't end this here)
    if _rewrite(command, cwd, agent, settings, ["loadcap run " + command]) == command:
        return None                         # (most commands: then nobody has to look for rules)
    rules = [r for r in find_rules() if not isinstance(r, str) or r.strip("* ")]
    new = _rewrite(command, cwd, agent, settings, rules)
    return new if new != command else None


def _shell_call(event, tool, name="tool_name", given="tool_input"):
    """What the agent gives its shell tool in this event, or None: another tool, or no command."""
    args = event.get(given)
    return args if event.get(name) == tool and isinstance(args, dict) and isinstance(args.get("command"), str) else None


def antigravity(event):
    """PreToolUse. Antigravity checks its rules with the new command, after this; no "decision" leaves them in force. (Its
    commands go on in the background when they take long, so waiting needs no limit.)"""
    call = event.get("toolCall") or {}
    args = call.get("args")
    if call.get("name") != "run_command" or not isinstance(args, dict) or not isinstance(args.get("CommandLine"), str) or args.get("IsDaemon"):
        return None
    command, cwd = args["CommandLine"], event.get("cwd") or None
    new = _unless_ruled(command, cwd, "antigravity", agent_rules.antigravity)
    return {"overwrite": {"CommandLine": new}} if new else None


def opencode(event, agent="opencode"):
    new = _unless_ruled(event["command"], event.get("cwd"), agent, lambda: event.get("rules") or ())
    return {"command": new} if new else None


# What Kilo Code runs without a question by rules of its own, which are in no settings file (7.11.3): `tsc`, and what stands next to it.
KILO_ALLOWS = {"tsc", "cat", "cp", "cut", "date", "echo", "grep", "head", "ls", "mkdir", "mv", "pwd", "sort", "tail", "touch", "wc"}


def kilo(event):
    """"defaults": Kilo's own rules are in force. Behind `loadcap run` it would ask about `tsc`, and `kilo run` refuses then."""
    new = opencode(event, "kilo")
    if new and event.get("defaults") and all(c.words[0].text in KILO_ALLOWS | {"cd"} for c in hook.parse(event["command"]) if c.words):
        return None
    return new


def pi(event):
    """Pi has no permission rules. It ends a command only when the model asked for a time limit, and waiting counts there: so
    give up after half of it, and the agent reads why."""
    command, limit = event["command"], event.get("timeout")
    wait = "--max-wait %d " % max(1, limit // 2) if limit and not os.environ.get("LOADCAP_MAX_WAIT") else ""
    new = _rewrite(command, event.get("cwd"), "pi", _settings_once(), options=wait)
    return {"command": new} if new != command else None


def crush(event):
    """PreToolUse. No "decision": "allow" would skip Crush's question. Crush looks at the new command after this. (Its commands
    go on in the background when they take long, so waiting needs no limit.)"""
    args = _shell_call(event, "bash")
    if not args:
        return None
    cwd = event.get("cwd") or "/"
    new = _unless_ruled(args["command"], os.path.join(cwd, args.get("working_dir") or ""), "crush", lambda: CRUSH_ASKS + agent_rules.crush(cwd))
    return {"updated_input": {"command": new}} if new else None        # (Crush keeps the other fields)


def copilot(event):
    """preToolUse. No "permissionDecision": "allow" would skip Copilot's question. Its own rules are checked with the new
    command, after this."""
    args = _shell_call(event, "bash", name="toolName", given="toolArgs")
    if not args:
        return None
    exe, path = hook.find_loadcap(), os.environ.get("PATH", "")
    added = COPILOT_ADDS % os.environ.get("HOME", "")
    own = path[:-len(added)] if path.endswith(added) else path
    if not exe or hook._which("loadcap", own.split(os.pathsep)) != exe:
        return None
    cwd = event.get("cwd") or None
    new = _unless_ruled(args["command"], cwd, "copilot", lambda: agent_rules.copilot(cwd or "/"))
    return {"modifiedArgs": dict(args, command=new.replace(hook.quote(exe) + " run ", "loadcap run "))} if new else None


def cursor(event):
    """preToolUse, of the desktop app and of `cursor-agent`. Both check their rules with the new command, after this. The folder
    may be empty: then it is the one of the workspace, as far as anybody can tell."""
    args = _shell_call(event, "Shell")
    if not args:
        return None
    workspace = event.get("cwd") or (event.get("workspace_roots") or [None])[0]
    cwd = args.get("cwd") or args.get("working_directory") or workspace
    project = workspace or cwd
    new = _unless_ruled(args["command"], cwd, "cursor", lambda: agent_rules.cursor(project or "/"))
    return {"updated_input": dict(args, command=new)} if new else None


def qwen(event):
    """PreToolUse. Qwen Code checks its rules with the new command, after this."""
    heavy_programs.TERMINAL = True          # (it gives its commands one, unless started with a single question: tools.shell)
    args = _shell_call(event, "run_shell_command")
    if not args:
        return None
    cwd = args.get("directory") or event.get("cwd") or None
    new = _unless_ruled(args["command"], cwd, "qwen", lambda: agent_rules.qwen(event.get("cwd") or cwd or "/"))
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": dict(args, command=new)}} if new else None


def main(agent):
    hook.respond(globals()[agent])
    return 0
