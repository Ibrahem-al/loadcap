#!/usr/bin/env python3
"""How much memory coding agents take, and how it changes as the session gets longer. Linux only, as root, on a computer that you throw away:

    python3 bench/agent_memory.py --install                     # the newest version of each, with npm, into /opt/agents
    python3 bench/agent_memory.py claude codex --out FILE.json  # adds to FILE; no name: all of them
    python3 bench/agent_memory.py --table FILE.json             # the table of the page

No account and no model: a small server on 127.0.0.1 (tests/stand_in_model.py) takes the model's place and asks for one shell command
after another. Each agent runs in its normal full-screen interface, in tmux, as a Linux user of its own, in a small git repository. Each
command prints 8 KB that differ every time. Counted is the PSS of all processes of that user, swap included, without tmux: memory that
several processes share counts once. At that moment no command runs."""
import argparse
import json
import os
import pwd
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from stand_in_model import SHELLS, Model, arguments, tools_of  # noqa: E402

TOP, WINDOW = "/opt/agents", 200000
PACKAGES = {
    "claude": ("@anthropic-ai/claude-code", "claude"), "codex": ("@openai/codex", "codex"), "copilot": ("@github/copilot", "copilot"),
    "crush": ("@charmland/crush", "crush"), "gemini": ("@google/gemini-cli", "gemini"), "opencode": ("opencode-ai", "opencode"),
    "pi": ("@earendil-works/pi-coding-agent", "pi"), "qwen": ("@qwen-code/qwen-code", "qwen"),
}
# 100 lines of 80 letters, other ones for each number
SAY = """#!/usr/bin/env python3
import random, sys
r = random.Random(int(sys.argv[1]))
for i in range(100):
    print(("%04d " % i + "".join(r.choice("abcdefghijklmnopqrstuvwxyz     ") for _ in range(74))))
"""


class Talk(Model):
    """Asks for commands as long as `left` says so. The driver sets that before each question."""
    left = asked = number = tokens = 0
    last, delay = time.time(), 0.0
    log = None
    lock = threading.Lock()

    def do_POST(self):
        Talk.last = time.time()
        raw = self.read()
        try:
            asked = json.loads(raw or b"{}")
        except ValueError:
            asked = {}
        path = self.path.split("?")[0]
        self.tokens = len(raw) // 4                     # (a rough count, so that the agents shorten their history when they usually do)
        if "count" in path.lower() and "token" in path.lower():
            return self.reply({"input_tokens": self.tokens, "totalTokens": self.tokens})
        said = asked.get("contents") or asked.get("messages") or asked.get("input") or []
        new = len(said)                                 # (all that came after the model's last turn: agents add reminders behind a result)
        while isinstance(said, list) and new and said[new - 1].get("role") not in ("assistant", "model") and said[new - 1].get("type") not in ("function_call", "reasoning"):
            new -= 1
        end = json.dumps(said[new:])
        tools = [t for t in tools_of(asked) if t]
        tool = next((s for s in SHELLS if s in tools), None)
        # the question of the driver, or the result of a command; anything else is the agent's own (a title, a summary)
        ours = "GO ON" in end or re.search(r'"tool_result"|function_call_output|functionResponse|"role": "tool"', end)
        if re.search(r"(detailed|structured|concise|context|handoff) (summary|checkpoint)|summary of (the|our|this) conversation|summarize", end, re.I):
            ours = False
        call = None
        with Talk.lock:
            Talk.number += 1
            self.number = Talk.number
            if tool and ours and Talk.left > 0:
                Talk.left -= 1
                Talk.asked += 1
                call = tool, arguments(tool, "say %d" % Talk.asked, tools)
            if Talk.log:
                print("%d %s %dk tokens, %d messages, %s, %s | %s" % (self.number, path, self.tokens // 1000, len(said), "tools" if tool else "no tools", "call" if call else "text", end[-160:]),
                      file=Talk.log, flush=True)
        time.sleep(Talk.delay)
        if "enerateContent" in path:
            self.say_gemini(call, "stream" in path)
        elif path.endswith("/messages"):
            self.say_messages(call, asked)
        elif path.endswith("/responses"):
            self.say_responses(call, asked)
        else:
            self.say_chat(call, asked)
        Talk.last = time.time()

    def reply(self, what, kind="application/json"):
        """Every answer gets numbers of its own, and says how long the question was."""
        text = what if isinstance(what, str) else json.dumps(what)
        if hasattr(self, "number"):
            text = re.sub(r'"(toolu_1|call_1|c1|fc1|r1|ms1|msg_1)"', r'"\1_%d"' % self.number, text)
            text = re.sub(r'"(prompt_tokens|input_tokens|promptTokenCount)": \d+', r'"\1": %d' % self.tokens, text)
            text = re.sub(r'"(total_tokens|totalTokenCount)": \d+', r'"\1": %d' % (self.tokens + 1), text)
        super().reply(text, kind)


def base(agent):
    """claude@2.1.86 -> claude"""
    return agent.split("@")[0]


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text if isinstance(text, str) else json.dumps(text))


def settings(agent, home, project, url):
    """Writes the agent's settings -> (options, environment)"""
    v1 = url + "/v1"
    if agent == "claude":
        put(home + "/.claude.json", {"hasCompletedOnboarding": True, "theme": "dark", "projects": {project: {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}})
        put(home + "/.claude/settings.json", {"skipDangerousModePermissionPrompt": True})
        return ["--permission-mode", "bypassPermissions"], {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": "x", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1",
                                                         "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(WINDOW)}
    if agent == "codex":
        put(home + "/.codex/config.toml", 'model = "m"\nmodel_provider = "s"\nmodel_context_window = %d\ncheck_for_update_on_startup = false\n\n[model_providers.s]\nname = "s"\nbase_url = "%s"\n'
            'wire_api = "responses"\nsupports_websockets = false\n\n[projects."%s"]\ntrust_level = "trusted"\n' % (WINDOW, v1, project))
        return ["--dangerously-bypass-approvals-and-sandbox"], {}
    if agent == "copilot":
        put(home + "/.copilot/config.json", {"trusted_folders": [project], "trustedFolders": [project], "banner": "never"})
        return ["--allow-all-tools"], {"COPILOT_PROVIDER_BASE_URL": v1, "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_API_KEY": "none", "COPILOT_MODEL": "m", "COPILOT_OFFLINE": "true",
                                       "COPILOT_PROVIDER_MAX_PROMPT_TOKENS": str(WINDOW)}
    if agent == "crush":
        put(home + "/.config/crush/crushrc", 'provider add s --type completions --base-url "%s" --api-key x\nmodel add s/m --name m --context-window %d --default-max-tokens 5000\n'
            "model large s/m\nmodel small s/m\n" % (v1, WINDOW))
        return ["--yolo"], {}
    if agent == "gemini":
        put(home + "/.gemini/settings.json", {"security": {"auth": {"selectedType": "gemini-api-key"}}, "general": {"enableAutoUpdate": False}, "model": {"compressionThreshold": 0.17, "disableLoopDetection": True}})
        return ["--yolo", "-m", "gemini-2.5-pro"], {"GEMINI_API_KEY": "x", "GOOGLE_GEMINI_BASE_URL": url, "GEMINI_CLI_TRUST_WORKSPACE": "true"}
    if agent == "opencode":
        model = {"name": "m", "limit": {"context": WINDOW, "output": 5000}}
        put(home + "/.config/opencode/opencode.json", {"model": "s/m", "provider": {"s": {"npm": "@ai-sdk/openai-compatible", "name": "s", "options": {"baseURL": v1, "apiKey": "x"}, "models": {"m": model}}}})
        return [], {"OPENCODE_DISABLE_AUTOUPDATE": "1"}
    if agent == "pi":
        put(home + "/.pi/agent/models.json", {"providers": {"s": {"baseUrl": v1, "api": "openai-completions", "apiKey": "x", "models": [{"id": "m", "contextWindow": WINDOW}]}}})
        return ["--model", "s/m"], {}
    put(home + "/.qwen/settings.json", {"general": {"enableAutoUpdate": False}})
    return ["--auth-type", "openai", "--openai-api-key", "x", "--openai-base-url", v1, "--model", "m", "-y"], {}


def processes(uid):
    """-> [(number, name, PSS with swap in KB, CPU seconds, the same without pages of files, command line)] of this user, without tmux"""
    found, tick = [], os.sysconf("SC_CLK_TCK")
    for d in os.listdir("/proc"):
        try:
            if not d.isdigit() or os.stat("/proc/" + d).st_uid != uid:
                continue
            stat = open("/proc/%s/stat" % d).read()
            name, rest = stat[stat.index("(") + 1:stat.rindex(")")], stat[stat.rindex(")") + 2:].split()
            if name.startswith("tmux") or rest[0] == "Z":
                continue
            maps = dict(re.findall(r"^(\w+):\s+(\d+)", open("/proc/%s/smaps_rollup" % d).read(), re.M))
            kb, own = int(maps["Pss"]) + int(maps["SwapPss"]), int(maps["Pss_Anon"]) + int(maps["SwapPss"])
            line = open("/proc/%s/cmdline" % d).read().replace("\0", " ").strip()
            found.append((int(d), name, kb, (int(rest[11]) + int(rest[12])) / tick, own, line))
        except (OSError, ValueError, KeyError):
            pass
    return found


class Session:
    """One agent in tmux. Several of one user can be open at the same time."""
    def __init__(self, agent, user, n, url):
        self.user, self.name, home = user, "s%d" % n, "/home/" + user
        project = "%s/project%d" % (home, n)
        os.makedirs(project)
        put(project + "/README.md", "# A small project\n")
        options, env = settings(base(agent), home, project, url)
        subprocess.run(["chown", "-R", user + ":", home], check=True)
        for command in (["git", "init", "-q"], ["git", "add", "-A"], ["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "commit", "-qm", "first"]):
            subprocess.run(["sudo", "-u", user, "-H", "git", "-C", project] + command[1:], check=True)
        line = ["env", "-i", "HOME=" + home, "USER=" + user, "SHELL=/bin/bash", "LANG=C.UTF-8", "TERM=tmux-256color", "COLORTERM=truecolor", "PATH=/opt/say:%s/%s/bin:/usr/bin:/bin" % (TOP, agent)]
        line += ["%s=%s" % e for e in env.items()] + ["%s/%s/node_modules/.bin/%s" % (TOP, agent, PACKAGES[base(agent)][1])] + options
        self.tmux("new-session", "-d", "-s", self.name, "-x", "120", "-y", "40", "-c", project, "exec " + " ".join("'%s'" % x for x in line))

    def tmux(self, *a):
        return subprocess.run(["sudo", "-u", self.user, "-H", "tmux"] + list(a), stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.decode("utf-8", "replace")

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", self.name)

    def type(self, text):
        self.tmux("send-keys", "-t", self.name, "-l", text)
        time.sleep(1)
        self.tmux("send-keys", "-t", self.name, "Enter")


def settled(quiet, limit):
    """Until nothing was asked for `quiet` seconds."""
    end = time.time() + limit
    while time.time() - Talk.last < quiet and time.time() < end:
        time.sleep(0.5)


def measure(uid):
    """The middle of three looks within six seconds."""
    looks = []
    for _ in range(3):
        looks.append(processes(uid))
        time.sleep(2)
    return sorted(looks, key=lambda p: sum(x[2] for x in p))[1]


def mb(found):
    return round(sum(p[2] for p in found) / 1024, 1)


class Peak:
    """The most memory of this user at any moment since the last question, looked at about ten times a second."""
    def __init__(self, uid):
        self.uid, self.most, self.end, self.lock = uid, 0, False, threading.Lock()
        threading.Thread(target=self.look, daemon=True).start()

    def look(self):
        while not self.end:
            now = mb(processes(self.uid))
            with self.lock:
                self.most = max(self.most, now)
            time.sleep(0.08)

    def take(self):
        with self.lock:
            most, self.most = self.most, 0
        return most


def step(commands, found, peak=None):
    return {"commands": commands, "mb": mb(found), "peak_mb": peak, "without_files_mb": round(sum(p[4] for p in found) / 1024, 1), "processes": [[p[1], round(p[2] / 1024, 1), p[5][:120]] for p in found]}


def trial(agent, a, log):
    user = "u-" + base(agent)
    subprocess.run(["pkill", "-KILL", "-u", user], stderr=subprocess.DEVNULL)
    time.sleep(1)
    subprocess.run(["userdel", "-rf", user], stderr=subprocess.DEVNULL)
    subprocess.run(["useradd", "-m", "-s", "/bin/bash", user], check=True)
    uid = pwd.getpwnam(user).pw_uid
    Talk.left = Talk.asked = 0
    Talk.log, Talk.last, Talk.delay = log, time.time(), a.delay
    server = ThreadingHTTPServer(("127.0.0.1", 0), Talk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d" % server.server_port
    package = json.load(open("%s/%s/node_modules/%s/package.json" % (TOP, agent, PACKAGES[base(agent)][0])))
    out = {"agent": base(agent), "version": package["version"], "day": time.strftime("%Y-%m-%d", time.gmtime()), "memory_gb": round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1),
           "cores": os.cpu_count(), "delay": a.delay, "steps": [], "open": []}
    peak = Peak(uid)
    try:
        s = Session(agent, user, 0, url)                # the very first start downloads and sets up things: not the one that counts
        time.sleep(a.wait)
        out["very_first_start_mb"], out["very_first_start_peak_mb"] = mb(measure(uid)), peak.take()
        s.tmux("kill-server")
        time.sleep(3)
        subprocess.run(["pkill", "-KILL", "-u", user])
        time.sleep(1)
        peak.take()
        s = Session(agent, user, 1, url)
        time.sleep(a.wait)
        found = measure(uid)
        out["steps"].append(step(0, found, peak.take()))
        if a.look:
            print(s.screen())
        start = time.time()
        while Talk.asked < a.commands:
            before, goal = Talk.asked, min(a.commands, (len(out["steps"])) * a.step)
            for _ in range(8):                          # (an agent that shortened its history may stop early: ask again)
                Talk.left, Talk.last = goal - Talk.asked, time.time()
                number = Talk.number
                s.type("GO ON")
                for _ in range(3):                      # (an interface that is still starting swallows the Enter key)
                    settled(4, 4)
                    if Talk.number != number:
                        break
                    s.tmux("send-keys", "-t", s.name, "Enter")
                settled(8, 900)
                if Talk.asked >= goal:
                    break
            Talk.left = 0
            if a.look:
                print(s.screen())
            if Talk.asked == before:
                out["wrong"] = "asked for nothing any more after %d commands, at most %.0f MB: %s" % (Talk.asked, peak.take(), s.screen()[-1500:])
                return out
            time.sleep(a.rest)
            found = measure(uid)
            out["steps"].append(step(Talk.asked, found, peak.take()))
            print("%s %s: %d commands, %.0f MB, at most %.0f MB, %d processes" % (agent, out["version"], Talk.asked, mb(found), out["steps"][-1]["peak_mb"], len(found)), flush=True)
        out["seconds"] = round(time.time() - start)
        cpu = sum(p[3] for p in processes(uid))
        time.sleep(a.idle)
        found = measure(uid)
        out["idle"] = {"seconds": a.idle + 6, "mb": mb(found), "cpu_seconds": round(sum(p[3] for p in found) - cpu, 2)}
        s.tmux("kill-server")
        time.sleep(3)
        out["left_after_closing"] = step(Talk.asked, processes(uid))["processes"]
        subprocess.run(["pkill", "-KILL", "-u", user])
        time.sleep(1)
        out["open"] = []
        for n in range(2, 2 + a.sessions):              # new ones beside each other, nothing asked yet
            Session(agent, user, n, url)
            time.sleep(a.wait)
            out["open"].append(mb(measure(uid)))
    finally:
        peak.end = True
        server.shutdown()
        subprocess.run(["pkill", "-KILL", "-u", user])
    return out


def table(file):
    runs = [r for r in json.load(open(file)) if "wrong" not in r]
    print("%-10s %-10s %4s %7s %7s %7s %7s %9s %9s" % ("agent", "version", "runs", "start", "middle", "end", "peak", "one more", "idle CPU"))
    for agent, version in sorted({(r["agent"], r["version"]) for r in runs}, key=lambda g: statistics.median(r["steps"][-1]["mb"] for r in runs if (r["agent"], r["version"]) == g)):
        mine = [r for r in runs if (r["agent"], r["version"]) == (agent, version)]

        def mid(get):
            return statistics.median(get(r) for r in mine)
        print("%-10s %-10s %4d %7.0f %7.0f %7.0f %7.0f %9.0f %8.1f%%" % (
            agent, version, len(mine), mid(lambda r: r["steps"][0]["mb"]), mid(lambda r: r["steps"][len(r["steps"]) // 2]["mb"]), mid(lambda r: r["steps"][-1]["mb"]),
            mid(lambda r: max(s["peak_mb"] for s in r["steps"])), mid(lambda r: (r["open"][-1] - r["open"][0]) / (len(r["open"]) - 1)),
            mid(lambda r: 100 * r["idle"]["cpu_seconds"] / r["idle"]["seconds"])))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("agents", nargs="*", help=", ".join(PACKAGES) + "; with a version: claude@2.1.86")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--table", metavar="FILE")
    ap.add_argument("--out", metavar="FILE")
    ap.add_argument("--commands", type=int, default=300)
    ap.add_argument("--step", type=int, default=50, help="measure after so many commands")
    ap.add_argument("--sessions", type=int, default=2, help="how many are opened beside each other at the end")
    ap.add_argument("--wait", type=int, default=25, help="seconds after the start")
    ap.add_argument("--rest", type=int, default=5, help="seconds before measuring")
    ap.add_argument("--idle", type=int, default=20, help="seconds of doing nothing at the end")
    ap.add_argument("--delay", type=float, default=0.2, help="seconds that the stand-in model thinks before each answer")
    ap.add_argument("--look", action="store_true", help="print the screens")
    ap.add_argument("--log", metavar="FILE", help="a line for each question to the stand-in model")
    a = ap.parse_args()
    if a.table:
        return table(a.table)
    if sys.platform != "linux" or os.geteuid():
        sys.exit("Linux, as root, on a computer that you throw away")
    agents = a.agents or list(PACKAGES)
    if a.install:
        for agent in agents:
            os.makedirs("%s/%s" % (TOP, agent), exist_ok=True)
            subprocess.run(["npm", "install", "--prefix", "%s/%s" % (TOP, agent), "--no-audit", "--no-fund", PACKAGES[base(agent)][0] + "@" + (agent.split("@") + ["latest"])[1]], check=True)
            os.makedirs("%s/%s/bin" % (TOP, agent), exist_ok=True)         # (a file of its own: two agents at once must not share its memory)
            shutil.copy(os.path.realpath(shutil.which("node")), "%s/%s/bin/node" % (TOP, agent))
        return None
    put("/opt/say/say", SAY)
    os.chmod("/opt/say/say", 0o755)
    if not shutil.which("tmux"):
        sys.exit("tmux is missing")
    for agent in agents:
        r = trial(agent, a, open(a.log, "a") if a.log else None)
        if r.get("wrong"):
            print("WRONG %s: %s" % (agent, r["wrong"]))
        if a.out:
            old = json.load(open(a.out)) if os.path.exists(a.out) else []
            with open(a.out, "w") as f:
                f.write("[\n" + ",\n".join(json.dumps(x) for x in old + [r]) + "\n]\n")
    return None


if __name__ == "__main__":
    main()
