"""scripts/together.py: the pages in site/run-two-at-once/ say what bench/together/ says, and a wrong entry is named."""
import copy
import csv
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("together", Path(__file__).resolve().parents[2] / "scripts" / "together.py")
together = importlib.util.module_from_spec(spec)
spec.loader.exec_module(together)


@pytest.fixture
def families():
    return copy.deepcopy(together.load())


def test_pages_are_up_to_date():
    assert together.stale() == [], "run python scripts/together.py"


def test_data_has_no_faults(families):
    assert together.problems(families) == []


@pytest.mark.parametrize("change, said", [
    (lambda t: t.pop("do"), "has no do"),
    (lambda t: t["two_folders"].update(verdict="fine"), "verdict 'fine' is none of"),
    (lambda t: t["two_folders"].update(verdict="safe", rounds=10, bad=2), "verdict safe, but 2 of 10 rounds were bad"),
    (lambda t: t["same_folder"].update(verdict="breaks", rounds=10, bad=0), "verdict breaks, but 0 of 10 rounds were bad"),
    (lambda t: t["same_folder"].update(rounds=10, bad=11), "11 bad of 10 rounds"),
    (lambda t: t["same_folder"].update(says="It works"), "must be a whole sentence"),
    (lambda t: t.update(scripts=["scripts/none.py"]), "there is no scripts/none.py"),
    (lambda t: t.update(notes=["in /Users/somebody/x"]), "somebody's own computer"),
])
def test_a_wrong_entry_is_named(families, change, said):
    change(families[0]["tools"][0])
    found = together.problems(families)
    assert len(found) == 1 and said in found[0] and found[0].startswith("npm-pnpm-yarn-bun.json")


def test_text_is_escaped_and_marked():
    assert together.text("run `a <b>` & see owner/project#12, https://example.org/x.") == (
        'run <code>a &lt;b&gt;</code> &amp; see <a href="https://github.com/owner/project/issues/12">owner/project#12</a>, '
        '<a href="https://example.org/x">example.org/x</a>.')
    assert together.text("it doesn't") == "it doesn’t"


def test_every_entry_is_in_the_table_with_its_messages(families):
    page = (together.SITE / "run-two-at-once" / "index.html").read_text(encoding="utf-8")
    rows = re.findall(r'<tr data-two="(.*?)" data-same="(.*?)" data-q="(.*?)"><th scope="row"><a href="(.*?)">(.*?)</a>', page)
    tools = [t for f in families for t in f["tools"]]
    assert [(two, same) for two, same, *_ in rows] == [(t["two_folders"]["verdict"], t["same_folder"]["verdict"]) for t in tools]
    assert "enotempty" in rows[0][2] and rows[0][4] == "npm"
    for _, _, _, url, name in rows:
        path, anchor = url.split("#")
        assert 'id="%s"' % anchor in (together.SITE / path[len("/loadcap/"):] / "index.html").read_text(encoding="utf-8"), name
    assert '<form id="find" role="search" hidden>' in page      # without JavaScript there is only the table


def test_the_page_with_all_numbers_counts_each_measured_pair_once(families):
    page, sums = together.numbers_page(families), together.sums(families)
    rows = list(csv.DictReader(io.StringIO(together.table_file(families))))
    counted = [r for r in rows if r["in_totals"] == "yes"]
    assert page.count("<tr data-v=") == len(rows) == sums["LINES"] and len(counted) == sums["MEASURED"] == sums["FINE"] + sums["BAD"]
    assert all(r["rounds"] and r["verdict"] != "unknown" for r in counted)
    assert sum(r["verdict"] == "wrong-result" for r in counted) == sums["WRONG"] and sum(r["verdict"] == "breaks" for r in counted) == sums["FAILS"]
    assert sum(r["verdict"] in together.BAD and r["bad_rounds"] == r["rounds"] for r in counted) == sums["ALWAYS"]
    npm = families[0]["tools"][0]["two_folders"]
    for k in ("rounds", "bad"):
        npm.pop(k)
    assert together.sums(families)["MEASURED"] == sums["MEASURED"] - 1      # without a count of rounds it isn't measured


def test_a_pair_that_works_or_waits_has_no_failed_round(families):
    """A pair with a failed command counts as "fails", however seldom. "slower" may have a count: the rounds in which work was done again."""
    assert not [(t["tool"], place, c.get("with")) for _, t, place, c in together.lines(families) if c["verdict"] in ("safe", "waits") and c.get("bad")]


def test_an_example_that_is_no_wrong_result_any_more_is_named(families):
    stash = next(t for f in families for t in f["tools"] if t["tool"] == "git stash")
    stash["two_folders"].update(verdict="safe", bad=0)
    with pytest.raises(ValueError, match="git stash"):
        together.numbers_page(families)


def test_the_sitemap_keeps_the_other_pages(families):
    pages = {together.PATH: '"dateModified": "2027-01-01"'}
    old = (together.SITE / "sitemap.xml").read_text(encoding="utf-8")
    new = together.sitemap(families, pages)
    others = [line for line in old.split("\n") if "/run-two-at-once/" not in line]
    assert [line for line in new.split("\n") if "/run-two-at-once/" not in line] == others and len(others) > 50
    assert new.count(together.PATH) == 1 and "<lastmod>2027-01-01</lastmod>" in new


def test_a_family_measured_elsewhere_says_where(families):
    pages = {f["slug"]: together.family_page(f) for f in families}
    assert "on one Mac that was busy with other work, with small projects." in pages["rails-laravel"]
    assert "one Mac" not in pages["docker-build-compose"] and "Nothing here was tried on Docker Desktop, macOS or Windows." in pages["docker-build-compose"]


@pytest.fixture
def chinese():
    return next(tr for tr in together.languages() if tr.name == "zh")


def test_translated_sections_have_the_verdicts_messages_and_links_of_the_english_ones(families):
    assert len(together.languages()) >= 2
    for tool in [t for f in families if f["slug"] in together.TRANSLATED for t in f["tools"]]:
        for tr in together.languages():
            for part in ('<pre class="says">.*?</pre>', '<b class="v (.*?)">', '<h2 id="(.*?)"', 'href="(.*?)"'):
                assert re.findall(part, together.section(tool, tr), re.S) == re.findall(part, together.section(tool), re.S), (tool["tool"], tr.name)


def test_a_new_count_changes_every_language(families, chinese):
    npm = families[0]["tools"][0]
    npm["same_folder"].update(rounds=97, bad=13)
    assert "13 of 97 rounds bad" in together.family_page(families[0])
    assert "97 轮中 13 轮" in together.family_page(families[0], chinese) and "97 轮中 13 轮" in together.overview(families, chinese)


def test_a_changed_sentence_is_shown_in_english_until_it_is_translated(families, chinese):
    old = families[0]["tools"][0]["same_folder"]["says"]
    families[0]["tools"][0]["same_folder"]["says"] = new = "In 13 of 97 rounds one of the two failed."
    page = together.family_page(families[0], chinese)
    assert new in page and together.text(chinese.texts[old]) not in page
    assert list(chinese.missing) == [new]


@pytest.mark.parametrize("english, other, wrong", [
    ("In 6 of 28 rounds `npm ci` failed.", "28 轮中有 6 轮 `npm ci` 失败。", []),
    ("In 6 of 28 rounds `npm ci` failed.", "28 轮中有 7 轮 `npm ci` 失败。", ["numbers"]),
    ("It took 3.9 s.", "用了 39 秒。", ["numbers"]),
    ("Both ran on 30 December 2026.", "2026年12月30日に2つとも動きました。", []),
    ("Both ran.", "3つとも動きました。", ["numbers"]),
    ("Run `npm ci`.", "运行 `npm install`。", ["code"]),
    ("Run `npm i <package>`.", "运行 `npm i <包>`。", []),
    ('See <a href="/a/">a</a>.', '见 <a href="/b/">a</a>。', ["links"]),
    ("%(bad)d of %(rounds)d rounds bad", "%(rounds)d 轮出问题", ["places"]),
])
def test_a_translation_with_other_facts_is_named(english, other, wrong):
    assert together.mistranslated(english, other) == wrong


CASES = '''
from pairs import BASE, Run, case, main, read, write

@case
def lost_line(r):
    """two programs that read a file, wait and write it with a line more"""
    write(BASE + "/list", "")
    add = "import sys, time; t = open(sys.argv[1]).read(); time.sleep(0.5); open(sys.argv[1], 'w').write(t + 'x')"
    r.two(*(Run([%r, "-c", add, BASE + "/list"]) for _ in "ab"))
    if r.damaged:
        write(BASE + "/list", "x")
    r.bad("a line is missing", read(BASE + "/list") != "xx")

@case
def blind(r):
    r.two(Run("true"), Run("true"))

main("")
'''


@pytest.mark.skipif(sys.platform == "win32", reason="the measuring scripts are for macOS and Linux")
def test_the_measuring_scripts_tell_a_lost_result_and_a_check_that_sees_nothing(tmp_path):
    (tmp_path / "cases.py").write_text(CASES % sys.executable)
    env = dict(os.environ, PYTHONPATH=str(together.DATA / "scripts"), TMPDIR=str(tmp_path))
    out = subprocess.run([sys.executable, str(tmp_path / "cases.py"), "--all", "--rounds", "1"], env=env, stdout=subprocess.PIPE, timeout=120, check=True).stdout
    lost, blind = [json.loads(line) for line in out.decode().splitlines()]
    assert (lost["bad"], lost["control_after"], lost["check_can_fail"]) == (1, "0 of 2 rounds bad", True)
    assert (blind["bad"], blind["check_can_fail"]) == (0, False)
    assert [p.name for p in tmp_path.iterdir()] == ["cases.py"]           # nothing stays behind


BUILDS = '''
import os
from pairs import A, B, BASE, Build, case, main, read, write

BUILD = """
import os, random, time
os.makedirs("out", exist_ok=True)
open("out/a.tmp", "w").write("a")
time.sleep(0.8)
os.replace("out/a.tmp", "out/a")
open("out/stamp", "w").write(str(random.random()))
open("node_modules/.cache", "w").close()
"""
P = BASE + "/project"

def prepare():
    global build
    write(P + "/build.py", BUILD)
    write(P + "/node_modules/tool/index.js", "")
    build = Build(P, [%r, "build.py"], "out")
    assert list(build.want) == ["a"] and build.count == 2          # (the stamp is another one each time)

@case
def two_folders(r):
    build.play(r, [A, B])
    write(A + "/left-over", "")

@case
def same_folder(r):
    build.play(r, [A, A])
    r.bad("a file of the round before", os.path.exists(A + "/left-over"))

main("", prepare=prepare)
'''


@pytest.mark.skipif(sys.platform == "win32", reason="the measuring scripts are for macOS and Linux")
def test_a_build_is_compared_with_what_builds_alone_have_in_common(tmp_path):
    (tmp_path / "cases.py").write_text(BUILDS % sys.executable)
    env = dict(os.environ, PYTHONPATH=str(together.DATA / "scripts"), TMPDIR=str(tmp_path))
    out = subprocess.run([sys.executable, str(tmp_path / "cases.py"), "--all", "--rounds", "1"], env=env, stdout=subprocess.PIPE, timeout=120, check=True).stdout
    two, same = [json.loads(line) for line in out.decode().splitlines() if not line.startswith("#")]
    assert (two["bad"], two["control_after"], two["check_can_fail"]) == (0, "0 of 2 rounds bad", True)
    assert (same["bad"], same["control_after"], same["check_can_fail"]) == (1, "0 of 2 rounds bad", True)
    assert "command failed" in str(same["problems"]) and "a file of the round before" not in str(same["problems"])
    assert [p.name for p in tmp_path.iterdir()] == ["cases.py"]
