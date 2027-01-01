"""The short film of four agents that start the same heavy command at once on a small computer, without and with loadcap.

    python scripts/clip.py record --project vscode --work FOLDER --out FILE      # on GitHub's runners only: .github/workflows/clip.yml
    python scripts/clip.py film FILE --speed 25                                  # what is shown of it: docs/assets/clip.json
    node scripts/clip.mjs FOLDER                                                 # draws it: site/assets/clip-{light,dark}.{mp4,gif,png}

FOLDER of `record` has one checkout per agent: job0, job1, ... Codex and Claude Code take turns. A script takes the model's place
(tests/stand_in_model.py): it asks for the command, looks again while it runs, and says how it ended. It asks for the same line each time: with
loadcap, loadcap's own hook puts `loadcap run --` in front. The loadcap in PATH is used, with its default settings. Nothing is started again when
it was killed. The parts of a recording (--order):

    alone      one agent without loadcap
    without    all agents without loadcap
    with       all agents with loadcap, which sees this command for the first time
    again      after "with": the same once more, so that loadcap knows how much the command used
    sized      as "with", and a .loadcap.json says what the command needs

docs/worktrees.md#the-short-film has the numbers.
"""
import argparse
import codecs
import fcntl
import json
import os
import platform
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time

import psutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import stand_in_model  # noqa: E402

MAC, GB = platform.system() == "Darwin", 1073741824.0
CLEAN = ["git", "clean", "-xdfq", "-e", "node_modules", "-e", ".loadcap.json"]
PROJECTS = {
    "excalidraw": {"command": "yarn build", "asked": "Build it", "size": {"cpu": 3, "ram": "2.5GB"}},
    "vscode": {"command": "pnpm run typecheck-client", "asked": "Check the types", "size": {"cpu": 3, "ram": "7.5GB"}},
    "vscode-compile": {"command": "pnpm run compile-client", "asked": "Build it", "size": {"cpu": 3, "ram": "7.5GB"}},
    "grafana": {"command": "pnpm run build", "asked": "Build it", "size": {"cpu": 3, "ram": "4.5GB"}},
}
OK, BAD = "Finished without errors.", "It failed."
TITLE = "loadcap: agents' heavy jobs take turns"
NOTES = ["4 agents at once, Linux, 4 cores, 3 GB swap", "2nd round: loadcap knows the size by now"]
END = """<table>
<tr><th>Without loadcap</th><th>With loadcap</th></tr>
<tr><td><b class="n bad">18 of 36</b>type-checks of VS Code killed, memory full</td><td><b class="n ok">0 of 36</b>killed, in the same 9 rounds</td></tr>
<tr><td><b class="n bad">7 min or more</b>until 4 builds of Excalidraw were done. In 3 of 5 rounds none was after 10 min</td><td><b class="n ok">under 5 min</b>until all 4 were done, in 5 of 5 rounds</td></tr>
</table>
<p class="s">VS Code: Linux, 16 GB, 9 rounds. Excalidraw: a Mac with 7 GB, 5 rounds. Always 4 agents at once. loadcap 0.7.1, which saw each command for the first time.</p>
<p>Jobs that fit side by side don’t need it.</p>
<p>github.com/Ibrahem-al/loadcap</p>"""


class Model(stand_in_model.Model):
    said, seen = {}, {}      # agent -> how it ended and when; agent -> what its shell said

    def do_POST(self):
        self.agent = int(self.path[2])      # /a0/v1/messages
        self.text = "Ok."
        stand_in_model.Model.do_POST(self)

    def calls(self, call, asked):
        results = [json.dumps(r, ensure_ascii=False) for r in stand_in_model.results_of(asked.get("messages") or asked.get("input"))]
        if call and call[0] == "Bash":
            call[1]["timeout"] = 1800000        # (the most it lets one command take: see BASH_MAX_TIMEOUT_MS)
        if not call and results:
            last = results[-1]
            Model.seen.setdefault(self.agent, []).append([time.time(), last[-3000:]])
            running = re.search(r"session ID (\d+)", last)
            if running:
                return "write_stdin", {"session_id": int(running.group(1)), "chars": "", "yield_time_ms": 60000}
            code = re.search(r"(?:exited with code|Exit code|exit_code\D{0,4}) ?(-?\d+)", last)
            good = int(code.group(1)) == 0 if code else '"tool_result"' in last and '"is_error": true' not in last
            self.text = OK if good else "Killed (exit code 137)." if code and code.group(1) == "137" else BAD
            Model.said.setdefault(self.agent, [good, time.time(), int(code.group(1)) if code else None])
        return call

    def say_messages(self, call, asked):
        stand_in_model.Model.say_messages(self, self.calls(call, asked), asked)

    def say_responses(self, call, asked):
        stand_in_model.Model.say_responses(self, self.calls(call, asked), asked)

    def reply(self, what, kind="application/json"):
        what = what if isinstance(what, str) else json.dumps(what)
        stand_in_model.Model.reply(self, what.replace('"Done."', json.dumps(self.text)) if hasattr(self, "text") else what, kind)


def as_usual(argv):
    """The same out-of-memory score for every program that is started here (500: what a step on GitHub has)."""
    return argv if MAC else ["/bin/sh", "-c", 'echo 500 > /proc/self/oom_score_adj; exec "$@"', "sh"] + argv


class Screen(object):
    def __init__(self, command, env, folder, a):
        self.drawn, self.text = [], ""
        command = as_usual(command)
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.chdir(folder)
            time.sleep(0.3)
            os.execve(command[0], command, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", a.rows, a.columns, 0, 0))
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        decode = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return
            if not data:
                return
            text = decode.decode(data)
            self.drawn.append([time.time(), text])
            self.text += text
            for asked, answer in (("\x1b[c", "\x1b[?62;22c"), ("\x1b[6n", "\x1b[1;1R")):
                if asked in text:
                    os.write(self.fd, answer.encode())

    def type(self, text):
        for c in text:
            os.write(self.fd, c.encode())
            time.sleep(0.05)
        time.sleep(0.25)
        os.write(self.fd, b"\r")

    def end(self):
        try:
            below = psutil.Process(self.pid).children(recursive=True)
        except psutil.Error:
            below = []
        for s in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(self.pid, s)
            except OSError:
                pass
            for _ in range(30):
                try:
                    if os.waitpid(self.pid, os.WNOHANG)[0]:
                        break
                except OSError:
                    break
                time.sleep(0.1)
        for p in below:
            try:
                p.kill()
            except psutil.Error:
                pass


def machine():
    """-> [GB in use, GB of swap in use, GB held by the compressor (macOS), pressure: 1 normal, 2 warn, 4 critical (macOS) or stalled seconds (Linux)]"""
    m, s = psutil.virtual_memory(), psutil.swap_memory()
    squeezed, pressure = 0, 0
    if MAC:
        text = subprocess.run(["vm_stat"], stdout=subprocess.PIPE).stdout.decode()
        page = int(re.search(r"page size of (\d+)", text).group(1))
        squeezed = int(re.search(r"stored in compressor:\s+(\d+)", text).group(1)) * page / GB
        pressure = int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], stdout=subprocess.PIPE).stdout or 0)
    else:
        with open("/proc/pressure/memory") as f:
            pressure = int(re.search(r"full .*total=(\d+)", f.read()).group(1)) / 1e6
    return [round((m.total - m.available) / GB, 2), round(s.used / GB, 2), round(squeezed, 2), round(pressure, 1)]


def builds(screens):
    """-> GB resident in the `node` programs of each agent's build"""
    out = []
    for s in screens:
        held = 0
        try:
            for p in psutil.Process(s.pid).children(recursive=True):
                try:
                    if p.name().lower().startswith(("node", "mainthread", "esbuild")):
                        held += p.memory_info().rss
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
        out.append(round(held / GB, 2))
    return out


def sudo(*cmd):
    return subprocess.run(["sudo", "-n"] + list(cmd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def reset():
    os.sync()
    if MAC:
        sudo("purge")
        time.sleep(15)
        return
    sudo("sh", "-c", "echo 3 > /proc/sys/vm/drop_caches")
    with open("/proc/swaps") as f:
        swaps = [line.split()[0] for line in f.readlines()[1:]]
    for path in swaps:
        sudo("swapoff", path)
        sudo("swapon", path)
    sudo("dmesg", "--clear")
    time.sleep(5)


def put(path, what):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(what if isinstance(what, str) else json.dumps(what))


def half(name, folders, a, url):
    project = PROJECTS[a.project]
    for f in folders:
        subprocess.run(CLEAN, cwd=f, check=True)
        if os.path.exists(f + "/.loadcap.json"):
            os.remove(f + "/.loadcap.json")
    home = a.home if name == "again" else os.path.join(a.work, "home-%s-%d" % (name, int(time.time())))
    a.home = home
    os.makedirs(home, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "USER", "LOGNAME", "SHELL", "TMPDIR")}
    env.update(HOME=home, TERM="xterm-256color", LANG=env.get("LANG") or "en_US.UTF-8", ANTHROPIC_AUTH_TOKEN="x", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_TERMINAL_TITLE="1", BASH_MAX_TIMEOUT_MS="1800000",
               NX_SKIP_NX_CACHE="true", NX_DAEMON="false", NX_NO_CLOUD="true", COREPACK_ENABLE_DOWNLOAD_PROMPT="0")
    if name != "again":
        for profile in (".zprofile", ".bash_profile"):      # (a login shell of macOS puts another Node first; Codex uses such a shell)
            put(home + "/" + profile, 'export PATH="%s"\n' % env["PATH"])
        put(home + "/.claude.json", {"hasCompletedOnboarding": True, "projects": {f: {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True} for f in folders}})
        put(home + "/.claude/settings.json", {"theme": "dark-ansi", "skipDangerousModePermissionPrompt": True, "spinnerTipsEnabled": False})
        put(home + "/.codex/config.toml", 'model = "m"\nmodel_provider = "s"\napproval_policy = "never"\nsandbox_mode = "danger-full-access"\ncheck_for_update_on_startup = false\n'
            '\n[model_providers.s]\nname = "s"\nbase_url = "%s/a0/v1"\nwire_api = "responses"\nsupports_websockets = false\n' % url
            + "".join('\n[projects."%s"]\ntrust_level = "trusted"\n' % f for f in folders))
    loadcap = shutil.which("loadcap")
    if name not in ("without", "alone"):
        for line in (["start"], ["agents", "install", "--claude", "--codex", "--hooks"])[:1 if name == "again" else 2]:
            p = subprocess.run(as_usual([loadcap] + line), env=env, cwd=folders[0], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            print("$ loadcap %s\n%s" % (" ".join(line), p.stdout.decode()), flush=True)
            p.check_returncode()
        if name == "sized":
            for f in folders:
                put(f + "/.loadcap.json", {"commands": {project["command"]: project["size"]}})
    reset()
    stand_in_model.Model.command, Model.said, Model.seen = project["command"], {}, {}
    screens, rows, jobs, stop = [], [], [], threading.Event()

    def watch():
        while not stop.is_set():
            t = time.time()
            rows.append([t] + machine() + builds(screens))
            stop.wait(max(0.1, 0.5 - (time.time() - t)))

    def queue():
        while name not in ("without", "alone") and not stop.is_set():
            t = time.time()
            try:
                p = subprocess.run([loadcap, "status", "--json"], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
                jobs.append([t, json.loads(p.stdout or b"{}")])
            except (ValueError, subprocess.TimeoutExpired):
                pass
            stop.wait(1)
    watchers = [threading.Thread(target=watch), threading.Thread(target=queue)]
    try:
        for i, f in enumerate(folders):
            at = "%s/a%d" % (url, i)
            if i % 2 == 0:
                command = [shutil.which("codex"), "--dangerously-bypass-hook-trust", "-c", 'model_providers.s.base_url="%s/v1"' % at]
            else:
                command = [shutil.which("claude"), "--permission-mode", "bypassPermissions"]
            screens.append(Screen(command, dict(env, ANTHROPIC_BASE_URL=at), f, a))
            time.sleep(1)
        time.sleep(a.ready)
        for w in watchers:
            w.start()
        time.sleep(1.5)
        start = time.time()
        for i, s in enumerate(screens):
            time.sleep(max(0, start + i * a.apart - time.time()))
            s.type(project["asked"])
        while time.time() < start + a.at_most and len(Model.said) < len(screens):
            time.sleep(0.2)
        alive = [psutil.pid_exists(s.pid) and psutil.Process(s.pid).status() != psutil.STATUS_ZOMBIE for s in screens]
        time.sleep(3)
    finally:
        stop.set()
        for w in watchers:
            if w.is_alive():
                w.join()
        for s in screens:
            s.end()
    out = {"half": name, "ended": [[Model.said[i][0], round(Model.said[i][1] - start, 1), Model.said[i][2]] if i in Model.said else None for i in range(len(screens))],
           "agents_alive": alive, "columns": ["t", "used", "swap", "compressed", "pressure"], "rows": [[round(r[0] - start, 2)] + r[1:] for r in rows],
           "screens": [[[round(t - start, 3), x] for t, x in s.drawn] for s in screens],
           "seen": {i: [[round(t - start, 1), x] for t, x in v] for i, v in Model.seen.items()},
           "jobs": [[round(t - start, 2), [{k: j.get(k) for k in ("id", "state", "reason", "label", "asked")} for j in s.get("jobs") or []]] for t, s in jobs]}
    if not MAC:
        out["killed"] = re.findall(r"Out of memory: Killed process \d+ \(([^)]*)\).*?anon-rss:(\d+)kB", sudo("dmesg").stdout.decode("utf-8", "replace"))
    if name not in ("without", "alone"):
        out["status"] = jobs[len(jobs) // 3][1] if jobs else None
        p = subprocess.run([loadcap, "report"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(p.stdout.decode()[-3000:])
        subprocess.run([loadcap, "shutdown"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    top = [max(r[k] for r in out["rows"]) for k in (1, 2, 3)]
    print("RESULT %s %s: %s; most in use %.1f GB, swap %.1f GB, compressed %.1f GB; killed %s; agents alive %s"
          % (a.project, name, out["ended"], top[0], top[1], top[2], out.get("killed"), alive), flush=True)
    for i, s in enumerate(screens):
        print("--- agent %d, shell said: %s" % (i, [x[-700:] for _, x in Model.seen.get(i, [])][-2:]))
        if i not in Model.said:
            print("    its screen: " + re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", " ", s.text)[-700:])
    print(flush=True)
    return out


def protect_self():
    """Out of the group of GitHub's own service (systemd ends all of it when one program in it is killed), and never the one that is killed."""
    sudo("sh", "-c", "mkdir -p /sys/fs/cgroup/clip && echo %d > /sys/fs/cgroup/clip/cgroup.procs" % os.getpid()).check_returncode()
    sudo("choom", "-n", "-900", "-p", str(os.getpid())).check_returncode()


def version(program):
    return subprocess.run([shutil.which(program), "--version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode().strip()


def film(a):
    """Two parts of a recording, without what clip.html doesn't draw."""
    with open(a.recording, encoding="utf-8") as f:
        d = json.load(f)
    parts = {h["half"]: h for h in d["halves"]}

    def scene(h):
        ids, jobs = [], []          # (the agents ask one second after another, so the first job is the first agent's)
        for t, listed in h["jobs"]:
            ids += [j["id"] for j in listed if j["id"] not in ids]
            now = [[ids.index(j["id"]), j["state"], j["reason"]] for j in listed]
            if not jobs or jobs[-1][1] != now:
                jobs.append([t, now])
        end = max(e[1] for e in h["ended"]) + 5
        return {"name": h["half"], "ended": h["ended"], "memory": [r[:3] for r in h["rows"] if r[0] <= end], "jobs": jobs,
                "screens": [[x for x in s if x[0] <= end] for s in h["screens"]]}
    put(a.out, dict({k: d[k] for k in ("date", "project", "command", "asked", "versions", "computer")}, gb=d["computer"]["gb"], columns=d["columns"], rows=d["rows"],
                    speed=a.speed, title=TITLE, notes=NOTES, end=END, scenes=[scene(parts["without"]), scene(parts[a.second])]))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    f = sub.add_parser("film", help="choose what is shown of a recording")
    f.add_argument("recording")
    f.add_argument("--second", default="again")
    f.add_argument("--speed", type=float, default=25)
    f.add_argument("--out", default=os.path.join(ROOT, "docs", "assets", "clip.json"))
    ap_ = ap
    ap = sub.add_parser("record", help="on a GitHub runner")
    ap.add_argument("--project", choices=sorted(PROJECTS), required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--agents", type=int, default=4)
    ap.add_argument("--order", default="without,with,again")
    ap.add_argument("--ready", type=float, default=12)
    ap.add_argument("--apart", type=float, default=1.0)
    ap.add_argument("--at-most", type=float, default=600)
    ap.add_argument("--columns", type=int, default=46)
    ap.add_argument("--rows", type=int, default=16)
    ap.add_argument("--out", required=True)
    a = ap_.parse_args()
    if a.what == "film":
        return film(a)
    if not os.environ.get("GITHUB_ACTIONS"):
        sys.exit("It fills the memory of its computer on purpose: only on GitHub's runners.")
    if not MAC:
        protect_self()
    a.work = os.path.realpath(a.work)
    folders = [os.path.join(a.work, "job%d" % i) for i in range(a.agents)]
    server = stand_in_model.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    out = {"date": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "project": a.project, "command": PROJECTS[a.project]["command"],
           "versions": [version(p) for p in ("codex", "claude", "loadcap", "node")],
           "computer": {"system": platform.platform(), "cores": psutil.cpu_count(), "gb": round(psutil.virtual_memory().total / GB, 2), "swap": round(psutil.swap_memory().total / GB, 2)},
           "columns": a.columns, "rows": a.rows, "asked": PROJECTS[a.project]["asked"], "halves": []}
    print(out, flush=True)
    for name in a.order.split(","):
        out["halves"].append(half(name, folders[:1] if name == "alone" else folders, a, "http://127.0.0.1:%d" % server.server_port))
        put(os.path.abspath(a.out), out)


if __name__ == "__main__":
    main()
