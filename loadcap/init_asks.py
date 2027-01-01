"""The one question of `loadcap init`: set up the agents that are here too?

Only a person at a terminal is asked. Agent files are the user's: No is the default, the files are named first, and an agent
that already has something of loadcap is not brought up again."""
import os
import re
import select
import sys

from . import agent_hooks, agents, claude_line, run_max_wait, system
from .check import NAMES, _config, _read, plugin
from .leftover_kinds import MARKERS

# set where nobody answers, or where an agent would answer for the user
NOBODY = tuple(sorted({"CI", *run_max_wait.AGENT_IDS, *MARKERS}))


def _has(path, *words):
    try:
        text = _read(path)
    except ValueError:          # (a folder or a pipe has that name: obstacle() says so)
        return False
    return any(w in text for w in words)


def _has_plugin(name):
    """(Its name alone says nothing: Codex keeps [hooks.state."loadcap@loadcap:..."] when the plugin is removed.)"""
    try:
        return plugin(name, _read(_config(name))) is not None
    except ValueError:
        return False


def new_agents():
    """Agents with a folder here and nothing of loadcap in it: no rules, no hook, no plugin or extension."""
    out = []
    for n in agents.detected():
        if n == "gemini" and os.path.isdir(agents.extension_dir()):
            continue
        if not _has(agents.target_path(n), agents.BEGIN) and not (n in agent_hooks.AGENTS and (
                _has(agent_hooks.hook_path(n), agent_hooks.MARKER) or _has_plugin(n))):
            out.append(n)
    return out


def obstacle(name):
    """Why an agent can't be set up completely, with the file, or None. A "yes" that does only half would be no use."""
    if name == "claude" and agents.skill_is_taken():
        return "%s is a skill of your own, or was changed" % agents.skill_dir()
    return agents.obstacle(name) or (agent_hooks.obstacle(name) if name in agent_hooks.AGENTS else None)


def files(name):
    """[(path, what goes there)] that agents.install and agent_hooks.install write for one agent."""
    out = [(agents.target_path(name), "rules")]
    if name == "claude":
        out.append((os.path.join(agents.skill_dir(), "SKILL.md"), "skill"))
    if name in agent_hooks.AGENTS and (_has(agent_hooks.hook_path(name), agent_hooks.MARKER) or not agent_hooks.moved(name)):
        out.append((agent_hooks.hook_path(name), "hook"))
    return out


def shows_line(names):
    """Does a yes also put the queue into Claude Code's status line? Only where there is none."""
    return "claude" in names and claude_line.can_add()


def _short(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


# What agents.install and agent_hooks.install say about the files that the question has just named
SAID = re.compile(r"\w+: (?:added|updated|installed) the loadcap (?:rules block|skill|hook) |claude: added the queue to the status line |Agents read these files when |To undo it: ")


def after_yes(line):
    """Their `say` after a yes: only what the person doesn't know yet, such as the names of the backups."""
    if not SAID.match(line):
        print(line)


def called(names):
    names = [NAMES[n] for n in names]
    return " and ".join([", ".join(names[:-1])] * (len(names) > 1) + names[-1:])


def _typed():
    """Has something been typed that nobody has read yet? Also a line without its Enter, which a terminal keeps to itself:
    after a "y" typed too early, Enter alone would be a yes. Nothing is read: it may be a pasted command, for the shell."""
    if system.WINDOWS:
        return not system.can_ask()
    import termios
    fd = sys.stdin.fileno()
    was = termios.tcgetattr(fd)
    keys = list(was[6])
    keys[termios.VMIN], keys[termios.VTIME] = 1, 0          # (one character counts, whatever `stty min` says)
    now = was[:3] + [was[3] & ~termios.ICANON] + was[4:6] + [keys]
    termios.tcsetattr(fd, termios.TCSANOW, now)
    try:
        return bool(select.select([fd], [], [], 0)[0])
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, was)


def person_reads():
    """Does a person see the output, as far as one can tell? Not an agent, a script or CI."""
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty()) and \
        not any(os.environ.get(k, "").lower() not in ("", "0", "false") for k in NOBODY)


def somebody_there():
    if not person_reads():
        return False
    try:
        if not system.WINDOWS and os.tcgetpgrp(sys.stdin.fileno()) != os.getpgrp():        # in the background: only touching the terminal stops us
            return False
    except OSError:             # (not our controlling terminal: nobody stops us)
        pass
    return not _typed()


def ask(say=print):
    """-> the agents to set up, with rules and hook; [] when the answer is no or nobody is asked."""
    if not somebody_there():
        return []
    names = new_agents()
    for n in list(names):
        why = obstacle(n)
        if why:
            say("%s is left out, nothing of it was changed: %s" % (NAMES[n], why))
            names.remove(n)
    if not names:
        return []
    hooks = [n for n in names if n in agent_hooks.AGENTS]
    say("loadcap can also set up %s, so that heavy commands go through the queue: a short block of rules%s."
        % (called(names), ", and a hook that queues the commands an agent forgets" if hooks else ""))
    say("This changes or creates (a file that is there is backed up first):")
    for n in names:
        for path, what in files(n):
            say("  %-6s %s" % (what, _short(path)))
    if shows_line(names):
        say("  line   %s: the queue below Claude Code's prompt, such as \"loadcap 1 running, 1 waiting\"" % _short(agent_hooks.hook_path("claude")))
    say("To undo it: loadcap agents uninstall %s" % " ".join("--" + n for n in names))
    sys.stdout.flush()
    if _typed():            # (while the list was printed: not an answer to it)
        return []
    try:
        answer = input("Set up %s too? [y/N] " % called(names))
    except EOFError:        # (Ctrl-D)
        say("")
        answer = ""
    say("")
    return names if answer.strip().lower() in ("y", "yes") else []
