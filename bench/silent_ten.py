#!/usr/bin/env python3
"""Runs the ten examples of site/657-pairs-of-commands-at-once/ exactly as they stand on the page.

    python3 bench/silent_ten.py                      # each ten times, bash and zsh in turn
    python3 bench/silent_ten.py npm git-stash --rounds 20
    python3 bench/silent_ten.py --control            # the same without the second command: nothing may be wrong
    python3 bench/silent_ten.py --picture og.html    # the preview picture as a page of 1200 x 630; with --cover 1000 x 420

Each round gets a new temporary folder, which is deleted afterwards. The examples download their tools (npm, uv), use port 8733
and need git, cargo, node, uv and tofu on the PATH. Two rounds never run at once. Exit code 1 if a round was not as the page says.
"""
import argparse
import html
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
PAGE = SITE / "657-pairs-of-commands-at-once" / "index.html"
# id on the page: (what the output shows when it goes wrong, what it shows when it is right, [(text, instead of it)] that takes the second command away)
TEN = {
    "cargo": (r"two: exit code 0\n.*result, 5\)", r"two: exit code 101\n", [("CARGO_TARGET_DIR=$PWD/../target ", "")]),
    "git-stash": (r"^work of two$", r"^work of one$", [(" && git -C ../two stash -q", "")]),
    "npm": (r'\A +"(ms|semver)": ".*"(\nms)?(\nsemver)?\Z', r'\A +"ms": .*\n +"semver": .*\nms\nsemver\Z', [("ms &", "ms;")]),
    "turborepo": (r"first: exit code 0\n(.*\n)*Cached: +1 cached, 1 total\n +\d$", r"first: exit code 0\n(.*\n)*Cached: +1 cached, 1 total\n +10$", [("npx turbo run build > two.log 2>&1 & sleep 1; kill $!; wait", "wait")]),
    "playwright": (r"1 failed(.*\n)*.*1 passed", r"1 failed(.*\n)*.*1 failed", [("node server.js good & sleep 1", "sleep 1 &")]),
    "terraform": (r"exit code 0\nprod\nterraform_data.app", r"exit code 0\ndev\nterraform_data.app", [("bash -c 'tofu workspace select prod' > /dev/null", "")]),
    "c8": (r"alone: exit code 1\n(.*\n)*beside b: exit code 0", r"alone: exit code 1\n(.*\n)*beside b: exit code 1", [("(sleep 1; npx c8 node b.js > /dev/null) & ", "")]),
    "prettier": (r"(.*All matched files use Prettier code style!\n(.*\n)*){2}\[warn\] big.js", r"\A(Checking formatting...\n\[warn\] big.js\n.*\n?){3}\Z", [("& npx", "; npx")]),
    "pytest": (r"^1 failed in", r"^2 failed in", [("a.log &", "a.log;")]),
    "isort": (r"exit code 0\n(.*\n)*exit code 0\n +[1-9]\d*$", r"exit code 0\nexit code 0\n +0$", [(") &", ");")]),
}


def examples():
    page = PAGE.read_text(encoding="utf-8")
    found = dict(re.findall(r'<h3 id="([\w-]+)">(?:(?!<h3).)*?<div class="code"><pre tabindex="0"><code>(.*?)</code>', page, re.S))
    return {name: html.unescape(found[name]) for name in TEN}


def play(name, script, shell, control):
    """-> (what happened: wrong, right or unclear; the output; seconds)"""
    folder = tempfile.mkdtemp(prefix="silent-ten-")
    if control:
        for old, new in TEN[name][2]:
            if old not in script:
                sys.exit("%s: %r is not in the example" % (name, old))
            script = script.replace(old, new)
    start = time.monotonic()
    try:
        done = subprocess.run([shell, "-c", script], cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    wrong, right = (re.search(p, done.stdout.rstrip(), re.M) for p in TEN[name][:2])
    return "unclear" if bool(wrong) == bool(right) else "wrong" if wrong else "right", done.stdout, time.monotonic() - start


COVER = "body { width: 1000px !important; height: 420px !important; padding: 28px 48px !important; } h1 { font-size: 46px !important; } "\
        "pre { margin-top: 20px !important; padding: 16px 26px !important; font-size: 27px !important; } footer { display: none !important; }"
PICTURE = """<!doctype html><meta charset="utf-8"><style>%s
body { width: 1200px; height: 630px; overflow: hidden; padding: 46px 60px; background: var(--field); color: var(--field-ink); }
h1 { font-size: 66px; line-height: 1.1; letter-spacing: -0.02em; } h1 span { color: var(--go); }
pre { margin-top: 34px; padding: 26px 34px; background: #00261f; color: #fff; border-radius: 8px; font-size: 33px; line-height: 1.5; } pre i { color: #9fc4b4; font-style: normal; } pre b { color: #ff9a87; }
footer { display: flex; justify-content: space-between; margin-top: 30px; font-size: 25px; color: #c4ddd0; } footer b { color: #fff; }
</style><h1>We ran 657 pairs of dev commands at once.<br><span>112 gave a wrong result.</span></h1>
<pre><i>$</i> grep assert_eq src/lib.rs
        assert_eq!(result, <b>5</b>);  <i>the answer is 4</i>
<i>$</i> CARGO_TARGET_DIR=../target cargo test
test result: ok. 1 passed; 0 failed</pre>
<footer><span>Ten of them to try yourself, each in under a minute</span><b>loadcap</b></footer>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", metavar="NAME", help=", ".join(TEN))
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--control", action="store_true")
    ap.add_argument("--show", action="store_true", help="print the output of every round")
    ap.add_argument("--picture", metavar="FILE")
    ap.add_argument("--cover", action="store_true", help="with --picture: 1000 x 420, for a blog that wants it that wide")
    args = ap.parse_args()
    if args.picture:
        css = (SITE / "assets" / "site.css").read_text(encoding="utf-8").replace('url("fonts/', 'url("%s/assets/fonts/' % SITE.as_uri())
        Path(args.picture).write_text(PICTURE % (css + COVER * args.cover), encoding="utf-8")
        return
    if set(args.names) - set(TEN):
        ap.error("there are only " + ", ".join(TEN))
    shells = [s for s in ("bash", "zsh") if shutil.which(s)]
    want, scripts, as_said = "right" if args.control else "wrong", examples(), True
    for name in args.names or TEN:
        seen, seconds = {"wrong": 0, "right": 0, "unclear": 0}, []
        for i in range(args.rounds):
            what, out, took = play(name, scripts[name], shells[i % len(shells)], args.control)
            seen[what] += 1
            seconds.append(took)
            if args.show or what == "unclear":
                print("--- %s, round %d, %s: %s\n%s" % (name, i + 1, shells[i % len(shells)], what, out), flush=True)
        as_said = as_said and seen[want] == args.rounds
        print("%-11s %s: %d wrong, %d right, %d unclear of %d rounds, %.0f to %.0f s" % (
            name, "control" if args.control else "as printed", seen["wrong"], seen["right"], seen["unclear"], args.rounds, min(seconds), max(seconds)), flush=True)
    sys.exit(not as_said)


if __name__ == "__main__":
    main()
