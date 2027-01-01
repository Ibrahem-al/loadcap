"""`loadcap leftovers`: what is listed, what is only a "maybe", what is never listed, and how one is ended.

The rules run on made-up processes. The tests at the end start real ones of their own, and only ever end those (by id)."""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import psutil
import pytest

from loadcap import cli, leftover_kinds, leftover_restarts, leftovers, process_id, project_file

from real_runs import until

NOW = 1_000_000.0
AGENT_GONE = {"CLAUDECODE": "1", "CLAUDE_PID": "900001", "CLAUDE_CODE_SESSION_ID": "s-gone"}
VITE = ["node", "/w/app/node_modules/.bin/vite", "--port", "3000"]
MCP = ["node", "/w/node_modules/@playwright/mcp/cli.js"]


class Fake(leftovers.Proc):
    """A process that isn't there: everything Proc would read is given here."""

    def __init__(self, pid, argv, ppid=1, env=AGENT_GONE, age=7200, **facts):
        self.pid, self.argv, self.ppid, self.env = pid, argv, ppid, dict(env)
        self.exe, self.name = facts.pop("exe", ""), os.path.basename(argv[0]) if argv else ""
        self.started, self.birth = NOW - age, NOW - age
        self.facts = dict({"cwd": "/w/app", "session": 5, "terminal": None, "unit": "", "ignores_hangup": False,
                           "streams": {0: "null", 1: "pipe"}, "connections": (set(), []), "memory": 1 << 20}, **facts)

    def read_env(self):
        return self.env


for _name in ("cwd", "session", "terminal", "unit", "ignores_hangup", "streams", "connections", "memory"):
    setattr(Fake, _name, lambda self, _name=_name: self.facts[_name])


@pytest.fixture(autouse=True)
def machine(monkeypatch):
    monkeypatch.setattr(leftovers, "_init_name", lambda: "systemd")


CODEX = Fake(50, ["codex"], ppid=7, env={}, age=9000)              # an agent that runs


def find(*procs, own=(), **kw):
    return leftovers.find({p.pid: p for p in procs}, own=own, now=NOW, **kw)


def only(*procs, **kw):
    found = find(*procs, **kw)
    assert len(found) == 1, found
    return found[0]


# ------------------------------------------------------------------------------------- certain, and what makes it a maybe
def test_a_dev_server_whose_agent_has_ended_is_certain_and_says_why():
    i = only(Fake(10, VITE, connections=({3000}, [])))
    assert i.certain and i.kind == "dev server" and i.ports == [3000]
    assert "parent has ended" in i.evidence[0] and "Claude Code (process 900001), which has ended" in i.evidence[1]


@pytest.mark.parametrize("facts, word", [
    (dict(env={}), "nothing says that an agent"),
    (dict(ignores_hangup=True), "nohup"),
    (dict(ignores_hangup=None), "nohup"),
    (dict(streams={0: "null", 1: "/w/app/dev.log"}), "dev.log"),
    (dict(streams={0: "null", 1: "null"}), "/dev/null"),
    (dict(streams={}), "where its output goes"),
    (dict(connections=({3000}, [(50000, 3000)])), "1 open connection"),
    (dict(connections=None), "can't be read"),
    (dict(age=60), "less than 10 minutes"),
])
def test_one_sign_against_it_makes_it_a_maybe(facts, word):
    i = only(Fake(10, VITE, **facts))
    assert not i.certain and any(word in d for d in i.doubts), i.doubts


def test_the_output_file_of_an_agents_own_background_command_is_no_sign():
    out = "/private/tmp/claude-501/-w-app/1f/tasks/b1.output"
    assert only(Fake(10, VITE, streams={0: "null", 1: out})).certain
    assert not only(Fake(10, VITE, streams={0: "null", 1: "/private/tmp/claude-501/-w-app/1f/scratchpad/dev.log"})).certain


def test_a_script_that_runs_it_makes_it_a_maybe():
    i = only(Fake(10, ["bash", "scripts/dev.sh"]), Fake(11, VITE, ppid=10))
    assert not i.certain and any("dev.sh" in d for d in i.doubts)


IMPORT = ["python", "import_customers.py"]


@pytest.mark.parametrize("below, named", [
    ([VITE, IMPORT], "python import_customers.py"), ([IMPORT], "python import_customers.py"),
    ([["node", "server.js"], ["postgres", "-D", "db"]], "node server.js, postgres -D db"),
    ([["bash", "import.sh"]], "bash import.sh"),
    ([VITE], None), ([["node", "server.js"]], None), ([VITE, ["tee", "dev.log"]], None)])
def test_an_unknown_program_that_would_be_ended_too_is_named_and_makes_it_a_maybe(below, named):
    port = dict(connections=({3000}, [])) if below[0] != IMPORT and below[0][0] != "bash" else {}
    i = only(Fake(10, ["npm start"]), Fake(11, ["sh", "-c", "..."], ppid=10), *[Fake(12 + n, a, ppid=11, **port) for n, a in enumerate(below)])
    assert i.doubts == (["this would be ended too: " + named] if named else [])


def test_what_a_known_program_started_itself_is_no_sign():
    assert only(Fake(10, VITE), Fake(11, ["node", "worker.js"], ppid=10)).certain
    assert only(Fake(10, ["npx", "tsc"]), Fake(11, ["node", "/x/other.js"], ppid=10)).certain


@pytest.mark.parametrize("folder, certain", [("/w/app", False), ("/w", False), ("/w/app/web", False), ("/w/other", True), ("/", True)])
def test_an_agent_open_in_the_same_folder_may_have_taken_over(folder, certain):
    other = Fake(50, ["claude"], ppid=7, env={}, cwd=folder, age=60)
    assert only(Fake(10, VITE), other).certain is certain


def test_process_1_that_is_no_init_may_be_the_parent(monkeypatch):
    monkeypatch.setattr(leftovers, "_init_name", lambda: "node")
    assert not only(Fake(10, VITE)).certain


def test_a_marker_without_a_process_is_certain_only_when_no_such_agent_from_then_runs():
    codex = {"CODEX_THREAD_ID": "t"}
    old, new = Fake(50, ["codex", "app-server"], ppid=7, env={}, cwd="/x", age=9000), Fake(50, ["codex"], ppid=7, env={}, cwd="/x", age=60)
    assert not only(Fake(10, VITE, env=codex), old).certain
    assert only(Fake(10, VITE, env=codex), new).certain
    assert only(Fake(10, VITE, env=codex)).certain


@pytest.mark.parametrize("argv, runs", [
    (["/Applications/Cursor.app/Contents/MacOS/Cursor"], True), (["/usr/share/cursor/cursor", "--no-sandbox"], True),
    (["/h/.local/bin/agent", "--use-system-ca", "/h/.local/share/cursor-agent/versions/2026.12.23-045d656/index.js"], True),
    (["/h/.local/bin/agent", "--daemon"], False), (["vim", "cursor"], False)])
def test_cursor_is_known_as_the_app_and_as_its_command_agent(argv, runs):
    i = only(Fake(10, VITE, env={"CURSOR_AGENT": "1"}), Fake(50, argv, ppid=7, env={}, cwd="/", age=9000))
    assert i.certain is not runs and any("Cursor" in d for d in i.doubts) is runs


# ---------------------------------------------------------------------------------------------------- never listed
def test_children_of_a_live_agent_session_are_not_listed():
    agent = Fake(50, ["claude"], ppid=7, env={}, cwd="/x", age=9000)
    assert not find(agent, Fake(10, VITE, ppid=50))                                         # its child
    assert not find(agent, Fake(10, VITE, env=dict(AGENT_GONE, CLAUDE_PID="50")))           # its grandchild, handed to init
    # the session goes on in another process: `claude --resume <id>`, or one whose other children carry the id
    resumed = Fake(50, ["claude", "--resume", "s-gone"], ppid=7, env={}, cwd="/x", age=60)
    assert not find(resumed, Fake(10, VITE))
    assert not find(Fake(50, ["claude"], ppid=7, env={}, cwd="/x", age=60), Fake(51, ["sleep"], ppid=50), Fake(10, VITE))


def test_an_agents_pid_that_was_given_out_again_is_not_the_agent():
    assert only(Fake(50, ["vim"], ppid=7, env={}, cwd="/x", age=60), Fake(10, VITE, env=dict(AGENT_GONE, CLAUDE_PID="50"))).certain


def test_an_agent_process_that_cannot_be_read_counts_as_alive(monkeypatch):
    monkeypatch.setattr(leftovers.process_id, "birth", lambda pid: None)
    monkeypatch.setattr(leftovers.psutil, "pid_exists", lambda pid: True)
    assert not find(Fake(10, VITE))


@pytest.mark.parametrize("what", [
    dict(session=1),                                                        # launchd started it, or it is an opened app
    dict(unit="preview.service"),                                           # systemd
    dict(env=dict(AGENT_GONE, XPC_SERVICE_NAME="homebrew.mxcl.web")),       # brew services, also after it has forked
    dict(env=dict(AGENT_GONE, XPC_SERVICE_NAME="")),                        # (whose it is can't be told)
    dict(env=dict(AGENT_GONE, LOADCAP_JOB_ID="j_1")),                       # loadcap's own job
])
def test_services_and_loadcap_jobs_are_not_listed(what):
    assert not find(Fake(10, VITE, **what))
    if "env" in what:
        assert not find(Fake(10, ["sh", "-c", "vite"], env={}), Fake(11, VITE, ppid=10, **what))     # (macOS hides the shell's own)


def test_what_the_coordinator_or_this_command_runs_in_is_not_listed():
    assert not find(Fake(10, VITE), jobs={10})
    assert not find(Fake(10, VITE), Fake(11, ["sh"], ppid=10), own={11})


def test_what_runs_in_an_open_terminal_is_not_listed_but_one_whose_terminal_closed_is(monkeypatch):
    monkeypatch.setattr(leftovers.psutil, "pid_exists", lambda pid: pid == 5)
    # (process 5 is not in the table: in macOS's Terminal the session is that of `login`, which is root's)
    assert not find(Fake(10, VITE, terminal="/dev/ttys001", session=5))
    assert find(Fake(10, VITE, terminal="/dev/ttys001", session=6))


@pytest.mark.parametrize("root", [["tmux", "new"], ["tmux: server"], ["SCREEN"], ["zellij", "--server"], ["-zsh"], ["node", "/x/pm2/Daemon.js"],
                                  ["loadcap", "run", "--", "vite"], ["conmon"], ["claude"]])
def test_only_what_was_started_through_mere_starters_is_listed(root):
    assert not find(Fake(10, root, env={}), Fake(11, VITE, ppid=10))
    assert find(Fake(10, ["/bin/zsh", "-c", "npm run dev"], env={}), Fake(11, ["npm run dev"], ppid=10), Fake(12, VITE, ppid=11))


def test_a_tree_that_holds_an_agent_a_multiplexer_or_loadcap_is_not_listed():
    for inner in (["codex", "exec"], ["tmux"], ["python", "/v/bin/loadcap", "run"], ["python", "-m", "loadcap", "serve"]):
        assert not find(Fake(10, VITE), Fake(11, inner, ppid=10, env={}))


@pytest.mark.parametrize("argv", [["python", "dashboard/build.py", "--watch", "20"], ["python", "train.py"], ["bash", "keeper.sh"],
                                  ["/usr/sbin/cfprefsd", "agent"], ["ssh-agent", "-l"], []])
def test_an_unknown_program_is_not_listed_whatever_started_it(argv):
    assert not find(Fake(10, argv))


def test_other_users_processes_are_not_even_read(monkeypatch):
    class Other(object):
        pid = 4242

        def uids(self):
            return argparse.Namespace(real=os.getuid() + 1, effective=os.getuid() + 1)

        def __getattr__(self, name):
            raise AssertionError("read " + name)
    monkeypatch.setattr(leftovers.psutil, "process_iter", lambda: [Other()])
    assert leftovers.processes() == {}


# ------------------------------------------------------------------------------------------- MCP servers and browsers
def test_an_mcp_server_is_judged_by_its_pipe():
    gone = Fake(10, MCP, env={}, streams={0: "closed pipe", 1: "pipe"})
    assert only(gone).certain and "client is gone" in only(gone).evidence[1]
    assert not find(Fake(10, MCP, env={}, streams={0: "pipe", 1: "pipe"}))          # somebody still holds the other end
    assert not only(Fake(10, MCP, streams={0: "null", 1: "pipe"}, connections=({8080}, []))).certain


ESBUILD = ["/w/app/node_modules/@esbuild/linux-x64/bin/esbuild", "--service=0.25.0", "--ping"]


def test_a_build_helper_is_left_over_only_when_nobody_can_use_its_pipe():
    closed, held = {0: "closed pipe", 1: "closed pipe"}, {0: "pipe", 1: "pipe"}
    assert only(Fake(10, ESBUILD, streams=closed)).certain and only(Fake(10, ESBUILD, streams=closed)).kind == "build helper"
    assert not find(Fake(10, ESBUILD, streams=held))
    assert not only(Fake(10, ESBUILD, env={}, streams=closed)).certain              # nothing says that an agent started it
    assert not only(Fake(10, ESBUILD, streams={0: "null", 1: "pipe"})).certain and not only(Fake(10, ESBUILD, streams={})).certain
    assert not find(Fake(9, ["node", "server.js"]), Fake(10, ESBUILD, ppid=9, streams=closed))         # its parent runs


def test_an_mcp_server_named_after_a_browser_is_no_browser():
    named = ["chrome-devtools-mcp", "--headless"]
    gone = only(Fake(10, named, exe="/usr/bin/node", streams={0: "closed pipe", 1: "pipe"}))
    assert gone.certain and gone.kind == "MCP server"
    assert not find(Fake(10, named, exe="/usr/bin/node", streams={0: "pipe", 1: "pipe"}))
    assert leftover_kinds.kind(["chrome-devtools-mcp"], "/usr/bin/node") == "MCP server"


def test_a_program_that_named_itself_has_no_words_from_its_environment(monkeypatch):
    monkeypatch.setattr(leftovers, "MAC", True)
    assert leftovers._own_words(["mcp-server-we", "", "HOME=/h", "A=two\nlines"], "/opt/bin/node") == ["mcp-server-we"]
    for argv, exe in ((["make", "CC=clang"], "/usr/bin/make"), (["python3", "a.py", "lr=1"], "/x/Python"), ([], "")):
        assert leftovers._own_words(argv, exe) == argv


# ------------------------------------------------------------------------------------------ what comes back when ended
VITEST = ["node", "/w/app/node_modules/.bin/vitest", "run"]
LOOP = ["bash", "-c", "while true; do npx vitest run; sleep 5; done"]


def back(*procs, **kw):
    table = {p.pid: p for p in procs}
    return leftover_restarts.find(table, leftovers.find(table, own=(), now=NOW), **kw)


@pytest.mark.parametrize("argv, again", [
    (["node", "/w/node_modules/.bin/nodemon", "--exec", "vitest"], True), (["PM2 v5.3.0: God Daemon (/home/me/.pm2)"], True),
    (["watchexec", "--", "vitest"], True), (LOOP, True), (["zsh", "-c", "eval 'until npm test; do npm run fix; done'"], True),
    (["bash", "-c", "until curl -s localhost; do sleep 1; done; vitest run"], False),       # it only waits
    (["bash", "-c", "vitest run"], False), (["-zsh"], False), (["vim"], False), ([], False)])
def test_what_starts_its_command_again(argv, again):
    assert leftover_kinds.restarts(argv) is again


def test_a_run_that_comes_back_is_shown_with_what_starts_it_and_not_as_a_leftover():
    procs = [CODEX, Fake(51, LOOP, ppid=50, env={}), Fake(52, ["npx", "vitest"], ppid=51), Fake(53, VITEST, ppid=52, age=5),
             Fake(54, ["node (vitest 1)"], ppid=53, age=5)]
    assert not find(*procs)
    r, = back(*procs)
    assert (r.proc.pid, r.by.pid, r.agent.pid) == (52, 51, 50)         # (npx and what is below it are one run)
    assert "process 51 (bash" in leftover_restarts.reason(r) and "which Codex runs (process 50)" in leftover_restarts.reason(r)
    assert not back(*procs, jobs={51}) and not back(*procs, own={52})


@pytest.mark.parametrize("line, shown", [
    ("npx vitest run & while ! curl -s localhost; do ls; done; wait", False),       # a loop beside the run, which starts something else
    ("(npx vitest run > a.log) & until grep -q ok a.log; do sed -n 1p a.log; done", False),
    ("while true; do npm test; done", False),                                       # (this one was started by npx, not by npm)
    ("while true; do npx vitest run; done", True), ("until $CMD; do $CMD; done", True)])
def test_a_loop_counts_only_when_it_starts_the_run(line, shown):
    procs = [CODEX, Fake(51, ["zsh", "-c", line], ppid=50, env={}), Fake(52, ["npx", "vitest"], ppid=51), Fake(53, VITEST, ppid=52, age=5)]
    assert bool(back(*procs)) is shown


def test_a_run_that_nothing_restarts_or_that_is_in_an_open_terminal_is_not_shown(monkeypatch):
    monkeypatch.setattr(leftovers.psutil, "pid_exists", lambda pid: pid == 5)
    assert not back(CODEX, Fake(51, ["bash", "-c", "npx vitest"], ppid=50), Fake(52, VITEST, ppid=51))
    mine = dict(terminal="/dev/ttys001", session=5)             # (5, the terminal's `login`, is root's: not in the table)
    assert not back(Fake(6, ["nodemon"], ppid=5, **mine), Fake(7, VITEST, ppid=6, **mine))
    assert not back(Fake(6, LOOP, ppid=5, env={"LOADCAP_JOB_ID": "j_1"}), Fake(7, VITEST, ppid=6))


def test_a_loop_that_was_left_over_itself_is_ended_with_its_run_and_says_so():
    procs = [Fake(10, LOOP), Fake(11, VITEST, ppid=10, age=5)]
    assert any("process 10 starts it again" in e for e in only(*procs).evidence)
    assert not back(*procs)


def test_an_unknown_program_above_a_run_is_not_called_what_starts_it_again():
    assert not back(Fake(10, ["python", "run_all.py"]), Fake(11, VITEST, ppid=10, age=60))


def test_a_run_of_a_service_names_the_service(monkeypatch):
    for mac, facts in ((True, dict(session=1, env={"XPC_SERVICE_NAME": "me.tests"})), (False, dict(unit="me.tests"))):
        monkeypatch.setattr(leftovers, "MAC", mac)
        r, = back(Fake(10, VITEST, **facts))
        assert r.by is None and "service me.tests" in leftover_restarts.reason(r)


def test_a_headless_browser_is_certain_and_one_with_a_window_is_not():
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    quiet = {"streams": {0: "null", 1: "null"}, "exe": chrome}
    assert only(Fake(10, [chrome, "--headless=new", "--remote-debugging-port=0"], **quiet)).certain
    assert not only(Fake(10, [chrome, "--remote-debugging-port=9222"], **quiet)).certain
    assert not find(Fake(10, [chrome], **quiet)) and not find(Fake(10, [chrome, "--restore-last-session"], **quiet))


def test_the_hook_knows_the_same_servers():
    """The hook runs without the package and has a list of its own. A server that is new in one belongs into the other too, or here."""
    project_file.hook_part("pre_tool_use")
    hook = sys.modules["heavy_commands"]        # (that one loads the files beside it)
    ours = [[n] for n in leftover_kinds.SERVERS] + [[n, w] for n, words in leftover_kinds.SERVER_COMMANDS.items() for w in words]
    assert {" ".join(argv) for argv in ours if not hook._runs_on(argv, None)} == {
        "hypercorn", "metro", "next-server", "parcel", "puma", "rackup", "react-scripts", "start-storybook",
        "fastapi run", "flask run", "jekyll s", "php -S", "rails s", "rspack s", "webpack s"}
    assert {n for n in hook.SERVERS if leftover_kinds.kind([n]) != leftover_kinds.DEV} - leftover_kinds.RESTARTERS == {
        "electron", "json-server", "react-router-serve", "remix-serve", "serve", "sirv", "ts-node-dev"}


@pytest.mark.parametrize("line, kind", [
    ("npm run dev", "dev server"), ("pnpm dev:web", "dev server"), ("npm run build", None), ("npm test", None),
    ("react-router dev", "dev server"), ("react-router build", None),
    ("vercel dev", "dev server"), ("vercel deploy", None),
    ("netlify dev", "dev server"), ("netlify build", None),
    ("trunk serve", "dev server"), ("trunk build", None),
    ("zola serve", "dev server"), ("zola build", None),
    ("quarto preview", "dev server"), ("quarto render", None),
    ("php artisan serve", "dev server"), ("php artisan test", None),
    ("php artisan test --filter serve", None), ("php -c php.ini artisan serve", "dev server"),
    ("php artisan --filter serve test", None), ("php artisan --env production serve", "dev server"),
    ("vercel --scope team dev", "dev server"), ("vercel --scope=team dev", "dev server"),
    ("trunk --config trunk.yaml serve", "dev server"), ("trunk --config=trunk.yaml serve", "dev server"),
    ("react-router --mode development dev", "dev server"), ("react-router --mode=development dev", "dev server"),
    ("netlify --site foo dev", None), ("zola --base-url / serve", None), ("quarto --no-cache preview", None),
    ("vercel --cwd apps/web dev", "dev server"), ("react-router --config rr.config.ts dev", "dev server"),
    ("vercel --cwd apps/web deploy dev", None), ("react-router --config rr.config.ts build dev", None),
    ("yarn run -T dev", "dev server"), ("yarn run -B dev", "dev server"),
    ("yarn run --top-level dev", "dev server"), ("yarn --cwd web run -T dev", "dev server"),
    ("yarn run -T build dev", None), ("yarn run -B test", None),
    ("npm --no-fund exec vite dev", "dev server"), ("npm exec --no-fund vite dev", "dev server"),
    ("npm --silent dev", None),
    ("pnpm --silent dev", "dev server"), ("yarn --cwd web dev", "dev server"), ("bun --cwd web dev", "dev server"),
    ("bun --bun run dev", "dev server"),
    ("node /a/node_modules/npm/bin/npm-cli.js run dev", "dev server"),
    ("npm --silent run dev", "dev server"), ("npm --loglevel verbose run dev", "dev server"),
    ("pnpm --silent run dev", "dev server"), ("pnpm --reporter append-only run dev", "dev server"),
    ("yarn --silent run dev", "dev server"), ("bun --silent run dev", "dev server"),
    ("php -S 127.0.0.1:8000", "dev server"),
    ("pnpm --filter web exec vercel dev", "dev server"),
    ("npm --prefix web exec -- quarto preview", "dev server"),
    ("bun --filter web x react-router dev", "dev server"),
    ("npm --prefix web run dev", "dev server"), ("pnpm -F web run dev", "dev server"),
    ("yarn --cwd web run dev", "dev server"), ("bun --cwd web run dev", "dev server"),
    ("npm --prefix web run build", None),
    ("react-router build dev", None), ("vercel deploy dev", None), ("netlify build dev", None),
    ("trunk build serve", None), ("zola build serve", None), ("quarto render preview", None),
    ("rspack dev", "dev server"), ("rspack serve", "dev server"), ("rspack build", None),
    ("rsbuild dev", "dev server"), ("rsbuild preview", "dev server"), ("rsbuild build", None),
    ("docusaurus start", "dev server"), ("docusaurus serve", "dev server"), ("docusaurus build", None),
    ("vitepress dev docs", "dev server"), ("vitepress build docs", None),
    ("python /a/bin/sphinx-autobuild docs out", "dev server"), ("sphinx-build docs out", None),
    ("gunicorn app:app", "dev server"), ("python -m gunicorn app:app", "dev server"),
    ("node /a/node_modules/next/dist/bin/next dev", "dev server"), ("next-server (v16.0.1)", "dev server"),
    ("node /a/node_modules/vercel/dist/vc.js dev", "dev server"),
    ("node /a/node_modules/netlify-cli/bin/run.js dev", "dev server"),
    ("node /a/node_modules/@react-router/dev/bin.cjs dev", "dev server"),
    ("node /a/node_modules/@react-router/dev/dist/cli.js dev", "dev server"),
    ("node /a/node_modules/vercel/dist/vc.js deploy dev", None),
    ("node /a/node_modules/netlify-cli/bin/run.js build dev", None),
    ("php8.2 artisan serve", "dev server"),
    ("node /a/node_modules/vite/bin/vite.js build", None), ("python3 -m http.server 80", "dev server"),
    ("python manage.py runserver", "dev server"), ("python manage.py migrate", None), ("uv run uvicorn app:app", "dev server"),
    ("npm exec tsc --noEmit", "type checker"), ("node /a/node_modules/.bin/tsc --watch", "type checker"),
    ("node /a/node_modules/vitest/vitest.mjs run", "test run"), ("npx jest --watch", "test watcher"), ("node (vitest 3)", "test run"),
    ("npx -y @modelcontextprotocol/server-filesystem /x", "MCP server"), ("uvx mcp-server-git", "MCP server"),
    ("/a/node_modules/@esbuild/linux-x64/bin/esbuild --service=0.25.0 --ping", "build helper"), ("esbuild a.js --bundle", None),
    ("node /a/node_modules/esbuild/bin/esbuild --service=0.25.0", "build helper"),
    ("/a/dart-sass/src/dart /a/dart-sass/src/sass.snapshot --embedded", "build helper"), ("sass a.scss", None),
    ("node /a/node_modules/.bin/typescript-language-server --stdio", "language server"), ("typescript-language-server --version", None),
    ("webpack server", "dev server"), ("vp dev", "dev server"), ("parcel src/index.html", "dev server"),
    ("parcel build a.html", None), ("parcel watch a.html", "build watcher"), ("vite build --watch", "build watcher"), ("rollup -cw", "build watcher"),
    ("tsdown -w", "build watcher"), ("puma 8.2.1 (tcp://127.0.0.1:3000) [app]", "dev server"),
    ("jekyll s", "dev server"), ("jekyll build", None), ("bundle exec rspec", "test run"),
    ("node /home/me/mcp/index.js", None), ("python common/my_bridge.py loop", None), ("agent-browser-darwin-arm64 daemon", "headless browser"),
])
def test_kinds(line, kind):
    assert leftover_kinds.kind(line.split()) == kind


@pytest.mark.parametrize("argv", [
    ["node", "./node_modules/npm/bin/npm-cli.js", "exec", "--", "vercel", "dev"],
    ["node", "./node_modules/npm/bin/npx-cli.js", "-y", "react-router", "dev"],
])
def test_node_started_package_manager_commands_are_dev_servers(argv):
    assert leftover_kinds.kind(argv) == "dev server"


@pytest.mark.parametrize("line, who", [
    ("crush run x", "crush"), ("pi -p x", "pi"), ("node /a/node_modules/@earendil-works/pi-coding-agent/dist/cli.js -p x", "pi"),
    ("node /opt/homebrew/bin/pi", "pi"), ("/usr/local/bin/kiro-cli chat", "kiro"), ("junie --acp true", "junie"), ("grok", "grok"),
    ("droid exec x", "droid"), ("agy", "antigravity"), ("/a/cursor-agent -p x", "cursor"), ("python3 pi.py", None), ("sh pi.sh", None),
    ("node /a/node_modules/@anthropic-ai/claude-agent-sdk/cli.js -p", "claude"), ("/a/codex-acp", "codex")])
def test_agents_by_their_program(line, who):
    assert leftover_kinds.agent(line.split()) == who


def test_a_program_that_named_itself_is_shown_by_its_name_alone(monkeypatch):
    monkeypatch.setattr(leftovers, "MAC", True)

    class Named(object):
        pid = os.getpid()
        ppid, name, create_time = (lambda s: 1), (lambda s: "node"), (lambda s: 1.0)
        exe, cmdline = (lambda s: "/opt/bin/node"), (lambda s: ["mcp-server-we", "", "HOME=/h", "npm_config_//host/:x=1", "A=two\nlines"])
    assert leftovers.Proc(Named()).argv == ["mcp-server-we"]
    for argv, exe in ((["make", "CC=clang"], "/usr/bin/make"), (["python3", "a.py", "lr=1"], "/x/Python"),
                      (["python3", "--port=1"], "/x/Python"), ([], "")):
        assert leftovers._own_words(argv, exe) == argv


def test_the_systemd_unit_of_a_process():
    assert leftovers._unit("0::/user.slice/user-1000.slice/user@1000.service/app.slice/web.service\n") == "web.service"
    assert leftovers._unit("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-term-7.scope\n") == ""
    assert leftovers._unit("0::/user.slice/user-1000.slice/session-2.scope\n") == ""


# ------------------------------------------------------------------------------------------------------- what is shown
def test_credentials_in_a_command_line_are_not_shown():
    text = leftovers.command(["vite", "--token", "abc123", "--api-key=k1", "DB_PASSWORD=p1", "postgres://me:pw@db/x",
                              "https://x.test/?access_token=t1", "sk-abcdefghijklmnop", "--port", "3000", "\x1b[31m"])
    for secret in ("abc123", "k1", "p1", "pw@", "t1", "sk-a", "\x1b"):
        assert secret not in text
    assert "--port 3000" in text


def run(monkeypatch, capsys, found, *argv, **kw):
    """`loadcap leftovers argv`, with `found` as the answers of find(), one after the other. -> (exit code, output, stopped)"""
    answers, stopped = list(found), []
    monkeypatch.setattr(leftovers, "processes", lambda: dict(kw.get("table") or {}))
    monkeypatch.setattr(leftover_restarts, "AGAIN_S", 0)
    monkeypatch.setattr(leftovers, "find", lambda table, jobs=(): answers.pop(0) if len(answers) > 1 else answers[0])
    monkeypatch.setattr(leftovers, "measure", lambda items: None)
    monkeypatch.setattr(leftovers, "stop", lambda items: stopped.extend(i.id for i in items) or
                        [{"id": i.id, "result": "ended", "pids": []} for i in items])
    monkeypatch.setattr(leftovers.sys, "stdin", argparse.Namespace(isatty=lambda: kw.get("tty", False)))
    monkeypatch.setattr("builtins.input", lambda q: kw["answer"])
    rc = leftovers.main(cli.build_parser().parse_args(["leftovers"] + list(argv)))
    return rc, capsys.readouterr(), stopped


def test_a_long_path_does_not_push_the_command_out_of_the_line():
    long = "/Applications/" + "x" * 200
    assert leftovers._short([long + "/Python", "-m", "http.server"], "/w") == ["Python", "-m", "http.server"]
    assert leftovers._short(["node", "/w/app/node_modules/.bin/vite", "/w/apple"], "/w/app") == ["node", "node_modules/.bin/vite", "/w/apple"]
    assert leftovers._short(["npm run dev"], None) == ["npm", "run", "dev"]


@pytest.fixture
def two():
    return [only(Fake(10, VITE)), only(Fake(20, VITE, env={}))]


def test_listing_stops_nothing_and_json_has_the_evidence(monkeypatch, capsys, two):
    rc, out, stopped = run(monkeypatch, capsys, [two])
    assert (rc, stopped) == (0, []) and out.out.index(two[0].id) < out.out.index("Maybe") < out.out.index(two[1].id)
    rc, out, stopped = run(monkeypatch, capsys, [two], "--json")
    sure, maybe = json.loads(out.out)["leftovers"]
    assert stopped == [] and sure["certain"] and not maybe["certain"] and maybe["doubts"] and sure["evidence"]


def test_stop_takes_only_the_certain_ones_unless_an_id_is_given(monkeypatch, capsys, two):
    assert run(monkeypatch, capsys, [two], "--stop", "--yes")[2] == [two[0].id]
    assert run(monkeypatch, capsys, [two], "--stop", two[1].id, "--yes")[2] == [two[1].id]
    rc, out, stopped = run(monkeypatch, capsys, [two], "--stop", two[0].id, "10", "--yes")
    assert (rc, stopped) == (2, []) and "not in the list: 10" in out.err


def test_stop_says_what_it_ended(monkeypatch, capsys, two):
    out = run(monkeypatch, capsys, [two], "--stop", "--yes")[1].out
    assert "ended\n             dev server: node node_modules/.bin/vite --port 3000, in /w/app\n" in out
    r, = json.loads(run(monkeypatch, capsys, [two], "--stop", "--yes", "--json")[1].out)["stopped"]
    assert (r["kind"], r["command"], r["folder"]) == ("dev server", " ".join(VITE), "/w/app")


def test_a_run_that_comes_back_is_not_ended_by_its_pid_and_is_in_the_json(monkeypatch, capsys):
    table = {p.pid: p for p in [CODEX, Fake(51, LOOP, ppid=50), Fake(52, VITEST, ppid=51)]}
    rc, out, stopped = run(monkeypatch, capsys, [[]], "--stop", "52", "--yes", table=table)
    assert (rc, stopped) == (2, []) and "52 is not ended" in out.err and "process 51" in out.err
    got = json.loads(run(monkeypatch, capsys, [[]], "--json", table=table)[1].out)["restarted"]
    assert [(r["pid"], r["started_by"]["pid"], r["agent"], r["agent_pid"]) for r in got] == [(52, 51, "codex", 50)]
    assert "ending them doesn't help" in run(monkeypatch, capsys, [[]], table=table)[1].out


def test_stop_says_when_the_same_command_runs_again_and_who_started_it(monkeypatch, capsys, two):
    table = {}
    monkeypatch.setattr(leftovers.time, "sleep", lambda s: table.update({
        30: Fake(30, ["python", "keeper.py"], ppid=7, env={}), 31: Fake(31, ["sh", "-c", "vite"], ppid=30, env={}), 32: Fake(32, VITE, ppid=31)}))
    table[10] = two[0].main
    rc, out, stopped = run(monkeypatch, capsys, [two], "--stop", "--yes", table=table)
    assert (rc, stopped) == (1, ["%s" % two[0].id])
    assert "runs again as process 32, started by process 30 (python keeper.py)" in out.out


def test_the_folder_is_that_of_the_process_that_was_ended_not_of_the_one_in_the_listing(monkeypatch, capsys):
    """Below its shell the server was started anew while the question stood there."""
    shell, table = Fake(10, ["sh", "-c", "..."]), {}
    monkeypatch.setattr(leftovers.time, "sleep", lambda s: table.update({32: Fake(32, VITE)}))
    listed, now = only(shell, Fake(11, VITE, ppid=10, cwd=None)), only(shell, Fake(12, VITE, ppid=10))
    rc, out, stopped = run(monkeypatch, capsys, [[listed], [now]], "--stop", "--yes", table=table)
    assert (rc, stopped) == (1, [now.id]) and "runs again as process 32" in out.out


def test_stop_asks_first(monkeypatch, capsys, two):
    assert run(monkeypatch, capsys, [two], "--stop", tty=True, answer="")[2] == []
    assert run(monkeypatch, capsys, [two], "--stop", tty=True, answer="y")[2] == [two[0].id]
    rc, out, stopped = run(monkeypatch, capsys, [two], "--stop")
    assert (rc, stopped) == (2, []) and "--yes" in out.err


def test_what_changed_while_the_question_was_open_is_left_alone(monkeypatch, capsys, two):
    reused, doubtful = only(Fake(10, VITE, age=7000)), only(Fake(10, VITE, connections=({3000}, [(1, 3000)])))
    assert reused.id != two[0].id                                           # the same pid, another process
    rc, out, stopped = run(monkeypatch, capsys, [two, [reused]], "--stop", "--yes")
    assert (rc, stopped) == (1, []) and "left alone" in out.out
    assert doubtful.id == two[0].id
    assert run(monkeypatch, capsys, [two, [doubtful]], "--stop", "--yes")[2] == []


def test_yes_alone_is_a_mistake(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["leftovers", "--yes"])
    assert e.value.code == 2 and "--stop" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------------- real processes
AGENT = r"""
import os, subprocess, sys, time
env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "AI_AGENT", "LOADCAP", "GEMINI", "ANTIGRAVITY", "XPC_"))}
env.update(CLAUDECODE="1", CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID="test-%d" % os.getpid())
p = subprocess.Popen(["/bin/sh", "-c", sys.argv[1] + "; true"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, start_new_session=True)
print(p.pid, flush=True)
sys.stdin.readline()
os._exit(0)
"""
SERVER = """
import signal, socket, sys, time
if "--deaf" in sys.argv: signal.signal(signal.SIGTERM, signal.SIG_IGN)
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
time.sleep(120)
"""


class Agent(object):
    """A stand-in for an agent: starts one command in a shell of its own, as agents do, and ends when told to."""

    def __init__(self, folder, command):
        self.p = subprocess.Popen([sys.executable, "-c", AGENT, command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=str(folder))
        self.shell = int(self.p.stdout.readline())
        self.births = {self.shell: process_id.birth(self.shell)}

    def end(self):
        self.p.communicate(b"\n", timeout=20)
        return self

    def item(self, **kw):
        """The leftover it made, or None."""
        for i in leftovers.find(min_age=0, **kw):
            if i.root.pid == self.shell:
                self.births.update({p.pid: p.birth for p in i.tree})
                return i

    def wait_for_item(self, ok=lambda i: True):
        end = time.time() + 20
        while time.time() < end:
            i = self.item()
            if i and ok(i):
                return i
            time.sleep(0.1)
        raise AssertionError("not found: %s" % (i and leftovers.record(i)))


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.undo()                          # (the real process 1)
    bin_ = tmp_path / "app" / "node_modules" / ".bin"
    bin_.mkdir(parents=True)
    (bin_ / "vite").write_text(SERVER)
    (bin_ / "playwright-mcp").write_text(SERVER.replace("s = socket", "#"))
    agents = []

    def start(command):
        agents.append(Agent(tmp_path / "app", command.replace("PY", "'%s'" % sys.executable)))
        return agents[-1]
    yield start
    for a in agents:
        a.p.kill()
        a.p.wait()
        for pid, birth in a.births.items():
            if birth is not None and process_id.birth(pid) == birth:
                os.kill(pid, signal.SIGKILL)


needs_init = pytest.mark.skipif(leftovers._init_name() not in leftovers.INITS, reason="process 1 is no init here")


@needs_init
def test_a_real_dev_server_is_listed_only_once_its_agent_has_ended_and_can_be_ended(start):
    a = start("PY node_modules/.bin/vite")
    argv = lambda p: p.as_dict(["cmdline"])["cmdline"] or []     # noqa: E731  (one that is just starting can't be read)
    until(lambda: any(argv(p)[1:] == ["node_modules/.bin/vite"] for p in psutil.Process(a.shell).children()), "the server")
    assert a.item() is None                     # its agent runs
    a.end()
    i = a.wait_for_item(lambda i: i.ports)
    assert i.certain, i.doubts
    assert i.kind == "dev server" and len(i.tree) == 2 and i.main.cwd().endswith("/app")
    assert not next(x for x in leftovers.find() if x.id == i.id).certain            # (too young for the real limit)
    leftovers.measure([i])
    assert i.memory > 0
    assert leftovers.stop([i]) == [{"id": i.id, "result": "ended", "pids": []}]
    assert a.item() is None and all(process_id.is_gone(p, b) for p, b in a.births.items())


@needs_init
def test_a_real_one_that_ignores_sigterm_is_ended_by_force(start, monkeypatch):
    monkeypatch.setattr(leftovers, "TERM_WAIT_S", 0.5)
    i = start("PY node_modules/.bin/vite --deaf").end().wait_for_item(lambda i: i.ports)
    assert leftovers.stop([i]) == [{"id": i.id, "result": "killed", "pids": []}]


@needs_init
@pytest.mark.skipif(not shutil.which("nohup"), reason="needs nohup")
def test_a_real_one_started_with_nohup_or_a_log_file_is_a_maybe(start):
    a, b = start("nohup PY node_modules/.bin/vite").end(), start("PY node_modules/.bin/vite > dev.log 2>&1").end()
    assert any("nohup" in d for d in a.wait_for_item(lambda i: i.ports).doubts)
    assert b.wait_for_item(lambda i: i.ports).doubts == ["its output was sent to dev.log, so it may be meant to stay"]


@needs_init
def test_a_real_mcp_server_whose_client_is_gone(start):
    i = start("PY node_modules/.bin/playwright-mcp").end().wait_for_item()
    assert i.kind == "MCP server" and i.certain, i.doubts


@needs_init
def test_a_group_that_holds_something_else_is_not_signalled_as_a_group(start):
    a = start("PY node_modules/.bin/vite & PY -c 'import time; time.sleep(60)'").end()
    late = lambda i: next((p for p in i.tree if p.argv[-1:] == ["import time; time.sleep(60)"]), None)  # noqa
    i = a.wait_for_item(lambda i: i.ports and late(i))          # (on a busy computer it is still the shell for a moment)
    vite, other = i.main, late(i)
    i.tree = [vite]
    assert leftovers.stop([i])[0]["result"] == "ended"
    assert not process_id.is_gone(other.pid, other.birth)


@needs_init
def test_a_process_with_another_birth_is_never_signalled(start):
    i = start("PY node_modules/.bin/vite").end().wait_for_item(lambda i: i.ports)
    real = {p.pid: p.birth for p in i.tree}
    for p in i.tree:
        p.birth -= 1                            # what a pid that was given out again looks like
    leftovers.stop([i])
    assert not any(process_id.is_gone(pid, birth) for pid, birth in real.items())
