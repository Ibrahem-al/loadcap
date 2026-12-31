"""The hooks of loadcap in the real programs, without an account and without a model.

    python tests/other_agents_trial.py                              # those that are in PATH
    python tests/other_agents_trial.py --need pi crush              # these; one that is missing is a failure
    python tests/other_agents_trial.py --download FOLDER --need pi  # the newest version of today, from where its maker offers it

A small server on 127.0.0.1 takes the model's place (stand_in_model.py): it answers that the agent should run one command in its shell.
Checked for each agent is what PROMISES in scripts/agent_watch.py says: a heavy command waits behind another job and then runs, a light
one doesn't wait, a rule or an extension of the user's own still stops the command, and without a coordinator, or with loadcap gone, it
runs as it was. Every agent has a home folder of its own, which is deleted afterwards. Of Cursor only its code for hooks runs
(cursor_hook.js). .github/workflows/agents.yml does this every week. On macOS some agents look into the keychain of whoever runs them."""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "scripts")]
import stand_in_model  # noqa: E402
from agent_watch import AGENTS, PROMISES  # noqa: E402
from instance import Instance  # noqa: E402
from stand_in_model import Model  # noqa: E402

SYSTEM = "macOS" if sys.platform == "darwin" else "Linux"
GATE = """export default function (pi) {
  pi.on("tool_call", (event) => (/^cargo build/.test(event.input.command ?? "") ? { block: true, reason: "the user says no" } : undefined))
}
"""
NPM = {         # agent -> (package, program)
    "claude": ("@anthropic-ai/claude-code", "claude"), "cline": ("cline", "cline"), "codex": ("@openai/codex", "codex"), "copilot": ("@github/copilot", "copilot"),
    "crush": ("@charmland/crush", "crush"), "gemini": ("@google/gemini-cli", "gemini"), "kilo": ("@kilocode/cli", "kilo"), "opencode": ("opencode-ai", "opencode"),
    "opencode2": ("@opencode/cli", "opencode2"), "pi": ("@earendil-works/pi-coding-agent", "pi"), "qwen": ("@qwen-code/qwen-code", "qwen"),
}
OTHERS = {"antigravity": "agy", "cursor": "cursor-agent"}
AGY = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/%s_%s.json"


class Gone(Exception):
    """It isn't where we look for it any more (as opposed to: no network, or a server that has a bad day)."""


def fetch(address):
    try:
        with urllib.request.urlopen(urllib.request.Request(address, headers={"User-Agent": "curl/8"}), timeout=300) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise Gone("%s: %s" % (address, e)) if e.code in (404, 410) else e


def download(agent, folder):
    """-> (the program, its version). Raises Gone, or something else when it can't be had at the moment."""
    os.makedirs(folder, exist_ok=True)
    machine, darwin = "arm64" if os.uname().machine in ("arm64", "aarch64") else "x64", "darwin" if SYSTEM == "macOS" else "linux"
    if agent in NPM:
        package, program = NPM[agent]
        p = subprocess.run(["npm", "install", "--prefix", folder, "--no-audit", "--no-fund", package + "@latest"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
        said = p.stdout.decode("utf-8", "replace")
        if p.returncode:
            raise (Gone if "E404" in said else OSError)(said[-600:])
        with open(os.path.join(folder, "node_modules", package, "package.json"), encoding="utf-8") as f:
            about = json.load(f)
        # npm says nothing when it couldn't get the part with the real program, as that is an "optional" package
        for part in about.get("optionalDependencies") or {}:
            if part.endswith("%s-%s" % (darwin, machine)) and not any(
                    os.path.exists(os.path.join(folder, "node_modules", inside, part)) for inside in ("", os.path.join(package, "node_modules"))):
                raise OSError("npm left out %s" % part)
        return os.path.join(folder, "node_modules", ".bin", program), about["version"]
    if agent == "antigravity":
        about = json.loads(fetch(AGY % (darwin, machine.replace("x64", "amd64"))))
        address, version, program = about["url"], about["version"], "antigravity"
    else:
        found = re.search(rb"cursor\.com/lab/([\w.-]+)/", fetch("https://cursor.com/install"))
        if not found:
            raise Gone("cursor.com/install names no version")
        version, program = found.group(1).decode(), "dist-package/index.js"
        address = "https://downloads.cursor.com/lab/%s/%s/%s/agent-cli-package.tar.gz" % (version, darwin, machine)
    subprocess.run(["tar", "xz", "-C", folder], input=fetch(address), check=True, timeout=300)
    return os.path.join(folder, program), version


def installed(agent):
    """The same for one in PATH, or (None, None)."""
    program = shutil.which(NPM[agent][1] if agent in NPM else OTHERS[agent])
    if not program:
        return None, None
    if agent == "cursor":
        program = os.path.join(os.path.dirname(os.path.realpath(program)), "index.js")
        return program, os.path.basename(os.path.dirname(program))
    said = subprocess.run([program, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60).stdout.decode("utf-8", "replace")
    version = re.search(r"\d+\.[\w.+-]*\w", said)
    return program, version.group() if version else "unknown"


def put(path, text, program=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text if isinstance(text, str) else json.dumps(text))
    if program:
        os.chmod(path, 0o755)


# Each of these writes the settings of its agent (url: of the model) and says how to ask it: "start" is what comes between the program
# and the question, "deny" the file that forbids `cargo build` and what is in it then, or the options that forbid it.
# "install" is the way in docs/works-with.md, if that isn't `loadcap hook NAME --write`.
def antigravity(home, project, url):
    settings, file = {"modelProvider": "gemini", "trustedWorkspaces": [project]}, home + "/.gemini/antigravity-cli/settings.json"
    put(file, settings)
    return {"start": ["--dangerously-skip-permissions", "-p"], "env": {"GEMINI_API_KEY": "x", "GOOGLE_GEMINI_BASE_URL": url},
            "deny": (file, dict(settings, permissions={"deny": ["command(cargo)"]}))}


def claude(home, project, url):
    return {"start": ["--permission-mode", "bypassPermissions", "-p"], "install": ["loadcap", "agents", "install", "--claude", "--hooks"],
            "env": {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": "x", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"},
            "deny": (home + "/.claude/settings.json", lambda old: dict(json.loads(old or "{}"), permissions={"deny": ["Bash(cargo build:*)"]}))}


def cline(home, project, url):
    return {"start": [], "first": ["auth", "-p", "openai", "-k", "x", "-b", url + "/v1", "-m", "m"], "env": {"CLINE_TRUST_WORKSPACE": "1", "CLINE_NO_AUTO_UPDATE": "1"}}


def codex(home, project, url):
    put(home + "/.codex/config.toml", 'model = "m"\nmodel_provider = "s"\n\n[model_providers.s]\nname = "s"\nbase_url = "%s/v1"\nwire_api = "responses"\n'
        "supports_websockets = false\n" % url)
    return {"start": ["exec", "--dangerously-bypass-hook-trust", "--skip-git-repo-check", "-s", "danger-full-access"],
            "install": ["loadcap", "agents", "install", "--codex", "--hooks"], "env": {"CODEX_HOME": home + "/.codex"},
            "deny": (home + "/.codex/rules/default.rules", 'prefix_rule(pattern=["cargo", "build"], decision="forbidden")\n')}


def copilot(home, project, url):
    return {"start": ["--allow-all-tools", "-p"], "deny": ["--deny-tool=shell(cargo:*)"],
            "env": {"COPILOT_PROVIDER_BASE_URL": url + "/v1", "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_API_KEY": "none", "COPILOT_MODEL": "m", "COPILOT_OFFLINE": "true"}}


def crush(home, project, url):
    # (without --yolo `crush run` says yes to everything; with it, a name on that list is refused)
    rc = 'provider add s --type completions --base-url "%s/v1" --api-key x\nmodel add s/m --name m --context-window 64000 --default-max-tokens 5000\n' % url
    put(home + "/.config/crush/crushrc", rc + "model large s/m\nmodel small s/m\n")
    return {"start": ["--yolo", "run", "--quiet"], "deny": (home + "/.config/crush/plugins/mine.sh", "permissions block cargo\n")}


def cursor(home, project, url):
    return {"start": [], "deny": (project + "/.cursor/cli.json", {"permissions": {"allow": [], "deny": ["Shell(cargo)"]}})}


def gemini(home, project, url):
    put(home + "/.gemini/settings.json", {"security": {"auth": {"selectedType": "gemini-api-key"}}, "general": {"enableAutoUpdate": False}})
    return {"start": ["--yolo", "-m", "gemini-2.5-pro", "-p"], "install": ["gemini", "extensions", "install", ROOT, "--consent"],
            "env": {"GEMINI_API_KEY": "x", "GOOGLE_GEMINI_BASE_URL": url, "GEMINI_CLI_TRUST_WORKSPACE": "true"},
            "deny": (home + "/.gemini/policies/mine.toml", '[[rule]]\ntoolName = "run_shell_command"\ncommandPrefix = "cargo build"\ndecision = "deny"\npriority = 900\n')}


def opencode(home, project, url, name="opencode", start=("run",)):
    file = home + "/.config/%s/%s.json" % (name, name)
    settings = {"model": "s/m", "provider": {"s": {"npm": "@ai-sdk/openai-compatible", "name": "s", "options": {"baseURL": url + "/v1", "apiKey": "x"}, "models": {"m": {"name": "m"}}}}}
    put(file, settings)
    return {"start": list(start), "env": {"OPENCODE_DISABLE_AUTOUPDATE": "1"}, "deny": (file, dict(settings, permission={"bash": {"cargo build*": "deny"}}))}


def opencode2(home, project, url):
    file = home + "/.config/opencode/opencode.json"
    settings = {"model": "s/m", "providers": {"s": {"name": "s", "package": "aisdk:@ai-sdk/openai-compatible", "settings": {"baseURL": url + "/v1", "apiKey": "x"}, "models": {"m": {"name": "m"}}}}}
    put(file, settings)
    return {"start": ["run", "--standalone", "--auto"], "install": ["loadcap", "hook", "opencode", "--write"], "env": {"OPENCODE_DISABLE_AUTOUPDATE": "1"},
            "deny": (file, dict(settings, permissions=[{"action": "shell", "resource": "cargo build*", "effect": "deny"}]))}


def kilo(home, project, url):
    return opencode(home, project, url, "kilo", ("run", "--auto"))


def pi(home, project, url):
    put(home + "/.pi/agent/models.json", {"providers": {"s": {"baseUrl": url + "/v1", "api": "openai-completions", "apiKey": "x", "models": [{"id": "m"}]}}})
    return {"start": ["-p", "--model", "s/m"], "deny": (home + "/.pi/agent/extensions/my-gate.ts", GATE)}


def qwen(home, project, url):
    file, settings = home + "/.qwen/settings.json", {"general": {"enableAutoUpdate": False}}
    put(file, settings)
    return {"start": ["--auth-type", "openai", "--openai-api-key", "x", "--openai-base-url", url + "/v1", "--model", "m", "-y", "-p"],
            "deny": (file, dict(settings, permissions={"deny": ["Bash(cargo build *)"]}))}


def jobs(inst):
    with urllib.request.urlopen(inst.url + "/jobs", timeout=10) as r:
        found = json.load(r)
    return found if isinstance(found, list) else found["jobs"]


def call(command, env, project, timeout=150):
    """-> (exit status, what it wrote). What is left of it after that time is ended."""
    p = subprocess.Popen(command, env=env, cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        try:
            out, _ = p.communicate(timeout=10)
        except subprocess.TimeoutExpired as e:              # (something that left the group still holds the pipe)
            out = e.output or b""
        return "ended after %d s" % timeout, out.decode("utf-8", "replace")


def trial(agent, program, loadcap, top, url):
    """-> {promise that doesn't hold: what was seen}"""
    home, project, wrong = os.path.join(top, "home"), os.path.join(top, "a project"), {}
    log = os.path.join(project, "ran.log")
    for name, says in (("cargo", "this-was-built"), ("lightly", "light-ran")):
        put(os.path.join(home, "bin", name), '#!/bin/sh\necho "%s" | tee -a "%s"\n' % (says, log), program=True)
    os.makedirs(home + "/.local/bin")
    os.symlink(loadcap, home + "/.local/bin/loadcap")
    os.symlink(os.path.realpath(shutil.which("node")), home + "/bin/node")
    put(os.path.join(project, "Cargo.toml"), '[package]\nname = "x"\nversion = "0.1.0"\n')
    subprocess.run(["git", "init", "-q", project], check=True)
    how = globals()[agent](home, project, url)
    start = [os.path.join(os.path.dirname(program), "node"), os.path.join(ROOT, "tests", "cursor_hook.js"), os.path.dirname(program)] if agent == "cursor" else [program]

    def check(promise, ok, *seen):
        print("%s  %s: %s%s" % ("ok   " if ok else "WRONG", agent, PROMISES[promise], "" if ok else "\n       seen: %s" % "\n       ".join(map(str, seen))), flush=True)
        if not ok:
            wrong[promise] = "\n".join([wrong[promise]] if promise in wrong else []) + "\n".join(map(str, seen))

    def ran():
        return open(log).read().split() if os.path.exists(log) else []

    with Instance() as inst:
        env = {k: v for k, v in inst.env().items() if not re.match(r"XDG_|PI_|CRUSH_|OPENAI_|ANTHROPIC_|CLAUDE|CODEX|GEMINI|GOOGLE_|COPILOT_|CURSOR|AI_AGENT|GITHUB_|GH_|RUNNER_|ACTIONS_|"
                                                                   r"npm_|NODE_|GIT_|PYTHON|LOADCAP_MAX_WAIT|LOADCAP_HOOK", k)}
        env.update(HOME=home, CFFIXED_USER_HOME=home, TERM="xterm-256color", PATH=":".join([home + "/.local/bin", home + "/bin", "/usr/bin:/bin:/usr/sbin:/sbin"]), **how.get("env", {}))
        there = [inst]                                      # (empty once the coordinator is gone)

        def ask(command, *options):
            """-> (what the agent got from its shell, what ran, the jobs that this made, the end of what the agent wrote)"""
            Model.command, Model.results = command, []
            before, had = {j["id"] for j in jobs(inst)} if there else set(), len(ran())
            status, said = call(start + list(options) + how["start"] + [command if agent == "cursor" else "Do it."], env, project)
            got = said if agent == "cursor" else "\n".join(Model.results)
            made = [j.get("label") for j in jobs(inst) if j["id"] not in before] if there else []
            return got, ran()[had:], made, "exit %s, the agent wrote: %s" % (status, said[-1000:])

        if "first" in how:
            call(start + how["first"], env, project)
        seen = ask("lightly")
        check("trial", seen[1] == ["light-ran"] and "light-ran" in seen[0], *seen)
        if wrong:
            return wrong
        status, said = call([program if how.get("install", [""])[0] == agent else loadcap] + how.get("install", ["loadcap", "hook", agent, "--write"])[1:], env, project)
        check("install", status == 0, "exit %s" % status, said[-1000:])
        if wrong:
            return wrong

        go, waiting = os.path.join(top, "go"), []
        holder = subprocess.Popen([loadcap, "run", "--cpu", "all", "--label", "holder", "--", "sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.2; done', go],
                                  env=env, cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.time() + 60
            while not any(j.get("label") == "holder" for j in jobs(inst)):
                if time.time() > end:
                    raise RuntimeError("the job that the build should wait for didn't start")
                time.sleep(0.2)
            seen = ask("lightly")
            check("light", seen[1] == ["light-ran"] and not seen[2] and holder.poll() is None, *seen)
            had = len(ran())

            def let_go():
                """Once the build is seen waiting (after 60 s in any case)."""
                for _ in range(300):
                    if any(j.get("label") != "holder" and "cargo" in json.dumps(j) for j in jobs(inst)):
                        time.sleep(2)
                        waiting.append(len(ran()) == had)
                        break
                    time.sleep(0.2)
                put(go, "")
            thread = threading.Thread(target=let_go)
            thread.start()
            seen = ask("cargo build")
            thread.join()
        finally:
            put(go, "")
            holder.wait(30)
        check("heavy", waiting == [True] and seen[1] == ["this-was-built"] and "this-was-built" in seen[0] and len(seen[2]) == 1,
              "seen waiting: %s" % (waiting == [True]), *seen)

        deny = how.get("deny")
        if isinstance(deny, list):
            seen = ask("cargo build", *deny)
        elif deny:
            file, text = deny
            old = open(file).read() if os.path.exists(file) else None
            put(file, text(old) if callable(text) else text)
            seen = ask("cargo build")
            put(file, old) if old is not None else os.unlink(file)
        if deny:
            check("deny", seen[0] and not seen[1] and not seen[2], *seen)
        else:
            print("-      %s: has no rules of the user's own that forbid a command" % agent)
    there.clear()
    env["LOADCAP_PORT"] = "1"
    seen = ask("cargo build")
    check("off", seen[1] == ["this-was-built"], "loadcap is not running", *seen)
    os.unlink(home + "/.local/bin/loadcap")
    seen = ask("cargo build")
    check("off", seen[1] == ["this-was-built"], "loadcap is not installed any more", *seen)
    return wrong


def result(agent, a, loadcap, url):
    """One agent, up to three times if something is wrong: what is wrong twice counts, or that it was never right."""
    out = {"agent": agent, "version": None, "not_tried": None, "wrong": {}}
    try:
        gone = None
        for i in range(3 if a.download else 0):
            try:
                program, out["version"] = download(agent, os.path.join(os.path.abspath(a.download), "%s-%d" % (agent, i)))
                break
            except Exception as e:                          # (also a 404: a version of a minute ago may not be everywhere yet)
                gone = e if isinstance(e, Gone) else None
                out["not_tried"] = "%s: %s" % (type(e).__name__, e)
                time.sleep(20)
        else:
            if gone:
                raise gone
            if a.download:
                print("-      %s: not tried, it couldn't be downloaded today: %s" % (agent, out["not_tried"]))
                if os.environ.get("GITHUB_ACTIONS"):
                    print("::warning title=%s was not tried::It couldn't be downloaded today" % agent)
                return out
            program, out["version"] = installed(agent)
        out["not_tried"] = None
    except Gone as e:
        out["not_tried"], out["wrong"] = None, {"trial": "It can't be found any more: %s" % e}
        print("WRONG  %s: %s" % (agent, out["wrong"]["trial"]))
        return out
    if not program:
        out["not_tried"] = "not in PATH"
        print("-      %s: not in PATH" % agent)
        if agent in a.need:
            out["wrong"] = {"trial": "not in PATH"}
        return out
    print("\n%s %s" % (agent, out["version"]), flush=True)
    tries = []
    for n in range(3):
        top = os.path.realpath(tempfile.mkdtemp(prefix="loadcap-agents-"))
        try:
            wrong = trial(agent, program, loadcap, top, url)
        except Exception as e:
            wrong = {"trial": "the trial broke off: %r" % e}
            print("WRONG  %s: %s" % (agent, wrong["trial"]))
        finally:
            shutil.rmtree(top, ignore_errors=True)
        out["wrong"] = {p: seen for p, seen in wrong.items() if any(p in t for t in tries)} or (wrong if n == 2 else {})
        tries.append(wrong)
        if not wrong or out["wrong"]:
            break
        print("       once more, from the beginning", flush=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--need", nargs="*", default=[], choices=AGENTS, metavar="AGENT", help="only these: %s" % ", ".join(AGENTS))
    ap.add_argument("--download", metavar="FOLDER", help="get the newest version of each into this folder")
    ap.add_argument("--json", metavar="FILE", help="write the results there too")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    loadcap = shutil.which("loadcap")
    if not loadcap or not shutil.which("node"):
        sys.exit("loadcap and node must be in PATH")
    server, results = stand_in_model.start(), []
    try:
        for agent in a.need or AGENTS:
            results.append(result(agent, a, loadcap, "http://127.0.0.1:%d" % server.server_port))
            if a.json:                                      # (each time: when the time of the workflow is up, the others count)
                put(os.path.abspath(a.json), {"system": SYSTEM, "agents": results})
    finally:
        server.shutdown()
    print()
    for r in results:
        print("%-12s %-22s %s" % (r["agent"], r["version"] or "", "FAILS: " + "; ".join(PROMISES[p] for p in r["wrong"]) if r["wrong"] else "not tried" if r["not_tried"] else "ok"))
    sys.exit(1 if any(r["wrong"] for r in results) else 0)


if __name__ == "__main__":
    main()
