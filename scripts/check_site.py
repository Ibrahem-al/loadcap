#!/usr/bin/env python3
"""Checks and previews the website in site/ (standard library only).

    python scripts/check_site.py              # links, anchors, titles, sitemap, shared header and footer
    python scripts/check_site.py --external   # also asks every other site we link to whether the page is there
    python scripts/check_site.py --serve      # preview at http://127.0.0.1:8090/loadcap/

The pages are plain HTML and are edited by hand. The header and footer are repeated in every page of a language;
this script fails if one copy differs, if the hreflang links of two languages don't match, if a page is missing from
sitemap.xml, if the structured data says something else than the page, or if feed.xml or llms.txt is out of date.
The pages in site/run-two-at-once/ are made by scripts/together.py; this script also fails if one is out of date.
"""
import argparse
import concurrent.futures
import functools
import html
import http.server
import json
import re
import struct
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import indexnow
import site_lists
import together

REPO = Path(__file__).resolve().parent.parent
SITE = REPO / "site"
BASE = "/loadcap/"
ORIGIN = "https://ibrahem-al.github.io"
SOURCE = "https://github.com/Ibrahem-al/loadcap/blob/main/"
FOLDER = SOURCE.replace("/blob/", "/tree/")
VERSION = re.search(r'__version__ = "(.+?)"', (REPO / "loadcap" / "__init__.py").read_text(encoding="utf-8")).group(1)
THIS_RELEASE = "https://github.com/Ibrahem-al/loadcap/releases/tag/v" + VERSION      # made only after the pull request that raises the version


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.path, self.text = path, path.read_text(encoding="utf-8")
        self.links, self.loads, self.ids, self.meta = [], [], [], {}
        self.title, self.canonical, self.h1, self._in = "", None, 0, None
        self.ld, self.heading, self.levels = "", "", []
        self.lang, self.versions = None, {}
        self.feed(self.text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.append(a["id"])
        if tag == "html":
            self.lang = a.get("lang")
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if a.get("src"):
            self.loads.append(a["src"])
        if tag == "link":
            if a.get("rel") == "canonical":
                self.canonical = a["href"]
            elif a.get("rel") == "alternate" and a.get("hreflang"):
                self.versions[a["hreflang"]] = a["href"]
            else:
                self.loads.append(a["href"])
        if tag == "meta" and (a.get("name") or a.get("property")):
            self.meta[a.get("name") or a.get("property")] = a.get("content", "")
        self.h1 += tag == "h1"
        if re.fullmatch("h[1-6]", tag):
            self.levels.append(int(tag[1]))
        if tag == "h1":
            self._in = "h1"
        if tag == "title" or a.get("type") == "application/ld+json":
            self._in = "title" if tag == "title" else "ld"

    def handle_endtag(self, tag):
        if tag in ("title", "script", "h1"):
            self._in = None

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "ld":
            self.ld += data
        elif self._in == "h1":
            self.heading += data


def target(url_path):
    """The file GitHub Pages serves for a path under /loadcap/, or None."""
    if not url_path.startswith(BASE):
        return None
    f = SITE / urllib.parse.unquote(url_path[len(BASE):])
    if url_path.endswith("/"):
        f = f / "index.html"
    return f if f.is_file() else None


def png_size(path):
    return struct.unpack(">II", path.read_bytes()[16:24])


def check():
    errors, external = [], set()
    pages = {p: Page(p) for p in sorted(SITE.rglob("*.html"))}
    shared, seen, urls = {}, {}, set()
    dates = dict(re.findall(r"<loc>(.*?)</loc><lastmod>(\d{4}-\d\d-\d\d)</lastmod>",
                            (SITE / "sitemap.xml").read_text(encoding="utf-8")))
    for path, page in pages.items():
        name = path.relative_to(SITE).as_posix()

        def bad(msg, name=name):
            errors.append("%s: %s" % (name, msg))

        url = BASE + (name[: -len("index.html")] if name.endswith("index.html") else name)
        for ref in page.links + page.loads:
            ref = urllib.parse.urljoin(ORIGIN + url, ref)
            bare, frag = urllib.parse.urldefrag(ref)
            if bare.startswith(ORIGIN + "/"):
                f = target(bare[len(ORIGIN):])
                if not f:
                    bad("broken link " + ref)
                elif frag and frag not in pages[f].ids:
                    bad("no such anchor " + ref)
            elif bare.startswith((SOURCE, FOLDER)):      # a file or folder of ours may come only with this pull request
                if not (REPO / bare[len(SOURCE):]).exists():
                    bad("not in this repository: " + ref)
            elif bare != THIS_RELEASE:
                external.add(bare)
        for ref in page.loads:
            if not ref.startswith(BASE):
                bad("loads something from another site: " + ref)
        for part in ("header", "footer"):
            m = re.search(r"<%s\b.*?</%s>" % (part, part), page.text, re.S)
            if not m or m.group(0) != shared.setdefault((part, page.lang), m.group(0)):
                bad("its <%s> differs from the other pages" % part)
        if page.versions and page.versions.get(page.lang) != page.canonical:
            bad("its hreflang links don't name the page itself as %s" % page.lang)
        for lang, ref in page.versions.items():
            f = target(ref[len(ORIGIN):]) if ref.startswith(ORIGIN + "/") else None
            if not f or pages[f].versions != page.versions or lang not in (pages[f].lang, "x-default"):
                bad("hreflang %s: %s is missing, in another language or names other versions" % (lang, ref))
        if page.h1 != 1:
            bad("needs exactly one <h1>")
        if any(b > a + 1 for a, b in zip([0] + page.levels, page.levels)):
            bad("skips a heading level: %s" % page.levels)
        if len(page.ids) != len(set(page.ids)):
            bad("has a duplicate id")
        desc = page.meta.get("description", "")
        if not 10 <= len(page.title) <= 65:
            bad("title is %d characters (10-65)" % len(page.title))
        wide = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in page.title)
        if wide > 66:  # a Chinese or Japanese character is as wide as two letters, and search results cut by width
            bad("title is as wide as %d letters (at most 66)" % wide)
        if not 30 <= len(desc) <= 165:
            bad("description is %d characters (30-165)" % len(desc))
        for text in (page.title, desc):
            if seen.setdefault(text, name) != name:
                bad("same title or description as " + seen[text])
        image = page.meta.get("og:image", "")
        if not image.startswith(ORIGIN) or not target(image[len(ORIGIN):]):
            bad("og:image is missing")
        elif png_size(target(image[len(ORIGIN):])) != tuple(int(page.meta.get("og:image:" + k, 0)) for k in ("width", "height")):
            bad("og:image is not as large as its tags say")
        if (page.meta.get("og:title"), page.meta.get("og:description")) != (page.title, desc):
            bad("og:title or og:description differs from the page")
        for block in re.findall(r'<div class="code"><pre[^>]*><code>(.*?)</code>', page.text, re.S):
            lines = html.unescape(re.sub(r"<[^>]+>", "", block)).split("\n")
            for line in lines if not lines[0].startswith("#!") else ():
                if re.search(r"(^|\s)#", line):
                    bad("a # comment beside a command (zsh takes it for arguments), it belongs in the text: " + line.strip())
        if name != "404.html":
            urls.add(ORIGIN + url)
            if page.canonical != ORIGIN + url:
                bad("canonical should be " + ORIGIN + url)
            try:
                ld = json.loads(page.ld)
            except ValueError as e:
                bad("structured data is not valid JSON: %s" % e)
                continue
            if ld.get("url") != page.canonical or page.meta.get("og:url") != page.canonical:
                bad("url in the structured data or og:url is not the canonical one")
            if ld.get("@type") == "TechArticle":
                for field, want in (("headline", page.heading), ("description", desc), ("image", image),
                                    ("dateModified", dates.get(page.canonical))):
                    if ld.get(field) != want:
                        bad("%s in the structured data is %r, not %r" % (field, ld.get(field), want))
    try:
        indexnow.key()
    except ValueError as e:
        errors.append(str(e))
    for name in site_lists.stale():
        errors.append("%s is out of date: python scripts/site_lists.py" % name)
    try:
        for name in together.stale():
            errors.append("%s is out of date: python scripts/together.py" % name)
    except ValueError as e:
        errors.append(str(e))
    listed = set(dates)
    for u in sorted(urls ^ listed):
        errors.append("sitemap.xml: %s %s" % ("is missing" if u in urls else "lists a page that does not exist:", u))
    print("%d pages, %d links to other sites" % (len(pages), len(external)))
    return errors, sorted(external)


def ask(url):
    """(url, problem, fatal). Only a clear "not there" is fatal: many sites refuse scripts or are briefly down."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check)"})
    try:
        with urllib.request.urlopen(req, timeout=20):
            return url, None, False
    except urllib.error.HTTPError as e:
        return url, "HTTP %d" % e.code, e.code in (404, 410)
    except Exception as e:
        return url, str(e), False


class Handler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        path = urllib.parse.urlsplit(path).path
        return super().translate_path(path[len(BASE) - 1:] if path.startswith(BASE) else "/not-under-loadcap")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--external", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    if args.serve:
        print("http://127.0.0.1:%d%s" % (args.port, BASE))
        http.server.ThreadingHTTPServer(("127.0.0.1", args.port), functools.partial(Handler, directory=str(SITE))).serve_forever()
    errors, external = check()
    if args.external:
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            for url, problem, fatal in pool.map(ask, external):
                if fatal:
                    errors.append("%s: %s" % (url, problem))
                elif problem:
                    print("could not check %s (%s)" % (url, problem))
    for e in errors:
        print("ERROR " + e)
    print("%d problems" % len(errors) if errors else "ok")
    sys.exit(bool(errors))


if __name__ == "__main__":
    main()
