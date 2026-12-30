"""`loadcap init` asks before it touches agent files, and asks only a person: with a real pseudo terminal."""
import os
import pty
import re
import select
import subprocess
import sys
import termios
import time

import pytest

from loadcap import agent_hooks, agents, init_asks

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# the real command, without a service and without the check at the end
INIT = ("import sys; from loadcap import check, cli, install; install.install = lambda **k: True; "
        "check.show = lambda *a: print('CHECKED'); sys.argv = ['loadcap', 'init'] + sys.argv[1:]; sys.exit(cli.main())")
QUESTION = "too? [y/N] "
OLD_TEXT = "Agents use loadcap when their instructions say so"


@pytest.fixture(autouse=True)
def _env(home, monkeypatch):
    for k in init_asks.NOBODY:          # (the tests themselves run in CI, or are started by an agent)
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PYTHONPATH", ROOT)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")      # (Apple's Python would write it into the home folder)


def tree(home):
    return {str(p.relative_to(home)): p.read_text() for p in home.rglob("*") if p.is_file()}


def init(answer=None, args=(), before=b"", piped=(), at_least=1):
    """-> (output, exit code). answer: typed when the question is there. piped: which of 0 and 1 are no terminal.
    at_least: as set by `stty min`."""
    master, slave = pty.openpty()
    mode = termios.tcgetattr(slave)
    mode[6][termios.VMIN] = at_least
    termios.tcsetattr(slave, termios.TCSANOW, mode)
    try:
        if before:
            os.write(master, before)
        out_pipe = subprocess.PIPE if 1 in piped else slave
        p = subprocess.Popen([sys.executable, "-c", INIT] + list(args), stdin=subprocess.DEVNULL if 0 in piped else slave,
                             stdout=out_pipe, stderr=slave, start_new_session=True)
        os.close(slave)
        slave = None
        text, end = b"", time.monotonic() + 30
        fds = [master] + ([p.stdout.fileno()] if 1 in piped else [])
        while fds:
            assert time.monotonic() < end, "it hangs: %r" % text
            for fd in select.select(fds, [], [], 0.2)[0]:
                try:
                    new = os.read(fd, 4096)
                except OSError:         # (Linux: the other end is closed)
                    new = b""
                if not new:
                    fds.remove(fd)
                text += new
            if answer is not None and QUESTION.encode() in text:
                os.write(master, answer)
                answer = None
        if p.stdout:
            p.stdout.close()
        return text.decode().replace("\r\n", "\n"), p.wait(10)
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
        if "p" in locals() and p.poll() is None:
            p.kill()
            p.wait()


@pytest.mark.parametrize("answer", [b"\n", b"n\n", b"yellow\n", b"\x04"])
def test_anything_but_yes_changes_nothing(home, answer):
    (home / ".codex").mkdir()
    (home / ".codex" / "AGENTS.md").write_text("mine\n")
    old = tree(home)
    out, rc = init(answer)
    assert QUESTION in out and rc == 0 and tree(home) == old
    assert OLD_TEXT in out and "CHECKED" in out


@pytest.mark.parametrize("answer", [b"y\n", b"YES\n"])
def test_yes_sets_up_the_agents_that_are_here(home, answer):
    for d in (".codex", ".claude"):
        (home / d).mkdir()
    (home / ".codex" / "AGENTS.md").write_text("mine\n")
    out, rc = init(answer)
    assert "Set up Codex and Claude Code too? [y/N]" in out and rc == 0 and "CHECKED" in out and OLD_TEXT not in out
    assert agents.BEGIN in (home / ".codex" / "AGENTS.md").read_text() and agents.BEGIN in (home / ".claude" / "CLAUDE.md").read_text()
    assert agent_hooks.installed("codex") and agent_hooks.installed("claude") and not (home / ".gemini").exists()
    # the files it named before the question are the ones it wrote (and the backup)
    named = set(re.findall(r"^  (?:rules|skill|hook) +(\S+)$", out.split("Set up Codex")[0], re.M))
    assert named == {str(home / f) for f in tree(home) if ".loadcap-backup-" not in f}
    # set up now: the next `init`, after an upgrade, has nothing to ask
    out, rc = init()
    assert QUESTION not in out and rc == 0


def test_gemini_clis_extension_brings_the_rules_already(home):
    (home / ".gemini" / "extensions" / "loadcap").mkdir(parents=True)
    out, rc = init(b"y\n")
    assert rc == 0 and QUESTION not in out and OLD_TEXT in out and tree(home) == {}


def test_only_new_agents_are_asked_about(home):
    assert init_asks.new_agents() == []
    for d in (".codex", ".claude", ".gemini"):
        (home / d).mkdir()
    assert init_asks.new_agents() == ["codex", "claude", "gemini"]
    assert [w for _, w in init_asks.files("gemini")] == ["rules"]
    (home / ".codex" / "config.toml").write_text('[plugins."loadcap@loadcap"]\nenabled = true\n')
    (home / ".claude" / "settings.json").write_text('{"enabledPlugins": {"loadcap@another-marketplace": true}}')
    assert init_asks.new_agents() == ["gemini"]
    (home / ".claude" / "settings.json").unlink()
    agent_hooks.install("claude", say=lambda *_: None)
    agents.install(["gemini"], say=lambda *_: None)
    assert init_asks.new_agents() == []


@pytest.mark.parametrize("how", [
    {"piped": (0,)}, {"piped": (1,)}, {"piped": (0, 1)}, {"before": b"echo next\n"}, {"args": ["--no-load"]},
    {"folder": False}] + [{"env": k} for k in init_asks.NOBODY])
def test_nobody_is_asked(home, monkeypatch, how):
    if how.pop("folder", True):
        (home / ".codex").mkdir()
    if "env" in how:
        monkeypatch.setenv(how.pop("env"), "1")
    out, rc = init(**how)
    assert QUESTION not in out and OLD_TEXT in out and rc == 0 and tree(home) == {}


@pytest.mark.parametrize("early, at_least", [(b"y", 1), (b"yes", 1), (b"y\n", 1), (b"y\ny", 1), (b"y", 2), (b"yes", 4)])
def test_what_was_typed_before_the_question_is_no_answer(home, early, at_least):
    """Also without its Enter: a terminal keeps such a line to itself, and Enter alone would then have been a yes."""
    (home / ".codex").mkdir()
    out, rc = init(b"\n", before=early, at_least=at_least)
    assert rc == 0 and QUESTION not in out and OLD_TEXT in out and tree(home) == {}


def test_what_was_typed_stays_there_for_the_shell():
    master, slave = pty.openpty()
    try:
        os.write(master, b"echo next\nls")
        code = "from loadcap import init_asks; import sys; print(init_asks._typed(), init_asks._typed(), repr(sys.stdin.readline()))"
        p = subprocess.run([sys.executable, "-c", code], stdin=slave, stdout=subprocess.PIPE, text=True, timeout=30)
        assert p.stdout == "True True 'echo next\\n'\n"
    finally:
        os.close(master)
        os.close(slave)


def test_in_the_background_of_a_shell_it_goes_on_without_asking(home):
    """There, changing the terminal's settings would stop it (SIGTTOU), and so would reading the answer."""
    (home / ".codex").mkdir()
    shell = ("import fcntl, os, subprocess, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
             "p = subprocess.Popen(sys.argv[1:], preexec_fn=lambda: os.setpgid(0, 0))\n"
             "_, status = os.waitpid(p.pid, os.WUNTRACED); p.kill(); sys.exit(9 if os.WIFSTOPPED(status) else status >> 8)")
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen([sys.executable, "-c", shell, sys.executable, "-c", INIT], stdin=slave, stdout=slave,
                             stderr=subprocess.STDOUT, start_new_session=True)
        text, end = b"", time.monotonic() + 30
        while p.poll() is None:         # (it can't end before its output has been read)
            assert time.monotonic() < end, "it hangs: %r" % text
            if select.select([master], [], [], 0.2)[0]:
                text += os.read(master, 4096)
        assert p.returncode == 0 and QUESTION not in text.decode() and tree(home) == {}
    finally:
        if p.poll() is None:
            p.kill()
        os.close(slave)
        os.close(master)


def test_a_skill_that_is_no_file_does_not_hold_it_up(home):
    skill = home / ".claude" / "skills" / "loadcap"
    skill.mkdir(parents=True)
    os.mkfifo(str(skill / "SKILL.md"))
    out, rc = init()
    assert rc == 0 and "is a skill of your own, or was changed" in out and QUESTION not in out
    agents.uninstall(["claude"], say=lambda *_: None)
    assert os.listdir(skill) == ["SKILL.md"]


def test_an_agent_that_cannot_be_set_up_completely_is_left_out(home):
    skill = home / ".claude" / "skills" / "loadcap"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("mine")
    (skill / "notes.txt").write_text("mine too")
    (home / ".codex").mkdir()
    (home / ".codex" / "hooks.json").write_text("{")
    (home / ".gemini").mkdir()
    old = tree(home)
    out, rc = init(b"y\n")
    assert rc == 0 and "Set up Gemini CLI too? [y/N]" in out
    assert "Claude Code is left out, nothing of it was changed: %s is a skill of your own" % skill in out
    assert "Codex is left out, nothing of it was changed: %s is not valid JSON" % (home / ".codex" / "hooks.json") in out
    assert {k: v for k, v in tree(home).items() if ".gemini" not in k} == old


def test_rules_in_another_encoding_stop_it_before_anything_is_written(home):
    (home / ".codex").mkdir()
    (home / ".claude").mkdir()
    path = home / ".claude" / "CLAUDE.md"
    path.write_bytes(b"caf\xe9\n")
    for hooks in ([], ["--hooks"]):
        out, rc = init(args=["--agents", "codex,claude"] + hooks)
        assert rc == 1 and "none of their files was changed: %s is not UTF-8 text" % path in out
        assert "then run: loadcap agents install --codex --claude%s\n" % "".join(" " + h for h in hooks) in out
        assert [p for p in home.rglob("*") if p.is_file()] == [path]
    out, rc = init(b"y\n")
    assert rc == 0 and "Claude Code is left out, nothing of it was changed: %s is not" % path in out and "Set up Codex too?" in out
    assert (home / ".codex" / "hooks.json").exists() and path.read_bytes() == b"caf\xe9\n"


@pytest.mark.parametrize("text", ["{", "", '{"hooks": []}', "[]"])
def test_named_agents_are_set_up_completely_or_not_at_all(home, text):
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    (home / ".claude" / "settings.json").write_text(text)
    old = tree(home)
    out, rc = init(args=["--agents", "codex,claude", "--hooks"])
    p = subprocess.run([sys.executable, "-m", "loadcap.cli", "agents", "install", "--codex", "--claude", "--hooks"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
    assert rc == p.returncode == 1 and tree(home) == old
    for text in (out, p.stdout):
        assert "none of their files was changed: %s" % (home / ".claude" / "settings.json") in text
        assert "then run: loadcap agents install --codex --claude --hooks" in text


def test_a_file_that_is_not_utf8_does_not_stop_init(home):
    (home / ".codex").mkdir()
    (home / ".codex" / "AGENTS.md").write_bytes(b"caf\xe9\n")
    out, rc = init()
    assert "is not UTF-8 text" in out and rc == 0 and (home / ".codex" / "AGENTS.md").read_bytes() == b"caf\xe9\n"


def test_agents_named_on_the_command_line_need_no_question(home):
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    out, rc = init(args=["--agents", "codex"])
    assert QUESTION not in out and rc == 0
    assert (home / ".codex" / "AGENTS.md").exists() and agent_hooks.installed("codex") is None and not os.listdir(str(home / ".claude"))
