#!/usr/bin/env python3
"""The two lists of the guides that programs read: site/feed.xml (Atom, for feed readers) and site/llms.txt (Markdown,
for language models). Both are made from the pages; check_site.py fails when one is out of date.

    python scripts/site_lists.py      # after a guide was added, or its title, description or date changed
"""
import html
import json
import re
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
ROOT = "https://ibrahem-al.github.io/loadcap/"
DOCS = "https://raw.githubusercontent.com/Ibrahem-al/loadcap/main/"

LLMS = """# loadcap

> A free local queue for builds and tests, for people who run several coding agents or terminals on one computer. With `loadcap run --` in front, a command starts when its CPU and RAM request fits beside the others, and waits until then. macOS and Linux; experimental on Windows. Apache-2.0.

A request reserves room in the queue; it is not a limit on what the command uses. Only commands started through loadcap wait. If loadcap can't be reached, the command runs directly.

## loadcap

- [README](%(docs)sREADME.md): install, first steps, commands
- [Is it of use here?](%(docs)sdocs/look.md): `loadcap overlaps` reads the logs of Claude Code and Codex on the computer and says how often their builds ran at the same time; it changes and sends nothing
- [Agents](%(docs)sdocs/agent-integration.md): rules and hooks for Codex, Claude Code and others
- [FAQ](%(docs)sdocs/faq.md): problems, Linux, Windows
- [For tool makers](%(docs)sdocs/for-tool-makers.md): offer loadcap in a tool that starts agents or builds, with code
- [Containers](%(docs)sdocs/containers.md): one queue for agents in Docker, Podman or dev containers
- [Configuration](%(docs)sdocs/configuration.md): settings, variables, files
- [Benchmark](%(docs)sdocs/benchmark.md): what it gains and what it costs, measured
- [Comparison](%(docs)sdocs/comparison.md): other queues

## Guides, also for people who don't use loadcap
"""


def feed():
    """An entry for each guide in English, the newest first."""
    found = []
    for path in SITE.glob("*/index.html"):
        data = re.search(r'<script type="application/ld\+json">(.*?)</script>', path.read_text(encoding="utf-8"), re.S)
        page = json.loads(data.group(1)) if data else {}
        if page.get("@type") == "TechArticle" and page.get("inLanguage") == "en":
            found.append(page)
    found.sort(key=lambda p: p["url"])
    found.sort(key=lambda p: p["datePublished"], reverse=True)
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en">',
           "<title>loadcap guides</title>",
           "<subtitle>Slow computers, killed builds and several coding agents at once</subtitle>",
           "<id>%s</id>" % ROOT, '<link href="%s"/>' % ROOT, '<link rel="self" type="application/atom+xml" href="%sfeed.xml"/>' % ROOT,
           "<updated>%sT00:00:00Z</updated>" % max(p["dateModified"] for p in found),
           "<author><name>Ibrahem-al</name><uri>https://github.com/Ibrahem-al</uri></author>"]
    for p in found:
        url, title, summary = (html.escape(p[k]) for k in ("url", "headline", "description"))
        out += ["<entry>", "<title>%s</title>" % title, "<id>%s</id>" % url, '<link href="%s"/>' % url,
                "<published>%sT00:00:00Z</published>" % p["datePublished"], "<updated>%sT00:00:00Z</updated>" % p["dateModified"],
                "<summary>%s</summary>" % summary, "</entry>"]
    return "\n".join(out + ["</feed>", ""])


def llms():
    """The home page's list of guides, in its groups and its order."""
    home = (SITE / "index.html").read_text(encoding="utf-8")
    text = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"</?code[^>]*>", "`", s))).strip()  # noqa: E731
    out = [LLMS % {"docs": DOCS}]
    for group, items in re.findall(r'<h3 class="group">(.*?)</h3>\s*<ul class="guides">(.*?)</ul>', home, re.S):
        out.append("\n### %s\n\n" % text(group))
        out += ["- [%s](%s%s): %s\n" % (text(title), ROOT, path, text(what))
                for path, title, what in re.findall(r'<li><a href="/loadcap/(.*?)">(.*?)</a><p>(.*?)</p></li>', items, re.S)]
    return "".join(out)


FILES = {"feed.xml": feed, "llms.txt": llms}


def stale():
    return [name for name, make in FILES.items()
            if not (SITE / name).is_file() or (SITE / name).read_text(encoding="utf-8") != make()]


if __name__ == "__main__":
    for name in stale():
        (SITE / name).write_text(FILES[name](), encoding="utf-8")
        print("wrote site/" + name)
