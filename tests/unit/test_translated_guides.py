"""The guides in site/zh and site/ja give the same commands and the same measured numbers as the English pages."""
import html
import re
from collections import Counter
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[2] / "site"
GUIDES = ["claude-code-subagents-memory", "git-worktrees-parallel-agents", "how-many-coding-agents-at-once",
          "mac-slow-parallel-coding-agents"]


def main(path):
    page = path.read_text(encoding="utf-8")
    return page[page.index("<main"):page.index("</main>")]


def commands(page):
    return [html.unescape(re.sub(r"<[^>]+>", "", c)) for c in re.findall(r"<pre[^>]*>(.*?)</pre>", page, re.S)]


def inline(page):
    page = re.sub(r"<pre.*?</pre>", "", page, flags=re.S)
    return {html.unescape(c) for c in re.findall(r"<code>(.*?)</code>", page, re.S)}


def numbers(page):
    text = re.sub(r"<[^>]+>", " ", re.sub(r"<pre.*?</pre>", "", page, flags=re.S))
    return Counter(re.findall(r"\d+(?:\.\d+)*", text))


@pytest.mark.parametrize("lang", ["zh", "ja"])
@pytest.mark.parametrize("guide", GUIDES)
def test_translation_has_the_commands_and_numbers_of_the_english_page(guide, lang):
    english, translated = (main(SITE / part / guide / "index.html") for part in ("", lang))
    pairs = list(zip(commands(english), commands(translated)))
    assert len(commands(english)) == len(commands(translated))
    # a block in Chinese or Japanese is a rule for the agents, and is translated
    assert [b for a, b in pairs if a != b and not re.search("[\u3040-\u30ff\u4e00-\u9fff]", b)] == []
    assert inline(english) == inline(translated)
    assert set(re.findall(r'\bid="([^"]+)"', english)) == set(re.findall(r'\bid="([^"]+)"', translated))
    ours, theirs = numbers(english), numbers(translated)
    assert ours - theirs == Counter(), "in the English page, not in site/%s/%s" % (lang, guide)
    # English writes numbers up to twenty and the months as words
    old = [n for n in theirs if n not in ours and not (n.isdigit() and int(n) <= 20)]
    if guide == "how-many-coding-agents-at-once":
        old = [n for n in old if n != "24"]     # "4/24 means: 4 of 24 jobs"
    assert old == [], "in site/%s/%s, not in the English page" % (lang, guide)
