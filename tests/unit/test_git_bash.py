"""The hook on Windows for lines that Claude Code runs in Git Bash (loadcap/agents/hooks/git_bash.py), everywhere: Windows' files and
names are made up. That a changed line does the same in a real Git Bash is in test_git_bash_real.py."""
import json
import os
import re
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "loadcap", "agents", "hooks"))
import git_bash  # noqa: E402
import pre_tool_use as hook  # noqa: E402
from hook_tools import SETTINGS, put  # noqa: E402

from loadcap import agent_hooks, check, kept_out, system  # noqa: E402

EXE = "C:\\Users\\me\\.local\\bin\\loadcap.exe"
LINE = "C:/Users/me/.local/bin/loadcap run "
NPM_CMD = '@ECHO off\nSET dp0=%~dp0\nSET PATHEXT=%PATHEXT:;.JS;=;%\n"%_prog%"  "%dp0%\\npm-cli.js" %*\n'      # (as npm writes them)
PARTS = '@echo off\n:loop\nif "%~1"=="" goto run\nset ARGS=%ARGS% %1\nshift\ngoto loop\n'                     # (as sbt.bat does it)


@pytest.fixture
def pc(tmp_path, home, monkeypatch):
    """A folder of programs, as they lie on a Windows computer, and a project."""
    tools, own, project = tmp_path / "tools", tmp_path / "msys64", tmp_path / "project"
    for n in ("cargo.exe", "python.exe", "pytest.exe", "docker.exe", "go.exe", "bash.exe", "timeout.exe", "only.cmd", "both", "both.exe"):
        put(tools / n, "")
    for n in ("npm", "npx", "mvn"):
        put(tools / n, "#!/bin/sh\n")
        put(tools / (n + ".cmd"), PARTS if n == "mvn" else NPM_CMD)
    put(tools / "gradle", "#!/bin/sh\n")                # (a script for sh alone: `loadcap run` can't start it)
    for n in ("make.exe", "msys-2.0.dll"):
        put(own / n, "")
    put(project / "gradlew", "#!/bin/sh\n")
    put(project / "gradlew.bat", '"%JAVA_EXE%" -jar gradle-wrapper.jar %*\n')
    put(project / "mvnw", "#!/bin/sh\n")
    put(project / "web" / "package.json", {"scripts": {"build": "next build", "lint": "eslint ."}})
    for n in ("vitest", "vitest.cmd"):
        put(project / "web" / "node_modules" / ".bin" / n, NPM_CMD)
    for n in ("activate", "python.exe", "pytest.exe"):
        put(project / ".venv" / "Scripts" / n, "")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (tools, own))))
    for k, v in {"WINDOWS": True, "git_bash": git_bash, "find_loadcap": lambda: EXE, "coordinator_settings": lambda: dict(SETTINGS),
                 "lease_size": lambda *_a: (2, 2)}.items():
        monkeypatch.setattr(hook, k, v, raising=False)
    monkeypatch.delenv("LOADCAP_HOOK", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return project


def change(line, pc, folder="web"):
    try:
        new = hook.rewrite(line, str(pc / folder), "claude", env={})
    except hook.UNREADABLE:
        return None
    return new and new.replace(LINE + "-q -- ", "RUN-q ").replace(LINE + "-- ", "RUN ")


@pytest.mark.parametrize("line, want", [
    ("npm run build", "RUN npm run build"),
    ("npm run build 2>&1 | tail -20", "RUN-q npm run build 2>&1 | tail -20"),
    ("cargo build --release && echo done", "RUN cargo build --release && echo done"),
    ("cargo.exe test", "RUN cargo.exe test"),
    ("CI=1 npx vitest run", "CI=1 RUN npx vitest run"),
    ("env CI=1 npx vitest run", "RUN env CI=1 npx vitest run"),
    ("time cargo test", "time RUN cargo test"),
    ("cd ../web && npm run build", "cd ../web && RUN npm run build"),
    ("cd .. && ./gradlew assembleDebug -Pfoo=bar", "cd .. && RUN ./gradlew assembleDebug -Pfoo=bar"),
    ("../gradlew build", "RUN ../gradlew build"), ("../gradlew.bat build -Pa=b", "RUN ../gradlew.bat build -Pa=b"),
    ("./node_modules/.bin/vitest run --reporter=dot", "RUN ./node_modules/.bin/vitest run --reporter=dot"),
    ("npx vitest run --root \"my app\"", "RUN npx vitest run --root \"my app\""),
    # a program for Windows gets every word as it does from Git Bash itself, whatever Git Bash makes of it on the way
    ("docker build -t a/b:1 -f /c/x/Dockerfile .", "RUN docker build -t a/b:1 -f /c/x/Dockerfile ."),
    ("python -m pytest -n 4 --ignore '/c/x y/*' -o \"a=b;c\"", "RUN python -m pytest -n 4 --ignore '/c/x y/*' -o \"a=b;c\""),
    ("cargo build -j $(nproc)", "RUN cargo build -j $(nproc)"),
    ("PYTHONPATH=src pytest -n 4 tests", "RUN env PYTHONPATH=src pytest -n 4 tests"),
    ("source ../.venv/Scripts/activate && pytest -n 4", "source ../.venv/Scripts/activate && RUN pytest -n 4"),
    # one of Git Bash's or MSYS2's own, and a batch file that takes its words apart: only plain ones
    ("make -j8", "RUN make -j8"), ("make -j8 BUILD=release out/x", "RUN make -j8 BUILD=release out/x"),
    ("mvn package -DskipTests", "RUN mvn package -DskipTests"),
])
def test_heavy_commands_get_the_prefix_and_nothing_else_changes(pc, line, want):
    assert change(line, pc) == want


@pytest.mark.parametrize("line", [
    "npm run lint", "git status", "cargo --version", "cargo build | npm run build",
    # not there, or not the same program for both
    "gradle build", "only build", "both build", "cd .. && ./mvnw package", "./gradlew build", "yarn build", "..\\\\gradlew build",
    # bash and timeout are other programs on Windows' own PATH
    "bash -c 'npm run build'", "sh build.sh", "timeout 60 cargo build",
    # Git Bash would change these words on the way to loadcap, and not on the way to its own program
    "make -j8 PREFIX=/usr/local", "make -j8 -C /c/x", "make -j8 'A=b c'", "make -j8 *.c", "make -j8 $X", "PYTHONPATH=/c/x pytest -n 4",
    "PYTHONPATH=a:b pytest -n 4", "PYTHONPATH=src pytest -n 4 -k 'a or b'", "env X=/c/y npx vitest run",
    # cmd.exe would read these in another way than sh
    "npm run build -- 'a&b'", "npm run build -- %PATH%", "npm run build -- $X", "npm run build -- 'a\"b'", "npm run build -- ''", "npm run build -- a^b",
    "../gradlew.bat build 'a b'", "mvn package -Dfoo=bar", "mvn package 'a b'", "mvn package a,b",
    # the place of a name may change before it is used
    "source ./env.sh && cargo build", "export PATH=/c/x:$PATH && cargo build", "PATH=/c/x:$PATH cargo build", "source ../.venv/bin/activate && cargo build",
    "source ../.venv/Scripts/activate && gradle build",
    # shell_line.py leaves these alone everywhere
    "(cargo build)", "cargo build &", "for i in 1 2; do cargo build; done", "cargo build <<X\nX",
    # where is that?
    "cd /tmp/x && ./gradlew build", "cd - && npm run build", "pushd .. && npm run build",
])
def test_everything_else_is_left_alone(pc, line):
    assert change(line, pc) is None


@pytest.mark.parametrize("path, want", [
    ("/c/Users/me/web", "C:\\Users\\me\\web"), ("/d", "D:\\"), ("C:/x", "C:\\x"), ("c:/x/y", "C:\\x\\y"), ("web/a", "web/a"), ("../x", "../x"), ("cd", "cd"),
    ("C:x", None), ("//server/share", None)])
def test_a_folder_as_git_bash_names_it(path, want):
    assert git_bash.folder(path) == want


def test_a_folder_of_git_bashs_own_is_none_of_windows(monkeypatch):
    monkeypatch.setattr(git_bash, "os", types.SimpleNamespace(name="nt"))
    assert [git_bash.folder(p) for p in ("/tmp", "/usr/src/app", "/cd/x", "/c/x", "x")] == [None, None, None, "C:\\x", "x"]


def test_loadcap_is_called_as_on_the_other_systems(tmp_path):
    """Without .exe and in no quotes, so `Bash(*loadcap run -- npm test)` fits. With a file loadcap beside loadcap.exe Git Bash would take that."""
    assert git_bash.call(EXE) == LINE.split()[0] == hook.quote(git_bash.call(EXE))
    assert hook.quote(git_bash.call("C:\\Users\\J Doe\\loadcap.exe")) == "'C:/Users/J Doe/loadcap'"
    exe = put(tmp_path / "loadcap.exe", "")
    assert git_bash.call(str(exe)) == str(tmp_path / "loadcap").replace("\\", "/")
    put(tmp_path / "loadcap", "")
    assert git_bash.call(str(exe)) == str(exe).replace("\\", "/")


@pytest.mark.parametrize("kind", ["allow", "ask", "deny"])
@pytest.mark.parametrize("rule, kept, others", [
    ("cargo build:*", ["cargo build", "cargo.exe build"], ["cargo test"]), ("./gradlew *", ["cd .. && ./gradlew build"], ["npm run build"]),
    ("npm run build", ["npm run build"], ["npx vitest run"]), ("cd .. && cargo build", ["cd .. && cargo build"], ["cargo test"])])
def test_a_command_that_a_rule_for_bash_names_stays_as_it_is(pc, home, kind, rule, kept, others):
    put(home / ".claude" / "settings.json", {"permissions": {kind: ["Bash(%s)" % rule, "PowerShell(cargo test *)", "PowerShell(npx *)"]}})
    assert [change(c, pc) for c in kept] == [None] * len(kept) and all(change(c, pc) for c in others)


def answers(tool, line, pc, agent="claude", **more):
    return hook.answer(agent, dict({"tool_name": tool, "tool_input": {"command": line}, "cwd": str(pc / "web"), "permission_mode": "default"}, **more))


def test_the_hook_answers_for_git_bash_and_not_for_the_monitor(pc, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOOK", "quiet")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ATTENDED", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    got = answers("Bash", "npm run build 2>&1 | tail -5", pc)["hookSpecificOutput"]
    assert got["updatedInput"] == {"command": LINE + "-q -- npm run build 2>&1 | tail -5"} and "permissionDecision" not in got
    assert answers("Monitor", "npm run build", pc) is None and answers("Bash", "npm run build", pc, permission_mode="dontAsk") is None


def test_doctor_names_the_rules_that_keep_commands_of_git_bash_out(pc, home, monkeypatch):
    """The line in the agent (kept_out() in pre_tool_use.py) says that it does."""
    put(home / ".claude" / "settings.json", {"permissions": {"allow": ["Bash(npm run build)", "PowerShell(cargo build)"]}})
    monkeypatch.chdir(pc / "web")
    line, = kept_out.lines("claude", hook)
    assert "replace the rule with Bash(%s-- npm run build)" % LINE in line
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(agent_hooks, "installed", lambda _name: {})
    monkeypatch.setattr(check.project_file, "hook_part", lambda _name: hook)
    assert [words for _, _, words in check.rule_lines("claude")] == [line] and check.rule_lines("codex") == []


def test_nothing_of_it_is_loaded_on_other_systems():
    """The hook runs before every command of the agent."""
    import subprocess
    out = subprocess.run([sys.executable, "-S", "-E", "-c", "import sys; sys.path.insert(0, %r); import pre_tool_use; print('git_bash' in sys.modules)"
                          % os.path.dirname(git_bash.__file__)], stdout=subprocess.PIPE, text=True, timeout=30).stdout.strip()
    assert out == str(os.name == "nt")


def test_the_matcher_is_one_for_bash_in_claude_codes_words(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    matcher = agent_hooks.group("claude", 0)["matcher"]
    assert re.match(r"[\w|]+$", matcher) and all(check.for_shell_commands(matcher, t) for t in ("Bash", "PowerShell", "Monitor"))
    assert json.dumps(matcher) == '"Bash|Monitor|PowerShell"'
