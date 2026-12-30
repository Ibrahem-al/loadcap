"""`loadcap agents install --hooks`: adds the hook that wraps heavy commands to Codex CLI and Claude Code.

Both agents read hooks from a JSON file with the same shape ({"hooks": {"PreToolUse": [group, ...]}}):
$CODEX_HOME/hooks.json and settings.json in Claude Code's config folder. JSON has no comments, so the marker
is a shell comment at the end of our hook's command, `# loadcap:hook:N`. N says how much around the hook is
ours too: 0 nothing, 1 the PreToolUse list, 2 also the "hooks" object, 3 also the file.

The file is edited as text, never parsed and written back, so what other people wrote in it keeps its exact
bytes, and uninstall gives back the file as it was. A backup is written first (as in agents.py).
"""
import json
import os
import re
import shlex
import shutil
import sys

from . import service

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "agents", "hooks", "pre_tool_use.py")
MARKER = "# loadcap:hook:"
_MARKER_RE = re.compile(re.escape(MARKER) + r"([0-3])$")
AGENTS = ("codex", "claude")
_WS = re.compile(r"[ \t\r\n]*")
_decode = json.JSONDecoder().raw_decode


class HookFileError(Exception):
    """The agent's file is not something this module can edit safely; it was left as it is."""


def hook_path(name):
    from .agents import config_dir
    return os.path.join(config_dir(name), "hooks.json" if name == "codex" else "settings.json")


def hook_command(name, depth):
    """Always exits 0: when loadcap has been removed (a missing Python script is exit status 2, which both
    agents read as "block the command") and when the hook itself fails."""
    script = shlex.quote(service.stable_path(SCRIPT))
    # Claude Code's line exits before the comment in any case: Cursor runs the hooks of this file too, and its app can put
    # the event behind the line as a heredoc. The comment hides the `<<`, so the shell would go on and run the event itself.
    # (Codex's line stays as it is: a changed one has to be trusted again.)
    end = "; exit 0" if name == "claude" else " || exit 0"
    return "test -f %s && %s -S -E %s %s 2>/dev/null%s %s%d" % (
        script, shlex.quote(service.stable_path(sys.executable)), script, name, end, MARKER, depth)


def group(name, depth):
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": hook_command(name, depth), "timeout": 10}]}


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


def _add(text, start, key, value):
    """Append a member to the container at text[start]."""
    unit, items = _unit(text), _items(text, start)
    ind = _indent_of(text, items[-1][1] if items and "\n" in text[start:items[-1][1]] else start)
    if not (items and "\n" in text[start:items[-1][1]]):
        ind += unit
    body = json.dumps(value, indent=unit if "\t" in unit else len(unit), ensure_ascii=False).replace("\n", "\n" + ind)
    new = "\n" + ind + ("%s: " % json.dumps(key) if key else "") + body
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
            m = _MARKER_RE.search(str(h.get("command", ""))) if isinstance(h, dict) else None
            if m:
                return gi, hi, len(handlers), int(m.group(1))
    return None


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
    """Through a symlink (dotfiles), and with the old file's permissions (settings can hold secrets)."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".loadcap-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    if os.path.exists(path):
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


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


def obstacle(name):
    """Why install() could not add the hook, with the file, or None: it is empty, not valid JSON, or holds something else."""
    path = hook_path(name)
    try:
        old = _read(path)
        if old is not None and not old.strip():
            return "%s is empty; delete it or make it {}" % path
        if old is not None and not _find(old, path):
            json.loads(_add_hook(old, name, path))
    except HookFileError as e:
        return str(e)
    except ValueError as e:
        return "%s cannot be changed (%s)" % (path, e)
    return None


def install(name, say=print):
    """-> 'added' | 'updated' | 'unchanged'."""
    from .agents import _backup
    path = hook_path(name)
    old = _read(path)
    found = _find(old, path) if old and old.strip() else None
    if old is None:
        new = json.dumps({"hooks": {"PreToolUse": [group(name, 3)]}}, indent=2, ensure_ascii=False) + "\n"
    elif not old.strip():
        raise HookFileError("%s is empty; delete it or make it {}" % path)
    elif found:
        cmd = hook_command(name, found[3])
        if json.dumps(cmd, ensure_ascii=False) in old or json.dumps(cmd) in old:
            say("%s: %s already has the current loadcap hook (unchanged)" % (name, path))
            return "unchanged"
        base = _remove_hook(old, path)
        new = (_add_hook(base, name, path) if base is not None
               else json.dumps({"hooks": {"PreToolUse": [group(name, 3)]}}, indent=2, ensure_ascii=False) + "\n")
    else:
        new = _add_hook(old, name, path)
    json.loads(new)                         # never write something the agent cannot read
    what = "updated" if found else "added"
    say("%s: %s the loadcap hook (runs before each shell command) in %s" % (name, what, path))
    _backup(path, say)
    _write(path, new)
    return what


def uninstall(name, say=print, quiet=False):
    from .agents import _backup
    path = hook_path(name)
    old = _read(path)
    if not old or MARKER not in old or not _find(old, path):
        if not quiet:
            say("%s: no loadcap hook in %s (nothing to remove)" % (name, path))
        return "absent"
    new = _remove_hook(old, path)
    _backup(path, say)
    if new is None:
        os.remove(os.path.realpath(path))
        say("%s: removed %s (it held only the loadcap hook)" % (name, path))
    else:
        json.loads(new)
        _write(path, new)
        say("%s: removed the loadcap hook from %s" % (name, path))
    return "removed"
