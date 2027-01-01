"""loadcap on Windows: real commands, real Job Objects, an isolated coordinator. (conftest.py lists which of the other
tests do not apply to Windows, and why.)"""
import asyncio
import ctypes
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import warnings
from types import SimpleNamespace

import pytest

if os.name != "nt":
    pytest.skip("Windows only", allow_module_level=True)

import psutil  # noqa: E402

from loadcap import awake as awake_py, cli, process_id, run_cmd, run_limits, run_memory, system, windows  # noqa: E402
from loadcap.core import Core  # noqa: E402
from loadcap.db import DB  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import made_up  # noqa: E402
from instance import Instance  # noqa: E402
from windows_tree import Tree, run as run_tree  # noqa: E402

PY = sys.executable
CLI = [PY, "-m", "loadcap"]
RUN = CLI + ["run", "--ram", "0.1"]
SLEEP = "import time; time.sleep(120)"


@pytest.fixture(scope="module")
def coordinator():
    with Instance() as inst:
        def api(path, method="GET", body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(inst.url + path, data, {"Content-Type": "application/json"}, method=method)
            return json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        inst.api = api
        api("/settings", "PUT", {"max_cpu_cores": 2, "ram_headroom_gb": 0})
        yield inst


@pytest.fixture
def start(coordinator):
    procs = []

    def f(*args, **kw):
        kw.setdefault("env", coordinator.env())
        kw.setdefault("cwd", ROOT)
        procs.append(Tree(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw))
        return procs[-1]
    yield f
    for p in procs:
        p.end()


def until(f, what, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        got = f()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("waited %d s for %s" % (seconds, what))


def tree(tmp_path, then=SLEEP):
    """A command that starts a child, which starts a grandchild; each writes its pid. -> (command, pids())"""
    script = tmp_path / "tree.py"
    script.write_text("import os, subprocess, sys, time\n"
                      "n = int(sys.argv[1])\n"
                      "p = subprocess.Popen([sys.executable, __file__, str(n - 1)]) if n else None\n"
                      "open(os.path.join(os.path.dirname(__file__), 'pid%d' % n), 'w').write(str(os.getpid()))\n"
                      "time.sleep(120) if n < 2 else None\n"
                      "while n == 2 and not os.path.exists(os.path.join(os.path.dirname(__file__), 'pid0')): time.sleep(0.05)\n"
                      + then + "\n")

    def pids():
        files = [tmp_path / ("pid%d" % n) for n in range(3)]
        got = [f.read_text() for f in files if f.exists()]
        return [int(g) for g in got] if len(got) == 3 and all(got) else None
    return [PY, str(script), "2"], pids


def alive(pids):
    return [p for p in pids if psutil.pid_exists(p)]


def job_of(coordinator, label):
    return next((j for j in coordinator.api("/jobs") if j["label"] == label), None)


# ------------------------------------------------------------------------------------------- output, exit code
@pytest.mark.parametrize("code", [0, 7, 255, 3221225477, 4294967295])
def test_the_exit_code_is_kept(start, code):
    p = start(*RUN, "-q", "--", PY, "-c", "import ctypes; ctypes.windll.kernel32.ExitProcess(%d)" % code)
    out, err = p.communicate(timeout=60)
    assert (p.returncode, out, err) == (code, b"", b"")


def test_input_and_output_pass_through_unchanged(start):
    data = bytes(range(256)) * 2000 + "ü €\r\n\n".encode("utf-8")
    copy = "import sys; d = sys.stdin.buffer.read(); sys.stdout.buffer.write(d); sys.stderr.buffer.write(d[:300])"
    out, err = start(*RUN, "-q", "--", PY, "-c", copy, stdin=subprocess.PIPE).communicate(data, timeout=60)
    assert out == data and err == data[:300]


def test_a_command_that_does_not_exist_and_one_that_is_no_program(start, tmp_path):
    p = start(*RUN, "-q", "--", "no-such-program-here")
    assert b"command not found: no-such-program-here" in p.communicate(timeout=60)[1] and p.returncode == 127
    (tmp_path / "text.exe").write_text("not a program")
    p = start(*RUN, "-q", "--", str(tmp_path / "text.exe"))
    assert b"cannot run" in p.communicate(timeout=60)[1] and p.returncode == 126
    (tmp_path / "build.sh").write_text("#!/bin/sh\necho hi\n")
    p = start(*RUN, "-q", "--", str(tmp_path / "build.sh"))
    assert b"loadcap run -- bash " in p.communicate(timeout=60)[1] and p.returncode == 126


def test_a_timeout_in_these_tests_ends_what_holds_the_pipes(tmp_path):
    """Also a process whose parent is gone, as Git Bash leaves them."""
    (tmp_path / "child.py").write_text("import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(120)")
    pid = tmp_path / "pid"
    code = "import subprocess, sys; subprocess.Popen([sys.executable] + sys.argv[1:]); print('started')"
    t0 = time.time()
    with pytest.raises(subprocess.TimeoutExpired) as e:
        run_tree([PY, "-c", code, str(tmp_path / "child.py"), str(pid)], timeout=8, stdout=subprocess.PIPE)
    assert time.time() - t0 < 60 and e.value.output.split() == [b"started"]
    until(lambda: not alive([int(pid.read_text())]), "it to end")


def test_a_program_in_the_current_folder_needs_a_path(start, tmp_path, coordinator):
    """As in PowerShell. A project could bring its own cargo.exe."""
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"), str(tmp_path / "onlyhere.exe"))
    env = dict(coordinator.env(), PYTHONPATH=ROOT)
    env.pop("NoDefaultCurrentDirectoryInExePath".upper(), None)         # (os.environ has all names in capitals)
    p = start(*RUN, "-q", "--", "onlyhere", cwd=str(tmp_path), env=env)
    assert b"command not found: onlyhere" in p.communicate(timeout=60)[1] and p.returncode == 127
    p = start(*RUN, "-q", "--", ".\\onlyhere", cwd=str(tmp_path), env=env)
    assert p.communicate(timeout=60)[0].strip() and p.returncode == 0


@pytest.mark.parametrize("shell, line", [("", ".\\gradlew C:\\a"), ("MINGW64", "./gradlew 'C:\\a'")])
def test_a_program_in_the_current_folder_is_named_with_its_path(start, tmp_path, coordinator, shell, line):
    """cmd starts it without one, so "command not found" alone leads nowhere."""
    (tmp_path / "gradlew.bat").write_text("@exit /b 3\n")
    env = dict(coordinator.env(), PYTHONPATH=ROOT, MSYSTEM=shell)
    p = start(*RUN, "-q", "--", "gradlew", "C:\\a", cwd=str(tmp_path), env=env)
    said = p.communicate(timeout=60)[1].decode()
    assert "command not found: gradlew (it is in this folder: loadcap run -- %s)" % line in said and p.returncode == 127, said
    p = start(*RUN, "-q", "--", line.split()[0], "C:\\a", cwd=str(tmp_path), env=env)
    p.communicate(timeout=60)
    assert p.returncode == 3
    p = start(*RUN, "-q", "--", "gradl", "build", cwd=str(tmp_path), env=env)      # (GitHub's machines have a gradle)
    assert b"it is in this folder" not in p.communicate(timeout=60)[1] and p.returncode == 127


def test_the_names_of_variables_keep_their_small_letters(start, coordinator):
    """Windows doesn't tell them apart, but bash and what npm starts with it do."""
    names = "import nt; print(sorted(n for n in nt.environ if n.lower() in ('foo_bar', 'loadcap_job_id')))"
    out, err = start(*RUN, "-q", "--", PY, "-c", names, env=dict(coordinator.env(), Foo_Bar="1")).communicate(timeout=60)
    assert out.split() == [b"['Foo_Bar',", b"'LOADCAP_JOB_ID']"], err


ARGS = ["plain", "two words", "a&echo injected", "%PATH%", "100%", 'say "hi"', "x^y", "!v!", "(a|b)<c>", "back\\slash\\", "two words\\",
        '"&calc&"', "", "ü€", "--x=1;2,3", "%OS%&echo injected", 'a\\"b']


def test_a_batch_file_on_the_path_runs_and_gets_its_arguments_as_they_are(start, tmp_path, coordinator):
    (tmp_path / "bin dir").mkdir()
    (tmp_path / "show.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
    (tmp_path / "bin dir" / "tool.cmd").write_text('@"%s" "%s" %%*\n@exit /b 9\n' % (PY, tmp_path / "show.py"))
    env = coordinator.env()
    env["PATH"] = str(tmp_path / "bin dir") + os.pathsep + env["PATH"]
    p = start(*RUN, "-q", "--", "tool", *ARGS, env=env)
    out, err = p.communicate(timeout=60)
    assert json.loads(out) == ARGS, err
    assert p.returncode == 9


@pytest.mark.skipif(not shutil.which("npm"), reason="needs npm")
def test_npm_works(start):
    p = start(*RUN, "-q", "--", "npm", "--version")
    out, err = p.communicate(timeout=90)
    assert p.returncode == 0 and out.strip()[:1].isdigit(), err


def test_a_line_break_in_an_argument_for_a_batch_file_is_refused(tmp_path):
    (tmp_path / "tool.cmd").write_text("@exit /b 0\n")
    with pytest.raises(OSError, match="line break"):
        system.start([str(tmp_path / "tool.cmd"), "a\nb"])


# --------------------------------------------------------------------------------- the tree belongs to the job
def test_what_a_command_leaves_behind_ends_with_it(start, tmp_path):
    cmd, pids = tree(tmp_path, then="sys.exit(3)")
    p = start(*RUN, "-q", "--", *cmd)
    p.communicate(timeout=60)       # (it would wait for the pipes that a leftover process holds)
    assert p.returncode == 3
    until(lambda: not alive(pids()), "the tree to end")


HELPERS = "import os; print(os.environ.get('_MSPDBSRV_ENDPOINT_'), os.environ.get('MSBUILDDISABLENODEREUSE'))"


def test_builds_share_no_helper_process_that_ends_with_one_of_them(start, coordinator):
    """mspdbsrv.exe and MSBuild's workers serve every build of the user, but end with the command that started them."""
    env = coordinator.env()
    env.pop("_MSPDBSRV_ENDPOINT_", None)
    env.pop("MSBUILDDISABLENODEREUSE", None)
    inner = [PY, "-c", "import subprocess, sys; %s; sys.stdout.flush(); subprocess.call(%r)" % (HELPERS, RUN + ["-q", "--", PY, "-c", HELPERS])]
    said = []
    for cmd in (inner, inner):
        out, err = start(*RUN, "-q", "--", *cmd, env=env).communicate(timeout=60)
        said += out.decode().splitlines()
    names = [line.split()[0] for line in said]
    assert len(set(names)) == 4 and all(n.startswith("loadcap-") for n in names), said       # (a nested run ends its own too)
    assert [line.split()[1] for line in said] == ["1"] * 4


def test_what_the_user_has_set_for_these_helpers_counts(start, coordinator):
    env = dict(coordinator.env(), _MSPDBSRV_ENDPOINT_="mine", MSBUILDDISABLENODEREUSE="0")
    out, err = start(*RUN, "-q", "--", PY, "-c", HELPERS, env=env).communicate(timeout=60)
    assert out.split() == [b"mine", b"0"], err


# In a step of a CI runner the same has to hold as elsewhere, without the guard of the other systems (run_guard.py). GitHub's runner
# (src/Runner.Sdk/ProcessInvoker.cs) presses Ctrl-C and Ctrl-Break in the step's console, then kills the step with all below it.
CI = {"GITHUB_ACTIONS": "true"}


@pytest.mark.parametrize("ci", [{}, CI], ids=["", "ci"])
def test_a_killed_loadcap_run_takes_its_command_with_it(start, tmp_path, coordinator, ci):
    cmd, pids = tree(tmp_path)
    label = "killed" + " in ci" * bool(ci)
    p = start(*RUN, "-q", "--label", label, "--", *cmd, env=coordinator.env(**ci))
    until(pids, "the tree")
    until(lambda: job_of(coordinator, label)["pid"], "its pid")
    kids = psutil.Process(p.pid).children(recursive=True)       # (python.exe of a venv starts the real one)
    p.kill()
    until(lambda: not alive(pids() + [k.pid for k in kids]), "the tree to end")
    until(lambda: job_of(coordinator, label)["state"] == "finished", "the coordinator to notice")
    assert [job_of(coordinator, label)[k] for k in ("end_reason", "reason")] == ["stopped", "its loadcap run was killed"]
    assert not [l for l in coordinator.api("/leases") if l["status"] == "granted"]


@pytest.mark.parametrize("how, end", [("with it", "stopped"), ("alone", "unknown"), ("while we were away", "unknown")])
def test_only_a_command_that_ended_with_its_killed_loadcap_run_was_stopped(tmp_path, monkeypatch, how, end):
    core = made_up.coordinator(tmp_path / "q.db")
    p = subprocess.Popen([PY, "-c", SLEEP])
    try:
        jid, _ = made_up.ask(core, job={"waiter": process_id.myself()})
        core.progress(jid, {"pid": p.pid})
        for where in ("jobs", "unwaited"):
            monkeypatch.setattr("loadcap.core.%s.waiter_gone" % where, lambda *_: True)
        if how == "alone":
            core.check_jobs()           # (one look at which the command goes on)
            assert core.job(jid)["state"] == "running"
    finally:
        p.kill()
        p.wait()
    if how == "while we were away":
        core._ended_away.add(jid)
    core.check_jobs()
    assert (core.job(jid)["state"], core.job(jid)["end_reason"]) == ("finished", end)


@pytest.mark.parametrize("action, how", [("stop", "stopped"), ("cancel", "cancelled")])
def test_stop_and_cancel_end_the_whole_tree(start, tmp_path, coordinator, action, how):
    cmd, pids = tree(tmp_path)
    p = start(*RUN, "-q", "--label", action, "--", *cmd)
    until(pids, "the tree")
    jid = until(lambda: (job_of(coordinator, action) or {}).get("pid") and job_of(coordinator, action)["id"], "its pid")
    q = start(*CLI, action, jid)
    out = q.communicate(timeout=30)
    assert q.returncode == 0, out
    p.communicate(timeout=20)
    assert p.returncode == 143
    until(lambda: not alive(pids()), "the tree to end")
    until(lambda: job_of(coordinator, action)["state"] == "finished", "the job to be over")
    assert job_of(coordinator, action)["end_reason"] == how
    assert not [l for l in coordinator.api("/leases") if l["status"] == "granted"]


def test_a_job_is_followed_after_the_coordinator_was_restarted(tmp_path):
    inst = Instance()
    try:
        inst.start()
        p = subprocess.Popen(RUN + ["-q", "--label", "kept", "--", PY, "-c", SLEEP], env=inst.env(), cwd=ROOT)
        get = lambda path: json.loads(urllib.request.urlopen(inst.url + path, timeout=10).read().decode())
        jid = until(lambda: next((j["id"] for j in get("/jobs") if j["pid"]), None), "the job")
        inst.stop()
        assert p.poll() is None
        inst.start()
        assert subprocess.run(CLI + ["stop", jid], env=inst.env(), cwd=ROOT, timeout=30).returncode == 0
        assert p.wait(timeout=20) == 143
    finally:
        inst.cleanup()


CONSOLE = """
import ctypes, json, os, signal, subprocess, sys, time
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)       # (off in what was started in a process group of its own)
out, event, cmd = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
for s in (signal.SIGINT, signal.SIGBREAK):
    signal.signal(s, lambda *a: None)
p = subprocess.Popen(cmd, stderr=open(out + ".err", "w"))
end = time.time() + 40
while not os.path.exists(out + ".ready") and time.time() < end and p.poll() is None:
    time.sleep(0.1)
time.sleep(0.5)
ctypes.windll.kernel32.GenerateConsoleCtrlEvent(event, 0)
open(out + ".rc", "w").write(str(p.wait(40)))
"""


def in_a_console(tmp_path, coordinator, event, *cmd, **env):
    """Press Ctrl-C (0) or Ctrl-Break (1) in a console of its own as soon as <out>.ready exists. -> exit code, stderr"""
    (tmp_path / "console.py").write_text(CONSOLE)
    out = str(tmp_path / "out")
    subprocess.run([PY, str(tmp_path / "console.py"), out, str(event)] + list(cmd), env=coordinator.env(**env), cwd=ROOT, timeout=90,
                   creationflags=subprocess.CREATE_NEW_CONSOLE)
    with open(out + ".err") as f, open(out + ".rc") as g:
        return int(g.read()), f.read()


@pytest.mark.parametrize("event, name, ci", [(0, "SIGINT", {}), (1, "SIGBREAK", {}), (0, "SIGINT", CI), (1, "SIGBREAK", CI)])
def test_ctrl_c_and_ctrl_break_reach_the_command_once_and_its_exit_code_is_kept(tmp_path, coordinator, event, name, ci):
    got = ("import signal, sys, time; n = []; signal.signal(signal.%s, lambda *a: n.append(1)); open(%r, 'w').close()\n"
           "while not n: time.sleep(0.05)\n"
           "time.sleep(1); sys.exit(40 + len(n))" % (name, str(tmp_path / "out.ready")))
    assert in_a_console(tmp_path, coordinator, event, *RUN + ["-q", "--", PY, "-c", got], **ci) == (41, "")


@pytest.mark.parametrize("runs", [1, 2], ids=["", "nested"])
def test_after_ctrl_c_what_the_command_has_started_can_clean_up(tmp_path, coordinator, runs):
    """npm ends at once, and the program it runs a moment later."""
    program = ("import signal, sys, time; n = []; signal.signal(signal.SIGINT, lambda *a: n.append(1)); open(%r, 'w').close()\n"
               "while not n: time.sleep(0.05)\n"
               "time.sleep(1); open(%r, 'w').close()" % (str(tmp_path / "out.ready"), str(tmp_path / "cleaned")))
    npm = "import os, signal, subprocess, sys, time; signal.signal(signal.SIGINT, lambda *a: os._exit(7)); " \
          "p = subprocess.Popen([sys.executable, '-c', %r])\nwhile p.poll() is None: time.sleep(0.05)" % program
    assert in_a_console(tmp_path, coordinator, 0, *(RUN + ["-q", "--"]) * runs + [PY, "-c", npm]) == (7, "")
    assert (tmp_path / "cleaned").exists()


def test_after_ctrl_c_what_does_not_end_is_ended(monkeypatch):
    monkeypatch.setattr(windows, "CLEAN_UP_S", 0.5, raising=False)
    p = system.start([PY, "-c", "import subprocess, sys; subprocess.Popen([sys.executable, '-c', %r])" % SLEEP])
    p.wait()
    left = windows._pids(p.job)
    windows.pass_on(p, signal.SIGINT)
    t0 = time.monotonic()
    system.ended(p)
    assert left and time.monotonic() - t0 >= 0.5
    until(lambda: not alive(left), "the end of the rest")


@pytest.mark.parametrize("names, seconds", [(["mspdbsrv.exe"], 0.5), (["mspdbsrv.exe", "other.exe"], 5)], ids=["alone", "with another"])
def test_after_ctrl_c_the_servers_of_visual_c_are_not_waited_for(tmp_path, monkeypatch, names, seconds):
    """They stay until the next build comes."""
    programs = [shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "ping.exe"), str(tmp_path / n)) for n in names]
    p = system.start([PY, "-c", "import subprocess\nfor f in %r: subprocess.Popen([f, '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL)" % programs])
    p.wait()
    until(lambda: sorted(psutil.Process(n).name() for n in windows._pids(p.job)) == names, "only these to be left")
    left, now = windows._pids(p.job), [0]
    windows.pass_on(p, signal.SIGINT)
    monkeypatch.setattr(windows, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.append(now.pop() + s)))
    system.ended(p)
    assert now[0] == pytest.approx(seconds, abs=0.06)
    until(lambda: not alive(left), "the end of the rest")


@pytest.mark.parametrize("ci", [{}, CI], ids=["", "ci"])
def test_ctrl_c_while_waiting_gives_up_the_place_in_the_queue(start, tmp_path, coordinator, ci):
    ahead = "ahead" + " in ci" * bool(ci)           # (its own lease: the one of the case before may not be given back yet)
    start(*RUN, "-q", "--cpu", "2", "--label", ahead, "--", PY, "-c", SLEEP)
    until(lambda: (job_of(coordinator, ahead) or {}).get("pid"), "the first command")
    watch = ("import json, subprocess, sys, time, urllib.request\n"
             "p = subprocess.Popen(sys.argv[2:])\n"
             "import signal; signal.signal(signal.SIGINT, lambda *a: None)\n"
             "while not any(l['status'] == 'queued' for l in json.load(urllib.request.urlopen(%r))): time.sleep(0.1)\n"
             "open(sys.argv[1], 'w').close(); sys.exit(p.wait())" % (coordinator.url + "/leases"))
    code, err = in_a_console(tmp_path, coordinator, 0, PY, "-c", watch, str(tmp_path / "out.ready"),
                             *RUN + ["--cpu", "2", "--label", "gave up" + " in ci" * bool(ci), "--", PY, "-c", SLEEP], **ci)
    assert code == 130, err
    assert job_of(coordinator, "gave up" + " in ci" * bool(ci))["state"] == "finished"
    assert not [l for l in coordinator.api("/leases") if l["status"] == "queued"]


# --------------------------------------------------------------------------------------- queue, status, readings
def test_a_second_command_waits_for_the_cores_of_the_first(start, coordinator):
    # Hold both cores until status has actually observed the second command.
    first = start(*RUN, "-q", "--cpu", "2", "--label", "first", "--", PY, "-c", "input()", stdin=subprocess.PIPE)
    until(lambda: (job_of(coordinator, "first") or {}).get("pid"), "the first one")
    second = start(*RUN, "--cpu", "1", "--label", "second", "--", PY, "-c", "print('ran')")
    until(lambda: [l for l in coordinator.api("/leases") if l["status"] == "queued"], "the second one to queue")
    p = start(*CLI, "status")
    text = p.communicate(timeout=30)[0].decode()
    assert p.returncode == 0 and "first" in text and "second" in text and "Jobs: 1 running, 1 waiting" in text, text
    first.communicate(b"go\n", timeout=60)
    out, err = second.communicate(timeout=60)
    assert out.strip() == b"ran" and b"queued" in err and first.poll() == 0


def test_a_nested_run_uses_the_lease_around_it(start):
    p = start(*RUN, "-q", "--cpu", "2", "--", *RUN, "--cpu", "2", "--", PY, "-c", "import sys; sys.exit(7)")
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 7 and b"already inside a loadcap job" in err


@pytest.mark.parametrize("now, last, seconds", [(5000, 2000, 3.0), (1000, 0xFFFFFFFF - 999, 2.0), (7, 7, 0.0)], ids=["", "49 days", "now"])
def test_the_time_since_the_last_input(monkeypatch, now, last, seconds):
    monkeypatch.setattr(windows, "_session", lambda: 1)
    monkeypatch.setattr(windows, "_shown", lambda: True)
    monkeypatch.setattr(windows, "_Ticks", lambda: now)
    monkeypatch.setattr(windows, "_last_input", lambda: last)
    assert windows.idle_seconds() == seconds
    monkeypatch.setattr(windows, "_shown", lambda: False)               # (another user is at the computer)
    assert windows.idle_seconds() is None
    monkeypatch.setattr(windows, "_shown", lambda: True)
    monkeypatch.setattr(windows, "_session", lambda: 0)                 # (a service: nobody types there)
    assert windows.idle_seconds() is None


def test_a_key_pressed_during_the_question_is_not_49_days_ago(monkeypatch):
    clock = iter(range(1000, 2000))
    for name, answer in (("_session", lambda: 1), ("_shown", lambda: True), ("_Ticks", lambda: next(clock)), ("_last_input", lambda: next(clock))):
        monkeypatch.setattr(windows, name, answer)
    assert windows.idle_seconds() == 0.001


def test_nul_is_no_terminal():
    """Vitest reads its input there, finds no terminal and runs once: `loadcap run` must not say that it watches."""
    code = "import sys; from loadcap import system; print(sys.stdin.isatty(), system.typed_in())"
    out = subprocess.run([PY, "-c", code], stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert out.stdout.split() == ["True", "False"], out.stderr


def test_windows_answers_these_questions():
    got = windows.idle_seconds()
    assert (got is None) == (windows._session() == 0 or not windows._shown()) and (got is None or 0 <= got < 2 ** 32 / 1000)


def test_cpu_time_and_memory_of_a_whole_tree_are_read():
    burn = "import time\nd = bytearray(80_000_000); d[::4096] = b'x' * len(d[::4096])\nt = time.process_time()\n" \
           "while time.process_time() - t < 1: pass\ntime.sleep(3)"
    before = system.children_cpu()
    p = system.start([PY, "-c", "import subprocess, sys; subprocess.call([sys.executable, '-c', %r])" % burn])
    try:
        until(lambda: sum(windows.footprint(m) or 0 for m in system.group_members(p.pid)) > 80_000_000, "the memory")
        assert system.getpgid(p.pid) == p.pid and system.getpgid(os.getpid()) == 0
        assert p.wait(timeout=30) == 0
    finally:
        system.ended(p)
    assert 0.9 < system.children_cpu() - before < 10
    assert system.group_members(p.pid) == [] and system.children_cpu() > 0


def test_a_command_that_is_over_before_the_coordinator_hears_of_it_has_not_crashed(tmp_path):
    """It stood there as "needs relaunch" for good, although its `loadcap run` said a moment later that all was well."""
    core = Core(DB(str(tmp_path / "s.db")))
    sid = core.register_session({"name": "s"})["session_id"]
    jid = core.create_job({"session_id": sid, "backend": "mac", "label": "true", "waiter": process_id.myself()})["job_id"]
    p = system.start([PY, "-c", ""])
    p.wait(timeout=30)
    system.ended(p)
    until(lambda: not alive([p.pid]), "its end")
    core.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
    core.check_jobs()
    core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": "done"})
    assert [core.job(jid)[k] for k in ("state", "end_reason", "pid_self")] == ["finished", "done", 0]


def test_a_group_with_many_processes_is_listed_completely():
    many = "import subprocess, sys, time\nps = [subprocess.Popen(['ping', '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL) " \
           "for _ in range(90)]\ntime.sleep(60)"
    p = system.start([PY, "-c", many])
    try:
        until(lambda: len(system.group_members(p.pid)) > 90, "90 processes", 40)
    finally:
        system.killpg(p.pid, signal.SIGTERM)
        assert p.wait(timeout=10) == 143
        system.ended(p)


# ------------------------------------------------------------------------------------- when Windows refuses a job object
HELLO = [PY, "-c", "print('it ran', flush=True); raise SystemExit(7)"]


def test_without_a_job_object_the_command_runs_and_it_says_what_is_missing(monkeypatch, capfd):
    monkeypatch.setattr(windows, "_AssignProcess", lambda *a: 0)
    p = windows.start(HELLO)
    code = p.wait(30)
    windows.ended(p)
    out, err = capfd.readouterr()
    assert code == 7 and "it ran" in out and not windows.in_own_group(p) and p.job is None
    assert "cannot stop, pause or limit it" in err and "it goes on" in err


def test_a_job_name_that_is_taken_is_not_passed_over_in_silence(monkeypatch, capfd):
    taken = "Global\\loadcap-test-%d" % os.getpid()
    other = windows._CreateJob(None, taken)
    monkeypatch.setattr(windows, "_name", lambda pgid: taken)
    try:
        p = windows.start(HELLO)
        assert p.job and not windows.in_own_group(p) and p.wait(30) == 7        # (it still ends with this process)
        windows.ended(p)
    finally:
        windows._CloseHandle(other)
    assert "taken the name" in capfd.readouterr().err


def test_the_name_of_a_job_that_has_just_ended_is_waited_for(monkeypatch, capfd):
    """Seen on GitHub: the process id of a command that had ended came again while somebody still looked at the old job."""
    name = "Global\\loadcap-test-again-%d" % os.getpid()
    old = windows._CreateJob(None, name)
    monkeypatch.setattr(windows, "_name", lambda pgid: name)
    timer = threading.Timer(0.3, windows._CloseHandle, [old])
    timer.start()
    p = windows.start(HELLO)
    timer.join()
    assert p.job_named and p.wait(30) == 7
    windows.ended(p)
    assert "taken the name" not in capfd.readouterr().err


@pytest.mark.parametrize("in_job", [True, False])
def test_a_command_that_cannot_be_continued_is_not_left_behind(monkeypatch, capfd, in_job):
    started = []

    class Refused(psutil.Process):
        def resume(self):
            started.append(self.pid)
            raise psutil.AccessDenied(self.pid)
    monkeypatch.setattr(psutil, "Process", Refused)
    if not in_job:
        monkeypatch.setattr(windows, "_AssignProcess", lambda *a: 0)
    with pytest.raises(OSError, match="did not let it start"):
        windows.start(HELLO)
    assert len(started) == 1
    # Windows keeps the pid of an ended process until the last program that looks at it (a virus scanner) has let go of it
    until(lambda: not alive(started), "the command to be gone")
    assert "it ran" not in capfd.readouterr().out


# ----------------------------------------------------------------------------------------------- pause and resume
BUSY = """import os, sys, time
if len(sys.argv) < 3:
    import subprocess
    subprocess.Popen([sys.executable, __file__, sys.argv[1], "child"])
name = os.path.join(sys.argv[1], "beat%d" % os.getpid())
while True:
    with open(name, "a") as f:
        f.write(".")
    time.sleep(0.02)
"""


def beats(folder):
    return {f.name: f.stat().st_size for f in folder.glob("beat*")}


def moves(folder):
    """Which of the two processes are still writing?"""
    a = beats(folder)
    # Both have moved as soon as both files change. A pause still needs the full observation.
    end = time.monotonic() + 0.6
    while True:
        time.sleep(0.05)
        moved = sorted(n for n, size in beats(folder).items() if size != a.get(n))
        if len(moved) == 2 or time.monotonic() >= end:
            return moved


def busy(start, folder, coordinator, label, env=None):
    (folder / "busy.py").write_text(BUSY)
    p = start(*RUN, "-q", "--label", label, "--", PY, str(folder / "busy.py"), str(folder), **({"env": env} if env else {}))
    until(lambda: len(moves(folder)) == 2, "two busy processes")
    return p, until(lambda: (job_of(coordinator, label) or {}).get("pid") and job_of(coordinator, label), "its pid")


def test_pause_holds_the_whole_tree_and_resume_continues_it(start, tmp_path, coordinator):
    p, j = busy(start, tmp_path, coordinator, "hold")
    for _ in range(3):
        q = start(*CLI, "pause", j["id"])
        assert q.communicate(timeout=30) and q.returncode == 0
        assert job_of(coordinator, "hold")["state"] == "paused" and moves(tmp_path) == []
        q = start(*CLI, "resume", j["id"])
        assert q.communicate(timeout=30) and q.returncode == 0
        assert job_of(coordinator, "hold")["state"] == "running" and len(moves(tmp_path)) == 2
    coordinator.api("/pause-all", "POST", {})
    assert moves(tmp_path) == [] and p.poll() is None
    coordinator.api("/jobs/%s/stop" % j["id"], "POST", {})
    assert p.wait(30) == 143


def is_held(pgid):
    """Is the whole group suspended? Twice in December one of three processes didn't look like it for a moment on GitHub's
    computers, though nothing ran on. Why isn't known: so this looks again for a second, and says what it saw."""
    saw, end = [], time.monotonic() + 1
    while not windows.group_stopped(windows.group_members(pgid)):
        facts = []
        for pid in windows.group_members(pgid) or ():
            try:
                q = psutil.Process(pid)
                facts.append((pid, q.status(), q.num_threads(), pid in windows._held.get(pgid, ()), q.cmdline()[-1][-40:]))
            except (psutil.Error, OSError, IndexError) as e:
                facts.append((pid, repr(e)))
        saw.append(facts)
        if time.monotonic() > end:
            pytest.fail("not suspended: %s, then %s" % (saw[0], saw[-1]))
        time.sleep(0.05)
    if saw:
        warnings.warn("suspended only at look %d; the first showed %s" % (len(saw) + 1, saw[0]))
    return True


def test_what_starts_processes_all_the_time_is_held_completely(start, tmp_path):
    p = subprocess.Popen(CLI[:1] + ["-c", """if True:
        import subprocess, sys
        while True:
            q = [subprocess.Popen([sys.executable, "-S", "-c", "open('%s', 'a').write('.')"]) for _ in range(4)]
            [x.wait() for x in q]""" % (tmp_path / "beat").as_posix()], creationflags=windows._CREATE_SUSPENDED)
    job = windows._CreateJob(None, windows._name(p.pid))
    try:
        assert windows._AssignProcess(job, int(p._handle))
        psutil.Process(p.pid).resume()
        until(lambda: moves(tmp_path), "the first of them")
        for n in range(40):         # (one round in 25 finds a thread that is being created)
            windows.killpg(p.pid, windows.SIGSTOP)
            assert (n % 10 or moves(tmp_path) == []) and is_held(p.pid)
            windows.killpg(p.pid, windows.SIGCONT)
            time.sleep(0.03 + n % 7 * 0.02)
            assert not windows._held
        assert moves(tmp_path)
        windows.killpg(p.pid, windows.SIGCONT)          # (nothing is held: nothing happens)
    finally:
        windows._TerminateJob(job, 1)
        windows._CloseHandle(job)
        p.wait()
    with pytest.raises(ProcessLookupError):
        windows.killpg(p.pid, windows.SIGSTOP)


POOL = """if True:
    import ctypes, sys, time
    k, ptr = ctypes.WinDLL("kernel32"), ctypes.c_void_p
    k.CreateEventW.restype, k.CreateEventW.argtypes = ptr, [ptr, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    k.QueueUserWorkItem.argtypes = [ptr, ptr, ctypes.c_uint32]
    for i in range(2000):       # (each only waits 50 ms and sets its event: no Python in it, so nothing holds the others up)
        event = k.CreateEventW(None, 1, 0, "Local\\\\%s-%d" % (sys.argv[1], i))
        k.QueueUserWorkItem(ctypes.cast(k.Sleep, ptr), 50, 0)
        k.QueueUserWorkItem(ctypes.cast(k.SetEvent, ptr), event, 0)
    time.sleep(120)"""


def test_work_in_the_thread_pool_of_windows_stands_still_too():
    """Windows adds threads to the pool of a suspended process, because its work isn't getting done. They must not do it."""
    k = ctypes.WinDLL("kernel32")
    k.OpenEventW.restype, k.OpenEventW.argtypes = ctypes.c_void_p, [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint32], [ctypes.c_void_p]
    name = "loadcap-test-%d" % os.getpid()
    p = windows.start([getattr(sys, "_base_executable", PY), "-c", POOL, name])
    events = []
    try:
        k.CloseHandle(until(lambda: k.OpenEventW(0x100000, 0, "Local\\%s-1999" % name), "the last of the work to be handed in"))
        events = [k.OpenEventW(0x100000, 0, "Local\\%s-%d" % (name, i)) for i in range(2000)]      # SYNCHRONIZE
        assert all(events)

        def done():
            return sum(k.WaitForSingleObject(e, 0) == 0 for e in events)
        until(lambda: done() > 20, "the first of the work")
        windows.killpg(p.pid, windows.SIGSTOP)
        before = done()
        time.sleep(4)
        after = done()
        until(lambda: windows.group_stopped([p.pid]), "all threads to be suspended")
        windows.killpg(p.pid, windows.SIGCONT)
        until(lambda: done() > after + 100, "it to run on")
        assert after - before < 300, "%d of 2000 were done during the pause" % (after - before)      # (over 750 without the looks)
        assert not windows._paused and not windows.still_held(p.pid)
    finally:
        for e in events:
            k.CloseHandle(e)
        windows._paused.discard(p.pid)
        windows._held.pop(p.pid, None)
        p.kill()
        p.wait()
        windows.ended(p)


@pytest.fixture
def no_later_looks(monkeypatch):
    """For tests that bring about a certain state and look at it: nothing repairs it meanwhile."""
    monkeypatch.setattr(windows, "_look_again", lambda: None)


@pytest.fixture
def group(no_later_looks):
    """A command in a job, without a coordinator. -> its Popen"""
    p = windows.start([getattr(sys, "_base_executable", PY), "-c", SLEEP])
    until(lambda: psutil.Process(p.pid).num_threads(), "its start")
    yield p
    windows._paused.discard(p.pid)
    windows._held.pop(p.pid, None)
    windows._owed.pop(p.pid, None)
    p.kill()
    p.wait()
    windows.ended(p)


def test_a_pause_that_did_not_work_is_not_called_one(group, monkeypatch):
    monkeypatch.setattr(windows, "_SUSPEND_S", 2.0)
    calls = []
    monkeypatch.setattr(windows._nt, "NtSuspendProcess", lambda h: calls.append(h) or 0)        # says yes, does nothing
    with monkeypatch.context() as m:
        m.setattr(windows, "_OpenThread", lambda *a: 0)
        with pytest.raises(OSError, match="does not stop"):
            windows.killpg(group.pid, windows.SIGSTOP)
    assert calls and not windows.still_held(group.pid) and not windows.group_stopped([group.pid])


def test_a_thread_that_only_halts_later_counts_by_its_suspension(group, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(windows, "group_stopped", lambda pids: False)         # (as if it were in a driver)
        windows.killpg(group.pid, windows.SIGSTOP)
    assert windows.group_stopped([group.pid])
    windows.killpg(group.pid, windows.SIGCONT)
    assert not windows.group_stopped([group.pid])


def test_a_resume_that_did_not_work_is_kept_for_the_next_try(group, monkeypatch):
    windows.killpg(group.pid, windows.SIGSTOP)
    with monkeypatch.context() as m:
        m.setattr(windows._nt, "NtResumeProcess", lambda h: -1073741790)
        for _ in range(2):
            with pytest.raises(OSError, match="did not resume"):
                windows.killpg(group.pid, windows.SIGCONT)
            assert windows.still_held(group.pid) and windows.group_stopped([group.pid])
    windows.killpg(group.pid, windows.SIGCONT)
    assert not windows.still_held(group.pid) and not windows.group_stopped([group.pid])


def test_a_thread_with_one_suspension_too_many_is_kept_for_the_next_try(group, monkeypatch):
    def suspensions():
        """How often each thread is suspended, as Windows counts it."""
        out = []
        for t in psutil.Process(group.pid).threads():
            h = windows._OpenThread(windows._THREAD_SUSPEND_RESUME, False, t.id)
            out.append(windows._SuspendThread(h))
            real(h)
            windows._CloseHandle(h)
        return out
    real, tried = windows._ResumeThread, []
    with monkeypatch.context() as m:
        m.setattr(windows, "_ResumeThread", lambda h: tried.append(h) or windows._FAILED)
        with monkeypatch.context() as once:
            once.setattr(windows, "group_stopped", lambda pids: False)      # (so that it looks at the single threads)
            windows.killpg(group.pid, windows.SIGSTOP)
        # each has the one of the process and one too many, however often it looked
        assert tried and set(suspensions()) == {2} and len(windows._owed[group.pid]) == len(suspensions())
        for _ in range(2):
            with pytest.raises(OSError, match="did not resume"):
                windows.killpg(group.pid, windows.SIGCONT)
            assert windows.still_held(group.pid) and windows.group_stopped([group.pid]) and set(suspensions()) == {2}
    windows.killpg(group.pid, windows.SIGCONT)
    assert set(suspensions()) == {0} and not windows.still_held(group.pid) and not windows._owed
    assert not windows.group_stopped([group.pid])


def test_a_command_that_has_ended_owes_nothing(group, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(windows, "_ResumeThread", lambda h: windows._FAILED)
        m.setattr(windows, "group_stopped", lambda pids: False)
        windows.killpg(group.pid, windows.SIGSTOP)
        assert windows._owed[group.pid]
        group.kill()
        group.wait()
        windows.killpg(group.pid, windows.SIGCONT)
    assert not windows.still_held(group.pid) and not windows._owed


def test_what_a_failed_pause_could_not_resume_is_resumed_by_the_coordinator(group, monkeypatch, tmp_path):
    from loadcap.core import Core
    from loadcap.core.procs import proc_started
    from loadcap.db import DB
    core = Core(DB(str(tmp_path / "x.db")))
    core.heat_live = True
    monkeypatch.setattr(windows, "_SUSPEND_S", 0.5)
    try:
        with monkeypatch.context() as m:
            m.setattr(windows, "group_stopped", lambda pids: False)
            m.setattr(windows, "_suspend_late_threads", lambda pid: False)
            m.setattr(windows._nt, "NtResumeProcess", lambda h: -1073741790)
            assert not core._throttle_signal("group", group.pid, proc_started(group.pid), signal.SIGTERM)
            assert not core._freeze_job({"id": "j_1"}, "group", group.pid, proc_started(group.pid))
        assert windows.group_stopped([group.pid]) and ("group", group.pid) in core._stopped_now and not core._frozen
        core._continue_leftovers()
        assert not windows.group_stopped([group.pid]) and not core._stopped_now
    finally:
        core._watchdog_retire(core._wd)


def test_the_watchdog_resumes_also_what_was_only_half_suspended(no_later_looks):
    code = "import threading, time; threading.Thread(target=time.sleep, args=(60,), daemon=True).start(); " \
           "[print(n, flush=True) or time.sleep(0.05) for n in range(2000)]"
    real = getattr(sys, "_base_executable", PY)     # (in a virtual environment PY only starts it, and waits)
    p = subprocess.Popen([real, "-c", code], creationflags=windows._CREATE_SUSPENDED, stdout=subprocess.PIPE)
    job = windows._CreateJob(None, windows._name(p.pid))
    wd = windows.watchdog([], [])
    try:
        assert windows._AssignProcess(job, int(p._handle))
        psutil.Process(p.pid).resume()
        p.stdout.readline()
        wd.stdin.write(b"s group %d\n" % p.pid)
        wd.stdin.flush()
        windows.killpg(p.pid, windows.SIGSTOP)
        h = windows._OpenThread(windows._THREAD_SUSPEND_RESUME, False, psutil.Process(p.pid).threads()[-1].id)
        assert windows._ResumeThread(h) == 1        # as if it had been created a moment too late
        windows._CloseHandle(h)
        assert not windows.group_stopped([p.pid])
        wd.stdin.close()                            # the coordinator is gone
        assert wd.wait(20) == 0
        cpu = lambda: psutil.Process(p.pid).num_ctx_switches().voluntary
        before = cpu()
        until(lambda: cpu() > before + 20, "it to run on")
    finally:
        windows._TerminateJob(job, 1)
        windows._CloseHandle(job)
        windows._held.clear()
        windows._paused.clear()
        p.communicate()


def test_the_watchdog_runs_nothing_from_the_folder_it_is_started_in(tmp_path, monkeypatch):
    (tmp_path / "ctypes.py").write_text("open('ran', 'w').close()")
    monkeypatch.chdir(tmp_path)
    wd = windows.watchdog([], [])
    wd.stdin.close()
    assert wd.wait(20) == 0 and not (tmp_path / "ran").exists()


@pytest.mark.parametrize("how", ["killed", "loadcap shutdown"])
def test_a_paused_command_runs_on_when_the_coordinator_goes_and_is_held_again_when_it_is_back(tmp_path, how):
    with Instance() as inst:
        def api(path, method="GET", body=None):
            req = urllib.request.Request(inst.url + path, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json"}, method=method)
            return json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        inst.api, procs = api, []

        def run(*args, **kw):
            procs.append(subprocess.Popen(list(args), cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw))
            return procs[-1]
        try:
            p, j = busy(run, tmp_path, inst, "orphan", inst.env())
            api("/jobs/%s/pause" % j["id"], "POST", {})
            assert moves(tmp_path) == []
            if how == "killed":
                inst.proc.kill()
            else:           # (it stops only the coordinator on record)
                with open(os.path.join(inst.home, "run", "coordinator.pid"), "w") as f:
                    f.write(str(inst.proc.pid))
                subprocess.run(CLI + ["shutdown"], env=inst.env(), cwd=ROOT, timeout=60, check=True, capture_output=True)
            inst.proc.wait()
            until(lambda: len(moves(tmp_path)) == 2, "both to run on")
            inst.start()
            until(lambda: job_of(inst, "orphan")["state"] == "paused" and moves(tmp_path) == [], "the pause to hold again")
            api("/jobs/%s/resume" % j["id"], "POST", {})
            assert len(moves(tmp_path)) == 2 and p.poll() is None
        finally:
            for q in procs:
                q.kill()
                q.wait()


# ------------------------------------------------------------------------------------------------------ the CPU cap
BURN = """import multiprocessing, time
def burn():
    while True:
        pass
if __name__ == "__main__":
    for _ in range(multiprocessing.cpu_count()):
        multiprocessing.Process(target=burn).start()
"""


def share(pgids, seconds=4.0):
    """What each group used of the whole machine, in percent."""
    a, t0 = [windows.cpu_seconds(g) for g in pgids], time.monotonic()
    time.sleep(seconds)
    b, took = [windows.cpu_seconds(g) for g in pgids], time.monotonic() - t0
    return [100.0 * (y - x) / took / os.cpu_count() for x, y in zip(a, b)]


def full_speed(pgids, seconds=1.0):
    """Jobs that want the whole machine are held back by nothing: Windows has no limit for them, and the processor is never idle. (What
    they get of it says less: on GitHub's computers a service of Windows takes a third of it now and then.)"""
    if any(rate(g) is not None for g in pgids):
        return False
    idle, t0 = psutil.cpu_times().idle, time.monotonic()
    got = sum(share(pgids, seconds))
    return got > 10 and psutil.cpu_times().idle - idle < 0.1 * (time.monotonic() - t0) * os.cpu_count()


def test_the_cpu_cap_holds_the_jobs_back_shares_it_out_and_lets_them_go(start, tmp_path, coordinator):
    (tmp_path / "burn.py").write_text(BURN)
    pids = []
    for label, cmd in (("burn 1", [str(tmp_path / "burn.py")]), ("idle", ["-c", SLEEP]), ("burn 2", [str(tmp_path / "burn.py")])):
        start(*RUN, "-q", "--cpu", "0.5", "--label", label, "--", PY, *cmd)
        pids.append(until(lambda: (job_of(coordinator, label) or {}).get("pid"), "its pid"))
    until(lambda: full_speed(pids), "the load")
    try:
        assert start(*CLI, "cap", "40").wait(30) == 0
        until(lambda: sum(share(pids, 1)) < 45, "the cap")
        time.sleep(3)
        # Never too much, and evenly. But for some seconds after another program's burst the coordinator still leaves room for it,
        # so what the jobs do get may need a second look. (A new computer at GitHub has such bursts in its first minutes.)
        for n in range(5):
            one, idle, two = got = share(pids)
            status = coordinator.api("/state")["cpu_cap"]
            assert one + idle + two < 45 and idle < 2 and abs(one - two) < 8, (got, status)
            others = max(0, status["total_pct"] - sum(got))     # (the cap is for the whole machine: what they use, the jobs don't get)
            if one + idle + two > min(20, 40 - others - 8):
                break
        else:
            raise AssertionError("the jobs get too little of the cap, five times in a row: %r" % ((got, status),))
        assert status["active"] and "holding CPU under 40%" in status["action"], status
    finally:
        assert start(*CLI, "cap", "off").wait(30) == 0
    until(lambda: full_speed(pids), "full speed")
    assert not coordinator.api("/state")["cpu_cap"]["active"]


def rate(pgid):
    """The CPU limit of a group's job object, in percent of the machine, or None."""
    got = windows._CpuRate()
    with windows._Job(pgid, windows._JOB_QUERY) as job:
        assert windows._QueryJob(job, windows._CPU_RATE, ctypes.byref(got), ctypes.sizeof(got), None)
    return got.rate / 100.0 if got.flags else None


@pytest.mark.parametrize("flag, cores, own_group, there", [(1, 1, True, True), (None, None, True, False), (1, 1, False, False)])
def test_a_cpu_limit_is_there_before_the_command_starts(monkeypatch, flag, cores, own_group, there):
    before, resume = [], psutil.Process.resume
    monkeypatch.setattr(psutil.Process, "resume", lambda p: (before.append(rate(p.pid)), resume(p)))
    monkeypatch.setattr(os, "cpu_count", lambda: 1)         # (as with PYTHON_CPU_COUNT=1)
    cpu = run_limits.Cpu(flag, None)
    cpu.why_not = None              # (a coordinator is there. Without one there is no limit, and inside another job that one's)
    for ram in (None, 1):
        p = run_memory.Limit(ram, None, [PY], cpu).popen([PY, "-c", "pass"], own_group=own_group)
        p.wait()
        system.ended(p)
        assert getattr(p, "held_cpu", None) == (cores if there else None)
    assert before == ([pytest.approx(100.0 / psutil.cpu_count(), abs=0.01)] if there else [None]) * 2


def test_the_cpu_cap_is_lifted_when_the_coordinator_is_killed(tmp_path):
    (tmp_path / "burn.py").write_text(BURN)
    with Instance() as inst:
        def put(**settings):
            req = urllib.request.Request(inst.url + "/settings", json.dumps(settings).encode(),
                                         {"Content-Type": "application/json"}, method="PUT")
            urllib.request.urlopen(req, timeout=10).read()
        put(ram_headroom_gb=0, cpu_cap_pct=30)
        p = subprocess.Popen(RUN + ["-q", "--label", "burn", "--", PY, str(tmp_path / "burn.py")], env=inst.env(), cwd=ROOT)
        try:
            jobs = lambda: json.loads(urllib.request.urlopen(inst.url + "/jobs", timeout=10).read().decode())
            pid = until(lambda: next((j["pid"] for j in jobs() if j["pid"]), None), "its pid")
            until(lambda: 3 < share([pid], 2)[0] < 35, "the cap")
            inst.proc.kill()
            inst.proc.wait()
            until(lambda: full_speed([pid]), "full speed")
        finally:
            p.kill()
            p.wait()


# ------------------------------------------------------------------------------------- the coordinator, refusals
# ------------------------------------------------------------------------------------------- --max-ram
# hold(MB): asks for 10 MB at a time, and stops at 900 whatever happens
HOLD = "import os, subprocess, sys, time\ndef hold(mb): return [bytearray(10 << 20) for _ in range(min(mb, 900) // 10)]\n"


def limited(start, code, gb="0.3", *more, **kw):
    t0 = time.time()
    p = start(*RUN, "-q", "--max-ram", gb, *more, "--", PY, "-c", HOLD + code, **kw)
    out, err = p.communicate(timeout=60)
    print("%.1f s" % (time.time() - t0), err.decode())
    return p.returncode, out, err.decode()


OVER = "asked for more than the 0.3 GB it may use (--max-ram), so it was ended with all its processes (exit code 122)"


def test_a_runaway_is_ended_with_everything_it_started_and_the_job_says_why(start, tmp_path, coordinator):
    code = "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n" \
           "open(%r, 'w').write('%%d %%d' %% (os.getpid(), p.pid))\nhold(900)\ntime.sleep(120)" % str(tmp_path / "pids")
    rc, _, err = limited(start, code, "0.3", "--label", "runaway")
    assert rc == 122 and OVER in err and "most of it: python" in err, err
    pids = [int(p) for p in (tmp_path / "pids").read_text().split()]
    until(lambda: not alive(pids), "the end of its processes")
    job = job_of(coordinator, "runaway")
    assert (job["state"], job["reason"]) == ("finished", "ended at its memory limit of 0.3 GB (--max-ram)")


@pytest.mark.parametrize("then", ["sys.exit(0)", "time.sleep(120)"])
def test_a_program_that_puts_up_with_the_refusal_is_ended_too(start, then):
    rc, _, err = limited(start, "try: hold(900)\nexcept MemoryError: %s" % then)
    assert rc == 122 and OVER in err, err


def test_the_message_at_the_limit_has_a_line_of_its_own(start):
    rc, _, err = limited(start, "sys.stderr.write('half a line'); sys.stderr.flush(); hold(900)")
    assert rc == 122 and "loadcap run: memory limit: " in [line[:27] for line in err.splitlines()], err


def test_several_processes_count_together(start):
    code = "ps = [subprocess.Popen([sys.executable, '-c', %r]) for _ in range(3)]\n[p.wait() for p in ps]" % (HOLD + "x = hold(150); time.sleep(120)")
    rc, _, err = limited(start, code)
    assert rc == 122 and OVER in err, err


def test_within_its_limit_a_command_runs_as_without_one(start):
    assert limited(start, "x = hold(100); print('ok'); sys.exit(7)") == (7, b"ok\r\n", "")


def test_an_inner_run_has_its_own_limit_inside_the_outer_one(start):
    inner = [PY, "-m", "loadcap", "run", "-q", "--max-ram", "%s", "--", PY, "-c", HOLD + "x = hold(400)"]
    code = "sys.exit(subprocess.call(%r))"
    rc, _, err = limited(start, code % [a.replace("%s", "0.2") for a in inner], "0.8")
    assert rc == 122 and "the 0.2 GB it may use" in err and "0.8" not in err, err
    rc, _, err = limited(start, code % [a.replace("%s", "0.8") for a in inner], "0.3")
    assert rc == 122 and OVER in err, err


def test_the_limit_the_cpu_cap_and_a_pause_go_together(start, tmp_path, coordinator):
    """One job object carries them all."""
    go = tmp_path / "go"
    code = "open(%r, 'w').close()\nwhile not os.path.exists(%r): pass\nhold(900)\ntime.sleep(120)" % (str(tmp_path / "up"), str(go))
    p = start(*RUN, "-q", "--max-ram", "0.3", "--label", "all three", "--", PY, "-c", HOLD + code)
    until(lambda: (tmp_path / "up").exists(), "the command")
    pid = until(lambda: (job_of(coordinator, "all three") or {}).get("pid"), "its pid")
    jid = job_of(coordinator, "all three")["id"]
    windows.limit_cpu(pid, 50)
    coordinator.api("/jobs/%s/pause" % jid, "POST", {})
    until(lambda: windows.group_stopped([pid]), "the pause")
    go.write_text("")
    time.sleep(1)
    assert p.poll() is None
    coordinator.api("/jobs/%s/resume" % jid, "POST", {})
    err = p.communicate(timeout=60)[1].decode()
    assert p.returncode == 122 and OVER in err, err


def test_the_limit_in_config_json_holds_without_the_coordinator(start, tmp_path, coordinator):
    (tmp_path / "config.json").write_text('{"job_max_ram_gb": 0.3}')
    env = coordinator.env(LOADCAP_URL="http://127.0.0.1:9")
    env["LOADCAP_HOME"] = str(tmp_path)
    p = start(*CLI, "run", "--", PY, "-c", HOLD + "hold(900)", env=env)
    err = p.communicate(timeout=60)[1].decode()
    assert p.returncode == 122 and "running the command directly" in err and "(job_max_ram_gb in " in err, err


def test_without_a_job_object_a_limit_is_refused_and_the_default_left_out(monkeypatch, tmp_path, capfd):
    def no(*_a):
        raise OSError(5, "Access is denied")
    monkeypatch.setattr(windows, "_new_job", no)
    ran = tmp_path / "ran"
    cmd = [PY, "-c", "import sys; open(%r, 'w').close(); sys.exit(7)" % str(ran)]
    asked, default = run_memory.Limit(8, None, cmd), run_memory.Limit(None, None, cmd)
    assert run_cmd._call(cmd, asked) == 69 and not ran.exists()
    assert "--max-ram cannot be held here, so the command was not run: Windows did not allow a job object" in capfd.readouterr().err
    default.gb = 8.0            # (config.json)
    assert run_cmd._call(cmd, default) == 7 and ran.exists() and default.report() == {}
    assert "the memory limit is NOT held now: Windows has not taken the limit (Windows did not allow a job object" in capfd.readouterr().err


def test_run_starts_the_coordinator_and_shutdown_stops_it(tmp_path):
    inst = Instance(home=str(tmp_path / "home with space"))
    env = inst.env()
    try:
        # (with pipes: a coordinator that kept them open would hang whoever reads the output of `loadcap run`)
        p = subprocess.run(RUN + ["-q", "--", PY, "-c", "print('hi')"], env=env, cwd=ROOT, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=90)
        assert (p.returncode, p.stdout.strip(), p.stderr) == (0, b"hi", b"")
        assert urllib.request.urlopen(inst.url + "/health", timeout=5).read() == b"ok"
    finally:
        out = subprocess.run(CLI + ["shutdown"], env=env, cwd=ROOT, stdout=subprocess.PIPE, timeout=60).stdout
    assert b"stopped loadcap" in out
    with pytest.raises((urllib.error.URLError, OSError)):
        urllib.request.urlopen(inst.url + "/health", timeout=3)


@pytest.mark.parametrize("cap, words", [(0, "1 running job is no longer held to its CPU limit"),
                                        (95, "2 running jobs are no longer held to their CPU limit")])
def test_shutdown_says_that_running_jobs_lose_their_cpu_limit(tmp_path, cap, words):
    with Instance() as inst:
        def ask(path, body=None):
            req = urllib.request.Request(inst.url + path, body and json.dumps(body).encode(), {"Content-Type": "application/json"},
                                         method="PUT" if body else "GET")
            return json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        ask("/settings", {"cpu_cap_pct": cap, "ram_headroom_gb": 0})
        procs = [subprocess.Popen(RUN + ["-q", "--cpu", "1", *more, "--", PY, "-c", SLEEP], env=inst.env(), cwd=ROOT)
                 for more in (["--max-cpu", "1"], [])]
        try:
            until(lambda: sum(1 for j in ask("/jobs") if j["pid"]) == 2, "both commands")
            os.makedirs(os.path.join(inst.home, "run"), exist_ok=True)
            with open(os.path.join(inst.home, "run", "coordinator.pid"), "w") as f:
                f.write(str(inst.proc.pid))
            out = subprocess.run(CLI + ["shutdown"], env=inst.env(), cwd=ROOT, stdout=subprocess.PIPE, timeout=60).stdout.decode()
            assert "stopped loadcap" in out and words in out, out
        finally:
            for p in procs:
                p.kill()
                p.wait()


@pytest.fixture
def starter(tmp_path):
    """The python.exe of a virtual environment, which only starts the real one. It finds the packages of this Python."""
    subprocess.run([PY, "-m", "venv", "--without-pip", str(tmp_path / "venv")], check=True, timeout=60)
    (tmp_path / "venv" / "Lib" / "site-packages" / "here.pth").write_text(os.path.dirname(os.path.dirname(psutil.__file__)))
    return str(tmp_path / "venv" / "Scripts" / "python.exe")


def test_after_shutdown_the_port_is_free_also_in_a_virtual_environment(tmp_path, starter):
    import socket
    inst = Instance(home=str(tmp_path / "home"), python=starter)
    env = inst.env()
    try:
        for _ in range(3):
            subprocess.run([starter, "-m", "loadcap", "start"], env=env, cwd=ROOT, timeout=60, check=True)
            subprocess.run([starter, "-m", "loadcap", "shutdown"], env=env, cwd=ROOT, timeout=60, check=True)
            with socket.socket() as s:
                s.bind(("127.0.0.1", inst.port))
    finally:
        subprocess.run([starter, "-m", "loadcap", "shutdown"], env=env, cwd=ROOT, timeout=60)


def test_install_starts_the_coordinator_at_login_and_uninstall_undoes_it(tmp_path, home, monkeypatch):
    import winreg
    from loadcap import install, service

    def entry():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, windows.LOGIN_KEY) as key:
                return winreg.QueryValueEx(key, windows.LOGIN_NAME)[0]
        except FileNotFoundError:
            return None
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setattr(service, "home", lambda: str(home / "my data"))
    assert entry() is None
    inst = Instance(home=str(tmp_path / "instance"))
    try:
        assert install.install(load=False)
        line = entry()
        assert "pythonw.exe" in line and "login.pyw" in line
        # what Windows does at login (for an instance of its own)
        assert subprocess.run(line, env=inst.env(), cwd=str(tmp_path), timeout=90).returncode == 0
        assert urllib.request.urlopen(inst.url + "/health", timeout=5).read() == b"ok"
    finally:
        out = subprocess.run(CLI + ["shutdown"], env=inst.env(), cwd=ROOT, stdout=subprocess.PIPE, timeout=60).stdout
        monkeypatch.setattr(service, "stop", lambda *a, **k: True)      # (nothing of ours runs on the default port)
        install.uninstall(purge=True)
    assert b"stopped loadcap" in out and entry() is None and not (home / "my data").exists()


@pytest.mark.parametrize("line, ours", [
    ('C:\\Python312\\pythonw.exe "{s}"', True), ('"C:\\Program Files\\Python\\python3.12.exe" "{s}"', True), ('C:\\PYTHON\\PythonW.exe "{S}"', True),
    ('C:\\Python312\\pythonw.exe "{s}.custom"', False), ('C:\\Windows\\notepad.exe "{s}"', False), ('pythonw.exe "{s}"', False),
    ('C:\\Python312\\pythonw.exe -m idlelib "{s}"', False), ('C:\\Python312\\pythonw.exe "{s}" --mine', False), ('C:\\my tools\\pythonw.exe "{s}"', False),
    ('C:\\Python312\\pythonw.exe "D:\\copy of {s}"', False), ('"{s}"', False), ("", False), ('C:\\a\\my-python.exe "{s}"', False),
])
def test_only_the_whole_command_that_install_writes_is_ours(line, ours):
    script = windows._login_script("C:\\Users\\a b\\loadcap")
    assert windows._login_is_ours(line.replace("{s}", script).replace("{S}", script.upper()), "C:\\Users\\a b\\loadcap") == ours


def test_a_startup_entry_of_that_name_that_is_not_ours_is_left_alone(home, monkeypatch):
    import winreg
    from loadcap import install, service
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setattr(service, "home", lambda: str(home / "My Data"))
    monkeypatch.setattr(service, "stop", lambda *a, **k: True)
    said, script = [], home / "My Data" / "bin" / "login.pyw"

    def put(line):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, windows.LOGIN_KEY) as key:
            winreg.SetValueEx(key, windows.LOGIN_NAME, 0, winreg.REG_SZ, line)
    assert windows._login_line() is None
    try:
        script.parent.mkdir(parents=True)
        for theirs in ('"C:\\Tools\\other.exe" --loadcap', 'C:\\Python\\pythonw.exe "%s.custom"' % script, 'notepad.exe "%s"' % script):
            put(theirs)
            script.write_text("theirs")
            said.clear()
            assert install.install(say=said.append, load=False)
            assert windows._login_line() == theirs and any("not loadcap's" in s and "skipped" in s for s in said), said
            said.clear()
            install.uninstall(say=said.append)
            assert windows._login_line() == theirs and any("kept the startup entry" in s for s in said), said
            assert script.read_text() == "theirs"
        put('C:\\old\\pythonw.exe "%s"' % str(home / "my data" / "bin" / "login.pyw"))      # ours, from an older Python
        install.install(say=said.append, load=False)
        assert "old" not in windows._login_line()
        said.clear()
        install.uninstall(say=said.append)
        assert windows._login_line() is None and "removed the start at login" in said and not script.exists()
    finally:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, windows.LOGIN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, windows.LOGIN_NAME)
        except FileNotFoundError:
            pass


@pytest.mark.parametrize("args, words", [
    (["fan", "quiet"], b"fan readings"),
])
def test_what_does_not_work_says_so(start, args, words):
    p = start(*CLI + args)
    err = p.communicate(timeout=30)[1]
    assert p.returncode != 0 and words in err, err


# --------------------------------------------------------------------------------------------------- kept awake
def kept_awake():
    """Why the system may not sleep by itself, as Windows itself lists it: of loadcap's reasons, one for each process."""
    p = subprocess.run(["powercfg", "/requests"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    if p.returncode:
        pytest.skip("powercfg /requests needs an administrator")
    system_part = re.search(rb"^SYSTEM:(.*?)^\S+:\s*$", p.stdout, re.M | re.S).group(1)
    return sorted(line.strip().decode() for line in system_part.splitlines() if line.strip().startswith(b"loadcap "))


def only(*reasons):
    until(lambda: kept_awake() == list(reasons), "%s in powercfg /requests" % (reasons or "nothing",))


@pytest.fixture
def awake(start, coordinator):
    only()

    def f(*args):
        p = start(*CLI + ["awake"] + list(args))
        out, err = p.communicate(timeout=30)        # (also: what goes on in the background leaves our pipes alone)
        assert p.returncode == 0, err
        return out.decode()
    f.state = os.path.join(coordinator.home, "run", "awake.json")
    yield f
    f("--off")
    only()


def test_awake_for_a_time_until_it_is_let_go(awake):
    said = awake("-m", "60")
    assert "kept awake for 60 min" in said and "lid" in said and "battery" in said
    assert kept_awake() == ["loadcap awake"]
    assert "60 min left" in awake("--status")
    assert "already kept awake for longer" in awake("-m", "5") and kept_awake() == ["loadcap awake"]
    awake("-m", "90")
    only("loadcap awake")               # (the longer one has taken the place of the first)
    assert "90 min left" in awake("--status")
    awake("--off")
    only()
    assert "off" in awake("--status")


def test_awake_ends_by_itself_and_when_its_process_is_killed(awake):
    awake("-m", "0.1")
    assert kept_awake() == ["loadcap awake"]
    only()
    awake("-m", "60")
    with open(awake.state) as f:
        psutil.Process(json.load(f)["pid"]).kill()
    only()
    assert "off" in awake("--status")


def test_awake_off_leaves_a_stranger_with_the_old_number_alone(awake):
    awake("-m", "60")
    with open(awake.state) as f:
        state = json.load(f)
    psutil.Process(state["pid"]).kill()
    other = subprocess.Popen([PY, "-c", SLEEP])
    try:
        with open(awake.state, "w") as f:
            json.dump(dict(state, pid=other.pid), f)
        awake("--off")
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@pytest.mark.parametrize("killed", [False, True])
def test_awake_while_a_command_runs(awake, start, tmp_path, killed):
    go = tmp_path / "go"
    (tmp_path / "wait.py").write_text("import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)\n")
    (tmp_path / "build it.cmd").write_text('@"%s" "%s" %%1\n@exit /b 7\n' % (PY, tmp_path / "wait.py"))
    p = start(*CLI + ["awake", "--", str(tmp_path / "build it"), str(go)])
    only("loadcap awake")
    if killed:
        p.kill()
        only()
    go.write_text("")
    if not killed:
        out, err = p.communicate(timeout=30)
        assert (p.returncode, out, err) == (7, b"", b"")
        only()


@pytest.mark.parametrize("end", ["by itself", "stop", "killed"])
def test_a_job_keeps_the_computer_awake(awake, coordinator, start, tmp_path, end):
    go = tmp_path / "go"
    p = start(*RUN + ["--label", "awake " + end, "--", PY, "-c",
                      "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)", str(go)])
    only("loadcap run")
    if end == "by itself":
        go.write_text("")
    elif end == "stop":
        jid = next(j["id"] for j in coordinator.api("/state")["jobs"] if j["label"] == "awake stop")
        coordinator.api("/jobs/%s/stop" % jid, "POST", {})
    else:
        p.kill()
    p.communicate(timeout=60)
    only()


def test_a_job_keeps_it_awake_without_the_coordinator_too(awake, start, tmp_path):
    """It is the job that needs the computer. So a coordinator that ends lets nothing go, and the end of the job does."""
    go = tmp_path / "go"
    with Instance() as inst:
        p = start(*RUN + ["--", PY, "-c", "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)", str(go)], env=inst.env())
        only("loadcap run")
        off = subprocess.run(CLI + ["shutdown"], env=inst.env(), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        assert off.returncode == 0, off.stdout
        assert kept_awake() == ["loadcap run"] and p.poll() is None
        go.write_text("")
        p.communicate(timeout=120)
        only()


@pytest.mark.parametrize("python", ["this one", "of a virtual environment"])
def test_awake_inside_a_job_says_that_it_may_end_with_it(awake, start, request, python):
    """Nothing leaves the job object of a `loadcap run`, and some agents and CI runners have one like it."""
    cli = CLI if python == "this one" else [request.getfixturevalue("starter"), "-m", "loadcap"]
    p = start(*RUN + ["-q", "--"] + cli + ["awake", "-m", "60"])
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0 and b"kept awake for 60 min" in out
    only()
    assert "off" in awake("--status")
    assert b"may end earlier" in err


def test_a_command_is_not_ended_when_an_upgrade_has_taken_awake_py_away(start):
    """A command may wait for hours, and `uv tool upgrade` replaces the files meanwhile."""
    p = start(PY, "-c", "import sys\nfrom loadcap import cli, run_cmd\n"
                        "class Gone:\n"
                        "    def find_spec(self, name, *_):\n"
                        "        if name == 'loadcap.awake': raise ModuleNotFoundError(name)\n"
                        "sys.meta_path.insert(0, Gone())\n"
                        "cli.main(sys.argv[1:])",
              "run", "-q", "--ram", "0.1", "--", PY, "-c", "import time; time.sleep(1); print('built')")
    out, err = p.communicate(timeout=60)
    assert (p.returncode, out.strip()) == (0, b"built"), err


def test_awake_that_windows_refuses_says_so(tmp_path, monkeypatch, capsys):
    def refused(_why):
        raise OSError("no such service")
    monkeypatch.setattr(awake_py, "hold", refused)
    monkeypatch.setattr(cli, "_awake_state", lambda: str(tmp_path / "awake.json"))
    for argv, code in ((["awake", "--", PY, "-c", "raise SystemExit(3)"], 3), (["awake", "-m", "5"], 1)):
        if code == 1:
            monkeypatch.setattr(cli, "_inhibitor", lambda seconds: [PY, "-c", "raise SystemExit('no such service')"])
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == code
        out, err = capsys.readouterr()
        assert out == "" and "not kept awake: no such service" in err
    assert not (tmp_path / "awake.json").exists()


@pytest.mark.parametrize("shell, words", [({}, "$env:CI = '...' in PowerShell, set CI=... in cmd"), ({"MSYSTEM": "MINGW64"}, "put CI= in front of `loadcap run`")])
def test_a_variable_in_front_gets_the_words_of_the_shell(shell, words):
    env = dict({k: v for k, v in os.environ.items() if k != "MSYSTEM"}, **shell)
    out = subprocess.run([PY, "-c", "from loadcap import run_cmd; run_cmd._not_started(['CI=1', 'npm'], FileNotFoundError())"],
                         env=env, cwd=ROOT, stderr=subprocess.PIPE, timeout=60).stderr.decode()
    assert words in out


def test_a_command_of_powershell_gets_a_line_with_powershell():
    env = {k: v for k, v in os.environ.items() if k != "MSYSTEM"}           # (Git Bash has another line)
    out = subprocess.run([PY, "-c", "from loadcap import run_cmd; run_cmd._not_started(['Get-Date'], FileNotFoundError())"],
                         env=env, cwd=ROOT, stderr=subprocess.PIPE, timeout=60).stderr.decode()
    assert "command not found: Get-Date" in out and 'powershell -NoProfile -Command "..."' in out


@pytest.mark.parametrize("first, shell", [
    ("#!/bin/sh", "sh"), ("#! /usr/bin/env -S A=1 python3 -u", "python"), ("#!", None), ("echo", None), ("", None)])
def test_a_script_without_an_ending_gets_the_shell_of_its_first_line(tmp_path, capsys, first, shell):
    (tmp_path / "build").write_text(first + "\necho hi\n")
    name = str(tmp_path / "build")
    with pytest.raises(OSError) as e:
        subprocess.Popen([name])
    assert run_cmd._not_started([name], e.value) == 126
    err = capsys.readouterr().err
    assert "loadcap run -- %s %s)" % (shell, name) in err if shell else "needs its shell" not in err


@pytest.mark.parametrize("console, env, encoding", [
    (850, {}, "cp850"), (65001, {}, "utf-8"), (850, {"MSYSTEM": "MINGW64"}, "utf-8"), (None, {}, "utf-8"), (850, {"PYTHONIOENCODING": "cp1252"}, "cp1252")])
def test_a_pipe_gets_the_characters_that_its_reader_expects(console, env, encoding):
    """Python's own choice for a pipe, cp1252 mostly, made a path with an umlaut useless in every shell. None: no console."""
    env = dict({k: v for k, v in os.environ.items() if k not in ("MSYSTEM", "PYTHONIOENCODING", "PYTHONUTF8")}, **env)
    code = "import ctypes, sys; from loadcap import windows; page = %r; k = ctypes.windll.kernel32; " \
           "k.SetConsoleOutputCP(page) if page else k.FreeConsole(); windows.prepare_output(); print('pr\\xf6j \\u65e5'); print('pr\\xf6j', file=sys.stderr)" % console
    p = subprocess.run([PY, "-c", code], env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    assert p.stdout.rstrip() == "pr\xf6j \u65e5".encode(encoding, "backslashreplace") and p.stderr.rstrip() == "pr\xf6j".encode(encoding), p


def test_doctor_reads_the_words_of_its_test_jobs(coordinator, monkeypatch):
    """They come through a pipe too, whatever the console is set to."""
    from loadcap import check
    for k, v in dict(coordinator.env(), PYTHONPATH=ROOT, MSYSTEM="MINGW64").items():
        monkeypatch.setenv(k, v)
    p, _ = check._run(1, "x", "pr\xf6j-\xc1-\u65e5")
    assert "command not found: pr\xf6j-\xc1-\u65e5 " in "".join(check._lines(p, time.monotonic() + 60))


def test_a_users_text_file_keeps_its_characters_and_line_ends(tmp_path):
    from loadcap import agents
    f = tmp_path / "CLAUDE.md"
    mine = "# Übersicht ✅\r\n\r\nLine two\r\n".encode("utf-8")
    f.write_bytes(mine)
    agents.install_block(str(f), say=lambda *_: None)
    got = f.read_bytes()
    assert got.startswith(mine) and b"loadcap run" in got and b"\n" not in got.replace(b"\r\n", b"")


def test_a_client_that_is_gone_at_once_does_not_close_the_port():
    """cpython #93821: after one of them the coordinator ran on and heard nobody."""
    async def echo(r, w):
        w.write(await r.read(2))
        w.close()

    async def trial():
        loop = asyncio.get_running_loop()
        windows.keep_accepting(loop)
        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        await asyncio.sleep(0.1)
        for _ in range(20):             # (all from here: the loop gets to none of them before it is gone)
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
                s.connect(address)
            await asyncio.sleep(0)
        r, w = await asyncio.wait_for(asyncio.open_connection(*address), 20)
        w.write(b"hi")
        assert await asyncio.wait_for(r.read(), 20) == b"hi"
        w.close()
        server.close()
    asyncio.run(trial())
