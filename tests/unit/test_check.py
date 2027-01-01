"""The queue and the agents in `loadcap doctor` and `loadcap init`: it must not say "ok" about something that does not work, and must not get in the way of real jobs."""
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.request

import pytest

from loadcap import agent_hooks, agents, check, cli, service, system

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from instance import Instance  # noqa: E402
from real_runs import ask, until  # noqa: E402

quiet = {"say": lambda *_: None}


def install(name, rules=True):
    """loadcap's rules and its hook, for one agent."""
    if rules:
        agents.install([name], **quiet)
    agent_hooks.install(name, **quiet)


@pytest.fixture(autouse=True)
def _env(home, monkeypatch):
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "COPILOT_HOME", "LOADCAP_HOOK", "CLAUDECODE") + check.NOT_OURS:
        monkeypatch.delenv(k, raising=False)
    if sys.pycache_prefix:              # (Apple's Python keeps it below the home folder: a new one is empty)
        monkeypatch.setenv("PYTHONPYCACHEPREFIX", sys.pycache_prefix)


@pytest.fixture
def hook_works(monkeypatch):
    monkeypatch.setattr(check, "try_hook", lambda *_a: ("loadcap run -- x", ""))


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
    (home / ".claude").mkdir()
    (home / ".gemini").mkdir()
    assert check.agent("codex") == (check.NOTE, "does not know about loadcap yet: loadcap agents install --codex --hooks")
    assert check.agent("claude")[1].endswith("loadcap agents install --claude --hooks")
    assert check.agent("gemini")[1].endswith("loadcap agents install --gemini")


def test_codex_is_not_ready_until_its_hook_is_trusted(home, hook_works):
    install("codex")
    level, words = check.agent("codex")
    assert level == check.TODO and 'Codex skips it until you trust it: start codex, choose "Review hooks", open PreToolUse and press t on the hook whose command names loadcap ' in words and "app: Settings > Hooks" in words
    trust(home, state(home) + 'trusted_hash = "%s"' % codex_hash())
    assert check.agent("codex") == (check.OK, "ready: its instructions have loadcap's rules, and the hook that queues heavy commands works and is trusted")
    trust(home, state(home) + 'trusted_hash = "sha256:00"')
    level, words = check.agent("codex")         # (the hook changed, or Codex works the hash out differently: nobody can tell)
    assert level == check.TODO and "can't confirm that Codex trusts it" in words and "/hooks in Codex (in the desktop app: Settings > Hooks)" in words
    assert "Codex skips it" not in words


def test_rules_without_the_hook(home):
    agents.install(["claude", "gemini"], **quiet)
    level, words = check.agent("claude")
    assert level == check.OK and "is not installed (loadcap agents install --claude --hooks)" in words
    assert check.agent("gemini") == (check.OK, "its instructions have loadcap's rules")


@pytest.mark.parametrize("skill", [False, True])
def test_updating_claude_rules_keeps_the_choice_of_skill(home, skill):
    agents.install(["claude"], skill=skill, **quiet)
    rules = home / ".claude" / "CLAUDE.md"
    rules.write_text(rules.read_text(encoding="utf-8").replace("loadcap run", "old text", 1), encoding="utf-8")
    level, words = check.agent("claude")
    assert level == check.TODO
    assert words.endswith("loadcap agents install --claude" + ("" if skill else " --no-skill"))


def test_a_hook_that_another_program_moved_to_config_toml_is_not_called_missing(home):
    agent_hooks.install("codex", **quiet)
    old = home / ".codex" / "hooks.json"
    h = json.loads(old.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]      # (as Emdash 1.2.30 does it)
    trust(home, '[[hooks.PreToolUse]]\nmatcher = "Bash"\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = %s\ntimeout = 10\n' % json.dumps(h["command"]))
    old.unlink()
    for _ in range(2):          # without the rules, then with them
        level, words = check.agent("codex")
        assert level == check.NOTE and "has moved the hook to %s" % (home / ".codex" / "config.toml") in words and "/hooks in Codex" in words
        agents.install(["codex"], **quiet)
    said = []
    assert agent_hooks.uninstall("codex", say=said.append) == "absent"
    assert len(said) == 1 and "config.toml: delete its [[hooks.PreToolUse]] part" in said[0]


def test_rules_that_keep_commands_out_of_the_queue_are_named_with_what_to_write_instead(home, hook_works, monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "package.json").write_text('{"scripts": {"e2e": "playwright test", "fmt": "prettier ."}}')
    monkeypatch.chdir(proj)
    exe = home / ".local" / "bin" / "loadcap"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(exe.parent))
    p = home / ".claude" / "settings.json"

    def notes(name="Claude Code", **rules):
        doc = json.loads(p.read_text()) if p.exists() else {}
        p.write_text(json.dumps(dict(doc, permissions=rules)))
        return [check.line(*ln) for ln in check.agent_lines() if ln[1] == name and "keeps" in ln[2]]
    p.parent.mkdir()
    assert notes(allow=["Bash(npm run build:*)"]) == []             # no hook: nothing is queued anyway
    agent_hooks.install("claude", **quiet)
    n, = notes(allow=["Bash(npm run build:*)", "Bash(git push:*)", "Bash(npm run fmt)", "Bash(pytest tests/a.py)", "Bash", "Read(x)",
                      "Bash(/x/loadcap run -- cargo build *)"], deny=["Bash(cargo:*)"])
    assert n.startswith("note   Claude Code  your rule Bash(npm run build:*) (~/.claude/settings.json) keeps that command out of the queue.")
    assert n.endswith("replace the rule with Bash({0} run -- npm run build *), and with Bash({0} run -q -- npm run build *) where the line has a pipe "
                      "or a `>`".format(exe))
    notes(allow=["Bash(*loadcap run * -- cargo build *)"], deny=["Bash(*loadcap run * -- cargo doc *)"])
    n, = [ln[2] for ln in check.agent_lines() if "allows every command" in ln[2]]
    assert "Bash(*loadcap run * -- cargo build *)" in n and n.endswith("the exact line, such as Bash(%s run -- cargo build *)" % exe)
    for rule, wide in (("loadcap run *", 1), ("loadcap run:*", 1), ("loadcap:*", 1), ("loadcap run -- *", 1), ("*/loadcap run -- cargo *", 1), ("loadcap run -q *", 1), ("loadcap run --cpu 4 *", 1),
                       ("loadcap run --cpu 4 -- *", 1), ("loadcap *", 1), ("%s run:*" % exe, 1), ("loadcap run -- 7z *", 0), ("loadcap run", 0), ("npm -w loadcap *", 0),
                       ("loadcap run -- cargo test * -- --nocapture", 0), ("loadcap run cargo build *", 0), ("loadcap status *", 0), ("ls loadcap *", 0)):
        notes(allow=["Bash(%s)" % rule])
        assert len([ln for ln in check.agent_lines() if "allows every command" in ln[2]]) == wide, rule
    notes(deny=["Bash(loadcap run *)"])
    assert not [ln for ln in check.agent_lines() if "allows every command" in ln[2]]
    # an exact rule for the new line would not ask for `loadcap run --ram 8 -- npm run e2e`, or while loadcap is off
    assert notes(ask=["Bash(npm run e2e)"])[0].endswith("Leave it if you want to be asked. Else remove the rule to queue it")
    n, = notes(allow=["Bash(npm run e2e)"])                         # a script of this project; an exact rule stays exact
    assert n.endswith("with Bash({0} run -- npm run e2e), and with Bash({0} run -q -- npm run e2e) where the line has a pipe or a `>`".format(exe))
    for broad in ("Bash(npm:*)", "Bash(make *)", "Bash(npm test:*)", "Bash(cargo build --release)", "Bash(*docker*)", "Bash(dock*)"):
        assert len(notes(allow=[broad])) == 1, broad
    assert notes(allow=["Bash(*docker*)"])[0].endswith("To queue it, remove the rule")
    # the hook leaves `python3 -m pytest` alone because of such a rule, and says that this command names it
    for front, heavy in (("npx", "npx vitest run"), ("python3", "python3 -m pytest"), ("python3 -m", "python3 -m pytest"), ("uv run", "uv run pytest"),
                         ("poetry run", "poetry run pytest"), ("bundle", "bundle exec rspec")):
        n, = notes(allow=["Bash(%s:*)" % front])
        assert "keeps heavy commands out of the queue too, such as `%s`. To queue them, replace the rule with one for each command that you use, this one with Bash(" % heavy in n, front
        assert n.endswith("Bash({0} run -- {1} *), and with Bash({0} run -q -- {1} *) where the line has a pipe or a `>`".format(exe, heavy))
    assert notes(allow=["Bash(bash:*)"])[0].endswith("To queue them, remove the rule")
    assert notes(ask=["Bash(npx *)"])[0].endswith("Else remove the rule to queue them")
    assert "Bash(%s run -- npx playwright *)" % exe in notes(allow=["Bash(npx playwright:*)"])[0]
    assert "Bash(%s run -- ./gradlew *)" % exe in notes(allow=["Bash(./gradlew:*)"])[0]
    assert "Bash(cargo test *)" in notes(allow=["Bash(npx:*)", "Bash(cargo test *)"])[0]         # (what names a heavy one comes first)
    assert notes(allow=["Bash(python3 scripts/x.py:*)", "Bash(npx prettier:*)", "Bash(uv sync:*)", "Bash(node:*)"], deny=["Bash(npx:*)"]) == []
    n, = notes(allow=["Bash(CI=1 npm test:*)"])
    assert "Bash(CI=1 npm test:*)" in n and n.endswith("To queue it, remove the rule")
    assert notes(allow=['Bash(xcodebuild -scheme "My App" test)'])[0].endswith('Bash(%s run -q -- xcodebuild -scheme "My App" test) where the line has a pipe or a `>`' % exe)
    for rule in ("Bash(cd web && cargo build)", "Bash(cd web && cargo build:*)", "Bash(cd web && cargo *)"):
        n, = notes(allow=[rule, "Bash(cd web && ls)"])
        assert "your rule %s (" % rule in n and n.endswith("To queue it, remove the rule")
    assert len(notes(allow=["Bash(cargo %s:*)" % s for s in ("build", "test", "check", "doc", "bench")])) == 3
    assert (check.NOTE, "Claude Code", "2 more rules like that") in check.agent_lines()
    p.write_text(json.dumps(dict(json.loads(p.read_text()), sandbox={"enabled": True, "excludedCommands": ["docker *", "gh *"]})))
    assert notes() == ['note   Claude Code  "docker *" in sandbox.excludedCommands (~/.claude/settings.json) keeps that command out of the '
                       "queue. Leave it if the command doesn't work inside the sandbox. Else remove the entry to queue it"]
    p.write_text(p.read_text().replace("docker *", "uv run *"))
    assert len(notes()) == 1 and '"uv run *" in sandbox.excludedCommands' in notes()[0]
    p.write_text(json.dumps(dict(json.loads(p.read_text()), sandbox={})))
    (proj / ".git").mkdir()                                         # what the project lists, and the hook queues therefore
    (proj / ".loadcap.json").write_text('{"commands": {"./scripts/check.sh": {"cpu": 8}, "git push": "heavy"}}')
    assert "your rule Bash(./scripts/check.sh:*)" in notes(allow=["Bash(./scripts/check.sh:*)", "Bash(git push:*)"])[0]
    assert len(notes(allow=["Bash(./scripts/check.sh)", "Bash(git push)"])) == 1
    (home / ".codex" / "rules").mkdir(parents=True)
    rules = home / ".codex" / "rules" / "default.rules"
    rules.write_text('prefix_rule(pattern=["cargo", ["build", "test"]], decision="allow")\n')
    agent_hooks.install("codex", **quiet)
    n, = notes("Codex")
    assert 'your rule ["cargo", ["build", "test"]] (~/.codex/rules/default.rules)' in n
    assert n.endswith('replace its pattern with ["{0}", "run", "--", "cargo", ["build", "test"]], and with ["{0}", "run", "-q", "--", "cargo", '
                      '["build", "test"]] where the line has a pipe'.format(exe))
    rules.write_text('prefix_rule(pattern=[["npm", "pnpm"], "test"], decision="allow")\n')
    assert 'with ["%s", "run", "--", ["npm", "pnpm"], "test"], and' % exe in notes("Codex")[0]
    rules.write_text('prefix_rule(pattern=["uv", "run"], decision="allow")\n')
    assert 'this one with ["%s", "run", "--", "uv", "run", "pytest"], and' % exe in notes("Codex")[0]
    for pattern, wide in (('["loadcap", "run"]', 1), ('["%s", "run"]' % exe, 1), ('["loadcap"]', 1), ('["loadcap", ["run", "status"]]', 1),
                          ('["loadcap", "run", "--cpu", "4", "--"]', 1), ('["loadcap", "status"]', 0), ('["loadcap", "run", "--", "make"]', 0)):
        rules.write_text('prefix_rule(pattern=%s, decision="allow")\n' % pattern)
        said = [ln[2] for ln in check.agent_lines() if "allows every command" in ln[2]]
        assert len(said) == wide and all(pattern in s and s.endswith('["%s", "run", "--", "cargo", "build"]' % exe) for s in said), pattern
    rules.write_text('def f(p):\n    prefix_rule(pattern=p, decision="forbidden")\n')
    n, = notes("Codex")
    assert "your rule prefix_rule(pattern=p, " in n and n.endswith("counts for all of them. To queue them, write each pattern as a list of words")


def test_a_rule_to_copy_keeps_its_whole_path(home):
    """`~` means nothing in a rule."""
    exe = home / "bin" / "loadcap"
    for name, text in (("codex", 'your rule ["loadcap"] (%s) allows ... such as ["%s", "run"]'), ("codex", '(%s) replace its pattern with ["%s", "run"]'),
                       ("claude", "(%s) such as Bash(%s run -- cargo build *)")):
        said = check.line(check.NOTE, name, text % (home / "a", exe))
        assert "(%s)" % os.path.join("~", "a") in said and str(exe) in said, said


def test_what_keeps_the_hook_from_working(home, hook_works, monkeypatch):
    install("claude")
    p = home / ".claude" / "settings.json"
    good = p.read_text()
    assert check.agent("claude") == (check.OK, "ready: its instructions have loadcap's rules, and the hook that queues heavy commands works" + (
        ", in PowerShell and in Git Bash" if check.system.WINDOWS else ""))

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
    monkeypatch.setattr(check, "try_hook", lambda *_a: ("", "reason"))
    assert todo("the hook does nothing: reason")
    rules = home / ".claude" / "CLAUDE.md"
    rules.write_text(rules.read_text(encoding="utf-8").replace("loadcap run", "old text", 1), encoding="utf-8")
    assert todo("another loadcap version or port")


def test_without_the_coordinator_the_hook_is_not_blamed(home, monkeypatch):
    monkeypatch.setattr(check, "try_hook", lambda *_a: pytest.fail("no hook does anything now"))
    install("codex")
    install("claude")
    level, words = check.agent("codex", up=False)
    assert level == check.TODO and words.startswith("the hook is installed, but Codex skips it")
    assert check.agent("claude", up=False) == (check.NOTE, "the hook is installed. It can only be tried while this version of loadcap runs")


@pytest.mark.parametrize("old", [False, True])
def test_doctor_does_not_suggest_installing_into_non_utf8_instructions(home, old):
    path = home / ".gemini" / "GEMINI.md"
    path.parent.mkdir()
    path.write_bytes(b"caf\xe9\n" + (agents.BEGIN.encode() if old else b""))
    assert agents.obstacle("gemini") == "%s is not UTF-8 text" % path
    level, words = check.agent("gemini")
    assert level == (check.TODO if old else check.NOTE)
    assert str(path) in words and "UTF-8" in words and "agents install" not in words


def test_current_rules_with_non_utf8_text_do_not_suggest_an_impossible_install(home):
    path = home / ".codex" / "AGENTS.md"
    path.parent.mkdir()
    path.write_bytes(b"caf\xe9\n" + agents.block().encode())
    level, words = check.agent("codex")
    assert level == check.OK and "UTF-8" in words and "agents install" not in words


def test_a_file_that_is_not_utf_8_is_still_read(home):
    (home / ".gemini").mkdir()
    (home / ".gemini" / "GEMINI.md").write_bytes(b"caf\xe9\n" + agents.block().encode())
    assert check.agent("gemini")[0] == check.OK


def plugins(home, claude, codex, **settings):
    """What stands about plugins in the settings of both agents."""
    for d in (".claude", ".codex"):
        (home / d).mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(dict(settings, enabledPlugins=claude)))
    trust(home, "".join('[plugins."%s"]\nenabled = %s\n' % (name, json.dumps(on)) for name, on in codex.items()))


@pytest.mark.parametrize("market", ["loadcap", "another-marketplace"])
def test_the_plugin_is_not_called_missing(home, market):
    plugins(home, {"x@loadcap": False, "loadcap@" + market: True}, {"loadcap@" + market: True})
    level, words = check.agent("codex")                 # (as with the hook of `loadcap agents install`)
    assert level == check.TODO and 'has the loadcap plugin, but Codex skips its hook until you trust it: start codex, choose "Review hooks", open PreToolUse and press t on' in words
    with open(str(home / ".codex" / "config.toml"), "a") as f:
        f.write('\n[hooks.state."loadcap@%s:hooks/codex.json:pre_tool_use:0:0"]\ntrusted_hash = "sha256:0"\n' % market)
    assert all(check.agent(n)[0] == check.NOTE and "has the loadcap plugin" in check.agent(n)[1] for n in ("claude", "codex"))


def test_gemini_clis_extension_is_not_called_missing(home):
    os.makedirs(agents.extension_dir())
    assert check.agent("gemini") == (check.NOTE, "has the loadcap extension; its hook is not tried here")


def test_a_plugin_that_is_switched_off_is_not_called_ready(home):
    plugins(home, {"loadcap@loadcap": False}, {"loadcap@loadcap": False}, disableAllHooks=True)
    assert all(check.agent(n)[0] == check.NOTE and "but it is switched off" in check.agent(n)[1] for n in ("claude", "codex"))
    plugins(home, {"loadcap@loadcap": True}, {}, disableAllHooks=True)
    assert "turns its hook off" in check.agent("claude")[1]


COPILOT = """// User settings belong in settings.json.
// This file is managed automatically.
{"installedPlugins": [{"name": "other", "marketplace": "x", "enabled": true}, {"name": "loadcap", "marketplace": "%s", "version": "0.6.2", "enabled": %s}]}
"""


@pytest.mark.parametrize("text, words", [
    (COPILOT % ("loadcap", "true"), "has the loadcap plugin; its hook is not tried here"),
    (COPILOT % ("awesome-copilot", "false"), "has the loadcap plugin, but it is switched off: copilot plugin enable loadcap@awesome-copilot"),
    ('{"installedPlugins": [{"name": "other"}]}', None), ("{}", None), ("[]", None), ('{"installedPlugins": 1}', None), ("", None), ("{", None)])
@pytest.mark.parametrize("variable", [False, True])
def test_the_plugin_of_copilot_is_seen(home, monkeypatch, tmp_path, text, words, variable):
    folder = tmp_path / "elsewhere" if variable else home / ".copilot"
    if variable:
        monkeypatch.setenv("COPILOT_HOME", str(folder))
    folder.mkdir()
    (folder / "config.json").write_text(text)
    said = [ln for ln in check.agent_lines() if ln[1] in ("Copilot CLI", "agents")]
    assert said == ([(check.NOTE, "Copilot CLI", words)] if words else said) and len(said) == 1 and (words or said[0][1] == "agents")


def test_of_two_copies_of_the_plugin_one_that_is_on_counts(home):
    both = {"loadcap@loadcap": False, "loadcap@other": True}
    plugins(home, both, both)
    with open(str(home / ".codex" / "config.toml"), "a") as f:
        f.write('\n[hooks.state."loadcap@other:hooks/codex.json:pre_tool_use:0:0"]\ntrusted_hash = "sha256:0"\n')
    assert all("its hook is not tried here" in check.agent(n)[1] for n in ("claude", "codex"))


@pytest.mark.parametrize("there, old", [
    (["0.9.0"], "0.9.0"), (["0.9.0", "0.10.0"], "0.10.0"), (["0.9.0", "0.11.0"], None), (["0.12.0"], None),
    (["local"], None), (["0a1b2c3d4e5f"], None), ([], None)])
def test_a_plugin_older_than_loadcap_is_named_with_the_lines_that_update_it(home, monkeypatch, there, old):
    monkeypatch.setattr(check, "__version__", "0.11.0")
    plugins(home, {"loadcap@loadcap": True}, {"loadcap@loadcap": True})
    for d in (".claude", ".codex"):
        for v in there:
            (home / d / "plugins" / "cache" / "loadcap" / "loadcap" / v).mkdir(parents=True)
    said = {name: words for _, name, words in check.agent_lines() if "older than loadcap" in words}
    assert set(said) == ({"Claude Code", "Codex"} if old else set())
    if old:
        assert all("plugin is %s, older than loadcap 0.11.0" % old in words for words in said.values())
        assert "claude plugin update loadcap@loadcap" in said["Claude Code"] and "codex plugin add loadcap@loadcap" in said["Codex"]
    now = {"loadcap@loadcap": False, "loadcap@other": True}         # (the old folder stays for a while)
    plugins(home, now, now)
    assert not any("older than loadcap" in words for _, _, words in check.agent_lines())


@pytest.mark.parametrize("matcher, covers", [
    ("Bash", True), (None, True), ("*", True), ("", True), ("Write|Bash", True), ("Ba.*", True), ("^Bash$", True),
    ("Write", False), ("BashOutput", False), ("Edit|Write", False), ("mcp__.*", False), ("(", False)])
def test_a_hook_that_is_not_called_for_shell_commands_is_not_ready(home, hook_works, matcher, covers):
    install("claude")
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
def use(i, monkeypatch):
    for k, v in (("LOADCAP_PORT", str(i.port)), ("LOADCAP_HOME", i.home)):
        monkeypatch.setenv(k, v)
    return i


@pytest.fixture(scope="module")
def shared():
    with Instance() as i:
        i.before = set()
        yield i


@pytest.fixture
def inst(shared, monkeypatch):
    """One coordinator for all these tests. Each finds it idle, and `jobs` has only its own."""
    until(lambda: all(j["ended_at"] for j in all_jobs(shared)) and not ask(shared, "GET", "/leases"), "the end of the jobs of the last test")
    shared.before = {j["id"] for j in all_jobs(shared)}
    return use(shared, monkeypatch)


@pytest.fixture
def first_job_ends(tmp_path, monkeypatch):
    """The first test job lasts until this is called, and not 2 s: a slow computer has not even started the second one by then."""
    mark = tmp_path / "the first job may end"
    code = "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.05)"
    monkeypatch.setattr(system, "TEST_JOBS", ((sys.executable, "-c", code, str(mark)), system.TEST_JOBS[1]))
    return mark.touch


SLEEP = [sys.executable, "-c", "import time; time.sleep(120)"]


def replace(monkeypatch, label, start):
    """start(cores, label, *command, **more) instead of check._run, for the test job of this name. -> the real check._run"""
    real = check._run
    monkeypatch.setattr(check, "_run", lambda cores, name, *cmd, **kw: (start if name == label else real)(cores, name, *cmd, **kw))
    return real


def python(code):
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True), ""


def all_jobs(inst):
    with urllib.request.urlopen(inst.url + "/state", timeout=10) as r:
        return json.load(r)["jobs"]


def jobs(inst):
    return [j for j in all_jobs(inst) if j["id"] not in inst.before]


def test_two_jobs_take_turns_and_real_jobs_come_first(inst, monkeypatch, first_job_ends):
    said = []

    def say(words):
        said.append(words)
        if "queued" in words:
            first_job_ends()
    assert check.queue(say)[0] == check.OK
    # (queued "for 2 s" already, when another test of this file has run it just before: it takes its place back)
    assert any("queued" in x and ", number 1 in the queue" in x and "held by 'test job 1'" in x for x in said)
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
    said = []
    real = replace(monkeypatch, "test job 1", lambda cores, label, *cmd, **kw: real(cores, label, *SLEEP, **kw))
    monkeypatch.setattr(check, "SECOND_WAIT_S", 1.5)
    # on a busy computer it can miss a question, and it has not stopped because of that
    health, answers = check.service.healthy, [False]
    monkeypatch.setattr(check.service, "healthy", lambda *a, **kw: answers.pop() if answers else health(*a, **kw))
    level, words = check.queue(said.append)
    assert not answers and level == check.NOTE and "could not start within 1.5 s" in words and "waiting for CPU cores" in words, (words, said)
    assert "--max-wait 1.5" in said[2] and not any("run the same command again" in x or "NOT started" in x for x in said)
    end = time.time() + 30          # (at once, but on Windows a `loadcap run` that is ended can't say so: loadcap has to notice)
    while not all(j["ended_at"] for j in jobs(inst)):
        assert time.time() < end, jobs(inst)
        time.sleep(0.2)


@pytest.mark.parametrize("leases,level,words", [
    ([{"cpu_cores": 4, "ram_gb": 0.1, "status": "queued", "backend": "mac", "reason": "RAM is short"}], check.NOTE,
     "nothing can start at this moment, a build would wait too: RAM is short"),
    ([{"cpu_cores": 4, "ram_gb": 0.1, "status": "queued", "backend": "mac", "reason": "swap/RAM guard is active: only 0.4 GB free"}], check.NOTE,
     "too: the memory guard is active: only 0.4 GB free. Free some memory, then run `loadcap doctor` again"),
    # (true of the test job of 0.1 GB, not of a build)
    ([{"cpu_cores": 4, "ram_gb": 0.1, "status": "queued", "backend": "mac",
       "reason": "would leave 1.1 GB free, under the 1.5 GB headroom; it starts alone if that stays so for 30 s"}], check.NOTE,
     "would leave 1.1 GB free, under the 1.5 GB headroom. Free some memory, then run `loadcap doctor` again"),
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
    monkeypatch.setattr(check, "ASK_WAIT_S", 30.0 if leases else 0.4)
    monkeypatch.setattr(check, "GRANT_WAIT_S", 0.3)
    began = time.monotonic()
    result = check.queue(lambda *_: None)
    assert result[0] == level and words in result[1]
    assert time.monotonic() - began < 20, "the test job stood in line all the time, in front of real ones"
    assert len(started) == 1 and started[0].returncode is not None


@pytest.mark.parametrize("before", ["test job 1", "test job 2"])
def test_a_coordinator_that_stops_during_the_test_is_not_replaced(monkeypatch, before):
    with Instance() as inst:
        stops_during_the_test(use(inst, monkeypatch), monkeypatch, before)


def stops_during_the_test(inst, monkeypatch, before):
    real, said, started = check._run, [], []

    def run(cores, label, *cmd, **kw):
        if label == before:
            inst.stop()
        started.append(real(cores, label, *cmd, **kw))
        if before == "test job 1":
            started[-1][0].wait(60)     # (this process is slow: a coordinator started meanwhile would answer it)
        return started[-1]
    monkeypatch.setattr(check, "_run", run)
    monkeypatch.setattr(check, "SECOND_WAIT_S", 3.0)
    assert check.queue_line(said.append) == (check.TODO, check.GONE)
    assert not service.healthy() and all(p.poll() is not None for p, _ in started)
    assert not any("the second job runs" in x for x in said[3:])


def test_a_test_job_that_never_ends_does_not_hold_doctor_up(inst, monkeypatch):
    stuck = []

    def start(*_, **kw):
        stuck.append(python("import time; print('x', flush=True); time.sleep(60)")[0])
        monkeypatch.setattr(check, "SECOND_WAIT_S", 0.2)        # (only now: the first job may take its time)
        monkeypatch.setattr(check, "ASK_WAIT_S", 0.2)
        return stuck[0], ""
    replace(monkeypatch, "test job 2", start)
    assert check.queue_line(lambda *_: None) == (check.TODO, "a test job did not end")
    assert stuck[0].returncode is not None


@pytest.mark.parametrize("code, words", [(3, "ended with exit codes 0 and 3"), (0, "did not wait")])
def test_exit_codes_of_both_jobs_are_known(inst, monkeypatch, first_job_ends, code, words):
    def start(*_, **kw):
        first_job_ends()
        return python("print(%r); raise SystemExit(%d)" % ("queued" if code else "", code))
    replace(monkeypatch, "test job 2", start)
    level, said = check.queue_line(lambda *_: None)
    assert level == check.TODO and words in said


def test_an_app_that_does_not_say_who_answers_is_named(home, hook_works, monkeypatch):
    install("claude")
    for k, v in (("CLAUDE_CODE_SESSION_ATTENDED", "0"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-ts")):
        monkeypatch.setenv(k, v)
    check.project_file.hook_part("pre_tool_use")            # (loads started_by)
    started_by = sys.modules["started_by"]
    monkeypatch.setattr(started_by, "processes", lambda: [["zsh", "-c", "loadcap doctor"], ["claude", "--permission-prompt-tool", "stdio"], ["node", "hapi"]])
    started_by._known.clear()
    assert check.agent("claude")[0] == check.OK             # (a terminal)
    monkeypatch.setenv("CLAUDECODE", "1")
    level, words = check.agent("claude")
    assert level == check.TODO and "set LOADCAP_HOOK=on in the environment that the app gives Claude Code" in words
    monkeypatch.setenv("LOADCAP_HOOK", "on")
    assert check.agent("claude")[0] == check.OK


def test_the_hook_is_really_started(inst, home, monkeypatch):
    monkeypatch.setenv("PATH", "%s:/usr/bin:/bin" % (home / ".local" / "bin"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")     # (run by an agent that nobody watches)
    install("claude")
    exe = home / ".local" / "bin" / "loadcap"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho loadcap\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    command = agent_hooks.installed("claude")["handler"]["command"]
    new, why = check.try_hook("codex", {"command": command})
    assert " run " in new and new.endswith("-- " + check.SAMPLE) and why == ""
    exe.write_text("#!/bin/sh\nexit 1\n")
    assert "which does not start" in check.try_hook("codex", {"command": command})[1]
    assert "it left a heavy command" in check.try_hook("codex", {"command": "exit 0"})[1]
    assert "it failed" in check.try_hook("codex", {"command": "echo nonsense"})[1]


def test_the_whole_command(inst, home, monkeypatch, capsys):
    def doctor(*options):
        rc = cli.cmd_doctor(cli.build_parser().parse_args(["doctor"] + list(options)))
        return rc, capsys.readouterr().out
    (home / ".codex").mkdir()
    rc, out = doctor()
    assert rc == 0 and "\nEverything that is set up works. Of the agents, only " in out and len(out.splitlines()) <= 15
    assert out.startswith("ok     coordinator  ") and "ok     queue        works" in out
    assert re.search(r"The first asks for all \d+ cores, so the second has to wait", out)
    assert "note   Codex        does not know about loadcap yet" in out
    n = len(jobs(inst))
    rc, out = doctor("--quick")
    assert rc == 0 and "queue   " not in out and len(jobs(inst)) == n == 2          # (no test jobs)
    install("codex")
    monkeypatch.setattr(check, "queue", lambda say: (check.OK, "works"))
    monkeypatch.setattr(check, "try_hook", lambda *_a: ("x", ""))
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


def test_an_override_file_that_hides_the_rules_from_codex_is_named(home):
    agents.install(["codex"], **quiet)
    assert check.agent("codex")[0] == check.OK
    override = home / ".codex" / "AGENTS.override.md"
    for text, state in (("\n", check.OK), ("my notes\n", check.TODO), ("my notes\n" + agents.block(), check.OK)):
        override.write_text(text)
        out = []
        agents.install(["codex"], say=out.append)
        assert check.agent("codex")[0] == state and any(str(override) in line for line in out) == (state == check.TODO), out
    assert override.read_text() == "my notes\n" + agents.block()
