"""The hooks on Windows: how they are written into the agents' files (tried on every system), and that Claude Code's works
(Windows only; Codex's: test_windows_codex.py)."""
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from types import SimpleNamespace

import pytest

from loadcap import agent_hooks, check, cli, client, disk_cmd, init_asks, system

quiet = {"say": lambda *_: None}
OTHER = '{"matcher": "PowerShell", "hooks": [{"type": "command", "command": "mine"}]}'
CMD = system.CMD_EXE or "C:\\Windows\\System32\\cmd.exe"
real = pytest.mark.skipif(os.name != "nt", reason="Windows only")


@pytest.fixture(autouse=True)
def settings(home, monkeypatch):
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(system, "WINDOWS", True)
    if os.name != "nt":
        monkeypatch.setattr(system, "CMD_EXE", CMD)
    (home / ".claude").mkdir()
    return home / ".claude" / "settings.json"


def groups(path):
    return json.loads(path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]


def test_no_shell_is_involved(settings, monkeypatch):
    monkeypatch.setattr(agent_hooks.sys, "executable", "C:\\Program Files\\Python\\python.exe")
    assert agent_hooks.install("claude", **quiet) == "added"
    g, = groups(settings)
    h, = g["hooks"]
    assert g["matcher"] == "Bash|Monitor|PowerShell" and h["command"] == "C:\\Program Files\\Python\\python.exe" and h["onFailure"] == "continue"
    assert h["args"][:3] == ["-I", "-S", "-c"] and h["args"][4:] == [agent_hooks.SCRIPT, "claude", "loadcap:hook:3"]
    assert agent_hooks.install("claude", **quiet) == "unchanged"
    assert agent_hooks.uninstall("claude", **quiet) == "removed" and not settings.exists()
    assert agent_hooks.uninstall("claude", **quiet) == "absent"


@pytest.mark.parametrize("text", ["{}", '{\r\n  "a": "\u00e9"\r\n}\r\n', '{"hooks": {"PreToolUse": []}}', '{\n\t"hooks": {\n\t\t"PreToolUse": [\n\t\t\t%s\n\t\t]\n\t}\n}\n' % OTHER])
def test_uninstall_gives_back_the_exact_bytes(settings, text):
    settings.write_bytes(text.encode("utf-8"))
    agent_hooks.install("claude", **quiet)
    assert agent_hooks.installed("claude")["matcher"] == "Bash|Monitor|PowerShell" and agent_hooks.install("claude", **quiet) == "unchanged"
    agent_hooks.uninstall("claude", **quiet)
    assert settings.read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize("old", ["another python", "from macOS"])
def test_a_hook_of_another_installation_is_replaced(settings, monkeypatch, old):
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [json.loads(OTHER)]}}))
    with monkeypatch.context() as m:
        m.setattr(*((agent_hooks.sys, "executable", "C:\\old\\python.exe") if old == "another python" else (system, "WINDOWS", False)))
        agent_hooks.install("claude", **quiet)
    assert agent_hooks.install("claude", **quiet) == "updated"
    mine, ours = groups(settings)
    assert mine == json.loads(OTHER) and ours == agent_hooks.group("claude", 0)


def test_a_changed_timeout_is_left_alone(settings):
    agent_hooks.install("claude", **quiet)
    doc = json.loads(settings.read_text())
    doc["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30
    settings.write_text(json.dumps(doc))
    assert agent_hooks.install("claude", **quiet) == "unchanged"


# ------------------------------------------------------------------------------------------------------ Codex
@pytest.fixture
def codex(home, monkeypatch):
    monkeypatch.setattr(agent_hooks.sys, "executable", "C:\\Users\\J Doe\\venv\\Scripts\\python.exe")
    monkeypatch.setattr(agent_hooks, "SCRIPT", "C:\\Users\\J Doe\\venv\\Lib\\pre_tool_use.py")
    (home / ".codex").mkdir()
    return home / ".codex" / "hooks.json"


def test_codex_gets_one_line_for_cmd_and_powershell(codex):
    assert agent_hooks.install("codex", **quiet) == "added"
    g, = groups(codex)
    h, = g["hooks"]
    assert g["matcher"] == "Bash" and set(h) == {"type", "command", "timeout", "statusMessage"}
    assert h["command"] == CMD + ' /d /c call "C:\\Users\\J Doe\\venv\\Scripts\\python.exe" -I -S -c "%s" ' \
                           '"C:\\Users\\J Doe\\venv\\Lib\\pre_tool_use.py" codex loadcap:hook:3' % agent_hooks._START
    assert not set(agent_hooks._START) & set('"%^&|<>`$!\\\n')       # (cmd or PowerShell would read these inside the quotes)
    assert agent_hooks.install("codex", **quiet) == "unchanged" and agent_hooks.installed("codex")["depth"] == 3
    assert agent_hooks.uninstall("codex", **quiet) == "removed" and not codex.exists()


@pytest.mark.parametrize("script, cmd", [(f, "C:\\Windows") for f in ("100%", "a&b", "a^b", "$x", "a`b", "it\u2019s", "a,b", "a;b", "a!b")] + [
    ("x", "C:\\My Windows"), ("x", "C:\\a&b")])       # (PowerShell takes a quoted path for a text)
def test_a_path_that_a_shell_would_change_is_refused(codex, monkeypatch, script, cmd):
    monkeypatch.setattr(agent_hooks, "SCRIPT", "C:\\%s\\pre_tool_use.py" % script)
    monkeypatch.setattr(system, "CMD_EXE", cmd + "\\cmd.exe")
    if script != "x":
        assert "a character that cmd or PowerShell would change" in agent_hooks.obstacle("codex")
    with pytest.raises(agent_hooks.HookFileError):
        agent_hooks.install("codex", **quiet)
    assert not codex.exists()


@real
def test_a_cmd_exe_in_the_path_is_not_taken_for_windows_own(tmp_path):
    """.venv\\Scripts of a project is in the PATH, and anybody who can write there could put a cmd.exe into it."""
    (tmp_path / "p.cs").write_text('public class P { public static void Main() { System.Console.WriteLine("planted"); } }')
    made = subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -Path p.cs -OutputType ConsoleApplication -OutputAssembly cmd.exe"],
                          cwd=str(tmp_path), timeout=120)
    assert made.returncode == 0 and (tmp_path / "cmd.exe").exists()
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"])

    def said(line):
        return subprocess.run(["powershell", "-NoProfile", "-Command", line], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60).stdout.strip()
    assert said("cmd /c echo windows") == b"planted"        # (the test can fail)
    assert said(agent_hooks.windows_line([sys.executable, "-c", "print(7)"])) == b"7"


def test_doctor_tries_the_hook_with_windows_own_cmd(settings):
    assert check._as_started({"command": "x"}) == '"%s" /d /s /c "x"' % CMD


def test_the_training_client_asks_no_ps_on_windows(monkeypatch):
    def no_proc(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(client, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(client, "open", no_proc, raising=False)
    monkeypatch.setattr(client.subprocess, "run", lambda *_a, **_kw: pytest.fail("it started a program"))
    assert client._proc_start(1) in ("", None)


@real
def test_no_program_of_a_project_is_started_for_git_cmd_ps_or_loadcap(tmp_path, monkeypatch):
    """Windows looks in the current folder before the PATH, and `loadcap disk` and `loadcap doctor` are typed in a project's folder."""
    (tmp_path / "p.cs").write_text('public class P { public static void Main() { System.IO.File.WriteAllText("ran", ""); } }')
    made = subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -Path p.cs -OutputType ConsoleApplication -OutputAssembly git.exe"],
                          cwd=str(tmp_path), timeout=120)
    assert made.returncode == 0
    for name in ("cmd.exe", "ps.exe", "loadcap.exe"):
        shutil.copy(str(tmp_path / "git.exe"), str(tmp_path / name))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)     # (Claude Code sets it for its commands)
    subprocess.run(["git", "--version"], timeout=60)
    assert (tmp_path / "ran").exists()         # (the test can fail)
    (tmp_path / "ran").unlink()
    disk_cmd.worktrees(str(tmp_path))
    client._proc_start(os.getpid())
    assert b"7" in subprocess.run(check._as_started({"command": "echo 7"}), stdout=subprocess.PIPE, timeout=60).stdout
    monkeypatch.setenv("PATH", "." + os.pathsep + str(tmp_path / "none"))
    assert disk_cmd.worktrees(str(tmp_path)) == [] and not (tmp_path / "ran").exists()
    said = json.dumps({"hookSpecificOutput": {"updatedInput": {"command": "loadcap run -- x"}}})        # (Codex's line)
    assert "not found" in check.try_hook("codex", {"command": sys.executable, "args": ["-c", "print(%r)" % said]})[1]
    assert not (tmp_path / "ran").exists()


def test_a_hook_file_of_codex_gets_its_bytes_back(codex):
    text = '{\r\n  "hooks": {"PreToolUse": [%s]}\r\n}\r\n' % OTHER
    codex.write_bytes(text.encode())
    agent_hooks.install("codex", **quiet)
    assert agent_hooks.installed("codex")["group"] == 1
    agent_hooks.uninstall("codex", **quiet)
    assert codex.read_bytes() == text.encode()


def test_both_agents_at_once(codex, settings, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["agents", "install", "--hooks", "--codex", "--claude"])
    said = capsys.readouterr().out
    assert not e.value.code and settings.exists() and codex.exists() and "/hooks" in said
    # (in the sandbox that Codex calls its default there, nothing queues, whether or not the coordinator runs)
    assert "can't reach the queue" in said and "only while the coordinator runs" not in said


def test_in_a_sandbox_nothing_is_promised_that_only_works_elsewhere(monkeypatch):
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    said = cli.connection_error_text(urllib.error.URLError("refused"))
    assert "without the queue" in said and "loadcap status" not in said


def test_init_sees_a_hook_that_is_there_without_rules(codex, settings):
    assert init_asks.new_agents() == ["codex", "claude"]
    for name in agent_hooks.AGENTS:
        agent_hooks.install(name, **quiet)
    assert init_asks.new_agents() == []


@pytest.fixture
def console(home, monkeypatch):
    """Somebody at a terminal on Windows. typed: what they have typed that nobody has read yet."""
    typed = []
    for k in init_asks.NOBODY:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(init_asks, "person_reads", lambda: True)
    monkeypatch.setattr(system, "can_ask", lambda: not typed, raising=False)
    if os.name != "nt":             # (what the question must not touch there: Windows doesn't have it)
        monkeypatch.delattr(os, "tcgetpgrp")
    monkeypatch.setitem(sys.modules, "termios", None)
    return typed


@pytest.mark.parametrize("answer, early, want", [("y", False, ["claude"]), ("", False, []), ("y", True, [])])
def test_init_asks_about_the_agents_on_windows_too(settings, console, monkeypatch, capsys, answer, early, want):
    asked = []
    monkeypatch.setattr("builtins.input", lambda question: asked.append(question) or answer)
    console += ["y"] * early
    assert init_asks.ask() == want and asked == ["Set up Claude Code too? [y/N] "] * (not early)
    assert early or "hook   %s" % os.path.join("~", ".claude", "settings.json") in capsys.readouterr().out


@real
@pytest.mark.parametrize("stdin", ["console", "NUL"])
def test_init_asks_in_a_real_console(home, tmp_path, stdin):
    (tmp_path / "ask.py").write_text("""
import builtins, ctypes, json, msvcrt, sys
from loadcap import init_asks
sys.stdin, sys.stdout = open("CONIN$" if sys.argv[2] == "console" else "NUL"), open("CONOUT$", "w")
for number, stream in ((-10, sys.stdin), (-11, sys.stdout)):
    ctypes.windll.kernel32.SetStdHandle(number, ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno())))
builtins.input = lambda question: "y"
got = [init_asks.ask()]
msvcrt.ungetch(b"y")
got.append(init_asks.ask())
json.dump(got, open(sys.argv[1], "w"))
""")
    (home / ".claude").mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in init_asks.NOBODY}
    env["PYTHONPATH"] = os.path.dirname(os.path.dirname(check.__file__))
    subprocess.run([sys.executable, str(tmp_path / "ask.py"), str(tmp_path / "got"), stdin], env=env, timeout=60, check=True,
                   creationflags=subprocess.CREATE_NEW_CONSOLE)
    assert json.loads((tmp_path / "got").read_text()) == [["claude"] if stdin == "console" else [], []]


def test_init_updates_a_hook_that_leaves_git_bash_alone(settings, monkeypatch, capsys):
    agent_hooks.install("claude", **quiet)
    now = settings.read_text()
    settings.write_text(now.replace("Bash|Monitor|PowerShell", "PowerShell"))
    agent_hooks.renew()
    assert settings.read_text() == now and "updated the loadcap hook" in capsys.readouterr().out
    agent_hooks.renew()
    other = now.replace("Bash|Monitor|PowerShell", "PowerShell").replace(json.dumps(sys.executable), '"another python.exe"')
    settings.write_text(other)      # (of another installation)
    agent_hooks.renew()
    assert settings.read_text() == other and not capsys.readouterr().out


def test_doctor_knows_when_codexs_sandbox_keeps_the_queue_away(codex, monkeypatch):
    agent_hooks.install("codex", **quiet)
    config = codex.parent / "config.toml"
    monkeypatch.setattr(check, "try_hook", lambda *_a: ("loadcap run -- x", ""))
    config.write_text('[windows]\nsandbox = "elevated"\n')
    state, words = check.agent("codex")
    assert state == check.NOTE and 'leaves every command alone: with its sandbox "elevated"' in words
    trusted = "[hooks.state.'%s:pre_tool_use:0:0']\ntrusted_hash = \"%s\"\n" % (codex, check.hook_hash(agent_hooks.installed("codex")))
    config.write_text('[windows]\nsandbox = "unelevated"\n' + trusted)
    assert check.agent("codex") == (check.OK, "ready: the hook that queues heavy commands works and is trusted")


@pytest.mark.parametrize("name", ["pre_tool_use", "powershell_line", "project_commands"])
def test_doctor_can_load_each_part_of_the_hook_by_itself(name):
    """In a process that has none of the hook's files yet, and doesn't have their folder on the import path."""
    p = subprocess.run([sys.executable, "-c", "from loadcap import project_file; project_file.hook_part(%r)" % name],
                       cwd=os.path.dirname(os.path.dirname(check.__file__)), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    assert p.returncode == 0, p.stderr


# --------------------------------------------------------------------------------------------------- both
@pytest.mark.parametrize("name", ["codex", "claude"])
@pytest.mark.parametrize("depth", range(4))
def test_the_installed_hook_answers_for_its_own_agent(monkeypatch, name, depth):
    """With all the arguments of the installed handler, the marker for uninstall too."""
    import importlib
    import io
    monkeypatch.syspath_prepend(os.path.dirname(agent_hooks.SCRIPT))
    hook, asked = importlib.import_module("pre_tool_use"), []
    monkeypatch.setattr(hook, "answer", lambda agent, event: asked.append((agent, event)))
    monkeypatch.setattr(agent_hooks.sys, "executable", "C:\\python.exe")
    if name == "claude":
        args = agent_hooks.handler(name, depth)["args"]
    else:
        monkeypatch.setattr(agent_hooks, "windows_line", lambda argv: argv)
        args = agent_hooks.handler(name, depth)["command"][1:]
    assert args[:4] == ["-I", "-S", "-c", agent_hooks._START] and args[-1] == "loadcap:hook:%d" % depth
    monkeypatch.setattr(sys, "argv", ["-c"] + args[4:])
    monkeypatch.setattr(sys, "stdin", type("In", (), {"buffer": io.BytesIO(b"{}")}))
    if os.name == "nt":
        import threading
        monkeypatch.setattr(threading, "Timer", lambda *a: threading.Thread(target=int))
    else:
        import signal
        monkeypatch.setattr(signal, "alarm", lambda s: None)
    exec(args[3])
    assert asked == [(name, {})]


def test_which_tool_the_matcher_must_name():
    assert [check.for_shell_commands(m, "PowerShell") for m in ("PowerShell", "Bash|PowerShell", "*", "Power.*", "Bash", "Power")] == [True] * 4 + [False] * 2
    assert (agent_hooks.tools("claude"), agent_hooks.tools("codex")) == (("PowerShell", "Bash"), ("Bash",))


@pytest.mark.parametrize("up", [True, False])
def test_a_hook_that_leaves_git_bash_alone_is_named_and_updated(settings, monkeypatch, up):
    """0.6.1 and older wrote it so: where Claude Code has only its tool Bash, no command ever waited, and `doctor` said "ready"."""
    tried = []
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(check, "try_hook", lambda _name, _handler, tool: tried.append(tool) or ("loadcap run -- x", ""))
    agent_hooks.install("claude", **quiet)
    now = settings.read_text()
    settings.write_text(now.replace("Bash|Monitor|PowerShell", "PowerShell"))
    state, words = check.agent("claude", up)
    assert state == check.NOTE and tried == ["PowerShell"] * up
    assert not up or "but isn't called for those of Bash: loadcap agents install --claude --hooks" in words
    assert agent_hooks.install("claude", **quiet) == "updated" and settings.read_text() == now
    assert check.agent("claude", up)[0] == (check.OK if up else check.NOTE) and tried == ["PowerShell", "PowerShell", "Bash"] * up


@pytest.mark.parametrize("line,program", [
    ("C:\\a\\loadcap.exe run -- x", "C:\\a\\loadcap.exe"), ("& 'C:\\a b\\it''s\\loadcap.exe' run -- x", "C:\\a b\\it's\\loadcap.exe")])
def test_the_program_of_a_powershell_line(line, program):
    assert check._program(line) == program


def start(handler, event=b"{}", **more):
    return subprocess.run([handler["command"]] + handler["args"], input=event, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, **more)


def test_it_is_silent_when_loadcap_is_gone(monkeypatch, tmp_path):
    """A missing script would be exit code 2, which blocks the agent's command."""
    monkeypatch.setattr(agent_hooks, "SCRIPT", str(tmp_path / "gone.py"))
    p = start(agent_hooks.handler("claude", 0))
    assert (p.returncode, p.stdout, p.stderr) == (0, b"", b"")


def test_nothing_is_imported_from_the_project(tmp_path):
    for n in ("os", "json", "pre_tool_use", "re"):
        (tmp_path / (n + ".py")).write_text("print('taken from the project')")
    p = start(agent_hooks.handler("claude", 0), cwd=str(tmp_path))
    assert (p.returncode, p.stdout, p.stderr) == (0, b"", b"")


@real
def test_doctor_tries_it(settings, monkeypatch, tmp_path):
    sys.path.insert(0, os.path.join(agent_hooks.HERE, "..", "tests"))
    from instance import Instance
    with Instance() as inst:
        monkeypatch.setenv("LOADCAP_URL", inst.url)
        monkeypatch.setenv("LOADCAP_PORT", str(inst.port))
        monkeypatch.setenv("LOADCAP_HOME", inst.home)
        monkeypatch.setenv("PATH", os.path.dirname(sys.executable) + os.pathsep + os.path.join(os.path.dirname(sys.executable), "Scripts") +
                           os.pathsep + os.environ["PATH"])
        monkeypatch.setattr(check, "_get", lambda path: {})
        agent_hooks.install("claude", **quiet)
        assert check.agent("claude") == (check.OK, "ready: the hook that queues heavy commands works, in PowerShell and in Git Bash")
        settings.write_text(settings.read_text().replace('"Bash|Monitor|PowerShell"', '"Edit"'))
        state, words = check.agent("claude")
        assert state == check.TODO and 'set its "matcher" to "Bash|Monitor|PowerShell"' in words


@pytest.fixture
def started_by(monkeypatch):
    """The module, with its own processes(), which conftest.py has taken away."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("started_by_here", os.path.join(os.path.dirname(agent_hooks.SCRIPT), "started_by.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.sys, "platform", "win32")
    return mod


ZED = ["C:\\Program Files\\nodejs\\node.exe", "C:\\x\\node_modules\\@agentclientprotocol\\claude-agent-acp\\dist\\index.js"]
APP = ["C:\\Users\\me\\.local\\bin\\claude.exe", "--permission-prompt-tool", "stdio", "--disallowedTools", "Bash(cargo build)", "PowerShell(cargo:*)"]


def test_how_claude_code_was_started_is_read_on_windows_too(started_by, monkeypatch):
    """The rules in its options, and the app that shows its questions to a person."""
    there = {os.getpid(): ([], 40, 9), 40: (["C:\\lc\\python.exe", "-I"], 30, 8), 30: (APP, 20, 7), 20: (["C:\\Windows\\System32\\cmd.exe", "/c", "x"], 10, 6), 10: (ZED, 0, 5)}
    monkeypatch.setattr(started_by, "windows", lambda pid: there[pid])
    monkeypatch.setattr(started_by.os, "getppid", lambda: 40)
    assert started_by.processes() == [there[n][0] for n in (40, 30, 20, 10)]
    assert [r for option, s in started_by.settings() for r in s["permissions"]["deny"]] == ["Bash(cargo build)", "PowerShell(cargo:*)"]
    assert started_by.who_answers({}) == "person"


def test_a_number_that_windows_has_given_to_another_process_is_no_parent(started_by, monkeypatch):
    there = {os.getpid(): ([], 40, 9), 40: (["cmd.exe"], 30, 8), 30: (APP, 0, 20)}
    monkeypatch.setattr(started_by, "windows", lambda pid: there[pid])
    monkeypatch.setattr(started_by.os, "getppid", lambda: 40)
    assert started_by.processes() == [["cmd.exe"]]


@real
@pytest.mark.parametrize("tool, rule", [("Bash", "Bash(cargo build:*)"), ("PowerShell", "PowerShell(cargo build:*)")])
def test_a_rule_that_claude_code_got_as_an_option_counts(home, monkeypatch, tmp_path, tool, rule):
    """With a stand-in for Claude Code that starts the hook as it does, from a folder with letters of other languages."""
    from test_git_bash import NPM_CMD       # (any batch file; the hook only looks for programs)
    sys.path.insert(0, os.path.join(agent_hooks.HERE, "..", "tests"))
    from instance import Instance
    fake = tmp_path / "J\u00fcrgen \u65e5" / "claude-code" / "cli.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("import json, subprocess, sys\nsubprocess.run(json.load(open(sys.argv[1], encoding='utf-8')))\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "cargo.exe").write_text(NPM_CMD)
    h = agent_hooks.handler("claude", 0)
    (tmp_path / "hook.json").write_text(json.dumps([h["command"]] + h["args"]), encoding="utf-8")
    loadcap = os.path.join(os.path.dirname(sys.executable), "Scripts") + os.pathsep + os.path.dirname(sys.executable)
    if not shutil.which("loadcap", path=loadcap):
        pytest.skip("loadcap is not installed here as a command")
    event = {"tool_name": tool, "tool_input": {"command": "cargo build --release"}, "cwd": str(tmp_path), "permission_mode": "default"}
    python = getattr(sys, "_base_executable", sys.executable)       # (that of a virtual environment starts a second one: two of Claude Code)
    with Instance() as inst:
        env = dict(inst.env(), PATH=str(tmp_path / "bin") + os.pathsep + loadcap + os.pathsep + os.environ["PATH"], CLAUDE_CODE_SESSION_ATTENDED="1")

        def queued(*options):
            p = subprocess.run([python, str(fake), str(tmp_path / "hook.json")] + list(options), input=json.dumps(event).encode(), env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            assert not p.stderr, p.stderr
            return b"updatedInput" in p.stdout
        assert queued("--disallowedTools", "Bash(git push *)") and not queued("--disallowedTools", "Edit", rule)
        # an app that takes the questions itself, without a terminal: known by what it gives Claude Code
        env.update(CLAUDE_CODE_SESSION_ATTENDED="0", CLAUDE_CODE_ENTRYPOINT="t3-code")
        assert queued("--permission-prompt-tool", "stdio") and not queued("-p", "say --permission-prompt-tool=stdio")
