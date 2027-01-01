"""`loadcap agents install --hooks`: adds the hook that wraps heavy commands to Codex CLI and Claude Code.

Both agents read hooks from a JSON file with the same shape ({"hooks": {"PreToolUse": [group, ...]}}):
$CODEX_HOME/hooks.json and settings.json in Claude Code's config folder. JSON has no comments, so the marker
is a shell comment at the end of our hook's command, `# loadcap:hook:N`. N says how much around the hook is
ours too: 0 nothing, 1 the PreToolUse list, 2 also the "hooks" object, 3 also the file.

On Windows the marker is the last argument, `loadcap:hook:N`, which the script ignores. Claude Code starts Python there itself
with a list of arguments. Codex gives the line to PowerShell, or to cmd: windows_line() is one that starts the same program in both.

The file is edited as text, never parsed and written back, so what other people wrote in it keeps its exact
bytes, and uninstall gives back the file as it was. A backup is written first (as in agents.py).
"""
import json
import os
import re
import shlex
import sys

from . import agents, service, system

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "agents", "hooks", "pre_tool_use.py")
MARKER = "loadcap:hook:"
AGENTS = ("codex", "claude")
# What Codex calls the hook where it asks for trust ("Unnamed hook" without it), and shows if it takes longer than 0.3 s. Up to 0.7.1 there
# was none. A hook without it stays as it is (is_current()): a changed one has to be trusted again.
TITLE = "loadcap: queue for heavy commands"
# Windows: -I keeps the current folder off the import path. A missing script must not be exit code 2 there either: that blocks
_START = "import sys, os; p = sys.argv.pop(1); sys.path.insert(0, os.path.dirname(p)); " \
         "os.path.isfile(p) and __import__('pre_tool_use').main(sys.argv)"
_WS = re.compile(r"[ \t\r\n]*")
_decode = json.JSONDecoder().raw_decode


class HookFileError(Exception):
    """The agent's file is not something this module can edit safely; it was left as it is."""


def hook_path(name):
    return os.path.join(agents.config_dir(name), "hooks.json" if name == "codex" else "settings.json")


def hook_command(name, depth):
    """Always exits 0: when loadcap has been removed (a missing Python script is exit status 2, which both
    agents read as "block the command") and when the hook itself fails."""
    script = shlex.quote(service.stable_path(SCRIPT))
    # Claude Code's line exits before the comment in any case: Cursor runs the hooks of this file too, and its app can put
    # the event behind the line as a heredoc. The comment hides the `<<`, so the shell would go on and run the event itself.
    # (Codex's line stays as it is: a changed one has to be trusted again.)
    end = "; exit 0" if name == "claude" else " || exit 0"
    return "test -f %s && %s -S -E %s %s 2>/dev/null%s # %s%d" % (
        script, shlex.quote(service.stable_path(sys.executable)), script, name, end, MARKER, depth)


def windows_line(argv):
    """One line that starts a program in cmd and in PowerShell (cmd by its full path: a project may have a cmd.exe in the PATH).
    A path with a space needs quotes, and PowerShell starts such a path only after an `&`, which cmd doesn't take there; both
    can start cmd. (`call`: cmd drops the first quote otherwise.)"""
    if not re.match(r"[\w.:\\-]+$", system.CMD_EXE):
        raise HookFileError("the path %s has a character that cmd or PowerShell would change" % system.CMD_EXE)
    for a in argv:
        if a != _START and not re.match(r"[\w .:\\/()+~@#'-]+$", a):
            raise HookFileError("the path %s has a character that cmd or PowerShell would change" % a)
    return system.CMD_EXE + " /d /c call " + " ".join('"%s"' % a if re.search(r"[^\w.:\\/-]", a) else a for a in argv)


def tools(name):
    """What the agent calls the tools that the hook is for. Claude Code has two on Windows, or only one of them: Bash is Git Bash there."""
    return ("PowerShell", "Bash") if system.WINDOWS and name == "claude" else ("Bash",)


def handler(name, depth):
    title = {"statusMessage": TITLE} if name == "codex" else {}
    if not system.WINDOWS:
        return dict({"type": "command", "command": hook_command(name, depth), "timeout": 10}, **title)
    args = ["-I", "-S", "-c", _START, SCRIPT, name, MARKER + str(depth)]
    if name == "codex":         # (three programs start one after the other, on a machine that may be busy)
        return dict({"type": "command", "command": windows_line([sys.executable] + args), "timeout": 30}, **title)
    return {"type": "command", "command": sys.executable, "args": args, "timeout": 10, "onFailure": "continue"}


def is_current(name, there, depth):
    """Is this handler from an agent's file the one that this installation would write? (Settings around it may differ.)"""
    ours = handler(name, depth)
    return all(there.get(k) == ours.get(k) for k in ("command", "args"))


def group(name, depth):
    # Claude Code calls a hook for "Bash" for its Monitor tool too, names the tool Bash there and ignores the changed command.
    # Only with Monitor in the matcher does the hook see which one it is, and says nothing about waiting.
    return {"matcher": "|".join(("Bash", "Monitor") + tools(name)[:-1]) if name == "claude" else "Bash", "hooks": [handler(name, depth)]}


def _mark(h):
    """How much around a handler is ours (see above), or None: it is not our hook."""
    if not isinstance(h, dict):
        return None
    words = isinstance(h.get("args"), list) and h["args"] or str(h.get("command", "")).split(" ")
    m = re.match(MARKER + "([0-3])$", str(words[-1]))
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------------------- JSON as text, with positions
def _skip(text, i):
    return _WS.match(text, i).end()


def _items(text, start):
    """The members of the object or array at text[start]: [(key or None, start, value start, end)]."""
    out, is_obj = [], text[start] == "{"
    i = _skip(text, start + 1)
    while text[i] not in "}]":
        key, begin = None, i
        if is_obj:
            key, i = _decode(text, i)
            i = _skip(text, _skip(text, i) + 1)         # over the colon
        value = i
        _, i = _decode(text, i)
        out.append((key, begin, value, i))
        i = _skip(text, i)
        if text[i] == ",":
            i = _skip(text, i + 1)
    return out


def _member(text, start, key):
    """Where the value of key starts in the object at text[start] (the last one wins, as in a parser), or None."""
    return next((v for k, _, v, _ in reversed(_items(text, start)) if k == key), None)


def _indent_of(text, pos):
    line = text[text.rfind("\n", 0, pos) + 1:pos]
    return line[:len(line) - len(line.lstrip(" \t"))]


def _unit(text):
    m = re.search(r"\n([ \t]+)\S", text)
    return m.group(1) if m else "  "


def _dump(text, value, ind):
    """value as JSON, indented as the rest of the text is, from the second line on by ind too."""
    unit = _unit(text)
    return json.dumps(value, indent=unit if "\t" in unit else len(unit), ensure_ascii=False).replace("\n", "\n" + ind)


def _add(text, start, key, value):
    """Append a member to the container at text[start]."""
    items = _items(text, start)
    ind = _indent_of(text, items[-1][1] if items and "\n" in text[start:items[-1][1]] else start)
    if not (items and "\n" in text[start:items[-1][1]]):
        ind += _unit(text)
    new = "\n" + ind + ("%s: " % json.dumps(key) if key else "") + _dump(text, value, ind)
    if items:
        end = items[-1][3]
        return text[:end] + "," + new + text[end:]
    return text[:start + 1] + new + text[start + 1:]


def _drop(text, start, index):
    """Remove member number index from the container at text[start]: the exact reverse of _add for the last one."""
    items = _items(text, start)
    if index > 0:
        return text[:items[index - 1][3]] + text[items[index][3]:]
    if len(items) > 1:
        return text[:items[0][1]] + text[items[1][1]:]
    return text[:start + 1] + text[items[0][3]:]


def _root(text, path):
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise HookFileError("%s is not valid JSON (%s)" % (path, e))
    hooks = doc.get("hooks", {}) if isinstance(doc, dict) else None
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse", []), list):
        raise HookFileError("%s does not have the expected shape" % path)
    return _skip(text, 0)


def _add_hook(text, name, path):
    """text with the hook added, creating what is missing around it."""
    root = _root(text, path)
    hooks = _member(text, root, "hooks")
    if hooks is None:
        return _add(text, root, "hooks", {"PreToolUse": [group(name, 2)]})
    events = _member(text, hooks, "PreToolUse")
    if events is None:
        return _add(text, hooks, "PreToolUse", [group(name, 1)])
    return _add(text, events, None, group(name, 0))


def _find(text, path):
    """Our first hook: (group index, handler index, handlers in that group, depth), or None."""
    root = _root(text, path)
    hooks = _member(text, root, "hooks")
    events = None if hooks is None else _member(text, hooks, "PreToolUse")
    if events is None:
        return None
    for gi, (_, _, v, end) in enumerate(_items(text, events)):
        handlers = _decode(text, v)[0]
        handlers = handlers.get("hooks") if isinstance(handlers, dict) else None
        for hi, h in enumerate(handlers if isinstance(handlers, list) else []):
            depth = _mark(h)
            if depth is not None:
                return gi, hi, len(handlers), depth
    return None


def _update_hook(text, name, path):
    """text with the current hook at the place of ours. The others may not move: Codex trusts a hook by its position."""
    gi, hi, count, depth = _find(text, path)
    hooks = _member(text, _root(text, path), "hooks")
    grp = _items(text, _member(text, hooks, "PreToolUse"))[gi][2]
    _, _, start, end = _items(text, _member(text, grp, "hooks"))[hi]
    if not is_current(name, _decode(text, start)[0], depth):        # (settings around it may differ)
        text = text[:start] + _dump(text, handler(name, depth), _indent_of(text, start)) + text[end:]
    at = _member(text, grp, "matcher")
    if count == 1 and at is not None and _decode(text, at)[0] in ("Bash", "Bash|Monitor", "PowerShell", "Bash|Monitor|PowerShell"):     # (from another version or system)
        text = text[:at] + json.dumps(group(name, depth)["matcher"]) + text[_decode(text, at)[1]:]
    return text


def _remove_hook(text, path):
    """text without the hook, or None when nothing but what we created is left (delete the file)."""
    while True:
        found = _find(text, path)
        if not found:
            return text
        gi, hi, count, depth = found
        root = _root(text, path)
        hooks = _member(text, root, "hooks")
        events = _member(text, hooks, "PreToolUse")
        if count > 1:                       # someone added a hook of their own to our group: keep theirs
            grp = _items(text, events)[gi][2]
            text = _drop(text, _member(text, grp, "hooks"), hi)
            continue
        text = _drop(text, events, gi)
        for level, key in ((1, "PreToolUse"), (2, "hooks")):
            holder = hooks if level == 1 else root
            at = _member(text, holder, key)
            if depth < level or _items(text, at):
                break
            text = _drop(text, holder, [k for k, _, _, _ in _items(text, holder)].index(key))
        else:
            if depth == 3 and not _items(text, root):
                return None


# --------------------------------------------------------------------------------------------- the files
def _read(path):
    if os.path.exists(path) and not os.path.isfile(path):       # (a pipe would keep us waiting)
        raise HookFileError("%s is not a file" % path)
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise HookFileError("cannot read %s (%s)" % (path, e))


def _write(path, text):
    agents._write(path, text, 0o600, newline="")        # (settings can hold secrets)


def installed(name):
    """Our hook as it is in the agent's file: {path, group, index, depth, matcher, handler}, or None."""
    path = hook_path(name)
    text = _read(path)
    found = _find(text, path) if text and text.strip() else None
    if not found:
        return None
    gi, hi, _, depth = found
    g = json.loads(text)["hooks"]["PreToolUse"][gi]
    return {"path": path, "group": gi, "index": hi, "depth": depth, "matcher": g.get("matcher"), "handler": g["hooks"][hi]}


def moved(name):
    """Codex's config.toml, when our hook is in there: Codex reads hooks from both files, and some programs (Emdash) move all of
    them over and delete hooks.json. None otherwise. loadcap doesn't edit that file."""
    path = os.path.join(os.path.dirname(hook_path(name)), "config.toml")
    try:
        return path if name == "codex" and MARKER in (_read(path) or "") else None
    except HookFileError:
        return None


def obstacle(name):
    """Why install() could not add the hook, with the file, or None: it is empty, not valid JSON, read-only, or holds
    something else."""
    path = hook_path(name)
    try:
        handler(name, 0)
        old = _read(path)
        return agents.read_only(path) if not _elsewhere(name, old, path) and _with_hook(old, name, path) else None
    except HookFileError as e:
        return str(e)
    except ValueError as e:
        return "%s cannot be changed (%s)" % (path, e)


def _with_hook(old, name, path):
    """The file's text (or None) with the current hook in it, or None when it is in there already."""
    found = _find(old, path) if old and old.strip() else None
    if old is None:
        new = json.dumps({"hooks": {"PreToolUse": [group(name, 3)]}}, indent=2, ensure_ascii=False) + "\n"
    elif not old.strip():
        raise HookFileError("%s is empty; delete it or make it {}" % path)
    elif found:
        new = _update_hook(old, name, path)
        if new == old:
            return None
    else:
        new = _add_hook(old, name, path)
    json.loads(new)                         # never write something the agent cannot read
    return new


def _elsewhere(name, old, path):
    """moved(), when the hook is only there: with a second copy, Codex would warn at every start."""
    return None if old and old.strip() and _find(old, path) else moved(name)


def install(name, say=print):
    """-> 'added' | 'updated' | 'unchanged' | 'elsewhere' (see _elsewhere())."""
    path = hook_path(name)
    old = _read(path)
    also = _elsewhere(name, old, path)
    if also:
        say("%s: another program has put the loadcap hook into %s, so none was added to %s" % (name, also, path))
        ours = handler(name, 0)["command"].split(MARKER)[0]
        if not any(t in _read(also) for t in (ours, json.dumps(ours, ensure_ascii=False)[1:-1], json.dumps(ours)[1:-1])):
            say("  That one is of another loadcap version or installation: delete its [[hooks.PreToolUse]] part there and run this again")
        return "elsewhere"
    new = _with_hook(old, name, path)
    if new is None:
        say("%s: %s already has the current loadcap hook (unchanged)" % (name, path))
        return "unchanged"
    what = "updated" if old and _find(old, path) else "added"
    say("%s: %s the loadcap hook (runs before each shell command) in %s" % (name, what, path))
    agents._backup(path, say)
    _write(path, new)
    return what


def renew():
    """After an upgrade that brought another Python, lib/python3.X in the hook's path is gone, and the hook lets every command
    pass without a word. `loadcap init` writes such a hook anew; one whose script is there may belong to another installation.
    (On Windows no Python version is in the path. There 0.6.1 and older left Claude Code's commands in Git Bash alone.)"""
    for name in AGENTS:
        try:
            there = installed(name)
            if system.WINDOWS:
                if there and there["matcher"] == "PowerShell" and is_current(name, there["handler"], there["depth"]):
                    install(name)
                continue
            script = there and re.match(r"test -f (.+?) && ", str(there["handler"].get("command")))
            if script and not os.path.exists(shlex.split(script.group(1))[0]):
                install(name)
        except (HookFileError, OSError, ValueError):        # (the lines about the agents name it)
            pass


def uninstall(name, say=print, quiet=False):
    path = hook_path(name)
    old = _read(path)
    also = moved(name)
    if also:
        say("%s: another program has put the loadcap hook into %s: delete its [[hooks.PreToolUse]] part there" % (name, also))
    if not old or MARKER not in old or not _find(old, path):
        if not quiet and not also:
            say("%s: no loadcap hook in %s (nothing to remove)" % (name, path))
        return "absent"
    new, there = _remove_hook(old, path), installed(name)
    ours = is_current(name, there["handler"], there["depth"]) and there["matcher"] == group(name, 0)["matcher"]
    if not ours or new is not None and new not in map(agents._raw, agents._backups(path)):       # (else nothing would be lost)
        agents._backup(path, say)
    if new is None:
        os.remove(os.path.realpath(path))
        say("%s: removed %s (it held only the loadcap hook)" % (name, path))
    else:
        json.loads(new)
        _write(path, new)
        say("%s: removed the loadcap hook from %s" % (name, path))
        gi, hi, count, _ = _find(old, path)
        behind = count - hi - 1 if count > 1 else len(json.loads(old)["hooks"]["PreToolUse"]) - gi - 1
        if name == "codex" and behind:
            say("codex: the hooks behind it have moved up, so Codex skips them until you trust them again (/hooks)")
        agents.drop_same_backups(path, say)
    agents.drop_empty(agents.config_dir(name), agents.config_dir(name))
    return "removed"
