"""The Gemini CLI extension: gemini-extension.json, hooks/hooks.json and loadcap/agents/hooks/gemini.py."""
import json
import os
import subprocess
import sys

import pytest
from hook_tools import SETTINGS, agree, program, programs, put, without_loadcap

from loadcap import __version__, agent_hooks, agents, cli

HOOKS = os.path.dirname(agent_hooks.SCRIPT)
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HOOKS)))
SCRIPT = os.path.join(HOOKS, "gemini.py")
sys.path.insert(0, HOOKS)
import gemini  # noqa: E402
sys.path.remove(HOOKS)



def load(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def proj(tmp_path, home, monkeypatch):
    """A project, fake tools and a fake loadcap on the PATH, a coordinator that answers, and a session's record."""
    for k in ("GEMINI_CLI_HOME", "LOADCAP_HOOK", "PYTHONPATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PATH", programs(tmp_path / "bin", "loadcap cargo npx npm docker sh bash"))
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
    planted = program(tmp_path / ".venv" / "bin" / "python3", "#!/bin/sh\ntouch '%s'\n" % (tmp_path / "ran"))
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


@without_loadcap
def test_without_loadcap_one_sentence_and_no_failures(tmp_path, home):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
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
def test_its_commands_have_a_terminal(monkeypatch):
    """There `vitest` without `run` waits for changes when it is done."""
    monkeypatch.setattr(gemini.sys, "stdin", None)
    monkeypatch.setattr("signal.alarm", lambda seconds: None, raising=False)
    gemini.main()
    assert gemini.heavy_programs.TERMINAL


def test_heavy_commands_are_wrapped(proj):
    assert ask(proj, "cargo build", description="Build").endswith("/bin/loadcap run -- cargo build")
    assert ask(proj, "ls") is None
    (proj / "web").mkdir()
    (proj / "web" / "package.json").write_text('{"scripts": {"build": "next build"}}')
    assert ask(proj, "npm run build") is None
    assert ask(proj, "npm run build", dir_path="web").endswith("-- npm run build")


def test_vitest_watches_in_gemini_cli(proj, monkeypatch):
    """Gemini CLI gives its commands a terminal, and there plain `vitest` never ends."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(gemini.heavy_programs, "TERMINAL", True)      # (main)
    assert ask(proj, "npx vitest") is None and "loadcap run" in ask(proj, "npx vitest run")


CD, INSIDE, OWN = "cd web && cargo build", "cd loadcap && cargo build -p loadcap", "sh -c 'cargo build'"


@pytest.mark.parametrize("where", ["home", "project"])
@pytest.mark.parametrize("file, text, command, left_alone", [
    ("settings.json", '{\n  // mine\n  "tools": {"allowed": ["run_shell_command(cargo)"]}\n}', CD, True),
    ("settings.json", '{"tools": {"core": ["ShellTool(cargo build)"]}}', CD, True),
    ("policies/a.toml", 'toolName = "run_shell_command"\ncommandPrefix = "cargo"\ndecision = "deny"', CD, True),
    ("policies/a.toml", "commandPrefix = [\n  'git', # [x]\n  \"cargo build\",\n]", CD, True),
    ("policies/a.toml", 'commandRegex = "cargo\\\\s+(build|test)"', CD, True),
    ("policies/a.toml", "argsPattern = '\"command\":\"cargo b'", CD, True),
    ("extensions/x/policies/a.toml", 'commandPrefix = "cargo"', CD, True),
    # it compares its rules with the whole line first, and `cd web` is the beginning of the new one too
    ("settings.json", '{"tools": {"exclude": ["run_shell_command(cd web && cargo build)"]}}', CD, True),
    ("policies/a.toml", 'commandPrefix = "cd web && cargo"', CD, True), ("policies/a.toml", 'commandPrefix = "cd web && car"', CD, False),
    ("policies/a.toml", 'commandPrefix = "cd web"', CD, False), ("policies/a.toml", 'commandPrefix = "cd loadcap && cargo"', CD, False),
    ("policies/a.toml", 'commandRegex = ".*(loadcap run|cargo) .*"', CD, False), ("policies/a.toml", 'commandRegex = "(loadcap|cargo) b.*"', CD, True),
    ("policies/a.toml", 'commandRegex = "^\\\\S*loadcap\\\\s+run.*cargo"', CD, False), ("policies/a.toml", 'commandRegex = "cd \\\\S+ && cargo"', CD, True),
    ("policies/a.toml", 'commandRegex = "cd .*"', CD, False), ("policies/a.toml", "commandPrefix = 'cargo test \"a'", CD, False),
    ("policies/a.toml", 'commandPrefix = ["git", "cargo fmt"]\n[[rule]]\ncommandRegex = "npm .*"\n[[rule]]\ncommandPrefix = "loadcap run"', CD, False),
    # a folder or package named loadcap
    ("policies/a.toml", 'commandPrefix = "cd loadcap && cargo"', INSIDE, True), ("policies/a.toml", 'commandRegex = "cd loadcap && cargo.*"', INSIDE, True),
    ("policies/a.toml", 'commandPrefix = "cargo build -p loadcap"', INSIDE, True), ("policies/a.toml", 'commandRegex = "cargo .*-p loadcap"', INSIDE, True),
    # Gemini CLI 0.74.1 looks into `sh -c`, and refused the command. The new line it ran
    ("policies/a.toml", 'commandRegex = "cargo b.*"', OWN, True), ("policies/a.toml", 'commandRegex = "cargo t.*"', OWN, False),
    ("policies/a.toml", 'commandRegex = "cargo b.*"', "cd web && bash -lc 'cargo build'", True),
    ("policies/a.toml", 'commandRegex = "cargo b.*"', "cd web && bash -lc 'cargo test'", False),
])
def test_commands_with_a_rule_are_left_alone(proj, home, file, text, command, left_alone, where):
    assert ask(proj, command)
    put((home if where == "home" else proj) / ".gemini" / file, text if file == "settings.json" else "[[rule]]\n%s\n" % text)
    assert (ask(proj, command) is None) is left_alone and ask(proj, "docker build .")


@pytest.mark.parametrize("text", [r"commandRegex = '\S*loadcap\s+run .* -- cargo'", """argsPattern = '"command":"[^"]*loadcap run --approx-cpu .* cargo build'"""])
def test_a_regular_expression_for_the_line_with_sizes_still_matches(proj, home, text):
    put(home / ".gemini" / "policies" / "a.toml", '[[rule]]\n%s\ndecision = "deny"\n' % text)
    assert "run --approx-cpu " in ask(proj, "cargo build") and "loadcap run -- docker" in ask(proj, "docker build .")


@pytest.mark.parametrize("text, wrapped", [("commandRegex = '/.*'", False), ("commandRegex = '.* run .*'", False), ("argsPattern = '--'", False),
                                           ("commandRegex = 'npm.*'", True), ("commandRegex = '/.*/loadcap run -- cargo .*'", True), ("argsPattern = 'npm'", True)])
def test_a_regular_expression_that_fits_only_the_new_line_keeps_the_command_out(proj, home, text, wrapped):
    """It may allow that one, though the user was to be asked about the command."""
    put(home / ".gemini" / "policies" / "a.toml", '[[rule]]\n%s\ndecision = "allow"\n' % text)
    assert bool(ask(proj, "cargo build")) is wrapped and bool(ask(proj, "cd web && cargo build")) is wrapped


@pytest.mark.parametrize("key", ["policyPaths", "adminPolicyPaths"])
def test_policy_files_in_other_places_keep_every_command_as_it_is(proj, home, key):
    settings = put(home / ".gemini" / "settings.json", {key: []})
    assert ask(proj, "cargo build")
    settings.write_text('{\n  "%s": [\n    "~/rules/team.toml"\n  ]\n}' % key)
    assert ask(proj, "cargo build") is None


@pytest.mark.parametrize("variable, name", [("GEMINI_CLI_SYSTEM_SETTINGS_PATH", "ours.json"), ("GEMINI_CLI_SYSTEM_DEFAULTS_PATH", "defaults.json"),
                                            ("GEMINI_CLI_SYSTEM_SETTINGS_PATH", "system-defaults.json")])
@pytest.mark.parametrize("settings", ['{"tools": {"exclude": ["run_shell_command(cargo build)"]}}', '{"adminPolicyPaths": ["/opt/rules"]}'])
def test_settings_of_the_system_in_another_place_count(proj, tmp_path, monkeypatch, variable, name, settings):
    """(system-defaults.json is looked for beside the settings of the system)"""
    monkeypatch.setenv(variable, str(tmp_path / "company" / ("settings.json" if name == "system-defaults.json" else name)))
    assert ask(proj, "cargo build")             # (there is no such file)
    put(tmp_path / "company" / name, settings)
    assert ask(proj, "cargo build") is None


@pytest.mark.parametrize("settings", ['{"tools": {"exclude": ["run_shell_command(cargo build)"]}}', '{"policyPaths": ["team.toml"]}'])
def test_the_rules_of_the_session_count_after_a_cd(proj, settings):
    """web/ is a repository of its own there; the session goes on in its project."""
    (proj / "web" / ".git").mkdir(parents=True)
    assert ask(proj, "cd web && cargo build")
    put(proj / ".gemini" / "settings.json", settings)
    assert ask(proj, "cd web && cargo build") is None


@pytest.mark.parametrize("file, text, wrapped", [
    ("settings.json", '{"tools": {"exclude": ["run_shell_command(cd loadcap && cargo build)"]}}', False),
    ("policies/a.toml", '[[rule]]\ncommandPrefix = "cd loadcap && cargo"\ndecision = "deny"\n', False),
    ("policies/a.toml", '[[rule]]\ncommandPrefix = "cargo build -p loadcap"\ndecision = "ask_user"\n', False),
    ("policies/a.toml", '[[rule]]\ncommandRegex = "cd loadcap && cargo.*"\ndecision = "deny"\n', False),
    ("policies/a.toml", '[[rule]]\ncommandRegex = "cargo .*-p loadcap"\ndecision = "deny"\n', False),
    ("settings.json", '{"tools": {"allowed": ["run_shell_command(loadcap run)"]}}', True),
    ("policies/a.toml", '[[rule]]\ncommandRegex = "\\\\S*loadcap\\\\s+run .*cargo"\n', True),
    ("policies/a.toml", '[[rule]]\ncommandRegex = ".*(loadcap run|cargo) .*"\n', True),        # (fits the new line as well)
])
def test_only_rules_for_loadcap_run_itself_are_passed_over(proj, home, file, text, wrapped):
    command = "cd loadcap && cargo build -p loadcap"
    assert ask(proj, command)
    path = home / ".gemini" / file
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert bool(ask(proj, command)) is wrapped


def test_rules_given_as_flags(proj, monkeypatch):
    """`gemini -p --allowed-tools ...`: the hook finds the flag in the process above its shell."""
    monkeypatch.undo()
    code = ("import subprocess, sys; subprocess.run(['/bin/sh', '-c', '\"%s\" -c \"import sys; sys.path.insert(0, sys.argv[1]); import gemini; "
            "print(gemini.rules_in_flags())\" \"%s\"; true'])" % (sys.executable, HOOKS))
    for flags, want in ((["--yolo"], "False"), (["--allowed-tools", "run_shell_command(cargo)"], "True")):
        out = subprocess.run([sys.executable, "-B", "-c", code] + flags, stdout=subprocess.PIPE,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1")).stdout
        assert out.decode().strip() == want, flags


def test_rules_given_as_flags_where_there_is_no_ps(proj, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr("subprocess.run", lambda argv, **_: open("/nonexistent" + argv[0]))
    monkeypatch.setattr(gemini.agent_rules.started_by, "PROC", str(proj / "proc"))
    monkeypatch.setattr("os.getppid", lambda: 70)
    put(proj / "proc" / "70" / "stat", "70 (node) S 1 70")
    for flag, want in (("--yolo", False), ("--policy", True)):
        put(proj / "proc" / "70" / "cmdline", "node\0gemini\0%s\0x\0" % flag)
        assert gemini.rules_in_flags() is want


# ------------------------------------------------------------------------- Gemini CLI's own check of build files
EDIT = ("write_file", {"file_path": "package.json"}, "success")


@pytest.mark.parametrize("calls, wrapped", [
    ([], True),
    ([("write_file", {"file_path": "README.md"}, "success"), ("read_file", {"file_path": "package.json"}, "success")], True),
    ([EDIT], False),
    ([("write_file", {"file_path": "Dockerfile.dev"}, "success")], False),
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


def test_never_in_a_project_file_does_not_get_around_a_rule(proj, home, tmp_path, monkeypatch):
    """A rule for `loadcap run ... cargo` holds only as long as the command goes through loadcap."""
    (proj / ".git").mkdir()
    put(proj / ".loadcap.json", {"commands": {"cargo build": "never"}})
    agree(proj, tmp_path / "lc", monkeypatch)
    assert ask(proj, "cargo build") is None
    put(home / ".gemini" / "policies" / "a.toml", '[[rule]]\ncommandRegex = "\\\\S*loadcap run .* cargo"\n')
    assert ask(proj, "cargo build")
