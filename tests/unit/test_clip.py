"""The short film (scripts/clip.py, clip.mjs): what it and its page say is what was recorded."""
import json
import re
import statistics
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if not (ROOT / "scripts" / "clip.html").exists():
    pytest.skip("the sdist has no scripts/clip.html", allow_module_level=True)
FILM = json.loads((ROOT / "docs" / "assets" / "clip.json").read_text(encoding="utf-8"))
ROUNDS = json.loads((ROOT / "bench" / "results" / "agents-at-once-20261231.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "docs" / "worktrees.md").read_text(encoding="utf-8")


def parts(project, name):
    return [p["ended"] for r in ROUNDS if r["project"] == project for p in r["parts"] if p["part"] == name]


def finished(rounds):
    return sum(bool(e and e[0]) for r in rounds for e in r), sum(map(len, rounds))


def took(rounds):
    return [max(e[1] for e in r if e[0]) for r in rounds if all(r)]


def test_the_film_shows_what_its_words_say():
    without, again = FILM["scenes"]
    assert [e[0] for e in without["ended"]].count(False) == 2 and {e[2] for e in without["ended"] if not e[0]} == {137}
    assert all(e[0] for e in again["ended"])
    assert max(m[1] for m in without["memory"]) > 15 and max(m[1] for m in again["memory"]) < 9
    assert all(sum(j[1] == "running" for j in jobs) <= 1 for _, jobs in again["jobs"])
    for scene in (without, again):
        for e in scene["ended"]:
            assert e[1] < 200
    for n in (57, 137, 198):
        assert n in [round(e[1]) for e in without["ended"]] and "%d s" % n in PAGE
    assert round(max(e[1] for e in again["ended"])) == 124


def test_the_last_picture_and_the_page_have_the_numbers_of_all_rounds():
    assert finished(parts("vscode", "without")) == (18, 36) and finished(parts("vscode", "with")) == (36, 36)
    assert finished(parts("excalidraw", "without")) == (8, 20) and finished(parts("excalidraw", "with")) == (20, 20)
    assert "18 of 36" in FILM["end"] and "0 of 36" in FILM["end"]
    assert sum(r == [None] * 4 for r in parts("excalidraw", "without")) == 3 and "In 3 of 5 rounds none was after 10 min" in FILM["end"]
    assert min(took(parts("excalidraw", "without"))) > 7 * 60 and max(took(parts("excalidraw", "with"))) < 5 * 60
    for project, part in (("vscode", "without"), ("vscode", "with"), ("vscode", "again"), ("excalidraw", "with"), ("excalidraw", "again")):
        t = took(parts(project, part))
        assert "%.0f s (%.0f to %.0f)" % (statistics.median(t), min(t), max(t)) in PAGE


def test_readme_and_website_say_only_what_was_recorded():
    without, again = FILM["scenes"]
    rounds = parts("vscode", "without")
    assert len(rounds) == 9 and all([e[0] for e in r].count(False) == 2 and len(r) == 4 for r in rounds)
    alts = []
    for page, path in (("README.md", "site/assets/"), ("site/index.html", "/loadcap/assets/")):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert "two of the four checks were killed in each of nine rounds; with loadcap all finished. A script played the model." in text
        assert "docs/worktrees.md#the-short-film" in text
        alts += re.findall(r'src="%sclip-light\.(?:gif|png)"[^>]* alt="(.*?)"' % path, text)
    assert len(alts) == 2 and alts[0] == alts[1]
    ends = sorted(round(e[1]) for e in without["ended"] if not e[0])
    for words in ("after %d seconds and another after %d," % tuple(ends), "done after %.0f" % max(e[1] for e in without["ended"]),
                  "at most %.1f GB" % max(m[1] for m in again["memory"]), "done after %.0f seconds" % max(e[1] for e in again["ended"])):
        assert words in alts[0]


def test_first_pictures_have_a_still_for_reduced_motion_and_room_kept_for_them():
    readme, page = [(ROOT / p).read_text(encoding="utf-8") for p in ("README.md", "site/index.html")]
    first = re.search(r"<picture>.*?</picture>", readme, re.S).group(0)
    wanted = re.findall(r'(?:media="(.*?)" srcset|src)="site/assets/(clip-.*?)"', first)
    assert wanted == [("(prefers-reduced-motion: reduce) and (prefers-color-scheme: dark)", "clip-dark.png"),
                      ("(prefers-reduced-motion: reduce)", "clip-light.png"), ("(prefers-color-scheme: dark)", "clip-dark.gif"), ("", "clip-light.gif")]
    size = struct.unpack(">II", (ROOT / "site" / "assets" / "clip-light.png").read_bytes()[16:24])
    assert 'id="film" src="/loadcap/assets/clip-light.png" width="%d" height="%d"' % size in page


def test_nothing_of_a_private_computer_is_in_it():
    assert not re.search(r"/Users/(?!runner)|/home/(?!runner)|/private/", json.dumps(FILM) + json.dumps(ROUNDS))


@pytest.mark.parametrize("name", ["light", "dark"])
def test_the_files_are_small(name):
    for end, most in (("mp4", 1000000), ("gif", 4000000), ("png", 300000)):
        assert 10000 < (ROOT / "site" / "assets" / ("clip-%s.%s" % (name, end))).stat().st_size < most
