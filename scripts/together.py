#!/usr/bin/env python3
"""The pages "Can I run two at once?" (site/run-two-at-once/), made from the measurements in bench/together/ (standard library only).

    python scripts/together.py            # after a change in bench/together/*.json: writes the pages and their lines in the sitemap
    python scripts/together.py --check    # says what is wrong or out of date (scripts/check_site.py does the same)

Every page there is written by this script, so don't edit them by hand. bench/together/README.md explains the fields.
The Chinese and Japanese pages come from the same numbers: bench/together/translations/ has only sentences, each under its English
one. A sentence that changes in English stands there in English until somebody translates it again.
"""
import argparse
import html
import json
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATA, SITE = REPO / "bench" / "together", REPO / "site"
ROOT, PATH = "https://ibrahem-al.github.io", "/loadcap/run-two-at-once/"
SOURCE = "https://github.com/Ibrahem-al/loadcap/blob/main/bench/together/"
IMAGE = ROOT + PATH + "og.png"

# these families have pages in the languages of bench/together/translations/; the table there names all families
TRANSLATED = ["npm-pnpm-yarn-bun", "git-hooks-lfs", "docker-build-compose", "uv-pip-pytest-poetry"]
# the order of the families in the table, and of what goes wrong
FAMILIES = ["npm-pnpm-yarn-bun", "vite-next-webpack", "astro-nuxt-sveltekit", "esbuild-rollup-rspack-parcel-tailwind", "jest-vitest-mocha",
            "playwright-puppeteer-cypress", "tsc-eslint-turbo-nx", "lint-staged-oxlint-stylelint-changesets", "storybook-angular",
            "expo-react-native-metro", "wrangler-cloudflare-workers", "uv-pip-pytest-poetry", "coverage-black-isort-pylint-pyright",
            "docker-build-compose", "cargo-nextest-sccache", "go-golangci-lint", "gradle-maven-sbt", "flutter-dart", "make-ninja-cmake-bazel",
            "swift-build-swiftlint", "dotnet-nuget", "rails-laravel", "bundler-composer-mix-deno-zig", "postgres-sqlite-redis-django-prisma",
            "drizzle-knex-goose-dbmate", "sphinx-mkdocs-docusaurus-vitepress", "git-hooks-lfs", "terraform-helm-ansible"]
VERDICTS = {
    "safe": ("Works", "no failed command and no wrong result in our rounds"),
    "waits": ("Waits", "the second one waits for the first, then goes on"),
    "slower": ("Slower", "right, but some of the work is done again"),
    "breaks": ("Fails", "a command fails, or stops because the other one runs"),
    "wrong-result": ("Wrong result", "the commands report success, and something is lost, mixed up or left over"),
    "unknown": ("Not measured", "we did not try it, or the trial could not tell"),
}
BAD = ("breaks", "wrong-result")
# a number may be a word in English and a figure in the translation
NUMBER_WORDS = dict({w: str(n) for n, w in enumerate("zero one two three four five six seven eight nine ten".split())}, december="12")
NEEDED = ("tool", "version", "command", "do", "two_folders", "same_folder", "system")


def load():
    out = []
    for slug in FAMILIES:
        family = json.loads((DATA / (slug + ".json")).read_text(encoding="utf-8"))
        out.append(dict(family, slug=slug))
    return out


class Language:
    """The words of one language: call it with an English text. For English itself it has no texts and gives back the same."""
    def __init__(self, name="en", texts=None, **about):
        self.name, self.texts, self.missing, self.used = name, texts, {}, set()
        self.lang, self.locale = about.get("lang", "en"), about.get("locale")
        self.published, self.updated = about.get("published", ""), about.get("updated", "")
        self.comma, self.semicolon, self.space = about.get("comma", ", "), about.get("semicolon", "; "), about.get("space", " ")
        self.label = about.get("label", "English")
        self.home = "/loadcap/" if texts is None else "/loadcap/%s/" % name
        self.path = self.home + PATH[len("/loadcap/"):]

    def __call__(self, english, needed=True):
        if self.texts is None:
            return english
        self.used.add(english)
        if english not in self.texts and needed and re.search(r"\w", re.sub(r"`[^`]*`", "", english)):      # code alone needs none
            self.missing[english] = True
        return self.texts.get(english, english)

    def here(self, slug):
        return self.texts is None or slug in TRANSLATED

    def family(self, slug):
        """The address of a family's page: in this language, or else in English."""
        return "%s%s/" % (self.path if self.here(slug) else PATH, slug)

    def abroad(self, there):
        return "" if there else ' hreflang="en"'


ENGLISH = Language()


def languages():
    return [Language(p.stem, **json.loads(p.read_text(encoding="utf-8"))) for p in sorted((DATA / "translations").glob("*.json"))]


def facts(s):
    """What a translation must not change: numbers, code, links, places to fill in. `<a name>` in code may be translated."""
    code = re.findall(r"`([^`]+)`|<code>(.*?)</code>", s)
    return {"code": {re.sub(r"(<|&lt;).*?(>|&gt;)", "<>", a or b) for a, b in code}, "links": set(re.findall(r'href="(.*?)"', s)),
            "places": set(re.findall(r"%\(\w+\)[sd]|\{\{?\w+\}?\}", s)),
            "numbers": Counter(re.findall(r"\d+(?:[.,:]\d+)*", re.sub(r'href=".*?"', "", s)))}


def mistranslated(english, other):
    """The facts that differ. More figures are fine where English has a word: 'two' is 2つ, 'December' 12月."""
    a, b = facts(english), facts(other)
    out = [k for k in ("code", "links", "places") if a[k] != b[k]]
    words = {"1", "2"} | {NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", english.lower()) if w in NUMBER_WORDS}
    if a["numbers"] - b["numbers"] or set(b["numbers"] - a["numbers"]) - words:
        out.append("numbers")
    return out


def cases(tool):
    return [tool["two_folders"], tool["same_folder"]] + tool.get("beside", [])


def problems(families):
    """What is wrong in the data itself, for whoever adds a tool."""
    out = []
    files = {p.stem for p in DATA.glob("*.json")}
    if files != set(FAMILIES):
        out.append("bench/together/*.json and FAMILIES in scripts/together.py differ: %s" % sorted(files ^ set(FAMILIES)))
    for family in families:
        for tool in family["tools"]:
            def bad(msg, name="%s.json, %s: " % (family["slug"], tool.get("tool", "?"))):
                out.append(name + msg)
            missing = [k for k in NEEDED if not tool.get(k)]
            if missing:
                bad("has no " + ", ".join(missing))
                continue
            for case in cases(tool):
                rounds, wrong = case.get("rounds"), case.get("bad")
                if case.get("verdict") not in VERDICTS:
                    bad("verdict %r is none of %s" % (case.get("verdict"), ", ".join(VERDICTS)))
                if not re.search(r"[.!)]['\"]?$", case.get("says", "")):
                    bad("'says' must be a whole sentence: %r" % case.get("says"))
                if (rounds is None) != (wrong is None) or (rounds is not None and not 0 <= wrong <= rounds > 0):
                    bad("%r bad of %r rounds" % (wrong, rounds))
                elif case.get("verdict") == "safe" and wrong or case.get("verdict") in BAD and wrong == 0:
                    bad("verdict %s, but %s of %s rounds were bad" % (case["verdict"], wrong, rounds))
            for script in tool.get("scripts", []):
                if not (DATA / script).is_file():
                    bad("there is no " + script)
            for url in tool.get("docs", []):
                if not url.startswith("https://"):
                    bad("not an https link: " + url)
            if re.search(r"/Users/|/home/\w", json.dumps(tool)):
                bad("names a folder of somebody's own computer")
    for tr in languages():
        for english, other in tr.texts.items():
            for what in mistranslated(english, other):
                out.append("translations/%s.json: the %s differ from the English text: %r" % (tr.name, what, other))
    return out


# ---------------------------------------------------------------- text
def text(s):
    """Escaped, with `code`, links and owner/project#123."""
    out = []
    for part in re.split(r"(`[^`]+`|https?://[^\s)]*[^\s).,:]|\b[\w.-]+/[\w.-]+#\d+)", s):
        safe = html.escape(part, quote=False)
        if re.fullmatch(r"`[^`]+`", part):
            code = safe[1:-1]
            out.append('<code class="flag">%s</code>' % code if re.fullmatch(r"--?[\w-]{1,24}", code) else "<code>%s</code>" % code)
        elif part.startswith("http"):
            out.append('<a href="%s">%s</a>' % (html.escape(part), html.escape(short(part))))
        elif re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", part):
            out.append('<a href="https://github.com/%s">%s</a>' % (part.replace("#", "/issues/"), safe))
        else:
            out.append(re.sub(r"(?<=\w)'(?=\w)", "’", safe))
    return "".join(out)


def short(url):
    return re.sub(r"^https://(www\.)?|/$", "", url)


def anchor(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def count(case, tr=ENGLISH):
    if case.get("rounds") is None:
        return ""
    return tr("%(bad)d of %(rounds)d rounds bad" if case["bad"] else "none of %(rounds)d rounds bad") % case


def verdict(case, tr=ENGLISH):
    word = VERDICTS[case["verdict"]][0]
    if case["verdict"] == "unknown" and case.get("rounds"):
        word = "Unclear"
    return '<b class="v %s">%s</b>' % (case["verdict"], tr(word))


def others(tool):
    beside = [c for c in tool.get("beside", []) if c["verdict"] != "unknown"]
    return sum(c["verdict"] in BAD for c in beside), len(beside)


def plain(s):
    return re.sub(r"[`\s]+", " ", s).strip()


# ---------------------------------------------------------------- pages
def shell(url, title, heading, description, published, updated, body, script="", tr=ENGLISH, versions=()):
    """versions: the languages this page exists in, English first; empty when there is only one."""
    title, heading, description, url = tr(title), tr(heading), tr(description), tr.home + url[len("/loadcap/"):]
    published, updated = max(published, tr.published), max(updated, tr.updated)
    home = (SITE / tr.home[len("/loadcap/"):] / "index.html").read_text(encoding="utf-8")
    header, footer = (re.search(r"<%s\b.*?</%s>" % (t, t), home, re.S).group(0) for t in ("header", "footer"))
    data = {"@context": "https://schema.org", "@type": "TechArticle", "headline": heading, "description": description, "url": ROOT + url,
            "image": IMAGE, "datePublished": published, "dateModified": updated, "inLanguage": tr.lang,
            "author": {"@type": "Person", "name": "Ibrahem-al", "url": "https://github.com/Ibrahem-al"}}
    t, d = html.escape(title), html.escape(description)
    alternate = "".join('<link rel="alternate" hreflang="%s" href="%s">\n' % (v.lang, ROOT + v.home + url[len(tr.home):]) for v in versions)
    return """<!doctype html>
<!-- made by scripts/together.py from bench/together/: change it there -->
<html lang="%(lang)s">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(t)s</title>
<meta name="description" content="%(d)s">
<link rel="canonical" href="%(url)s">
%(alternate)s<meta property="og:url" content="%(url)s">
<meta property="og:type" content="article">
%(locale)s<meta property="og:site_name" content="loadcap">
<meta property="og:title" content="%(t)s">
<meta property="og:description" content="%(d)s">
<meta property="og:image" content="%(image)s">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="%(alt)s">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#00463c">
<link rel="icon" href="/loadcap/favicon.svg" type="image/svg+xml">
<link rel="preload" href="/loadcap/assets/fonts/overpass.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/loadcap/assets/site.css">
<script src="/loadcap/assets/site.js" defer></script>
<script type="application/ld+json">
%(ld)s
</script>
</head>
<body>
<a class="skip" href="#main">%(skip)s</a>
%(header)s
<main id="main" class="page"><article>
%(body)s
</article></main>
%(footer)s
%(script)s</body>
</html>
""" % {"t": t, "d": d, "url": ROOT + url, "image": IMAGE, "ld": json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/"),
       "header": header, "footer": footer, "body": body, "script": script, "lang": tr.lang, "alternate": alternate,
       "locale": '<meta property="og:locale" content="%s">\n' % tr.locale if tr.locale else "", "skip": tr("Skip to content"),
       "alt": html.escape(tr("Can I run two of these at the same time? Measured for npm, cargo, pytest, git and more: works, waits, fails or a wrong result."))}


def also(tr, url, versions):
    """The last line: the other languages, or who translated this page. url: of the English page."""
    if tr.texts is not None:
        return '\n<p class="meta">%s</p>' % (tr('Claude Code translated this page from <a href="%(url)s">the English original</a>. No native speaker has checked it yet. '
                                               'If something is wrong or sounds odd, <a href="https://github.com/Ibrahem-al/loadcap/issues">tell us</a>. '
                                               'Most links lead to English pages.') % {"url": url})
    if not versions:
        return ""
    return '\n<p class="meta">Also in %s.</p>' % " · ".join(
        '<a href="%s%s" lang="%s" hreflang="%s">%s</a>' % (v.home, url[len("/loadcap/"):], v.lang, v.lang, v.label) for v in versions[1:])


def head(heading, answer):
    return ('<div class="head"><div class="wrap">\n<h1>%s</h1>\n<div class="answer">\n%s\n</div>\n</div></div>'
            % (html.escape(heading), "\n".join("<p>%s</p>" % text(p) for p in answer)))


def toc(entries, tr=ENGLISH):
    return ('<nav class="toc" aria-labelledby="toc-h">\n<h2 id="toc-h">%s</h2>\n<ul>\n%s\n</ul>\n</nav>'
            % (tr("On this page"), "\n".join('<li><a href="#%s">%s</a></li>' % (i, html.escape(name)) for i, name in entries)))


def section(tool, tr=ENGLISH):
    """One tool: what to do first, then what happened, the messages, what helped, and what we only read."""
    def strong(label, value):
        return "<p><strong>%s</strong>%s%s</p>" % (tr(label), tr.space, value)

    out = ['<h2 id="%s">%s</h2>' % (anchor(tool["tool"]), html.escape(tr(tool["tool"], False))),
           '<p class="meta">%s</p>' % tr("%(command)s, version %(version)s") % {
               "command": "<code>%s</code>" % html.escape(tr(tool["command"], False), quote=False), "version": text(tr(tool["version"], False))},
           strong("What to do.", text(tr(tool["do"]))),
           '<div class="tablewrap"><table class="pairs">',
           '<thead><tr>%s</tr></thead>' % "".join('<th scope="col">%s</th>' % tr(h) for h in ("Twice at once", "Verdict", "What happened")), "<tbody>"]
    for name, case in [(tr("In two folders"), tool["two_folders"]), (tr("In the same folder"), tool["same_folder"])] + [
            (tr("Beside it: %(with)s") % {"with": tr(c["with"])}, c) for c in tool.get("beside", [])]:
        n = count(case, tr)
        out.append('<tr><th scope="row">%s</th><td data-l="%s">%s%s</td><td>%s</td></tr>'
                   % (text(name), tr("Verdict"), verdict(case, tr), " <span>%s</span>" % n if n else "", text(tr(case["says"]))))
    out += ["</tbody></table></div>"]
    if tool.get("messages"):
        out.append("<h3>%s</h3>" % tr("The message" if len(tool["messages"]) == 1 else "The messages"))
        if tool.get("message_from"):
            out.append("<p>%s</p>" % text(tr("It comes from %(program)s.") % {"program": tr(tool["message_from"])}))
        out += ['<pre class="says"><code>%s</code></pre>' % html.escape(m, quote=False) for m in tool["messages"]]
    elif tool.get("silent"):
        out.append(strong("There is no message:", tr("%(sentence)s.") % {"sentence": text(tr(tool["silent"]))}))
    if tool.get("tried"):
        out.append("<h3>%s</h3>\n<p>%s</p>" % (tr("What helped, tried by us"), text(tr(tool["tried"]))))
    more = []
    if tool.get("shares"):
        more.append(strong("What two runs share:", tr("%(sentence)s.") % {"sentence": tr.semicolon.join(text(tr(x)) for x in tool["shares"])}))
    if tool.get("read"):
        more.append("<p><strong>%s</strong></p>\n<ul>\n%s\n</ul>" % (tr("Only read, or not tried:"), "\n".join("<li>%s</li>" % text(tr(x)) for x in tool["read"])))
    if tool.get("notes"):
        more.append(strong("About the measurement:", tr.space.join(text(tr(n)) for n in tool["notes"])))
    if tool.get("again"):
        more.append(strong("Tried a second time:", text(tr(tool["again"]))))
    if tool.get("docs"):
        more.append(strong("Documentation and source:", tr("%(sentence)s.") % {
            "sentence": tr.comma.join('<a href="%s">%s</a>' % (html.escape(u), html.escape(short(u))) for u in tool["docs"])}))
    where = tr("Measured on %(system)s.") % {"system": text(tr(tool["system"]))} if tool.get("scripts") else tr("Not run by us.")
    if tool.get("scripts"):
        where += tr.space + tr("Run it again: %(scripts)s.") % {
            "scripts": tr.comma.join('<a href="%s">%s</a>' % (SOURCE + x, html.escape(x.split("/")[-1])) for x in tool["scripts"])}
    more.append("<p>%s</p>" % where)
    out.append('<details>\n<summary>%s</summary>\n%s\n</details>' % (tr("Details, limits and sources"), "\n".join(more)))
    return "\n".join(out)


def related(slug, tr):
    """A link to another guide: in this language, if it is there."""
    page = SITE / tr.home[len("/loadcap/"):] / slug / "index.html"
    there = page.is_file()
    title = re.search(r"<h1>(.*?)</h1>", (page if there else SITE / slug / "index.html").read_text(encoding="utf-8")).group(1)
    return '<a href="%s%s/"%s>%s</a>%s' % (tr.home if there else "/loadcap/", slug, tr.abroad(there), title, "" if there else tr(" (in English)"))


def family_page(family, tr=ENGLISH, versions=()):
    slug, fits = family["slug"], tr("Where loadcap fits")
    entries = [(anchor(t["tool"]), tr(t["tool"], False)) for t in family["tools"]] + [("how-to-read", tr("How to read this")), ("where-loadcap-fits", fits)]
    values = {"path": tr.path, "source": SOURCE, "slug": slug, "machine": html.escape(tr(family.get("machine", "one Mac that was busy with other work"))),
              "elsewhere": html.escape(tr(family.get("elsewhere", "Linux or Windows")))}
    text_ = [section(t, tr) for t in family["tools"]]
    text_.append('<h2 id="how-to-read">%s</h2>\n<p>%s</p>\n<p>%s</p>' % (
        tr("How to read this"),
        tr("Each round started two commands at the same moment or shortly after each other, on %(machine)s, with small projects. We compared exit codes and "
           "results with a run alone. “None of 10 rounds bad” means that we didn’t see it fail. It is no promise: a fault that shows in one of ten pairs stays "
           "hidden in 10 rounds one time in three. Nothing here was tried on %(elsewhere)s.") % values,
        tr('<a href="%(path)s">All tools in one table</a>, with <a href="%(path)s#how-we-measured">how we measured and what we didn’t</a>. The numbers of this '
           'page are in <a href="%(source)s%(slug)s.json">%(slug)s.json</a>. If one is wrong, or your version behaves differently, '
           '<a href="%(source)sREADME.md">change it there</a>.') % values))
    if family.get("related"):
        text_.append("<p>%s</p>" % tr("More on this: %(pages)s.") % {"pages": tr.comma.join(related(x, tr) for x in family["related"])})
    text_.append('<section class="with">\n<h2 id="where-loadcap-fits">%s</h2>\n<p>%s</p>\n</section>%s' % (
        fits, tr('Mostly you don’t need it here: a folder, a port or an output of its own solves the problem. If two commands must share a folder, '
                 '<a href="%(path)s#loadcap">loadcap can make them take turns</a>, and so can a lock file. It doesn’t know what a tool shares, and it can’t hold '
                 'back a command that was started without it.') % values, also(tr, PATH + slug + "/", versions)))
    body = "%s\n<div class=\"wrap cols\">\n%s\n<div class=\"text\">\n%s\n</div>\n</div>" % (
        head(tr(family["heading"]), [tr(a) for a in family["answer"]]), toc(entries, tr), "\n\n".join(text_))
    return shell(PATH + slug + "/", family["title"], family["heading"], family["description"], family["published"], family["updated"], body, "", tr, versions)


def tally(families):
    """How the entries came out: {"two_folders": {"safe": 40, ...}, "same_folder": {...}}"""
    out = {}
    for where in ("two_folders", "same_folder"):
        out[where] = {v: 0 for v in VERDICTS}
        for family in families:
            for tool in family["tools"]:
                out[where][tool[where]["verdict"]] += 1
    return out


def row(family, tool, tr=ENGLISH):
    there = tr.here(family["slug"])
    url = "%s#%s" % (tr.family(family["slug"]), anchor(tool["tool"]))
    wrong, beside = others(tool)
    words = [tool["tool"], tool["command"], family["name"], tool["do"]] + tool.get("messages", []) + tool.get("shares", []) + [
        c.get("with", "") + " " + c["says"] for c in cases(tool)]
    if tr.texts is not None:        # found by the English words, too
        words += [tr(tool["do"])] + ([c for c in (tr(x["says"]) for x in cases(tool))] if there else [])
    cells = "".join('<td data-l="%s">%s%s</td>' % (tr(label), verdict(tool[k], tr), " <span>%s</span>" % count(tool[k], tr) if count(tool[k]) else "")
                    for k, label in (("two_folders", "Two folders"), ("same_folder", "Same folder")))
    more = ""
    if beside:
        said = "%(wrong)d of %(beside)d other pairs went wrong" if wrong else "%(beside)d other pairs tried" if beside > 1 else "%(beside)d other pair tried"
        more = '%s<a href="%s"%s>%s</a>' % (tr.space, url, tr.abroad(there), tr(said) % {"wrong": wrong, "beside": beside})
    return ('<tr data-two="%s" data-same="%s" data-q="%s"><th scope="row"><a href="%s"%s>%s</a> <code>%s</code></th>%s<td data-l="%s">%s%s</td></tr>'
            % (tool["two_folders"]["verdict"], tool["same_folder"]["verdict"], html.escape(" ".join(dict.fromkeys(plain(" ".join(words)).lower().split()))), url,
               tr.abroad(there), html.escape(tr(tool["tool"], False)), html.escape(tr(tool["command"], False), quote=False), cells, tr("What to do"),
               text(tr(tool["do"])), more))


BLOCK = "p|li|h2|h3|label|option|th"


def translated(body, tr):
    """overview.html in another language: the content of each paragraph, list item, heading and label is one text."""
    def one(m):
        link = re.fullmatch(r'(<a href="#[\w-]+">)(.*)(</a>)', m.group(3))
        inside = link.group(1) + tr(link.group(2)) + link.group(3) if link else tr(m.group(3))
        return "<%s%s>%s</%s>" % (m.group(1), m.group(2), inside, m.group(1))

    def address(m):
        slug = m.group(1)
        return 'href="%s%s"%s' % (tr.family(slug), m.group(2), tr.abroad(tr.here(slug)))
    body = re.sub(r"<(%s)\b([^>]*)>((?:(?!<(?:%s)\b).)+?)</\1>" % (BLOCK, BLOCK), one, body)
    body = re.sub(r'(data-text=")(.*?)(")', lambda m: m.group(1) + html.escape(tr(html.unescape(m.group(2)))) + m.group(3), body)
    return re.sub(r'href="%s([\w-]+)/(.*?)"' % PATH, address, body).replace('href="/loadcap/"', 'href="%s"' % tr.home)


def overview(families, tr=ENGLISH, versions=()):
    page = (DATA / "overview.html").read_text(encoding="utf-8")
    meta, body, script = re.fullmatch(r"<!--(.*?)-->\s*(.*?)\s*(<script>.*</script>)\s*", page, re.S).groups()
    meta = json.loads(meta)
    answer = [tr(a) for a in meta["answer"]]
    if tr.texts is not None:
        body = translated(body, tr)
        answer.append(tr("The pages behind the table are translated for %(names)s. The others are in English.")
                      % {"names": tr.semicolon.join(f["name"] for f in families if f["slug"] in TRANSLATED)})
    n = tally(families)
    table = []
    for f in families:
        there = tr.here(f["slug"])
        table.append('<tbody>\n<tr class="fam"><th colspan="4" scope="rowgroup"><a href="%s"%s>%s</a>%s</th></tr>\n%s\n</tbody>'
                     % (tr.family(f["slug"]), tr.abroad(there), html.escape(f["name"]), "" if there else tr(" (in English)"), "\n".join(row(f, t, tr) for t in f["tools"])))
    measured = [c for f in families for t in f["tools"] for c in cases(t) if c.get("rounds")]
    values = {"TABLE": "\n".join(table), "ROWS": sum(len(f["tools"]) for f in families), "PAIRS": len(measured),
              "WORDS": "\n".join('<li><b class="v %s">%s</b> %s</li>' % (k, tr(w), tr(what)) for k, (w, what) in VERDICTS.items())}
    for where, short_name in (("two_folders", "TWO"), ("same_folder", "SAME")):
        known = sum(v for k, v in n[where].items() if k != "unknown")
        values.update({short_name + "_KNOWN": known, short_name + "_FINE": n[where]["safe"] + n[where]["waits"] + n[where]["slower"],
                       short_name + "_FAILS": n[where]["breaks"], short_name + "_WRONG": n[where]["wrong-result"]})
    for key, value in values.items():
        body = body.replace("{{%s}}" % key, str(value))
    left = re.findall(r"\{\{.*?\}\}", body)
    if left:
        raise ValueError("overview.html: nothing to put in for %s" % left)
    end = "</section>\n</div>\n</div>"
    if not body.endswith(end):
        raise ValueError("overview.html: must end with %r before its script" % end)
    body = body[:-len(end)] + end.replace("\n", also(tr, PATH, versions) + "\n", 1)
    updated = max([meta["updated"]] + [f["updated"] for f in families])
    return shell(PATH, meta["title"], meta["heading"], meta["description"], meta["published"], updated,
                 head(tr(meta["heading"]), [a.replace("{{ROWS}}", str(values["ROWS"])) for a in answer]) + "\n" + body, script + "\n", tr, versions)


MADE = r"<loc>%s/loadcap/(?:[\w-]+/)?%s" % (re.escape(ROOT), PATH[len("/loadcap/"):])       # in any language


def sitemap(families, pages):
    old = (SITE / "sitemap.xml").read_text(encoding="utf-8")
    kept = [line for line in old.split("\n") if not re.search(MADE, line)]
    dates = {url: re.search(r'"dateModified": "(.*?)"', page).group(1) for url, page in pages.items()}
    at = next(i for i, line in enumerate(kept) if "</urlset>" in line)
    return "\n".join(kept[:at] + ["  <url><loc>%s%s</loc><lastmod>%s</lastmod></url>" % (ROOT, url, dates[url]) for url in pages] + kept[at:])


def files():
    """{path below site/: text} of everything this script writes."""
    families = load()
    wrong = problems(families)
    if wrong:
        raise ValueError("\n".join(wrong))
    tongues = languages()
    versions = [ENGLISH] + tongues if tongues else []
    pages = {PATH: overview(families, ENGLISH, versions)}
    pages.update({PATH + f["slug"] + "/": family_page(f, ENGLISH, versions if f["slug"] in TRANSLATED else ()) for f in families})
    for tr in tongues:
        pages[tr.path] = overview(families, tr, versions)
        pages.update({tr.family(f["slug"]): family_page(f, tr, versions) for f in families if f["slug"] in TRANSLATED})
    out = {url[len("/loadcap/"):] + "index.html": page for url, page in pages.items()}
    return dict(out, **{"sitemap.xml": sitemap(families, pages)})


def stale():
    """Paths below site/ that are missing or out of date; pages of a family that is gone, too."""
    made = files()
    out = [name for name, page in made.items() if not (SITE / name).is_file() or (SITE / name).read_text(encoding="utf-8") != page]
    return out + [p.relative_to(SITE).as_posix() + " (no longer made, delete it)"
                  for p in sorted([*(SITE / "run-two-at-once").rglob("*.html"), *SITE.glob("*/run-two-at-once/**/*.html")]) if p.relative_to(SITE).as_posix() not in made]


def untranslated():
    """[(language, English text without a translation)], and [(language, English text that no page has any more)]"""
    families, missing, unused = load(), [], []
    for tr in languages():
        for s in ("Unclear", "Not run by us.", "It comes from %(program)s.", "%(beside)d other pair tried"):      # not needed on every day
            tr(s)
        overview(families, tr)
        for f in families:
            if f["slug"] in TRANSLATED:
                family_page(f, tr)
        missing += [(tr.name, s) for s in tr.missing]
        unused += [(tr.name, s) for s in tr.texts if s not in tr.used]
    return missing, unused


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    try:
        old, made = stale(), files()
    except ValueError as e:
        sys.exit("ERROR " + str(e).replace("\n", "\nERROR "))
    for name in old:
        if args.check or name not in made:
            print("out of date: site/" + name)
        else:
            (SITE / name).parent.mkdir(parents=True, exist_ok=True)
            (SITE / name).write_text(made[name], encoding="utf-8")
            print("wrote site/" + name)
    for what, texts in zip(("not translated, so it stands there in English", "translated, but no longer on a page"), untranslated()):
        for name, english in texts:
            print("note: %s.json: %s: %r" % (name, what, english))
    sys.exit(bool(args.check and old))


if __name__ == "__main__":
    main()
