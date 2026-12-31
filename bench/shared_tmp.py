#!/usr/bin/env python3
"""Who reads whose file when two coding agents use the same name in /tmp, and which programs follow TMPDIR?

    python bench/shared_tmp.py [--rounds 40] > result.json      # macOS and Linux, about a minute, hardly any load

Two shells play two agents: one "test run" passes, the other fails. Each prints for 0.2 to 0.4 s into a log and then reads its end, as
agents do. Everything is written into a new folder that stands for /tmp and is deleted at the end; only the mktemp trials with a literal
/tmp write there, two small files that are deleted by their full names. Tools that aren't on the PATH are left out.
"""
import argparse
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RUN = 'sleep "$DELAY"; { for i in 1 2 3 4; do echo "test $i ok"; sleep "$STEP"; done; echo "$RESULT"; } > %s; sleep 0.05; tail -n 1 %s'
WAYS = {
    "the same name": 'f=$SHARED/test.log; ' + RUN % (('"$f"',) * 2),
    "a folder from mktemp -d": 'd=$(mktemp -d "$SHARED/agent.XXXXXX"); f=$d/test.log; ' + RUN % (('"$f"',) * 2),
}


def collide(shared, rounds, seed):
    rng, out = random.Random(seed), {}
    for name, script in WAYS.items():
        seen = {"rounds": rounds, "failing agent read a pass": 0, "passing agent read a failure": 0, "other wrong text": 0}
        for _ in range(rounds):
            agents = []
            for result in ("0 failed", "3 failed"):
                env = dict(os.environ, SHARED=str(shared), RESULT=result, DELAY="%.2f" % rng.uniform(0, 0.3), STEP="%.2f" % rng.uniform(0.05, 0.1))
                agents.append((result, subprocess.Popen(["bash", "-c", script], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
            for result, agent in agents:
                text = agent.communicate()[0]
                if text.strip() != result:
                    seen["failing agent read a pass" if text.strip() == "0 failed" else
                         "passing agent read a failure" if text.strip() == "3 failed" else "other wrong text"] += 1
            log = shared / "test.log"
            if log.exists():
                log.unlink()
        out[name] = seen
    return out


PROGRAMS = {
    "Python tempfile.gettempdir()": ["python3", "-c", "import tempfile; print(tempfile.gettempdir())"],
    "Node os.tmpdir()": ["node", "-p", "require('os').tmpdir()"],
    "Ruby Dir.tmpdir": ["ruby", "-rtmpdir", "-e", "puts Dir.tmpdir"],
    "Perl File::Spec->tmpdir": ["perl", "-MFile::Spec", "-e", "print File::Spec->tmpdir"],
    "PHP sys_get_temp_dir()": ["php", "-r", "echo sys_get_temp_dir();"],
    "Go os.TempDir()": ["go", "run", "{here}/t.go"],
    "Java java.io.tmpdir": ["java", "{here}/T.java"],
    "bash mktemp": ["bash", "-c", "mktemp -u"],
    "bash mktemp -d": ["bash", "-c", "d=$(mktemp -d) && echo $d && rmdir $d"],
    "bash mktemp -t name": ["bash", "-c", "mktemp -u -t name.XXXXXX"],
    'bash mktemp "${TMPDIR:-/tmp}/x.XXXXXX"': ["bash", "-c", 'mktemp -u "${TMPDIR:-/tmp}/x.XXXXXX"'],
    "GNU mktemp (coreutils)": ["gmktemp", "-u"],
    "GNU mktemp -t name (coreutils)": ["gmktemp", "-u", "-t", "name.XXXXXX"],
}


def follows(work):
    own = work / "own"
    own.mkdir()
    (work / "t.go").write_text('package main\nimport ("fmt"; "os")\nfunc main() { fmt.Print(os.TempDir()) }\n')
    (work / "T.java").write_text('class T { public static void main(String[] a) { System.out.print(System.getProperty("java.io.tmpdir")); } }\n')
    env, out = dict(os.environ, TMPDIR=str(own)), {}
    env.pop("JAVA_TOOL_OPTIONS", None)
    for name, cmd in PROGRAMS.items():
        if not shutil.which(cmd[0]):
            continue
        p = subprocess.run([c.replace("{here}", str(work)) for c in cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if p.returncode:
            out[name] = "error: " + p.stderr.strip()[-200:]
        else:
            out[name] = "follows TMPDIR" if os.path.realpath(p.stdout.strip()).startswith(os.path.realpath(own)) else "ignores TMPDIR"
    return out


def suffix(tool):
    """mktemp /tmp/name-XXXXXX.log, twice: two names, or one and an error?"""
    if not shutil.which(tool):
        return None
    template, made, out = "/tmp/loadcap-bench-%d-XXXXXX.log" % os.getpid(), [], []
    for _ in range(2):
        p = subprocess.run([tool, template], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        path = p.stdout.strip()
        if p.returncode == 0:
            made.append(path)
        out.append({"exit": p.returncode, "says": (path + p.stderr.strip()).replace(str(os.getpid()), "PID"), "X left as they are": "XXXXXX" in path})
    for path in made:
        os.unlink(path)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="loadcap-shared-tmp-"))
    try:
        (work / "shared").mkdir()
        json.dump({"system": platform.platform(), "seed": a.seed, "two agents, one log": collide(work / "shared", a.rounds, a.seed),
                   "with TMPDIR set to a folder of its own": follows(work),
                   "mktemp /tmp/name-XXXXXX.log, twice": {t: suffix(t) for t in ("mktemp", "gmktemp")}}, sys.stdout, indent=1)
        print()
    finally:
        shutil.rmtree(work)


if __name__ == "__main__":
    main()
