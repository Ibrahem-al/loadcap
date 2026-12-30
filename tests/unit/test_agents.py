import hashlib
import os
import re

import pytest

from loadcap import agents


def test_install_adds_block_with_markers_and_keeps_existing_text(home):
    p = home / ".codex" / "AGENTS.md"
    p.parent.mkdir()
    p.write_text("# My rules\n\nBe nice.\n")
    out = []
    agents.install(["codex"], say=out.append)
    text = p.read_text()
    assert text.startswith("# My rules\n\nBe nice.\n")
    assert agents.BEGIN in text and agents.END in text and "loadcap run" in text
    backups = [f for f in os.listdir(p.parent) if f.startswith("AGENTS.md.loadcap-backup-")]
    assert len(backups) == 1 and (p.parent / backups[0]).read_text() == "# My rules\n\nBe nice.\n"
    assert any("added" in line and str(p) in line for line in out), out


def test_install_twice_is_unchanged_and_update_replaces_the_block(home):
    agents.install(["gemini"], say=lambda *_: None)
    p = home / ".gemini" / "GEMINI.md"
    first = p.read_text()
    out = []
    agents.install(["gemini"], say=out.append)
    assert p.read_text() == first and any("unchanged" in line for line in out)
    p.write_text(first.replace("loadcap run", "OLD TEXT", 1) + "\nmine after\n")
    agents.install(["gemini"], say=lambda *_: None)
    t = p.read_text()
    assert t.count(agents.BEGIN) == 1 and "OLD TEXT" not in t and "mine after" in t


def test_uninstall_removes_only_the_block(home):
    p = home / ".claude" / "CLAUDE.md"
    p.parent.mkdir()
    p.write_text("keep me\n")
    agents.install(["claude"], say=lambda *_: None)
    assert (home / ".claude" / "skills" / "loadcap" / "SKILL.md").exists()
    agents.uninstall(["claude"], say=lambda *_: None)
    assert p.read_text() == "keep me\n"
    assert not (home / ".claude" / "skills" / "loadcap").exists()


def test_uninstall_with_only_begin_marker_keeps_file_and_explains(home):
    p = home / ".codex" / "AGENTS.md"
    p.parent.mkdir()
    original = "%s\nold rules\n\nMY OWN NOTES\n" % agents.BEGIN
    p.write_text(original)
    out = []
    agents.uninstall(["codex"], say=out.append)
    assert p.read_text() == original
    assert not [f for f in os.listdir(p.parent) if f.startswith("AGENTS.md.loadcap-backup-")]
    assert any("nothing removed" in line and agents.END in line for line in out), out


def test_install_then_uninstall_after_unclosed_begin_marker_keeps_user_notes(home):
    p = home / ".codex" / "AGENTS.md"
    p.parent.mkdir()
    original = "%s\nold rules\n\nMY OWN NOTES\n" % agents.BEGIN
    p.write_text(original)
    agents.install(["codex"], say=lambda *_: None)
    installed = p.read_text()
    assert installed.count(agents.BEGIN) == 2 and installed.count(agents.END) == 1
    assert "MY OWN NOTES" in installed
    agents.uninstall(["codex"], say=lambda *_: None)
    assert p.read_text() == original
    backups = [f for f in os.listdir(p.parent) if f.startswith("AGENTS.md.loadcap-backup-")]
    assert len(backups) == 2


def test_end_before_begin_is_not_treated_as_a_complete_block(home):
    p = home / ".codex" / "AGENTS.md"
    p.parent.mkdir()
    original = "%s\nMY OWN NOTES\n%s\n" % (agents.END, agents.BEGIN)
    p.write_text(original)
    out = []
    agents.uninstall(["codex"], say=out.append)
    assert p.read_text() == original
    assert any("nothing removed" in line for line in out), out
    agents.install(["codex"], say=lambda *_: None)
    assert p.read_text().count(agents.BEGIN) == 2
    agents.uninstall(["codex"], say=lambda *_: None)
    assert p.read_text() == original


def test_cursor_rule_is_written_into_the_project(home, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    agents.install([], say=lambda *_: None, cursor_dir=str(proj))
    rule = proj / ".cursor" / "rules" / "loadcap.mdc"
    assert rule.exists() and rule.read_text().startswith("---\n") and "alwaysApply: true" in rule.read_text()
    agents.uninstall([], say=lambda *_: None, cursor_dir=str(proj))
    assert not rule.exists()


def test_cursor_install_refuses_missing_folder_before_writing_anything(home, tmp_path):
    missing = tmp_path / "shpo"
    with pytest.raises(OSError, match="folder not found"):
        agents.install(["codex"], say=lambda *_: None, cursor_dir=str(missing))
    assert not missing.exists()
    assert not (home / ".codex" / "AGENTS.md").exists()


def test_cursor_uninstall_reports_when_nothing_to_remove(home, tmp_path):
    missing = tmp_path / "shpo"
    out = []
    agents.uninstall([], say=out.append, cursor_dir=str(missing))
    expected = str(missing / ".cursor" / "rules" / "loadcap.mdc")
    assert any("no loadcap rules" in line and "nothing to remove" in line and expected in line for line in out), out


def test_detected_lists_agents_with_a_config_folder(home):
    assert agents.detected() == []
    (home / ".codex").mkdir()
    assert agents.detected() == ["codex"]


def test_rules_and_skill_follow_the_agents_config_folder(home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "cc"))
    agents.install(["codex", "claude"], say=lambda *_: None)
    assert agents.BEGIN in (home / "cx" / "AGENTS.md").read_text() and agents.BEGIN in (home / "cc" / "CLAUDE.md").read_text()
    assert (home / "cc" / "skills" / "loadcap" / "SKILL.md").exists()
    assert not (home / ".codex").exists() and not (home / ".claude").exists()
    assert agents.detected() == ["codex", "claude"]
    agents.uninstall(["codex", "claude"], say=lambda *_: None)
    assert agents.BEGIN not in (home / "cx" / "AGENTS.md").read_text() and not (home / "cc" / "skills" / "loadcap").exists()


def test_rules_left_in_the_default_folder_are_pointed_out(home, monkeypatch):
    agents.install(["codex"], say=lambda *_: None)          # what 0.2.1 did whatever CODEX_HOME said
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    out = []
    agents.uninstall(["codex"], say=out.append)
    assert any(str(home / ".codex" / "AGENTS.md") in line and "without CODEX_HOME" in line for line in out), out


def test_rules_and_skill_name_the_port_in_use(home, monkeypatch):
    skill = home / ".claude" / "skills" / "loadcap" / "SKILL.md"
    for port in ("7811", "7777"):
        monkeypatch.setenv("LOADCAP_PORT", port)
        agents.install(["claude"], say=lambda *_: None)
        for text in ((home / ".claude" / "CLAUDE.md").read_text(), skill.read_text(), agents.block()):
            assert "http://127.0.0.1:%s" % port in text and text.count("http://127.0.0.1:") == 1


def test_a_skill_backup_is_not_a_second_skill(home, monkeypatch):
    agents.install(["claude"], say=lambda *_: None)
    skills = home / ".claude" / "skills"
    out = []
    agents.install(["claude"], say=out.append)
    assert any("skill (unchanged)" in line for line in out) and not any("backup: " in line for line in out), out
    older = "an older version for http://127.0.0.1:%s\n"
    monkeypatch.setattr(agents, "SKILLS_SHIPPED", agents.SKILLS_SHIPPED + (hashlib.sha256((older % 7777).encode()).hexdigest(),))
    (skills / "loadcap" / "SKILL.md").write_text(older % 7811)
    agents.install(["claude"], say=lambda *_: None)
    assert os.listdir(skills) == ["loadcap"]
    baks = [f for f in os.listdir(home / ".claude") if f.startswith("loadcap-skill.loadcap-backup-")]
    assert len(baks) == 1 and (home / ".claude" / baks[0] / "SKILL.md").read_text() == older % 7811


def test_a_skill_of_the_users_own_with_that_name_is_left_alone(home):
    skill = home / ".claude" / "skills" / "loadcap"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: loadcap\n---\nMy workflow with loadcap run, to inspect /leases.\nmy own notes\n")
    (skill / "notes.txt").write_text("mine")
    out = []
    agents.install(["claude"], say=out.append)
    assert any("not loadcap's own skill" in x for x in out)
    out.clear()
    agents.uninstall(["claude"], say=out.append)
    assert any("not loadcap's own skill" in x for x in out)
    assert {p.name: p.read_text()[-5:] for p in skill.iterdir()} == {"SKILL.md": "otes\n", "notes.txt": "mine"}
    # next to loadcap's own, the user's files stay as well
    (skill / "SKILL.md").unlink()
    agents.install(["claude"], say=out.append)
    assert len(list(skill.iterdir())) == 2
    agents.uninstall(["claude"], say=out.append)
    assert [p.name for p in skill.iterdir()] == ["notes.txt"]
    # loadcap's, with a line of the user's
    agents.install(["claude"], say=out.append)
    with open(skill / "SKILL.md", "a") as f:
        f.write("a line of mine")
    agents.install(["claude"], say=out.append)
    agents.uninstall(["claude"], say=out.append)
    assert (skill / "SKILL.md").read_text().endswith("a line of mine")


def test_every_skill_that_was_shipped_is_known():
    with open(os.path.join(agents.SKILL_SRC, "SKILL.md"), "rb") as f:
        assert hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest() == agents.SKILLS_SHIPPED[-1], "add the new one there"


def test_a_link_to_the_users_dotfiles_stays_one(home):
    real, link = home / "dotfiles.md", home / ".codex" / "AGENTS.md"
    real.write_text("mine\n")
    link.parent.mkdir()
    link.symlink_to(real)
    agents.install(["codex"], say=lambda *_: None)
    assert link.is_symlink() and agents.BEGIN in real.read_text() and real.read_text().startswith("mine\n")
    agents.uninstall(["codex"], say=lambda *_: None)
    assert link.is_symlink() and real.read_text() == "mine\n"


def test_the_plugins_setup_skill_is_started_by_the_person_only():
    folder = os.path.join(os.path.dirname(agents.SKILL_SRC), "setup")
    with open(os.path.join(folder, "SKILL.md"), encoding="utf-8") as f:
        text = f.read()
    with open(os.path.join(folder, "agents", "openai.yaml"), encoding="utf-8") as f:
        assert "allow_implicit_invocation: false" in f.read()
    assert "\ndisable-model-invocation: true\n" in text.split("---")[1] and "allowed-tools" not in text
    # the plugin directory wants install commands in the README, and refuses them where a plugin runs them by itself
    assert not re.search(r"(brew|pipx|uv tool|pip) install", text)
    with open(os.path.join(folder, "..", "..", "README.md"), encoding="utf-8") as f:
        assert re.search(r"## Install\n[\s\S]*brew install [\s\S]*pipx install [\s\S]*uv tool install [\s\S]*loadcap init", f.read())


def test_install_says_how_to_undo_it(home, tmp_path):
    out = []
    agents.install(["codex", "claude"], say=out.append, cursor_dir=str(tmp_path))
    assert "To undo it: loadcap agents uninstall --codex --claude --cursor %s" % tmp_path in out
    (tmp_path / "my app").mkdir()
    agents.install([], say=out.append, cursor_dir=str(tmp_path / "my app"))
    assert 'To undo it: loadcap agents uninstall --cursor "%s"' % (tmp_path / "my app") in out
    (home / ".gemini" / "extensions" / "loadcap").mkdir(parents=True)
    out.clear()
    agents.install(["gemini"], say=out.append)          # (nothing was added)
    assert not any("To undo it" in line for line in out)


@pytest.mark.parametrize("action", ["install", "uninstall"])
def test_without_a_name_the_line_for_the_agents_here_is_shown(home, capsys, action):
    from loadcap import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", action])
    assert e.value.code == 2 and "machine: none\n" in capsys.readouterr().err
    (home / ".codex").mkdir()
    (home / ".claude").mkdir()
    with pytest.raises(SystemExit):
        cli.main(["agents", action])
    assert "for those: loadcap agents %s --codex --claude\n" % action in capsys.readouterr().err


def test_uninstall_leaves_the_source_of_a_linked_claude_skill(home):
    source = home / "shared" / "loadcap"
    source.mkdir(parents=True)
    skill = source / "SKILL.md"
    with open(os.path.join(agents.SKILL_SRC, "SKILL.md"), encoding="utf-8") as f:
        original = f.read()
    skill.write_text(original, encoding="utf-8")
    link = home / ".claude" / "skills" / "loadcap"
    link.parent.mkdir(parents=True)
    link.symlink_to(source, target_is_directory=True)
    agents.uninstall(["claude"])
    assert skill.read_text(encoding="utf-8") == original


def test_cursor_undo_keeps_the_source_of_a_linked_rule(home):
    source = home / "shared.mdc"
    source.write_text("My project rule\n")
    link = home / agents.CURSOR_RULE
    link.parent.mkdir(parents=True)
    link.symlink_to(source)
    agents.install([], cursor_dir=str(home))
    agents.uninstall([], cursor_dir=str(home))
    assert source.read_text() == "My project rule\n"
    assert link.is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_install_preserves_private_dotfile_mode(home):
    source = home / "private.md"
    source.write_text("My notes\n")
    source.chmod(0o600)
    link = home / ".codex" / "AGENTS.md"
    link.parent.mkdir()
    link.symlink_to(source)
    previous = os.umask(0o022)
    try:
        agents.install(["codex"])
    finally:
        os.umask(previous)
    assert source.stat().st_mode & 0o777 == 0o600


def test_gemini_rules_use_the_same_home_as_the_extension(home, monkeypatch):
    custom = home / "second"
    monkeypatch.setenv("GEMINI_CLI_HOME", str(custom))
    agents.install(["gemini"])
    assert (custom / ".gemini" / "GEMINI.md").is_file()
    assert not (home / ".gemini" / "GEMINI.md").exists()


def test_a_linked_skill_or_rule_is_neither_written_nor_removed(home, capsys):
    """Who made the link, and who else uses the file behind it, nobody can tell (`npx skills add` links skills like that)."""
    old = home / "shared" / "loadcap"
    old.mkdir(parents=True)
    with open(os.path.join(agents.SKILL_SRC, "SKILL.md"), encoding="utf-8") as f:
        text = f.read()
    (old / "SKILL.md").write_text(text.replace(":7777", ":7001"), encoding="utf-8")      # (ours, for another port)
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".claude" / "skills" / "loadcap").symlink_to(old, target_is_directory=True)
    agents.install(["claude"])
    assert "%s is a link to %s" % (os.path.join("skills", "loadcap"), os.path.realpath(str(old))) in capsys.readouterr().out
    agents.uninstall(["claude"])
    assert (old / "SKILL.md").read_text(encoding="utf-8") == text.replace(":7777", ":7001")
    rule = home / agents.CURSOR_RULE
    rule.parent.mkdir(parents=True)
    rule.symlink_to(home / "gone.mdc")
    agents.install([], cursor_dir=str(home))
    assert rule.is_symlink() and not (home / "gone.mdc").exists() and "is a link to" in capsys.readouterr().out
