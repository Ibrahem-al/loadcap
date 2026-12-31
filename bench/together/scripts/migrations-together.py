#!/usr/bin/env python3
"""What happens when two people migrate one PostgreSQL database at the same time, with Drizzle Kit, Knex, goose, golang-migrate or dbmate?

    python3 migrations-together.py --list
    python3 migrations-together.py goose-one-database knex-one-database --rounds 10
    python3 migrations-together.py --all --json results.jsonl

Starts its own PostgreSQL server on 127.0.0.1. Installs the npm tools into a new temporary folder and deletes only that.
Needs node, npm, initdb and pg_ctl, and goose and migrate (golang-migrate) for their cases.
"""
import json
import os
import re
import subprocess
import time

from pairs import A, B, BASE, ENV, PGPORT, Run, alone, case, change, clone, main, new_db, npm, postgres, psql, read, write

WEB = BASE + "/web"
TAGS = 5
URL = "postgres://u@127.0.0.1:%d/%%s?sslmode=disable" % PGPORT
# A migration that takes a moment, as a real one does. Its rows show whether it ran once.
STEPS = ["CREATE TABLE shop_tags (id serial PRIMARY KEY, name text)", "INSERT INTO shop_tags (name) SELECT 'tag' || i FROM generate_series(1, %d) i" % TAGS,
         "SELECT pg_sleep(0.3)", "ALTER TABLE shop_tags ADD COLUMN color text"]
ROWS = "INSERT INTO shop_tags (name) SELECT 'tag' || i FROM generate_series(1, %d) i" % TAGS
FIRST, SECOND = "20261101000000_first", "20261201000000_tags"
SCHEMA = "import { pgTable, serial, text } from 'drizzle-orm/pg-core';\nexport const users = pgTable('users', { id: serial().primaryKey(), name: text() });\n"


def prepare():
    postgres()
    npm(WEB, "drizzle-kit", "drizzle-orm", "knex", "pg", "dbmate")
    write(WEB + "/drizzle.config.js", "export default { dialect: 'postgresql', schema: './schema.js', out: './drizzle', dbCredentials: { url: process.env.DATABASE_URL } };\n")
    write(WEB + "/schema.js", SCHEMA)
    alone("npx drizzle-kit generate --name first", WEB)
    alone("npx drizzle-kit generate --custom --name tags", WEB)
    write(sql_files(WEB)[1], ";\n--> statement-breakpoint\n".join(STEPS) + ";\n")
    first = ["CREATE TABLE users (id serial PRIMARY KEY, name text)"]
    write(WEB + "/knexfile.js", "export default { client: 'pg', connection: process.env.DATABASE_URL, migrations: { directory: './knex' } };\n")
    for name, steps, undo in ((FIRST, first, "DROP TABLE users"), (SECOND, STEPS, "DROP TABLE shop_tags")):
        write(WEB + "/knex/%s.js" % name, "export const up = async (knex) => {\n%s};\nexport const down = async (knex) => { await knex.raw('%s'); };\n"
              % ("".join("  await knex.raw(`%s`);\n" % s for s in steps), undo))
        write(WEB + "/goose/%s.sql" % name, "-- +goose Up\n" + ";\n".join(steps) + ";\n-- +goose Down\n%s;\n" % undo)
        write(WEB + "/dbmate/%s.sql" % name, "-- migrate:up\n" + ";\n".join(steps) + ";\n-- migrate:down\n%s;\n" % undo)
        write(WEB + "/migrate/%s.up.sql" % name, "BEGIN;\n" + ";\n".join(steps) + ";\nCOMMIT;\n")
        write(WEB + "/migrate/%s.down.sql" % name, undo + ";\n")
    print("# goose %s, golang-migrate %s, %s" % tuple(alone(c).out.strip().split("\n")[0] for c in ("goose --version", "migrate -version", "postgres --version")), flush=True)


def sql_files(folder):
    return sorted(os.path.join(d, n) for d, _, names in os.walk(folder + "/drizzle") for n in names if n.endswith(".sql"))


TOOLS = {"drizzle": ("npx drizzle-kit migrate", "SELECT count(*) FROM drizzle.__drizzle_migrations"),
         "knex": ("npx knex migrate:latest", "SELECT count(*) FROM knex_migrations"),
         "goose": ("goose -dir goose postgres $URL up", "SELECT count(*) FROM goose_db_version WHERE version_id > 0"),
         "migrate": ("migrate -path migrate -database $URL up", "SELECT count(*) + 1 FROM schema_migrations WHERE NOT dirty AND version = 20261201000000"),
         "dbmate": ("npx dbmate --migrations-dir dbmate --no-dump-schema up", "SELECT count(*) FROM schema_migrations")}


def up(tool, db, folder, more=()):
    url = URL % db
    words = TOOLS[tool][0].split()
    return Run([url if w == "$URL" else w for w in words[:-1] + list(more) + words[-1:]], folder, DATABASE_URL=url, limit=60)


def database(r, tool, *names):
    for db in names:
        rows = psql("SELECT count(*) || ' ' || count(DISTINCT name) FROM shop_tags", db, check=False)
        r.bad("rows are there twice", bool(re.fullmatch(r"\d+ \d+", rows)) and int(rows.split()[0]) > TAGS)
        r.bad("the migration is not in the database", "color" not in psql("SELECT string_agg(column_name, ' ') FROM information_schema.columns WHERE table_name = 'shop_tags'", db) or rows.startswith("0"))
        r.bad("the list of migrations is not right", psql(TOOLS[tool][1], db, check=False) != "2")


def with_first(tool, folder):
    """Leave only the first migration."""
    for d, _, names in os.walk(folder + "/" + tool):
        for n in names:
            if "_tags." in n:
                os.unlink(os.path.join(d, n))
    if tool == "drizzle":
        known = json.loads(read(folder + "/drizzle/meta/_journal.json"))
        write(folder + "/drizzle/meta/_journal.json", json.dumps(dict(known, entries=known["entries"][:1])))


def one_database(r, tool, ready=False, more=(), second=B):
    new_db("shop")
    clone(WEB, A, B)
    if ready:                                           # an earlier migration is in the database already
        with_first(tool, A)
        alone(up(tool, "shop", A).cmd, A, DATABASE_URL=URL % "shop")
        clone(WEB, A)
    r.two(up(tool, "shop", A, more), up(tool, "shop", second, more))
    for x in r.runs:
        r.note("a command failed", bool(x.code))
    if r.damaged:
        psql(ROWS, "shop")
    database(r, tool, "shop")
    last = up(tool, "shop", A)
    last.work()
    r.bad("the next run fails, too", bool(last.code))


def own_database(r, tool):
    new_db("shop", "shop2")
    clone(WEB, A, B)
    r.two(up(tool, "shop", A), up(tool, "shop2", B))
    if r.damaged:
        psql(ROWS, "shop2")
    database(r, tool, "shop", "shop2")


def add(tool):
    def first(r):
        one_database(r, tool)

    def again(r):
        one_database(r, tool, True)

    def own(r):
        own_database(r, tool)
    def same(r):
        one_database(r, tool, second=A)
    for f, name, says in ((same, "same_folder", "%s twice in one folder, one new database"), (first, "one_database", "%s in two folders, one new database, the same migration"), (own, "own_database", "%s in two folders, a database for each"),
                          (again, "one_database_again", "%s in two folders, one database that this tool has migrated before")):
        f.__name__, f.__doc__ = tool + "_" + name, says % tool
        case(f)


for _tool in TOOLS:
    add(_tool)


@case
def dbmate_one_database_with_lock(r):
    """dbmate --migration-lock up in two folders, one new database"""
    one_database(r, "dbmate", more=["--migration-lock"])


@case
def drizzle_generate_same_folder(r):
    """drizzle-kit generate twice in one folder, with two names"""
    clone(WEB, A)
    change(A + "/schema.js", "name: text()", "name: text(), email: text()")
    r.two(*(Run("npx drizzle-kit generate --name " + n, A) for n in ("mail", "color")))
    journal(r, A, 3)


def journal(r, folder, want):
    """Each .sql file once, each known to the tool, and none twice for the same change."""
    files = sql_files(folder)
    if r.damaged:
        files = files[1:]
    try:
        entries = json.loads(read(folder + "/drizzle/meta/_journal.json"))["entries"]
    except ValueError:
        r.bad("_journal.json is no JSON any more")
        entries = []
    r.bad("a file is missing in _journal.json, or the other way round", sorted(e["tag"] + ".sql" for e in entries) != [os.path.basename(f) for f in files])
    r.bad("two files make the same change", len([f for f in files if "email" in read(f)]) > 1)
    r.bad("not %d migrations" % want, len(files) != want)


@case
def drizzle_generate_two_branches(r):
    """drizzle-kit generate in two folders (branches), each with another change; then both in one"""
    clone(WEB, A, B)
    change(A + "/schema.js", "name: text()", "name: text(), email: text()")
    change(B + "/schema.js", "name: text()", "name: text(), phone: text()")
    r.two(*(Run("npx drizzle-kit generate --name " + n, f) for n, f in (("mail", A), ("phone", B))))
    numbers = [os.path.basename(sql_files(f)[-1]).split("_")[0] for f in (A, B)]
    r.bad("both have the same number", numbers[0] == numbers[1] or r.damaged)


@case
def drizzle_migrate_two_branches(r):
    """drizzle-kit migrate from two branches, one database, each with a migration of its own; the branch with the older one starts first"""
    two_branches(r, (A, B))


@case
def drizzle_migrate_newer_branch_first(r):
    """the same, the branch with the newer migration starts first (one after the other it is the same)"""
    two_branches(r, (B, A))


def two_branches(r, order):
    new_db("shop")
    clone(WEB, A)
    alone(up("drizzle", "shop", A).cmd, A, DATABASE_URL=URL % "shop")
    clone(WEB, A, B)
    for f, column in ((A, "email"), (B, "phone")):
        change(f + "/schema.js", "name: text()", "name: text(), %s: text()" % column)
        alone("npx drizzle-kit generate --name " + column, f)
    r.two(*(up("drizzle", "shop", f) for f in order))
    for f in (A, B):                                    # and once more, one after the other
        last = up("drizzle", "shop", f)
        last.work()
        r.bad("the next run fails", bool(last.code))
    have = psql("SELECT string_agg(column_name, ' ') FROM information_schema.columns WHERE table_name = 'users'", "shop")
    r.bad("a branch's column is missing, and every later run says that all is well", "email" not in have or "phone" not in have or r.damaged)


@case
def drizzle_push_one_database(r):
    """drizzle-kit push in two folders, one new database"""
    push(r, (A, B))


def push(r, folders):
    new_db("shop")
    clone(WEB, A, B)
    r.two(*(Run("npx drizzle-kit push --force", f, DATABASE_URL=URL % "shop", limit=60) for f in folders))
    for x in r.runs:
        r.bad("an error, but exit code 0", x.code == 0 and "severity: 'ERROR'" in x.out)
    if r.damaged:
        psql("DROP TABLE users", "shop")
    r.bad("the table is missing", psql("SELECT count(*) FROM information_schema.tables WHERE table_name = 'users'", "shop") != "1")


@case
def drizzle_push_same_folder(r):
    """drizzle-kit push twice in one folder, one new database"""
    push(r, (A, A))


@case
def drizzle_push_two_branches(r):
    """drizzle-kit push --force from two branches, one database: is the other branch's column still there?"""
    new_db("shop")
    clone(WEB, A, B)
    alone("npx drizzle-kit push --force", A, DATABASE_URL=URL % "shop")
    change(A + "/schema.js", "name: text()", "name: text(), email: text()")
    change(B + "/schema.js", "name: text()", "name: text(), phone: text()")
    r.two(*(Run("npx drizzle-kit push --force", f, DATABASE_URL=URL % "shop", limit=60) for f in (A, B)))
    have = psql("SELECT string_agg(column_name, ' ') FROM information_schema.columns WHERE table_name = 'users'", "shop")
    r.bad("a branch's column is missing", "email" not in have or "phone" not in have or r.damaged)


@case
def knex_lock_after_two_first_runs(r):
    """knex migrate:latest in two folders, one new database: can Knex migrate it afterwards?"""
    new_db("shop")
    clone(WEB, A, B)
    r.two(up("knex", "shop", A), up("knex", "shop", B), exits=False)
    if r.damaged:
        psql("INSERT INTO knex_migrations_lock (is_locked) VALUES (0)", "shop")
    last = up("knex", "shop", A)
    last.work()
    r.bad("every later run fails", bool(last.code))
    if last.code:
        r.runs.append(last)
        r.note("the lock table has %s rows" % psql("SELECT count(*) FROM knex_migrations_lock", "shop"))
        Run("npx knex migrate:unlock", A, DATABASE_URL=URL % "shop").work()
        last = up("knex", "shop", A)
        last.work()
        r.note("migrate:unlock does not help", bool(last.code))
        psql("TRUNCATE knex_migrations_lock", "shop")
        last = up("knex", "shop", A)
        last.work()
        r.note("with the lock table emptied it works", not last.code)


@case
def knex_after_a_killed_run(r):
    """knex migrate:latest was killed; does the next one work?"""
    killed(r)


@case
def knex_after_a_killed_run_no_transaction(r):
    """the same, the migration has config = { transaction: false }"""
    killed(r, "export const config = { transaction: false };\n")


def killed(r, more=""):
    new_db("shop")
    clone(WEB, A)
    path = A + "/knex/%s.js" % SECOND
    write(path, more + read(path).replace("CREATE TABLE shop", "CREATE TABLE IF NOT EXISTS shop").replace("COLUMN color", "COLUMN IF NOT EXISTS color"))
    first = subprocess.Popen([A + "/node_modules/.bin/knex", "migrate:latest"], cwd=A, env=dict(ENV, DATABASE_URL=URL % "shop"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.how != "after":                                # (the control: it may finish)
        for _ in range(300):
            if psql("SELECT count(*) FROM pg_stat_activity WHERE state = 'active' AND query LIKE '%pg_sleep%' AND pid <> pg_backend_pid()") == "1":
                break
            time.sleep(0.01)
        r.bad("the script did not see it at work", first.poll() is not None)
        first.kill()
    first.wait()
    time.sleep(0.5)
    last = up("knex", "shop", A)
    last.work()
    r.runs.append(last)
    r.bad("the next run fails", bool(last.code) or r.damaged)
    if r.how == "together" and last.code:
        alone("npx knex migrate:unlock", A, DATABASE_URL=URL % "shop")
        last = up("knex", "shop", A)
        last.work()
        r.note("after migrate:unlock it works", not last.code)


@case
def knex_make_same_folder(r):
    """knex migrate:make twice in one folder"""
    make(r, "knex", "npx knex migrate:make %s")


@case
def goose_create_same_folder(r):
    """goose create twice in one folder"""
    make(r, "goose", "goose -dir goose create %s sql")


@case
def dbmate_new_same_folder(r):
    """dbmate new twice in one folder"""
    make(r, "dbmate", "npx dbmate --migrations-dir dbmate new %s")


@case
def migrate_create_same_folder(r):
    """migrate create twice in one folder"""
    make(r, "migrate", "migrate create -ext sql -dir migrate %s")


def make(r, folder, command):
    clone(WEB, A)
    r.two(*(Run(command % n, A) for n in ("mail", "color")))
    new = [n for n in os.listdir(A + "/" + folder) if "mail" in n or "color" in n]
    r.bad("a file is missing", len({n.split("_", 1)[1].split(".")[0] for n in new}) != 2 or r.damaged)
    numbers = {n.split("_", 1)[1].split(".")[0]: n.split("_")[0] for n in new}
    r.note("both files have the same number", len(set(numbers.values())) == 1)


if __name__ == "__main__":
    main(__doc__, step=0.1, prepare=prepare)
