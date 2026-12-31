#!/usr/bin/env python3
"""The pages "Can I run two at once?" (site/run-two-at-once/), made from the measurements in bench/together/ (standard library only).

    python scripts/together.py            # after a change in bench/together/*.json: writes the pages and their lines in the sitemap
    python scripts/together.py --check    # says what is wrong or out of date (scripts/check_site.py does the same)

Every page there is written by this script, so don't edit them by hand. bench/together/README.md explains the fields.
"""
import argparse
import html
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATA, SITE = REPO / "bench" / "together", REPO / "site"
ROOT, PATH = "https://ibrahem-al.github.io", "/loadcap/run-two-at-once/"
SOURCE = "https://github.com/Ibrahem-al/loadcap/blob/main/bench/together/"
IMAGE = ROOT + PATH + "og.png"

# the order of the families in the table, and of what goes wrong
FAMILIES = ["npm-pnpm-yarn-bun", "vite-next-webpack", "jest-vitest-mocha", "playwright-puppeteer-cypress", "tsc-eslint-turbo-nx",
            "storybook-angular", "uv-pip-pytest-poetry", "docker-build-compose", "cargo-nextest-sccache", "go-golangci-lint", "gradle-maven-sbt",
            "flutter-dart", "make-ninja-cmake-bazel", "swift-build-swiftlint", "dotnet-nuget", "rails-laravel", "bundler-composer-mix-deno-zig",
            "postgres-sqlite-redis-django-prisma", "git-hooks-lfs", "terraform-helm-ansible"]
VERDICTS = {
    "safe": ("Works", "no failed command and no wrong result in our rounds"),
    "waits": ("Waits", "the second one waits for the first, then goes on"),
    "slower": ("Slower", "right, but some of the work is done again"),
    "breaks": ("Fails", "a command fails, or stops because the other one runs"),
    "wrong-result": ("Wrong result", "the commands report success, and something is lost, mixed up or left over"),
    "unknown": ("Not measured", "we did not try it, or the trial could not tell"),
}
BAD = ("breaks", "wrong-result")
NEEDED = ("tool", "version", "command", "do", "two_folders", "same_folder", "system")


def load():
    out = []
    for slug in FAMILIES:
        family = json.loads((DATA / (slug + ".json")).read_text(encoding="utf-8"))
        out.append(dict(family, slug=slug))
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


def count(case):
    if case.get("rounds") is None:
        return ""
    return "%s of %d rounds bad" % (case["bad"] or "none", case["rounds"])


def verdict(case):
    word = VERDICTS[case["verdict"]][0]
    if case["verdict"] == "unknown" and case.get("rounds"):
        word = "Unclear"
    return '<b class="v %s">%s</b>' % (case["verdict"], word)


def others(tool):
    beside = [c for c in tool.get("beside", []) if c["verdict"] != "unknown"]
    return sum(c["verdict"] in BAD for c in beside), len(beside)


def plain(s):
    return re.sub(r"[`\s]+", " ", s).strip()


# ---------------------------------------------------------------- pages
def shell(url, title, heading, description, published, updated, body, script=""):
    home = (SITE / "index.html").read_text(encoding="utf-8")
    header, footer = (re.search(r"<%s\b.*?</%s>" % (t, t), home, re.S).group(0) for t in ("header", "footer"))
    data = {"@context": "https://schema.org", "@type": "TechArticle", "headline": heading, "description": description, "url": ROOT + url,
            "image": IMAGE, "datePublished": published, "dateModified": updated, "inLanguage": "en",
            "author": {"@type": "Person", "name": "Ibrahem-al", "url": "https://github.com/Ibrahem-al"}}
    t, d = html.escape(title), html.escape(description)
    return """<!doctype html>
<!-- made by scripts/together.py from bench/together/: change it there -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(t)s</title>
<meta name="description" content="%(d)s">
<link rel="canonical" href="%(url)s">
<meta property="og:url" content="%(url)s">
<meta property="og:type" content="article">
<meta property="og:site_name" content="loadcap">
<meta property="og:title" content="%(t)s">
<meta property="og:description" content="%(d)s">
<meta property="og:image" content="%(image)s">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Can I run two of these at the same time? Measured for npm, cargo, pytest, git and more: works, waits, fails or a wrong result.">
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
<a class="skip" href="#main">Skip to content</a>
%(header)s
<main id="main" class="page"><article>
%(body)s
</article></main>
%(footer)s
%(script)s</body>
</html>
""" % {"t": t, "d": d, "url": ROOT + url, "image": IMAGE, "ld": json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/"),
       "header": header, "footer": footer, "body": body, "script": script}


def head(heading, answer):
    return ('<div class="head"><div class="wrap">\n<h1>%s</h1>\n<div class="answer">\n%s\n</div>\n</div></div>'
            % (html.escape(heading), "\n".join("<p>%s</p>" % text(p) for p in answer)))


def toc(entries):
    return ('<nav class="toc" aria-labelledby="toc-h">\n<h2 id="toc-h">On this page</h2>\n<ul>\n%s\n</ul>\n</nav>'
            % "\n".join('<li><a href="#%s">%s</a></li>' % (i, html.escape(name)) for i, name in entries))


def section(tool):
    """One tool: what to do first, then what happened, the messages, what helped, and what we only read."""
    a = anchor(tool["tool"])
    out = ['<h2 id="%s">%s</h2>' % (a, html.escape(tool["tool"])),
           '<p class="meta"><code>%s</code>, version %s</p>' % (html.escape(tool["command"], quote=False), text(tool["version"])),
           "<p><strong>What to do.</strong> %s</p>" % text(tool["do"]),
           '<div class="tablewrap"><table class="pairs">',
           '<thead><tr><th scope="col">Twice at once</th><th scope="col">Verdict</th><th scope="col">What happened</th></tr></thead>', "<tbody>"]
    for name, case in [("In two folders", tool["two_folders"]), ("In the same folder", tool["same_folder"])] + [
            ("Beside it: " + c["with"], c) for c in tool.get("beside", [])]:
        n = count(case)
        out.append('<tr><th scope="row">%s</th><td data-l="Verdict">%s%s</td><td>%s</td></tr>'
                   % (text(name), verdict(case), " <span>%s</span>" % n if n else "", text(case["says"])))
    out += ["</tbody></table></div>"]
    if tool.get("messages"):
        out.append("<h3>%s</h3>" % ("The message" if len(tool["messages"]) == 1 else "The messages"))
        if tool.get("message_from"):
            out.append("<p>It comes from %s.</p>" % text(tool["message_from"]))
        out += ['<pre class="says"><code>%s</code></pre>' % html.escape(m, quote=False) for m in tool["messages"]]
    elif tool.get("silent"):
        out.append("<p><strong>There is no message:</strong> %s.</p>" % text(tool["silent"]))
    if tool.get("tried"):
        out.append("<h3>What helped, tried by us</h3>\n<p>%s</p>" % text(tool["tried"]))
    more = []
    if tool.get("shares"):
        more.append("<p><strong>What two runs share:</strong> %s.</p>" % "; ".join(text(s) for s in tool["shares"]))
    if tool.get("read"):
        more.append("<p><strong>Only read, or not tried:</strong></p>\n<ul>\n%s\n</ul>" % "\n".join("<li>%s</li>" % text(r) for r in tool["read"]))
    if tool.get("notes"):
        more.append("<p><strong>About the measurement:</strong> %s</p>" % " ".join(text(n) for n in tool["notes"]))
    if tool.get("again"):
        more.append("<p><strong>Tried a second time:</strong> %s</p>" % text(tool["again"]))
    if tool.get("docs"):
        more.append("<p><strong>Documentation and source:</strong> %s.</p>"
                    % ", ".join('<a href="%s">%s</a>' % (html.escape(u), html.escape(short(u))) for u in tool["docs"]))
    where = "Measured on %s." % text(tool["system"]) if tool.get("scripts") else "Not run by us."
    if tool.get("scripts"):
        where += " Run it again: %s." % ", ".join('<a href="%s">%s</a>' % (SOURCE + s, html.escape(s.split("/")[-1])) for s in tool["scripts"])
    more.append("<p>%s</p>" % where)
    out.append('<details>\n<summary>Details, limits and sources</summary>\n%s\n</details>' % "\n".join(more))
    return "\n".join(out)


def family_page(family):
    entries = [(anchor(t["tool"]), t["tool"]) for t in family["tools"]] + [("how-to-read", "How to read this"), ("where-loadcap-fits", "Where loadcap fits")]
    related = family.get("related", [])
    titles = {slug: re.search(r"<h1>(.*?)</h1>", (SITE / slug / "index.html").read_text(encoding="utf-8")).group(1) for slug in related}
    text_ = [section(t) for t in family["tools"]]
    text_.append("""<h2 id="how-to-read">How to read this</h2>
<p>Each round started two commands at the same moment or shortly after each other, on %(machine)s, with small projects. We compared exit codes and results with a run alone. “None of 10 rounds bad” means that we didn’t see it fail. It is no promise: a fault that shows in one of ten pairs stays hidden in 10 rounds one time in three. Nothing here was tried on %(elsewhere)s.</p>
<p><a href="%(path)s">All tools in one table</a>, with <a href="%(path)s#how-we-measured">how we measured and what we didn’t</a>. The numbers of this page are in <a href="%(source)s%(slug)s.json">%(slug)s.json</a>. If one is wrong, or your version behaves differently, <a href="%(source)sREADME.md">change it there</a>.</p>"""
                 % {"path": PATH, "source": SOURCE, "slug": family["slug"], "machine": html.escape(family.get("machine", "one Mac that was busy with other work")),
                    "elsewhere": html.escape(family.get("elsewhere", "Linux or Windows"))})
    if related:
        text_.append("<p>More on this: %s.</p>" % ", ".join('<a href="/loadcap/%s/">%s</a>' % (s, titles[s]) for s in related))
    text_.append("""<section class="with">
<h2 id="where-loadcap-fits">Where loadcap fits</h2>
<p>Mostly you don’t need it here: a folder, a port or an output of its own solves the problem. If two commands must share a folder, <a href="%s#loadcap">loadcap can make them take turns</a>, and so can a lock file. It doesn’t know what a tool shares, and it can’t hold back a command that was started without it.</p>
</section>""" % PATH)
    body = "%s\n<div class=\"wrap cols\">\n%s\n<div class=\"text\">\n%s\n</div>\n</div>" % (
        head(family["heading"], family["answer"]), toc(entries), "\n\n".join(text_))
    return shell(PATH + family["slug"] + "/", family["title"], family["heading"], family["description"], family["published"], family["updated"], body)


def tally(families):
    """How the entries came out: {"two_folders": {"safe": 40, ...}, "same_folder": {...}}"""
    out = {}
    for where in ("two_folders", "same_folder"):
        out[where] = {v: 0 for v in VERDICTS}
        for family in families:
            for tool in family["tools"]:
                out[where][tool[where]["verdict"]] += 1
    return out


def row(family, tool):
    url = "%s%s/#%s" % (PATH, family["slug"], anchor(tool["tool"]))
    wrong, beside = others(tool)
    words = [tool["tool"], tool["command"], family["name"], tool["do"]] + tool.get("messages", []) + tool.get("shares", []) + [
        c.get("with", "") + " " + c["says"] for c in cases(tool)]
    cells = "".join('<td data-l="%s">%s%s</td>' % (label, verdict(tool[k]), " <span>%s</span>" % count(tool[k]) if count(tool[k]) else "")
                    for k, label in (("two_folders", "Two folders"), ("same_folder", "Same folder")))
    more = ""
    if beside:
        more = ' <a href="%s">%s</a>' % (url, "%d of %d other pairs went wrong" % (wrong, beside) if wrong else "%d other pair%s tried" % (beside, "s" * (beside > 1)))
    return ('<tr data-two="%s" data-same="%s" data-q="%s"><th scope="row"><a href="%s">%s</a> <code>%s</code></th>%s<td data-l="What to do">%s%s</td></tr>'
            % (tool["two_folders"]["verdict"], tool["same_folder"]["verdict"], html.escape(" ".join(dict.fromkeys(plain(" ".join(words)).lower().split()))), url,
               html.escape(tool["tool"]), html.escape(tool["command"], quote=False), cells, text(tool["do"]), more))


def overview(families):
    page = (DATA / "overview.html").read_text(encoding="utf-8")
    meta, body, script = re.fullmatch(r"<!--(.*?)-->\s*(.*?)\s*(<script>.*</script>)\s*", page, re.S).groups()
    meta = json.loads(meta)
    n = tally(families)
    table = []
    for f in families:
        table.append('<tbody>\n<tr class="fam"><th colspan="4" scope="rowgroup"><a href="%s%s/">%s</a></th></tr>\n%s\n</tbody>'
                     % (PATH, f["slug"], html.escape(f["name"]), "\n".join(row(f, t) for t in f["tools"])))
    measured = [c for f in families for t in f["tools"] for c in cases(t) if c.get("rounds")]
    values = {"TABLE": "\n".join(table), "ROWS": sum(len(f["tools"]) for f in families), "PAIRS": len(measured),
              "WORDS": "\n".join('<li><b class="v %s">%s</b> %s</li>' % (k, w, what) for k, (w, what) in VERDICTS.items())}
    for where, short_name in (("two_folders", "TWO"), ("same_folder", "SAME")):
        known = sum(v for k, v in n[where].items() if k != "unknown")
        values.update({short_name + "_KNOWN": known, short_name + "_FINE": n[where]["safe"] + n[where]["waits"] + n[where]["slower"],
                       short_name + "_FAILS": n[where]["breaks"], short_name + "_WRONG": n[where]["wrong-result"]})
    for key, value in values.items():
        body = body.replace("{{%s}}" % key, str(value))
    left = re.findall(r"\{\{.*?\}\}", body)
    if left:
        raise ValueError("overview.html: nothing to put in for %s" % left)
    updated = max([meta["updated"]] + [f["updated"] for f in families])
    return shell(PATH, meta["title"], meta["heading"], meta["description"], meta["published"], updated,
                 head(meta["heading"], [a.replace("{{ROWS}}", str(values["ROWS"])) for a in meta["answer"]]) + "\n" + body, script + "\n")


def sitemap(families, pages):
    old = (SITE / "sitemap.xml").read_text(encoding="utf-8")
    kept = [line for line in old.split("\n") if "<loc>%s%s" % (ROOT, PATH) not in line]
    dates = {url: re.search(r'"dateModified": "(.*?)"', page).group(1) for url, page in pages.items()}
    at = next(i for i, line in enumerate(kept) if "</urlset>" in line)
    return "\n".join(kept[:at] + ["  <url><loc>%s%s</loc><lastmod>%s</lastmod></url>" % (ROOT, url, dates[url]) for url in pages] + kept[at:])


def files():
    """{path below site/: text} of everything this script writes."""
    families = load()
    wrong = problems(families)
    if wrong:
        raise ValueError("\n".join(wrong))
    pages = {PATH: overview(families)}
    pages.update({PATH + f["slug"] + "/": family_page(f) for f in families})
    out = {url[len("/loadcap/"):] + "index.html": page for url, page in pages.items()}
    return dict(out, **{"sitemap.xml": sitemap(families, pages)})


def stale():
    """Paths below site/ that are missing or out of date; pages of a family that is gone, too."""
    made = files()
    out = [name for name, page in made.items() if not (SITE / name).is_file() or (SITE / name).read_text(encoding="utf-8") != page]
    return out + [p.relative_to(SITE).as_posix() + " (no longer made, delete it)"
                  for p in sorted((SITE / "run-two-at-once").rglob("*.html")) if p.relative_to(SITE).as_posix() not in made]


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
    sys.exit(bool(args.check and old))


if __name__ == "__main__":
    main()
