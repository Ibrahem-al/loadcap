#!/usr/bin/env python3
"""What happens when git (or a hook manager, or Git LFS) runs twice at the same time?

    python3 git-together.py --list
    python3 git-together.py commit-worktrees stash-worktrees --rounds 10
    python3 git-together.py --all --json results.json
    python3 git-together.py fetch --git /path/to/another/git

Python 3.9 or newer on macOS or Linux; git in PATH or --git. Some cases also need
git-lfs, pre-commit, lefthook or husky's folder (--husky DIR, the unpacked npm
package, and node); a case whose tool is missing is skipped. Everything happens in
one new temporary folder. Your own repositories, git settings and caches are not used.

Each round builds a new small repository, runs both sides one after the other (the
control) and, in another new repository, both sides together, with the same checks.
"""

import argparse
import collections
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

MARK = ".made-by-git-together"
CASES = {}


def case(needs=()):
    def add(function):
        CASES[function.__name__.replace("_", "-")] = (function, needs)
        return function
    return add


class Round:
    """One new repository with worktrees, and what happened in it."""

    def __init__(self, world, together, files=200):
        self.w, self.together = world, together
        self.dir = world.new()
        self.env = world.env
        self.bad, self.failed, self.count, self.messages = [], 0, 0, collections.Counter()
        self.seconds = 0.0
        self.lock = threading.Lock()
        self.repo = self.dir / "main"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main", *world.init)
        for n in range(files):
            path = self.repo / f"src/d{n % 20}/f{n}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(f"line {i} of {n}\n" for i in range(40)))
        self.git("add", ".")
        self.git("commit", "-q", "-m", "start")

    def git(self, *args, cwd=None, ok=True, env=None):
        done = subprocess.run([self.w.git, "-c", "maintenance.auto=false", *map(str, args)], cwd=cwd or self.repo, env=env or self.env,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if ok and done.returncode:
            raise SystemExit(f"preparing failed: git {args}\n{done.stdout}{done.stderr}")
        return done.stdout.strip() if ok else done

    def trees(self, *names):
        made = []
        for name in names:
            self.git("worktree", "add", "-q", "-b", name, self.dir / name)
            made.append(self.dir / name)
        return made

    def run(self, command, cwd, env=None):
        """One measured command; a failure is counted, with the first line that says why."""
        command = [self.w.git if c == "git" else str(c) for c in command]
        done = subprocess.run(command, cwd=cwd, env=env or self.env, text=True, errors="replace",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        with self.lock:
            self.count += 1
            if done.returncode:
                self.failed += 1
                lines = [x for x in done.stdout.splitlines() if re.search(r"error|fatal|cannot|could not|unable", x, re.I)]
                line = (lines or done.stdout.strip().splitlines() or [f"exit {done.returncode}, no text"])[0]
                self.messages[self.plain(line)] += 1
        return done

    def plain(self, text):
        text = text.replace(str(self.dir), "<dir>")
        text = re.sub(r"on machine '[^']*' pid \d+", "on machine '<name>' pid <n>", text)
        text = re.sub(r"objects/[0-9a-f]{2}/[0-9a-f]+", "objects/<id>", text)
        text = re.sub(r"\b([0-9a-f]{64}|[0-9a-f]{40})\b", "<id>", text)
        return re.sub(r"\b(feature|topic|one|two)-\d+", r"\1-<n>", text)

    def both(self, *sides):
        """Run the sides together or, for the control, one after the other."""
        start = time.monotonic()
        if self.together:
            gate, broken = threading.Barrier(len(sides)), []

            def go(side):
                gate.wait()
                try:
                    side()
                except BaseException as e:  # shown below: a fault of this script, not of the tool
                    broken.append(e)
            threads = [threading.Thread(target=go, args=(s,)) for s in sides]
            [t.start() for t in threads]
            [t.join() for t in threads]
            if broken:
                raise broken[0]
        else:
            for side in sides:
                side()
        self.seconds = time.monotonic() - start

    def wrong(self, text):
        self.bad.append(self.plain(str(text)))

    def whole(self):
        for _ in range(3):       # git tidies up in the background after a commit: only what stays missing counts
            done = self.git("fsck", "--no-dangling", "--no-progress", ok=False)
            if not done.returncode:
                return
            time.sleep(1)
        if done.returncode:
            self.wrong("fsck: " + (done.stderr or done.stdout).splitlines()[0])


class World:
    def __init__(self, root, args):
        self.root, self.git, self.init = root, args.git, []
        self.husky = os.path.abspath(args.husky) if args.husky else None
        self.steps = args.steps
        self.count = 0
        home = root / "home"
        home.mkdir(exist_ok=True)
        (home / "gitconfig").write_text(
            "[user]\n\tname = Trial\n\temail = trial@example.invalid\n[protocol \"file\"]\n\tallow = always\n"
            "[advice]\n\tdetachedHead = false\n" + "".join(f"[{k.rsplit('.', 1)[0]}]\n\t{k.rsplit('.', 1)[1]} = {v}\n"
                                                              for k, v in (s.split("=", 1) for s in args.config)))
        keep = {k: v for k, v in os.environ.items() if k in ("LANG", "LC_ALL", "USER", "LOGNAME", "PATH")}
        folder = str(pathlib.Path(args.git).resolve().parent) if os.sep in args.git else ""
        self.env = dict(keep, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"),
                        TMPDIR=str(root / "tmp"), GIT_CONFIG_GLOBAL=str(home / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                        PRE_COMMIT_HOME=str(home / "pre-commit"), GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", NO_COLOR="1")
        if folder:
            self.env["PATH"] = folder + os.pathsep + keep["PATH"]
        (root / "tmp").mkdir(exist_ok=True)

    def new(self):
        self.count += 1
        path = self.root / "rounds" / f"{self.count:04d}"
        path.mkdir(parents=True)
        return path

    def remove(self, path):
        real, root = pathlib.Path(path).resolve(), self.root.resolve()
        if not (root / MARK).is_file() or (root / "rounds") not in real.parents:
            raise SystemExit(f"refusing to delete {real}")
        shutil.rmtree(real, ignore_errors=True)


def commits(r, where, name, how="plain", steps=None, env=None):
    """Write, add and commit one new file, again and again. Returns what git said yes to."""
    done = []
    for n in range(steps or r.w.steps):
        (where / f"{name}-{n}.txt").write_text(f"{name} {n}\n")
        if how == "only":            # an agent that names its files in the commit
            r.run(["git", "add", "-N", f"{name}-{n}.txt"], where, env)
            code = r.run(["git", "commit", "-q", "-m", f"{name} {n}", "--", f"{name}-{n}.txt"], where, env).returncode
        else:
            code = r.run(["git", "add", f"{name}-{n}.txt"], where, env).returncode
            code = r.run(["git", "commit", "-q", "-m", f"{name} {n}"], where, env).returncode or code
        if not code:
            done.append(f"{name} {n}")
    return done


def foreign(r, where, names, since="main"):
    """Commits that contain a file which belongs to the other side."""
    found = 0
    for block in r.git("log", "--format=%x01%s", "--name-only", f"{since}..HEAD", cwd=where).split("\x01")[1:]:
        subject, *files = [x for x in block.splitlines() if x]
        side = subject.split()[0]
        found += any(f.startswith(other + "-") for f in files for other in names if other != side)
    return found


# ------------------------------------------------------------------ git

@case()
def commit_worktrees(r):
    """git add + commit in two worktrees of one repository"""
    a, b = r.trees("one", "two")
    r.both(lambda: commits(r, a, "one"), lambda: commits(r, b, "two"))
    if r.failed:
        r.wrong("a command failed")
    r.whole()
    for tree, name in ((a, "one"), (b, "two")):
        count = r.git("rev-list", "--count", "main..HEAD", cwd=tree, ok=False)
        if count.returncode:
            r.wrong("the history of a branch can't be read any more")
        elif int(count.stdout) != r.w.steps:
            r.wrong(f"{int(count.stdout)} commits instead of {r.w.steps}")
        elif foreign(r, tree, ("one", "two")):
            r.wrong("foreign file in a commit")


def same_folder(r, how):
    r.git("tag", "begin")
    r.both(lambda: commits(r, r.repo, "one", how), lambda: commits(r, r.repo, "two", how))
    n = foreign(r, r.repo, ("one", "two"), "begin")
    if n:
        r.wrong("commits with the other side's file")
        r.messages["(commits with the other side's file)"] += n
    r.whole()
    if r.failed:
        r.wrong("a command failed")


@case()
def commit_same_folder(r):
    """git add + commit twice in the same folder"""
    same_folder(r, "plain")


@case()
def commit_same_folder_only(r):
    """the same, each commit names its own file: git commit -m ... -- FILE"""
    same_folder(r, "only")


@case()
def commit_same_folder_retry(r):
    """the same, each commit names its file; when add or commit is refused, both again after 0.1 s"""
    r.git("tag", "begin")

    def side(name):
        for n in range(r.w.steps):
            file = f"{name}-{n}.txt"
            (r.repo / file).write_text(f"{name} {n}\n")
            for _ in range(100):
                if not r.git("add", "-N", file, ok=False).returncode and not r.git(
                        "commit", "-q", "-m", f"{name} {n}", "--", file, ok=False).returncode:
                    break
                r.messages["(tried again)"] += 1
                time.sleep(0.1)
            else:
                r.wrong("still refused after 100 tries")
    r.both(lambda: side("one"), lambda: side("two"))
    if foreign(r, r.repo, ("one", "two"), "begin"):
        r.wrong("commits with the other side's file")
    if int(r.git("rev-list", "--count", "begin..HEAD")) != 2 * r.w.steps:
        r.wrong("wrong number of commits")
    r.whole()


@case()
def commit_same_folder_own_index(r):
    """the same folder, each side with its own GIT_INDEX_FILE"""
    r.git("tag", "begin")
    sides = []
    for name in ("one", "two"):
        index = r.repo / ".git" / f"index-{name}"
        shutil.copy(r.repo / ".git/index", index)
        env = dict(r.env, GIT_INDEX_FILE=str(index))
        sides.append(lambda name=name, env=env: commits(r, r.repo, name, env=env))
    r.both(*sides)
    head = r.git("ls-tree", "--name-only", "HEAD").split()
    gone = sum(f"{s}-{n}.txt" not in head for s in ("one", "two") for n in range(r.w.steps))
    if gone:
        r.wrong("files of finished commits are missing in the last commit")
    if r.failed:
        r.wrong("a command failed")


def add_beside_status(r, **more):
    env = dict(r.env, **more)
    stop = threading.Event()
    files = [r.repo / f"src/d{n % 20}/f{n}.txt" for n in range(200)]

    def add():
        for n in range(r.w.steps * 2):
            files[n].write_text(f"new {n}\n")
            r.run(["git", "add", files[n]], r.repo)
        stop.set()

    def status():
        for _ in range(400):
            [os.utime(f) for f in files[100:]]      # as an editor or formatter does that saves without a change
            r.run(["git", "status", "--short"], r.repo, env)
            if stop.is_set():
                break
            if not r.together and _ > 5:
                break
    r.both(add, status)
    if r.failed:
        r.wrong("a command failed")


@case()
def add_beside_status_plain(r):
    """git add beside git status, same folder"""
    add_beside_status(r)


@case()
def add_beside_status_no_locks(r):
    """the same, git status with GIT_OPTIONAL_LOCKS=0"""
    add_beside_status(r, GIT_OPTIONAL_LOCKS="0")


def fetching(r, command, branches=40):
    r.git("clone", "-q", "--bare", r.repo, r.dir / "server.git")
    r.git("remote", "add", "origin", r.dir / "server.git")
    a, b = r.trees("one", "two")
    head = r.git("rev-parse", "HEAD")
    for n in range(branches):
        r.git("push", "-q", "origin", f"{head}:refs/heads/topic-{n}") if n == 0 else None
    r.git("push", "-q", "origin", *[f"{head}:refs/heads/topic-{n}" for n in range(1, branches)])
    r.git("fetch", "-q")
    r.git("clone", "-q", r.dir / "server.git", r.dir / "colleague")
    c = r.dir / "colleague"
    (c / "new.txt").write_text("new\n")
    r.git("add", ".", cwd=c)
    r.git("commit", "-q", "-m", "new", cwd=c)
    r.git("push", "-q", "origin", *[f"HEAD:refs/heads/topic-{n}" for n in range(branches)], cwd=c)
    new = r.git("rev-parse", "HEAD", cwd=c)
    r.both(lambda: r.run(command, a), lambda: r.run(command, b))
    have = r.git("for-each-ref", "--format=%(objectname)", "refs/remotes/origin/topic-*").split()
    if have.count(new) != branches:
        r.wrong("some branches are still old after both ended")
    if r.failed:
        r.wrong("a fetch failed")
    if r.run(command, a).returncode:
        r.wrong("the next fetch alone fails too")


@case()
def fetch(r):
    """git fetch in two worktrees, 40 changed branches"""
    fetching(r, ["git", "fetch", "-q"])


@case()
def fetch_long_lock(r):
    """the same with core.filesRefLockTimeout=10000"""
    fetching(r, ["git", "-c", "core.filesRefLockTimeout=10000", "fetch", "-q"])


@case()
def fetch_one_branch(r):
    """git fetch origin of two different branches, two worktrees"""
    r.git("clone", "-q", "--bare", r.repo, r.dir / "server.git")
    r.git("remote", "add", "origin", r.dir / "server.git")
    a, b = r.trees("one", "two")
    r.git("push", "-q", "origin", "HEAD:refs/heads/topic-1", "HEAD:refs/heads/topic-2")
    r.both(lambda: r.run(["git", "fetch", "-q", "origin", "topic-1"], a), lambda: r.run(["git", "fetch", "-q", "origin", "topic-2"], b))
    if r.failed:
        r.wrong("a fetch failed")


def many_worktrees(r, *extra, config=()):
    r.git("clone", "-q", "--bare", r.repo, r.dir / "server.git")
    r.git("remote", "add", "origin", r.dir / "server.git")
    r.git("fetch", "-q")
    names = [f"feature-{n}" for n in range(8)]
    r.both(*[lambda n=n: r.run(["git", *config, "worktree", "add", *extra, "-b", n, r.dir / n, "origin/main"], r.repo) for n in names])
    for n in names:
        if not (r.dir / n / "src/d0/f0.txt").is_file():
            r.wrong("a worktree is missing")
        elif not extra and r.git("config", f"branch.{n}.merge", ok=False).returncode:
            r.wrong("a branch has no upstream")
    if r.failed:
        r.wrong("a command failed")


@case()
def worktree_add_8(r):
    """8 x git worktree add -b NAME DIR origin/main at once"""
    many_worktrees(r)


@case()
def worktree_add_8_no_track(r):
    """the same with --no-track (nothing is written to .git/config)"""
    many_worktrees(r, "--no-track")


@case()
def stash_worktrees(r):
    """git stash, short work, git stash pop in two worktrees"""
    a, b = r.trees("one", "two")

    def side(where, name):
        for n in range(max(r.w.steps // 4, 3)):
            path = where / "src/d0/f0.txt"
            path.write_text(f"{name} {n}\n")
            r.run(["git", "stash", "-q"], where)
            time.sleep(0.05)                       # git pull, a test run, ...
            r.run(["git", "stash", "pop", "-q"], where)
            if path.read_text() != f"{name} {n}\n":
                r.wrong("a worktree got back something else than it had put away")
            r.git("checkout", "-q", "-f", "HEAD", "--", ".", cwd=where, ok=False)
    r.both(lambda: side(a, "one"), lambda: side(b, "two"))


@case()
def stash_worktrees_by_id(r):
    """the same with git stash create / git stash apply ID, which leave the shared list alone"""
    a, b = r.trees("one", "two")

    def side(where, name):
        for n in range(max(r.w.steps // 4, 3)):
            path = where / "src/d0/f0.txt"
            path.write_text(f"{name} {n}\n")
            commit = r.run(["git", "stash", "create"], where).stdout.strip()
            r.run(["git", "reset", "-q", "--hard"], where)
            time.sleep(0.05)
            r.run(["git", "stash", "apply", "-q", commit], where)
            if path.read_text() != f"{name} {n}\n":
                r.wrong("a worktree got back something else than it had put away")
            r.git("checkout", "-q", "-f", "HEAD", "--", ".", cwd=where, ok=False)
    r.both(lambda: side(a, "one"), lambda: side(b, "two"))
    if r.failed:
        r.wrong("a command failed")


@case()
def rebase_worktrees(r):
    """git rebase main in two worktrees"""
    a, b = r.trees("one", "two")
    for tree, name in ((a, "one"), (b, "two")):
        commits(r, tree, name)
    (r.repo / "main.txt").write_text("main\n")
    r.git("add", ".")
    r.git("commit", "-q", "-m", "main moves")
    r.both(lambda: r.run(["git", "rebase", "-q", "main"], a), lambda: r.run(["git", "rebase", "-q", "main"], b))
    for tree in (a, b):
        if int(r.git("rev-list", "--count", "main..HEAD", cwd=tree)) != r.w.steps:
            r.wrong("commits missing after the rebase")
    if r.failed:
        r.wrong("a rebase failed")
    r.whole()


@case()
def rebase_beside_commit(r):
    """git rebase beside git add + commit, same folder"""
    a, = r.trees("one")
    commits(r, a, "one", steps=60)
    (r.repo / "main.txt").write_text("main\n")
    r.git("add", ".")
    r.git("commit", "-q", "-m", "main moves")
    before = r.failed
    said = []
    r.both(lambda: r.run(["git", "rebase", "-q", "main"], a), lambda: said.extend(commits(r, a, "two", steps=5)))
    subjects = r.git("log", "--format=%s", "one").splitlines()
    if [s for s in said if s not in subjects]:
        r.wrong("a finished commit is not on the branch")
    if len([s for s in subjects if s.startswith("one ")]) != 60:
        r.wrong("commits of the rebased branch are missing")
    if r.failed > before:
        r.wrong("a command failed")


@case()
def gc_twice(r):
    """git gc in two worktrees"""
    a, b = r.trees("one", "two")
    commits(r, a, "one")
    commits(r, b, "two")
    r.both(lambda: r.run(["git", "gc", "-q"], a), lambda: r.run(["git", "gc", "-q"], b))
    if r.failed:
        r.wrong("a gc failed")
    r.whole()


def gc_beside(r, *command):
    a, b = r.trees("one", "two")
    commits(r, a, "one", steps=10)
    said, stop = [], threading.Event()

    def work():
        said.extend(commits(r, a, "two"))
        stop.set()

    def gc():
        for _ in range(200):
            r.run(["git", *command], b)
            if stop.is_set() or not r.together:
                break
    r.both(work, gc)
    if len(said) != r.w.steps:
        r.wrong("a commit failed")
    if r.failed:
        r.wrong("a command failed")
    r.whole()


@case()
def gc_beside_commit(r):
    """git gc in one worktree, commits in another"""
    gc_beside(r, "gc", "-q")


@case()
def gc_by_maintenance_beside_commit(r):
    """the same, but git maintenance run --task=gc instead of git gc"""
    gc_beside(r, "maintenance", "run", "--quiet", "--task=gc")


@case()
def gc_prune_now_beside_commit(r):
    """git gc --prune=now in one worktree, commits in another"""
    gc_beside(r, "gc", "-q", "--prune=now")


@case()
def branches_worktrees(r):
    """create and delete packed branches in two worktrees"""
    a, b = r.trees("one", "two")
    for s in ("one", "two"):
        for n in range(r.w.steps):
            r.git("branch", f"old-{s}-{n}")
    r.git("pack-refs", "--all")

    def side(where, s):
        for n in range(r.w.steps):
            r.run(["git", "branch", "-q", "-D", f"old-{s}-{n}"], where)
            r.run(["git", "branch", f"new-{s}-{n}"], where)
    r.both(lambda: side(a, "one"), lambda: side(b, "two"))
    if r.failed:
        r.wrong("a command failed")
    names = r.git("for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    if len(names) != 3 + 2 * r.w.steps:
        r.wrong("wrong number of branches")


# ------------------------------------------------------------------ Git LFS

def lfs_repo(r, files=60, size=400_000):
    """A repository whose .bin files are in LFS, a server folder, and nothing cached here."""
    r.run(["git", "lfs", "install", "--local"], r.repo)
    r.run(["git", "lfs", "track", "*.bin"], r.repo)
    for n in range(files):
        (r.repo / f"big{n}.bin").write_bytes(os.urandom(64) * (size // 64))
    r.git("add", ".")
    r.git("commit", "-q", "-m", "big files")
    r.git("clone", "-q", "--bare", r.repo, r.dir / "server.git")
    r.git("remote", "add", "origin", f"file://{r.dir / 'server.git'}")
    r.git("lfs", "push", "--all", "origin")


def lfs_whole(r, where):
    done = r.git("lfs", "ls-files", cwd=where)
    if any(line.split()[1] == "-" for line in done.splitlines()):
        r.wrong("a file is still only a pointer")
    if r.git("status", "--porcelain", cwd=where):
        r.wrong("git status is not clean")
    if r.git("lfs", "fsck", cwd=where, ok=False).returncode:
        r.wrong("git lfs fsck finds damage")


def lfs_clone(r):
    env = dict(r.env, GIT_LFS_SKIP_SMUDGE="1")
    r.git("clone", "-q", f"file://{r.dir / 'server.git'}", r.dir / "clone", env=env)
    c = r.dir / "clone"
    r.git("lfs", "install", "--local", cwd=c)
    return c, env


@case(["git-lfs"])
def lfs_pull_worktrees(r):
    """git lfs pull in two worktrees, nothing downloaded yet"""
    lfs_repo(r)
    c, env = lfs_clone(r)
    for name in ("one", "two"):
        r.git("worktree", "add", "-q", "-b", name, r.dir / name, cwd=c, env=env)
    a, b = r.dir / "one", r.dir / "two"
    r.both(lambda: r.run(["git", "lfs", "pull"], a), lambda: r.run(["git", "lfs", "pull"], b))
    if r.failed:
        r.wrong("a pull failed")
    lfs_whole(r, a)
    lfs_whole(r, b)


@case(["git-lfs"])
def lfs_pull_same_folder(r):
    """git lfs pull twice in the same folder"""
    lfs_repo(r)
    c, _ = lfs_clone(r)
    r.both(lambda: r.run(["git", "lfs", "pull"], c), lambda: r.run(["git", "lfs", "pull"], c))
    if r.failed:
        r.wrong("a pull failed")
    lfs_whole(r, c)


@case(["git-lfs"])
def lfs_track_twice(r):
    """git lfs track of two patterns at once, same folder"""
    r.run(["git", "lfs", "install", "--local"], r.repo)
    for n in range(5):
        r.both(lambda: r.run(["git", "lfs", "track", f"*.one{n}"], r.repo), lambda: r.run(["git", "lfs", "track", f"*.two{n}"], r.repo))
        text = (r.repo / ".gitattributes").read_text()
        if f"*.one{n} " not in text or f"*.two{n} " not in text:
            r.wrong("a pattern is missing although both said success")
    if r.failed:
        r.wrong("a command failed")


@case(["git-lfs"])
def lfs_prune_beside_commit(r):
    """git lfs prune in one worktree; add + commit of new LFS files in another"""
    lfs_repo(r, files=10)
    a, b = r.trees("one", "two")
    stop = threading.Event()

    def work():
        for n in range(r.w.steps // 2):
            (a / f"new{n}.bin").write_bytes(os.urandom(100_000))
            r.run(["git", "add", f"new{n}.bin"], a)
            time.sleep(0.05)
            r.run(["git", "commit", "-q", "-m", f"new {n}"], a)
        stop.set()

    def prune():
        while True:
            r.run(["git", "lfs", "prune"], b)
            if stop.is_set() or not r.together:
                break
    r.both(work, prune)
    if r.failed:
        r.wrong("a command failed")
    done = r.git("lfs", "fsck", "--objects", "main..one", cwd=a, ok=False)
    if done.returncode:
        r.wrong("an unpushed LFS object is gone")


# ------------------------------------------------------------------ hook managers

def slow_hook(r, seconds=0.4):
    script = r.repo / "slow.sh"
    script.write_text(f"#!/bin/sh\nsleep {seconds}\nexit 0\n")
    script.chmod(0o755)


def partial(r, tree, name):
    """A file that is staged in part: one change in the index, a later one only in the folder."""
    path = tree / "src/d0/f0.txt"
    lines = path.read_text().splitlines(keepends=True)
    lines[2] = f"{name} staged\n"
    path.write_text("".join(lines))
    r.git("add", path, cwd=tree)
    lines[30] = f"{name} not staged yet\n"
    path.write_text("".join(lines))
    return path, "".join(lines)


def two_commits(r):
    a, b = r.trees("one", "two")
    want = [partial(r, a, "one"), partial(r, b, "two")]
    r.both(lambda: r.run(["git", "commit", "-q", "-m", "one"], a), lambda: r.run(["git", "commit", "-q", "-m", "two"], b))
    if r.failed:
        r.wrong("a commit failed")
    for (path, text), tree, name in zip(want, (a, b), ("one", "two")):
        if path.read_text() != text:
            r.wrong("unstaged work is different after the commit")
        if f"{name} staged\n" not in r.git("show", "HEAD:src/d0/f0.txt", cwd=tree) + "\n":
            r.wrong("the commit has other content")
    if r.git("stash", "list"):
        r.wrong("an entry is left in git stash list")


def edit_during_commit(r):
    """One agent commits its file; another one, in the same folder, goes on working in its own file."""
    mine, other = r.repo / "src/d1/f1.txt", r.repo / "src/d2/f2.txt"
    mine.write_text("mine\n")
    r.git("add", mine)
    other.write_text(other.read_text() + "first line of the other one\n")
    last = {}

    def commit():
        r.run(["git", "commit", "-q", "-m", "mine"], r.repo)

    def edit():
        time.sleep(r.w.pause)
        text = other.read_text()
        last["seen"] = "first line of the other one" in text
        text += "second line of the other one\n"
        other.write_text(text)
        last["written"] = text
    r.both(commit, edit)
    text = other.read_text()
    if not last["seen"]:
        r.wrong("while the hook runs, the other one's unstaged work is not in its file")
    if "second line" not in text:
        r.wrong("what the other one wrote during the hook is gone")
    if "first line" not in text:
        r.wrong("what the other one had before is gone")
    if r.failed:
        r.wrong("the commit failed")


def use_pre_commit(r, language="system", **more):
    slow_hook(r)
    (r.repo / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - {id: slow, name: slow, entry: ./slow.sh, language: %s, pass_filenames: false}\n" % language)
    r.git("add", ".")
    r.git("commit", "-q", "-m", "hooks")
    r.run(["pre-commit", "install"], r.repo)


@case(["pre-commit"])
def pre_commit_worktrees(r):
    """pre-commit: commits with partly staged files in two worktrees"""
    use_pre_commit(r)
    two_commits(r)


@case(["pre-commit"])
def pre_commit_edit_during_commit(r):
    """pre-commit: somebody else edits another file of the same folder while the hook runs"""
    use_pre_commit(r)
    edit_during_commit(r)


@case(["pre-commit"])
def pre_commit_first_install(r):
    """pre-commit: first run in two worktrees, the hook's environment must be made (needs PyPI the first time)"""
    tool = r.dir / "hook"
    tool.mkdir()
    (tool / "setup.py").write_text("from setuptools import setup\nsetup(name='hook-trial', version='1', py_modules=['hooktrial'],"
                                   " entry_points={'console_scripts': ['hook-trial=hooktrial:main']})\n")
    (tool / "hooktrial.py").write_text("def main():\n    print('hook ran')\n")
    (tool / ".pre-commit-hooks.yaml").write_text("- {id: trial, name: trial, entry: hook-trial, language: python, pass_filenames: false, verbose: true}\n")
    r.git("init", "-q", cwd=tool)
    r.git("add", ".", cwd=tool)
    r.git("commit", "-q", "-m", "hook", cwd=tool)
    rev = r.git("rev-parse", "HEAD", cwd=tool)
    (r.repo / ".pre-commit-config.yaml").write_text(f"repos:\n- repo: {tool}\n  rev: {rev}\n  hooks: [{{id: trial}}]\n")
    r.git("add", ".")
    r.git("commit", "-q", "-m", "hooks")
    a, b = r.trees("one", "two")
    env = dict(r.env, PRE_COMMIT_HOME=str(r.dir / "pre-commit"))
    out = []
    command = ["pre-commit", "run", "--all-files"]
    r.both(lambda: out.append(r.run(command, a, env)), lambda: out.append(r.run(command, b, env)))
    if r.failed or any("hook ran" not in o.stdout for o in out):
        r.wrong("a run failed")
    for o in out:
        if "Locking pre-commit directory" in o.stdout:
            r.messages["[INFO] Locking pre-commit directory (one waited for the other)"] += 1


@case(["lefthook"])
def lefthook_worktrees(r):
    """lefthook: commits with partly staged files in two worktrees"""
    use_lefthook(r)
    two_commits(r)


@case(["lefthook"])
def lefthook_edit_during_commit(r):
    """lefthook: somebody else edits another file of the same folder while the hook runs"""
    use_lefthook(r)
    edit_during_commit(r)


def use_lefthook(r):
    slow_hook(r)
    (r.repo / "lefthook.yml").write_text("pre-commit:\n  jobs:\n    - run: ./slow.sh\n")
    r.git("add", ".")
    r.git("commit", "-q", "-m", "hooks")
    r.run(["lefthook", "install"], r.repo)


def husky_side(r, tree):
    return r.run(["node", pathlib.Path(r.w.husky) / "bin.js"], tree)


def husky_repo(r, names):
    (r.repo / ".husky").mkdir()
    (r.repo / ".husky/pre-commit").write_text("echo the hook says no\nexit 1\n")
    r.git("add", ".")
    r.git("commit", "-q", "-m", "hooks")
    return r.trees(*names)


def husky_check(r, trees):
    for tree in trees:
        if r.git("commit", "-q", "--allow-empty", "-m", "try", cwd=tree, ok=False).returncode == 0:
            r.wrong("a worktree has no hooks: a commit went through that the hook forbids")


@case(["node", "husky"])
def husky_install_worktrees(r):
    """husky (as npm install runs it) in 6 worktrees at once"""
    trees = husky_repo(r, [f"feature-{n}" for n in range(6)])
    out = []
    r.both(*[lambda t=t: out.append(husky_side(r, t)) for t in trees])
    for o in out:
        if o.stdout.strip():
            r.messages[f"exit {o.returncode}: " + r.plain(o.stdout.strip().splitlines()[0])] += 1
    husky_check(r, trees)


@case(["node", "husky"])
def husky_new_worktree(r):
    """husky installed in the main folder only; commit in a new worktree without npm install"""
    trees = husky_repo(r, ["one"])
    r.both(lambda: husky_side(r, r.repo))
    husky_check(r, [r.repo])
    if r.bad:
        raise SystemExit("the hook doesn't work in the main folder")
    husky_check(r, trees)


# ------------------------------------------------------------------ the frame

def missing(needs, args):
    for need in needs:
        if need == "husky":
            if not (args.husky and (pathlib.Path(args.husky) / "bin.js").is_file()):
                return need
        elif need == "git-lfs":
            if not shutil.which("git-lfs"):
                return need
        elif not shutil.which(need):
            return need
    return None


def file_system(folder):
    """The kind of file system on Linux: /tmp is often in memory there (tmpfs)."""
    if not sys.platform.startswith("linux"):
        return "file system not looked up"
    out = subprocess.run(["stat", "-f", "-c", "%T", str(folder)], text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return "file system " + (out.stdout.strip() or "unknown")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cases", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--list", action="store_true")
    p.add_argument("--rounds", type=int, default=10)
    p.add_argument("--steps", type=int, default=20, help="commands of each side in one round (default 20)")
    p.add_argument("--pause", type=float, default=0.6, help="when the other one edits, in seconds after the commit began")
    p.add_argument("--git", default="git")
    p.add_argument("--husky")
    p.add_argument("--reftable", action="store_true", help="repositories with git's newer reftable format")
    p.add_argument("--config", action="append", default=[], metavar="KEY=VALUE", help="a git setting for all of it")
    p.add_argument("--root", help="folder for the trial; must not exist yet")
    p.add_argument("--json")
    p.add_argument("--no-control", action="store_true")
    args = p.parse_args()
    if args.list:
        for name, (function, needs) in CASES.items():
            print(f"{name:32} {function.__doc__}{'  [' + ', '.join(needs) + ']' if needs else ''}")
        return
    wanted = list(CASES) if args.all else args.cases
    if not wanted or [c for c in wanted if c not in CASES]:
        p.error("name cases (see --list) or say --all")
    if args.root:
        root = pathlib.Path(args.root).resolve()
        root.mkdir(parents=True)                   # fails if it is there: never work in somebody's folder
    else:
        root = pathlib.Path(tempfile.mkdtemp(prefix="git-together-")).resolve()
    (root / MARK).write_text("")
    world = World(root, args)
    world.pause = args.pause
    if args.reftable:
        world.init = ["--ref-format=reftable"]
    version = subprocess.run([args.git, "--version"], text=True, stdout=subprocess.PIPE).stdout.strip()
    print(f"{version}; {platform.platform()}; {args.rounds} rounds, {args.steps} steps; config {args.config or '-'}"
          f"{'; reftable' if args.reftable else ''}; {file_system(root)}", flush=True)
    results = []
    try:
        for name in wanted:
            function, needs = CASES[name]
            lack = missing(needs, args)
            if lack:
                print(f"{name}: skipped, {lack} is missing")
                continue
            one = {"case": name, "what": function.__doc__, "version": version, "config": args.config, "reftable": args.reftable}
            for label, together in (("alone", False), ("together", True)):
                if args.no_control and not together:
                    continue
                bad, problems, messages, failed, count, seconds = 0, collections.Counter(), collections.Counter(), 0, 0, []
                for _ in range(args.rounds):
                    r = Round(world, together)
                    function(r)
                    bad += bool(r.bad)
                    problems.update(set(r.bad))
                    messages.update(r.messages)
                    failed, count = failed + r.failed, count + r.count
                    seconds.append(r.seconds)
                    world.remove(r.dir)
                one[label] = {"rounds": args.rounds, "bad": bad, "problems": dict(problems), "commands": count, "failed": failed,
                              "messages": dict(messages.most_common(8)), "seconds": round(sorted(seconds)[len(seconds) // 2], 2)}
                print(f"{name} {label}: {json.dumps(one[label], ensure_ascii=False)}", flush=True)
            results.append(one)
    finally:
        if args.json:
            old = json.loads(pathlib.Path(args.json).read_text()) if os.path.exists(args.json) else []
            pathlib.Path(args.json).write_text(json.dumps(old + results, indent=1, ensure_ascii=False) + "\n")
        if (root / MARK).is_file():
            for folder, _, _ in os.walk(root):      # virtualenv keeps read-only folders in its cache
                os.chmod(folder, 0o755)
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
