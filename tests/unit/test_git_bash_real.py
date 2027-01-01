"""The hook on Windows with a real Git Bash: a line that it has changed gives the same arguments, output, files and exit code as before.
The lines are made at random from the parts below; LOADCAP_BASH_LINES=500 tries more of them. (Made-up ones: test_git_bash.py.)"""
import json
import os
import random
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

if os.name != "nt":
    pytest.skip("Windows only", allow_module_level=True)

from test_powershell_real import LOADCAP, coordinator, env as hook_env, hook, tools  # noqa: E402,F401  (coordinator, hook_env, tools: fixtures)
from test_windows_codex import GIT_BASH  # noqa: E402
from windows_tree import run as run_tree  # noqa: E402

pytestmark = [pytest.mark.skipif(not LOADCAP, reason="loadcap is not installed here as a command"),
              pytest.mark.skipif(not os.path.isfile(GIT_BASH), reason="no Git Bash here")]
SCRIPT = b'#!/bin/sh\nbasedir=$(dirname "$0")\nexec "$basedir/args.exe" "$@"\n'       # (as npm, Maven and Gradle have one beside the .cmd)

HEAVY = ["cargo build", "cargo.exe test", "dotnet publish", "cmake --build .", "mvn package", "npx next build", "npx vite build", "../gradlew assemble",
         "../gradlew.bat build", "time cargo build", "CI=1 npx next build", "env CI=1 npx next build", "PYTHONPATH=src pytest -n 4", "nice cargo build"]
WORDS = ["--release", "-j 4", "x", "a/b.c", "..", "./x", "../y", "/app", "--base=/app/", "--base /app/", "/c/x/y", "C:/x/y", "-p:Out=/x", "/p:X=1", "//x", "-I/usr/include",
         "/usr/bin:/c/x", "a:b", "a=b", "a=/b:/c", "@x", "@scope/x", "x@1.2", "a,b", "/a,/b", "-Dfoo.bar=1", "--a=b/c", "'a b'", '"a b"', "'/a b/c'", "it\\'s", "'say \"x\"'",
         "'a&b'", "'a|b'", "'%PATH%'", "'a^b'", "'!x!'", "'$x'", "$HOME", '"$HOME/a b"', "$(echo a b)", "*.c", "'*.c'", "'a\\b'", "'c:\\d e\\'", "''", "'#x'", "~",
         "\u00fc", "exit3", "exit0", "exit1", "build:prod", "--", "-t 'a b'", "tests/a.py::b"]
BEFORE = ["", "", "", "echo hi; ", "cd sub && ", "cd .. && cd sub && ", "git --version && ", "args.exe exit2; ", "echo 'a b' | ", "args.exe one\n", "args.exe exit1 || ",
          "mkdir -p made && ", "source venv/Scripts/activate && ", "set -o pipefail; "]
AFTER = ["", "", "", "; echo done", " | tail -2", " 2>/dev/null", " > out.txt", " > out.txt; cat out.txt", " >> out.txt", " &> /dev/null", " 2>&1", " 2>err.txt",
         " 2>&1 | tail -3", " && echo yes", " || echo no", "; args.exe exit4", " | sort", "; echo $?", "\necho next", " | args.exe last", " < in.txt",
         " 2>&1 | tail -3; echo ${PIPESTATUS[0]}"]


@pytest.fixture
def env(hook_env, tools, home, monkeypatch):                                        # noqa: F811
    for n in ("mvn", "npx"):
        (tools / n).write_bytes(SCRIPT)
    if not (tools / "pytest.exe").exists():
        shutil.copy(str(tools / "args.exe"), str(tools / "pytest.exe"))
    monkeypatch.setattr(hook, "lease_size", lambda *_a: (1, 0.1))
    return hook_env


def fresh(folder, tools):                                                           # noqa: F811
    work = folder / "sub"
    shutil.rmtree(str(folder), ignore_errors=True)
    (work / "venv" / "Scripts").mkdir(parents=True)
    (work / "venv" / "Scripts" / "activate").write_bytes(b"export PATH=\"$PWD/venv/Scripts:$PATH\"\n")
    (work / "venv" / "Scripts" / "python.exe").write_bytes(b"")
    (work / "in.txt").write_text("a line\n")
    (folder / "gradlew").write_bytes(b'#!/bin/sh\nexec "%s" "$@"\n' % str(tools / "args.exe").replace("\\", "/").encode())
    (folder / "gradlew.bat").write_text('@"%s" %%*\r\n' % (tools / "args.exe"))
    return work


def does(line, env, folder, tools):                                                 # noqa: F811
    """What a line does: (exit code, stdout, stderr, files). Both runs of a line have the same folder: messages show its name."""
    work = fresh(folder, tools)
    p = run_tree([GIT_BASH, "-c", line], cwd=str(work), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    # (`time` counts loadcap too)
    err = b"\n".join(ln for ln in p.stderr.replace(b"\r\n", b"\n").split(b"\n") if not ln.startswith((b"loadcap run: ", b"real\t", b"user\t", b"sys\t")))
    files = {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file()}
    shutil.rmtree(str(folder))
    return p.returncode, p.stdout, err, files


def changed(line, work):
    try:
        return hook.rewrite(line, str(work), "claude", env={})
    except hook.UNREADABLE:
        return None


def lines(rnd):
    while True:
        words = [rnd.choice(WORDS) for _ in range(rnd.choice((0, 1, 1, 1, 2, 2, 3)))]
        heavy, after = rnd.choice(HEAVY), rnd.choice(AFTER)
        if not (heavy.startswith("time ") and ("2>" in after or "&>" in after)):      # (loadcap's own lines go where `time` writes: no -q there)
            yield rnd.choice(BEFORE) + " ".join([heavy] + words) + after


@pytest.mark.parametrize("half", [0, 1])          # (every second line, as in test_powershell_real.py)
def test_a_changed_line_does_the_same(half, env, tools, tmp_path):                        # noqa: F811
    want, made, found = int(os.environ.get("LOADCAP_BASH_LINES") or 60), 0, {}
    known = fresh(tmp_path / "known", tools)
    for line in lines(random.Random(int(os.environ.get("LOADCAP_BASH_SEED") or 1))):
        made += 1
        new = changed(line, known)
        if new:
            found[line] = new
        if len(found) == want:
            break
        assert made < want * 100, "only %d lines of %d were changed" % (len(found), made)

    def both(item):
        n, (line, new) = item
        a, b = (does(x, env, tmp_path / str(n), tools) for x in (line, new))
        return None if a == b else "%r\n  -> %r\n  plain   %r\n  loadcap %r" % (line, new, a, b)
    with ThreadPoolExecutor(4) as pool:
        bad = [x for x in pool.map(both, list(enumerate(found.items()))[half::2]) if x]
    print("%d lines compared, of %d made" % (len(range(half, want, 2)), made))
    assert not bad, "%d of %d differ:\n%s" % (len(bad), len(range(half, want, 2)), "\n".join(bad[:60]))


@pytest.mark.skipif(not shutil.which("npm"), reason="npm is not installed")
def test_real_npm_does_the_same(env, tools, tmp_path, monkeypatch):                 # noqa: F811
    monkeypatch.setattr(__import__("sys").modules["heavy_commands"], "_package_script", lambda *_a: ("npm", 1, 1))
    lines = ("npm run build", "npm run fails; echo $?", "npm run build 2>&1 | tail -1", "npm run -s build -- --base=/app/ 'a b' x=y", "CI=1 npm run build > out.txt")
    one = threading.Lock()          # (the hook itself has one line at a time)

    def both(item):
        n, line = item
        folder = tmp_path / str(n)
        results = []
        for new in (False, True):
            folder.mkdir()
            (folder / "package.json").write_text(json.dumps({"name": "x", "version": "1.0.0", "scripts": {"build": "args.exe built", "fails": "args.exe exit3"}}))
            with one:
                text = changed(line, folder) if new else line
            assert text and (LOADCAP[:-4].replace("\\", "/") in text) is new, text
            p = run_tree([GIT_BASH, "-c", text], cwd=str(folder), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
            out = folder / "out.txt"
            results.append((p.returncode, p.stdout, out.read_bytes() if out.exists() else None))
            shutil.rmtree(str(folder))
        return None if results[0] == results[1] else (line, results)
    with ThreadPoolExecutor(4) as pool:
        bad = [x for x in pool.map(both, enumerate(lines)) if x]
    assert not bad


def test_the_installed_hook_answers_and_the_changed_line_runs(env, tools, coordinator, tmp_path):          # noqa: F811
    """As Claude Code does it: the hook by its list of arguments, then the line in Git Bash."""
    from loadcap import agent_hooks
    h = agent_hooks.handler("claude", 3)
    event = {"tool_name": "Bash", "tool_input": {"command": "cargo build 'a b' /app exit5", "timeout": 1000}, "cwd": str(tmp_path), "permission_mode": "default"}
    e = dict(env, LOADCAP_URL=coordinator.url, CLAUDE_CODE_SESSION_ATTENDED="1", PATH=env["PATH"] + os.pathsep + os.path.dirname(LOADCAP))
    p = run_tree([h["command"]] + h["args"], input=json.dumps(event).encode(), env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    assert p.returncode == 0 and not p.stderr, p.stderr
    got = json.loads(p.stdout.decode())["hookSpecificOutput"]["updatedInput"]
    assert got["timeout"] == 1000 and got["command"].endswith("/loadcap run -- cargo build 'a b' /app exit5")
    before, after = (run_tree([GIT_BASH, "-c", x], env=e, cwd=str(tmp_path), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60)
                     for x in (event["tool_input"]["command"], got["command"]))
    assert (after.returncode, after.stdout) == (before.returncode, before.stdout) and after.returncode == 5
