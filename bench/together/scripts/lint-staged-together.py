#!/usr/bin/env python3
"""What happens when two runs of lint-staged, oxlint, Stylelint, Knip or Changesets meet?

    python3 lint-staged-together.py --list
    python3 lint-staged-together.py staged-same-folder staged-beside-an-edit --rounds 10
    python3 lint-staged-together.py --all --json results.jsonl

Installs them from npm into a new temporary folder and deletes only that. Needs node, npm and git. Your git settings are not used.
"""
import json
import os
import re
import threading
import time

from pairs import A, B, BASE, ENV, HOME, Run, alone, case, change, clone, main, npm, read, wipe, write

WEB = BASE + "/web"
ENV.update(GIT_CONFIG_GLOBAL=HOME + "/.gitconfig", GIT_CONFIG_NOSYSTEM="1", CI="1")
FILES = 80


def git(*args, folder=A, check=True):
    return alone(["git"] + list(args), folder, check=check).out.strip()


def prepare():
    write(HOME + "/.gitconfig", "[user]\nname = t\nemail = t@example.org\n[init]\ndefaultBranch = main\n[gc]\nauto = 0\n[maintenance]\nauto = false\n")
    npm(WEB, "lint-staged", "oxlint", "stylelint", "stylelint-config-standard", "knip", "@changesets/cli", "typescript")
    write(WEB + "/.gitignore", "node_modules\n.from\n.stylelintcache\n")
    # the task of a hook: it takes a moment and changes the file, as a formatter does
    write(WEB + "/format.mjs", "import fs from 'node:fs';\nconst files = process.argv.slice(2).filter((a) => a.endsWith('.txt'));\nconst old = files.map((f) => fs.readFileSync(f, 'utf8'));\n"
          "if (process.env.SEEN) fs.writeFileSync(process.env.SEEN, 'at work');\n"
          "await new Promise((r) => setTimeout(r, 400));\nfiles.forEach((f, i) => fs.writeFileSync(f, old[i].replaceAll('ugly', 'pretty')));\n")
    write(WEB + "/lint-staged.config.mjs", "export default { '*.txt': 'node format.mjs' };\n")
    for n in ("one", "two", "three"):
        write(WEB + "/notes/%s.txt" % n, "".join("line %d of %s\n" % (i, n) for i in range(40)))
    for i in range(FILES):
        write(WEB + "/src/m%d.js" % i, "%sexport function f%d(a) {\n  debugger;\n  return a == %d;\n}\n" % ("import { f%d } from './m%d.js';\nf%d(1);\n" % (i + 1, i + 1, i + 1) if i % 40 != 39 else "", i, i))
        write(WEB + "/css/s%d.css" % i, "".join(".card-%d-%d {\n  color: #fff;\n  margin: %dpx;\n}\n\n" % (i, k, k + 1) for k in range(30))[:-1])
    write(WEB + "/index.js", "import { f0 } from './src/m0.js';\nf0(1);\n")
    write(WEB + "/unused.js", "export const nobody = 1;\n")
    write(WEB + "/.oxlintrc.json", json.dumps({"rules": {"no-debugger": "error", "eqeqeq": "error"}}))
    write(WEB + "/.stylelintrc.json", json.dumps({"extends": "stylelint-config-standard"}))
    write(WEB + "/.changeset/config.json", json.dumps({"changelog": "@changesets/cli/changelog", "commit": False, "access": "restricted", "baseBranch": "main", "privatePackages": {"version": True, "tag": False}}))
    for i in range(8):
        write(WEB + "/.changeset/tidy-shop-%d.md" % i, "---\n\"web\": %s\n---\n\nChange number %d.\n" % ("minor" if i == 3 else "patch", i))


# ---------------------------------------------------------------- lint-staged
def repo(worktree=False):
    if worktree and os.path.exists(A + "/.git"):
        wipe(B)
    clone(WEB, A)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "start")
    if worktree:
        wipe(B)
        git("worktree", "add", "-q", "-b", "other", B)
        os.symlink(WEB + "/node_modules", B + "/node_modules")
        with open(A + "/.git/info/exclude", "a") as f:
            f.write("node_modules\n")


def stage(folder, name, text="ugly staged line\n"):
    path = folder + "/notes/%s.txt" % name
    write(path, read(path) + text)
    git("add", path, folder=folder)


def commit(folder, message):
    """What a pre-commit hook does: lint-staged, and if it is happy, the commit."""
    return Run(["sh", "-c", "npx lint-staged && git commit -qm " + message], folder)


def in_commit(message, name, folder=A, branch="HEAD"):
    out = git("log", branch, "--format=%H", "--grep", message, folder=folder)
    return out and git("show", "%s:notes/%s.txt" % (out.split()[0], name), folder=folder) or ""


@case
def staged_two_worktrees(r):
    """lint-staged and a commit in two worktrees of one repository; both also have changes that are not staged"""
    repo(True)
    for f, n in ((A, "one"), (B, "two")):
        stage(f, n)
        write(f + "/notes/%s.txt" % n, "not staged in %s\n" % n + read(f + "/notes/%s.txt" % n))
    r.two(commit(A, "first"), commit(B, "second"))
    if r.damaged:
        write(B + "/notes/two.txt", "")
    for f, n, m in ((A, "one", "first"), (B, "two", "second")):
        r.bad("the commit does not have the formatted line", "pretty staged line" not in in_commit(m, n, f))
        r.bad("the commit has the line that was not staged", "not staged" in in_commit(m, n, f))
        r.bad("a change that was not staged is gone", "not staged in " + n not in read(f + "/notes/%s.txt" % n))
    r.note("a stash stayed behind", bool(git("stash", "list")))


@case
def staged_two_worktrees_failing(r):
    """the same, and in both worktrees the task fails: does each get its own files back?"""
    repo(True)
    for f, n in ((A, "one"), (B, "two")):
        write(f + "/lint-staged.config.mjs", "export default { '*.txt': ['node format.mjs', 'node -e process.exit(1)'] };\n")
        stage(f, n)
        write(f + "/notes/%s.txt" % n, "not staged in %s\n" % n + read(f + "/notes/%s.txt" % n))
    before = {(f, n): read(f + "/notes/%s.txt" % n) for f in (A, B) for n in ("one", "two")}
    r.two(commit(A, "first"), commit(B, "second"), exits=False)
    if r.damaged:
        write(B + "/notes/two.txt", "")
    r.bad("lint-staged did not fail", any(x.code == 0 for x in r.runs))
    for (f, n), text in before.items():
        r.bad("a file is not as it was before", read(f + "/notes/%s.txt" % n) != text)
        r.bad("a file has the other worktree's lines", (f == A) != (n == "one") and "staged" in read(f + "/notes/%s.txt" % n))
    r.note("a stash stayed behind", bool(git("stash", "list")))


@case
def staged_same_folder(r):
    """two agents in one folder: each stages its own file and runs lint-staged and git commit"""
    repo()
    def one(n, message):
        return Run(["sh", "-c", "printf 'ugly staged line\\n' >> notes/%s.txt && git add notes/%s.txt && npx lint-staged && git commit -qm %s" % (n, n, message)], A)
    r.two(one("one", "first"), one("two", "second"))
    if r.damaged:
        write(A + "/notes/two.txt", "")
    for n in ("one", "two"):
        have = read(A + "/notes/%s.txt" % n)
        r.bad("the line is gone from the folder", "staged line" not in have)
        r.bad("no commit has the formatted line", "pretty staged line" not in git("show", "HEAD:notes/%s.txt" % n, check=False))
    r.note("both files are in one commit", "staged line" in in_commit("first", "two") or not in_commit("first", "two"))
    r.note("a stash stayed behind", bool(git("stash", "list")))
    r.note("a stash holds a line that is not in the folder", "staged line" in git("stash", "show", "-p", check=False) and bool(r.wrong))


def beside(r, partly):
    """One commits; meanwhile another one saves a line in a file that is not part of the commit, and one in the file that is."""
    repo()
    stage(A, "one")
    if partly:
        write(A + "/notes/one.txt", "not staged\n" + read(A + "/notes/one.txt"))
    write(A + "/notes/three.txt", read(A + "/notes/three.txt") + "earlier, not staged\n")
    c = commit(A, "first")

    def edits():
        for i in range(12):
            time.sleep(0.12)
            write(A + "/notes/two.txt", read(A + "/notes/two.txt") + "saved %d\n" % i)
            write(A + "/notes/three.txt", read(A + "/notes/three.txt") + "saved %d\n" % i)
    if r.how == "together":
        t = threading.Thread(target=edits)
        c.start(), time.sleep(r.delay), t.start()
        c.thread.join(), t.join()
    else:
        c.work(), edits()
    r.runs.append(c)
    if r.damaged:
        write(A + "/notes/two.txt", "")
    r.bad("the commit failed", bool(c.code))
    r.bad("the commit does not have the formatted line", "pretty staged line" not in in_commit("first", "one"))
    for n in ("two", "three"):
        have = read(A + "/notes/%s.txt" % n)
        gone = [i for i in range(12) if "saved %d\n" % i not in have]
        r.bad("lines that somebody saved are gone (%s)" % ("a file with changes before" if n == "three" else "a file without"), bool(gone))
    r.bad("an earlier change is gone", "earlier, not staged" not in read(A + "/notes/three.txt"))
    if partly:
        r.bad("the unstaged part is gone", "not staged" not in read(A + "/notes/one.txt"))
    r.note("a stash stayed behind", bool(git("stash", "list")))


@case
def staged_beside_an_edit(r):
    """lint-staged and a commit, while another agent saves other files in the folder"""
    beside(r, False)


@case
def staged_partly_beside_an_edit(r):
    """the same, and the committed file is only partly staged (then lint-staged hides what is not)"""
    beside(r, True)


@case
def staged_same_file_beside_an_edit(r):
    """lint-staged with a formatter, while another agent saves the very file"""
    repo()
    stage(A, "one")
    c = commit(A, "first")
    c.env["SEEN"] = seen = BASE + "/seen"
    wipe(seen)
    if r.how == "together":
        c.start()
        while c.code is None and not read(seen):
            time.sleep(0.01)
        time.sleep(0.15)
    else:
        c.work()
    write(A + "/notes/one.txt", read(A + "/notes/one.txt") + "saved meanwhile\n")
    if r.how == "together":
        c.thread.join()
    r.runs.append(c)
    if r.damaged:
        write(A + "/notes/one.txt", "")
    r.bad("the commit failed", bool(c.code))
    r.bad("the line that somebody saved is gone", "saved meanwhile" not in read(A + "/notes/one.txt"))


# ---------------------------------------------------------------- linters
def linter(r, cmd, folders, count):
    clone(WEB, *dict.fromkeys(folders))
    if r.damaged:
        wipe(folders[1] + "/src", folders[1] + "/css", folders[1] + "/unused.js")
    r.two(Run(cmd, folders[0]), Run(cmd, folders[1]), exits=False)
    for x in r.runs:
        r.bad("a run did not find everything", not re.search(count, x.out) or x.code == 0)


OXLINT, KNIP = "npx oxlint src", "npx knip"


@case
def oxlint_two_folders(r):
    """oxlint in two folders"""
    linter(r, OXLINT, (A, B), "%d errors" % (2 * FILES))


@case
def oxlint_same_folder(r):
    """oxlint twice in one folder"""
    linter(r, OXLINT, (A, A), "%d errors" % (2 * FILES))


@case
def knip_two_folders(r):
    """knip in two folders"""
    linter(r, KNIP, (A, B), r"unused\.js")


@case
def knip_same_folder(r):
    """knip twice in one folder"""
    linter(r, KNIP, (A, A), r"unused\.js")


@case
def oxlint_fix_same_folder(r):
    """oxlint --fix-suggestions twice in one folder: are the files whole afterwards?"""
    clone(WEB, A)
    r.two(*(Run("npx oxlint --fix-suggestions --fix-dangerously src", A) for _ in "ab"), exits=False)
    if r.damaged:
        write(A + "/src/m5.js", "")
    for i in range(FILES):
        r.bad("a file is cut off", not read(A + "/src/m%d.js" % i).endswith("}\n"))
    left = Run(OXLINT, A)
    left.work()
    r.bad("not everything was repaired", "debugger" in "".join(read(A + "/src/m%d.js" % i) for i in range(FILES)))


CSS = 'npx stylelint css/*.css --cache'


def stylelint(folder):
    return Run(["sh", "-c", CSS], folder)


def css(r, folders):
    clone(WEB, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/css/s7.css", "color: #fff", "colr: #fff")
        if r.damaged:
            change(f + "/css/s7.css", "colr: #fff", "color: #fff")
    r.two(*(stylelint(f) for f in folders), exits=False)
    for f in folders:                                       # and with the cache they left
        last = stylelint(f)
        last.work()
        r.runs.append(last)
    for x in r.runs:
        r.bad("a run did not find the mistake", x.code != 2 or "colr" not in x.out)


@case
def stylelint_two_folders(r):
    """stylelint --cache in two folders"""
    css(r, (A, B))


@case
def stylelint_same_folder(r):
    """stylelint --cache twice in one folder"""
    css(r, (A, A))


@case
def stylelint_cache_beside_an_edit(r):
    """stylelint --cache, and a file gets a mistake while it runs; does the next run find it?"""
    clone(WEB, A)
    one, places = stylelint(A), range(0, FILES, 4)

    def edit():
        for i in places:
            change(A + "/css/s%d.css" % i, "color: #fff", "colr: #fff")
            time.sleep(0.01)
    if r.how == "together":
        one.start()
        time.sleep(0.2 + r.delay)
        edit()
        one.thread.join()
    else:
        one.work(), edit()
    if r.damaged:
        for i in places:
            change(A + "/css/s%d.css" % i, "colr: #fff", "color: #fff")
    last = stylelint(A)
    last.work()
    r.runs.append(last)
    found = last.out.count("colr")
    r.bad("the next run does not find every mistake", found < len(places))
    if found < len(places):
        r.note("found %d of %d" % (found, len(places)))


# ---------------------------------------------------------------- Changesets
@case
def changeset_version_two_folders(r):
    """changeset version in two folders"""
    versions(r, (A, B))


@case
def changeset_version_same_folder(r):
    """changeset version twice in one folder"""
    versions(r, (A, A))


def versions(r, folders):
    clone(WEB, *dict.fromkeys(folders))
    # (in one folder the later one may find nothing left to do, and says so with exit code 1)
    r.two(*(Run("npx changeset version", f) for f in folders), exits=False)
    for x in r.runs:
        r.bad("a command failed", bool(x.code) and "No unreleased changesets found" not in x.out)
    for f in dict.fromkeys(folders):
        log = read(f + "/CHANGELOG.md")
        if r.damaged:
            log = log.replace("Change number 5.", "")
        r.bad("the version is not 1.1.0", json.loads(read(f + "/package.json") or "{}").get("version") != "1.1.0")
        r.bad("a change is missing in CHANGELOG.md", any("Change number %d." % i not in log for i in range(8)))
        r.bad("a change is in CHANGELOG.md twice", any(log.count("Change number %d." % i) > 1 for i in range(8)))


@case
def changeset_add_same_folder(r):
    """changeset add --empty twice in one folder"""
    clone(WEB, A)
    r.two(*(Run("npx changeset add --empty", A) for _ in "ab"))
    r.bad("a file is missing", len([n for n in os.listdir(A + "/.changeset") if n.endswith(".md")]) != 10 or r.damaged)


if __name__ == "__main__":
    main(__doc__, step=0.1, prepare=prepare)
