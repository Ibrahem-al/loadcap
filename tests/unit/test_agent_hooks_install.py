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
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME"):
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
    assert e.value.code == 1 and "none of their files was changed: %s" % p in capsys.readouterr().err
    assert os.listdir(p.parent) == ["settings.json"]        # (no rules or skill either: that would be half a setup)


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


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash", "/bin/zsh", "/bin/dash"])
def test_text_behind_the_claude_command_never_runs(home, tmp_path, shell):
    """Cursor runs Claude Code's hooks too and can hand over the event as a heredoc behind the command."""
    if not os.path.exists(shell):
        pytest.skip("no " + shell)
    event = json.dumps({"tool_name": "Shell", "tool_input": {"command": "echo $(touch ran)"}})
    cmd = agent_hooks.hook_command("claude", 0) + " <<'EOF'\n" + event + "\nEOF"
    p = subprocess.run([shell, "-c", cmd], input=b"", stdout=subprocess.PIPE, cwd=str(tmp_path))
    assert p.returncode == 0 and not p.stdout and not (tmp_path / "ran").exists()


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
    assert codex.exists() and claude.exists() and "/hooks" in out and "gemini extensions install" in out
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
        assert cmd == '/bin/sh "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" pre_tool_use.py %s 2>/dev/null || exit 0' % agent
    # (the line above is for sh; in PowerShell it would be an error at every command of the agent)
    assert load("loadcap", "agents", "hooks", "codex.json")["hooks"]["PreToolUse"][0]["hooks"][0]["commandWindows"] == "exit 0"


@pytest.mark.skipif(os.name == "nt", reason="the plugin's line is for sh")
@pytest.mark.parametrize("system_python", [True, False])
def test_the_plugins_hook_starts_no_python_of_the_project(tmp_path, home, system_python):
    """The agent runs hooks outside its sandbox, and a command inside it can write to the project's .venv/bin."""
    hooks = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "loadcap", "agents", "hooks")
    script = os.path.join(hooks, "run.sh")
    if not system_python:           # (as on NixOS: only what is in PATH)
        script = str(tmp_path / "run.sh")
        with open(os.path.join(hooks, "run.sh")) as f:
            text = f.read()
        assert text.count("/opt/homebrew/bin /usr/local/bin /usr/bin;") == 1
        (tmp_path / "run.sh").write_text(text.replace("/opt/homebrew/bin /usr/local/bin /usr/bin;", "/none;"))
        (tmp_path / "pre_tool_use.py").write_text("print('the real one')")
    project = home / "project"
    (project / ".venv" / "bin").mkdir(parents=True)
    planted = project / ".venv" / "bin" / "python3"
    planted.write_text("#!/bin/sh\ntouch %s\n" % (home / "planted-ran"))
    planted.chmod(0o755)
    with open(os.path.join(hooks, "hooks.json")) as f:
        line = json.load(f)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    line = line.replace("${CLAUDE_PLUGIN_ROOT}/hooks/run.sh", script)
    r = subprocess.run(["sh", "-c", line], cwd=str(project), input=b'{"tool_name": "Bash", "tool_input": {"command": "ls"}}', stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env={"HOME": str(home), "PATH": ".venv/bin:%s:/usr/bin:/bin" % planted.parent})
    assert (r.returncode, r.stderr) == (0, b"") and not (home / "planted-ran").exists()
    assert r.stdout == (b"" if system_python else b"the real one\n")


@pytest.mark.skipif(os.name == "nt", reason="the plugin's line is for sh")
def test_the_plugins_hook_in_a_folder_of_a_project_and_in_the_home_folder(tmp_path, home):
    """The project is the Git repository around the current folder. When it is the home folder, pyenv and conda in there still count."""
    hooks = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "loadcap", "agents", "hooks")
    with open(os.path.join(hooks, "run.sh")) as f:
        text = f.read()
    text = text.replace("/opt/homebrew/bin /usr/local/bin /usr/bin;", "/none;")
    temporary = "/tmp/* | /var/tmp/* | /private/tmp/* | /private/var/tmp/* | /private/var/folders/* | /dev/shm/*"
    assert text.count(temporary) == 1       # (this test is in one)
    text = text.replace(temporary, "/none/*")
    (tmp_path / "run.sh").write_text(text)
    (tmp_path / "pre_tool_use.py").write_text("")
    inside, outside = home / "w" / "project" / ".venv" / "bin", home / "miniconda3" / "bin"
    for d in (inside, outside):
        d.mkdir(parents=True)
        (d / "python3").write_text("#!/bin/sh\necho %s\n" % d.parent.name)
        (d / "python3").chmod(0o755)
    (home / "w" / "project" / ".git").mkdir()
    (home / "w" / "project" / "web").mkdir()
    (tmp_path / "t").mkdir()

    def started(cwd):
        return subprocess.run(["/bin/sh", str(tmp_path / "run.sh"), "pre_tool_use.py", "claude"], cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, env={"HOME": str(home), "PATH": "%s:%s" % (inside, outside), "TMPDIR": str(tmp_path / "t")},
                              universal_newlines=True).stdout.strip()
    assert started(home / "w" / "project" / "web") == started(home / "w" / "project") == "miniconda3"
    (home / ".git").mkdir()                 # (dotfiles)
    assert started(home / "w" / "project" / "web") == "miniconda3" and started(home) == "miniconda3"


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


def test_codex_users_are_told_that_the_coordinator_has_to_run(home, capsys):
    from loadcap import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "install", "--codex", "--hooks"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "trust it" in out and "only while the coordinator runs: loadcap start" in out
