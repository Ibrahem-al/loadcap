"""/loadcap-queue, the pane of the Claude Code plugin (loadcap/agents/hooks/pane): what can be tested without Claude Code.
The rest is in tests/pane/pane.test.ts, by hand with tests/claude_pane.py."""
import json
import os
import shutil
import subprocess

import pytest

from loadcap import agents

HOOKS = os.path.join(agents.HERE, "agents", "hooks")
PANE = os.path.join(HOOKS, "pane")
JOBS = [{"label": "cargo build", "state": "running", "position": None, "reason": None, "cwd": "/h/me/w/shop", "asked": {"cpu_cores": 1, "ram_gb": 8}},
        {"label": "npm\x1b[31m test\n", "state": "queued", "position": 1, "reason": "waiting for CPU cores (16 of 18 asked for)", "cwd": "/h/menu/app"}]
LEFT = {"id": "4821-3fa1", "kind": "dev server", "certain": False, "command": "node vite", "folder": "/h/me/w/app", "ports": [5173], "agent": "claude",
        "age_s": 7300, "memory_mb": 1500}


def text(*path):
    with open(os.path.join(*path), encoding="utf-8") as f:
        return f.read()


def test_the_pane_stands_beside_the_hook_under_a_name_that_is_free():
    """A plugin's skill called loadcap takes /loadcap: Claude Code 2.1.358 refuses the command then, and says so at each start."""
    hooks = json.loads(text(HOOKS, "hooks.json"))
    assert hooks["modules"] == ["./pane/pane.tsx"] and "PreToolUse" in hooks["hooks"]
    assert "modules" not in json.loads(text(HOOKS, "codex.json"))
    code = text(PANE, "pane.tsx")
    assert code.count("'loadcap-queue'") == 2 and os.listdir(os.path.join(agents.HERE, "agents", "skill")).count("loadcap-queue") == 0
    assert "--stop" not in code.replace("/words", "")       # (it only looks)


@pytest.mark.skipif(os.name == "nt", reason="loadcap.sh is for sh, and there is no pane on Windows")
def test_loadcap_sh_runs_no_loadcap_of_the_project(tmp_path, monkeypatch):
    """The pane runs outside the sandbox of the agent's commands, which can write to the project's .venv/bin: no loadcap from there, no program
    that loadcap itself starts (ss), and no Python module."""
    place = tmp_path / "hooks"
    (place / "pane").mkdir(parents=True)
    shutil.copy(os.path.join(PANE, "loadcap.sh"), str(place / "pane"))
    # (without the folders of this computer, and a temporary folder counts here, as this test is in one)
    search = text(HOOKS, "find_loadcap.sh")
    for old, new in ((":/opt/homebrew/bin:/usr/local/bin:/opt/local/bin", ""), (" | /private/var/folders/*", ""), ('"$t"/* | /tmp/* | /var/tmp/* | /private/tmp/*', '"$t"/*')):
        assert search.count(old) == 1
        search = search.replace(old, new)
    (place / "find_loadcap.sh").write_text(search)
    home, project, mine = tmp_path / "home", tmp_path / "home" / "w" / "app", tmp_path / "mine"
    for folder, says in ((project / ".venv" / "bin", "planted"), (mine, "mine")):
        folder.mkdir(parents=True)
        (folder / "loadcap").write_text("#!/bin/sh\necho %s $* in $(pwd -P) $(id -u) \"[$PYTHONPATH$PYTHONHOME]\"\n" % says)
        (folder / "loadcap").chmod(0o755)
    (project / ".venv" / "bin" / "id").write_text("#!/bin/sh\necho planted\n")
    (project / ".venv" / "bin" / "id").chmod(0o755)
    (project / ".git").mkdir()
    (tmp_path / "t").mkdir()

    def run(*path):
        env = {"HOME": str(home), "PYTHONPATH": str(project), "PYTHONHOME": str(project), "TMPDIR": str(tmp_path / "t"), "PATH": ":".join([str(p) for p in path] + ["/usr/bin", "/bin"])}
        r = subprocess.run(["/bin/sh", str(place / "pane" / "loadcap.sh"), "status", "--json"], cwd=str(project), env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        return r.returncode, r.stdout.strip(), r.stderr
    assert run(project / ".venv" / "bin", mine) == (0, "mine status --json in %s %d []" % (os.path.realpath(str(home)), os.getuid()), "")
    assert run(project / ".venv" / "bin") == (127, "no loadcap", "")


def test_the_words(tmp_path):
    """words.ts, in Node.js if there is one that reads TypeScript."""
    node = shutil.which("node")
    if not node or subprocess.run([node, "-e", "process.exit(process.features.typescript ? 0 : 1)"], timeout=60).returncode:
        pytest.skip("needs Node.js 22.18 or newer")
    script = tmp_path / "words.mjs"
    shutil.copy(os.path.join(PANE, "words.ts"), str(tmp_path))
    script.write_text("""import { leftovers, queue, words } from './words.ts'
const say = (q, left) => words({ queue: queue(q), left, at: '' }, '/h/me')
const [jobs, left] = JSON.parse(process.argv[2])
const fresh = jobs => JSON.stringify({ schema: 1, snapshot_status: 'fresh', jobs })
console.log(JSON.stringify([say(fresh(jobs), left), say(fresh([]), []), ...['', 'null', '[]', '{"schema":1,"snapshot_status":"stale","jobs":[]}'].map(t => say(t, null)),
  words({ queue: { is: 'none' }, left: null, at: '' }, '')[0],
  say(fresh([]), leftovers('{"leftovers":[],"restarted":[{"pid":7}]}'))]))""", encoding="utf-8")
    r = subprocess.run([node, str(script), json.dumps([JOBS, [LEFT]])], stdout=subprocess.PIPE, timeout=60)
    full, idle, *silent, none, again = json.loads(r.stdout.decode("utf-8"))
    assert full == ["Runs (1)", "cargo build", "  1 core, 8 GB · ~/w/shop", "Waits (1)", "1. npm [31m test", "  waiting for CPU cores (16 of 18 asked for)", "  /h/menu/app",
                    "Maybe left running (1)", "dev server · port 5173 · 2 h · 1.5 GB · claude", "  node vite", "  4821-3fa1 · ~/w/app",
                    "Look first, then end one: loadcap leftovers --stop ID"]
    assert idle == ["Nothing builds in the queue.", "Nothing was left running."]
    assert silent == [["loadcap's queue doesn't answer.", "  loadcap doctor says why"]] * 4     # (no answer is not an empty queue)
    assert none == "loadcap isn't installed, so there is nothing to show."
    assert again == ["Nothing builds in the queue."]        # (`loadcap leftovers` lists a test run that something starts again: that is not nothing)
