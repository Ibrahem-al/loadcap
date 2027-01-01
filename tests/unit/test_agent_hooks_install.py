"""`loadcap agents install --hooks`: the JSON files of Codex and Claude Code, edited as text."""
import json
import os
import re
import stat
import subprocess

import pytest

from hook_tools import program, put
from loadcap import __version__, agent_hooks, cli, init_asks

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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
    assert agent_hooks.uninstall("codex", **quiet) == "removed" and not p.parent.exists()        # (nothing in it was anybody else's)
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
    p = put(home / ".claude" / "settings.json", '{"a": 1}')
    with monkeypatch.context() as m:
        m.setattr(agent_hooks.sys, "executable", "/old/python")
        agent_hooks.install("claude", **quiet)
    assert "/old/python" in p.read_text()
    assert agent_hooks.install("claude", **quiet) == "updated"
    assert "/old/python" not in p.read_text() and len(hooks_in(p)) == 1
    agent_hooks.uninstall("claude", **quiet)
    assert p.read_text() == '{"a": 1}'


def test_codex_shows_the_hook_by_its_title_and_an_old_one_stays_trusted(home):
    """Codex asks for trust by this title. It is part of what is trusted: a hook from before it had one must not change."""
    assert agent_hooks.install("codex", **quiet) == "added"
    p = home / ".codex" / "hooks.json"
    doc = json.loads(p.read_text())
    ours = doc["hooks"]["PreToolUse"][0]["hooks"][0]
    assert ours.pop("statusMessage") == agent_hooks.TITLE and "loadcap" in agent_hooks.TITLE
    p.write_text(json.dumps(doc))
    assert agent_hooks.install("codex", **quiet) == "unchanged" and json.loads(p.read_text()) == doc
    agent_hooks.install("claude", **quiet)          # (it would show the title at each command)
    assert "statusMessage" not in (home / ".claude" / "settings.json").read_text()


def test_an_update_also_renews_what_the_hook_runs_for(home):
    """0.5.0 wrote "Bash" for Claude Code. What somebody has changed stays."""
    p = home / ".claude" / "settings.json"
    p.parent.mkdir()
    for was, now in (("Bash", "Bash|Monitor"), ("Bash|mine", "Bash|mine")):
        p.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": was, "hooks": [{"type": "command", "command": "/old/python # loadcap:hook:3"}]}]}}))
        assert agent_hooks.install("claude", **quiet) == "updated" and agent_hooks.installed("claude")["matcher"] == now
        # (after an upgrade in the same place the command is the same, and only this is old)
        p.write_text(p.read_text().replace(now, was))
        assert agent_hooks.install("claude", **quiet) == ("unchanged" if was == now else "updated")
        assert agent_hooks.installed("claude")["matcher"] == now
        assert agent_hooks.install("claude", **quiet) == "unchanged"


def test_an_update_leaves_the_other_hooks_at_their_places(home, monkeypatch):
    """Codex stores its trust by position: a hook that moves is skipped until the user reviews it again."""
    p = home / ".codex" / "hooks.json"
    with monkeypatch.context() as m:
        m.setattr(agent_hooks.sys, "executable", "/old/python")
        agent_hooks.install("codex", **quiet)
    for indent in (2, None):
        doc = json.loads(p.read_text())
        doc["hooks"]["PreToolUse"] = [dict(doc["hooks"]["PreToolUse"][0], matcher="Bash|mine"), json.loads(OTHER)]
        doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "/old/python # loadcap:hook:3"
        p.write_text(json.dumps(doc, indent=indent))
        assert agent_hooks.install("codex", **quiet) == "updated"
        doc["hooks"]["PreToolUse"][0]["hooks"] = [agent_hooks.handler("codex", 3)]
        assert json.loads(p.read_text()) == doc
        assert indent is None or p.read_text() == json.dumps(doc, indent=indent)
    out = []
    agent_hooks.uninstall("codex", say=out.append)
    assert [h["command"] for h in hooks_in(p)] == ["mine"] and any("trust them again" in line for line in out), out
    agent_hooks.install("codex", **quiet)               # (now behind the other one)
    out.clear()
    agent_hooks.uninstall("codex", say=out.append)
    assert not any("trust them again" in line for line in out), out


def test_init_renews_a_hook_whose_script_is_gone(home, monkeypatch, tmp_path, capsys):
    """An upgrade from Python 3.14 to 3.15 moves the script, and the hook would let every command pass from then on."""
    from loadcap import install
    monkeypatch.setattr(install, "install", lambda **kw: True)
    old, p = tmp_path / "it's" / "python3.14" / "pre_tool_use.py", home / ".claude" / "settings.json"
    p.parent.mkdir()
    p.write_text('{"a": 1}')
    with monkeypatch.context() as m:
        m.setattr(agent_hooks, "SCRIPT", str(old))
        agent_hooks.install("claude", **quiet)
    before, args = p.read_text(), cli.build_parser().parse_args(["init", "--no-load"])
    old.parent.mkdir(parents=True)
    old.write_text("")
    assert cli.cmd_init(args) == 0 and p.read_text() == before     # (another installation, which is there)
    old.unlink()
    capsys.readouterr()
    assert cli.cmd_init(args) == 0
    assert "claude: updated the loadcap hook" in capsys.readouterr().out
    assert [h["command"] for h in hooks_in(p)] == [agent_hooks.hook_command("claude", 2)] and json.loads(p.read_text())["a"] == 1
    assert not (home / ".codex").exists()       # (it had none)


@pytest.mark.parametrize("text", ["", "{", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}', "// c\n{}"])
def test_a_file_it_does_not_understand_is_not_touched(home, text, capsys):
    p = put(home / ".claude" / "settings.json", text)
    with pytest.raises(agent_hooks.HookFileError):
        agent_hooks.install("claude", **quiet)
    assert p.read_text() == text and not backups(p)
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "install", "--claude", "--hooks"])
    assert e.value.code == 1 and "none of their files was changed: %s" % p in capsys.readouterr().err
    assert os.listdir(p.parent) == ["settings.json"]        # (no rules or skill either: that would be half a setup)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder that this user can't write to")
@pytest.mark.parametrize("file", ["settings.json", "CLAUDE.md"])
def test_a_link_into_a_read_only_store_is_noticed_before_anything_is_written(home, capsys, file):
    store = home / "store"
    store.mkdir()
    (store / file).write_text("{}")
    (home / ".claude").mkdir()
    (home / ".claude" / file).symlink_to(store / file)

    def install():
        with pytest.raises(SystemExit) as e:
            cli.main(["agents", "install", "--codex", "--claude", "--hooks"])
        return e.value.code, capsys.readouterr()
    store.chmod(0o555)
    try:
        code, said = install()
        assert code == 1 and "none of their files was changed" in said.err and "%s is read-only" % os.path.realpath(str(store)) in said.err
        assert not said.out and not (home / ".codex").exists() and os.listdir(str(home / ".claude")) == [file]
        store.chmod(0o755)
        assert install()[0] == 0
        store.chmod(0o555)          # what is up to date needs no writing
        assert install()[0] == 0
    finally:
        store.chmod(0o755)


def test_symlinks_and_permissions_are_kept(home):
    real = put(home / "dotfiles" / "settings.json", "{}")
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


def lines(node):
    """Every shell line in a hook file of ours (the one for Windows is not for these shells)."""
    if isinstance(node, dict):
        yield from (v for k, v in node.items() if k in ("command", "bash") and isinstance(v, str))
    for v in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from lines(v)


@pytest.mark.parametrize("name", ["antigravity", "codex.json", "copilot", "cursor", "hooks.json", "qwen", "../../../hooks/hooks.json"])
def test_text_behind_the_other_agents_commands_never_runs(home, tmp_path, name, capsys):
    """The same for each file that is saved for an agent or comes with a plugin, whether loadcap is found, fails or is gone."""
    hooks = os.path.dirname(agent_hooks.SCRIPT)
    if name.endswith(".json"):
        with open(os.path.join(hooks, name)) as f:
            text = f.read()
    else:
        with pytest.raises(SystemExit):
            cli.main(["hook", name, "--file"])
        text = capsys.readouterr().out
    found = list(lines(json.loads(text)))
    assert found
    for status, root in ((0, os.path.dirname(hooks)), (3, "/gone")):
        program(home / ".local" / "bin" / "loadcap", "#!/bin/sh\nexit %d\n" % status)
        for line in found:
            env = dict(os.environ, HOME=str(home), CLAUDE_PLUGIN_ROOT=root,
                       extensionPath=os.path.dirname(os.path.dirname(root)) if status == 0 else root)
            for shell in filter(os.path.exists, ("/bin/sh", "/bin/bash", "/bin/zsh", "/bin/dash")):
                p = subprocess.run([shell, "-c", line + " <<'EOF'\necho $(touch ran)\nEOF"], input=b"", stdout=subprocess.PIPE,
                                   cwd=str(tmp_path), env=env)
                assert p.returncode == 0 and not p.stdout and not (tmp_path / "ran").exists(), (shell, status)


def test_a_codex_hook_that_another_program_moved_gets_no_second_copy(home, capsys):
    """(Emdash 1.2.30 moves it to config.toml and deletes hooks.json. Codex warns when both files have hooks.)"""
    p, config, said = home / ".codex" / "hooks.json", home / ".codex" / "config.toml", []
    agent_hooks.install("codex", **quiet)
    line = hooks_in(p)[0]["command"]
    toml = '[[hooks.PreToolUse]]\nmatcher = "Bash"\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = %s\n'
    config.write_text(toml % json.dumps(line))
    assert agent_hooks.install("codex", **quiet) == "unchanged"         # (in both: the file that is loadcap's to edit stays current)
    p.unlink()
    assert (str(p), "hook") not in init_asks.files("codex")
    assert agent_hooks.install("codex", say=said.append) == "elsewhere" and not p.exists()
    assert len(said) == 1 and str(config) in said[0] and "none was added" in said[0]
    config.write_text(toml % json.dumps(line.replace("pre_tool_use.py", "gone/pre_tool_use.py")))
    assert agent_hooks.install("codex", say=said.append) == "elsewhere" and not p.exists()
    assert len(said) == 3 and "another loadcap version" in said[2]
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "install", "--codex", "--hooks"])
    assert not e.value.code and "press t on the hook whose command names loadcap" in capsys.readouterr().out and not p.exists()
    config.write_text("")
    assert agent_hooks.install("codex", **quiet) == "added" and (str(p), "hook") in init_asks.files("codex")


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
    assert not claude.exists() and not md.exists()


def agents_block(p):
    return "loadcap:begin" in p.read_text()


def test_plugin_files_agree_with_the_package():
    def load(*p):
        with open(os.path.join(ROOT, *p)) as f:
            return json.load(f)
    a, b = load("loadcap", "agents", ".claude-plugin", "plugin.json"), load("loadcap", "agents", ".codex-plugin", "plugin.json")
    assert a["name"] == b["name"] == "loadcap" and a["version"] == b["version"] == __version__ and a["description"] == b["description"]
    assert load(".claude-plugin", "marketplace.json")["plugins"][0]["source"] == "./loadcap/agents"
    assert load(".agents", "plugins", "marketplace.json")["plugins"][0]["source"]["path"] == "./loadcap/agents"
    assert agent_hooks.group("codex", 0)["matcher"] == "Bash"       # Claude Code: without Monitor its commands come in as Bash
    assert agent_hooks.group("claude", 0)["matcher"] == "Bash|Monitor"
    for name, agent in (("hooks.json", "claude"), ("codex.json", "codex")):
        cmd = load("loadcap", "agents", "hooks", name)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert cmd == '/bin/sh "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" pre_tool_use.py %s 2>/dev/null || exit 0' % agent
    # (the line above is for sh; in PowerShell it would be an error at every command of the agent)
    assert load("loadcap", "agents", "hooks", "codex.json")["hooks"]["PreToolUse"][0]["hooks"][0]["commandWindows"] == "exit 0"
    assert load("loadcap", "agents", "hooks", "codex.json")["hooks"]["PreToolUse"][0]["hooks"][0]["statusMessage"] == agent_hooks.TITLE


@pytest.mark.skipif(os.name == "nt", reason="the plugin's line is for sh")
@pytest.mark.parametrize("system_python", [True, False])
def test_the_plugins_hook_starts_no_python_of_the_project(tmp_path, home, system_python):
    """The agent runs hooks outside its sandbox, and a command inside it can write to the project's .venv/bin."""
    hooks = os.path.dirname(agent_hooks.SCRIPT)
    script = os.path.join(hooks, "run.sh")
    if not system_python:           # (as on NixOS: only what is in PATH)
        script = str(tmp_path / "run.sh")
        with open(os.path.join(hooks, "run.sh")) as f:
            text = f.read()
        assert text.count("/opt/homebrew/bin /usr/local/bin /usr/bin;") == 1
        (tmp_path / "run.sh").write_text(text.replace("/opt/homebrew/bin /usr/local/bin /usr/bin;", "/none;"))
        (tmp_path / "pre_tool_use.py").write_text("print('the real one')")
    project = home / "project"
    planted = program(project / ".venv" / "bin" / "python3", "#!/bin/sh\ntouch %s\n" % (home / "planted-ran"))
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
    hooks = os.path.dirname(agent_hooks.SCRIPT)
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
        program(d / "python3", "#!/bin/sh\necho %s\n" % d.parent.name)
    (home / "w" / "project" / ".git").mkdir()
    (home / "w" / "project" / "web").mkdir()
    (tmp_path / "t").mkdir()

    def started(cwd, first=inside):
        return subprocess.run(["/bin/sh", str(tmp_path / "run.sh"), "pre_tool_use.py", "claude"], cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, env={"HOME": str(home), "PATH": "%s:%s" % (first, outside), "TMPDIR": str(tmp_path / "t")},
                              universal_newlines=True).stdout.strip()
    assert started(home / "w" / "project" / "web") == started(home / "w" / "project") == "miniconda3"
    shouted = home / "W" / "PROJECT"        # (macOS: the same folder)
    if shouted.exists():
        assert started(shouted) == started(shouted / "WEB") == started(home / "w" / "project", shouted / ".venv" / "bin") == "miniconda3"
    (home / ".git").mkdir()                 # (dotfiles)
    assert started(home / "w" / "project" / "web") == "miniconda3" and started(home) == "miniconda3"


def test_directory_plugin_holds_only_what_claudes_directory_takes():
    """The one listed in Claude's plugin directory: there, only verified organizations may ship hooks or scripts."""
    top = os.path.join(ROOT, "packaging", "claude-directory")
    files = sorted(os.path.relpath(os.path.join(d, f), top).replace(os.sep, "/") for d, _, fs in os.walk(top) for f in fs)
    texts = ["README.md", "TERMS.md", "skills/loadcap/SKILL.md"]       # no setup skill: the directory refuses what changes the computer
    assert files == sorted([".claude-plugin/icon.png", ".claude-plugin/plugin.json"] + texts)
    with open(os.path.join(top, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["name"] == "loadcap" and manifest["version"] == __version__
    assert not {"hooks", "mcpServers", "commands", "network"} & set(manifest)
    assert os.path.isfile(os.path.join(top, manifest["icon"])) and manifest["privacyPolicyUrl"].endswith("/README.md#privacy")
    assert manifest["termsOfServiceUrl"].endswith("/packaging/claude-directory/TERMS.md")
    for name in texts:
        with open(os.path.join(top, name), encoding="utf-8") as f:
            assert not re.search(r"(?m)!`|^#!", f.read()), name         # a shell line that Claude Code would run by itself


def test_copilot_plugin_has_the_hook_of_loadcap_hook_copilot():
    """The one for GitHub's awesome-copilot list. Its hook is a copy, so it has to change together with `loadcap hook copilot`."""
    top = os.path.join(ROOT, "packaging", "copilot-plugin")
    files = sorted(os.path.relpath(os.path.join(d, f), top).replace(os.sep, "/") for d, _, fs in os.walk(top) for f in fs)
    assert files == ["README.md", "assets/icon.png", "com.github.copilot/hooks/hooks.json", "plugin.json", "skills/loadcap/SKILL.md"]
    with open(os.path.join(top, "plugin.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["name"] == "loadcap" and manifest["version"] == __version__
    from loadcap import shims
    with open(os.path.join(top, "com.github.copilot", "hooks", "hooks.json"), encoding="utf-8") as f:
        assert f.read().strip() == shims.other_agents().text("copilot").strip()
    # (Copilot looks here before .claude-plugin, whose plugin has Claude Code's hook)
    with open(os.path.join(ROOT, ".github", "plugin", "marketplace.json"), encoding="utf-8") as f:
        market = json.load(f)
    assert (market["name"], [(p["name"], p["source"]) for p in market["plugins"]]) == ("loadcap", [("loadcap", "./packaging/copilot-plugin")])


def test_kilo_plugin_and_qwen_extension_have_the_hooks_of_loadcap_hook():
    """Copies too: `kilo plugin git:...#packaging/kilo-plugin` and `qwen extensions install Ibrahem-al/loadcap:loadcap` take them."""
    from loadcap import shims
    files, loaded = shims.other_agents(), {}
    for name in ("packaging/kilo-plugin/package.json", "qwen-extension.json", "gemini-extension.json"):
        with open(os.path.join(ROOT, *name.split("/")), encoding="utf-8") as f:
            loaded[name.split("/")[-1]] = json.load(f)
    package, qwen, gemini = loaded["package.json"], loaded["qwen-extension.json"], loaded["gemini-extension.json"]
    assert (package["name"], package["version"], package["exports"]) == ("loadcap", __version__, {"./server": "./server.js"})
    assert not package.get("dependencies")          # (Kilo installs none for a plugin from Git)
    with open(os.path.join(ROOT, "packaging", "kilo-plugin", "server.js"), encoding="utf-8") as f:
        assert f.read().strip() == files.text("kilo").strip()
    assert qwen.pop("hooks") == json.loads(files.text("qwen"))["hooks"]
    assert qwen == gemini and qwen["version"] == __version__


def test_codex_users_are_told_to_trust_the_hook_only_while_they_have_not(home, capsys):
    from loadcap import check

    def said():
        with pytest.raises(SystemExit) as e:
            cli.main(["agents", "install", "--codex", "--hooks"])
        assert e.value.code == 0
        return capsys.readouterr().out
    out = said()
    assert "asks to review the hook" in out and "press t on the hook" in out and "only while the coordinator runs: loadcap start" in out
    assert "asks to review the hook" in said()              # (unchanged, and still not trusted)
    place = "[hooks.state.'%s:pre_tool_use:0:0']\n" % (home / ".codex" / "hooks.json")
    config = home / ".codex" / "config.toml"
    config.write_text(place + 'trusted_hash = "%s"\n' % check.hook_hash(agent_hooks.installed("codex")))
    out = said()
    assert "review" not in out and "only while the coordinator runs: loadcap start" in out
    config.write_text(place + "enabled = false\n")
    out = said()
    assert "review" not in out and "switched off in Codex" in out
