"""`loadcap leftovers` on Windows: who is an orphan there, how command lines look, what is only a "maybe", and how one is ended.

The rules run on made-up processes, on every system. The tests at the end start real ones of their own, on Windows only."""
import ntpath
import os
import subprocess
import sys
import time

import psutil
import pytest

from loadcap import leftover_kinds as kinds, leftover_restarts, leftovers, process_id, system

from real_runs import until

NOW = 1_000_000.0
NODE, CMD, W = "C:\\Program Files\\nodejs\\node.exe", "C:\\WINDOWS\\system32\\cmd.exe", "C:\\w\\app"
VITE = [NODE, W + "\\node_modules\\.bin\\\\..\\vite\\bin\\vite.js", "--port", "3000"]
NPM = [NODE, "C:\\Program Files\\nodejs\\node_modules\\npm\\bin\\npm-cli.js", "run", "dev"]
MCP = [NODE, W + "\\node_modules\\.bin\\\\..\\@playwright\\mcp\\cli.js"]
GONE = {"CLAUDECODE": "1", "CLAUDE_PID": "900001", "CLAUDE_CODE_SESSION_ID": "s-gone"}
NOBODY = 900002             # a number that no process has
real = pytest.mark.skipif(not system.WINDOWS, reason="real processes of Windows")


class Fake(leftovers.Proc):
    def __init__(self, pid, argv, ppid=NOBODY, env=GONE, age=7200, console=0, **facts):
        self.pid, self.argv, self.ppid, self.env, self.table, self._console = pid, argv, ppid, dict(env), {}, console
        self.exe, self.name = argv[0], ntpath.basename(argv[0])
        self.started = self.birth = NOW - age
        self.facts = dict({"cwd": W, "streams": {0: "null", 1: "pipe"}, "connections": (set(), []), "memory": 1 << 20}, **facts)

    def read_env(self):
        return self.env

    def session(self):
        return None


for _name in ("cwd", "streams", "connections", "memory"):
    setattr(Fake, _name, lambda self, _name=_name: self.facts[_name])


@pytest.fixture
def rules(monkeypatch):
    """The rules for Windows, here; and no process outside the table, apart from 4."""
    monkeypatch.setattr(leftovers, "WINDOWS", True)
    monkeypatch.setattr(leftovers, "MAC", False)
    monkeypatch.setattr(kinds, "WINDOWS", True)
    monkeypatch.setattr(system, "program_name", lambda n: kinds.EXTENSION.sub("", n))
    monkeypatch.setattr(leftovers.os, "path", ntpath)
    monkeypatch.setattr(ntpath, "realpath", lambda p: p)
    monkeypatch.setattr(ntpath, "expanduser", lambda p: "C:\\Users\\me")
    monkeypatch.setattr(leftovers.os, "sep", "\\")
    monkeypatch.setattr(process_id, "birth", lambda pid: None)
    monkeypatch.setattr(leftovers, "_hidden_agents", lambda: [])
    monkeypatch.setattr(leftovers, "_with_window", set, raising=False)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == 4)


def find(*procs, **kw):
    table = {p.pid: p for p in procs}
    for p in procs:
        p.table = table
    return leftovers.find(table, own=(), now=NOW, **kw)


def only(*procs):
    found = find(*procs)
    assert len(found) == 1, found
    return found[0]


# ------------------------------------------------------------------------------------------------- who is an orphan
def test_one_whose_parent_has_ended_is_certain_and_says_which(rules):
    i = only(Fake(8, VITE, connections=({3000}, [])))
    assert i.certain and i.kind == "dev server" and i.ports == [3000], i.doubts
    assert i.evidence[0] == "the process that started it (%d) has ended" % NOBODY


def test_a_parent_that_runs_or_that_cannot_be_read_makes_it_no_orphan(rules):
    shell = [CMD]
    assert not find(Fake(40, shell, ppid=4, age=7300), Fake(8, VITE, ppid=40))
    assert not find(Fake(8, VITE, ppid=4))


def test_a_number_that_was_given_out_again_is_no_parent(rules):
    i = only(Fake(40, ["C:\\x\\editor.exe"], ppid=4, age=60), Fake(8, VITE, ppid=40))
    assert i.root.pid == 8 and len(i.tree) == 1


def test_a_younger_process_is_never_taken_for_a_child(rules):
    """An old program whose dead parent's number the dev server has now: --stop would have ended it too."""
    i = only(Fake(8, VITE, age=7200), Fake(60, ["C:\\x\\old.exe"], ppid=8, age=90000))
    assert [p.pid for p in i.tree] == [8]


def test_a_clock_that_was_set_back_a_little_makes_no_orphan(rules):
    assert not find(Fake(40, [CMD], ppid=4, age=7199), Fake(8, VITE, ppid=40, age=7200))


def test_what_runs_below_it_belongs_to_it(rules):
    i = only(Fake(8, NPM), Fake(12, [CMD, "/d", "/s", "/c", "vite --port 3000"], ppid=8, age=7100), Fake(16, VITE, ppid=12, age=7000))
    assert i.certain and [p.pid for p in i.tree] == [8, 12, 16] and i.main.pid == 8


def test_an_agent_that_still_runs_keeps_what_it_started(rules):
    agent = Fake(40, ["C:\\Users\\me\\.local\\bin\\claude.exe"], ppid=4, env={}, age=9000, cwd="D:\\")
    assert not find(agent, Fake(8, VITE, env=dict(GONE, CLAUDE_PID="40")))          # the shell between them has ended
    assert kinds.agent(agent.argv, agent.exe) == "claude"


# --------------------------------------------------------------------------------------------------------- doubts
@pytest.mark.parametrize("facts, word", [
    (dict(env={}), "nothing says that an agent"),
    (dict(streams={0: "null", 1: W + "\\dev.log"}), "sent to dev.log"),
    (dict(streams={0: "terminal", 1: "terminal"}), "a console of its own"),
    (dict(streams={}), "where its output goes"),
    (dict(connections=({3000}, [(50000, 3000)])), "1 open connection"),
    (dict(age=60), "less than 10 minutes"),
])
def test_one_sign_against_it_makes_it_a_maybe(rules, facts, word):
    i = only(Fake(8, VITE, **facts))
    assert not i.certain and any(word in d for d in i.doubts), i.doubts


@pytest.mark.parametrize("folder, certain", [("c:\\W\\APP", False), (W + "\\web", False), ("C:\\", True), ("C:\\Users\\me", True), ("C:\\w\\app2", True)])
def test_an_agent_open_in_the_same_folder_whatever_its_capitals(rules, folder, certain):
    assert only(Fake(8, VITE), Fake(40, ["claude.exe"], ppid=4, env={}, age=60, cwd=folder)).certain is certain


def test_what_prints_to_a_console_where_somebody_works_is_not_listed(rules):
    shell = Fake(40, ["powershell.exe"], ppid=4, env={}, age=9000, console=100)
    assert not find(shell, Fake(8, VITE, console=100))
    assert find(shell, Fake(8, VITE, console=104)) and find(shell, Fake(8, VITE, console=0))
    # a console that an agent made for its commands, and one that only orphans are left in
    agent = Fake(44, ["codex.exe"], ppid=4, env={}, age=60, cwd="D:\\")
    assert find(agent, Fake(48, ["bash.exe"], ppid=44, age=50, env={}, console=104), Fake(8, VITE, console=104))
    assert len(find(Fake(8, VITE, console=104), Fake(12, VITE, console=104))) == 2


def test_an_agent_that_was_started_as_administrator_is_a_sign(rules, monkeypatch):
    """Nothing but its name can be read: not whose it is, not its folder."""
    server = dict(env={"CODEX_THREAD_ID": "t"})
    assert only(Fake(8, VITE, **server)).certain
    monkeypatch.setattr(leftovers, "_hidden_agents", lambda: [77])
    assert only(Fake(8, VITE, **server)).doubts == ["an agent is open that can't be read (process 77), maybe started as administrator"]
    assert only(Fake(8, MCP, streams={0: "closed pipe", 1: "pipe"})).certain


def test_another_agent_that_looks_younger_may_be_the_one(rules):
    """It was started before the computer set its clock back, the server after that: Git Bash had started it, so its parent has ended."""
    server = Fake(8, VITE, env={"CODEX_THREAD_ID": "t"})
    assert only(server).evidence[1] == "started by Codex; no Codex still runs"
    i = only(server, Fake(40, ["codex.exe"], ppid=4, env={}, age=3600, cwd="D:\\"))
    assert i.doubts == ["started by Codex, and Codex is open, maybe the same one"]


def test_an_editor_that_a_dev_server_opened_makes_it_a_maybe(rules, monkeypatch):
    """--stop would end it at once, with what isn't saved in it."""
    procs = [Fake(8, VITE), Fake(12, ["C:\\x\\Code.exe", "main.js"], ppid=8, age=60)]
    assert only(*procs).certain
    monkeypatch.setattr(leftovers, "_with_window", lambda: {12, 500})
    assert only(*procs).doubts == ["it has an open window, which would be closed: %s main.js" % leftovers.system.program_name("Code.exe")]


def test_an_mcp_server_is_certain_only_with_a_closed_pipe(rules):
    assert only(Fake(8, MCP, streams={0: "closed pipe", 1: "pipe"})).certain
    assert not find(Fake(8, MCP, streams={0: "pipe", 1: "pipe"}))
    assert not only(Fake(8, MCP, streams={})).certain


# -------------------------------------------------------------------------------------------------- command lines
@pytest.mark.parametrize("argv, kind", [
    (VITE, kinds.DEV), (NPM, kinds.DEV), (MCP, kinds.MCP), ([NODE, "C:\\x\\pnpm\\bin\\pnpm.cjs", "dev"], kinds.DEV),
    (["php", "artisan", "test", "--filter", "serve"], None), (["php", "-c", "php.ini", "artisan", "serve"], kinds.DEV),
    (["php", "artisan", "--filter", "serve", "test"], None), (["php", "artisan", "--env", "production", "serve"], kinds.DEV),
    (["php", "artisan", "--env=production", "serve"], kinds.DEV), (["php", "artisan", "-e", "production", "serve"], None),
    (["php", "artisan", "-e=production", "serve"], None),
    (["vercel", "--scope", "team", "dev"], kinds.DEV), (["vercel", "--scope=team", "dev"], kinds.DEV),
    (["trunk", "--config", "trunk.yaml", "serve"], kinds.DEV), (["trunk", "--config=trunk.yaml", "serve"], kinds.DEV),
    (["react-router", "--mode", "development", "dev"], kinds.DEV),
    (["react-router", "--mode=development", "dev"], kinds.DEV),
    (["react-router", "--config", "rr.config.ts", "dev"], kinds.DEV),
    (["vercel", "--cwd", "C:\\w\\app", "dev"], kinds.DEV),
    (["netlify", "--site", "foo", "dev"], None), (["zola", "--base-url", "/", "serve"], None),
    (["quarto", "--no-cache", "preview"], None),
    (["react-router", "--config", "rr.config.ts", "build", "dev"], None),
    (["vercel", "--cwd", "C:\\w\\app", "deploy", "dev"], None),
    (["yarn", "run", "-T", "dev"], kinds.DEV), (["yarn", "run", "-B", "dev"], kinds.DEV),
    (["yarn", "run", "--top-level", "dev"], kinds.DEV), (["yarn", "--cwd", "web", "run", "-T", "dev"], kinds.DEV),
    (["yarn", "run", "-T", "build", "dev"], None),
    (["vercel", "dev", "--help"], None), (["netlify", "dev", "-h"], None), (["trunk", "serve", "--help"], None),
    (["zola", "serve", "--help"], None), (["quarto", "preview", "--help"], None),
    (["php", "artisan", "serve", "--help"], None), (["vercel", "--help", "dev"], None),
    (["php", "artisan", "--version", "serve"], None), (["uvicorn", "app:app", "--help"], None),
    (["python", "-m", "http.server", "-h"], None),
    (["php", "-S", "127.0.0.1:8000"], kinds.DEV), (["pnpm", "--filter", "web", "exec", "vercel", "dev"], kinds.DEV),
    (["npm", "--silent", "run", "dev"], kinds.DEV), (["npm", "--loglevel", "verbose", "run", "dev"], kinds.DEV),
    (["npm", "--no-fund", "exec", "vite", "dev"], kinds.DEV),
    (["npm", "exec", "--no-fund", "vite", "dev"], kinds.DEV), (["npm", "--silent", "dev"], None),
    (["pnpm", "--silent", "run", "dev"], kinds.DEV), (["pnpm", "--reporter", "append-only", "run", "dev"], kinds.DEV),
    (["yarn", "--silent", "run", "dev"], kinds.DEV), (["bun", "--silent", "run", "dev"], kinds.DEV),
    (["pnpm", "--silent", "dev"], kinds.DEV), (["yarn", "--cwd", "web", "dev"], kinds.DEV),
    (["bun", "--cwd", "web", "dev"], kinds.DEV), (["bun", "--bun", "run", "dev"], kinds.DEV),
    ([NODE, "C:\\w\\app\\node_modules\\npm\\bin\\npm-cli.js", "run", "dev"], kinds.DEV),
    (["npm", "--prefix", "web", "exec", "--", "quarto", "preview"], kinds.DEV),
    (["bun", "--filter", "web", "x", "react-router", "dev"], kinds.DEV),
    ([NODE, "C:\\Program Files\\nodejs\\node_modules\\npm\\bin\\npm-cli.js", "exec", "--", "vercel", "dev"], kinds.DEV),
    ([NODE, "C:\\Program Files\\nodejs\\node_modules\\npm\\bin\\npx-cli.js", "-y", "react-router", "dev"], kinds.DEV),
    ([NODE, "C:\\Users\\joelo\\AppData\\Roaming\\npm\\node_modules\\vercel\\dist\\vc.js", "dev"], kinds.DEV),
    ([NODE, "C:\\w\\app\\node_modules\\netlify-cli\\bin\\run.js", "dev"], kinds.DEV),
    ([NODE, "C:\\w\\app\\node_modules\\.bin\\..\\netlify-cli\\bin\\run.js", "dev"], kinds.DEV),
    ([NODE, "C:\\w\\app\\node_modules\\@react-router\\dev\\bin.cjs", "dev"], kinds.DEV),
    ([NODE, "C:\\w\\app\\node_modules\\@react-router\\dev\\dist\\cli.js", "dev"], kinds.DEV),
    ([NODE, "C:\\Users\\joelo\\AppData\\Roaming\\npm\\node_modules\\vercel\\dist\\vc.js", "deploy", "dev"], None),
    ([NODE, "C:\\w\\app\\node_modules\\netlify-cli\\bin\\run.js", "build", "dev"], None),
    (["php8.2", "artisan", "serve"], kinds.DEV),
    (["npm", "--prefix", "web", "run", "dev"], kinds.DEV), (["npm", "--prefix=web", "run", "dev"], kinds.DEV),
    (["pnpm", "--filter", "web", "run", "dev"], kinds.DEV), (["pnpm", "-F", "web", "run", "dev"], kinds.DEV),
    (["yarn", "--cwd", "web", "run", "dev"], kinds.DEV), (["bun", "--cwd", "web", "run", "dev"], kinds.DEV),
    (["npm", "--prefix", "web", "run", "build"], None),
    (["react-router", "build", "dev"], None), (["vercel", "deploy", "dev"], None),
    (["netlify", "build", "dev"], None), (["trunk", "build", "serve"], None),
    (["zola", "build", "serve"], None), (["quarto", "render", "preview"], None),
    (["C:\\Python313\\python.exe", "-m", "http.server"], kinds.DEV), (["C:\\v\\Scripts\\python.exe", "C:\\v\\Scripts\\uvicorn.exe", "a:b"], kinds.DEV),
    ([W + "\\node_modules\\@esbuild\\win32-x64\\esbuild.exe", "--service=0.25.0", "--ping"], kinds.HELPER),
    (["C:\\p\\chrome-headless-shell.exe", "--remote-debugging-pipe"], kinds.BROWSER), (["C:\\p\\chrome.exe"], None),
    ([NODE, W + "\\node_modules\\vitest\\vitest.mjs", "--watch"], kinds.TEST_WATCH), ([NODE, "server.js"], None), (["C:\\x\\Notepad.EXE"], None)])
def test_programs_are_known_by_their_command_line(rules, argv, kind):
    assert kinds.kind(argv, argv[0]) == kind


@pytest.mark.parametrize("argv, wrapper, file", [
    ([CMD, "/d", "/s", "/c", "vite --port 3000"], True, None), (["cmd", "/c", "C:\\Program Files\\nodejs\\npm.cmd", "run", "dev"], True, None),
    (["CMD.EXE", "/C", W + "\\node_modules\\.bin\\vite.cmd"], True, None), (["cmd", "/c", "scripts\\dev.bat", "x"], False, "scripts/dev.bat"),
    (["cmd", "/cdev.cmd"], False, "dev.cmd"), (["cmd", "/c", "npm run dev & cleanup.bat"], True, None), (["cmd"], False, None), (["cmd", "/k", "npm run dev"], False, None),
    (["powershell.exe", "-NoProfile", "-Command", "npm run dev"], True, None), (["pwsh", "-NoLogo", "-ep", "Bypass", "-enc", "AAA"], True, None),
    (["powershell", "-ExecutionPolicy", "Bypass", "-File", "C:\\w\\dev.ps1"], False, "C:/w/dev.ps1"), (["pwsh", "dev.ps1"], False, "dev.ps1"),
    (["pwsh"], False, None), (["powershell", "-NoExit"], False, None), (["bash.exe", "-c", "npm run dev"], True, None), (["bash.exe", "dev.sh"], False, "dev.sh"),
    (["C:\\Program Files\\Git\\usr\\bin\\bash.exe", "/c/Program Files/nodejs/npm", "run", "dev"], True, None), (["sh.exe", "node_modules/.bin/vite"], True, None)])
def test_what_a_shell_was_told(rules, argv, wrapper, file):
    assert (kinds.is_wrapper(argv), kinds.shell_script(argv)) == (wrapper, file)


def test_npm_in_git_bash_is_found_below_its_script(rules):
    """As the real Claude Code left it: the two shells show no environment, and what started the first was there only for a moment."""
    line = ["C:\\Program Files\\Git\\usr\\bin\\bash.exe", "/c/Program Files/nodejs/npm", "run", "dev"]
    procs = [Fake(8, line, env={}), Fake(12, line, ppid=8, age=7190, env={}), Fake(16, NPM, ppid=12, age=7180), Fake(20, [CMD, "/d", "/s", "/c", "vite"], ppid=16, age=7170),
             Fake(24, VITE, ppid=20, age=7160)]
    i = only(*procs)
    assert "(process 900001)" in i.evidence[1]
    assert i.certain and i.agent == "claude" and len(i.tree) == 5 and leftovers._line(i.main.argv, W) == "npm run dev", i.doubts
    # somebody's own, in an open window of Git Bash: nothing there has a parent that still runs
    for p in procs:
        p._console = 100
    assert not find(Fake(4000, ["C:\\Program Files\\Git\\usr\\bin\\bash.exe", "--login", "-i"], env={}, console=100), *procs)


@pytest.mark.parametrize("argv, prompt", [(["cmd"], True), (["cmd", "/k", "x"], True), (["pwsh.exe", "-NoLogo"], True), (["-bash"], True), (["bash", "-i"], True),
                                          (["bash", "-c", "x"], False), (["cmd", "/c", "x"], False), (["pwsh", "a.ps1"], False), (["node"], False)])
def test_a_shell_that_waits_for_input(rules, argv, prompt):
    assert kinds.is_prompt(argv) is prompt


def test_a_batch_file_that_runs_it_makes_it_a_maybe(rules):
    i = only(Fake(8, [CMD, "/c", "dev.bat"]), Fake(12, VITE, ppid=8, age=7100))
    assert i.doubts == ["a script runs it (dev.bat)"]


def test_how_it_is_shown(rules):
    assert leftovers._line(["node.exe", W + "\\a b.js", "--token", "abc"], W) == 'node "a b.js" --token [secret]'
    assert leftovers._home("C:\\Users\\me\\x") == "~\\x"


def test_what_nodemon_starts_again_is_named(rules):
    procs = [Fake(40, [NODE, W + "\\node_modules\\nodemon\\bin\\nodemon.js"], ppid=4, env={}), Fake(44, [NODE, W + "\\node_modules\\jest\\bin\\jest.js"], ppid=40, age=7100)]
    table = {p.pid: p for p in procs}
    assert [(r.proc.pid, r.by.pid) for r in leftover_restarts.find(table, [])] == [(44, 40)]


# ------------------------------------------------------------------------------------------------- real processes
AGENT = """
import os, subprocess, sys
env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "LOADCAP", "GEMINI"))}
env.update(CLAUDECODE="1", CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID="test-%d" % os.getpid())
how = sys.argv[1]
out = {"file": lambda: open("dev.log", "w"), "null": lambda: subprocess.DEVNULL}.get(how, lambda: subprocess.PIPE)()
if how in ("window", "hidden"):
    look = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0 if how == "hidden" else 4)
    p = subprocess.Popen(sys.argv[2:], env=env, startupinfo=look, creationflags=subprocess.CREATE_NEW_CONSOLE)
elif how == "shared":
    p = subprocess.Popen(sys.argv[2:], env=env, stdout=subprocess.DEVNULL)
else:
    p = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=out, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
print(p.pid, flush=True)
sys.stdin.readline()
os._exit(0)
"""
WINDOW = """
import ctypes, time
ctypes.windll.user32.CreateWindowExW(0, "STATIC", "not saved", 0x10CF0000, 0, 0, 200, 100, None, None, None, None)
time.sleep(120)
"""
SERVER = "WINDOW = " + repr(WINDOW) + """
import socket, subprocess, sys, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
if "--child" in sys.argv: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
if "--window" in sys.argv: subprocess.Popen([sys.executable, "-c", WINDOW])
for _ in range(300 if "--many" in sys.argv else 0):
    subprocess.Popen(["ping", "-n", "60", "127.0.0.1"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    time.sleep(0.02)
if "--read" in sys.argv: sys.stdin.buffer.read()
time.sleep(120)
"""


@pytest.fixture
def start(tmp_path):
    bin_ = tmp_path / "app" / "node_modules" / ".bin"
    bin_.mkdir(parents=True)
    for name in ("vite", "playwright-mcp"):
        (bin_ / name).write_text(SERVER.replace("s = socket", "#") if name != "vite" else SERVER)
    agents, trees = [], {}

    def start(how, *words):
        p = subprocess.Popen([sys.executable, "-c", AGENT, how] + list(words), stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=str(tmp_path / "app"))
        agents.append(p)
        p.server = int(p.stdout.readline())
        trees[p.server] = process_id.birth(p.server)
        p.end = lambda: p.communicate(b"\n", timeout=20)
        return p
    yield start
    for p in agents:
        p.kill()
        p.wait()
    for pid, birth in trees.items():
        if process_id.birth(pid) == birth:
            for q in psutil.Process(pid).children(recursive=True) + [psutil.Process(pid)]:
                q.kill()


def vite(*options):
    return (sys.executable, "node_modules/.bin/vite") + options


def item(server):
    return next((i for i in leftovers.find(min_age=0) if i.root.pid == server), None)


def listed(server, ok=lambda i: True):
    got = []
    until(lambda: got.append(item(server)) or (got[-1] and ok(got[-1])), "the leftover")
    return got[-1]


@real
def test_a_real_server_is_listed_once_its_agent_has_ended_and_ended_with_its_child(start):
    a = start("pipe", *vite("--child"))
    until(lambda: len(psutil.Process(a.server).children()) > 0, "its child")
    assert item(a.server) is None
    a.end()
    i = listed(a.server, lambda i: i.ports)
    assert i.certain and i.kind == "dev server" and i.agent == "claude" and len(i.tree) == 2, i.doubts
    assert os.path.basename(i.main.cwd()) == "app"
    leftovers.measure([i])
    assert i.memory > 1 << 20
    assert leftovers.stop([i]) == [{"id": i.id, "result": "ended", "pids": []}]
    assert all(process_id.is_gone(p.pid, p.birth) for p in i.tree)


@real
@pytest.mark.parametrize("how, doubt", [("file", "dev.log"), ("null", "/dev/null"), ("hidden", "a console of its own"), ("window", "a console of its own")])
def test_where_a_real_one_prints(start, how, doubt):
    a = start(how, *vite())
    a.end()
    listed(a.server, lambda i: i.ports and any(doubt in d for d in i.doubts))


@real
def test_a_real_one_in_the_console_of_somebody_else_is_not_listed(start):
    a = start("shared", *vite())            # (in our own console, where this test goes on)
    a.end()
    if not leftovers.win.console(os.getpid()):
        pytest.skip("this test has no console itself")
    until(lambda: leftovers.Proc(psutil.Process(a.server)).connections()[0], "its port")
    assert item(a.server) is None


@real
@pytest.mark.parametrize("read", [(), ("--read",)])
def test_a_real_mcp_server_before_and_after_its_client_has_ended(start, read):
    a = start("pipe", sys.executable, "node_modules/.bin/playwright-mcp", *read)
    time.sleep(1)
    t0 = time.monotonic()
    assert leftovers.win.streams(a.server).get(0) == "pipe"             # (also while it waits in a read)
    assert time.monotonic() - t0 < 5
    a.end()
    i = listed(a.server)
    assert i.kind == "MCP server" and i.certain, i.doubts


@real
def test_a_command_that_has_looked_at_a_waiting_program_ends_at_once(start):
    a = start("pipe", sys.executable, "node_modules/.bin/playwright-mcp", "--read")
    code = "import sys; from loadcap import leftovers_windows as win; print(win.streams(int(sys.argv[1])))"
    out = subprocess.run([sys.executable, "-c", code, str(a.server)], stdout=subprocess.PIPE, timeout=20, cwd=os.path.dirname(os.path.dirname(leftovers.__file__)))
    assert out.returncode == 0 and b"pipe" in out.stdout
    assert psutil.Process(a.server).is_running()


@real
def test_a_process_with_another_birth_is_never_ended(start):
    a = start("pipe", *vite())
    a.end()
    i = listed(a.server, lambda i: i.ports)
    i.root.birth -= 1                       # what a number that was given out again looks like
    leftovers.stop([i])
    assert psutil.Process(a.server).is_running()


@real
def test_what_it_has_started_since_it_was_listed_ends_too(start):
    a = start("pipe", *vite("--child"))
    until(lambda: len(psutil.Process(a.server).children()) > 0, "its child")
    a.end()
    i = listed(a.server, lambda i: len(i.tree) == 2)
    child = i.tree.pop()
    assert leftovers.stop([i])[0]["result"] == "ended"
    until(lambda: process_id.is_gone(child.pid, child.birth), "the child's end")


@real
def test_a_real_window_below_it_makes_it_a_maybe_and_a_console_does_not(start):
    a, b = start("pipe", *vite("--window")), start("window", *vite())
    a.end()
    b.end()
    assert len(listed(a.server, lambda i: any("open window" in d and "would be closed" in d for d in i.doubts)).tree) == 2
    assert not any("would be closed" in d for d in listed(b.server).doubts)


@real
def test_one_that_keeps_starting_others_leaves_none_behind(start):
    a = start("pipe", *vite("--many"))
    a.end()
    i = listed(a.server, lambda i: len(i.tree) > 3)
    assert leftovers.stop([i])[0]["result"] == "ended"
    time.sleep(1)
    left = []
    for p in psutil.process_iter():
        if leftovers._try(p.ppid) == a.server:
            try:
                p.kill()
                left.append(p)
            except psutil.NoSuchProcess:
                pass            # it has ended: Windows lists it as long as some program holds it open
    assert not left


@real
def test_only_this_users_processes_are_looked_at():
    table = leftovers.processes()
    assert os.getpid() in table and 4 not in table
    services = [p for p in psutil.process_iter() if p.name().lower() == "services.exe"]
    assert services and services[0].pid not in table


@real
def test_nobody_is_asked_when_the_input_is_nul(start):
    out = subprocess.run([sys.executable, "-m", "loadcap", "leftovers", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60,
                         cwd=os.path.dirname(os.path.dirname(leftovers.__file__)))
    assert out.returncode == 0 and b'"leftovers"' in out.stdout
    assert leftovers._somebody_there() in (True, False)
