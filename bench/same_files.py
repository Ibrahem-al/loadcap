#!/usr/bin/env python3
"""Do the tests that passed still count? What three ways to ask Git notice, and what they cost.

    python bench/same_files.py [--files 200,10000,50000] > result.json      # git, macOS or Linux, about 500 MB of disk

For each change, a small repository is made in a new temporary folder; then `git rev-parse HEAD`, `git status --short` and unless-passed.sh
are asked before and after. The folder is deleted at the end.
"""
import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "unless-passed.sh"
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


def git(repo, *args):
    return subprocess.run(["git", "-c", "maintenance.auto=false", "-c", "protocol.file.allow=always", *args], cwd=repo, env=ENV, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout


def make(work, name, files=20):
    repo = work / name
    repo.mkdir()
    git(repo, "init", "-q")
    for n in range(files):
        f = repo / ("d%d" % (n // 200)) / ("f%d.txt" % n)
        f.parent.mkdir(exist_ok=True)
        f.write_text("line %d\n" % n * 20)
    (repo / ".gitignore").write_text(".env\nnode_modules/\n")
    (repo / ".env").write_text("A=1\n")
    (repo / "node_modules").mkdir()
    (repo / "node_modules/x.js").write_text("1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x")
    return repo


def runs(repo, *cmd, **env):
    """Does unless-passed.sh run the command (True), or does it skip it?"""
    p = subprocess.run(["sh", str(TOOL), *(cmd or ("echo", "RAN"))], cwd=repo, env=dict(ENV, **env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.returncode == 0, p.stderr
    return "not run again" not in p.stdout


def f(repo):
    return repo / "d0/f1.txt"


def edit_again(repo):
    f(repo).write_text("second edit\n")


CHANGES = {
    "nothing": (None, lambda r: None),
    "a tracked file edited": (None, lambda r: f(r).write_text("edit\n")),
    "a file edited that was already changed": (lambda r: f(r).write_text("first edit\n"), edit_again),
    "a new file": (None, lambda r: (r / "new.txt").write_text("n\n")),
    "a new file edited again": (lambda r: (r / "new.txt").write_text("n\n"), lambda r: (r / "new.txt").write_text("m\n")),
    "a file deleted": (None, lambda r: f(r).unlink()),
    "a file made executable": (None, lambda r: f(r).chmod(0o755)),
    "the same edits, now staged": (lambda r: f(r).write_text("edit\n"), lambda r: git(r, "add", "-A")),
    "the same edits, now committed": (lambda r: f(r).write_text("edit\n"), lambda r: git(r, "commit", "-qam", "y")),
    "an edit and back again": (None, lambda r: (f(r).write_text("edit\n"), git(r, "checkout", "--", "d0/f1.txt"))),
    "an ignored file (.env)": (None, lambda r: (r / ".env").write_text("A=2\n")),
    "a package in node_modules": (None, lambda r: (r / "node_modules/x.js").write_text("2\n")),
    "a file that Git was told to overlook (skip-worktree)": (lambda r: git(r, "update-index", "--skip-worktree", "d0/f1.txt"), edit_again),
    "a file that Git was told to overlook (assume-unchanged)": (lambda r: git(r, "update-index", "--assume-unchanged", "d0/f1.txt"), edit_again),
    "an edit in a repository inside this one": (lambda r: make(r, "inner"), lambda r: (r / "inner/d0/f1.txt").write_text("edit\n")),
    "an edit inside a submodule": ("submodule", lambda r: (r / "sub/d0/f1.txt").write_text("edit\n")),
    "a new commit in a submodule": ("submodule", lambda r: git(r / "sub", "commit", "--allow-empty", "-qm", "z")),
}


def notice(work):
    out = {}
    for n, (name, (first, change)) in enumerate(CHANGES.items()):
        repo = make(work, "r%d" % n)
        if first == "submodule":
            other = make(work, "s%d" % n)
            git(repo, "submodule", "add", "-q", str(other), "sub")
            git(repo, "commit", "-qm", "sub")
        elif first:
            first(repo)
        ask = lambda: (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--short"))  # noqa: E731, B023
        old = ask()
        assert runs(repo) and not runs(repo)
        change(repo)
        new = ask()
        out[name] = {"HEAD differs": old[0] != new[0], "git status --short differs": old[1] != new[1], "unless-passed.sh runs again": runs(repo)}
    repo = make(work, "more")
    assert runs(repo)
    out["another command"] = {"unless-passed.sh runs again": runs(repo, "echo", "RAN", "more")}
    out["PASSED_ALSO set to another value"] = {"unless-passed.sh runs again": runs(repo, PASSED_ALSO="node 26")}
    git(repo, "worktree", "add", "-q", str(work / "tree2"))
    out["another worktree with the same files"] = {"unless-passed.sh runs again": runs(work / "tree2")}
    (work / "plain").mkdir()
    runs(work / "plain")
    out["twice in a folder that is no Git repository"] = {"unless-passed.sh runs again": runs(work / "plain")}
    changes_itself = ("sh", "-c", "date +%s%N >> made.txt")
    assert runs(repo, *changes_itself)
    out["a command that changes files itself"] = {"unless-passed.sh runs again": runs(repo, *changes_itself)}
    return out


def leaves_alone(work):
    """Is the repository the same afterwards: index, objects, status? And is a failure passed on and not kept?"""
    repo = make(work, "alone")
    f(repo).write_text("edit\n")
    (repo / "new.txt").write_text("n\n")
    git(repo, "add", "new.txt")
    f(repo).write_text("edit 2\n")
    look = lambda: ((repo / ".git/index").read_bytes(), sorted(p.name for p in (repo / ".git/objects").rglob("*") if p.is_file()))  # noqa: E731
    before = look()
    runs(repo)
    same = before == look()
    codes = [subprocess.run(["sh", str(TOOL), "sh", "-c", "exit 7"], cwd=repo, env=ENV).returncode for _ in range(2)]
    return {"index and objects unchanged": same, "exit codes of a command that fails with 7, twice": codes}


def quick_edits(work, rounds=40):
    """An edit of the same length right after `git add`: seen when the copy of the index keeps its time (cp -p), and when it doesn't?"""
    out = {}
    for way in ("cp -p", "cp"):
        script = work / ("tool-%s.sh" % way.replace(" ", ""))
        text = TOOL.read_text()
        assert "cp -p " in text
        script.write_text(text.replace("cp -p ", way + " "))
        missed = 0
        for n in range(rounds):
            repo = work / ("q%s%d" % (way.replace(" ", ""), n))
            repo.mkdir()
            git(repo, "init", "-q")
            time.sleep(1.02 - time.time() % 1)          # begin a new second, so that all of it lies inside one
            (repo / "a.txt").write_text("aaaa\n")
            git(repo, "add", "-A")
            (repo / "a.txt").write_text("bbbb\n")
            time.sleep(1.1)
            want = subprocess.run(["git", "hash-object", "a.txt"], cwd=repo, env=ENV, stdout=subprocess.PIPE, text=True).stdout.strip()
            code = text.replace("cp -p ", way + " ").split("before=$(files)")[0] + "\nfiles\n"
            code = code.replace("git write-tree", "git ls-files -s")
            got = subprocess.run(["sh", "-c", code], cwd=repo, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout
            missed += want not in got
        out[way] = {"rounds": rounds, "edit missed": missed}
    return out


def cost(work, sizes):
    out = {}
    for size in sizes:
        repo = make(work, "c%d" % size, size)
        row = {}
        for name, prepare in (("nothing changed", lambda: None), ("10 files changed", lambda: [(repo / "d0" / ("f%d.txt" % i)).write_text("e\n") for i in range(10)])):  # noqa: B023
            prepare()
            runs(repo)
            times = []
            for _ in range(5):
                t = time.monotonic()
                assert not runs(repo)
                times.append(time.monotonic() - t)
            row[name] = {"seconds to say 'not run again', median of 5": round(statistics.median(times), 2), "slowest": round(max(times), 2)}
        out["%d files" % size] = row
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--files", default="200,10000,50000")
    a = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loadcap-same-files-"))
    try:
        json.dump({"system": platform.platform(), "git": git(work, "--version").strip(), "what is noticed": notice(work), "repository": leaves_alone(work),
                   "an edit of the same length within a second of git add": quick_edits(work),
                   "cost": cost(work, [int(s) for s in a.files.split(",")])}, sys.stdout, indent=1)
        print()
    finally:
        shutil.rmtree(work)


if __name__ == "__main__":
    main()
