#!/usr/bin/env python3
"""What happens when two Storybook or Angular commands run at the same time?

    python3 storybook-angular-together.py --list
    python3 storybook-angular-together.py storybook-build-same-folder ng-serve-same-port --rounds 10
    python3 storybook-angular-together.py --all --json results.jsonl

Installs Storybook (React, Vite) and Angular from npm into a new temporary folder and deletes only that. No browser is started.
Needs node and npm. Uses the ports 8881 to 8889.
"""
import glob
import hashlib
import json
import os
import re
import shutil

from pairs import A, B, BASE, ENV, HOME, Run, Server, alone, case, change, fresh, get, main, read, wipe, write

BOOK, NG = BASE + "/book", BASE + "/ng"
ENV.update(npm_config_cache=HOME + "/npm", STORYBOOK_DISABLE_TELEMETRY="1", NG_CLI_ANALYTICS="false", npm_config_update_notifier="false",
           npm_config_fund="false", npm_config_audit="false")


def prepare():
    print("# node %s" % alone("node --version").out.strip(), flush=True)
    write(BOOK + "/package.json", json.dumps({"name": "book", "private": True, "type": "module"}))
    alone("npm install --silent react react-dom vite storybook @storybook/react-vite @vitejs/plugin-react", BOOK, limit=900)
    write(BOOK + "/.storybook/main.js", "export default { stories: ['../src/*.stories.jsx'], framework: '@storybook/react-vite' };\n")
    write(BOOK + "/vite.config.js", "import react from '@vitejs/plugin-react';\nexport default { plugins: [react()] };\n")
    for i in range(30):
        write(BOOK + "/src/Button%d.jsx" % i, "export const Button%d = ({ label }) => <button>{label} %d</button>;\n" % (i, i))
        write(BOOK + "/src/Button%d.stories.jsx" % i, "import { Button%d } from './Button%d.jsx';\nexport default { title: 'Shop/Button%d', component: Button%d };\n"
              "export const Plain = { args: { label: 'buy' } };\nexport const Long = { args: { label: 'buy it now' } };\n" % (i, i, i, i))
    alone("npx storybook build --quiet", BOOK, limit=600)
    shutil.move(BOOK + "/storybook-static", BASE + "/book.expected")
    wipe(BOOK + "/node_modules/.cache")
    alone(["npx", "--yes", "@angular/cli@latest", "new", "ng", "--defaults", "--skip-git", "--skip-install", "--ai-config=none"], limit=600)
    alone("npm install --silent", NG, limit=900)
    alone("npx ng build", NG, limit=600)
    shutil.move(NG + "/dist", BASE + "/ng.expected")
    wipe(NG + "/.angular")
    have = {k: json.loads(read(p))["version"] for k, p in (("storybook", BOOK + "/node_modules/storybook/package.json"),
            ("vite", BOOK + "/node_modules/vite/package.json"), ("@angular/cli", NG + "/node_modules/@angular/cli/package.json"))}
    print("# %s" % have, flush=True)


def tree(folder, skip=()):
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            if n not in skip:
                with open(os.path.join(d, n), "rb") as f:
                    out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


def compare(r, want, have):
    r.bad("files are missing", bool(set(want) - set(have)))
    r.bad("files have other contents", any(have[k] != want[k] for k in set(want) & set(have)))
    r.note("there are more files than after one build", bool(set(have) - set(want)))


# ---------------------------------------------------------------- Storybook
def book(r, folders, *out):
    fresh(BOOK, *dict.fromkeys(folders))
    outs = out or ("storybook-static",) * 2
    r.two(*(Run(["npx", "storybook", "build", "--quiet", "-o", o], f) for f, o in zip(folders, outs)))
    if r.damaged:
        os.unlink(folders[1] + "/" + outs[1] + "/index.json")
    for f, o in zip(folders, outs):
        compare(r, tree(BASE + "/book.expected", ["project.json"]), tree(f + "/" + o, ["project.json"]))


@case
def storybook_build_two_folders(r):
    """storybook build in two folders"""
    book(r, (A, B))


@case
def storybook_build_same_folder(r):
    """storybook build twice in one folder"""
    book(r, (A, A))


@case
def storybook_build_same_folder_own_output(r):
    """the same, each with an output of its own (-o)"""
    book(r, (A, A), "out-1", "out-2")


def book_dev(r, folders, ports, *more):
    fresh(BOOK, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):                        # (so that an answer says whose it is)
        change(f + "/src/Button0.stories.jsx", "Shop/Button0", "Shop/Mine-" + os.path.basename(f))
    servers = []
    for f, port in zip(folders, ports):
        s = Server(["npx", "storybook", "dev", "-p", str(port)] + list(more), f, delay=r.delay if servers else 0)
        servers.append(s)
        if r.how != "together":
            check_book(r, s, f if not r.damaged else "/x")
            s.stop()
    if r.how == "together":
        for s, f, port in zip(servers, folders, ports):
            check_book(r, s, f, port)


def check_book(r, s, folder, wanted=None):
    up = s.says(r"Local: +http://[\w.]+:\d+", 90)
    r.bad("a server did not start", not up)
    port = int(re.search(r"Local: +http://[\w.]+:(\d+)", s.out).group(1)) if up else 0
    r.note("a server took another port than asked for", up and wanted and port != wanted)
    index = get("http://127.0.0.1:%d/index.json" % port, 20) if up else ""
    r.bad("the address on the screen shows the other folder's stories", up and "Shop/Mine-" + os.path.basename(folder) not in (index or ""))
    r.bad("not all stories are there", up and len(re.findall(r'"type":\s*"story"', index or "")) != 60)
    if r.wrong:
        r.runs.append(Text(s.out))


class Text:
    code = 1

    def __init__(self, out):
        self.out = out


@case
def storybook_dev_two_folders_same_port(r):
    """storybook dev in two folders, both with -p 8881 --ci (without --ci it asks a question)"""
    book_dev(r, (A, B), (8881, 8881), "--ci")


@case
def storybook_dev_two_folders_exact_port(r):
    """the same with --exact-port"""
    book_dev(r, (A, B), (8881, 8881), "--ci", "--exact-port")


@case
def storybook_dev_same_folder(r):
    """storybook dev twice in one folder, ports 8881 and 8882"""
    book_dev(r, (A, A), (8881, 8882), "--ci")


@case
def storybook_dev_beside_build(r):
    """storybook dev beside storybook build in one folder"""
    fresh(BOOK, A)
    change(A + "/src/Button0.stories.jsx", "Shop/Button0", "Shop/Mine-a")
    s = Server(["npx", "storybook", "dev", "--ci", "-p", "8881"], A)
    if r.how != "together":
        check_book(r, s, A)
        s.stop()
    b = Run(["npx", "storybook", "build", "--quiet"], A)
    b.work()
    r.runs.append(b)
    r.bad("the build failed", bool(b.code))
    if r.damaged:
        os.unlink(A + "/storybook-static/index.json")
    r.bad("not all stories are in the build", len(re.findall(r'"type":\s*"story"', read(A + "/storybook-static/index.json"))) != 60)
    if r.how == "together":
        check_book(r, s, A)


# ---------------------------------------------------------------- Angular
def ng(r, folders):
    fresh(NG, *dict.fromkeys(folders))
    r.two(*(Run("npx ng build", f) for f in folders))
    if r.damaged:
        os.unlink(glob.glob(folders[1] + "/dist/ng/browser/main-*.js")[0])
    for f in folders:
        compare(r, tree(BASE + "/ng.expected"), tree(f + "/dist"))


@case
def ng_build_two_folders(r):
    """ng build in two folders"""
    ng(r, (A, B))


@case
def ng_build_same_folder(r):
    """ng build twice in one folder"""
    ng(r, (A, A))


@case
def ng_build_other_configuration(r):
    """ng build beside ng build --configuration development in one folder: both write into dist/"""
    fresh(NG, A)
    dev = Run("npx ng build --configuration development", A)
    r.two(dev, Run("npx ng build", A)) if r.how == "together" else r.two(dev, Run("npx ng build", A))
    if r.damaged:
        os.unlink(glob.glob(A + "/dist/ng/browser/main-*.js")[0])
    want, have = tree(BASE + "/ng.expected"), tree(A + "/dist")
    r.bad("dist/ is neither the one build nor the other", want != have and (
        glob.glob(A + "/dist/ng/browser/main-*.js") != [] or not os.path.exists(A + "/dist/ng/browser/main.js")))


def ng_serve(r, folders, ports):
    fresh(NG, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/src/index.html", "<title>Ng</title>", "<title>Mine-%s</title>" % os.path.basename(f))
    servers = []
    for f, port in zip(folders, ports):
        s = Server(["npx", "ng", "serve", "--host", "127.0.0.1", "--port", str(port)], f, delay=r.delay if servers else 0)
        servers.append((s, f, port))
        if r.how != "together":
            check_ng(r, *servers.pop())
            s.stop()
    for one in servers:
        check_ng(r, *one)


def check_ng(r, s, folder, port):
    up = s.says(r"Local: +http://127\.0\.0\.1:\d+", 30)
    r.bad("a server did not start", not up)
    r.note("a server said that it did not start, and its process went on", not up and not s.ended())
    page = get("http://127.0.0.1:%d/" % port, 10) or ""
    r.bad("the port shows the other folder's app", up and "Mine-" + os.path.basename(folder if not r.damaged else "/x") not in page)
    r.bad("main.js is missing", up and "ɵ" not in (get("http://127.0.0.1:%d/main.js" % port, 10) or "") and "import" not in (get("http://127.0.0.1:%d/main.js" % port, 10) or ""))
    if r.wrong:
        r.runs.append(Text(s.out))


@case
def ng_serve_same_port(r):
    """ng serve in two folders with the same port (as with the default 4200)"""
    ng_serve(r, (A, B), (8885, 8885))


@case
def ng_serve_same_folder(r):
    """ng serve twice in one folder, ports 8885 and 8886"""
    ng_serve(r, (A, A), (8885, 8886))


@case
def ng_test_same_folder(r):
    """ng test twice in one folder"""
    fresh(NG, A)
    if r.damaged:
        write(A + "/src/app/extra.spec.ts", "it('fails', () => { throw new Error('spoiled'); });\n")
    r.two(Run("npx ng test --watch=false", A), Run("npx ng test --watch=false", A))
    for x in r.runs:
        r.bad("a run did not report its 2 tests", x.code == 0 and not re.search(r"Tests\s+2 passed", x.out))


if __name__ == "__main__":
    main(__doc__, step=0.4, prepare=prepare)
