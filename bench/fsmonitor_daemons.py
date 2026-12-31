#!/usr/bin/env python3
"""How many `git fsmonitor--daemon` processes appear, when they end, what they cost and what makes them grow.

    python bench/fsmonitor_daemons.py [--git /path/to/git] > result.json      # macOS, a few minutes, about 1 GB of disk

It makes repositories in a new temporary folder with a Git configuration of their own, and stops each daemon it started by its number.
Memory is the "phys_footprint" that Activity Monitor shows. Other daemons on the computer are neither counted nor touched.
"""
import argparse
import ctypes
import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ENV = dict(os.environ, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com")
GIT = "git"


def git(where, *args, check=True):
    p = subprocess.run([GIT, "-c", "maintenance.auto=false", *args], cwd=where, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and p.returncode:
        raise SystemExit("git %s: %s" % (" ".join(args), p.stderr))
    return p.stdout + p.stderr if not check else p.stdout


def daemons(work):
    """{pid: socket} of the daemons whose socket lies in our folder. (With a path over about 100 characters lsof shows only a name: hence /tmp.)"""
    out, pid = {}, None
    text = subprocess.run(["lsof", "-w", "-c", "git", "-Fpn"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout
    for line in text.splitlines():
        if line[0] == "p":
            pid = int(line[1:])
        elif line[0] == "n" and str(work) in line and "fsmonitor" in line:
            out[pid] = line[1:].replace(str(work), "")
    return out


def memory(pid):
    """The physical footprint in MB, from proc_pid_rusage (field 7 after the uuid of rusage_info_v2)."""
    data = (ctypes.c_uint64 * 40)()
    if ctypes.CDLL(None).proc_pid_rusage(pid, 2, ctypes.byref(data)):
        return None
    return round(data[2 + 7] / 2 ** 20, 1)


def make(work, name, files):
    repo = work / name
    repo.mkdir()
    git(repo, "init", "-q")
    for n in range(files):
        f = repo / ("d%d" % (n // 100)) / ("f%d.txt" % n)
        f.parent.mkdir(exist_ok=True)
        f.write_text("%d\n" % n)
    (repo / ".gitignore").write_text("worktrees/\nnode_modules/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x")
    return repo


def end(work):
    for pid in daemons(work):
        os.kill(pid, signal.SIGTERM)
    time.sleep(1)


def life(work):
    """core.fsmonitor=true, eight worktrees, one `git status` in each."""
    repo, out = make(work, "life", 200), {}
    trees = [work / ("life-%d" % n) for n in range(8)]
    for t in trees:
        git(repo, "worktree", "add", "-q", "--detach", str(t))
    git(repo, "config", "core.fsmonitor", "true")
    before = len(daemons(work))
    for t in trees:
        git(t, "status")
    time.sleep(1)
    now = daemons(work)
    out["daemons before, and after git status in 8 worktrees"] = [before, len(now)]
    out["MB each"] = sorted(memory(p) for p in now)
    git(repo, "config", "core.fsmonitor", "false")
    git(trees[0], "status")
    time.sleep(1)
    out["left after core.fsmonitor=false and git status"] = len(daemons(work))
    git(trees[0], "fsmonitor--daemon", "stop")
    time.sleep(1)
    out["left after git fsmonitor--daemon stop in one"] = len(daemons(work))
    git(repo, "worktree", "remove", str(trees[1]))
    time.sleep(3)
    out["left after git worktree remove of another"] = len(daemons(work))
    shutil.rmtree(trees[2])
    time.sleep(3)
    out["left after deleting a third folder"] = len(daemons(work))
    p = subprocess.Popen([GIT, "fsmonitor--daemon", "run"], cwd=repo, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    out["fsmonitor--daemon run starts although core.fsmonitor=false"] = p.poll() is None
    if p.poll() is None:
        p.terminate()
        p.wait()
    end(work)
    return out


def churn(folder, files, name):
    """What builds do: write many files into folders with a name of their own, then delete them."""
    top = folder / "node_modules" / name
    for n in range(files):
        f = top / ("package-with-a-usual-name-%d" % (n // 50)) / "dist" / ("module-%d.js" % n)
        if n % 50 == 0:
            f.parent.mkdir(parents=True)
        f.write_text("x")
    shutil.rmtree(top)


def growth(work, files, rounds):
    """Files that Git ignores are written in a worktree: inside the watched repository, or beside it. With new paths each time, or the same."""
    out = {}
    for name, inside, new in (("worktree inside the repository, new paths each round", True, True), ("worktree inside the repository, the same paths", True, False),
                              ("worktree beside the repository, new paths each round", False, True)):
        repo = make(work, "g%d%d" % (inside, new), 200)
        tree = repo / "worktrees/a" if inside else work / "beside"
        git(repo, "worktree", "add", "-q", "--detach", str(tree))
        git(repo, "config", "core.fsmonitor", "true")
        git(repo, "status")
        time.sleep(1)
        (pid,) = daemons(work)
        row = [memory(pid)]
        for r in range(rounds):
            churn(tree, files, "r%d" % (r if new else 0))
            time.sleep(4)
            row.append(memory(pid))
        for _ in range(3):
            git(repo, "status")
            time.sleep(1)
        asked = memory(pid)
        git(repo, "fsmonitor--daemon", "stop")
        git(repo, "status")
        time.sleep(1)
        (pid,) = daemons(work)
        out[name] = {"files written and deleted per round": files, "MB at the start and after each round": row, "MB after git status three times": asked,
                     "MB of a new daemon": memory(pid)}
        end(work)
    return out


def speed(work, sizes):
    out = {}
    for size in sizes:
        repo = make(work, "speed%d" % size, size)
        row = {}
        for on in ("false", "true"):
            git(repo, "config", "core.fsmonitor", on)
            for _ in range(3):
                git(repo, "status")
            times = []
            for _ in range(15):
                t = time.monotonic()
                git(repo, "status")
                times.append(1000 * (time.monotonic() - t))
            row["core.fsmonitor=" + on] = round(statistics.median(times), 1)
        out["%d files, ms, median of 15" % size] = row
        end(work)
    return out


def main():
    global GIT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--git", default="git")
    ap.add_argument("--files", type=int, default=20000)
    ap.add_argument("--rounds", type=int, default=5)
    a = ap.parse_args()
    GIT = a.git
    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="lfsm-", dir="/tmp")))
    ENV["GIT_CONFIG_GLOBAL"] = str(work / "gitconfig")
    try:
        json.dump({"system": platform.platform(), "git": git(work, "--version").strip(), "how long they live": life(work),
                   "growth": growth(work, a.files, a.rounds), "speed of git status": speed(work, (200, 5000, 50000))}, sys.stdout, indent=1)
        print()
    finally:
        end(work)
        shutil.rmtree(work)


if __name__ == "__main__":
    main()
