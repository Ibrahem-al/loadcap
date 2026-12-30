"""The Gemini CLI extension: gemini-extension.json, hooks/hooks.json and loadcap/agents/hooks/gemini.py."""
import json
import os
import subprocess
import sys

import pytest

from loadcap import __version__, agent_hooks, agents, cli

HOOKS = os.path.dirname(agent_hooks.SCRIPT)
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HOOKS)))
SCRIPT = os.path.join(HOOKS, "gemini.py")
sys.path.insert(0, HOOKS)
import gemini  # noqa: E402
sys.path.remove(HOOKS)

SETTINGS = {"backends": {"mac": True}, "max_cpu_cores": 0, "max_ram_gb": 0, "ram_headroom_gb": 0.1}


def load(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def proj(tmp_path, home, monkeypatch):
    """A project, fake tools and a fake loadcap on the PATH, a coordinator that answers, and a session's record."""
    for k in ("GEMINI_CLI_HOME", "LOADCAP_HOOK", "PYTHONPATH"):
        monkeypatch.delenv(k, raising=False)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for n in ("loadcap", "cargo", "npx", "npm", "docker"):
        (bin_ / n).write_text("#!/bin/sh\n")
        (bin_ / n).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_))
    monkeypatch.setattr(gemini.hook, "coordinator_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr(gemini, "rules_in_flags", lambda: False)
    d = tmp_path / "proj"
    d.mkdir()
    record(d)
    return d


def record(proj, *calls):
    """calls: (name, args, status), one second apart; as Gemini CLI writes them, first scheduled and then done."""
    lines = [{"sessionId": "s1"}]
    for i, (name, args, status) in enumerate(calls):
        for s, ms in (("scheduled", 0), (status, 500)):
            call = {"id": "c%d" % i, "name": name, "args": args, "status": s, "timestamp": "2026-12-26T10:00:%02d.%03dZ" % (i, ms)}
            lines.append({"id": "m%d" % i, "type": "gemini", "toolCalls": [call]})
    (proj.parent / "session.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))


def ask(proj, command, **tool_input):
    """The command as it runs in the end: the new one, or None when it stays as it is."""
    out = gemini.before_tool({"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "cwd": str(proj), "session_id": "s1",
                              "transcript_path": str(proj.parent / "session.jsonl"), "tool_input": dict(tool_input, command=command)})
    if out is None:
        return None
    out = out["hookSpecificOutput"]
    assert out["hookEventName"] == "BeforeTool" and {k: v for k, v in out["tool_input"].items() if k != "command"} == tool_input
    return out["tool_input"]["command"]


# ------------------------------------------------------------------------------------------------- the files
def test_extension_files_agree_with_the_package():
    ext, plugin = load("gemini-extension.json"), load("loadcap", "agents", ".claude-plugin", "plugin.json")
    assert ext["name"] == "loadcap" and ext["version"] == plugin["version"] == __version__
    assert os.path.join(ROOT, ext["contextFileName"]) == agents.RULES
    server = ext["mcpServers"]["loadcap"]
    assert (server["command"], server["args"], server["cwd"]) == (
        "/bin/sh", ["loadcap/agents/hooks/run.sh", "mcp", "${workspacePath}"], "${extensionPath}")
    hooks = load("hooks", "hooks.json")["hooks"]
    assert set(hooks) == {"SessionStart", "BeforeTool"} and hooks["BeforeTool"][0]["matcher"] == "^run_shell_command$"
    for event in hooks.values():
        handler = event[0]["hooks"][0]
        assert handler["timeout"] == 10000                      # milliseconds here, seconds in Claude Code and Codex
        assert handler["command"].endswith('/loadcap/agents/hooks/run.sh" gemini.py 2>/dev/null || exit 0')


def run_hook(event, **env):
    """The command from hooks.json, as Gemini CLI runs it."""
    handler = load("hooks", "hooks.json")["hooks"][event["hook_event_name"]][0]["hooks"][0]
    r = subprocess.run(["bash", "-c", handler["command"].replace("${extensionPath}", ROOT)], input=json.dumps(event).encode(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    assert r.returncode == 0 and r.stderr == b""
    return json.loads(r.stdout) if r.stdout else None


def test_the_mcp_server_starts_with_no_python_of_the_project(tmp_path, home):
    server = load("gemini-extension.json")["mcpServers"]["loadcap"]
    planted = tmp_path / ".venv" / "bin" / "python3"
    planted.parent.mkdir(parents=True)
    planted.write_text("#!/bin/sh\ntouch '%s'\n" % (tmp_path / "ran"))
    planted.chmod(0o755)
    (tmp_path / "json.py").write_text("open(%r, 'w')\n" % str(tmp_path / "ran"))
    args = [a.replace("${workspacePath}", str(tmp_path)) for a in server["args"]]
    ask = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}}
    r = subprocess.run([server["command"]] + args, cwd=ROOT, input=json.dumps(ask).encode() + b"\n", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env={"HOME": str(home), "PATH": "%s:%s:/usr/bin:/bin" % (planted.parent, os.path.dirname(sys.executable)),
                            "PYTHONPATH": str(tmp_path)})
    assert not (tmp_path / "ran").exists()
    if r.returncode == 0 and not r.stdout:
        assert b"no python3 (3.9 or newer)" in r.stderr        # (this machine has none outside of the project)
    else:
        assert json.loads(r.stdout)["result"]["serverInfo"]["name"] == "loadcap", r.stderr


def test_without_loadcap_one_sentence_and_no_failures(tmp_path, home):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    if any(os.path.exists(os.path.join(d, "loadcap")) for d in ("/usr/bin", "/opt/homebrew/bin", "/usr/local/bin")):
        pytest.skip("loadcap is installed for the whole machine")
    out = run_hook({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(tmp_path)}, **env)
    assert out["systemMessage"].startswith("loadcap is not installed yet") and "pipx install git+https" in out["systemMessage"]
    assert "without `loadcap run`" in out["hookSpecificOutput"]["additionalContext"]
    assert run_hook({"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "cwd": str(tmp_path),
                     "tool_input": {"command": "cargo build"}}, **env) is None


def test_the_hook_leaves_no_file_in_the_extension(tmp_path, home):
    before = sorted(os.listdir(HOOKS))
    run_hook({"hook_event_name": "SessionStart", "cwd": str(tmp_path)}, HOME=str(home), PATH="/usr/bin:/bin")
    assert sorted(os.listdir(HOOKS)) == before          # Gemini CLI switches off an extension whose folder has changed


def test_the_script_fails_open(home):
    for text in (b"", b"{", b"[]", b'{"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": 3}}'):
        r = subprocess.run([sys.executable, "-S", "-E", "-B", SCRIPT], input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env={"HOME": str(home), "PATH": "/usr/bin:/bin"})
        assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")


# ----------------------------------------------------------------------------------------- wrapping commands
def test_heavy_commands_are_wrapped(proj):
    assert ask(proj, "cargo build", description="Build").endswith("/bin/loadcap run --cpu %d --ram %g --label 'cargo build' -- cargo build"
                                                                  % gemini.hook.lease_size(*gemini.hook.usual("cargo build"), SETTINGS))
    assert ask(proj, "ls") is None
    (proj / "web").mkdir()
    (proj / "web" / "package.json").write_text('{"scripts": {"build": "next build"}}')
    assert ask(proj, "npm run build") is None
    assert ask(proj, "npm run build", dir_path="web").endswith("-- npm run build")


@pytest.mark.parametrize("file, text", [
    ("settings.json", '{\n  // mine\n  "tools": {"allowed": ["run_shell_command(cargo)"]}\n}'),
    ("settings.json", '{"tools": {"core": ["ShellTool(cargo build)"]}}'),
    ("policies/a.toml", '[[rule]]\ntoolName = "run_shell_command"\ncommandPrefix = "cargo"\ndecision = "deny"\n'),
    ("policies/a.toml", "[[rule]]\ncommandPrefix = [\n  'git', # [x]\n  \"cargo build\",\n]\n"),
    ("policies/a.toml", '[[rule]]\ncommandRegex = "cargo\\\\s+(build|test)"\n'),
    ("policies/a.toml", "[[rule]]\nargsPattern = '\"command\":\"cargo b'\n"),
    ("extensions/x/policies/a.toml", '[[rule]]\ncommandPrefix = "cargo"\n'),
    ("settings.json", '{"tools": {"exclude": ["run_shell_command(cd . && cargo build)"]}}'),       # (the whole line)
    ("policies/a.toml", '[[rule]]\ncommandPrefix = "cd . && cargo"\ndecision = "deny"\n'),
])
@pytest.mark.parametrize("where", ["home", "project"])
def test_commands_with_a_rule_are_left_alone(proj, home, file, text, where):
    path = (home if where == "home" else proj) / ".gemini" / file
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert ask(proj, "cd . && cargo build") is None
    assert ask(proj, "docker build .")


@pytest.mark.parametrize("key", ["policyPaths", "adminPolicyPaths"])
def test_policy_files_in_other_places_keep_every_command_as_it_is(proj, home, key):
    (home / ".gemini").mkdir()
    settings = home / ".gemini" / "settings.json"
    settings.write_text('{"%s": []}' % key)
    assert ask(proj, "cargo build")
    settings.write_text('{\n  "%s": [\n    "~/rules/team.toml"\n  ]\n}' % key)
    assert ask(proj, "cargo build") is None


def test_rules_that_do_not_name_the_command_do_not_matter(proj, home):
    d = home / ".gemini" / "policies"
    d.mkdir(parents=True)
    (d / "a.toml").write_text('[[rule]]\ntoolName = "run_shell_command"\ncommandPrefix = ["git", "cargo fmt"]\n[[rule]]\n'
                              'commandRegex = "npm .*"\n[[rule]]\ncommandPrefix = "loadcap run"\n')
    assert ask(proj, "cargo build")


def test_rules_given_as_flags(proj, monkeypatch):
    """`gemini -p --allowed-tools ...`: the hook finds the flag in the process above its shell."""
    monkeypatch.undo()
    code = ("import subprocess, sys; subprocess.run(['/bin/sh', '-c', '%s -c \"import sys; sys.path.insert(0, sys.argv[1]); import gemini; "
            "print(gemini.rules_in_flags())\" %s; true'])" % (sys.executable, HOOKS))
    for flags, want in ((["--yolo"], "False"), (["--allowed-tools", "run_shell_command(cargo)"], "True")):
        out = subprocess.run([sys.executable, "-B", "-c", code] + flags, stdout=subprocess.PIPE,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1")).stdout
        assert out.decode().strip() == want, flags


# ------------------------------------------------------------------------- Gemini CLI's own check of build files
EDIT = ("write_file", {"file_path": "package.json"}, "success")


@pytest.mark.parametrize("calls, wrapped", [
    ([], True),
    ([("write_file", {"file_path": "README.md"}, "success"), ("read_file", {"file_path": "package.json"}, "success")], True),
    ([EDIT], False),
    ([("replace", {"file_path": "sub/Cargo.toml"}, "scheduled")], False),               # in the same turn as the build
    ([("write_file", {"file_path": "package.json"}, "cancelled")], True),
    ([EDIT, ("run_shell_command", {"command": "cd web && npx next build"}, "success")], True),       # Gemini CLI has asked
    ([EDIT, ("run_shell_command", {"command": "npx next build"}, "cancelled")], False),
    ([EDIT, ("run_shell_command", {"command": "echo npx"}, "success")], False),
    ([EDIT, ("run_shell_command", {"command": "loadcap run -- npx next build"}, "success")], False),   # it could not see that one
    ([EDIT, ("run_shell_command", {"command": "npm test"}, "success"), EDIT], False),
])
def test_the_first_build_after_a_build_file_changed_stays_visible_to_gemini(proj, calls, wrapped):
    record(proj, *calls)
    assert bool(ask(proj, "npx next build")) is wrapped
    assert ask(proj, "docker build .")                  # not one of the programs it checks


def test_build_files_changed_by_a_subagent_and_missing_records(proj):
    record(proj, EDIT)
    (proj.parent / "s1").mkdir()
    os.rename(str(proj.parent / "session.jsonl"), str(proj.parent / "s1" / "sub.jsonl"))
    assert ask(proj, "cargo build") is None             # (no record at all)
    record(proj)
    assert ask(proj, "cargo build") is None
    (proj.parent / "s1" / "sub.jsonl").unlink()
    assert ask(proj, "cargo build")


# --------------------------------------------------------------------------------------------- not both at once
def test_the_rules_are_not_added_next_to_the_extension(home, capsys):
    p = home / ".gemini" / "GEMINI.md"
    (home / ".gemini" / "extensions" / "loadcap").mkdir(parents=True)
    agents.install(["gemini"])
    out = capsys.readouterr().out
    assert not p.exists() and "has the rules already" in out and "uninstall --gemini" not in out
    p.write_text(agents.block())
    agents.install(["gemini"])
    assert "loadcap agents uninstall --gemini" in capsys.readouterr().out and p.read_text() == agents.block()


def test_a_session_says_when_the_rules_are_there_twice(proj, home):
    assert gemini.session_start() is None
    agents.install(["gemini"], say=lambda *_: None)
    assert "loadcap agents uninstall --gemini" in gemini.session_start()["systemMessage"]


def test_hooks_for_gemini_come_with_the_extension(home, capsys):
    for action, want in (("install", "install https://github.com/Ibrahem-al/loadcap"), ("uninstall", "uninstall loadcap")):
        with pytest.raises(SystemExit) as e:
            cli.main(["agents", action, "--gemini", "--hooks"])
        assert e.value.code == 0 and "  gemini extensions %s\n" % want in capsys.readouterr().out
