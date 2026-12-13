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

BEGIN = "<!-- loadcap:begin -->"
END = "<!-- loadcap:end -->"
HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "agents", "rules.md")
SKILL_SRC = os.path.join(HERE, "agents", "skill", "loadcap")

# name -> (file, what it is). Paths are relative to the home folder unless absolute.
TARGETS = {
    "codex": (os.path.join(".codex", "AGENTS.md"), "Codex CLI global instructions"),
    "claude": (os.path.join(".claude", "CLAUDE.md"), "Claude Code user memory"),
    "gemini": (os.path.join(".gemini", "GEMINI.md"), "Gemini CLI global context"),
}
CURSOR_RULE = os.path.join(".cursor", "rules", "loadcap.mdc")
_BLOCK_RE = re.compile(r"\n*" + re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)


def rules_text():
    with open(RULES) as f:
        return f.read().strip() + "\n"


def block():
    return "%s\n%s%s\n" % (BEGIN, rules_text(), END)


def target_path(name):
    rel = TARGETS[name][0]
    return rel if os.path.isabs(rel) else os.path.join(os.path.expanduser("~"), rel)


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
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".loadcap-tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def install_block(path, say=print, label=""):
    """Add or update the rules block in one file. -> 'added' | 'updated' | 'unchanged'."""
    old = _read(path)
    new_block = block()
    if old is not None and BEGIN in old and END in old:
        new = _BLOCK_RE.sub("\n\n" + new_block, old, count=1).lstrip("\n")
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
    if old is None or BEGIN not in old:
        say("%s: no loadcap rules in %s (nothing to remove)" % (label, path))
        return "absent"
    new = _BLOCK_RE.sub("\n", old, count=1)
    new = new.strip("\n") + "\n" if new.strip() else ""
    _backup(path, say)
    _write(path, new)
    say("%s: removed the loadcap rules block from %s" % (label, path))
    return "removed"


def skill_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "skills", "loadcap")


def install_skill(say=print):
    dst = skill_dir()
    existed = os.path.isdir(dst)
    if existed:
        bak = "%s.loadcap-backup-%s" % (dst, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copytree(dst, bak)
        say("  backup:  %s" % bak)
        shutil.rmtree(dst)
    shutil.copytree(SKILL_SRC, dst)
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
    for n in names:
        install_block(target_path(n), say, label=n)
        if n == "claude" and skill:
            install_skill(say)
    if cursor_dir:
        path = os.path.join(os.path.abspath(cursor_dir), CURSOR_RULE)
        old = _read(path)
        text = cursor_rule_text()
        if old == text:
            say("cursor: %s is up to date (unchanged)" % path)
        else:
            say("cursor: %s %s" % ("updated" if old is not None else "wrote", path))
            _backup(path, say)
            _write(path, text)


def uninstall(names, say=print, cursor_dir=None):
    for n in names:
        remove_block(target_path(n), say, label=n)
        if n == "claude":
            remove_skill(say)
    if cursor_dir:
        path = os.path.join(os.path.abspath(cursor_dir), CURSOR_RULE)
        if os.path.exists(path):
            _backup(path, say)
            os.remove(path)
            say("cursor: removed %s" % path)


def detected():
    """Agents whose config folder exists in the home folder."""
    return [n for n in TARGETS if os.path.isdir(os.path.dirname(target_path(n)))]
