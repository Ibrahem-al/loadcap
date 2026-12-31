"""scripts/agent_watch.py: one issue about agents that broke a promise, and never a second one."""
import importlib.util
import json
from pathlib import Path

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
