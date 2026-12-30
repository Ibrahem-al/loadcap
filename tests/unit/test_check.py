"""The queue and the agents in `loadcap doctor` and `loadcap init`: it must not say "ok" about something that does not work, and must not get in the way of real jobs."""
import json
import os
import stat
import subprocess
import sys
import time
import urllib.request

import pytest

from loadcap import agent_hooks, agents, check, cli, service, system

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from instance import Instance  # noqa: E402

quiet = {"say": lambda *_: None}


@pytest.fixture(autouse=True)
def _env(home, monkeypatch):
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "LOADCAP_HOOK") + check.NOT_OURS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def hook_works(monkeypatch):
    monkeypatch.setattr(check, "try_hook", lambda command: ("loadcap run -- x", ""))


def state(home):
    return STATE.replace("/home/me", str(home))


def trust(home, text):
    (home / ".codex" / "config.toml").write_text(text)


def codex_hash():
    """What Codex would store for the installed hook."""
    return check.hook_hash(agent_hooks.installed("codex"))


# ------------------------------------------------------------------------------------------- Codex's trust
REAL = {"path": "/home/me/.codex/hooks.json", "group": 0, "index": 0, "matcher": "Bash", "handler": {
    "type": "command", "timeout": 10, "command": "test -f /opt/x/pre_tool_use.py && /usr/bin/python3 /opt/x/pre_tool_use.py codex "
                                                 "2>/dev/null || exit 0 # loadcap:hook:3"}}
REAL_HASH = "sha256:01773c1d732a387d57ad0538b02eaf1c04af35a0b25a1ecbdbc533458e831e65"        # (what Codex CLI 0.180.0 says about this hook: hooks/list)
STATE = '[hooks.state]\n\n[hooks.state."/home/me/.codex/hooks.json:pre_tool_use:0:0"]\n'


@pytest.mark.parametrize("config,what", [
    ("", "untrusted"),
    (STATE + 'trusted_hash = "%s"\n' % REAL_HASH, "trusted"),
    (STATE + 'trusted_hash = "sha256:00"\n', "unsure"),
    (STATE + 'enabled = false\ntrusted_hash = "%s"\n' % REAL_HASH, "off"),
    ('[hooks.state."/x/hooks.json:pre_tool_use:1:0"]\ntrusted_hash = "sha256:00"\n', "untrusted"),       # (another hook)
    # another project's hooks.json, with the same place in it: switched off there, or our hash there
    ('[hooks.state."/old/project/hooks.json:pre_tool_use:0:0"]\nenabled = false\n', "untrusted"),
    (STATE + 'trusted_hash = "%s"\n[hooks.state."/old/hooks.json:pre_tool_use:0:0"]\nenabled = false\n' % REAL_HASH, "trusted"),
    ('[hooks.state."/old/hooks.json:pre_tool_use:0:0"]\ntrusted_hash = "%s"\n' % REAL_HASH, "unsure"),
    ('[features]\nhooks = false # no\n' + STATE + 'trusted_hash = "%s"\n' % REAL_HASH, "off"),
    ('model = "x"\nfeatures.hooks = false\n', "off"),
    ('[features]\nother = false\n[tui]\nhooks = false\n', "untrusted"),
])
def test_codex_trust(config, what):
    assert check.codex_trust(REAL, config) == what


def test_a_hook_beside_ours_and_a_new_setting_do_not_confuse_it(home):
    p = home / ".codex" / "hooks.json"
    p.parent.mkdir()
    p.write_text('{"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "mine"}]}]}}')
    agent_hooks.install("codex", **quiet)
    hook = agent_hooks.installed("codex")
    assert (hook["group"], hook["index"], hook["matcher"]) == (1, 0, "Bash") and agent_hooks.MARKER in hook["handler"]["command"]
    assert agent_hooks.installed("claude") is None


# ------------------------------------------------------------------------------------------- one agent
def test_an_agent_that_is_not_there_or_not_set_up(home):
    assert [check.agent(n) for n in agents.TARGETS] == [None] * 3
    (home / ".codex").mkdir()
    (home / ".gemini").mkdir()
    assert check.agent("codex") == (check.NOTE, "does not know about loadcap yet: loadcap agents install --codex%s" % ("" if system.refuse("hooks") else " --hooks"))
    assert check.agent("gemini")[1].endswith("loadcap agents install --gemini")


def test_codex_is_not_ready_until_its_hook_is_trusted(home, hook_works):
    agents.install(["codex"], **quiet)
    agent_hooks.install("codex", **quiet)
    level, words = check.agent("codex")
    assert level == check.TODO and "Codex skips it until you trust it: start codex" in words
    trust(home, state(home) + 'trusted_hash = "%s"' % codex_hash())
    assert check.agent("codex") == (check.OK, "ready: its instructions have loadcap's rules, and the hook that queues heavy commands works and is trusted")
    trust(home, state(home) + 'trusted_hash = "sha256:00"')
    level, words = check.agent("codex")         # (the hook changed, or Codex works the hash out differently: nobody can tell)
    assert level == check.TODO and "can't confirm that Codex trusts it" in words and "/hooks in Codex" in words
    assert "Codex skips it" not in words


def test_rules_without_the_hook(home):
    agents.install(["claude", "gemini"], **quiet)
    level, words = check.agent("claude")
    assert level == check.OK and "is not installed (loadcap agents install --claude --hooks)" in words
    assert check.agent("gemini") == (check.OK, "its instructions have loadcap's rules")


def test_what_keeps_the_hook_from_working(home, hook_works, monkeypatch):
    agents.install(["claude"], **quiet)
    agent_hooks.install("claude", **quiet)
    p = home / ".claude" / "settings.json"
    good = p.read_text()
    assert check.agent("claude") == (check.OK, "ready: its instructions have loadcap's rules, and the hook that queues heavy commands works")

    def todo(words):
        level, said = check.agent("claude")
        return level == check.TODO and words in said
    p.write_text(json.dumps(dict(json.loads(good), disableAllHooks=True)))
    assert todo('"disableAllHooks"')
    p.write_text(good.replace("pre_tool_use.py", "gone/pre_tool_use.py"))
    assert todo("another loadcap version or installation: loadcap agents install --claude --hooks")
    p.write_text("{")
    assert todo("not valid JSON")
    p.write_text(good)
    monkeypatch.setenv("LOADCAP_HOOK", "off")
    assert todo("LOADCAP_HOOK=off")
    monkeypatch.delenv("LOADCAP_HOOK")
    monkeypatch.setattr(check, "try_hook", lambda command: ("", "reason"))
    assert todo("the hook does nothing: reason")
    rules = home / ".claude" / "CLAUDE.md"
    rules.write_text(rules.read_text().replace("This machine runs", "This computer runs"))
    assert todo("another loadcap version or port")


def test_without_the_coordinator_the_hook_is_not_blamed(home, monkeypatch):
    monkeypatch.setattr(check, "try_hook", lambda command: pytest.fail("no hook does anything now"))
    agents.install(["codex", "claude"], **quiet)
    for name in ("codex", "claude"):
        agent_hooks.install(name, **quiet)
    level, words = check.agent("codex", up=False)
    assert level == check.TODO and words.startswith("the hook is installed, but Codex skips it")
    assert check.agent("claude", up=False) == (check.NOTE, "the hook is installed. It can only be tried while loadcap runs")


def test_a_file_that_is_not_utf_8_is_still_read(home):
    (home / ".gemini").mkdir()
    (home / ".gemini" / "GEMINI.md").write_bytes(b"caf\xe9\n" + agents.block().encode())
    assert check.agent("gemini")[0] == check.OK


@pytest.mark.parametrize("market", ["loadcap", "another-marketplace"])
def test_the_plugin_is_not_called_missing(home, market):
    for d in (".claude", ".codex"):
        (home / d).mkdir()
    (home / ".claude" / "settings.json").write_text('{"enabledPlugins": {"x@loadcap": false, "loadcap@%s": true}}' % market)
    trust(home, '[plugins."loadcap@%s"]\nenabled = true\n' % market)
    assert all(check.agent(n)[0] == check.NOTE and "has the loadcap plugin" in check.agent(n)[1] for n in ("claude", "codex"))


def test_gemini_clis_extension_is_not_called_missing(home):
    os.makedirs(agents.extension_dir())
    assert check.agent("gemini") == (check.NOTE, "has the loadcap extension; its hook is not tried here")


def test_a_plugin_that_is_switched_off_is_not_called_ready(home):
    (home / ".claude").mkdir()
    settings, plugin = home / ".claude" / "settings.json", {"loadcap@loadcap": False}
    settings.write_text(json.dumps({"enabledPlugins": plugin, "disableAllHooks": True}))
    level, words = check.agent("claude")
    assert level == check.NOTE and "but it is switched off" in words
    plugin["loadcap@loadcap"] = True
    settings.write_text(json.dumps({"enabledPlugins": plugin, "disableAllHooks": True}))
    assert "turns its hook off" in check.agent("claude")[1]
    (home / ".codex").mkdir()
    trust(home, '[plugins."loadcap@loadcap"]\nenabled = false\n')
    assert "but it is switched off" in check.agent("codex")[1]


def test_of_two_copies_of_the_plugin_one_that_is_on_counts(home):
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    (home / ".claude" / "settings.json").write_text('{"enabledPlugins": {"loadcap@loadcap": false, "loadcap@other": true}}')
    trust(home, '[plugins."loadcap@loadcap"]\nenabled = false\n[plugins."loadcap@other"]\nenabled = true\n')
    assert all("its hook is not tried here" in check.agent(n)[1] for n in ("claude", "codex"))


@pytest.mark.parametrize("matcher, covers", [
    ("Bash", True), (None, True), ("*", True), ("", True), ("Write|Bash", True), ("Ba.*", True), ("^Bash$", True),
    ("Write", False), ("BashOutput", False), ("Edit|Write", False), ("mcp__.*", False), ("(", False)])
def test_a_hook_that_is_not_called_for_shell_commands_is_not_ready(home, hook_works, matcher, covers):
    agents.install(["claude"], **quiet)
    agent_hooks.install("claude", **quiet)
    p = home / ".claude" / "settings.json"
    doc = json.loads(p.read_text())
    doc["hooks"]["PreToolUse"][0]["matcher"] = matcher
    if matcher is None:
        del doc["hooks"]["PreToolUse"][0]["matcher"]
    p.write_text(json.dumps(doc))
    before = p.read_text()
    level, words = check.agent("claude")
    assert level == (check.OK if covers else check.TODO) and ("not for shell commands" in words) != covers
    assert p.read_text() == before


def test_only_files_are_read(home):
    """A pipe without a writer would hold doctor up for ever. A link to a file is fine."""
    (home / ".gemini").mkdir()
    rules = home / ".gemini" / "GEMINI.md"
    os.mkfifo(str(rules))
    assert ["is not a file" in ln[2] for ln in check.agent_lines()] == [True]
    rules.unlink()
    (home / "dotfiles.md").write_text(agents.block())
    rules.symlink_to(home / "dotfiles.md")
    assert check.agent("gemini")[0] == check.OK
    (home / ".claude").mkdir()
    os.mkfifo(str(home / ".claude" / "settings.json"))
    assert any("is not a file" in ln[2] for ln in check.agent_lines())


# ------------------------------------------------------------------------------------------- with a coordinator
@pytest.fixture
def inst(monkeypatch):
    with Instance() as i:
        for k, v in (("LOADCAP_PORT", str(i.port)), ("LOADCAP_HOME", i.home)):
            monkeypatch.setenv(k, v)
        yield i


SLEEP = [sys.executable, "-c", "import time; time.sleep(120)"]


def jobs(inst):
    with urllib.request.urlopen(inst.url + "/state", timeout=10) as r:
        return json.load(r)["jobs"]


def test_two_jobs_take_turns_and_real_jobs_come_first(inst, monkeypatch):
    said = []
    assert check.queue(said.append)[0] == check.OK
    assert any("queued, number 1 in the queue" in x and "held by 'test job 1'" in x for x in said)
    assert said[-1].strip() == "the second job runs"
    assert sorted((j["label"], j["end_reason"]) for j in jobs(inst)) == [("test job 1", "done"), ("test job 2", "done")]

    hold = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "-q", "--cpu", "1", "--ram", "0", "--"] + SLEEP,
                            env=inst.env())
    try:
        while not any(j["pid"] and j["state"] == "running" for j in jobs(inst)):
            time.sleep(0.1)
        level, words = check.queue(said.append)
        assert level == check.NOTE and "1 running, 0 waiting" in words and len(jobs(inst)) == 3     # (none was started)
    finally:
        hold.terminate()
        hold.wait(20)
    monkeypatch.setattr(check, "__version__", "99.0")
    level, words = check.queue(said.append)
    assert level == check.TODO and "loadcap shutdown, then loadcap start" in words


def test_a_second_job_that_never_gets_its_turn(inst, monkeypatch):
    real, said = check._run, []

    def run(cores, label, *cmd, **kw):
        return real(cores, label, *(SLEEP if label == "test job 1" else cmd), **kw)
    monkeypatch.setattr(check, "_run", run)
    monkeypatch.setattr(check, "SECOND_WAIT_S", 3.0)
    level, words = check.queue(said.append)
    assert level == check.NOTE and "could not start within 3 s" in words and "waiting for CPU cores" in words
    assert "--max-wait 3" in said[2] and not any("run the same command again" in x or "NOT started" in x for x in said)
    end = time.time() + 30          # (at once, but on Windows a `loadcap run` that is ended can't say so: loadcap has to notice)
    while not all(j["ended_at"] for j in jobs(inst)):
        assert time.time() < end, jobs(inst)
        time.sleep(0.2)


@pytest.mark.parametrize("leases,level,words", [
    ([{"cpu_cores": 4, "ram_gb": 0.1, "status": "queued", "backend": "mac", "reason": "RAM is short"}], check.NOTE,
     "nothing can start at this moment, a build would wait too: RAM is short"),
    ([], check.TODO, "did not ask for its turn"),
])
def test_a_first_job_that_does_not_start(monkeypatch, leases, level, words):
    started, asked = [], []

    def run(*_):
        started.append(subprocess.Popen(SLEEP, stdout=subprocess.PIPE, text=True))
        return started[-1], ""

    def get(path):
        if path == "/state":
            return {"server": {"version": check.__version__}, "mac": {"cores": 8}, "settings": {"max_cpu_cores": 4}}
        asked.append(1)
        return leases if len(asked) > 3 else []        # (`loadcap run` takes its time to start)
    monkeypatch.setattr(check, "_run", run)
    monkeypatch.setattr(check, "_get", get)
    monkeypatch.setattr(check, "ASK_WAIT_S", 1.0)
    monkeypatch.setattr(check, "GRANT_WAIT_S", 0.3)
    result = check.queue(lambda *_: None)
    assert result[0] == level and words in result[1]
    assert len(started) == 1 and started[0].returncode is not None


@pytest.mark.parametrize("before", ["test job 1", "test job 2"])
def test_a_coordinator_that_stops_during_the_test_is_not_replaced(inst, monkeypatch, before):
    real, said, started = check._run, [], []

    def run(cores, label, *cmd, **kw):
        if label == before:
            inst.stop()
        started.append(real(cores, label, *cmd, **kw))
        if before == "test job 1":
            time.sleep(1.5)     # (this process is slow: a coordinator started meanwhile would answer it)
        return started[-1]
    monkeypatch.setattr(check, "_run", run)
    monkeypatch.setattr(check, "SECOND_WAIT_S", 3.0)
    assert check.queue_line(said.append) == (check.TODO, check.GONE)
    assert not service.healthy() and all(p.poll() is not None for p, _ in started)
    assert not any("the second job runs" in x for x in said[3:])


def test_a_test_job_that_never_ends_does_not_hold_doctor_up(inst, monkeypatch):
    real, stuck = check._run, []

    def run(cores, label, *cmd, **kw):
        if label == "test job 1":
            return real(cores, label, *cmd, **kw)
        stuck.append(subprocess.Popen([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(60)"],
                                      stdout=subprocess.PIPE, text=True))
        return stuck[0], ""
    monkeypatch.setattr(check, "_run", run)
    monkeypatch.setattr(check, "SECOND_WAIT_S", 2.0)
    monkeypatch.setattr(check, "ASK_WAIT_S", 2.0)
    assert check.queue_line(lambda *_: None) == (check.TODO, "a test job did not end")
    assert stuck[0].returncode is not None


@pytest.mark.parametrize("code, words", [(3, "ended with exit codes 0 and 3"), (0, "did not wait")])
def test_exit_codes_of_both_jobs_are_known(inst, monkeypatch, code, words):
    real = check._run

    def run(cores, label, *cmd, **kw):
        if label == "test job 1":
            return real(cores, label, *cmd, **kw)
        said = "queued" if code else ""
        return subprocess.Popen([sys.executable, "-c", "print(%r); raise SystemExit(%d)" % (said, code)], stdout=subprocess.PIPE, text=True), ""
    monkeypatch.setattr(check, "_run", run)
    level, said = check.queue_line(lambda *_: None)
    assert level == check.TODO and words in said


def test_the_hook_is_really_started(inst, home, monkeypatch):
    monkeypatch.setenv("PATH", "%s:/usr/bin:/bin" % (home / ".local" / "bin"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")     # (run by an agent that nobody watches)
    agents.install(["claude"], **quiet)
    agent_hooks.install("claude", **quiet)
    exe = home / ".local" / "bin" / "loadcap"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho loadcap\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    command = agent_hooks.installed("claude")["handler"]["command"]
    new, why = check.try_hook(command)
    assert " run " in new and new.endswith("-- " + check.SAMPLE) and why == ""
    exe.write_text("#!/bin/sh\nexit 1\n")
    assert "which does not start" in check.try_hook(command)[1]
    assert "it left a heavy command" in check.try_hook("exit 0")[1]
    assert "it failed" in check.try_hook("echo nonsense")[1]


def test_the_whole_command(inst, home, monkeypatch, capsys):
    def doctor(*options):
        rc = cli.cmd_doctor(cli.build_parser().parse_args(["doctor"] + list(options)))
        return rc, capsys.readouterr().out
    (home / ".codex").mkdir()
    rc, out = doctor()
    assert rc == 0 and out.endswith("Everything that is set up works.\n") and len(out.splitlines()) <= 15
    assert out.startswith("ok     coordinator  ") and "ok     queue        works" in out
    assert "note   Codex        does not know about loadcap yet" in out
    n = len(jobs(inst))
    rc, out = doctor("--quick")
    assert rc == 0 and "queue   " not in out and len(jobs(inst)) == n == 2          # (no test jobs)
    agents.install(["codex"], **quiet)
    agent_hooks.install("codex", **quiet)
    monkeypatch.setattr(check, "queue", lambda say: (check.OK, "works"))
    monkeypatch.setattr(check, "try_hook", lambda command: ("x", ""))
    rc, out = doctor()
    assert rc == 1 and "1 thing left to do" in out
    # the one step for a new user: `init` shows the proof, and what is left to do is no failure of init
    args = ["init", "--no-helpers", "--agents", "codex", "--hooks"]
    assert cli.cmd_init(cli.build_parser().parse_args(args)) == 0
    out = capsys.readouterr().out
    assert "ok     queue        works" in out and "TO DO  Codex        the hook works, but Codex skips it" in out
    assert "coordinator  " not in out.split("Does it work?")[1]                     # (the short part)


def test_gemini_extension_with_old_rules_gets_actionable_advice(home, monkeypatch):
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    os.makedirs(agents.extension_dir())
    (home / ".gemini" / "GEMINI.md").write_text(agents.block().replace("loadcap run", "old text", 1))
    assert "loadcap agents uninstall --gemini" in check.agent("gemini")[1]
