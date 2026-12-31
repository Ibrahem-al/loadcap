#!/usr/bin/env python3
"""What happens when two Wrangler commands (Cloudflare Workers) run at the same time on your own computer?

    python3 wrangler-together.py --list
    python3 wrangler-together.py dev-two-folders dev-service-binding --rounds 10
    python3 wrangler-together.py --all --json results.jsonl

Everything is local: no account, nothing is deployed. Installs Wrangler from npm into a new temporary folder and deletes only that.
No browser is started. Needs node and npm. Uses the ports 8831 to 8839 and what Wrangler takes itself.
"""
import json
import os
import re
import time

from pairs import A, B, BASE, ENV, Build, Run, Server, Text, alone, case, change, clone, get, main, npm, serve, write

WEB, BUILDS = BASE + "/web", {}
C, D = BASE + "/c", BASE + "/d"
ENV.update(WRANGLER_SEND_METRICS="false", CI="1")
READY = r"Ready on http://(?:127\.0\.0\.1|localhost):(\d+)"
DEV = "npx wrangler dev --ip 127.0.0.1"


def prepare():
    npm(WEB, "wrangler")
    config = {"name": "shop", "main": "src/index.js", "compatibility_date": "2026-12-01", "kv_namespaces": [{"binding": "KV", "id": "shopkv"}],
              "d1_databases": [{"binding": "DB", "database_name": "shop", "database_id": "shopdb", "migrations_dir": "migrations"}]}
    write(WEB + "/wrangler.json", json.dumps(config, indent=2))
    write(WEB + "/src/index.js", "export default { async fetch(request, env) {\n  const n = await env.DB.prepare('SELECT 1 AS n').first('n');\n  return new Response('shop ' + n);\n} };\n")
    for i in range(6):
        write(WEB + "/migrations/%04d_part.sql" % (i + 1), "CREATE TABLE t%d (id INTEGER PRIMARY KEY, name TEXT);\nINSERT INTO t%d (name) VALUES ('a'), ('b');\n" % (i, i))
    BUILDS["deploy"] = Build(WEB, "npx wrangler deploy --dry-run --outdir dist", "dist")


def shows(url, folder):
    return "mine-%s 1" % os.path.basename(folder) in (get(url + "/", 20) or "")


def dev(r, folders, commands):
    clone(WEB, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/src/index.js", "'shop '", "'mine-%s '" % os.path.basename(f))
    serve(r, folders, commands, READY, shows)


@case
def dev_two_folders(r):
    """wrangler dev in two folders, no port given"""
    dev(r, (A, B), [DEV] * 2)


@case
def dev_two_folders_same_port(r):
    """wrangler dev in two folders, both with --port 8831"""
    dev(r, (A, B), [DEV + " --port 8831"] * 2)


@case
def dev_same_folder(r):
    """wrangler dev twice in one folder, no port given"""
    dev(r, (A, A), [DEV] * 2)


@case
def dev_service_binding(r):
    """two folders, each with a worker "web" that calls a worker "api" by a service binding: does it reach the one of its own folder?"""
    binding(r, ("api", "api"))


@case
def dev_service_binding_own_names(r):
    """the same, the workers have another name in each folder"""
    binding(r, ("api-a", "api-b"))


@case
def dev_service_binding_own_registry(r):
    """the same names in both folders, and a WRANGLER_REGISTRY_PATH of its own for each"""
    binding(r, ("api", "api"), True)


def binding(r, names, own=False):
    folders = ((A, C), (B, D))
    for (web, api), name in zip(folders, names):
        clone(WEB, web, api)
        mine = "api of folder " + os.path.basename(web)
        write(api + "/wrangler.json", json.dumps({"name": name, "main": "src/index.js", "compatibility_date": "2026-12-01"}))
        write(api + "/src/index.js", "export default { fetch: () => new Response(%s) };\n" % json.dumps(mine))
        write(web + "/wrangler.json", json.dumps({"name": name.replace("api", "web"), "main": "src/index.js", "compatibility_date": "2026-12-01", "services": [{"binding": "API", "service": name}]}))
        write(web + "/src/index.js", "export default { fetch: (request, env) => env.API.fetch('http://api/') };\n")
    pairs = folders if r.how == "together" else folders[:1]
    servers = []
    for web, api in pairs:
        for f in (api, web):
            env = {"WRANGLER_REGISTRY_PATH": web + "/.registry"} if own else {}
            servers.append((Server(DEV, f, **env), web if f == web else None))
            r.bad("a server did not start", not servers[-1][0].says(READY, 60))
    if r.wrong:
        r.runs += [Text(s.out) for s, _ in servers]
        return
    for s, web in servers:
        if web:
            url = "http://127.0.0.1:%s/" % re.search(READY, s.out).group(1)
            want, end, page = "api of folder " + os.path.basename(web if not r.damaged else B), time.monotonic() + 15, ""
            while time.monotonic() < end and "api of folder" not in page:
                page = get(url, 2) or ""
                time.sleep(0.3)
            r.bad("the page comes from the other folder's api", "api of folder" in page and want not in page)
            r.bad("the page did not come", "api of folder" not in page)
            r.runs.append(Text(s.out + "\npage: " + page[:300]))


def d1(folder, *args):
    return Run(["npx", "wrangler", "d1"] + list(args), folder)


def rows(folder):
    out = alone(["npx", "wrangler", "d1", "execute", "shop", "--local", "--json", "--command",
                 "SELECT (SELECT count(*) FROM d1_migrations) AS migrations, " + ", ".join("(SELECT count(*) FROM t%d) AS t%d" % (i, i) for i in range(6))], folder, check=False).out
    found = re.search(r'"results":\s*\[\s*(\{.*?\})', out, re.S)
    return json.loads(found.group(1)) if found else out


def migrated(r, folder):
    have = rows(folder)
    if r.damaged:
        have = dict(have, t3=4)
    r.bad("a migration ran twice, or not at all", have != dict({"t%d" % i: 2 for i in range(6)}, migrations=6))


@case
def d1_migrate_two_folders(r):
    """wrangler d1 migrations apply --local in two folders"""
    clone(WEB, A, B)
    r.two(*(d1(f, "migrations", "apply", "shop", "--local") for f in (A, B)))
    migrated(r, A), migrated(r, B)


@case
def d1_migrate_same_folder(r):
    """wrangler d1 migrations apply --local twice in one folder"""
    clone(WEB, A)
    r.two(*(d1(A, "migrations", "apply", "shop", "--local") for _ in "ab"))
    migrated(r, A)


@case
def d1_execute_same_folder(r):
    """wrangler d1 execute --local twice in one folder, each writes 200 rows"""
    clone(WEB, A)
    d1(A, "migrations", "apply", "shop", "--local").work()
    for n in "ab":
        write(A + "/%s.sql" % n, "".join("INSERT INTO t0 (name) VALUES ('%s%d');\n" % (n, i) for i in range(200)))
    r.two(*(d1(A, "execute", "shop", "--local", "--file", n + ".sql") for n in "ab"))
    have = rows(A)
    r.bad("rows are missing", not isinstance(have, dict) or have["t0"] != 402 or r.damaged)


@case
def d1_execute_beside_dev(r):
    """wrangler d1 execute --local beside wrangler dev in one folder: does the server see the new row?"""
    clone(WEB, A)
    d1(A, "migrations", "apply", "shop", "--local").work()
    change(A + "/src/index.js", "SELECT 1 AS n", "SELECT count(*) AS n FROM t0")
    s = Server(DEV, A)
    if not s.says(READY, 60):
        r.bad("a server did not start")
        r.runs.append(Text(s.out))
        return
    url = "http://127.0.0.1:%s/" % re.search(READY, s.out).group(1)
    r.bad("the server does not show the two rows", "shop 2" not in (get(url, 20) or ""))
    if r.how != "together":
        s.stop()
    one = d1(A, "execute", "shop", "--local", "--command", "INSERT INTO t0 (name) VALUES ('new')")
    one.work()
    r.runs.append(one)
    r.bad("the command failed", bool(one.code))
    if r.how == "together":
        time.sleep(0.5)
        r.bad("the server does not see the new row", "shop 3" not in (get(url, 20) or ""))
        r.runs.append(Text(s.out))
    have = rows(A) if not r.damaged else {}
    r.bad("the row is missing", not isinstance(have, dict) or have.get("t0") != 3)


@case
def kv_put_two_folders(r):
    """wrangler kv key put --local in two folders"""
    put(r, (A, B))


@case
def kv_put_same_folder(r):
    """wrangler kv key put --local twice in one folder, two keys"""
    put(r, (A, A))


def put(r, folders):
    clone(WEB, *dict.fromkeys(folders))
    r.two(*(Run(["npx", "wrangler", "kv", "key", "put", "--local", "--binding", "KV", n, "value-" + n], f) for n, f in zip("xy", folders)))
    for n, f in zip("xy", folders):
        r.bad("a key is missing", "value-" + n not in alone(["npx", "wrangler", "kv", "key", "get", "--local", "--binding", "KV", n], f, check=False).out or r.damaged)


@case
def deploy_dry_run_two_folders(r):
    """wrangler deploy --dry-run --outdir dist in two folders"""
    BUILDS["deploy"].play(r, (A, B))


@case
def deploy_dry_run_same_folder(r):
    """wrangler deploy --dry-run --outdir dist twice in one folder"""
    BUILDS["deploy"].play(r, (A, A))


if __name__ == "__main__":
    main(__doc__, step=0.2, prepare=prepare)
