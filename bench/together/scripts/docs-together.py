#!/usr/bin/env python3
"""What happens when two builds with Sphinx, MkDocs, Docusaurus or VitePress run at the same time?

    python3 docs-together.py --list
    python3 docs-together.py sphinx-same-folder vitepress-same-folder --rounds 10
    python3 docs-together.py --all --json results.jsonl

Installs them from npm and PyPI into a new temporary folder and deletes only that. No browser is started. Needs node, npm and uv. Uses the ports 8841 to 8849.
"""
import json
import os
import re
import sys

from pairs import A, B, BASE, ENV, HOME, Build, Run, alone, case, change, clone, get, main, npm, read, serve, tree, write

ENV.update(UV_CACHE_DIR=HOME + "/uv", SOURCE_DATE_EPOCH="1767225600", CI="1", DOCUSAURUS_TELEMETRY="false")
SPHINX, MKDOCS, SAURUS, PRESS, BIN = BASE + "/sphinx", BASE + "/mkdocs", BASE + "/saurus", BASE + "/press", BASE + "/venv/bin"
BUILDS, PAGES = {}, 60


def text(i):
    return "\n\n".join("Word%d is about the shop, shelf %d and `code%d`." % (i * 7 + k, k, k) for k in range(12)) + "\n"


def wanted(name):
    """Install only what the cases asked for need."""
    return "--all" in sys.argv or any(a.startswith(name) for a in sys.argv[1:])


def prepare():
    if wanted("sphinx") or wanted("mkdocs"):
        alone(["uv", "venv", "--quiet", "--python", sys.executable, BASE + "/venv"])
        alone(["uv", "pip", "install", "--quiet", "--python", BIN + "/python", "sphinx", "mkdocs", "mkdocs-material"], limit=600)
        print("# " + ", ".join(l for l in alone(["uv", "pip", "freeze", "--python", BIN + "/python"]).out.split() if l.split("==")[0] in ("sphinx", "mkdocs", "mkdocs-material")), flush=True)
    if wanted("sphinx"):
        write(SPHINX + "/docs/conf.py", "project = 'shop'\nextensions = ['sphinx.ext.autodoc', 'sphinx.ext.doctest']\nhtml_last_updated_fmt = None\n")
        write(SPHINX + "/docs/index.rst", "Shop\n====\n\n.. toctree::\n\n" + "".join("   page%d\n" % i for i in range(PAGES)))
        for i in range(PAGES):
            write(SPHINX + "/docs/page%d.rst" % i, "Page %d\n=======\n\n.. _label%d:\n\nPart\n----\n\n>>> %d + 1\n%d\n\nSee :ref:`label%d`.\n\n%s" % (i, i, i, i + 1, (i + 1) % PAGES, text(i).replace("`", "``")))
        write(SPHINX + "/node_modules/.keep", "")
        BUILDS["sphinx"] = Build(SPHINX, [BIN + "/sphinx-build", "-M", "html", "docs", "docs/_build"], "docs/_build/html")
    if wanted("mkdocs"):
        write(MKDOCS + "/mkdocs.yml", "site_name: shop\nsite_url: http://127.0.0.1/\ntheme: material\nplugins: [search]\n")
        for i in range(PAGES):
            write(MKDOCS + "/docs/%s.md" % (i and "page%d" % i or "index"), "# Page %d\n\n[next](page%d.md)\n\n%s" % (i, i % (PAGES - 1) + 1, text(i)))
        write(MKDOCS + "/node_modules/.keep", "")
        BUILDS["mkdocs"] = Build(MKDOCS, [BIN + "/mkdocs", "build"], "site")
    if wanted("docusaurus"):
        npm(SAURUS, "@docusaurus/core", "@docusaurus/preset-classic", "react", "react-dom", type=None)
        write(SAURUS + "/docusaurus.config.js", "module.exports = { title: 'shop', url: 'https://example.org', baseUrl: '/', onBrokenLinks: 'throw',\n"
              "  presets: [['classic', { docs: { routeBasePath: '/' }, blog: false }]] };\n")
        for i in range(PAGES):
            write(SAURUS + "/docs/%s.md" % (i and "page%d" % i or "index"), "---\nslug: /%s\n---\n\n# Page %d\n\n[next](/page%d)\n\n%s" % (i and "page%d" % i or "", i, i % (PAGES - 1) + 1, text(i)))
        BUILDS["docusaurus"] = Build(SAURUS, "npx docusaurus build", "build")
    if wanted("vitepress"):
        npm(PRESS, "vitepress")
        write(PRESS + "/docs/.vitepress/config.mjs", "export default { title: 'shop', themeConfig: { search: { provider: 'local' } } };\n")
        for i in range(PAGES):
            write(PRESS + "/docs/%s.md" % (i and "page%d" % i or "index"), "# Page %d\n\n[next](./page%d.md)\n\n%s" % (i, i % (PAGES - 1) + 1, text(i)))
        BUILDS["vitepress"] = Build(PRESS, "npx vitepress build docs", "docs/.vitepress/dist")


def add(name, what):
    def two_folders(r):
        BUILDS[name].play(r, (A, B))

    def same_folder(r):
        BUILDS[name].play(r, (A, A))
    for f, says in ((two_folders, "%s in two folders"), (same_folder, "%s twice in one folder")):
        f.__name__, f.__doc__ = "%s_%s" % (name, f.__name__), says % what
        case(f)


for _name, _what in (("sphinx", "sphinx-build"), ("mkdocs", "mkdocs build"), ("docusaurus", "docusaurus build"), ("vitepress", "vitepress build")):
    add(_name, _what)


def own_output(r, name, outs, *commands):
    clone(BUILDS[name].project, A)
    runs = [BUILDS[name].run(A) for _ in commands]
    for one, cmd in zip(runs, commands):
        one.cmd = cmd
    r.two(*runs)
    if r.damaged:
        BUILDS[name].spoil(A, outs[1])
    for out in outs:
        BUILDS[name].check(r, A, out)


@case
def sphinx_same_folder_own_output(r):
    """sphinx-build twice in one folder, each with a build folder of its own"""
    own_output(r, "sphinx", ("out-1/html", "out-2/html"), *([BIN + "/sphinx-build", "-M", "html", "docs", o] for o in ("out-1", "out-2")))


@case
def mkdocs_same_folder_own_output(r):
    """mkdocs build twice in one folder, each with its own --site-dir"""
    own_output(r, "mkdocs", ("out-1", "out-2"), *([BIN + "/mkdocs", "build", "--site-dir", o] for o in ("out-1", "out-2")))


@case
def docusaurus_same_folder_own_output(r):
    """docusaurus build twice in one folder, each with its own --out-dir"""
    own_output(r, "docusaurus", ("out-1", "out-2"), *(["npx", "docusaurus", "build", "--out-dir", o] for o in ("out-1", "out-2")))


@case
def vitepress_same_folder_own_output(r):
    """vitepress build twice in one folder, each with its own --outDir"""
    own_output(r, "vitepress", ("out-1", "out-2"), *(["npx", "vitepress", "build", "docs", "--outDir", BASE + "/a/" + o] for o in ("out-1", "out-2")))


def searchable():
    """How many pages the search finds."""
    index = re.match(r"Search\.setIndex\((.*)\)$", read(A + "/docs/_build/html/searchindex.js"), re.S)
    return len(json.loads(index.group(1))["docnames"]) if index else 0


@case
def sphinx_search_after_two_builds(r):
    """sphinx-build twice in one new folder: does the search know every page, and if not, does another build repair it?"""
    clone(SPHINX, A)
    r.two(BUILDS["sphinx"].run(A), BUILDS["sphinx"].run(A), exits=False)
    if r.damaged:
        os.unlink(A + "/docs/_build/html/searchindex.js")
    quiet, found = not any(x.code for x in r.runs), searchable()
    r.bad("both report success, and pages are missing in the search", quiet and found != PAGES + 1)
    r.note("one of the two failed", not quiet)
    if quiet and found != PAGES + 1:
        r.note("the search knew %d of %d pages" % (found, PAGES + 1))
        BUILDS["sphinx"].run(A).work()
        r.note("another build did not repair it", searchable() != PAGES + 1)
        Run([BIN + "/sphinx-build", "-M", "html", "docs", "docs/_build", "-E"], A).work()
        r.note("a build with -E did", searchable() == PAGES + 1)


@case
def sphinx_html_beside_doctest(r):
    """make html beside make doctest: two builders, one doctrees folder"""
    clone(SPHINX, A)
    second = Run([BIN + "/sphinx-build", "-M", "doctest", "docs", "docs/_build"], A)
    r.two(BUILDS["sphinx"].run(A), second)
    if r.damaged:
        BUILDS["sphinx"].spoil(A)
    BUILDS["sphinx"].check(r, A)
    r.bad("not all doctests ran", "%d tests" % PAGES not in second.out)


@case
def sphinx_after_an_edit(r):
    """sphinx-build twice in one folder that was built before; two pages changed. Are both changes in the pages, also after another build?"""
    clone(SPHINX, A)
    BUILDS["sphinx"].run(A).work()
    for i in (3, 40):
        change(A + "/docs/page%d.rst" % i, "is about the shop", "is about the market")
    r.two(BUILDS["sphinx"].run(A), BUILDS["sphinx"].run(A))
    BUILDS["sphinx"].run(A).work()
    if r.damaged:
        change(A + "/docs/_build/html/page40.html", "is about the market", "is about the shop")
    for i in (3, 40):
        r.bad("a change is not on the page", "market" not in open(A + "/docs/_build/html/page%d.html" % i).read())
    r.bad("pages are missing", len([p for p in tree(A + "/docs/_build/html") if p.startswith("page")]) != PAGES)


@case
def mkdocs_serve_same_port(r):
    """mkdocs serve in two folders, the same port (as with the default 8000)"""
    clone(MKDOCS, A, B)
    for f in (A, B):
        change(f + "/mkdocs.yml", "site_name: shop", "site_name: mine-" + os.path.basename(f))
    serve(r, (A, B), [[BIN + "/mkdocs", "serve", "-a", "127.0.0.1:8841"]] * 2, r"Serving on http://127\.0\.0\.1:(\d+)", lambda url, f: "mine-" + os.path.basename(f) in (get(url + "/", 20) or ""))


@case
def mkdocs_serve_beside_build(r):
    """mkdocs build beside mkdocs serve in one folder"""
    clone(MKDOCS, A)
    servers = serve(r, (A,), [[BIN + "/mkdocs", "serve", "-a", "127.0.0.1:8841"]], r"Serving on http://127\.0\.0\.1:(\d+)", lambda url, f: "Page 0" in (get(url + "/", 20) or "") and not r.damaged)
    one = BUILDS["mkdocs"].run(A)
    one.work()
    r.runs.append(one)
    r.bad("the build failed", bool(one.code))
    BUILDS["mkdocs"].check(r, A)
    r.bad("the server no longer shows the page", bool(servers) and "Page 0" not in (get("http://127.0.0.1:8841/", 5) or ""))


@case
def vitepress_dev_same_port(r):
    """vitepress dev in two folders, the same port"""
    clone(PRESS, A, B)
    for f in (A, B):
        change(f + "/docs/page3.md", "is about the shop", "is about mine-" + os.path.basename(f))
    serve(r, (A, B), ["npx vitepress dev docs --host 127.0.0.1 --port 8842"] * 2, r"Local: +http://127\.0\.0\.1:(\d+)", lambda url, f: "mine-" + os.path.basename(f) in (get(url + "/page3.md", 20) or ""))


@case
def vitepress_dev_beside_build(r):
    """vitepress build beside vitepress dev in one folder"""
    clone(PRESS, A)
    servers = serve(r, (A,), ["npx vitepress dev docs --host 127.0.0.1 --port 8842"], r"Local: +http://127\.0\.0\.1:(\d+)", lambda url, f: "shop" in (get(url + "/page3.md", 20) or "") and not r.damaged)
    one = BUILDS["vitepress"].run(A)
    one.work()
    r.runs.append(one)
    r.bad("the build failed", bool(one.code))
    BUILDS["vitepress"].check(r, A)
    r.bad("the server no longer shows the page", bool(servers) and "Page 3" not in (get("http://127.0.0.1:8842/page3.md", 5) or ""))


if __name__ == "__main__":
    main(__doc__, step=0.2, prepare=prepare)
