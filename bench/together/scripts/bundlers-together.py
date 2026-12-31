#!/usr/bin/env python3
"""What happens when two builds with esbuild, Rollup, Rspack, Parcel or Tailwind CSS run at the same time?

    python3 bundlers-together.py --list
    python3 bundlers-together.py parcel-same-folder rspack-same-folder --rounds 10
    python3 bundlers-together.py --all --json results.jsonl

Installs them from npm into a new temporary folder and deletes only that. No browser is started. Needs node and npm. Uses the ports 8851 to 8859.
"""
import os
import shutil

from pairs import A, B, BASE, ENV, Build, case, change, clone, get, main, npm, serve, write

ENV.update(PARCEL_WORKERS="2", CI="1")
WEB, BUILDS = BASE + "/web", {}
MODULES = 400
COMMANDS = {"esbuild": "npx esbuild src/index.js src/admin.js --bundle --splitting --format=esm --minify --sourcemap --outdir=dist",
            "rollup": "npx rollup -i src/index.js -i src/admin.js -d dist -f es --sourcemap",
            "rspack": "npx rspack build",
            "parcel": "npx parcel build src/index.html src/admin.html --no-autoinstall",
            "tailwind": "npx @tailwindcss/cli -i src/app.css -o dist/app.css --minify"}


def prepare():
    npm(WEB, "esbuild", "rollup", "@rspack/core", "@rspack/cli", "@rspack/dev-server", "parcel", "tailwindcss", "@tailwindcss/cli",
        overrides={"@lezer/lr": "1.4.2"})                    # (Parcel 2.16.4 does not start with a newer one: "Undefined dialect json specified")
    for i in range(MODULES):
        write(WEB + "/src/lib/m%d.js" % i, "export const m%d = (x) => {\n  const parts = [%s];\n  return parts.map((p) => `${p}:${x}`).join('-');\n};\n"
              % (i, ", ".join("'part-%d-%d'" % (i, k) for k in range(20))))
        write(WEB + "/src/views/v%d.html" % i, '<div class="mt-[%dpx] p-%d text-red-%d00 hover:underline">v%d</div>\n' % (i, i % 90, i % 9 + 1, i))
    half = MODULES // 2
    for name, some in (("index", range(half + 50)), ("admin", range(half - 50, MODULES))):
        write(WEB + "/src/%s.js" % name, "".join("import { m%d } from './lib/m%d.js';\n" % (i, i) for i in some)
              + "document.body.append('shop %s', %s);\nimport('./late.js').then((l) => l.late());\n" % (name, ", ".join("m%d(1)" % i for i in some)))
        write(WEB + "/src/%s.html" % name, '<!doctype html><html><body><script type="module" src="./%s.js"></script></body></html>\n' % name)
    write(WEB + "/src/late.js", "export const late = () => document.body.append('late');\n")
    write(WEB + "/src/app.css", '@import "tailwindcss";\n@source "./views";\n')
    write(WEB + "/rspack.config.js", "export default { mode: 'production', entry: { index: './src/index.js', admin: './src/admin.js' }, output: { clean: true, filename: '[name].[contenthash].js' },\n"
          "  cache: { type: 'persistent' }, devServer: { host: '127.0.0.1', open: false } };\n")
    for name, cmd in COMMANDS.items():
        BUILDS[name] = Build(WEB, cmd, "dist", loose=name == "parcel")


def cached(name, r):
    """The second build finds the cache of an earlier one, and one file has changed since."""
    b = BUILDS[name]
    clone(WEB, A)
    b.run(A).work()
    change(A + "/src/late.js", "'late'", "'later'")
    shutil.rmtree(A + "/dist")
    r.two(b.run(A), b.run(A))
    if r.damaged:
        change(A + "/src/late.js", "'later'", "'too late'")
    text = "".join(open(os.path.join(d, n), errors="replace").read() for d, _, names in os.walk(A + "/dist") for n in names if n.endswith(".js"))
    late = "too late" if r.damaged else "later"
    r.bad("the change is not in the output", late not in text)


def add(name):
    def two_folders(r):
        BUILDS[name].play(r, (A, B))

    def same_folder(r):
        BUILDS[name].play(r, (A, A))
    for f, says in ((two_folders, "%s in two folders"), (same_folder, "%s twice in one folder")):
        f.__name__, f.__doc__ = "%s_%s" % (name, f.__name__), says % COMMANDS[name].split(" ")[1]
        case(f)


for _name in COMMANDS:
    add(_name)


@case
def esbuild_same_folder_no_splitting(r):
    """esbuild twice in one folder, two entry points that go into the same dist, one each"""
    clone(WEB, A)
    one = COMMANDS["esbuild"].replace(" --splitting", "")
    b = BUILDS["esbuild"]
    first, second = b.run(A), b.run(A)
    first.cmd, second.cmd = one.replace("src/admin.js ", "").split(), one.replace("src/index.js ", "").split()
    r.two(first, second)
    if r.damaged:
        os.unlink(A + "/dist/index.js")
    r.bad("files are missing", sorted(os.listdir(A + "/dist")) != ["admin.js", "admin.js.map", "index.js", "index.js.map"])


@case
def rspack_two_configurations(r):
    """rspack build twice in one folder, one entry each, both into dist with output.clean"""
    clone(WEB, A)
    for n, other in (("index", "admin"), ("admin", "index")):
        write(A + "/rspack.%s.js" % n, "import all from './rspack.config.js';\nexport default { ...all, name: '%s', entry: { %s: './src/%s.js' } };\n" % (n, n, n))
    first, second = BUILDS["rspack"].run(A), BUILDS["rspack"].run(A)
    first.cmd, second.cmd = first.cmd + ["-c", "rspack.index.js"], second.cmd + ["-c", "rspack.admin.js"]
    r.two(first, second)
    have = " ".join(os.listdir(A + "/dist"))
    r.bad("one of the two bundles is missing", "index." not in have or "admin." not in have)


@case
def rspack_with_cache(r):
    """rspack build twice in one folder with a cache from before and one changed file"""
    cached("rspack", r)


@case
def parcel_with_cache(r):
    """parcel build twice in one folder with a cache from before and one changed file"""
    cached("parcel", r)


@case
def parcel_same_folder_own_cache(r):
    """parcel build twice in one folder, each with its own --cache-dir and --dist-dir"""
    clone(WEB, A)
    b = BUILDS["parcel"]
    first, second = b.run(A), b.run(A)
    first.cmd, second.cmd = first.cmd + ["--cache-dir", ".cache-1", "--dist-dir", "dist-1"], second.cmd + ["--cache-dir", ".cache-2", "--dist-dir", "dist-2"]
    r.two(first, second)
    if r.damaged:
        b.spoil(A, "dist-2")
    for out in ("dist-1", "dist-2"):
        b.check(r, A, out)


def dev(r, command, folders, ports):
    clone(WEB, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/src/late.js", "'late'", "'late-%s'" % os.path.basename(f))
        write(f + "/public/index.html", "mine-%s" % os.path.basename(f))
        change(f + "/src/index.html", "<body>", "<body>mine-%s" % os.path.basename(f))
    serve(r, folders, [command % p for p in ports], r"http://(?:127\.0\.0\.1|localhost):(\d+)", lambda url, f: "mine-" + os.path.basename(f) in (get(url + "/", 20) or ""))


@case
def rspack_serve_same_port(r):
    """rspack dev in two folders, the same port"""
    dev(r, "npx rspack dev --port %d", (A, B), (8851, 8851))


@case
def rspack_serve_same_folder(r):
    """rspack dev twice in one folder, two ports"""
    dev(r, "npx rspack dev --port %d", (A, A), (8851, 8852))


@case
def parcel_serve_same_port(r):
    """parcel serve in two folders, the same port"""
    dev(r, "npx parcel serve src/index.html --no-autoinstall --host 127.0.0.1 --port %d", (A, B), (8851, 8851))


@case
def parcel_serve_same_folder(r):
    """parcel serve twice in one folder, two ports"""
    dev(r, "npx parcel serve src/index.html --no-autoinstall --host 127.0.0.1 --port %d", (A, A), (8851, 8852))


@case
def parcel_build_beside_serve(r):
    """parcel build beside parcel serve in one folder"""
    clone(WEB, A)
    b = BUILDS["parcel"]
    servers = serve(r, (A,), ["npx parcel serve src/index.html --no-autoinstall --host 127.0.0.1 --port 8851 --dist-dir dist-dev"], r"http://127\.0\.0\.1:(\d+)",
                    lambda url, f: "<script" in (get(url + "/", 20) or "") and not r.damaged)
    one = b.run(A)
    one.work()
    r.runs.append(one)
    r.bad("the build failed", bool(one.code))
    b.check(r, A)
    r.bad("the server ended", any(s.ended() for s, _ in servers))


if __name__ == "__main__":
    main(__doc__, step=0.1, prepare=prepare)
