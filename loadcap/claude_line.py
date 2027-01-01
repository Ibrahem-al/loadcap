"""The queue in Claude Code's status line: `"statusLine"` in its settings.json, which runs `loadcap status --line` (docs/look.md).

While a command waits, Claude Code shows it like one that is slow. So whoever has just set up loadcap sees nothing of it, on many days
at all. This line is what they see. `loadcap init` adds it with the hook, and only where there is no status line: a person's own is
never changed. It is removed only as long as it is exactly what loadcap wrote. The file is edited as text, as in agent_hooks.py."""
import json
import os
import re
import shlex

from . import agent_hooks, agents, project_file, system

KEY, SECONDS = "statusLine", 5
OURS = re.compile(r"('[^']*/loadcap'|[^\s;&|]*/loadcap) status --line$")


def _exe():
    """The loadcap command by its full path: Claude Code may have been started with another PATH."""
    return project_file.hook_part("pre_tool_use").find_loadcap()


def _value():
    exe = _exe()
    return exe and {"type": "command", "command": project_file.hook_part("pre_tool_use").quote(exe) + " status --line", "refreshInterval": SECONDS}


def _parts():
    """-> (path, text or None, what is set there or None). Raises HookFileError for a file that can't be edited safely."""
    path = agent_hooks.hook_path("claude")
    text = agent_hooks._read(path)
    if text is None:
        return path, None, None
    agent_hooks._root(text, path)
    doc = json.loads(text)
    return path, text, (doc[KEY] or False) if KEY in doc else None


def _is_ours(there):
    return isinstance(there, dict) and set(there) == {"type", "command", "refreshInterval"} and bool(OURS.match(str(there["command"])))


def can_add():
    """Is there room for it: no status line yet, a file that can be edited, and a loadcap command to run? (Not on Windows: untried.)"""
    if system.WINDOWS:
        return False
    try:
        path, _, there = _parts()
        return there is None and not agents.read_only(path) and bool(_exe())
    except (agent_hooks.HookFileError, ValueError):
        return False


def renew(say=print):
    """`loadcap init` writes our line anew when its command is gone (now installed with another tool): else Claude Code shows nothing."""
    try:
        path, text, there = _parts()
        if not _is_ours(there) or os.path.exists(shlex.split(there["command"])[0]) or agents.read_only(path) or not _exe() \
                or there["command"] == _value()["command"]:
            return False
        root = agent_hooks._skip(text, 0)
        at = agent_hooks._member(text, agent_hooks._member(text, root, KEY), "command")
        new = text[:at] + json.dumps(_value()["command"], ensure_ascii=False) + text[json.JSONDecoder().raw_decode(text, at)[1]:]
        json.loads(new)
        agents._backup(path, say)
        agent_hooks._write(path, new)
    except (agent_hooks.HookFileError, OSError, ValueError):
        return False
    say("claude: the status line in %s has the path of this loadcap now" % path)
    return True


def add(say=print, backup=True):
    """-> was it added? backup: False if the file has just been copied, for the hook."""
    if renew(say):
        return False
    path, text, there = _parts()
    if _is_ours(there):
        say("claude: %s has loadcap's status line already (unchanged)" % path)
        return False
    if there is not None:
        say("claude: %s has a status line of your own, so it was left as it is. To see the queue in it too: docs/look.md, Claude Code" % path)
        return False
    if not can_add():
        say("claude: the status line was not set up here%s" % (": see docs/look.md, Claude Code" if system.WINDOWS else ""))
        return False
    new = agent_hooks._add(text, agent_hooks._skip(text, 0), KEY, _value()) if text else json.dumps({KEY: _value()}, indent=2, ensure_ascii=False) + "\n"
    json.loads(new)                 # never write something the agent cannot read
    if backup:
        agents._backup(path, say)
    agent_hooks._write(path, new)
    say("claude: added the queue to the status line in %s" % path)
    return True


def remove(say=print):
    """Before the hook is removed: then the file is again what it was."""
    try:
        path, text, there = _parts()
    except agent_hooks.HookFileError:       # (the hook's uninstall says so)
        return False
    if not _is_ours(there):
        return False
    root = agent_hooks._skip(text, 0)
    items = agent_hooks._items(text, root)
    new = agent_hooks._drop(text, root, [k for k, _, _, _ in items].index(KEY))
    if len(items) == 1:
        os.remove(os.path.realpath(path))
    else:
        json.loads(new)
        agent_hooks._write(path, new)
    say("claude: removed the queue from the status line in %s" % path)
    if len(items) > 1 and not agent_hooks.installed("claude"):      # (else the hook's uninstall does it)
        agents.drop_same_backups(path, say)
    return True
