"""By hand: the hooks of `loadcap hook NAME` in the real programs, without an account and without a model.

    python tests/other_agents_trial.py                  # those of pi and crush that are in PATH
    python tests/other_agents_trial.py --need pi crush

A small server on 127.0.0.1 takes the model's place: it answers that the agent should run one command in its shell. Checked for each
agent: a heavy command waits behind another job and then runs, a light one doesn't wait, a rule or an extension of the user's own
still stops the command, and without a coordinator it runs as it was. Every agent has a home folder of its own, which is deleted
afterwards. Do this again with new versions of the agents. (Claude Code: claude_code.py.)"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from instance import Instance  # noqa: E402

GATE = """export default function (pi) {
  pi.on("tool_call", (event) => (/^cargo build/.test(event.input.command ?? "") ? { block: true, reason: "the user says no" } : undefined))
}
"""


class Model(BaseHTTPRequestHandler):
    """Chat Completions, as far as the agents need it here. The class keeps what it is to ask for, and what the shell said."""
    command, results = None, []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        self.reply({"object": "list", "data": [{"id": "m", "object": "model"}]})

    def do_POST(self):
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0], 16)
                data += self.rfile.read(size)
                self.rfile.readline()
                if not size:
                    break
        else:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        asked = json.loads(data or b"{}")
        messages = asked.get("messages") or []
        shell = next((t["function"]["name"] for t in asked.get("tools") or [] if t.get("function", {}).get("name") == "bash"), None)
        results = [json.dumps(m.get("content"), ensure_ascii=False) for m in messages if m.get("role") == "tool"]
        Model.results += results[-1:]
        said, end = {"role": "assistant", "content": "Done."}, "stop"
        if shell and not results:
            call = {"index": 0, "id": "call_1", "type": "function",
                    "function": {"name": shell, "arguments": json.dumps({"command": Model.command, "description": "Run it"})}}
            said, end = {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
        base = {"id": "c1", "created": 1, "model": "m"}
        use = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not asked.get("stream"):
            return self.reply(dict(base, object="chat.completion", choices=[{"index": 0, "message": said, "finish_reason": end}], usage=use))
        base["object"] = "chat.completion.chunk"
        parts = [dict(base, choices=[{"index": 0, "delta": said, "finish_reason": None}]),
                 dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": end}]), dict(base, choices=[], usage=use)]
        self.reply("".join("data: %s\n\n" % json.dumps(p) for p in parts) + "data: [DONE]\n\n", "text/event-stream")

    def reply(self, what, kind="application/json"):
        data = (what if isinstance(what, str) else json.dumps(what)).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def put(path, text, program=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text if isinstance(text, str) else json.dumps(text))
    if program:
        os.chmod(path, 0o755)


# agent -> what starts it with a question, its settings (url: of the model), and what forbids `cargo build` in a file of the user's own
def pi(home, url):
    put(home + "/.pi/agent/models.json", {"providers": {"s": {"baseUrl": url, "api": "openai-completions", "apiKey": "x", "models": [{"id": "m"}]}}})
    return ["-p", "--model", "s/m"], (home + "/.pi/agent/extensions/my-gate.ts", GATE)


def crush(home, url):
    # (without --yolo `crush run` says yes to everything; with it, a name on that list is refused)
    rc = 'provider add s --type completions --base-url "%s" --api-key x\nmodel add s/m --name m --context-window 64000 --default-max-tokens 5000\n' % url
    put(home + "/.config/crush/crushrc", rc + "model large s/m\nmodel small s/m\n")
    return ["--yolo", "run", "--quiet"], (home + "/.config/crush/plugins/mine.sh", "permissions block cargo\n")


def jobs(inst):
    with urllib.request.urlopen(inst.url + "/jobs", timeout=10) as r:
        found = json.load(r)
    return found if isinstance(found, list) else found["jobs"]


def trial(agent, program, loadcap, top, url, check):
    home, project = os.path.join(top, agent, "home"), os.path.join(top, agent, "a project")
    log = os.path.join(project, "ran.log")
    for name, says in (("cargo", "this-was-built"), ("lightly", "light-ran")):
        put(os.path.join(home, "bin", name), '#!/bin/sh\necho "%s" | tee -a "%s"\n' % (says, log), program=True)
    put(os.path.join(project, "Cargo.toml"), "[package]\n")
    subprocess.run(["git", "init", "-q", project], check=True)
    options, (rule, text) = globals()[agent](home, url)

    def ran():
        return open(log).read().split() if os.path.exists(log) else []

    with Instance() as inst:
        env = inst.env(HOME=home, PATH=os.pathsep.join([home + "/bin", os.path.dirname(loadcap), os.environ["PATH"]]), CI="")
        env = {k: v for k, v in env.items() if not re.match(r"XDG_|PI_|CRUSH_|OPENAI_|ANTHROPIC_|LOADCAP_MAX_WAIT|LOADCAP_HOOK", k)}
        subprocess.run([loadcap, "hook", agent, "--write"], env=env, check=True, timeout=60)

        def ask(command):
            """-> (what the agent got from its shell, what ran, the jobs that this made)"""
            Model.command, Model.results = command, []
            before, had = {j["id"] for j in jobs(inst)} if inst else set(), len(ran())
            p = subprocess.run([program] + options + ["Do it."], env=env, cwd=project, timeout=180, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if not Model.results:
                print(p.stdout.decode("utf-8", "replace")[-2000:])
            return "\n".join(Model.results), ran()[had:], [j for j in jobs(inst) if j["id"] not in before] if inst else []

        go, seen = os.path.join(top, agent, "go"), []
        holder = subprocess.Popen([loadcap, "run", "--cpu", "all", "--label", "holder", "--", "sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.2; done', go],
                                  env=env, cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while not any(j.get("label") == "holder" for j in jobs(inst)):
                time.sleep(0.2)
            got, did, made = ask("lightly")
            check(did == ["light-ran"] and not made and holder.poll() is None, "%s: a light command doesn't wait" % agent, got, did, made)

            def let_go():
                """Once the build is seen waiting (after 60 s in any case)."""
                for _ in range(300):
                    if any(j.get("label") != "holder" and "cargo" in json.dumps(j) for j in jobs(inst)):
                        time.sleep(2)
                        seen.append(ran())
                        break
                    time.sleep(0.2)
                put(go, "")
            thread = threading.Thread(target=let_go)
            thread.start()
            got, did, made = ask("cargo build")
            thread.join()
        finally:
            put(go, "")
            holder.wait(30)
        check(seen == [["light-ran"]] and did == ["this-was-built"] and "this-was-built" in got and len(made) == 1,
              "%s: `cargo build` waited, ran, and the agent got its output" % agent, seen, got, did, made)
        old = open(rule).read() if os.path.exists(rule) else None
        put(rule, text)
        got, did, made = ask("cargo build")
        check(got and not did and not made, "%s: what the user forbids stays forbidden" % agent, got, did, made)
        put(rule, old) if old is not None else os.unlink(rule)
    inst = None         # (it is gone now)
    env["LOADCAP_PORT"] = "1"
    got, did, _ = ask("cargo build")
    check(did == ["this-was-built"], "%s: without a coordinator it runs as it was" % agent, got, did)


def main():
    agents = ("pi", "crush")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--need", nargs="*", default=[], choices=agents, metavar="AGENT", help="fail when one of these is missing")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    loadcap, wrong = shutil.which("loadcap"), []
    if not loadcap:
        sys.exit("loadcap must be in PATH")

    def check(ok, what, *seen):
        print("%s  %s%s" % ("ok   " if ok else "WRONG", what, "" if ok else ": %r" % (seen,)), flush=True)
        if not ok:
            wrong.append(what)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    top = os.path.realpath(tempfile.mkdtemp(prefix="loadcap-agents-"))
    try:
        for agent in agents:
            program = shutil.which(agent)
            if program:
                trial(agent, program, loadcap, top, "http://127.0.0.1:%d/v1" % server.server_port, check)
            elif agent in a.need:
                check(False, "%s: not in PATH" % agent)
            else:
                print("-      %s: not in PATH" % agent)
    finally:
        server.shutdown()
        shutil.rmtree(top, ignore_errors=True)
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    main()
