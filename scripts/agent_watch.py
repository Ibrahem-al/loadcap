#!/usr/bin/env python3
"""What .github/workflows/agents.yml does with the results of tests/other_agents_trial.py: one table, and one issue.

    python scripts/agent_watch.py linux.json macos.json            # prints the table, and what would happen to the issue
    python scripts/agent_watch.py linux.json macos.json --go       # does it, with `gh` in $GITHUB_REPOSITORY

There is never more than one open issue. A new failure opens it, and later runs bring its text up to date. They write a comment only when
something else fails than before, and close it when everything holds again. An agent that couldn't be tried this time changes nothing."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AGENTS = ("antigravity", "claude", "cline", "codex", "copilot", "crush", "cursor", "gemini", "kilo", "opencode", "opencode2", "pi", "qwen")
SYSTEMS = ("Linux", "macOS")
PROMISES = {        # in the order in which they are tried
    "trial": "the trial itself still works with this version (if not, nothing is known about the hook)",
    "install": "loadcap's hook can be installed",
    "light": "a light command runs at once",
    "heavy": "a heavy command waits for its turn, then runs, and the agent gets its output",
    "deny": "what the user's own rule forbids stays forbidden",
    "off": "without loadcap every command runs as it was",
}
TITLE = "A new version of a coding agent breaks what loadcap promises"
STATE = re.compile(r"<!-- agent-watch (\{.*\}) -->")


def read(files):
    """-> {(agent, system): {"version", "not_tried" or None, "wrong": {promise: what was seen}}}. The files were made next to programs
    of others: only what looks as expected counts."""
    found = {}
    for name in files:
        try:
            with open(name, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            print("%s: %s" % (name, e))
            continue
        for r in data["agents"]:
            if r["agent"] in AGENTS and data["system"] in SYSTEMS:
                version = r["version"] if re.fullmatch(r"[\w.+-]{1,40}", r["version"] or "") else "unknown"
                wrong = {p: str(r["wrong"][p]) for p in PROMISES if p in r["wrong"]}
                found[r["agent"], data["system"]] = {"version": version, "not_tried": r["not_tried"], "wrong": wrong}
    return found


def table(found):
    lines = ["| Agent | System | Version | Result |", "|---|---|---|---|"]
    for agent in AGENTS:
        for system in SYSTEMS:
            r = found.get((agent, system))
            if r is None:
                says = "not tried: no result from this computer"
            elif r["not_tried"]:
                says = "not tried: it couldn't be downloaded today"
            else:
                says = "**FAILS:** " + "; ".join(PROMISES[p] for p in r["wrong"]) if r["wrong"] else "all promises hold"
            lines.append("| %s | %s | %s | %s |" % (agent, system, r["version"] if r and not r["not_tried"] else "", says))
    return "\n".join(lines) + "\n"


def state(body):
    """What the open issue says already: {"agent system promise": [version, day]}"""
    found = STATE.findall(body or "")       # (the last one is ours: what an agent wrote stands above it)
    try:
        old = json.loads(found[-1]) if found else {}
        return {k: v for k, v in old.items() if len(v) == 2 and k.split()[0] in AGENTS and k.split()[1] in SYSTEMS and k.split()[2] in PROMISES}
    except (ValueError, IndexError, AttributeError, TypeError):
        return {}


def plan(found, old, today):
    """-> what fails now, in the form of state(). What an agent failed before stays until it is tried again."""
    now = {k: v for k, v in old.items() if found.get(tuple(k.split()[:2]), {"not_tried": True})["not_tried"]}
    for (agent, system), r in found.items():
        for promise in r["wrong"]:
            key = "%s %s %s" % (agent, system, promise)
            now[key] = [r["version"], old.get(key, [None, today])[1]]
    return now


def names(keys):
    return "\n".join("- **%s** on %s: %s" % (*k.split()[:2], PROMISES[k.split()[2]]) for k in sorted(keys))


def body(now, found, run):
    lines = ["The weekly trial takes the newest version of each agent that loadcap has a hook for and looks whether what "
             "[docs/works-with.md](https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md) promises still happens. This doesn't any more, in at least two tries:", "",
             "| Agent | Version | System | Should be so, but isn't | Since |", "|---|---|---|---|---|"]
    for key in sorted(now):
        agent, system, promise = key.split()
        lines.append("| %s | %s | %s | %s | %s |" % (agent, now[key][0], system, PROMISES[promise], now[key][1]))
    lines += ["", "The newest run: %s" % run, "", "To try it on your computer: `python tests/other_agents_trial.py --download FOLDER --need %s`"
              % " ".join(sorted({k.split()[0] for k in now})), "",
              "The workflow keeps this text up to date, and closes the issue when everything holds again.", ""]
    room = 40000        # (GitHub takes 65536 characters)
    for (agent, system), r in sorted(found.items()):
        for promise, seen in r["wrong"].items():
            seen = seen.replace("```", "'''")[:1500]
            room -= len(seen)
            if room > 0:
                lines += ["<details><summary>%s %s, %s: what was seen (%s)</summary>" % (agent, r["version"], system, promise), "", "```text", seen, "```", "", "</details>"]
    return "\n".join(lines) + "\n<!-- agent-watch %s -->\n" % json.dumps(now, sort_keys=True)


def gh(*args):
    return subprocess.run(("gh",) + args, check=True, stdout=subprocess.PIPE, timeout=120).stdout.decode()


def open_issue(repo):
    """-> (number, text) of ours, or (None, "")"""
    for i in json.loads(gh("api", "repos/%s/issues?state=open&creator=github-actions%%5Bbot%%5D&per_page=100" % repo)):
        if i["title"] == TITLE and "pull_request" not in i:
            return str(i["number"]), i["body"]
    return None, ""


def steps(number, old, now, text, run):
    """-> the calls of `gh issue`, as (arguments, text)"""
    if not now:
        return [(["close", number, "--comment"], "Everything holds again with the newest versions: %s" % run)] if number else []
    if not number:
        return [(["create", "--title", TITLE, "--label", "bug", "--body-file"], text)]
    said = ["%s\n\n%s" % (what, names(keys)) for what, keys in (("Fails now:", set(now) - set(old)), ("Holds again:", set(old) - set(now))) if keys]
    return [(["edit", number, "--body-file"], text)] + ([(["comment", number, "--body-file"], "\n\n".join(said + [run]))] if said else [])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--run", default="(by hand)", help="address of the run")
    ap.add_argument("--go", action="store_true", help="change the issue, not only print")
    a = ap.parse_args()
    found, repo = read(a.files), os.environ.get("GITHUB_REPOSITORY", "Ibrahem-al/loadcap")
    out = table(found)
    print(out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(out)
    number, before = open_issue(repo) if a.go else (None, "")
    old = state(before)
    now = plan(found, old, time.strftime("%Y-%m-%d"))
    todo = steps(number, old, now, body(now, found, a.run), a.run)
    if not todo:
        print("Nothing that was tried fails, and no issue is open.")
    for args, text in todo:
        print("%s: gh issue %s\n%s" % ("Now" if a.go else "Only printed", " ".join(args), text), flush=True)
        if a.go and args[-1] == "--body-file":
            with tempfile.TemporaryDirectory() as folder:
                file = Path(folder, "text.md")
                file.write_text(text, encoding="utf-8")
                gh("issue", *args, str(file), "--repo", repo)
        elif a.go:
            gh("issue", *args, text, "--repo", repo)


if __name__ == "__main__":
    sys.exit(main())
