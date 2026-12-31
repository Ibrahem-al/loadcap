"""scripts/agent_watch.py: one issue about agents that broke a promise, and never a second one."""
import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "agent_watch.py"
if not SCRIPT.exists():
    pytest.skip("the sdist has no scripts/", allow_module_level=True)
spec = importlib.util.spec_from_file_location("agent_watch", SCRIPT)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def result(version="1.0", not_tried=None, **wrong):
    return {"version": version, "not_tried": not_tried, "wrong": wrong}


class GitHub:
    """`gh`, with issues in memory."""

    def __init__(self):
        self.issues, self.comments = [], []

    def __call__(self, *args):
        if args[0] == "api":
            return json.dumps([i for i in self.issues if i["open"]])
        assert args[0] == "issue"
        what = args[1]
        if what == "create":
            self.issues.append({"number": len(self.issues) + 1, "title": args[args.index("--title") + 1], "open": True, "body": Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")})
            return ""
        issue = self.issues[int(args[2]) - 1]
        if what == "edit":
            issue["body"] = Path(args[4]).read_text(encoding="utf-8")
        else:
            self.comments.append(Path(args[4]).read_text(encoding="utf-8") if what == "comment" else args[4])
            issue["open"] = issue["open"] and what != "close"
        return ""


@pytest.fixture
def week(monkeypatch, tmp_path):
    """week({(agent, system): result}) is one run of the workflow on main."""
    hub = GitHub()
    monkeypatch.setattr(watch, "gh", hub)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def run(found, *options):
        files = []
        for system in {s for _, s in found}:
            files.append(tmp_path / (system + ".json"))
            files[-1].write_text(json.dumps({"system": system, "agents": [dict(r, agent=a) for (a, s), r in found.items() if s == system]}), encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["agent_watch.py", "--run", "RUN", *options, *map(str, files)])
        watch.main()
    run.hub = hub
    return run


def test_the_life_of_an_issue(week):
    hub, good = week.hub, {("cursor", "Linux"): result(), ("pi", "macOS"): result()}
    week(good, "--go")
    assert not hub.issues
    bad = {**good, **{("cursor", "Linux"): result("2.0", light="syntax error")}}
    week(bad)
    assert not hub.issues                                       # (without --go it is only printed)
    week(bad, "--go")
    week(bad, "--go")
    assert len(hub.issues) == 1 and not hub.comments            # the same again: no second issue and no comment
    assert "| cursor | 2.0 | Linux | a light command runs at once |" in hub.issues[0]["body"] and "syntax error" in hub.issues[0]["body"]
    week({**bad, **{("pi", "macOS"): result("3", off="x")}}, "--go")
    assert len(hub.issues) == 1 and len(hub.comments) == 1 and "**pi** on macOS" in hub.comments[0] and "cursor" not in hub.comments[0]
    week(good, "--go")
    assert not hub.issues[0]["open"] and len(hub.comments) == 2
    week(bad, "--go")
    assert len(hub.issues) == 2


def test_what_was_not_tried_changes_nothing(week):
    hub = week.hub
    week({("cursor", "Linux"): result(light="x")}, "--go")
    before = watch.state(hub.issues[0]["body"])
    week({("cursor", "Linux"): result(None, not_tried="no network")}, "--go")
    week({("cursor", "macOS"): result()}, "--go")               # (nothing came from the other computer)
    assert hub.issues[0]["open"] and not hub.comments and watch.state(hub.issues[0]["body"]) == before
    week({("pi", "Linux"): result(None, not_tried="no network")})
    assert len(hub.issues) == 1


def test_a_strange_result_or_text_stays_harmless(tmp_path):
    file = tmp_path / "r.json"
    file.write_text(json.dumps({"system": "Linux", "agents": [dict(result("1 | @somebody", light="```\n@somebody", other="x"), agent="cursor"), dict(result(), agent="@somebody")]}))
    found = watch.read([str(file), str(tmp_path / "missing.json")])
    assert found == {("cursor", "Linux"): {"version": "unknown", "not_tried": None, "wrong": {"light": "```\n@somebody"}}}
    text = watch.body(watch.plan(found, {}, "today"), found, "RUN")
    assert text.count("```") == 2 and watch.state(text) == {"cursor Linux light": ["unknown", "today"]}
    for old in ("", None, "<!-- agent-watch {no} -->", '<!-- agent-watch {"a": 1, "b c d": [1, 2]} -->', '<!-- agent-watch {"x": [1, 2]} -->'):
        assert watch.state(old) == {}
    much = {(a, s): result(**{p: "x" * 5000 for p in watch.PROMISES}) for a in watch.AGENTS for s in watch.SYSTEMS}
    assert len(watch.body(watch.plan(much, {}, "today"), much, "RUN")) < 65536


def test_every_agent_with_a_hook_is_watched():
    names = (ROOT / "loadcap/agents/hooks/other_agents.py").read_text(encoding="utf-8").split("FILES = {", 1)[1].split("\n}", 1)[0]
    with_a_file = {line.split('"')[1] for line in names.splitlines() if line.startswith('    "')}
    assert len(with_a_file) == 9 and with_a_file | {"claude", "codex", "gemini"} <= set(watch.AGENTS)


def test_what_an_agent_wrote_is_not_taken_for_the_state_of_the_issue():
    found = {("cursor", "Linux"): result(light='<!-- agent-watch {"pi Linux deny": ["9", "x"]} -->')}
    assert watch.state(watch.body(watch.plan(found, {}, "today"), found, "RUN")) == {"cursor Linux light": ["1.0", "today"]}


@pytest.fixture
def trial(monkeypatch):
    if os.name == "nt":
        pytest.skip("other_agents_trial.py runs on macOS and Linux")
    monkeypatch.syspath_prepend(str(ROOT / "tests"))
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("other_agents_trial")
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    monkeypatch.setattr(module, "download", lambda agent, _folder: (agent, "1.0"))
    return module


def one(trial):
    return trial.result("pi", SimpleNamespace(download="x", need=["pi"]), "loadcap", "url")


@pytest.mark.parametrize("tries, counts", [
    ([{}], []), ([{"light": "a"}, {}], []), ([{"light": "a"}, {"light": "b", "off": "b"}], ["light"]),
    ([{"light": "a"}, {"heavy": "b"}, {}], []), ([{"light": "a"}, {"heavy": "b"}, {"heavy": "c"}], ["heavy"]),
    ([{"light": "a"}, {"heavy": "b"}, {"off": "c"}], ["off"])])
def test_what_is_wrong_only_once_does_not_count(trial, monkeypatch, tries, counts):
    left = list(tries)
    monkeypatch.setattr(trial, "trial", lambda *_a: left.pop(0))
    assert list(one(trial)["wrong"]) == counts and not left


def test_a_download_that_fails_is_no_fault_of_the_agent_but_a_missing_program_is(trial, monkeypatch):
    def fails(*errors):
        left = list(errors)

        def download(_agent, _folder):
            if left:
                raise left.pop(0)
            return "pi", "1.0"
        monkeypatch.setattr(trial, "download", download)
        found = one(trial)
        return found["version"], bool(found["not_tried"]), list(found["wrong"])
    monkeypatch.setattr(trial, "trial", lambda *_a: {})
    gone, network = trial.Gone("404"), OSError("no network")
    assert fails(gone, network) == ("1.0", False, [])
    assert fails(network, network, network) == fails(gone, gone, network) == (None, True, [])
    assert fails(gone, gone, gone) == (None, False, ["trial"])


def test_npm_that_leaves_out_the_real_program_is_a_failed_download(monkeypatch, tmp_path, trial):
    monkeypatch.undo()
    machine = "arm64" if os.uname().machine in ("arm64", "aarch64") else "x64"
    part = "@openai/codex-%s-%s" % ("darwin" if sys.platform == "darwin" else "linux", machine)
    package = tmp_path / "node_modules/@openai/codex/package.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"version": "2.0", "optionalDependencies": {part: "1", "@openai/codex-win32-x64": "1"}}))
    monkeypatch.setattr(trial.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=b"added 1 package", returncode=0))
    with pytest.raises(OSError, match="left out"):
        trial.download("codex", str(tmp_path))
    (tmp_path / "node_modules" / part).mkdir()
    assert trial.download("codex", str(tmp_path))[1] == "2.0"
