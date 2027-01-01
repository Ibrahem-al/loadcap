"""`loadcap overlaps`: what the agents' own logs say about commands that ran at the same time. The rows are cut from logs that
Claude Code 2.1.358 and 2.1.325 and Codex 0.180.0 wrote; those of Codex's scripts were made from its source."""
import json
import os
import time

import pytest

from loadcap import agent_hooks, cli, overlaps

T0 = float(int(time.time()) - 86400)


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(T0 + at)) + ".%03dZ" % (at % 1 * 1000)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "x"))
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    for folder in ("shop", "shop-login"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "package.json").write_text('{"scripts": {"build": "vite build", "hello": "echo hello"}}')
    return tmp_path


def save(home, agent, rows, name="1"):
    path = home / ("c/projects/p/%s.jsonl" % name if agent == "claude" else "x/sessions/2026/12/31/rollout-%s.jsonl" % name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def call(home, it, at, line="npm run build", folder="shop"):
    return {"type": "assistant", "timestamp": iso(at), "cwd": str(home / folder),
            "message": {"content": [{"type": "tool_use", "id": it, "name": "Bash", "input": {"command": line}}]}}


def began(it, at):
    return {"type": "call-started", "timestamp": iso(at), "toolUseId": it, "name": "Bash"}


def result(it, at, **more):
    return dict({"type": "user", "timestamp": iso(at), "message": {"content": [{"type": "tool_result", "tool_use_id": it, "content": "built"}]},
                 "toolUseResult": {"stdout": "built"}}, **more)


def notified(it, at):
    text = "<task-notification>\n<task-id>b1</task-id>\n<tool-use-id>%s</tool-use-id>\n<output-file>/x</output-file>\n<status>completed</status>\n</task-notification>" % it
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(at), "content": text}


def codex_call(it, at, line="npm run build", name="exec_command", **more):
    return {"type": "response_item", "timestamp": iso(at), "payload": {
        "type": "function_call", "name": name, "call_id": it, "arguments": json.dumps(dict({"cmd": line, "yield_time_ms": 30000}, **more))}}


def codex_output(it, at, wall, how="Process exited with code 0", kind="function_call_output"):
    return {"type": "response_item", "timestamp": iso(at), "payload": {
        "type": kind, "call_id": it, "output": "Chunk ID: 1\nWall time: %.4f seconds\n%s\nOutput:\nbuilt\n" % (wall, how)}}


def meta(home, folder="shop-login"):
    return {"type": "session_meta", "timestamp": iso(0), "payload": {"id": "1", "cwd": str(home / folder)}}


def spans():
    return [(round(r.start - T0), round(r.end - T0), r.label, r.folder, r.agent) for r in overlaps.read(T0 - 60).ran]


def memory(monkeypatch, gb):
    monkeypatch.setattr(overlaps.sysmon, "_memory", lambda: (int(gb * 1024 ** 3), 0))


def told(capsys, *options):
    with pytest.raises(SystemExit) as e:
        cli.main(["overlaps"] + list(options))
    assert not e.value.code
    return capsys.readouterr().out


# ------------------------------------------------------------------------------------------------- the logs
def test_three_calls_in_one_answer_ran_one_after_the_other(home):
    save(home, "claude", [call(home, "a", 0), call(home, "b", 0), call(home, "c", 0), began("a", 0), result("a", 20), began("b", 20), result("b", 40),
                          began("c", 40), result("c", 41, toolUseResult={"backgroundTaskId": "b1"}), notified("c", 70), notified("c", 75)])
    assert [s[:2] for s in spans()] == [(0, 20), (20, 40), (40, 70)]


def test_the_time_until_the_person_said_yes_does_not_count(home):
    save(home, "claude", [call(home, "a", 0), began("a", 300), result("a", 320)])
    assert spans() == [(300, 320, "npm run build", "shop", "claude")]


def test_an_older_log_without_the_start(home, capsys):
    save(home, "claude", [call(home, "a", 0), call(home, "b", 0), result("a", 20), result("b", 40)])
    save(home, "claude", [call(home, "c", 5, folder="shop-login"), result("c", 30)], "2")
    assert [s[:2] for s in spans()] == [(0, 20), (5, 30), (20, 40)]
    assert "For 3 the log doesn't say when the command itself began" in told(capsys)


@pytest.mark.parametrize("rows", [
    lambda h: [call(h, "a", 0), began("a", 0)],                                                         # (it still runs, or Claude Code was ended)
    lambda h: [call(h, "a", 0), result("a", 20, permissionDecision={"decision": "reject"})],
    lambda h: [call(h, "a", 0), began("a", 0), result("a", 9)],                                         # (short)
    lambda h: [call(h, "a", 0), began("a", 0), result("a", 7 * 3600)],                                  # (the computer slept)
    lambda h: [call(h, "a", 0, "git status"), began("a", 0), result("a", 20)],
    lambda h: [call(h, "a", 0, "npm run hello"), began("a", 0), result("a", 20)],
    lambda h: [call(h, "a", 0, "git commit -m 'npm run build'"), began("a", 0), result("a", 20)],
    lambda h: [dict(call(h, "a", 0), timestamp=None), {"type": "user", "message": "x", "timestamp": iso(0), "say": "<task-notification>"}]])
def test_what_does_not_count(home, rows):
    save(home, "claude", rows(home))
    assert spans() == [] and overlaps.read(T0 - 60).unread == 0


def test_a_command_behind_others_in_its_line(home):
    save(home, "claude", [call(home, "a", 0, "cd ../shop-login && CI=1 npm run build 2>&1 | tail -3"), began("a", 0), result("a", 20)])
    assert [s[2:4] for s in spans()] == [("npm run build", "shop-login")]


def background(it, at):
    """What a subagent's log has: no toolUseResult."""
    row = result(it, at)
    row["message"]["content"][0]["content"] = [{"type": "text", "text": "Command running in background with ID: b1. Output is being written to: /x"}]
    del row["toolUseResult"]
    return row


def test_a_command_in_the_background_of_a_subagent(home, capsys):
    ended = {"type": "attachment", "timestamp": iso(90), "attachment": {"type": "queued_command", "prompt": notified("a", 90)["content"]}}
    save(home, "claude", [call(home, "a", 0), background("a", 1), call(home, "b", 2), result("b", 30), ended], "s/subagents/agent-1")
    assert [s[:2] for s in spans()] == [(0, 90), (2, 30)]
    save(home, "claude", [call(home, "a", 0), background("a", 1)], "s/subagents/agent-1")
    assert spans() == [] and "For 1 more call that may have run a build or test the log doesn't say when that ended" in told(capsys)


@pytest.mark.parametrize("line", ["npm run build &", "nohup npm run build > log 2>&1 &\necho $!", "(npm run build; ls) & sleep 20"])
def test_a_build_that_was_left_running_is_no_all_clear(home, capsys, line):
    """The call has ended at once, and the build ran on."""
    for took in (1, 21):
        save(home, "claude", [call(home, "a", 0, line), began("a", 0), result("a", took)])
        out = told(capsys)
        assert spans() == [] and "For 1 more call that may have run a build" in out and "nothing to do" not in out
    save(home, "claude", [call(home, "a", 0, "ls & echo 'npm run build &'"), began("a", 0), result("a", 1)])
    assert "nothing to do" in told(capsys)


@pytest.mark.parametrize("said", ["The user doesn't want to proceed with this tool use. The tool use was rejected", "Permission to use Bash has been denied",
                                  "<tool_use_error>Cancelled: parallel tool call errored</tool_use_error>"])
def test_a_command_that_never_ran_in_an_older_log(home, capsys, said):
    """Nobody said when it began, and the question was open for a minute."""
    no = result("a", 60)
    no["message"]["content"][0].update(is_error=True, content=said)
    save(home, "claude", [call(home, "a", 0), no])
    assert spans() == [] and "nothing to do" in told(capsys)


def failed(it, at):
    row = result(it, at)
    row["message"]["content"][0].update(is_error=True, content="Exit code 1\nno")
    return row


def test_a_build_behind_a_step_that_failed(home, capsys):
    line = "npm ci && npm run build"
    save(home, "claude", [call(home, "a", 0, line), began("a", 0), result("a", 60)])
    assert [s[:3] for s in spans()] == [(0, 60, "npm run build")]
    save(home, "claude", [call(home, "a", 0, line), began("a", 0), failed("a", 60)])
    assert spans() == [] and "1 call of 10 s or more can't be judged" in told(capsys)
    save(home, "claude", [call(home, "a", 0, line + " | grep x"), began("a", 0), result("a", 60, toolUseResult={"returnCodeInterpretation": "No matches found"})])
    assert spans() == []
    # (here it was the build that failed: nothing else can take a minute)
    save(home, "claude", [call(home, "a", 0, "[ -f package.json ] && npm run build"), began("a", 0), failed("a", 60)])
    assert len(spans()) == 1
    for code, found in (0, 1), (1, 0):
        save(home, "codex", [meta(home), codex_call("a", 0, line), codex_output("a", 60, 60, "Process exited with code %d" % code)])
        assert sum(s[4] == "codex" for s in spans()) == found


def test_a_script_is_no_all_clear(home, capsys):
    save(home, "claude", [call(home, "a", 0, "./ci.sh"), began("a", 0), result("a", 60)])
    out = told(capsys)
    assert "1 more call ran a script" in out and "nothing to do" not in out


def test_a_small_computer(home, capsys, monkeypatch):
    memory(monkeypatch, 0.5)
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    two(home, "for i in 1; do npm run build; done")
    out = told(capsys)
    assert "This computer has 1 core and 0.5 GB,\n  of which loadcap keeps 0.2 GB free" in out
    assert "would have queued none of them" in out and "So with its hook alone, loadcap would have changed nothing here." in out


def test_a_log_that_two_versions_have_written(home):
    # (the older one doesn't say when a command began; and now and then the newer one doesn't either)
    save(home, "claude", [call(home, "a", 0), result("a", 20), call(home, "b", 100), began("b", 110), result("b", 130),
                          call(home, "c", 200), result("c", 230, permissionDecision={"decision": "accept"}), call(home, "d", 300), result("d", 330)])
    assert [s[:2] for s in spans()] == [(0, 20), (110, 130), (200, 230)]


def test_a_copy_of_a_session_counts_once(home):
    rows = [call(home, "a", 0), began("a", 0), result("a", 20)]
    save(home, "claude", rows), save(home, "claude", rows, "copy")
    assert len(spans()) == 1


def test_codex_says_how_long_it_took(home):
    # (asked for at 0, allowed at 100)
    save(home, "codex", [meta(home), codex_call("a", 0), codex_output("a", 120, 20)])
    assert spans() == [(100, 120, "npm run build", "shop-login", "codex")]


def test_codex_looks_again_until_it_has_ended(home):
    save(home, "codex", [meta(home), codex_call("a", 0), codex_output("a", 10, 10, "Process running with session ID 125"),
                         codex_call("w", 10, name="write_stdin", session_id=125), codex_output("w", 20, 10, "Process running with session ID 125"),
                         codex_call("v", 21, name="write_stdin", session_id=125), codex_output("v", 40, 19)])
    assert [s[:2] for s in spans()] == [(0, 40)]


def test_a_forked_session_of_codex_has_the_old_calls_again(home):
    save(home, "codex", [meta(home), codex_call("a", 0), codex_output("a", 20, 20)])
    save(home, "codex", [meta(home), codex_call("a", 500), codex_output("a", 500, 20)], "fork")
    assert [s[:2] for s in spans()] == [(0, 20)]


def test_a_script_of_codex(home):
    script = 'const [a, b] = await Promise.all([tools.exec_command({"cmd":"npm run build","workdir":%s}), tools.exec_command({cmd: `git log --format="{%%h}"`})]); text(a.output);'
    asked = {"type": "response_item", "timestamp": iso(0), "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "a",
                                                                      "input": script % json.dumps(str(home / "shop"))}}
    done = {"type": "response_item", "timestamp": iso(30), "payload": {"type": "custom_tool_call_output", "call_id": "a", "output": [
        {"type": "input_text", "text": "Script completed\nWall time 30.0 seconds\nOutput:\n"}, {"type": "input_text", "text": "built"}]}}
    save(home, "codex", [meta(home), asked, done])
    assert spans() == [(0, 30, "npm run build", "shop", "codex")]


def test_a_log_that_cannot_be_read_ends_nothing(home, capsys):
    save(home, "claude", [call(home, "a", 0), began("a", 0), result("a", 20)])
    path = save(home, "claude", [dict(call(home, "a", 0), message={"content": 7, "kind": "tool_use"})], "2")
    with open(path, "a") as f:
        f.write('{"type": "assistant", "tool_use": "tool_use", half a row')
    assert "1 more log could not be read" in told(capsys)


def test_a_script_of_codex_that_puts_its_command_together(home, capsys):
    asked = {"type": "response_item", "timestamp": iso(0), "payload": {
        "type": "custom_tool_call", "name": "exec", "call_id": "a", "input": "await tools.exec_command({cmd: which + ' build'})"}}
    save(home, "codex", [meta(home), asked, codex_output("a", 30, 30, kind="custom_tool_call_output")])
    assert overlaps.read(T0 - 60)[3:] == (1, 1, 0, 0, 0) and "nothing to do" not in told(capsys)


# ------------------------------------------------------------------------------------------------ the answer
def two(home, line="npm run build"):
    save(home, "claude", [call(home, "a", 0, line), began("a", 0), result("a", 60)])
    save(home, "codex", [meta(home), codex_call("b", 20, line), codex_output("b", 80, 60)])


def test_it_says_when_loadcap_is_of_no_use(home, capsys, monkeypatch):
    assert "No logs of Claude Code or Codex" in told(capsys)
    save(home, "claude", [call(home, "a", 0, "ls"), began("a", 0), result("a", 20)])
    assert "loadcap would have had nothing to do" in told(capsys)
    save(home, "claude", [call(home, "a", 0), began("a", 0), result("a", 20)])
    out = told(capsys)
    assert "you don't need loadcap" in out and "In short: no two heavy commands ran at the same time.\n" in out
    two(home)
    memory(monkeypatch, 16)
    out = told(capsys)
    assert "2 of them ran while another one did, for 40s in all; at most 2 at once" in out
    assert "In short: heavy commands ran at the same time, but there was room for them.\n" in out
    assert "npm run build in shop (Claude Code)" in out and "npm run build in shop-login (Codex)" in out
    assert "8 cores and 8 GB together. This computer has 8 cores and 16 GB,\n  of which loadcap keeps 2.4 GB free" in out and "hardly have changed anything" in out


@pytest.mark.parametrize("gb", [6, 8])         # (8: the two would just fit, but loadcap keeps 1.5 GB free, so one waits)
def test_more_than_there_is_room_for(home, capsys, monkeypatch, gb):
    memory(monkeypatch, gb)
    two(home)
    out = told(capsys)
    assert "For 40s, 2 calls together wanted more than that leaves" in out
    assert "In short: 2 heavy commands wanted more at the same time than this computer has free, for 40s.\n" in out


def one(home, line, more=(), name="1", at=0):
    save(home, "claude", [call(home, "a", at, line), began("a", at), result("a", at + 60)] + list(more), name)


@pytest.mark.parametrize("line", ["test -f x || npm run build", "./our-queue -- npm run build", "bash ci.sh npm run build", "npm run build 'not closed"])
def test_what_it_cannot_judge_is_no_all_clear(home, capsys, line):
    one(home, line)
    out = told(capsys)
    assert "1 call of 10 s or more can't be judged" in out and "That doesn't mean\nthat you don't need loadcap" in out
    assert "nothing to do" not in out and "nothing would have waited" not in out
    save(home, "claude", [call(home, "z", 500), began("z", 500), result("z", 560)], "2")
    out = told(capsys)
    assert "None ran at the same time as another. But not all could be judged" in out and "at the same time. Not all calls could be judged." in out


def test_the_tests_of_one_file_are_light(home, capsys):
    one(home, "pytest tests/test_a.py")
    out = told(capsys)
    assert "nothing to do" in out and "1 more call ran a build or test tool in a way that loadcap takes for light" in out


@pytest.mark.parametrize("line, how", [
    ("npm run build", "hook"), ("cd ../shop && npm run build 2>&1 | tail", "hook"), ("npm run build; for i in 1 2; do echo $i; done", ""),
    ("cat > a.js <<'E'\n1\nE\nnpm run build", ""), ("(npm run build)", ""), ("timeout 600 npm run build", ""), ("npm run build & wait", ""),
    ("loadcap run -- npm run build", "run"), ("for i in 1; do loadcap run -q --cpu 2 -- npm run build; done", "run")])
def test_what_the_hook_would_have_queued(home, monkeypatch, tmp_path, line, how):
    for name in ("npm", "npm.cmd"):
        (tmp_path / name).write_text("")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("LOADCAP_HOOK", "off")           # (the question is what it would do if it were on)
    one(home, line)
    if os.name != "nt" or how != "hook":                # (Git Bash's npm is another file: tests/unit/test_git_bash.py)
        assert [r.how for r in overlaps.read(T0 - 60).ran] == [how]


def test_a_permission_rule_keeps_the_hook_out(home):
    (home / "c").mkdir()
    (home / "c" / "settings.json").write_text('{"permissions": {"deny": ["Bash(npm run build)"]}}')
    one(home, "npm run build")
    assert [r.how for r in overlaps.read(T0 - 60).ran] == [""]


def test_it_promises_no_more_than_the_hook_does(home, capsys, monkeypatch):
    memory(monkeypatch, 6)
    monkeypatch.setattr(overlaps.Heavy, "_queues", lambda self, line, cwd, agent: [] if "for " in line else ["npm run build"])
    one(home, "for i in 1; do npm run build; done")
    one(home, "npm run build", name="2", at=20)
    out = told(capsys)
    assert "2 calls together wanted more than that leaves" in out and "would have queued 1 of them and left 1 alone" in out
    assert "loadcap would have changed nothing here" in out and "wait for their turn" not in out
    one(home, "npm run build", name="3", at=30)
    out = told(capsys)
    assert "would have queued 2 of them" in out and "Of those in the queue alone, some wanted too much together for 50s. There loadcap lets some wait" in out


def test_no_word_of_a_command_is_shown(home, capsys):
    two(home, "TOKEN=hunter2 npm run build -- --key hunter2")
    out = told(capsys)
    assert "2 of them" in out and "hunter2" not in out


def test_it_starts_writes_and_asks_nothing(home, capsys, monkeypatch):
    two(home)
    before = {str(p): p.stat().st_mtime_ns for p in home.rglob("*")}
    monkeypatch.setattr(cli, "api", lambda *a, **k: pytest.fail("it asked the coordinator"))
    told(capsys, "--days", "2")
    assert {str(p): p.stat().st_mtime_ns for p in home.rglob("*")} == before


def test_it_says_that_the_queue_is_in_the_logs_too(home, capsys, monkeypatch):
    two(home)
    monkeypatch.setattr(agent_hooks, "installed", lambda name: name == "codex")
    assert "loadcap's hook is set up for Codex" in told(capsys)
