"""`loadcap agents install --hooks`: the JSON files of Codex and Claude Code, edited as text."""
import json
import os
import re
import stat
import subprocess

import pytest

from loadcap import __version__, agent_hooks, cli

quiet = {"say": lambda *_: None}


@pytest.fixture(autouse=True)
def _env(home, monkeypatch):
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(k, raising=False)


def hooks_in(path):
    return [h for g in json.loads(path.read_text())["hooks"]["PreToolUse"] for h in g["hooks"]]


def backups(path):
    return [f for f in os.listdir(str(path.parent)) if f.startswith(path.name + ".loadcap-backup-")]


def test_a_new_file_is_created_and_removed_again(home):
    p = home / ".codex" / "hooks.json"
    assert agent_hooks.install("codex", **quiet) == "added"
    g = json.loads(p.read_text())["hooks"]["PreToolUse"]
    assert len(g) == 1 and g[0]["matcher"] == "Bash" and g[0]["hooks"][0]["type"] == "command"
    assert agent_hooks.install("codex", **quiet) == "unchanged" and not backups(p)
    assert agent_hooks.uninstall("codex", **quiet) == "removed" and not p.exists() and len(backups(p)) == 1
    assert agent_hooks.uninstall("codex", **quiet) == "absent"


OTHER = '{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}'


@pytest.mark.parametrize("text", [
    "{}", "{ }\n", "{\n}\n", '{"model": "opus"}', '{\n  "model": "opus",\n  "caf\u00e9": "\\u00e9 \\/",   "n": 1.0e3\n}\n', '{\n\t"a": {\n\t\t"b": 1\n\t}\n}\n',
    '{\r\n  "a": 1\r\n}\r\n', '{"hooks": {}}', '{"hooks": { "Stop": [] }, "z": 1}', '{"hooks": {"PreToolUse": []}}', '{"hooks": {"PreToolUse": [ ]}}',
    '{\n  "hooks": {\n    "PreToolUse": [\n      %s\n    ],\n    "Stop": []\n  },\n  "z": [1,2]\n}\n' % OTHER, '{"hooks":{"PreToolUse":[%s,%s]}}' % (OTHER, OTHER),
    '\n  {"x": "}]{[,\\"", "hooks": {"x": "PreToolUse"}}  \n',
])
def test_uninstall_gives_back_the_exact_bytes(home, text):
    p = home / ".claude" / "settings.json"
    p.parent.mkdir()
    p.write_bytes(text.encode("utf-8"))
    before = json.loads(text)
    agent_hooks.install("claude", **quiet)
    after = json.loads(p.read_text(encoding="utf-8"))
    assert sum(agent_hooks.MARKER in h["command"] for h in hooks_in(p)) == 1
    assert {k: v for k, v in after.items() if k != "hooks"} == {k: v for k, v in before.items() if k != "hooks"}
    assert (p.parent / backups(p)[0]).read_bytes() == text.encode("utf-8")
    assert agent_hooks.install("claude", **quiet) == "unchanged"
    agent_hooks.uninstall("claude", **quiet)
    assert p.read_bytes() == text.encode("utf-8")


def test_edits_made_after_the_install_survive(home):
    p = home / ".codex" / "hooks.json"
    agent_hooks.install("codex", **quiet)
    doc = json.loads(p.read_text())             # another tool parses the file, adds its hooks and writes it back
    doc["hooks"]["PreToolUse"].append(json.loads(OTHER))
    doc["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "in our group"})
    doc["hooks"]["Stop"] = []
    p.write_text(json.dumps(doc))
    agent_hooks.uninstall("codex", **quiet)
    assert [h["command"] for h in hooks_in(p)] == ["in our group", "mine"]
    assert json.loads(p.read_text())["hooks"]["Stop"] == []


def test_an_old_hook_is_updated_in_place(home, monkeypatch):
    p = home / ".claude" / "settings.json"
    p.parent.mkdir()
    p.write_text('{"a": 1}')
    with monkeypatch.context() as m:
        m.setattr(agent_hooks.sys, "executable", "/old/python")
        agent_hooks.install("claude", **quiet)
    assert "/old/python" in p.read_text()
    assert agent_hooks.install("claude", **quiet) == "updated"
    assert "/old/python" not in p.read_text() and len(hooks_in(p)) == 1
    agent_hooks.uninstall("claude", **quiet)
    assert p.read_text() == '{"a": 1}'


@pytest.mark.parametrize("text", ["", "{", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}', "// c\n{}"])
def test_a_file_it_does_not_understand_is_not_touched(home, text, capsys):
    p = home / ".claude" / "settings.json"
    p.parent.mkdir()
    p.write_text(text)
    with pytest.raises(agent_hooks.HookFileError):
        agent_hooks.install("claude", **quiet)
    assert p.read_text() == text and not backups(p)
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "install", "--claude", "--hooks"])
    assert e.value.code == 1 and "hook not changed" in capsys.readouterr().err


def test_symlinks_and_permissions_are_kept(home):
    real = home / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}")
    real.chmod(0o600)
    p = home / ".claude" / "settings.json"
    p.parent.mkdir()
    p.symlink_to(real)
    agent_hooks.install("claude", **quiet)
    assert p.is_symlink() and "loadcap" in real.read_text() and stat.S_IMODE(real.stat().st_mode) == 0o600


def test_config_folder_variables_are_honoured(home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "cc"))
    assert agent_hooks.hook_path("codex") == str(home / "cx" / "hooks.json")
    assert agent_hooks.hook_path("claude") == str(home / "cc" / "settings.json")


def test_the_installed_command_exits_0_when_loadcap_is_gone(home, monkeypatch, tmp_path):
    """A missing script would be exit status 2, which blocks the agent's command."""
    for script, python in ((str(tmp_path / "gone.py"), None), (agent_hooks.SCRIPT, "/gone/python"), (agent_hooks.SCRIPT, "/usr/bin/false")):
        with monkeypatch.context() as m:
            m.setattr(agent_hooks, "SCRIPT", script)
            if python:
                m.setattr(agent_hooks.sys, "executable", python)
            cmd = agent_hooks.hook_command("claude", 0)
        for shell in ("/bin/sh", "/bin/zsh"):
            if os.path.exists(shell):
                p = subprocess.run([shell, "-c", cmd], input=b"{}", stdout=subprocess.PIPE)
                assert p.returncode == 0 and not p.stdout


def test_cli_hooks_flag(home, capsys):
    def run(*a):
        with pytest.raises(SystemExit) as e:
            cli.main(["agents"] + list(a))
        assert e.value.code == 0
        return capsys.readouterr().out
    codex, claude, md = home / ".codex" / "hooks.json", home / ".claude" / "settings.json", home / ".codex" / "AGENTS.md"
    run("install", "--codex")
    assert md.exists() and not codex.exists()               # only with --hooks
    out = run("install", "--all", "--hooks")
    assert codex.exists() and claude.exists() and "/hooks" in out and "gemini: loadcap has no hook" in out
    run("uninstall", "--codex", "--hooks")
    assert not codex.exists() and claude.exists() and agents_block(md)
    run("uninstall", "--codex", "--claude")
    assert not claude.exists() and not agents_block(md)


def agents_block(p):
    return "loadcap:begin" in p.read_text()


def test_plugin_files_agree_with_the_package():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    def load(*p):
        with open(os.path.join(root, *p)) as f:
            return json.load(f)
    a, b = load("loadcap", "agents", ".claude-plugin", "plugin.json"), load("loadcap", "agents", ".codex-plugin", "plugin.json")
    assert a["name"] == b["name"] == "loadcap" and a["version"] == b["version"] == __version__ and a["description"] == b["description"]
    assert load(".claude-plugin", "marketplace.json")["plugins"][0]["source"] == "./loadcap/agents"
    assert load(".agents", "plugins", "marketplace.json")["plugins"][0]["source"]["path"] == "./loadcap/agents"
    for name, agent in (("hooks.json", "claude"), ("codex.json", "codex")):
        cmd = load("loadcap", "agents", "hooks", name)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert re.search(r"/hooks/pre_tool_use\.py\" %s 2>/dev/null \|\| exit 0$" % agent, cmd)


def test_directory_plugin_holds_only_what_claudes_directory_takes():
    """The one listed in Claude's plugin directory: there, only verified organizations may ship hooks or scripts."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    top = os.path.join(root, "packaging", "claude-directory")
    files = sorted(os.path.relpath(os.path.join(d, f), top).replace(os.sep, "/") for d, _, fs in os.walk(top) for f in fs)
    texts = ["README.md", "skills/loadcap/SKILL.md", "skills/setup/SKILL.md"]
    assert files == sorted([".claude-plugin/icon.png", ".claude-plugin/plugin.json"] + texts)
    with open(os.path.join(top, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["name"] == "loadcap" and manifest["version"] == __version__
    assert not {"hooks", "mcpServers", "commands", "network"} & set(manifest)
    assert os.path.isfile(os.path.join(top, manifest["icon"])) and manifest["privacyPolicyUrl"].endswith("/README.md#privacy")
    for name in texts:
        with open(os.path.join(top, name), encoding="utf-8") as f:
            assert not re.search(r"(?m)!`|^#!", f.read()), name         # a shell line that Claude Code would run by itself
