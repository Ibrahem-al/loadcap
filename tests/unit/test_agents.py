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


def test_cursor_rule_is_written_into_the_project(home, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    agents.install([], say=lambda *_: None, cursor_dir=str(proj))
    rule = proj / ".cursor" / "rules" / "loadcap.mdc"
    assert rule.exists() and rule.read_text().startswith("---\n") and "alwaysApply: true" in rule.read_text()
    agents.uninstall([], say=lambda *_: None, cursor_dir=str(proj))
    assert not rule.exists()


def test_detected_lists_agents_with_a_config_folder(home):
    assert agents.detected() == []
    (home / ".codex").mkdir()
    assert agents.detected() == ["codex"]
