#!/usr/bin/env python3
"""What happens when two runs of coverage.py, Black, isort, Pylint or Pyright meet?

    python3 python-checks-together.py --list
    python3 python-checks-together.py coverage-same-folder black-beside-an-edit --rounds 10
    python3 python-checks-together.py --all --json results.jsonl

Installs them from PyPI into a new temporary folder and deletes only that. Needs uv, and node for Pyright.
"""
import json
import os
import re
import sys
import threading
import time

from pairs import A, B, BASE, ENV, HOME, Run, alone, case, fresh, main, read, wipe, write

ENV.update(UV_CACHE_DIR=HOME + "/uv", PYRIGHT_PYTHON_IGNORE_WARNINGS="1", PYRIGHT_PYTHON_CACHE_DIR=HOME + "/pyright")
APP, BIN = BASE + "/app", BASE + "/venv/bin"
FILES = 60
UGLY = "import os, sys\nimport json\ndef f%d( a,b ):\n    return {  'a':a,'b':b , 'n': json.dumps( [a,b] ), 'p': os.sep+sys.byteorder }\n" + "".join("x%d = [ %d,2 ,3 ]\n" % (i, i) for i in range(150))


def prepare():
    alone(["uv", "venv", "--quiet", "--python", sys.executable, BASE + "/venv"])
    alone(["uv", "pip", "install", "--quiet", "--python", BIN + "/python", "coverage", "black", "isort", "pylint", "pyright"], limit=600)
    print("# %s, " % sys.version.split()[0] + ", ".join(l for l in alone(["uv", "pip", "freeze", "--python", BIN + "/python"]).out.split() if l.split("==")[0] in ("coverage", "black", "isort", "pylint", "pyright")), flush=True)
    write(APP + "/shop/__init__.py", "")
    for i in range(FILES):
        write(APP + "/shop/m%d.py" % i, UGLY % i)
    for part in ("one", "two"):
        write(APP + "/check_%s.py" % part, "import time\nimport shop.m%d as m\n\n\ndef only_%s():\n    time.sleep(0.3)\n    return m.f%d(1, 2)\n\n\nonly_%s()\n" % ((1, part, 1, part) if part == "one" else (2, part, 2, part)))
    write(APP + "/wrong.py", "def f(a: int) -> int:\n    return a\n\n\nf('text')\nprint(missing_name)\n")
    alone([BIN + "/pyright", "--version"], limit=600)        # (loads the npm package the first time)
    wipe(HOME + "/.cache/black", HOME + "/.cache/pylint")


def cov(*args, **env):
    return Run([BIN + "/coverage"] + list(args), A, **env)


def measured(folder=A, file=".coverage"):
    """{file: covered lines} of the report"""
    alone([BIN + "/coverage", "json", "--data-file=" + file, "-o", "report.json", "-q"], folder, check=False)
    try:
        return {k: v["summary"]["covered_lines"] for k, v in json.loads(read(folder + "/report.json"))["files"].items()}
    except ValueError:
        return {}


@case
def coverage_two_folders(r):
    """coverage run in two folders"""
    fresh(APP, A, B)
    first, second = cov("run", "check_one.py"), cov("run", "check_two.py")
    second.cwd = B
    r.two(first, second)
    if r.damaged:
        os.unlink(B + "/.coverage")
    r.bad("a report is wrong", not measured(A).get("check_one.py") or not measured(B).get("check_two.py"))


@case
def coverage_same_folder(r):
    """coverage run twice in one folder, two scripts; is a run in the report? (one after the other only the last one is)"""
    fresh(APP, A)
    r.two(cov("run", "check_one.py"), cov("run", "check_two.py"))
    have = measured()
    r.bad("neither run is whole in the report", not (have.get("check_one.py") == 6 or have.get("check_two.py") == 6) or r.damaged)
    r.note("only one of the two runs is in the report", ("check_one.py" in have) != ("check_two.py" in have))


@case
def coverage_same_folder_append(r):
    """coverage run --append twice in one folder"""
    fresh(APP, A)
    r.two(cov("run", "--append", "check_one.py"), cov("run", "--append", "check_two.py"))
    if r.damaged:
        os.unlink(A + "/.coverage")
    have = measured()
    r.bad("one of the two runs is missing in the report", "check_one.py" not in have or "check_two.py" not in have)


@case
def coverage_same_folder_parallel(r):
    """coverage run --parallel-mode twice in one folder, then combine"""
    fresh(APP, A)
    r.two(cov("run", "-p", "check_one.py"), cov("run", "-p", "check_two.py"))
    if r.damaged:
        os.unlink(A + "/" + [n for n in os.listdir(A) if n.startswith(".coverage.")][0])
    alone([BIN + "/coverage", "combine", "-q"], A, check=False)
    have = measured()
    r.bad("one of the two runs is missing in the report", "check_one.py" not in have or "check_two.py" not in have)


@case
def coverage_combine_beside_a_run(r):
    """one suite runs coverage run -p and coverage combine, another suite is still running in the same folder"""
    fresh(APP, A)
    cov("run", "-p", "check_one.py").work()
    r.two(cov("combine", "-q"), cov("run", "-p", "check_two.py"))
    r.note("the other run's data was not combined and is still there", bool([n for n in os.listdir(A) if n.startswith(".coverage.")]))
    cov("combine", "-q", "--append").work()
    if r.damaged:
        os.unlink(A + "/.coverage")
    have = measured()
    r.bad("a run's data is gone", "check_one.py" not in have or "check_two.py" not in have)


# ---------------------------------------------------------------- formatters
def formatted(r, tool, folders, *more):
    fresh(APP, *dict.fromkeys(folders))
    wipe(HOME + "/.cache/black")
    cmd = {"black": [BIN + "/black", "-q", "shop"], "isort": [BIN + "/isort", "-q", "shop"]}[tool] + list(more)
    if not hasattr(formatted, tool):
        c = BASE + "/c"
        fresh(APP, c)
        alone(cmd, c)
        setattr(formatted, tool, [read(c + "/shop/m%d.py" % i) for i in range(FILES)])
        wipe(HOME + "/.cache/black", c)
    r.two(*(Run(cmd, f) for f in folders))
    if r.damaged:
        write(folders[1] + "/shop/m5.py", UGLY % 5)
    for f in folders:
        have = [read(f + "/shop/m%d.py" % i) for i in range(FILES)]
        for i, (a, b) in enumerate(zip(have, getattr(formatted, tool))):
            r.bad("a file is gone", not os.path.exists(f + "/shop/m%d.py" % i))
            r.bad("a file is empty or cut off", os.path.exists(f + "/shop/m%d.py" % i) and len(a) < len(b) - 200)
            r.bad("a file was not formatted", a == UGLY % i)
        r.bad("a file is not as after one run", have != getattr(formatted, tool))
        r.bad("a file more is there", len(os.listdir(f + "/shop")) > FILES + 1 + os.path.exists(f + "/shop/__pycache__"))


@case
def black_two_folders(r):
    """black in two folders"""
    formatted(r, "black", (A, B))


@case
def black_same_folder(r):
    """black twice in one folder"""
    formatted(r, "black", (A, A))


@case
def isort_two_folders(r):
    """isort in two folders"""
    formatted(r, "isort", (A, B))


@case
def isort_same_folder(r):
    """isort twice in one folder"""
    formatted(r, "isort", (A, A))


@case
def isort_same_folder_in_place(r):
    """isort --overwrite-in-place twice in one folder"""
    formatted(r, "isort", (A, A), "--overwrite-in-place")


@case
def isort_beside_black(r):
    """isort beside black in one folder; is each file whole?"""
    fresh(APP, A)
    wipe(HOME + "/.cache/black")
    r.two(Run([BIN + "/isort", "-q", "shop"], A), Run([BIN + "/black", "-q", "shop"], A))
    if r.damaged:
        write(A + "/shop/m5.py", "")
    texts = [read(A + "/shop/m%d.py" % i) for i in range(FILES)]
    r.bad("a file is empty or cut off", any("x149" not in t for t in texts))
    r.note("one of the two lost its work in a file", any("a, b)" not in t or not t.startswith("import json") for t in texts))


def beside_edits(r, tool):
    """Somebody else saves files, one after the other, while the formatter works. Is each saved text still there?"""
    fresh(APP, A)
    wipe(HOME + "/.cache/black")
    one = Run([BIN + "/" + tool, "-q", "shop"], A)
    saved = []

    def edit():
        end = time.monotonic() + 60
        while time.monotonic() < end and (one.secs is None and one.code is None):
            for i in range(FILES):
                path = A + "/shop/m%d.py" % i
                old = read(path)
                if i not in saved and one.code is None:
                    # as an agent's edit tool: read, replace, write
                    write(path, old + "added_%d = [ 1,2 ]\n" % i)
                    saved.append(i)
                time.sleep(0.012)
            time.sleep(0.01)
    if r.how == "together":
        t = threading.Thread(target=edit)
        one.start()
        time.sleep(0.15 + r.delay / 2)
        t.start()
        one.thread.join(), t.join()
    else:
        one.work()
        for i in range(FILES):
            write(A + "/shop/m%d.py" % i, read(A + "/shop/m%d.py" % i) + "added_%d = [ 1,2 ]\n" % i)
            saved.append(i)
    r.runs.append(one)
    r.bad("the formatter failed", bool(one.code))
    if r.damaged:
        write(A + "/shop/m5.py", UGLY % 5)
    gone = [i for i in saved if "added_%d" % i not in read(A + "/shop/m%d.py" % i)]
    r.bad("a line that somebody saved is gone", bool(gone))
    for i in range(FILES):
        r.bad("a file is cut off", "x149" not in read(A + "/shop/m%d.py" % i))
    r.note("%d of %d saved lines gone" % (len(gone), len(saved)))


@case
def black_beside_an_edit(r):
    """black while somebody saves files"""
    beside_edits(r, "black")


# ---------------------------------------------------------------- checkers
def checker(r, cmd, folders, says):
    fresh(APP, *dict.fromkeys(folders))
    if r.damaged:
        write(folders[1] + "/wrong.py", "print(1)\n")
    want = Run(cmd, folders[0])
    want.work()
    r.two(Run(cmd, folders[0]), Run(cmd, folders[1]), exits=False)
    for x in r.runs:
        r.bad("a run did not find the two mistakes", any(w not in x.out for w in says))
        r.bad("another exit code or another answer than alone", x.code != want.code or lines(x.out) != lines(want.out))


def lines(out):
    return sorted(re.sub(r"\S*/together-\w+/[ab]/", "", l) for l in out.splitlines() if re.search(r":\d+:\d+", l))


@case
def pylint_two_folders(r):
    """pylint in two folders"""
    checker(r, [BIN + "/pylint", "--disable=all", "--enable=E,cyclic-import", "wrong.py", "shop"], (A, B), ["missing_name"])


@case
def pylint_same_folder(r):
    """pylint twice in one folder"""
    checker(r, [BIN + "/pylint", "--disable=all", "--enable=E,cyclic-import", "wrong.py", "shop"], (A, A), ["missing_name"])


@case
def pylint_score_two_folders(r):
    """pylint in two folders with the same package name: is 'previous run' that of the own folder?"""
    fresh(APP, A, B)
    wipe(HOME + "/.cache/pylint")
    write(B + "/wrong.py", "print(1)\n" * 5)
    cmd = [BIN + "/pylint", "--disable=missing-docstring,invalid-name", "wrong.py"]
    want = {}
    for f in (A, B):                                    # alone, twice each, with a cache of its own
        for _ in range(2):
            want[f] = score(alone(cmd, f, check=False, PYLINTHOME=f + "/.pylint").out)
    if r.how == "after":
        env = [{"PYLINTHOME": f + "/.pylint"} for f in (A, B)]
    else:
        env = [{}, {}]
        alone(cmd, A, check=False), alone(cmd, B, check=False)
    r.two(Run(cmd, A, **env[0]), Run(cmd, B, **env[1]), exits=False)
    for x, f in zip(r.runs, (A, B)):
        r.bad("the previous score is the other folder's", score(x.out) != want[f])


def score(out):
    return re.findall(r"rated at (\S+) \(previous run: (\S+),", out)


@case
def pyright_two_folders(r):
    """pyright in two folders"""
    checker(r, [BIN + "/pyright", "wrong.py", "shop"], (A, B), ["missing_name", "reportArgumentType"])


@case
def pyright_same_folder(r):
    """pyright twice in one folder"""
    checker(r, [BIN + "/pyright", "wrong.py", "shop"], (A, A), ["missing_name", "reportArgumentType"])


if __name__ == "__main__":
    main(__doc__, step=0.1, prepare=prepare)
