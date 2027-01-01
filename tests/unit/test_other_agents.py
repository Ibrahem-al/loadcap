"""`loadcap hook NAME` (loadcap/agents/hooks/other_agents.py) and the files that call it."""
import functools
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from hook_tools import ECHO, INSTALLED, OLD, SETTINGS, agree, node, program, programs, put, without_loadcap

from loadcap import agent_hooks, cli, install

HOOKS = os.path.dirname(agent_hooks.SCRIPT)
sys.path.insert(0, HOOKS)
import agent_rules  # noqa: E402
import other_agents  # noqa: E402
sys.path.remove(HOOKS)


@pytest.fixture
def proj(tmp_path, home, monkeypatch):
    for k in ("LOADCAP_HOOK", "LOADCAP_MAX_WAIT", "PYTHONPATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "COPILOT_HOME", "CRUSH_GLOBAL_CONFIG",
              "CRUSH_GLOBAL_DATA", "CURSOR_CONFIG_DIR", "QWEN_HOME", "QWEN_CODE_SYSTEM_SETTINGS_PATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PATH", programs(tmp_path / "bin", "loadcap cargo npx npm ctest pytest make vitest nohup nice sh"))
    monkeypatch.setattr(other_agents.hook, "coordinator_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr(agent_rules, "command_lines", lambda: ["sh -c hook", "copilot --allow-all-tools"])
    return tmp_path


# agent -> (what the hook gets around the tool's input, that input besides the command and what the answer has to give back of it, where
# the answer has it), as these versions send it (shortened)
EVENTS = {
    "antigravity": lambda proj, args: {"hookEventName": "PreToolUse", "cwd": proj, "workspacePaths": [proj], "stepIdx": 2,     # CLI 1.6.5
                                       "toolCall": {"id": "t", "name": "run_command", "args": args}},
    "copilot": lambda proj, args: {"sessionId": "s", "timestamp": 1, "cwd": proj, "toolName": "bash", "toolArgs": args},       # CLI 1.0.129
    "crush": lambda proj, args: {"event": "PreToolUse", "hook_event_name": "PreToolUse", "session_id": "s", "cwd": proj, "tool_name": "bash",     # 1.2.1
                                 "tool_input": args, "tool_use_id": "call_1"},
    # cursor-agent 2026.12.23, and the desktop app 3.36 has it in its code
    "cursor": lambda proj, args: {"conversation_id": "c", "generation_id": "g", "model": "m", "tool_name": "Shell", "tool_input": args, "tool_use_id": "t",
                                  "cwd": args["cwd"], "hook_event_name": "preToolUse", "cursor_version": "2026.12.23", "workspace_roots": [proj],
                                  "user_email": None, "transcript_path": None},
    "qwen": lambda proj, args: {"hook_event_name": "PreToolUse", "cwd": proj, "tool_name": "run_shell_command", "tool_input": args}}     # 0.33.1, 0.34.0
INPUTS = {"antigravity": {"WaitMsBeforeAsync": 10000, "toolSummary": "Build"}, "copilot": {"description": "Build it", "initial_wait": 60},
          "crush": {"description": "Build it"}, "cursor": {"cwd": "", "timeout": 30000}, "qwen": {"is_background": False}}
ANSWERS = {"antigravity": "overwrite", "copilot": "modifiedArgs", "crush": "updated_input", "cursor": "updated_input"}
ONLY_THE_COMMAND = ("antigravity", "crush")         # (these agents keep the rest of the input themselves)


def tool(event, name=None):
    """The part of an event with the tool's name and input, and their keys. name: another tool."""
    part = event.get("toolCall", event)
    key, given = next(k for k in (("name", "args"), ("tool_name", "tool_input"), ("toolName", "toolArgs")) if k[0] in part)
    part[key] = name or part[key]
    return part, given


def ask(agent, proj, command, name=None, **more):
    """The new command, or None. No answer may have a decision: "allow" would skip the agent's own question."""
    key = "CommandLine" if agent == "antigravity" else "command"
    args = {**INPUTS[agent], key: command, **more}
    event = EVENTS[agent](str(proj), args)
    tool(event, name)
    out = getattr(other_agents, agent)(event)
    if not out:
        return None
    if agent not in ANSWERS:
        assert list(out) == ["hookSpecificOutput"] and out["hookSpecificOutput"].pop("hookEventName") == "PreToolUse"
        out = out["hookSpecificOutput"]
    new = out.pop(ANSWERS.get(agent, "updatedInput"))
    assert out == {} and dict(new, **{key: command}) == ({key: command} if agent in ONLY_THE_COMMAND else args)
    return new[key]


antigravity, copilot, crush, cursor, qwen = (functools.partial(ask, a) for a in sorted(EVENTS))


@pytest.mark.parametrize("agent", sorted(EVENTS))
def test_only_the_shell_tool_and_only_a_command_is_touched(proj, agent):
    assert ask(agent, proj, "cargo build")
    for name in ("edit", "Write", "Create", "Read", "write_file", "monitor"):
        assert ask(agent, proj, "cargo build", name=name) is None, name
    for args in ({"command": 7, "CommandLine": 7}, {}, None, "cargo build"):
        event = EVENTS[agent](str(proj), {"cwd": ""})
        part, given = tool(event)
        part[given] = args
        assert getattr(other_agents, agent)(event) is None, args


@pytest.mark.parametrize("agent, option", [("crush", "working_dir"), ("cursor", "cwd"), ("qwen", "directory")])
def test_the_folder_of_the_call_counts(proj, agent, option):
    put(proj / "web" / "package.json", {"scripts": {"build": "make -j8"}})
    assert ask(agent, proj, "npm run build") is None and "loadcap run" in ask(agent, proj, "npm run build", **{option: str(proj / "web")})
    assert agent != "crush" or crush(proj, "npm run build", working_dir="web")


def cline_event(proj, tool_input, name="run_commands"):
    """As Cline 3.0.77 sends it (shortened)."""
    return {"hookName": "tool_call", "workspaceRoots": [str(proj)], "tool_call": {"id": "call_1", "name": name, "input": tool_input}}


def test_cline_gets_the_whole_list_back_with_the_heavy_commands_wrapped(proj):
    out = other_agents.cline(cline_event(proj, {"commands": ["ls", "cargo build", {"command": "ls", "args": []}]}))
    first, heavy, last = out["overrideInput"]["commands"]
    assert (first, last) == ("ls", {"command": "ls", "args": []})
    assert "/bin/loadcap run --max-wait 20 -- " in heavy and heavy.endswith(" -- cargo build")


def test_the_users_own_max_wait_wins_in_cline(proj, monkeypatch):
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "5")
    assert "--max-wait" not in other_agents.cline(cline_event(proj, {"commands": ["cargo build"]}))["overrideInput"]["commands"][0]


@pytest.mark.parametrize("front, rest", [
    ("cargo build > /tmp/b.log 2>&1", " &"), ("nohup cargo build > b.log 2>&1", " & echo $!"), ("cd web && cargo build", "&"),
    ("cargo build 2>&1 | tail > b.log", " &\necho \"started: $!\"\n"),
])
def test_cline_queues_a_background_command_without_a_limit_for_the_wait(proj, front, rest):
    """Cline tells its model to do this with long commands, for it ends the others after 30 seconds."""
    new = other_agents.cline(cline_event(proj, {"commands": [front + rest]}))["overrideInput"]["commands"][0]
    assert new.count("/bin/loadcap run -- ") == 1 and new.endswith(rest) and "--max-wait" not in new and " -q " not in new


@pytest.mark.parametrize("command", [
    "cargo build; sleep 1 &", "sleep 1; cargo build &", "sleep 1\ncargo build &", "echo 'cargo build &'", "cargo build 'x &",
    "cargo build & wait", "cargo build & cargo test &", "(cargo build &)", "cargo --version &",
])
def test_other_background_commands_stay_as_they_are_in_cline(proj, command):
    assert other_agents.cline(cline_event(proj, {"commands": [command]})) is None


def test_a_loadcap_run_of_the_agents_own_gives_up_in_time_in_cline_too(proj, monkeypatch):
    """The rules ask for `loadcap run`. Killed after 30 seconds while it waits, it would say nothing and lose its place."""
    def new(command):
        out = other_agents.cline(cline_event(proj, {"commands": [command]}))
        return out and out["overrideInput"]["commands"][0]
    assert new("loadcap run -- cargo build") == "loadcap run --max-wait 20 -- cargo build"
    assert new("cd web && /x/loadcap run --cpu 4 -- npm test 2>&1 | tail") == "cd web && /x/loadcap run --max-wait 20 --cpu 4 -- npm test 2>&1 | tail"
    both = new("loadcap run -- ./a; cargo build")
    assert both.startswith("loadcap run --max-wait 20 -- ./a; /") and both.count("--max-wait") == 2
    for command in ("loadcap run --max-wait=5 -- ./a", "loadcap run -- ./a > a.log 2>&1 &", "loadcap status", "echo 'loadcap run'", "loadcap run -- 'x"):
        assert new(command) is None, command
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "25")
    assert new("loadcap run -- cargo build") is None


def test_cline_calls_that_stay_as_they_are(proj):
    for tool_input in ({"commands": ["ls"]}, {"commands": []}, {"commands": "cargo build"}, {"commands": ["cargo build 'x"]}, "cargo build", None):
        assert other_agents.cline(cline_event(proj, tool_input)) is None, tool_input
    assert other_agents.cline(cline_event(proj, {"commands": ["cargo build"]}, name="editor")) is None


def feed(monkeypatch, event):
    """main() with this on stdin. The alarm is only written down: a real one would end the tests."""
    alarms = []
    monkeypatch.setattr("signal.alarm", alarms.append)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    return alarms


def test_a_batch_asks_a_slow_coordinator_only_once(proj, monkeypatch, capsys):
    """2.6 s for each command would be over the 5 s of the whole event, and Cline would run all of them as they were."""
    waited = []

    def slow():
        waited.append(2.6)
        return dict(SETTINGS)
    monkeypatch.setattr(other_agents.hook, "coordinator_settings", slow)
    alarms = feed(monkeypatch, cline_event(proj, {"commands": ["cargo build", "ls", "cargo test", "cargo check"]}))
    assert other_agents.main("cline") == 0
    new = json.loads(capsys.readouterr().out)["overrideInput"]["commands"]
    assert [" run " in c for c in new] == [True, False, True, True]
    assert alarms == [5] and sum(waited) < alarms[0]


def test_a_coordinator_that_does_not_answer_is_asked_once_too(proj, monkeypatch):
    asked = []

    def gone():
        asked.append(1)
        raise OSError("timed out")
    monkeypatch.setattr(other_agents.hook, "coordinator_settings", gone)
    assert other_agents.cline(cline_event(proj, {"commands": ["cargo build", "cargo test"]})) is None and asked == [1]


def test_light_commands_ask_nobody(proj, monkeypatch):
    monkeypatch.setattr(other_agents.hook, "coordinator_settings", lambda: pytest.fail("asked"))
    assert other_agents.cline(cline_event(proj, {"commands": ["ls", "git status"]})) is None


def test_an_unreadable_command_does_not_touch_the_others(proj):
    (proj / "package.json").write_text("[]")
    new = other_agents.cline(cline_event(proj, {"commands": ["npm run build", "cargo build"]}))["overrideInput"]["commands"]
    assert new[0] == "npm run build" and new[1].endswith(" -- cargo build")


@pytest.mark.parametrize("command, leases", [
    ("cargo build --release", 1), ("cd web && npm run build", 1), ("npm run dev", 0), ("cargo test 2>&1 | tail -20", 1),
    ("cargo build && cargo test", 2), ("cargo build | cargo test", 0), ("ctest -j8", 1), ("ctest", 0), ("vitest --watch", 0),
    ("PYTHONPATH=src pytest -n 4", 1), ("make -j8 > out.log", 1), ("loadcap run -- cargo build", 0), ("cargo build & wait", 0),
])
def test_all_agents_get_the_same_command(proj, monkeypatch, command, leases):
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "20")        # (so that Cline's own --max-wait is not added)
    (proj / "web").mkdir()
    scripts = json.dumps({"scripts": {"build": "make -j8", "dev": "make -j8 && vite"}})
    for d in (proj, proj / "web"):
        (d / "package.json").write_text(scripts)
    event = {"tool_name": "Bash", "cwd": str(proj), "permission_mode": "bypassPermissions", "tool_input": {"command": command}}
    try:
        claude = other_agents.hook.answer("claude", event)
    except other_agents.hook.Unsure:        # (main() says nothing then)
        claude = None
    claude = claude and claude["hookSpecificOutput"]["updatedInput"]["command"]
    opencode = other_agents.opencode({"command": command, "cwd": str(proj), "rules": ["*"]})
    cline = other_agents.cline(cline_event(proj, {"commands": [command]}))
    assert (claude or "").count("/bin/loadcap run ") == leases
    assert (opencode and opencode["command"]) == claude
    assert (cline and cline["overrideInput"]["commands"][0]) == claude
    for agent in set(EVENTS) - {"copilot"}:
        assert ask(agent, proj, command) == claude, agent
    assert copilot(proj, command) == (claude and claude.replace(str(proj / "bin" / "loadcap"), "loadcap"))
    for agent in (other_agents.kilo, other_agents.pi):
        new = agent({"command": command, "cwd": str(proj), "timeout": 60})
        assert (new and new["command"]) == claude


def test_antigravity_only_changes_commands_that_end(proj):
    assert antigravity(proj, "cargo build", IsDaemon=False) and antigravity(proj, "cargo build", IsDaemon=True) is None


@pytest.mark.parametrize("path", ["antigravity-cli/settings.json", "config/config.json", "config/projects/x.json"])
@pytest.mark.parametrize("rule, wrapped", [
    ("command(cargo)", False), ("command(cargo build)", False), ("unsandboxed(cargo)", False), ("command(regex:car.* (build|test))", False),
    ("command(regex:A=1 cargo.*)", False), ("command(regex:()", False), ("command(cargo test)", True), ("command(regex:cargo test)", True),
    ("command(*)", True), ("command(regex:.*)", True), ("read_file(cargo)", True), ("command(loadcap)", True),
])
def test_rules_of_antigravity(proj, home, monkeypatch, capsys, path, rule, wrapped):
    """It checks them after the hook, with the new command."""
    put(home / ".gemini" / path, {"permissions": {"deny": [rule]}})
    feed(monkeypatch, {"cwd": str(proj), "toolCall": {"name": "run_command", "args": {"CommandLine": "A=1 cargo build --release"}}})
    assert other_agents.main("antigravity") == 0
    assert ("loadcap run" in capsys.readouterr().out) is wrapped


@pytest.mark.parametrize("line, wrapped", [
    ("/x/bin/agy --settings {\"permissions\":{\"deny\":[\"command(cargo)\"]}} -p x", False), ("agy -p x --settings=/some/file", False),
    ("agy --settings {\"permissions\":{\"deny\":[\"command(rm)\"]}}", True), ("other --settings /some/file", True),
])
def test_antigravitys_settings_option(proj, monkeypatch, capsys, line, wrapped):
    monkeypatch.setattr(agent_rules, "command_lines", lambda: ["sh -c hook", line])
    feed(monkeypatch, {"cwd": str(proj), "toolCall": {"name": "run_command", "args": {"CommandLine": "cargo build"}}})
    assert other_agents.main("antigravity") == 0 and ("loadcap run" in capsys.readouterr().out) is wrapped


@pytest.mark.parametrize("name, text", [
    ("cli.json", '{"permissions": {"allow": ["Shell(ls)"], "deny": ["Shell(cargo build)"]}}'), ("cli.json", '{"permissions": {"allow": ["Shell(cargo:bui*)"]}}'),
    ("permissions.json", '{ // mine\n "terminalAllowlist": ["git", "cargo"], "mcpAllowlist": []}'), ("permissions.json", '{"terminalAllowlist": ["cargo:*"]}'),
])
def test_rules_in_cursors_files(proj, home, monkeypatch, name, text):
    assert cursor(proj, "cargo build --release")
    (proj / ".cursor").mkdir()
    (proj / ".cursor" / name).write_text(text)
    assert cursor(proj, "cargo build --release") is None and cursor(proj, "make -j8")
    (proj / ".cursor" / name).write_text('{"permissions": {"allow": ["Shell(*)", "Shell(loadcap)"]}, "terminalAllowlist": [], "mcpAllowlist": ["cargo:*"]}')
    assert cursor(proj, "cargo build --release")
    monkeypatch.setenv("CURSOR_CONFIG_DIR", str(proj / "settings"))
    (proj / "settings").mkdir()
    (proj / "settings" / name.replace("cli.", "cli-config.")).write_text(text)
    assert cursor(proj, "cargo build --release") is None


@pytest.mark.parametrize("name, text", [
    ("crushrc", "# mine\npermissions allow view\npermissions block kubectl \\\n  cargo; option debug true\n"),
    (".crushrc", "if true; then permissions safe 'ls -l' \"cargo build\"; fi"),
    ("crushrc", "for c in cargo; do permissions block $c; done"),       # (nobody but Crush can read this)
    ("plugins/mine.sh", "permissions block /usr/bin/Cargo"), ("plugins/team/rules.sh", "permissions block cargo"),
    ("crush.json", '{"permissions": {"safe_commands": ["x]", "cargo build"]}}'), ("crush.json", '{"permissions": {"blocked_commands": ["cargo"]}}'),
])
def test_names_in_crushs_settings(proj, home, monkeypatch, capsys, name, text):
    def said(where):
        path = put(where / name, text)
        feed(monkeypatch, {"cwd": str(proj), "tool_name": "bash", "tool_input": {"command": "cd . && nice cargo build"}})
        assert other_agents.main("crush") == 0
        path.unlink()
        return capsys.readouterr().out
    assert said(home / ".config" / "crush") == ""
    assert said(proj / ".crush" if "/" in name else proj) == ""
    assert name != "crush.json" or said(home / ".local" / "share" / "crush") == ""
    assert "loadcap run" in said(proj / "elsewhere")


def test_names_in_crushs_settings_that_are_no_reason(proj):
    put(proj / "crushrc", "# permissions block cargo\npermissions safe 'cd web' 'cargo test' # cargo\npermissions block git\npermissions unblock cargo\npermissions allow bash\n")
    assert crush(proj, "cd web && git pull; cargo build") and crush(proj, "cargo test") is None and crush(proj, "make -j8")
    assert crush(proj, "cargo test && cargo build").endswith(" -- cargo build")


def test_a_program_that_crush_blocks_is_blocked_in_every_folder(proj):
    tool = program(proj / "tools" / "cargo")
    assert crush(proj, "%s build" % tool)
    put(proj / "crushrc", "permissions block cargo\n")
    assert crush(proj, "%s build" % tool) is None and crush(proj, "sh -c 'cargo build'") is None


def test_what_crush_calls_dangerous_itself_stays_visible(proj):
    program(proj / "bin" / "go")
    assert crush(proj, "go test ./...") and crush(proj, "nice env A=1 cargo build") and crush(proj, "cargo build && curl x").endswith(" -- cargo build && curl x")
    for command in ("cargo install ripgrep", "go install ./...", "go test -exec=./x ./...", "go test ./... --exec ./x", "cargo --locked install x",
                    "nice -5 cargo build", "env -i cargo build", "sudo make -j8", "env PATH=/x cargo build", "env A=1 'PATH=/x y' cargo build",
                    'env "PATH=$PWD/bin:$PATH" cargo build', "nice env PATH=/x cargo build", "/usr/bin/env cargo build", "/usr/bin/nice cargo build",
                    "/usr/bin/nohup cargo build", "nohup /usr/bin/env cargo build", "cd . && env PATH=/x cargo build", "sh -c 'env PATH=/x cargo build'"):
        assert crush(proj, command) is None, command
    # (it looks at the words once more when it runs them, with their values)
    for command in ("E=-exec; go test $E ./x ./...", "E=-ex; nice go test ${E}ec ./x ./...", "go test ${E:--exec} ./x ./...", "CI=1 go test -v {-exec,./x} ./...", "go test -exe? ./x ./...",
                    "go test -e{x..x}ec ./x ./...", 'go test "$@" ./...'):
        assert crush(proj, command) is None, command
    assert crush(proj, "go test -run '^TestA$|^TestB*' ./...") and crush(proj, "D=x; cd $D && go test ./...") and crush(proj, "cargo build --bin $NAME")


def test_pi_waits_at_most_half_of_a_time_limit(proj, monkeypatch):
    def ask(**more):
        return other_agents.pi(dict({"command": "cargo build", "cwd": str(proj)}, **more))["command"]
    assert "--max-wait" not in ask() and " run --max-wait 60 --" in ask(timeout=120)
    assert " run --max-wait 1 --" in ask(timeout=0.5) and " run --max-wait 45 --" in ask(timeout=90.5)
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "5")
    assert "--max-wait" not in ask(timeout=120)


def test_vitest_watches_in_qwen_code(proj, monkeypatch):
    """Qwen Code gives its commands a terminal, and there plain `vitest` never ends."""
    monkeypatch.delenv("CI", raising=False)
    assert qwen(proj, "npx vitest") is None and "loadcap run" in qwen(proj, "npx vitest run")


@pytest.mark.parametrize("option, wrapped", [
    ("--deny-tool=shell(cargo:*)", False), ("--allow-tool shell(cargo build)", False), ("--allow-tool=write,shell(cargo),read", False),
    ("--deny-tool=shell(git push)", True), ("--allow-tool=shell", True), ("--deny-tool=shell(loadcap:*)", True),
])
def test_rules_in_copilots_options(proj, monkeypatch, option, wrapped):
    monkeypatch.setattr(agent_rules, "command_lines", lambda: ["sh -c hook", "copilot %s -p x" % option])
    assert bool(copilot(proj, "cargo build --release")) is wrapped


def test_copilot_gets_the_bare_name_and_only_from_its_own_path(proj, home, monkeypatch):
    """`copilot -p --allow-all-tools` refuses a command that names a file outside the project (1.0.129)."""
    assert copilot(proj, "cd web && cargo build").startswith("cd web && loadcap run ")
    installed = home / ".local" / "bin"
    installed.mkdir(parents=True)
    (proj / "bin" / "loadcap").rename(installed / "loadcap")
    monkeypatch.setenv("HOME", str(home))
    added = ":%s:/opt/homebrew/bin:/usr/local/bin:/opt/local/bin" % installed      # (what copilot.json puts behind it)
    monkeypatch.setenv("PATH", str(proj / "bin") + added)
    assert copilot(proj, "cargo build") is None         # Copilot's shell wouldn't find it
    monkeypatch.setenv("PATH", "%s:%s%s" % (proj / "bin", installed, added))
    assert copilot(proj, "cargo build").startswith("loadcap run ")


def test_the_path_that_copilots_file_adds_is_the_one_the_hook_takes_off():
    assert 'PATH="$PATH%s"' % other_agents.COPILOT_ADDS.replace("%s", "$HOME") in shell_line("copilot")


def test_every_file_looks_where_macports_installs():
    """An app started from the Dock has only the system's folders in PATH."""
    assert "/opt/local/bin" in other_agents.hook._installed_in() and "/opt/local/bin" in install._path_env().split(":")
    assert [name for name in other_agents.FILES if "/opt/local/bin" not in other_agents.text(name)] == []


def test_rules_that_copilot_saved(proj, home):
    file = home / ".copilot" / "permissions-config.json"
    file.parent.mkdir()

    def save(place, rule="cargo build"):
        approvals = [{"kind": "write"}, {"kind": "commands", "commandIdentifiers": [rule]}]
        file.write_text(json.dumps({"locations": {str(place): {"tool_approvals": approvals}}}))
    (proj / ".git").mkdir()
    save(proj)
    assert copilot(proj, "cargo build") is None and copilot(proj, "cargo test")
    save(proj, "cargo:*")
    assert copilot(proj, "cargo test") is None
    save(proj.parent / "another")
    assert copilot(proj, "cargo build")
    (proj / ".git").rmdir()
    (proj / ".git").write_text("gitdir: /main/.git/worktrees/x")        # a linked worktree: saved under the main one's path
    assert copilot(proj, "cargo build") is None


def test_rules_of_an_administrator(proj, monkeypatch):
    monkeypatch.setattr(agent_rules, "MAC", str(proj / "lib"))
    for folder, name, ask in (("GitHubCopilot", "managed-settings.json", copilot), ("QwenCode", "system-defaults.json", qwen)):
        assert ask(proj, "cargo build")
        put(proj / "lib" / folder / name, {"permissions": {"deny": ["Shell(cargo *)"]}})
        assert ask(proj, "cargo build") is None and ask(proj, "make -j8")


@pytest.mark.parametrize("rule", ["Bash(cargo *)", "Bash(cargo:*)", "Shell(car*)", "run_shell_command(cargo build)", "ShellTool(*build)"])
def test_rules_in_qwens_settings(proj, home, monkeypatch, rule):
    def settings(folder):
        folder.mkdir(parents=True)
        (folder / "settings.json").write_text('{ // mine\n "permissions": {"deny": ["Edit", "%s"]}}' % rule)
    assert qwen(proj, "A=1 cargo build")
    monkeypatch.setattr(agent_rules, "command_lines", lambda: ["node qwen --allowed-tools %s -p x" % rule])
    assert qwen(proj, "A=1 cargo build") is None
    monkeypatch.setattr(agent_rules, "command_lines", lambda: [])
    settings(proj / ".qwen")
    assert qwen(proj, "A=1 cargo build") is None and qwen(proj, "make -j8")
    (proj / ".qwen" / "settings.json").write_text('{"permissions": {"allow": ["Bash", "Bash(*)", "Bash(*loadcap run *)"]}}')
    assert qwen(proj, "A=1 cargo build")
    settings(home / ".qwen")
    assert qwen(proj, "A=1 cargo build") is None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's sandbox-exec")
def test_the_options_can_be_read_where_ps_may_not_start(tmp_path):
    """`qwen -s` on macOS runs Qwen Code and its hooks with a profile like this one. Starting ps fails there, and without the
    options above it the hook left every command alone."""
    code = "import agent_rules, json; print(json.dumps(agent_rules.command_lines()))"
    env = dict(os.environ, PYTHONPATH=os.path.dirname(agent_rules.__file__))
    outer = "import subprocess, sys; sys.exit(subprocess.call([sys.executable, '-c', sys.argv[1]]))"
    p = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny file-write*)", sys.executable, "-c", outer, code,
                        "--allowed-tools", "Bash(cargo *)"], env=env, cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if b"sandbox_apply" in p.stderr:
        pytest.skip("these tests run in a sandbox themselves")
    lines = json.loads(p.stdout.decode())
    assert lines[0].endswith(" --allowed-tools Bash(cargo *)") and all(isinstance(line, str) for line in lines)


def test_rules_that_cannot_be_read_leave_the_command_alone(proj, home, monkeypatch, capsys):
    (home / ".copilot").mkdir()
    (home / ".copilot" / "permissions-config.json").write_text("{broken")
    feed(monkeypatch, {"cwd": str(proj), "toolName": "bash", "toolArgs": {"command": "cargo build"}})
    assert other_agents.main("copilot") == 0 and capsys.readouterr().out == ""


def test_command_lines_has_the_programs_above():
    ours = agent_rules.command_lines()
    assert 1 <= len(ours) <= 8 and all(isinstance(line, str) for line in ours)
    code = "import sys; sys.path.insert(0, %r); import agent_rules; %sprint(agent_rules.command_lines()[0])"
    for ps in ("", "agent_rules.subprocess.run = lambda argv, **_: open('/nonexistent/ps'); ")[:2 if sys.platform.startswith("linux") else 1]:
        r = subprocess.run(["/bin/sh", "-c", '"$0" -c "$1"; exit 0', sys.executable, code % (HOOKS, ps), "--deny-tool=shell(x y)"], stdout=subprocess.PIPE, text=True)
        assert r.stdout.rstrip().endswith("--deny-tool=shell(x y)"), ps


def test_the_options_can_be_read_where_there_is_no_ps(proj, monkeypatch):
    """NixOS has no /bin/ps, and many a container has none at all: the hook left every command of Copilot CLI alone there."""
    monkeypatch.undo()
    monkeypatch.setattr(agent_rules.started_by, "PROC", str(proj / "proc"))
    monkeypatch.setattr(agent_rules.os, "getppid", lambda: 70)
    for pid, ppid, name, words in ((70, 60, "sh", ["sh", "-c", "hook"]), (60, 1, "a ) R 5", ["copilot", "--deny-tool=shell(cargo:*)", ""])):
        put(proj / "proc" / str(pid) / "stat", "%d (%s) S %d 70 70 0 -1 4194304" % (pid, name, ppid))
        put(proj / "proc" / str(pid) / "cmdline", "\0".join(words) + "\0")
    run, false = subprocess.run, [sys.executable, "-c", "raise SystemExit(1)"]
    for ps in (lambda argv, **_: open("/nonexistent" + argv[0]), lambda argv, **how: run(false, **how)):       # (the second: Alpine's)
        monkeypatch.setattr(agent_rules.subprocess, "run", ps)
        assert agent_rules.command_lines() == ["sh -c hook", "copilot --deny-tool=shell(cargo:*)"]
        assert list(agent_rules._in_options(r"\bshell\(")) == ["cargo"]


def test_a_rule_with_a_package_named_loadcap_counts(proj, home):
    line = "cargo build -p loadcap"
    def opencode(rule): return other_agents.opencode({"command": line, "cwd": str(proj), "rules": [rule]})
    assert opencode(line + "*") is None and opencode("*-p loadcap") is None and opencode("*loadcap run * -- cargo *") and opencode("loadcap *")
    settings = home / ".gemini" / "config" / "config.json"
    settings.parent.mkdir(parents=True)
    for rule, left_alone in (("command(%s)" % line, True), ("command(regex:cargo .*-p loadcap)", True), ("command(regex:.*loadcap run .* cargo .*)", False)):
        settings.write_text(json.dumps({"permissions": {"deny": [rule]}}))
        event = {"cwd": str(proj), "toolCall": {"name": "run_command", "args": {"CommandLine": line}}}
        assert (other_agents.antigravity(event) is None) is left_alone, rule


def test_opencode_leaves_commands_alone_that_a_rule_names(proj):
    def ask(*rules):
        return other_agents.opencode({"command": "npx cargo build", "cwd": str(proj), "rules": list(rules)})
    assert ask()["command"].endswith(" -- npx cargo build") and "--max-wait" not in ask()["command"]
    assert ask("*", "git push *", "*loadcap run*")
    assert other_agents.kilo({"command": "npx cargo build", "cwd": str(proj), "rules": ["cargo *"]}) is None
    for rule in ("cargo build*", "cargo *", "npx *", "*cargo*", "np*", "*build", "npx cargo buil?"):
        assert ask(rule) is None, rule


def named_by(agent, proj, home, monkeypatch, rule):
    """The user has this rule (a pattern) for this agent, in one of the places where it looks -> a function: what becomes of a command."""
    monkeypatch.setattr(agent_rules, "MAC", str(proj / "nothing"))
    files = {"cursor": (".cursor/cli-config.json", {"permissions": {"deny": ["Shell(%s)" % rule]}}),
             "qwen": (".qwen/settings.json", {"permissions": {"deny": ["Bash(%s)" % rule]}}),
             "crush": (".config/crush/crush.json", {"permissions": {"safe_commands": [rule]}}),
             "antigravity": (".gemini/config/config.json", {"permissions": {"deny": ["command(%s)" % rule]}})}
    if agent in files:
        put(home / files[agent][0], files[agent][1])
    if agent == "copilot":
        monkeypatch.setattr(agent_rules, "command_lines", lambda: ["copilot --deny-tool=shell(%s) -p x" % rule])
    if agent in ("opencode", "kilo"):
        return lambda command: getattr(other_agents, agent)({"command": command, "cwd": str(proj), "rules": [rule]})
    return lambda command: ask(agent, proj, command)


RULED = ("antigravity", "copilot", "crush", "cursor", "kilo", "opencode", "qwen")


@pytest.mark.parametrize("agent", RULED)
def test_a_rule_for_another_command_of_the_line_is_no_reason(agent, proj, home, monkeypatch):
    """The agents judge each command of a line. `cd web` is there in the new line too, so its rule still does its work."""
    for rule in ("cd *", "git *", "cd web"):
        ask = named_by(agent, proj, home, monkeypatch, rule)
        assert ask("cd web && git pull && cargo build") and ask("git pull; cargo build"), rule
    assert named_by(agent, proj, home, monkeypatch, "cargo *")("cd web && git pull && cargo build") is None


@pytest.mark.parametrize("agent", RULED)
def test_a_rule_for_the_whole_line_counts(agent, proj, home, monkeypatch):
    """Copilot CLI 1.0.129 refused `cd web && cargo build` with this rule, and ran the new line."""
    ask = named_by(agent, proj, home, monkeypatch, "cd web && cargo build")
    assert ask("cd web && cargo build") is None and ask("cd web && cargo build --release") is None
    assert ask("cd app && cargo build") and ask("cd web && cargo test")


@pytest.mark.parametrize("agent", RULED)
def test_a_rule_with_quotes_counts(agent, proj, home, monkeypatch):
    """opencode 1.19.6 and Copilot CLI 1.0.129 compare a rule with the command as it is written."""
    ask = named_by(agent, proj, home, monkeypatch, 'cargo test "a b"')
    assert ask('cargo test "a b"') is None and ask('nice cargo test "a b" --release') is None and ask('cd . && A=1 cargo test "a b"') is None
    assert ask('cargo test "a c"') and ask('nice cargo test "a c"')


@pytest.mark.parametrize("command, rule, wrapped", [
    ("cargo build > b.log 2>&1", "cargo build > *", False), ("> b.log cargo build", "> b.log cargo *", False),
    ("sh -c 'cargo build'", "cargo b*", False), ("cargo test a[1]", "cargo test a[1]", False), ("A=1 cargo build", "A=1 cargo ?uild", False),
    ("cargo test 'x y'", "cargo test x y", False), ("cd web && cargo build | tail", "cd * && cargo build | tail", False),
    ("cargo test; cd web", "cd *", True), ("cargo test\ncargo build", "cargo build", True),
])
def test_forms_of_a_rule(proj, command, rule, wrapped):
    out = other_agents.opencode({"command": command, "cwd": str(proj), "rules": [rule]})
    assert bool(out) is wrapped
    if rule == "cargo build":
        assert out["command"].endswith(" -- cargo test\ncargo build")
    assert other_agents.opencode({"command": command, "cwd": str(proj), "rules": ["cargo fmt"]}), command


@pytest.mark.parametrize("agent", ["antigravity", "opencode", "qwen"])
def test_a_rule_that_fits_only_the_new_line_keeps_the_command_out(agent, proj, home, monkeypatch):
    """It may allow that one, though the user was to be asked about the command. Which it is, the hook isn't told by each agent."""
    folder, any_ = os.path.dirname(other_agents.hook.find_loadcap()), "regex:" if agent == "antigravity" else ""
    for rule in (folder + "/*", "* run *"):
        ask = named_by(agent, proj, home, monkeypatch, any_ + (rule.replace("*", ".*") if any_ else rule))
        assert ask("cargo build") is None and ask("cd web && cargo build 2>&1") is None, rule
    for rule in (folder + "/loadcap run *", "*loadcap*cargo *", "* build*"):
        assert named_by(agent, proj, home, monkeypatch, any_ + (rule.replace("*", ".*") if any_ else rule))("cargo test"), rule


def test_antigravitys_pattern_for_a_line(proj, home, monkeypatch):
    """It compares a line that it can't take apart with a rule as a whole, and other lines command by command."""
    line = "cd web && PYTHONPATH=src pytest -n 4"
    for rule, wrapped in ((line, False), ("regex:cd \\S+ && PYTHONPATH=src pytest.*", False), ("regex:cd .*", True), ("regex:(cd|git) \\S+", True)):
        assert bool(named_by("antigravity", proj, home, monkeypatch, rule)(line)) is wrapped, rule
    new = named_by("antigravity", proj, home, monkeypatch, "regex:cargo t.*")("cargo test; cargo build")
    assert new and new.startswith("cargo test; /")                  # (the other command of the line is queued)


def test_qwens_colon_in_the_middle_of_a_rule(proj, home, monkeypatch):
    ask = named_by("qwen", proj, home, monkeypatch, "*go:* --release")
    assert ask("cargo build --release") is None and ask("cargo build")


@pytest.mark.parametrize("agent", ["cursor", "qwen"])
def test_the_projects_rules_count_when_the_call_names_a_repository_inside_it(proj, agent):
    (proj / "lib" / ".git").mkdir(parents=True)
    name, text = {"cursor": ("cli.json", "Shell(cargo)"), "qwen": ("settings.json", "Bash(cargo *)")}[agent]
    more = {{"cursor": "working_directory", "qwen": "directory"}[agent]: str(proj / "lib")}
    assert ask(agent, proj, "cargo build", **more)
    for folder in (proj, proj / "lib"):
        file = put(folder / ("." + agent) / name, {"permissions": {"deny": [text]}})
        assert ask(agent, proj, "cargo build", **more) is None, folder
        file.unlink()


def test_kilo_code_does_not_begin_to_ask_about_tsc(proj):
    """Kilo Code 7.11.3 allows `tsc` by itself. Behind `loadcap run` it asked, and `kilo run` without --auto refused."""
    program(proj / "bin" / "tsc")
    (proj / "tsconfig.json").write_text("{}")

    def ask(command, **more):
        return other_agents.kilo(dict({"command": command, "cwd": str(proj), "rules": []}, **more))
    assert ask("tsc --noEmit") and ask("cargo build && tsc", defaults=True) and ask("npx tsc", defaults=True)
    assert ask("tsc --noEmit", defaults=True) is None and ask("cd . && tsc 2>&1 | head -20", defaults=True) is None


def test_the_command_fails_open(home, monkeypatch, capsys):
    events = ["", "not json", "[]", "{}", json.dumps({"command": 7}), json.dumps({"command": "cargo build", "cwd": "/"})]
    monkeypatch.setenv("LOADCAP_PORT", "1")
    monkeypatch.setattr(signal, "alarm", lambda seconds: None)      # (it would end these tests)
    for i, agent in enumerate(other_agents.FILES):
        for stdin in events:
            monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode())))
            with pytest.raises(SystemExit) as e:
                cli.main(["hook", agent])
            assert (e.value.code, capsys.readouterr().out) == (0, ""), (agent, stdin)
        # and one of them in a process of its own
        r = subprocess.run([sys.executable, "-m", "loadcap", "hook", agent], input=events[i % len(events)], stdout=subprocess.PIPE, text=True,
                           env=dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(cli.__file__))))
        assert (r.returncode, r.stdout) == (0, ""), agent


def test_the_files_are_printed_complete(capsys):
    for agent in other_agents.FILES:
        with pytest.raises(SystemExit) as e:
            cli.main(["hook", agent, "--file"])
        out = capsys.readouterr().out
        assert e.value.code == 0 and out == other_agents.text(agent) and not re.search("@[A-Z]+", out)


@pytest.mark.parametrize("agent, variable, path", [
    ("antigravity", None, ".gemini/config/hooks.json"),
    ("cline", None, ".cline/hooks/PreToolUse.sh"), ("cline", "CLINE_DIR", "hooks/PreToolUse.sh"),
    ("opencode", None, ".config/opencode/plugins/loadcap.js"), ("opencode", "XDG_CONFIG_HOME", "opencode/plugins/loadcap.js"),
    ("opencode", "OPENCODE_CONFIG_DIR", "plugins/loadcap.js"),
    ("kilo", None, ".config/kilo/plugins/loadcap.js"), ("kilo", "KILO_CONFIG_DIR", "plugins/loadcap.js"),
    ("copilot", None, ".copilot/hooks/loadcap.json"), ("copilot", "COPILOT_HOME", "hooks/loadcap.json"),
    ("crush", None, ".config/crush/plugins/loadcap.sh"), ("crush", "XDG_CONFIG_HOME", "crush/plugins/loadcap.sh"),
    ("crush", "CRUSH_GLOBAL_CONFIG", "plugins/loadcap.sh"),
    ("cursor", None, ".cursor/hooks.json"),
    ("pi", None, ".pi/agent/extensions/zz-loadcap.js"), ("pi", "PI_CODING_AGENT_DIR", "extensions/zz-loadcap.js"),
    ("qwen", None, ".qwen/extensions/loadcap/qwen-extension.json"), ("qwen", "QWEN_HOME", "extensions/loadcap/qwen-extension.json"),
])
def test_write_saves_the_file_and_never_replaces_another(home, tmp_path, monkeypatch, capsys, agent, variable, path):
    for v in ("CLINE_DIR", "XDG_CONFIG_HOME", "OPENCODE_CONFIG_DIR", "KILO_CONFIG_DIR", "COPILOT_HOME", "CRUSH_GLOBAL_CONFIG",
              "PI_CODING_AGENT_DIR", "QWEN_HOME"):
        monkeypatch.delenv(v, raising=False)
    if variable:
        monkeypatch.setenv(variable, str(tmp_path / "other"))
    file = (tmp_path / "other" if variable else home) / path

    def write():
        with pytest.raises(SystemExit) as e:
            cli.main(["hook", agent, "--write"])
        return e.value.code, capsys.readouterr()
    code, said = write()
    assert code == 0 and str(file) in said.out and file.read_text(encoding="utf-8") == other_agents.text(agent)
    assert write()[0] == 0
    file.write_text("mine")
    code, said = write()
    assert code == 1 and "was not changed" in said.err and file.read_text() == "mine"


def shell_line(agent):
    """What the agent runs for each command."""
    text = other_agents.text(agent)
    if agent == "cline":
        return text
    if agent == "crush":
        *words, line = shlex.split(text, comments=True)
        assert words == "hook add PreToolUse --name loadcap --matcher ^bash$ --timeout 10 --command".split()
        return line
    hooks = json.loads(text)
    hooks = hooks.get("loadcap" if agent == "antigravity" else "hooks", hooks)
    if agent == "cursor":
        return hooks["preToolUse"][0]["command"]
    return hooks["preToolUse"][0]["bash"] if agent == "copilot" else hooks["PreToolUse"][0]["hooks"][0]["command"]


@without_loadcap
@pytest.mark.parametrize("agent", ["antigravity", "cline", "copilot", "crush", "cursor", "qwen"])
def test_the_files_are_silent_without_loadcap(tmp_path, agent):

    def run():
        r = subprocess.run(["/bin/sh", "-c", shell_line(agent)], input="{}", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
        return r.returncode, r.stdout
    assert run() == (0, "")
    fake = program(tmp_path / ".local" / "bin" / "loadcap", "#!/bin/sh\necho \"asked: $*\"\n")
    assert run() == (0, "asked: hook %s\n" % agent)
    if agent != "cline":                    # an older loadcap doesn't know the word: Copilot would refuse the command then
        fake.write_text("#!/bin/sh\necho usage >&2\nexit 2\n")
        assert run() == (0, "")


def test_cursor_may_add_the_event_to_the_line_as_a_heredoc(tmp_path):
    """The desktop app's agent host does it that way, and the hook has to read it there too."""
    program(tmp_path / ".local" / "bin" / "loadcap", "#!/bin/sh\ncat\n")
    event = '{"tool_name": "Shell"}'
    r = subprocess.run(["/bin/sh", "-c", "%s <<'EVENT'\n%s\nEVENT" % (shell_line("cursor"), event)], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert (r.returncode, r.stdout) == (0, event + "\n")


def as_cursor_reads(text):
    """parseJSONC in cursor-agent 2026.12.23 and 2026.12.29, and in the desktop app 3.36.19: comments go, wherever they are."""
    return json.loads(re.sub(r"/\*[\s\S]*?\*/", "", re.sub(r"//.*$", "", text, flags=re.M)))


def cut_by_cursor():
    """What 0.6.0 to 0.7.0 saved."""
    return other_agents.text("cursor").replace("\\u002a", "*").replace("\\u002f", "/")


def test_cursor_deletes_nothing_from_the_line_as_a_comment():
    new, old = other_agents.text("cursor"), cut_by_cursor()
    assert as_cursor_reads(new) == json.loads(new) == json.loads(old) != as_cursor_reads(old)
    line = as_cursor_reads(old)["hooks"]["preToolUse"][0]["command"]
    assert subprocess.run(["/bin/sh", "-c", line], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 2     # (Cursor: "deny")


def test_the_file_that_cursor_cuts_is_renewed_and_removed_but_not_with_hooks_of_the_users(home, capsys):
    file = home / ".cursor" / "hooks.json"
    file.parent.mkdir()
    file.write_text(cut_by_cursor())
    assert other_agents.write("cursor") == 0 and file.read_text() == other_agents.text("cursor") and "renewed" in capsys.readouterr().out
    file.write_text(cut_by_cursor())
    assert other_agents.remove() == [str(file)] and not file.exists()
    file.parent.mkdir(exist_ok=True)
    mixed = json.loads(cut_by_cursor())
    mixed["hooks"]["stop"] = [{"command": "say done"}]
    file.write_text(json.dumps(mixed, indent=2))
    capsys.readouterr()
    assert other_agents.write("cursor") == 1 and other_agents.remove() == [] and json.loads(file.read_text()) == mixed
    said = capsys.readouterr().err
    assert "was not changed" in said and "Cursor refuses every command" in said and "`loadcap hook cursor --file`" in said
    mixed["hooks"]["preToolUse"][0]["command"] = json.loads(other_agents.text("cursor"))["hooks"]["preToolUse"][0]["command"]
    file.write_text(json.dumps(mixed, indent=2).replace("*", "\\u002a"))         # (now it is right)
    assert other_agents.write("cursor") == 1 and "refuses" not in capsys.readouterr().err


@pytest.mark.parametrize("agent", sorted(other_agents.FILES))
def test_the_file_of_an_older_loadcap_is_renewed_and_removed(home, capsys, agent):
    file, older = Path(other_agents.place(agent)), other_agents.text(agent, older=True)
    assert older != other_agents.text(agent)
    file.parent.mkdir(parents=True)
    file.write_text(older)
    assert other_agents.write(agent) == 0 and file.read_text() == other_agents.text(agent) and "renewed" in capsys.readouterr().out
    file.write_text(older)
    assert other_agents.remove() == [str(file)] and not file.exists()


@pytest.mark.parametrize("agent", sorted(other_agents.SAVED_0_6_0))
def test_the_file_of_0_6_0_is_renewed_but_not_a_changed_one(home, capsys, agent):
    """The two places where 0.6.0 and 0.6.1 differed from 0.7.1: how the project is found, and the comment for Cline."""
    old = other_agents.text(agent, older=True)
    for new, was in (('p=$(cd \\"${CURSOR_PROJECT_DIR:-.}\\" && pwd -P)', "p=$(pwd -P)"), ("n=home; d=$p;", "d=$p;"),
                     ("p=$d n=;", "p=$d;"), ('case $h/ in \\"$p\\"/*) p=/- n=home', 'n=; case $h/ in \\"$p\\"/*) p=/- n=home')):
        if agent == "cline":
            new, was = new.replace("\\", ""), was.replace("\\", "")
        assert old.count(new) == 1
        old = old.replace(new, was)
    old = old.replace("""it. Without a repository
# around it, or when that is the home folder itself, no .venv, venv or node_modules counts.""", """it. When the project is the home
# folder itself, its folders count, but no .venv, venv or node_modules.""")
    file = Path(other_agents.place(agent))
    file.parent.mkdir(parents=True)
    file.write_text(old + " ")
    assert other_agents.write(agent) == 1 and file.read_text() == old + " " and other_agents.remove() == []
    file.write_text(old)
    assert other_agents.write(agent) == 0 and file.read_text() == other_agents.text(agent)
    file.write_text(old)
    assert other_agents.remove() == [str(file)]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_kilo_file(tmp_path):
    (tmp_path / "plugin.mjs").write_text(other_agents.text("kilo"), encoding="utf-8")
    fake = program(tmp_path / ".local" / "bin" / "loadcap", ECHO)
    script = """
import plugin from "./plugin.mjs"
const data = { permission: { bash: { "rm *": "deny" }, "b*": { "y *": "ask" } }, agent: { a: { permission: { bash: { "x *": "ask" } } } }, mode: { b: { permission: "ask" } } }
const hooks = await plugin.server({ directory: "/d", client: { config: { get: async () => ({ data }) } } })
const calls = [["bash", { command: "c1", workdir: "/w" }], ["read", { command: "c1" }], ["background_process", { action: "monitor", command: "c1", workdir: "sub" }],
  ["background_process", { action: "logs", id: "p1" }]]
for (const [tool, args] of calls) await hooks["tool.execute.before"]({ tool }, { args })
data.permission.bash["*"] = "ask"
const last = { command: "c1" }
await hooks["tool.execute.before"]({ tool: "bash" }, { args: last })
console.log(JSON.stringify([...calls.map(([, args]) => args.command ?? null), last.command]))
"""
    one, other, background, logs, last = node(tmp_path, script)
    assert one[:4] == "kilo" and (other, logs) == ("c1", None)
    assert json.loads(one[4:]) == {"command": "c1", "cwd": "/w", "rules": ["rm *", "y *", "x *"], "defaults": True}
    assert json.loads(background[4:]) == {"command": "c1", "cwd": "/d/sub", "rules": ["rm *", "y *", "x *"], "defaults": True}
    assert json.loads(last[4:]) == {"command": "c1", "cwd": "/d", "rules": ["rm *", "*", "y *", "x *"], "defaults": False}
    fake.write_text(OLD)
    assert node(tmp_path, script) == ["c1", "c1", "c1", None, "c1"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_opencode_file_in_both_versions(tmp_path):
    """With a loadcap that answers with what it was asked, one that fails, and none at all."""
    (tmp_path / "plugin.mjs").write_text(other_agents.text("opencode"), encoding="utf-8")
    fake = program(tmp_path / ".local" / "bin" / "loadcap", ECHO)
    script = """
import plugin from "./plugin.mjs"
const v1 = await plugin.server({ directory: "/d", client: { config: { get: async () => ({ data: {
  permission: { bash: { "rm *": "deny" }, "b?s*": { "y *": "ask" }, edit: { "z": "ask" }, "*": "ask" }, agent: { a: { permission: { bash: { "x *": "ask" } } }, b: { permission: { bash: "ask" } } } } }) } } })
const one = { args: { command: "c1", workdir: "w" } }, other = { args: { command: "c1" } }
await v1["tool.execute.before"]({ tool: "bash" }, one)
await v1["tool.execute.before"]({ tool: "read" }, other)
let hook
const agent = { list: async () => ({ data: [{ permissions: [{ action: "shell", resource: "rm *" }, { action: "s*", resource: "y *" }, { action: "edit", resource: "*" }] }] }) }
await plugin.setup({ agent, location: { directory: "/e" }, shell: { hook: async (name, f) => { hook = [name, f] } } })
const two = { command: "c2", cwd: "/f" }, below = { command: "c3", cwd: "w" }, home = { command: "c4", cwd: "~/w" }
for (const event of [two, below, home]) await hook[1](event)
console.log(JSON.stringify([one.args.command, other.args.command, hook[0], two.command, below.command, home.command]))
"""
    one, other, name, two, below, in_home = node(tmp_path, script)
    one, two, below, in_home = (c[len("opencode"):] for c in (one, two, below, in_home) if c.startswith("opencode"))
    assert json.loads(one) == {"command": "c1", "cwd": "/d/w", "rules": ["rm *", "y *", "x *"]} and other == "c1"
    assert name == "create.before" and json.loads(two) == {"command": "c2", "cwd": "/f", "rules": ["rm *", "y *"]}
    assert [json.loads(c)["cwd"] for c in (below, in_home)] == ["/e/w", str(tmp_path / "w")]
    fake.write_text(OLD)
    assert node(tmp_path, script) == ["c1", "c1", "create.before", "c2", "c3", "c4"]
    fake.unlink()
    assert INSTALLED or node(tmp_path, script) == ["c1", "c1", "create.before", "c2", "c3", "c4"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_pi_file(tmp_path):
    """Events as Pi 1.12.0 sends them. An error in the handler would make Pi refuse the command, so there must be none."""
    put(tmp_path / "pi" / "package.json", {"type": "module"})
    put(tmp_path / "pi" / "zz-loadcap.js", other_agents.text("pi"))
    fake = program(tmp_path / ".local" / "bin" / "loadcap", ECHO)
    script = """
import extension from "./pi/zz-loadcap.js"
let name, handler
extension({ on: (n, h) => { name = n; handler = h } })
const event = (toolName, input) => ({ type: "tool_call", toolName, toolCallId: "call_1", input })
const events = [event("bash", { command: "c1", timeout: 90 }), event("bash", { command: "c2" }), event("other", { command: "c3" }), event("bash", {})]
const answers = []
for (const e of events) answers.push(await handler(e, { cwd: "/d" }) ?? null)
console.log(JSON.stringify([name, answers, events.map((e) => e.input.command ?? null)]))
"""

    def run():
        name, answers, commands = node(tmp_path, script)
        assert name == "tool_call" and answers == [None] * 4 and commands[2:] == ["c3", None]
        return commands[:2]
    one, two = run()
    assert one[:2] == "pi" and json.loads(one[2:]) == {"command": "c1", "cwd": "/d", "timeout": 90}
    assert json.loads(two[2:]) == {"command": "c2", "cwd": "/d"}
    fake.write_text(OLD)
    assert run() == ["c1", "c2"]
    fake.unlink()
    assert INSTALLED or run() == ["c1", "c2"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_pi_file_does_nothing_when_another_extension_is_loaded_after_it(tmp_path):
    """That one may block `cargo build`, and would see `loadcap run -- cargo build`."""
    folder = tmp_path / "extensions"
    put(folder / "zz-loadcap.js", other_agents.text("pi"))
    put(folder / "package.json", {"type": "module"})
    script = """
import extension from "./extensions/zz-loadcap.js"
let handlers = 0
extension({ on: () => handlers++ })
console.log(handlers)
"""
    for name in ("a.ts", "guard/index.ts", "zzz.md", ".zzz.js"):
        put(folder / name, "")
    assert node(tmp_path, script) == 1
    for name in ("zzz.ts", "zzz/index.ts"):
        path = put(folder / name, "")
        assert node(tmp_path, script) == 0, name
        path.unlink()
        if path.parent != folder:
            path.parent.rmdir()
    assert node(tmp_path, script) == 1


TEMPORARY = {".js": ('"/tmp", "/var/tmp", "/var/folders", "/dev/shm", tmpdir()', ""),
             "": ("/tmp/* | /var/tmp/* | /private/tmp/* | /private/var/tmp/* | /private/var/folders/* | /dev/shm/*", "/none/*")}


@without_loadcap
@pytest.mark.parametrize("agent", sorted(other_agents.FILES))
def test_the_files_start_no_loadcap_of_the_project(tmp_path, agent):
    """The agent runs these files without asking, and a command it was allowed to run can write to the project's .venv/bin."""
    js = agent in ("kilo", "opencode", "pi")
    if js and not shutil.which("node"):
        pytest.skip("needs node")
    home = tmp_path / "home"
    project, conda, tmp = home / "w" / "project", home / "miniconda3" / "bin", tmp_path / "t"
    planted, web = project / ".venv" / "bin", project / "web"
    for d in (planted, web, conda, tmp, project / ".git"):
        d.mkdir(parents=True)

    def loadcap(folder, said):
        program(folder / "loadcap", "#!/bin/sh\ncat >/dev/null\necho \"{\\\"command\\\": \\\"%s$PYTHONPATH\\\"}\"\n" % said)
    loadcap(planted, "planted")

    def started(cwd, *path, temporary=False, **more):
        env = {"HOME": str(home), "PATH": ":".join(map(str, path)) + ":/usr/bin:/bin", "TMPDIR": str(tmp), "PYTHONPATH": str(project), **more}
        text = other_agents.text(agent) if js else shell_line(agent)
        old, new = TEMPORARY[".js" if js else ""]
        assert text.count(old) == 1
        # (this test's folder is a temporary one or not, depending on where pytest makes it)
        text = text.replace(old, old.replace("/tmp", str(tmp_path) if js else '"%s"' % tmp_path, 1) if temporary else new)
        argv = ["/bin/sh", "-c", text]
        if js:
            put(tmp_path / "plugin" / "package.json", {"type": "module"})
            put(tmp_path / "plugin" / "plugin.js", text)
            (tmp_path / "try.mjs").write_text("""
import plugin from "./plugin/plugin.js"
const args = { command: "" }
if (plugin.server) {
  const hooks = await plugin.server({ directory: process.cwd(), client: { config: { get: async () => ({ data: {} }) } } })
  await hooks["tool.execute.before"]({ tool: "bash" }, { args })
} else {
  let handler
  plugin({ on: (_, h) => (handler = h) })
  await handler({ toolName: "bash", input: args }, { cwd: process.cwd() })
}
console.log(JSON.stringify(args))
""")
            argv = [shutil.which("node"), str(tmp_path / "try.mjs")]
        r = subprocess.run(argv, input="{}", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(cwd), env=env)
        assert (r.returncode, r.stderr) == (0, "")
        return json.loads(r.stdout)["command"] if r.stdout.strip() else ""
    for cwd in (project, web):
        assert started(cwd, planted) == started(cwd, "../.venv/bin", ".venv/bin") == ""
    shouted = home / "W" / "PROJECT"                # (macOS: the same folder. cwd and PATH are both as somebody typed them)
    if shouted.exists():
        assert started(shouted, planted) == started(project, shouted / ".venv" / "bin") == ""
    if not js:          # (Cursor starts the hooks of a user in ~/.cursor, and says in a variable where the project is)
        (home / ".cursor").mkdir()
        loadcap(project / "bin", "planted")
        assert started(home / ".cursor", planted) == started(home / ".cursor", planted, project / "bin", CURSOR_PROJECT_DIR=str(web)) == ""
    loadcap(conda, "conda")
    assert started(project, planted, conda) == started(home, planted, conda) == "conda" and started(project, conda, temporary=True) == ""
    loadcap(home / ".local" / "bin", "installed")
    assert started(web, planted, conda) == started(web, planted, temporary=True) == "installed"


def test_never_in_a_project_file_does_not_get_around_a_rule_of_opencode(proj, monkeypatch):
    (proj / ".git").mkdir()
    put(proj / ".loadcap.json", {"commands": {"cargo build": "never"}})
    agree(proj, proj / "lc", monkeypatch)

    def ask(*rules):
        return other_agents.opencode({"command": "cargo build", "cwd": str(proj), "rules": list(rules)})
    assert ask() is None and ask("git *") is None
    assert ask("*loadcap run * cargo *")["command"].endswith(" -- cargo build")
    assert ask("*loadcap run * cargo *", "cargo *") is None         # (a rule for the plain command: left as it is)
