"""The picture with three agents (docs/worktrees.md, website): drawn from its recording, and nothing GitHub would refuse to show."""
import html
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "readme_demo.py"
if not SCRIPT.exists():
    pytest.skip("the sdist has no scripts/readme_demo.py", allow_module_level=True)
spec = importlib.util.spec_from_file_location("readme_demo", SCRIPT)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
REC = json.loads(Path(demo.RECORDING).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, colours", [("light", demo.LIGHT), ("dark", demo.DARK)])
def test_the_picture_is_what_the_recording_gives(name, colours):
    svg = (ROOT / "site" / "assets" / ("readme-demo-%s.svg" % name)).read_text(encoding="utf-8")
    assert svg == demo.render(REC, colours), "run: python scripts/readme_demo.py render"
    assert len(svg.encode()) < 300000
    assert not re.search(r"<script|<foreignObject|<image|href|url\((?!#)|@import", svg)


def test_every_line_of_a_terminal_was_printed():
    svg = demo.render(REC, demo.LIGHT)
    printed = " ".join(" ".join("$ " + p["command"] + " " + "".join(t for _, t in p["output"]) for p in [REC["you"]] + REC["panes"]).split())
    lines = [html.unescape(re.sub("<[^>]+>", "", x)) for x in re.findall(r'<text class="(?:cmd|wait|own|out)".*?</text>', svg)]
    assert len(lines) > 8
    waits = " ".join(html.unescape(re.sub("<[^>]+>", "", x)) for x in re.findall(r'<text class="wait".*?</text>', svg))
    assert waits.count(" ... ") == 1        # (the middle of this message is left out)
    for line in [x for x in lines if x not in waits] + waits.split(" ... "):
        assert " ".join(line.split()) in printed


def test_a_job_waits_and_then_runs_on_cores_that_were_given_back():
    waited = [p for p in REC["panes"] if p["queued"] is not None]
    assert waited and all(p["exit"] == 0 for p in REC["panes"])
    for p in waited:
        busy = sum(q["cores"] for q in REC["panes"] if q is not p and q["granted"] < p["queued"] < q["released"])
        assert busy + p["cores"] > REC["cores"]
        assert p["queued"] < min(q["released"] for q in REC["panes"]) <= p["granted"]


def test_three_agents_and_the_whole_story_within_ten_seconds():
    panes = demo.from_the_first_agent(REC)["panes"]
    third = panes[2]
    assert len(panes) == 3 and [p["queued"] is None for p in panes] == [True, True, False]
    assert third["queued"] < 3 and third["granted"] - third["queued"] > 3 and third["ended"] < 10


def test_the_website_leaves_the_right_room_for_it():
    size = 'width="%s" height="%s"' % re.search(r'viewBox="0 0 (\d+) (\d+)"', demo.render(REC, demo.LIGHT)).groups()
    page = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert 'src="/loadcap/assets/readme-demo-light.svg" ' + size in page


def test_the_docs_show_it_and_readme_and_website_link_to_the_recorded_commands_and_wait_message():
    target = "docs/worktrees.md#the-build-in-the-demo"
    for page in (ROOT / "README.md", ROOT / "site" / "index.html"):
        assert target in page.read_text(encoding="utf-8")
    text = (ROOT / "docs" / "worktrees.md").read_text(encoding="utf-8")
    assert 'src="../site/assets/readme-demo-light.svg"' in text and 'srcset="../site/assets/readme-demo-dark.svg"' in text
    for pane in [REC["you"]] + REC["panes"]:
        assert pane["command"] in text
        if pane.get("queued") is not None:
            message = next(line for _, output in pane["output"] for line in output.splitlines() if "loadcap run: queued" in line)
            assert message in " ".join(text.split())
