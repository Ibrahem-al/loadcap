"""`loadcap agents install|uninstall|show`: opt-in agent rules, so coding agents use loadcap on their own.

The rules go between markers, so they can be updated or removed later without touching anything else in
the file:

    <!-- loadcap:begin -->
    ...
    <!-- loadcap:end -->

Before any file is changed a timestamped backup is written next to it (<file>.loadcap-backup-<time>).
Every change is printed.
"""
import hashlib
import os
import re
import shutil
import time

from . import service, system

BEGIN = "<!-- loadcap:begin -->"
END = "<!-- loadcap:end -->"
HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(HERE, "agents", "rules.md")
SKILL_SRC = os.path.join(HERE, "agents", "skill", "loadcap")

# name -> (config folder in the home folder, the variable that moves it, the instructions file in it)
TARGETS = {
    "codex": (".codex", "CODEX_HOME", "AGENTS.md"),
    "claude": (".claude", "CLAUDE_CONFIG_DIR", "CLAUDE.md"),
    "gemini": (".gemini", "GEMINI_CLI_HOME", "GEMINI.md"),
}
CURSOR_RULE = os.path.join(".cursor", "rules", "loadcap.mdc")
_BLOCK_RE = re.compile(
    r"\n*" + re.escape(BEGIN) + r"(?:(?!" + re.escape(BEGIN) + r").)*?" + re.escape(END) + r"\n?",
    re.S,
)


def _packaged(path):
    """A packaged text that names the default address, with the one in use here instead."""
    with open(path, encoding="utf-8") as f:
        return f.read().replace("http://127.0.0.1:%d" % service.DEFAULT_PORT, service.url())


def rules_text():
    return _packaged(RULES).strip() + "\n"


def block():
    return "%s\n%s%s\n" % (BEGIN, rules_text(), END)


def config_dir(name):
    """The agent's config folder: where its variable points (as the agent itself does), or the one in ~."""
    folder, var, _ = TARGETS[name]
    if name == "gemini":        # (its variable names the home folder that .gemini is in)
        return os.path.join(os.environ.get(var) or os.path.expanduser("~"), folder)
    return os.environ.get(var) or os.path.join(os.path.expanduser("~"), folder)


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
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _write(path, text):
    """Through a link (to the user's dotfiles), and with the old file's permissions."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp, existed = path + ".loadcap-tmp", os.path.exists(path)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if existed else 0o666)
    with os.fdopen(fd, "w", encoding="utf-8", newline=system.newline_of(path)) as f:
        f.write(text)
    if existed:
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def obstacle(name):
    """Why the rules can't be added for this agent, with the file, or None."""
    path = target_path(name)
    if os.path.exists(path) and not os.path.isfile(path):
        return "%s is not a file" % path
    try:
        _read(path)
    except ValueError:
        return "%s is not UTF-8 text" % path
    return None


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


# SHA-256 of every SKILL.md that was ever installed, the current one last (a test says so when it changes: add, don't replace)
SKILLS_SHIPPED = (
    "ce242afcab2f943fb21a03858838d50cd253d67a0e6d42d7d5a12071bebebda5",         # 0.1.0 to 0.2.1
    "7a833e454571add7d6b5ce2cd9dbcb08ec851027d4d4ea2a7914262ba0f7843d",         # 0.3.0, 0.4.0
    "2a623a5ace7225757cc20bff69b147d53e29be62dd67af2d5ea5ea65d8e1a45f",         # main before 0.5.0
    "9a07d6110a3af057eb18af05da81cdcf0c74d088160151307c61e304ee8f403d",         # the same, from #86 on
    "4513aff6f068e731ae784f39b9284fd92224c669ab2798385b3c72ea34e14664",
)


def skill_is_ours():
    """Is the skill named loadcap exactly one that loadcap has installed, whatever port it names? Only then is it replaced
    or removed: a user's own, or one with the user's changes, stays."""
    path = os.path.join(skill_dir(), "SKILL.md")
    try:
        text = os.path.isfile(path) and _read(path) or ""
    except ValueError:          # (not UTF-8)
        return False
    text = re.sub(r"http://127\.0\.0\.1:\d+", "http://127.0.0.1:%d" % service.DEFAULT_PORT, text)
    return hashlib.sha256(text.encode("utf-8")).hexdigest() in SKILLS_SHIPPED


def skill_is_taken():
    """Is there a skill of the user's own with that name? (A folder without a SKILL.md is no skill, and can get ours.)"""
    dst = skill_dir()
    return os.path.lexists(dst) and (not os.path.isdir(dst) or os.path.lexists(os.path.join(dst, "SKILL.md"))) and not skill_is_ours()


def _linked(*paths):
    """The first of these that is a link. Who made it, and who else uses the file behind it, nobody can tell: a file of
    loadcap's own is neither written nor removed through one."""
    return next((p for p in paths if os.path.islink(p)), None)


def _skill_link():
    return _linked(skill_dir(), os.path.join(skill_dir(), "SKILL.md"))


def _backup_skill(say):
    # not next to it: every folder in skills/ is a skill of its own
    bak = os.path.join(config_dir("claude"), "loadcap-skill.loadcap-backup-%s" % time.strftime("%Y%m%d-%H%M%S"))
    while os.path.exists(bak):          # (two in one second)
        bak += "-2"
    os.makedirs(bak)
    shutil.copy2(os.path.join(skill_dir(), "SKILL.md"), bak)
    say("  backup:  %s" % bak)


def install_skill(say=print):
    dst, text = skill_dir(), _packaged(os.path.join(SKILL_SRC, "SKILL.md"))
    if skill_is_taken():
        say("claude: %s is not loadcap's own skill, or was changed, so it was left as it is" % dst)
        return
    existed = skill_is_ours()
    if existed and _read(os.path.join(dst, "SKILL.md")) == text:
        say("claude: %s already has the current loadcap skill (unchanged)" % dst)
        return
    if _skill_link():
        say("claude: %s is a link to %s, so the skill there was left as it is" % (_skill_link(), os.path.realpath(_skill_link())))
        return
    if existed:
        _backup_skill(say)
    _write(os.path.join(dst, "SKILL.md"), text)
    say("claude: %s the loadcap skill in %s" % ("updated" if existed else "installed", dst))


def remove_skill(say=print):
    dst = skill_dir()
    if skill_is_taken():
        say("claude: %s is not loadcap's own skill, or was changed, so it was left as it is" % dst)
    elif skill_is_ours() and _skill_link():
        say("claude: %s is a link to %s, so the skill there was left as it is; without the link Claude Code doesn't see it"
            % (_skill_link(), os.path.realpath(_skill_link())))
    elif skill_is_ours():
        os.remove(os.path.join(dst, "SKILL.md"))
        if not os.listdir(dst):         # (files the user has put there stay)
            os.rmdir(dst)
        say("claude: removed the loadcap skill from %s" % dst)


def cursor_rule_text():
    return ("---\ndescription: Run heavy commands through loadcap so parallel agents don't overload this machine\n"
            "alwaysApply: true\n---\n" + rules_text())


def extension_dir():
    """Where Gemini CLI keeps the loadcap extension, which has the rules as its context file."""
    return os.path.join(config_dir("gemini"), "extensions", "loadcap")


def install(names, say=print, skill=True, cursor_dir=None):
    cursor_root = None
    if cursor_dir:
        cursor_root = os.path.abspath(cursor_dir)
        if not os.path.isdir(cursor_root):
            raise OSError("cursor: folder not found: %s" % cursor_root)
    for n in names:
        if n == "gemini" and os.path.isdir(extension_dir()):
            say("gemini: the loadcap extension in %s has the rules already (nothing added)" % extension_dir())
            if BEGIN in (_read(target_path(n)) or ""):
                say("gemini: %s has them too; to keep one copy, run `loadcap agents uninstall --gemini`" % target_path(n))
            continue
        install_block(target_path(n), say, label=n)
        if n == "claude" and skill:
            install_skill(say)
        _note_other_folder(n, say)
    if cursor_root:
        path = os.path.join(cursor_root, CURSOR_RULE)
        text = cursor_rule_text()
        link = _linked(path)
        old = None if link else _read(path)
        if link:
            say("cursor: %s is a link to %s, so it was left as it is" % (path, os.path.realpath(path)))
        elif old == text:
            say("cursor: %s is up to date (unchanged)" % path)
        else:
            say("cursor: %s %s" % ("updated" if old is not None else "wrote", path))
            _backup(path, say)
            _write(path, text)
    say("Agents read these files when a session starts: open a new session.")
    undo = ["--" + n for n in names if n != "gemini" or not os.path.isdir(extension_dir())] + (["--cursor " + ('"%s"' if " " in cursor_dir else "%s") % cursor_dir] if cursor_dir else [])
    if undo:
        say("To undo it: loadcap agents uninstall %s" % " ".join(undo))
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
        if _linked(path):
            say("cursor: %s is a link to %s, so it was left as it is" % (path, os.path.realpath(path)))
        elif os.path.exists(path):
            _backup(path, say)
            os.remove(path)
            say("cursor: removed %s" % path)
        else:
            say("cursor: no loadcap rules in %s (nothing to remove)" % path)


def detected():
    """Agents whose config folder exists."""
    return [n for n in TARGETS if os.path.isdir(config_dir(n))]
