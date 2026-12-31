#!/usr/bin/env python3
"""What happens when two commands of Alembic, pip-tools (pip-compile) or buf run at the same time?

    python3 alembic-piptools-buf-together.py --list
    python3 alembic-piptools-buf-together.py alembic-upgrade-postgres buf-generate-same-folder-clean --rounds 10
    python3 alembic-piptools-buf-together.py --all --json results.jsonl

Works in a new temporary folder and deletes only that. Needs uv (installs Alembic and pip-tools from PyPI into that folder);
buf and protoc for the buf cases; initdb, pg_ctl and psql for the PostgreSQL cases.
"""
import hashlib
import os
import re
import shutil

from pairs import A, B, BASE, ENV, HOME, PGPORT, Run, alone, case, change, fresh, main, new_db, psql, read, wipe, write

TOOLS, SHOP, REQ, BUF = BASE + "/tools", BASE + "/shop", BASE + "/req", BASE + "/buf"
ALEMBIC, COMPILE = [TOOLS + "/bin/alembic"], [TOOLS + "/bin/pip-compile", "--quiet", "--strip-extras"]
ENV.update(UV_CACHE_DIR=HOME + "/uv", PIP_CACHE_DIR=HOME + "/pip", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull,
           BUF_CACHE_DIR=HOME + "/bufcache")


def tree(folder):
    """{file: sum of its contents}"""
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            with open(os.path.join(d, n), "rb") as f:
                out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


def prepare():
    alone(["uv", "venv", "-q", TOOLS])
    alone(["uv", "pip", "install", "-q", "--python", TOOLS + "/bin/python", "alembic", "psycopg[binary]", "pip-tools", "pip", "protobuf"], limit=600)
    print("#", re.sub(r"\s+", " ", alone(["uv", "pip", "list", "-q", "--python", TOOLS + "/bin/python"]).out), "buf",
          alone("buf --version", check=False).out.strip(), alone("protoc --version", check=False).out.strip(), flush=True)
    prepare_alembic()
    prepare_requirements()
    if shutil.which("buf", path=ENV["PATH"]):
        prepare_buf()


# ---------------------------------------------------------------- Alembic
TABLE = '''"""%s"""
import time
from alembic import op
import sqlalchemy as sa
revision, down_revision, branch_labels, depends_on = "%s", %s, None, None
def upgrade():
    op.create_table("%s", sa.Column("name", sa.Text))
    time.sleep(0.3)
    op.execute("INSERT INTO %s VALUES ('first')")
def downgrade():
    op.drop_table("%s")
'''


def prepare_alembic():
    os.makedirs(SHOP)
    alone(ALEMBIC + ["init", "migrations"], SHOP)
    write(SHOP + "/migrations/versions/a1_notes.py", TABLE % ("notes", "a1", None, "notes", "notes", "notes"))


def shop(url, *folders):
    fresh(SHOP, *folders)
    for f in folders:
        change(f + "/alembic.ini", "driver://user:pass@localhost/dbname", url)


def upgrade(r, folders, sql):
    alone(ALEMBIC + ["upgrade", "head"], folders[0])
    for f in set(folders):
        write(f + "/migrations/versions/a2_tags.py", TABLE % ("tags", "a2", '"a1"', "tags", "tags", "tags"))
    r.two(Run(ALEMBIC + ["upgrade", "head"], folders[0]), Run(ALEMBIC + ["upgrade", "head"], folders[1]))
    if r.damaged:
        sql("INSERT INTO tags VALUES ('first')")
    r.bad("the migration did not leave exactly one row", sql("SELECT count(*) FROM tags") != "1")
    r.bad("the database is not at the newest version", sql("SELECT version_num FROM alembic_version") != "a2")


def on_postgres(r, lock=False):
    new_db("shop_dev")
    shop("postgresql+psycopg://u@127.0.0.1:%d/shop_dev" % PGPORT, A, B)
    if lock:
        for f in (A, B):
            change(f + "/migrations/env.py", "        with context.begin_transaction():\n            context.run_migrations()\n\n\nif context",
                   "        with context.begin_transaction():\n            context.get_context()._ensure_version_table()\n"
                   "            connection.exec_driver_sql('SELECT pg_advisory_xact_lock(4711)')\n            context.run_migrations()\n\n\nif context")
    upgrade(r, (A, B), lambda s: psql(s, "shop_dev", check=False))


@case
def alembic_upgrade_postgres(r):
    """alembic upgrade head twice at once on one PostgreSQL database, one new migration"""
    on_postgres(r)


@case
def alembic_upgrade_postgres_lock(r):
    """tried as a way out: pg_advisory_xact_lock in env.py, before run_migrations()"""
    on_postgres(r, lock=True)


@case
def alembic_upgrade_sqlite(r):
    """alembic upgrade head twice at once in one folder with SQLite"""
    shop("sqlite:///shop.db", A)
    py = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print(*[x[0] for x in c.execute(sys.argv[2])]); c.commit()"
    upgrade(r, (A, A), lambda s: alone([TOOLS + "/bin/python", "-c", py, A + "/shop.db", s], check=False).out.strip())


def revision(r, folders):
    shop("sqlite:///shop.db", *dict.fromkeys(folders))
    r.two(Run(ALEMBIC + ["revision", "-m", "cats"], folders[0]), Run(ALEMBIC + ["revision", "-m", "dogs"], folders[1]))
    versions = A + "/migrations/versions/"
    if folders[0] != folders[1]:                              # the branches are merged
        for name in os.listdir(B + "/migrations/versions"):
            if name.endswith(".py"):
                shutil.copy(B + "/migrations/versions/" + name, versions + name)
    if r.damaged:
        for name in os.listdir(versions):
            if "dogs" in name:
                write(versions + name, re.sub(r"(?m)^down_revision.*", "down_revision = 'a1'", read(versions + name)))
    r.bad("a revision is missing", sum(("cats" in n or "dogs" in n) and n.endswith(".py") for n in os.listdir(versions)) != 2)
    after = alone(ALEMBIC + ["upgrade", "head"], A, check=False)
    r.runs.append(after)
    r.bad("alembic upgrade head fails afterwards", bool(after.code))
    if after.code:                                            # what the documentation advises
        merged = alone(ALEMBIC + ["merge", "-m", "both", "heads"], A, check=False).code == 0
        r.note("alembic merge heads repaired it", merged and alone(ALEMBIC + ["upgrade", "head"], A, check=False).code == 0)


@case
def alembic_revision_same_folder(r):
    """alembic revision twice at once in one folder, then alembic upgrade head"""
    revision(r, (A, A))


@case
def alembic_revision_two_folders_merged(r):
    """alembic revision in two folders at once, then both files in one folder and alembic upgrade head"""
    revision(r, (A, B))


# ---------------------------------------------------------------- pip-tools
def prepare_requirements():
    write(REQ + "/requirements.in", "requests\nrich\nsqlalchemy\nblack\nurllib3\n")
    write(REQ + "/dev.in", "-c requirements.txt\npytest\nrequests\n")
    alone(COMPILE + ["requirements.in"], REQ)
    alone(COMPILE + ["dev.in"], REQ)
    for name in ("requirements", "dev"):
        shutil.copy(REQ + "/%s.txt" % name, BASE + "/%s.expected" % name)


def compile_same(r, folders):
    fresh(REQ, *dict.fromkeys(folders))
    for f in folders:
        wipe(f + "/requirements.txt")
    r.two(*(Run(COMPILE + ["requirements.in"], f) for f in folders))
    if r.damaged:
        change(folders[1] + "/requirements.txt", "rich==", "rich>=")
    for f in folders:
        r.bad("requirements.txt is not what one run alone writes", read(f + "/requirements.txt") != read(BASE + "/requirements.expected"))


@case
def pip_compile_two_folders(r):
    """pip-compile in two folders, one cache"""
    compile_same(r, (A, B))


@case
def pip_compile_two_folders_empty_cache(r):
    """the same, the cache of pip-tools is empty at the start"""
    wipe(HOME + "/.cache/pip-tools", HOME + "/Library/Caches/pip-tools")
    compile_same(r, (A, B))


@case
def pip_compile_same_folder(r):
    """pip-compile twice in one folder"""
    compile_same(r, (A, A))


@case
def pip_compile_beside_the_layer_on_top(r):
    """pip-compile requirements.in beside pip-compile dev.in, which has -c requirements.txt; requirements.in has just got urllib3<2.4"""
    fresh(REQ, A)
    change(A + "/requirements.in", "urllib3\n", "urllib3<2.4\n")
    r.two(Run(COMPILE + ["requirements.in"], A), Run(COMPILE + ["dev.in"], A))
    pins = [re.search(r"(?m)^urllib3==(\S+)", read(A + "/%s.txt" % n)) for n in ("requirements", "dev")]
    if r.damaged:
        pins[1] = re.match(r"(.*)", "9.9")
    r.bad("a file has no urllib3", not all(pins))
    r.bad("the two files name different versions of urllib3", all(pins) and pins[0].group(1) != pins[1].group(1))


@case
def pip_compile_two_packages(r):
    """pip-compile --upgrade-package of two different packages at once, one folder; both were pinned to an old version"""
    fresh(REQ, A)
    text = re.sub(r"(?m)^urllib3==.*", "urllib3==2.2.0", re.sub(r"(?m)^rich==.*", "rich==13.0.0", read(A + "/requirements.txt")))
    write(A + "/requirements.txt", text)
    r.two(Run(COMPILE + ["-P", "rich", "requirements.in"], A), Run(COMPILE + ["-P", "urllib3", "requirements.in"], A))
    if r.damaged:
        change(A + "/requirements.txt", "rich==", "rich==13.0.0 # ")
    got = read(A + "/requirements.txt")
    r.bad("one of the two upgrades is missing", "rich==13.0.0" in got or "urllib3==2.2.0" in got)


# ---------------------------------------------------------------- buf
def prepare_buf():
    for i in range(150):
        write(BUF + "/proto/shop/v1/m%03d.proto" % i, 'syntax = "proto3";\npackage shop.v1;\n%smessage M%d {\n%s%s}\n' % (
            'import "shop/v1/m%03d.proto";\n' % (i - 1) if i else "", i, "".join("  string f%d = %d;\n" % (k, k) for k in range(1, 30)),
            "  M%d before = 40;\n" % (i - 1) if i else ""))
    write(BUF + "/buf.yaml", "version: v2\nmodules:\n  - path: proto\n")
    write(BUF + "/buf.gen.yaml", "version: v2\nclean: true\nplugins:\n  - protoc_builtin: python\n    out: gen\n  - protoc_builtin: cpp\n    out: gen\n")
    alone("buf generate", BUF)
    shutil.copytree(BUF + "/gen", BASE + "/gen.expected")


def generate(r, folders, clean, keep=True):
    fresh(BUF, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/buf.gen.yaml", "clean: true", "clean: %s" % str(clean).lower())
        if not keep:
            wipe(f + "/gen")
    r.two(*(Run("buf generate", f) for f in folders))
    if r.damaged:
        os.unlink(folders[1] + "/gen/shop/v1/m007_pb2.py")
    for f in folders:
        want, have = tree(BASE + "/gen.expected"), tree(f + "/gen")
        r.bad("generated files are missing", bool(set(want) - set(have)))
        r.bad("generated files have other contents", any(have[k] != want[k] for k in set(want) & set(have)))


@case
def buf_generate_two_folders(r):
    """buf generate in two folders"""
    generate(r, (A, B), True)


@case
def buf_generate_same_folder(r):
    """buf generate twice in one folder, without clean: true"""
    generate(r, (A, A), False, keep=False)


@case
def buf_generate_same_folder_clean(r):
    """buf generate twice in one folder, with clean: true in buf.gen.yaml"""
    generate(r, (A, A), True)


def beside_reader(r, clean):
    fresh(BUF, A)
    change(A + "/buf.gen.yaml", "clean: true", "clean: %s" % clean)
    if r.damaged:
        os.unlink(A + "/gen/shop/v1/m007_pb2.py")
    code = "import sys, time\nfor i in range(150):\n    __import__('shop.v1.m%03d_pb2' % i)\n    time.sleep(0.004)\nprint('all read')"
    reader = Run([TOOLS + "/bin/python", "-c", code], A, PYTHONPATH=A + "/gen")
    r.two(reader, Run("buf generate", A)) if not r.damaged else r.two(reader, Run("buf --version", A))


@case
def buf_generate_beside_reader_clean(r):
    """a program that imports the generated Python files (such as a test run) beside buf generate with clean: true"""
    beside_reader(r, "true")


@case
def buf_generate_beside_reader(r):
    """the same without clean: true"""
    beside_reader(r, "false")


@case
def buf_generate_clean_gap(r):
    """a program that looks for one generated file again and again beside buf generate with clean: true: is it ever gone?"""
    fresh(BUF, A)
    if r.damaged:
        os.unlink(A + "/gen/shop/v1/m007_pb2.py")
    code = """
import os, sys, time
end, gone, path = time.monotonic() + 2.5, 0, 'gen/shop/v1/m007_pb2.py'
while time.monotonic() < end:
    if not os.path.exists(path):
        t = time.monotonic()
        while not os.path.exists(path) and time.monotonic() < end:
            pass
        gone = max(gone, time.monotonic() - t)
print('gone for %.1f ms' % (gone * 1000)); sys.exit(gone > 0)
"""
    look = Run([TOOLS + "/bin/python", "-c", code], A)
    r.two(look, Run("buf generate" if not r.damaged else "buf --version", A), exits=False)
    r.bad("the file was gone for a while", bool(look.code))
    r.note(look.out.strip().split(".")[0] + " ms")


@case
def buf_dependency_empty_cache(r):
    """buf dep update and buf build in two folders at once, a module from buf.build, buf's cache is empty"""
    fresh(BUF, A, B)
    wipe(HOME + "/bufcache", HOME + "/.cache/buf")
    for f in (A, B):
        write(f + "/buf.yaml", "version: v2\nmodules:\n  - path: proto\ndeps:\n  - buf.build/bufbuild/protovalidate\n")
        write(f + "/proto/shop/v1/checked.proto", 'syntax = "proto3";\npackage shop.v1;\nimport "buf/validate/validate.proto";\n'
              'message Checked {\n  string name = 1 [(buf.validate.field).string.min_len = 1];\n}\n')
    r.two(*(Run(["sh", "-c", "buf dep update && buf build -o out.binpb"], f) for f in (A, B)))
    if r.damaged:
        write(B + "/out.binpb", "")
    r.bad("the two folders got different results", tree(A) != tree(B) or not os.path.getsize(A + "/out.binpb"))


if __name__ == "__main__":
    main(__doc__, step=0.15, prepare=prepare)
