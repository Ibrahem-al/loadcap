import os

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
    import pytest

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


def test_a_skill_backup_is_not_a_second_skill(home):
    agents.install(["claude"], say=lambda *_: None)
    skills = home / ".claude" / "skills"
    out = []
    agents.install(["claude"], say=out.append)
    assert any("skill (unchanged)" in line for line in out) and not any("backup: " in line for line in out), out
    (skills / "loadcap" / "SKILL.md").write_text("mine")
    agents.install(["claude"], say=lambda *_: None)
    assert os.listdir(skills) == ["loadcap"]
    baks = [f for f in os.listdir(home / ".claude") if f.startswith("loadcap-skill.loadcap-backup-")]
    assert len(baks) == 1 and (home / ".claude" / baks[0] / "SKILL.md").read_text() == "mine"


def test_a_link_to_the_users_dotfiles_stays_one(home):
    real, link = home / "dotfiles.md", home / ".codex" / "AGENTS.md"
    real.write_text("mine\n")
    link.parent.mkdir()
    link.symlink_to(real)
    agents.install(["codex"], say=lambda *_: None)
    assert link.is_symlink() and agents.BEGIN in real.read_text() and real.read_text().startswith("mine\n")
    agents.uninstall(["codex"], say=lambda *_: None)
    assert link.is_symlink() and real.read_text() == "mine\n"
