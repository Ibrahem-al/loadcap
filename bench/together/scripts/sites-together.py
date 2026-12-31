#!/usr/bin/env python3
"""What happens when two builds or dev servers of Astro, Nuxt or SvelteKit run at the same time?

    python3 sites-together.py --list
    python3 sites-together.py nuxt-build-same-folder astro-dev-same-port --rounds 10
    python3 sites-together.py --all --json results.jsonl

Installs them from npm into a new temporary folder and deletes only that. No browser is started. Needs node and npm. Uses the ports 8861 to 8869.
"""
import os
import sys
import time

from pairs import A, B, BASE, ENV, SOCK, Build, Server, Text, case, change, clone, get, look, main, npm, serve, write

ENV.update(ASTRO_TELEMETRY_DISABLED="1", NUXT_TELEMETRY_DISABLED="1", CI="1", TMPDIR=SOCK)       # (Nuxt puts a socket there)
ASTRO, NUXT, KIT = BASE + "/astro", BASE + "/nuxt", BASE + "/kit"
PAGES = 25
BUILDS = {}


def wanted(name):
    """Install only what the cases asked for need."""
    return "--all" in sys.argv or any(a.startswith(name) for a in sys.argv[1:])


def prepare():
    if wanted("astro"):
        npm(ASTRO, "astro", scripts={"build": "astro build"})
        write(ASTRO + "/astro.config.mjs", "export default { site: 'https://example.org' };\n")
        for i in range(PAGES):
            write(ASTRO + "/src/pages/%s.astro" % (i and "page%d" % i or "index"), "---\nimport Card from '../components/Card.astro';\nconst n = %d;\n---\n<html><body><h1>shop page {n}</h1><Card n={n} />"
                  "<script>document.body.dataset.page = 'p%d';</script><style>h1 { margin: %dpx }</style></body></html>\n" % (i, i, i))
        write(ASTRO + "/src/components/Card.astro", "---\nconst { n } = Astro.props;\n---\n<p class=\"card\">card {n}</p><style>.card { color: teal }</style>\n")
        BUILDS["astro"] = Build(ASTRO, "npx astro build", "dist")
    if wanted("nuxt"):
        npm(NUXT, "nuxt", "vue", "vue-router")
        write(NUXT + "/nuxt.config.ts", "export default defineNuxtConfig({ compatibilityDate: '2026-12-01', devtools: { enabled: false }, buildId: 'fixed' })\n")
        write(NUXT + "/app/app.vue", "<template><NuxtPage /></template>\n")
        for i in range(PAGES):
            write(NUXT + "/app/pages/%s.vue" % (i and "page%d" % i or "index"), "<script setup>const n = ref(%d)</script>\n<template><h1 @click=\"n++\">shop page {{ n }}</h1></template>\n<style scoped>h1 { margin: %dpx }</style>\n" % (i, i))
        write(NUXT + "/server/api/hello.ts", "export default defineEventHandler(() => ({ hello: 'shop' }))\n")
        BUILDS["nuxt"] = Build(NUXT, "npx nuxt build", ".output")
    if wanted("kit"):
        npm(KIT, "@sveltejs/kit", "svelte", "vite", "@sveltejs/vite-plugin-svelte", "@sveltejs/adapter-static")
        write(KIT + "/vite.config.js", "import { sveltekit } from '@sveltejs/kit/vite';\nimport adapter from '@sveltejs/adapter-static';\nexport default { plugins: [sveltekit({ adapter: adapter(), version: { name: 'fixed' } })] };\n")
        write(KIT + "/src/app.html", "<!doctype html><html><head>%sveltekit.head%</head><body><div>%sveltekit.body%</div></body></html>\n")
        write(KIT + "/src/routes/+layout.js", "export const prerender = true;\n")
        write(KIT + "/src/routes/+layout.svelte", "<script>let { children } = $props();</script>\n<nav>" + "".join('<a href="/page%d">%d</a>' % (i, i) for i in range(1, PAGES)) + "</nav>{@render children()}\n")
        for i in range(PAGES):
            write(KIT + "/src/routes/%s+page.svelte" % (i and "page%d/" % i or ""), "<script>let n = $state(%d);</script>\n<button onclick={() => n++}>shop page {n}</button>\n<style>button { margin: %dpx }</style>\n" % (i, i))
        BUILDS["kit"] = Build(KIT, "npx vite build", "build")


@case
def astro_build_two_folders(r):
    """astro build in two folders"""
    BUILDS["astro"].play(r, (A, B))


@case
def astro_build_same_folder(r):
    """astro build twice in one folder"""
    BUILDS["astro"].play(r, (A, A))


@case
def nuxt_build_two_folders(r):
    """nuxt build in two folders"""
    BUILDS["nuxt"].play(r, (A, B))


@case
def nuxt_build_same_folder(r):
    """nuxt build twice in one folder"""
    BUILDS["nuxt"].play(r, (A, A))


@case
def kit_build_two_folders(r):
    """vite build of a SvelteKit app in two folders"""
    BUILDS["kit"].play(r, (A, B))


@case
def kit_build_same_folder(r):
    """vite build of a SvelteKit app twice in one folder"""
    BUILDS["kit"].play(r, (A, A))


# ---------------------------------------------------------------- development servers
DEV = {"astro": ("npx astro dev --host 127.0.0.1 --port %d", r"Local:? +http://127\.0\.0\.1:(\d+)", "/src/pages/index.astro"),
       "nuxt": ("npx nuxt dev --no-fork --host 127.0.0.1 --port %d", r"Local:? +http://127\.0\.0\.1:(\d+)", "/app/pages/index.vue"),
       "kit": ("npx vite dev --host 127.0.0.1 --port %d", r"Local:? +http://127\.0\.0\.1:(\d+)", "/src/routes/+page.svelte")}
FROM = {"astro": ASTRO, "nuxt": NUXT, "kit": KIT}


def shows(url, folder):
    # (Nuxt says its address before the app is built, and shows a page that waits)
    for _ in range(60):
        page = get(url + "/", 1) or ""
        if "shop" in page:
            break
        time.sleep(0.5)
    return "shop-" + os.path.basename(folder) in page


def dev(r, name, folders, ports):
    clone(FROM[name], *dict.fromkeys(folders))
    cmd, address, page = DEV[name]
    for f in dict.fromkeys(folders):
        change(f + page, "shop page", "shop-" + os.path.basename(f))
    serve(r, folders, [cmd % p for p in ports], address, shows)


def dev_beside_build(r, name):
    clone(FROM[name], A)
    cmd, address, page = DEV[name]
    s = Server(cmd % 8865, A)
    here = lambda url, folder: "shop page" in (get(url + "/", 30) or "")
    look(r, s, A, address, here)
    if r.how != "together":
        s.stop()
    b = BUILDS[name].run(A)
    b.work()
    r.runs.append(b)
    r.bad("the build failed", bool(b.code))
    if r.damaged:
        BUILDS[name].spoil(A)
    BUILDS[name].check(r, A)
    if r.how == "together":
        r.bad("the server ended", s.ended())
        change(A + page, "shop page", "shop-later")
        for _ in range(40):
            if "shop-later" in (get("http://127.0.0.1:8865/", 5) or ""):
                break
            time.sleep(0.5)
        else:
            r.bad("the server no longer shows changes")
            r.runs.append(Text(s.out))


@case
def astro_dev_same_port(r):
    """astro dev in two folders, the same port"""
    dev(r, "astro", (A, B), (8861, 8861))


@case
def astro_dev_same_folder(r):
    """astro dev twice in one folder, two ports"""
    dev(r, "astro", (A, A), (8861, 8862))


@case
def astro_dev_beside_build(r):
    """astro build beside astro dev in one folder"""
    dev_beside_build(r, "astro")


@case
def nuxt_dev_same_port(r):
    """nuxt dev in two folders, the same port"""
    dev(r, "nuxt", (A, B), (8861, 8861))


@case
def nuxt_dev_same_folder(r):
    """nuxt dev twice in one folder, two ports"""
    dev(r, "nuxt", (A, A), (8861, 8862))


@case
def nuxt_dev_beside_build(r):
    """nuxt build beside nuxt dev in one folder"""
    dev_beside_build(r, "nuxt")


@case
def kit_dev_same_port(r):
    """vite dev of a SvelteKit app in two folders, the same port"""
    dev(r, "kit", (A, B), (8861, 8861))


@case
def kit_dev_same_folder(r):
    """vite dev of a SvelteKit app twice in one folder, two ports"""
    dev(r, "kit", (A, A), (8861, 8862))


@case
def kit_dev_beside_build(r):
    """vite build beside vite dev in one folder (SvelteKit)"""
    dev_beside_build(r, "kit")


if __name__ == "__main__":
    main(__doc__, step=0.3, prepare=prepare)
