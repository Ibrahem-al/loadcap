"""The queue in Claude Code's status line (loadcap/claude_line.py): only where there is none, and gone without a trace."""
import json
import os

import pytest

from loadcap import agent_hooks, claude_line, cli, init_asks, system

pytestmark = pytest.mark.skipif(system.WINDOWS, reason="not offered on Windows")
EXE = "/opt/my tools/bin/loadcap"
WHOLE = {"type": "command", "command": "'/opt/my tools/bin/loadcap' status --line", "refreshInterval": 5}


@pytest.fixture(autouse=True)
def exe(home, monkeypatch):
    monkeypatch.setattr(claude_line, "_exe", lambda: EXE)


def settings(text=None):
    path = agent_hooks.hook_path("claude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if text is not None:
        with open(path, "w") as f:
            f.write(text)
    return path


def run(*argv):
    with pytest.raises(SystemExit) as e:
        cli.main(["agents"] + list(argv))
    return e.value.code or 0


def read(path):
    with open(path) as f:
        return f.read()


@pytest.mark.parametrize("before", [
    None, '{}', '{"model": "opus"}', '{\n\t"model": "opus",\n\t"hooks": {"PreToolUse": []}\n}\n', '{\n  "env": {"statusLines": "1"}\n}'])
def test_install_and_uninstall_give_the_file_back(before):
    path = settings(before)
    assert run("install", "--claude", "--hooks", "--status-line") == 0
    doc = json.loads(read(path))
    assert doc["statusLine"] == WHOLE and doc["hooks"]["PreToolUse"]
    assert run("install", "--claude", "--hooks", "--status-line") == 0 and json.loads(read(path)) == doc      # (once is enough)
    assert run("uninstall", "--claude") == 0
    assert read(path) == before if before else not os.path.exists(path)
    assert [n for n in os.listdir(os.path.dirname(path)) if "backup" in n] == [] if before else True


@pytest.mark.parametrize("which", [["--claude"], ["--claude", "--status-line"], ["--all"]])
def test_without_the_hook_no_copy_of_the_same_file_stays(which):
    path = settings('{"model": "opus"}')
    run("install", "--claude", "--status-line")
    assert run("uninstall", *which) == 0 and read(path) == '{"model": "opus"}'
    assert [n for n in os.listdir(os.path.dirname(path)) if "backup" in n] == []


def test_only_the_line_goes():
    path = settings('{"model": "opus"}')
    run("install", "--claude", "--hooks"), run("install", "--claude", "--status-line")
    assert run("uninstall", "--claude", "--status-line") == 0
    assert "statusLine" not in read(path) and agent_hooks.installed("claude")
    run("install", "--claude", "--status-line"), run("uninstall", "--claude", "--hooks")
    assert json.loads(read(path)) == {"model": "opus", "statusLine": WHOLE}


def test_both_go_when_both_are_named():
    path = settings('{"model": "opus"}')
    run("install", "--claude", "--hooks", "--status-line")
    assert run("uninstall", "--claude", "--hooks", "--status-line") == 0 and json.loads(read(path)) == {"model": "opus"}


def test_a_path_that_is_gone_is_renewed(tmp_path):
    there = tmp_path / "loadcap"
    there.write_text("")
    text = '{\n\t"statusLine": {"type": "command", "command": "%s status --line",  "refreshInterval": 5},\n\t"model": "opus"\n}'
    path = settings(text % there)
    assert not claude_line.renew() and read(path) == text % there           # (another installation that is still here)
    there.unlink()
    assert claude_line.renew() and read(path) == text % "'/opt/my tools/bin/loadcap'"
    own = '{"statusLine": {"type": "command", "command": "/gone/line.sh"}}'
    settings(own)
    assert not claude_line.renew() and read(path) == own


@pytest.mark.parametrize("own", ['{"type": "command", "command": "~/.claude/line.sh"}', "null",
                                 '{"type": "command", "command": "~/line.sh; echo; /x/loadcap status --line"}',
                                 '{"type": "command", "command": "/x/loadcap status --line", "refreshInterval": 5, "padding": 0}'])
def test_a_line_of_the_persons_own_stays(own, capsys):
    text = '{"statusLine": %s}' % own
    path = settings(text)
    assert not claude_line.can_add()
    assert run("install", "--claude", "--status-line") == 0 and read(path) == text
    assert "of your own" in capsys.readouterr().out
    assert run("uninstall", "--claude", "--status-line") == 0 and read(path) == text


@pytest.mark.parametrize("text", ["", "{", "[1]"])
def test_a_file_that_cannot_be_edited_stays(text):
    path = settings(text)
    assert not claude_line.can_add()
    assert run("install", "--claude", "--status-line") == 1 and read(path) == text


def test_it_is_for_claude_code():
    assert run("install", "--codex", "--status-line") == 2


def test_the_question_of_init_names_it(monkeypatch):
    out = []
    path = settings("{}")
    monkeypatch.setattr(init_asks, "somebody_there", lambda: True)
    monkeypatch.setattr(init_asks, "_typed", lambda: False)
    monkeypatch.setattr("builtins.input", lambda q: "n")
    assert init_asks.ask(out.append) == [] and any("the queue below Claude Code's prompt" in ln for ln in out)
    settings('{"statusLine": {"type": "command", "command": "x"}}')
    del out[:]
    init_asks.ask(out.append)
    assert out and not any("below Claude Code's prompt" in ln for ln in out) and read(path).count("statusLine") == 1
