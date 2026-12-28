"""`loadcap agents install|uninstall|show`: opt-in agent rules, so coding agents use loadcap on their own.

The rules go between markers, so they can be updated or removed later without touching anything else in
the file:

    <!-- loadcap:begin -->
    ...
    <!-- loadcap:end -->

Before any file is changed a timestamped backup is written next to it (<file>.loadcap-backup-<time>).
Every change is printed.
"""
import os
import re
import shutil
import time

from . import service

BEGIN = "<!-- loadcap:begin -->"
END = "<!-- loadcap:end -->"
HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "agents", "rules.md")
SKILL_SRC = os.path.join(HERE, "agents", "skill", "loadcap")

# name -> (config folder in the home folder, the variable that moves it, the instructions file in it)
TARGETS = {
    "codex": (".codex", "CODEX_HOME", "AGENTS.md"),
    "claude": (".claude", "CLAUDE_CONFIG_DIR", "CLAUDE.md"),
    "gemini": (".gemini", None, "GEMINI.md"),
}
CURSOR_RULE = os.path.join(".cursor", "rules", "loadcap.mdc")
_BLOCK_RE = re.compile(
    r"\n*" + re.escape(BEGIN) + r"(?:(?!" + re.escape(BEGIN) + r").)*?" + re.escape(END) + r"\n?",
    re.S,
)


def _packaged(path):
    """A packaged text that names the default address, with the one in use here instead."""
    with open(path) as f:
        return f.read().replace("http://127.0.0.1:%d" % service.DEFAULT_PORT, service.url())


def rules_text():
    return _packaged(RULES).strip() + "\n"


def block():
    return "%s\n%s%s\n" % (BEGIN, rules_text(), END)


def config_dir(name):
    """The agent's config folder: where its variable points (as the agent itself does), or the one in ~."""
    folder, var, _ = TARGETS[name]
    return (var and os.environ.get(var)) or os.path.join(os.path.expanduser("~"), folder)


def target_path(name):
    return os.path.join(config_dir(name), TARGETS[name][2])


def _note_other_folder(name, say):
    """loadcap 0.2.1 and older wrote to ~/.codex and ~/.claude whatever the variable said."""
    folder, var, file = TARGETS[name]
    other = os.path.join(os.path.expanduser("~"), folder, file)
    if os.path.realpath(other) != os.path.realpath(target_path(name)) and BEGIN in (_read(other) or ""):
        say("%s: %s has loadcap rules too; to remove those, run `loadcap agents uninstall --%s` without %s"
            % (name, other, name, var))


def _backup(path, say):
    if not os.path.exists(path):
        return None
    bak = "%s.loadcap-backup-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    n = 1
    while os.path.exists(bak):
        n += 1
        bak = "%s.loadcap-backup-%s-%d" % (path, time.strftime("%Y%m%d-%H%M%S"), n)
    shutil.copy2(path, bak)
    say("  backup:  %s" % bak)
    return bak


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _write(path, text):
    path = os.path.realpath(path)       # (through a link, to the user's dotfiles)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".loadcap-tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def install_block(path, say=print, label=""):
    """Add or update the rules block in one file. -> 'added' | 'updated' | 'unchanged'."""
    old = _read(path)
    new_block = block()
    m = _BLOCK_RE.search(old) if old is not None else None
    if m is not None:
        new = (old[:m.start()] + "\n\n" + new_block + old[m.end():]).lstrip("\n")
        if new == old:
            say("%s: %s already has the current loadcap rules (unchanged)" % (label, path))
            return "unchanged"
        what = "updated"
    else:
        base = (old or "").rstrip("\n")
        new = (base + "\n\n" if base else "") + new_block
        what = "added"
    say("%s: %s the loadcap rules block in %s (%d lines between the markers)"
        % (label, what, path, new_block.count("\n")))
    _backup(path, say)
    _write(path, new)
    return what


def remove_block(path, say=print, label=""):
    old = _read(path)
    if old is None or (BEGIN not in old and END not in old):
        say("%s: no loadcap rules in %s (nothing to remove)" % (label, path))
        return "absent"
    m = _BLOCK_RE.search(old)
    if m is None:
        if BEGIN in old and END not in old:
            why = "has %s without %s" % (BEGIN, END)
        elif END in old and BEGIN not in old:
            why = "has %s without %s" % (END, BEGIN)
        else:
            why = "has no complete loadcap rules block"
        say("%s: %s %s (nothing removed)" % (label, path, why))
        return "incomplete"
    new = old[:m.start()] + "\n" + old[m.end():]
    new = new.strip("\n") + "\n" if new.strip() else ""
    _backup(path, say)
    _write(path, new)
    say("%s: removed the loadcap rules block from %s" % (label, path))
    return "removed"


def skill_dir():
    return os.path.join(config_dir("claude"), "skills", "loadcap")


def install_skill(say=print):
    dst, text = skill_dir(), _packaged(os.path.join(SKILL_SRC, "SKILL.md"))
    existed = os.path.isdir(dst)
    if existed:
        if os.listdir(dst) == ["SKILL.md"] and _read(os.path.join(dst, "SKILL.md")) == text:
            say("claude: %s already has the current loadcap skill (unchanged)" % dst)
            return
        # not next to it: every folder in skills/ is a skill of its own
        bak = os.path.join(config_dir("claude"), "loadcap-skill.loadcap-backup-%s" % time.strftime("%Y%m%d-%H%M%S"))
        shutil.copytree(dst, bak)
        say("  backup:  %s" % bak)
        shutil.rmtree(dst)
    _write(os.path.join(dst, "SKILL.md"), text)
    say("claude: %s the loadcap skill in %s" % ("updated" if existed else "installed", dst))


def remove_skill(say=print):
    dst = skill_dir()
    if os.path.isdir(dst):
        shutil.rmtree(dst)
        say("claude: removed the loadcap skill from %s" % dst)


def cursor_rule_text():
    return ("---\ndescription: Run heavy commands through loadcap so parallel agents don't overload this machine\n"
            "alwaysApply: true\n---\n" + rules_text())


def install(names, say=print, skill=True, cursor_dir=None):
    cursor_root = None
    if cursor_dir:
        cursor_root = os.path.abspath(cursor_dir)
        if not os.path.isdir(cursor_root):
            raise OSError("cursor: folder not found: %s" % cursor_root)
    for n in names:
        install_block(target_path(n), say, label=n)
        if n == "claude" and skill:
            install_skill(say)
        _note_other_folder(n, say)
    if cursor_root:
        path = os.path.join(cursor_root, CURSOR_RULE)
        old = _read(path)
        text = cursor_rule_text()
        if old == text:
            say("cursor: %s is up to date (unchanged)" % path)
        else:
            say("cursor: %s %s" % ("updated" if old is not None else "wrote", path))
            _backup(path, say)
            _write(path, text)
    say("Agents read these files when a session starts: open a new session.")
    if not service.is_default():
        say("The rules name %s, from LOADCAP_* variables in this shell. Your agents need the same variables: "
            "export them in your shell profile." % service.url())


def uninstall(names, say=print, cursor_dir=None):
    for n in names:
        remove_block(target_path(n), say, label=n)
        if n == "claude":
            remove_skill(say)
        _note_other_folder(n, say)
    if cursor_dir:
        path = os.path.join(os.path.abspath(cursor_dir), CURSOR_RULE)
        if os.path.exists(path):
            _backup(path, say)
            os.remove(path)
            say("cursor: removed %s" % path)
        else:
            say("cursor: no loadcap rules in %s (nothing to remove)" % path)


def detected():
    """Agents whose config folder exists."""
    return [n for n in TARGETS if os.path.isdir(config_dir(n))]
