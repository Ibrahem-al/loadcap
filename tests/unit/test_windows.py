"""loadcap on Windows: real commands, real Job Objects, an isolated coordinator. (conftest.py lists which of the other
tests do not apply to Windows, and why.)"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

if os.name != "nt":
    pytest.skip("Windows only", allow_module_level=True)

import psutil  # noqa: E402

from loadcap import system, windows  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from instance import Instance  # noqa: E402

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
        procs.append(subprocess.Popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw))
        return procs[-1]
    yield f
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.communicate()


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


def test_a_program_in_the_current_folder_needs_a_path(start, tmp_path, coordinator):
    """As in PowerShell. A project could bring its own cargo.exe."""
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"), str(tmp_path / "onlyhere.exe"))
    env = dict(coordinator.env(), PYTHONPATH=ROOT)
    env.pop("NoDefaultCurrentDirectoryInExePath", None)
    p = start(*RUN, "-q", "--", "onlyhere", cwd=str(tmp_path), env=env)
    assert b"command not found: onlyhere" in p.communicate(timeout=60)[1] and p.returncode == 127
    p = start(*RUN, "-q", "--", ".\\onlyhere", cwd=str(tmp_path), env=env)
    assert p.communicate(timeout=60)[0].strip() and p.returncode == 0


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
    until(lambda: not alive(pids()), "the tree to end", 5)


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


def test_a_killed_loadcap_run_takes_its_command_with_it(start, tmp_path, coordinator):
    cmd, pids = tree(tmp_path)
    p = start(*RUN, "-q", "--label", "killed", "--", *cmd)
    until(pids, "the tree")
    until(lambda: job_of(coordinator, "killed")["pid"], "its pid")
    kids = psutil.Process(p.pid).children(recursive=True)       # (python.exe of a venv starts the real one)
    p.kill()
    until(lambda: not alive(pids() + [k.pid for k in kids]), "the tree to end", 10)
    until(lambda: job_of(coordinator, "killed")["end_reason"] == "unknown", "the coordinator to notice")
    assert not [l for l in coordinator.api("/leases") if l["status"] == "granted"]


@pytest.mark.parametrize("action, state", [("stop", "paused"), ("cancel", "finished")])
def test_stop_and_cancel_end_the_whole_tree(start, tmp_path, coordinator, action, state):
    cmd, pids = tree(tmp_path)
    p = start(*RUN, "-q", "--label", action, "--", *cmd)
    until(pids, "the tree")
    jid = until(lambda: (job_of(coordinator, action) or {}).get("pid") and job_of(coordinator, action)["id"], "its pid")
    q = start(*CLI, action, jid)
    out = q.communicate(timeout=30)
    assert q.returncode == 0, out
    p.communicate(timeout=20)
    assert p.returncode == 143
    until(lambda: not alive(pids()), "the tree to end", 5)
    until(lambda: job_of(coordinator, action)["state"] in (state, "finished"), "the job to be over")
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


def in_a_console(tmp_path, coordinator, event, *cmd):
    """Press Ctrl-C (0) or Ctrl-Break (1) in a console of its own as soon as <out>.ready exists. -> exit code, stderr"""
    (tmp_path / "console.py").write_text(CONSOLE)
    out = str(tmp_path / "out")
    subprocess.run([PY, str(tmp_path / "console.py"), out, str(event)] + list(cmd), env=coordinator.env(), cwd=ROOT, timeout=90,
                   creationflags=subprocess.CREATE_NEW_CONSOLE)
    with open(out + ".err") as f, open(out + ".rc") as g:
        return int(g.read()), f.read()


@pytest.mark.parametrize("event, name", [(0, "SIGINT"), (1, "SIGBREAK")])
def test_ctrl_c_and_ctrl_break_reach_the_command_once_and_its_exit_code_is_kept(tmp_path, coordinator, event, name):
    got = ("import signal, sys, time; n = []; signal.signal(signal.%s, lambda *a: n.append(1)); open(%r, 'w').close()\n"
           "while not n: time.sleep(0.05)\n"
           "time.sleep(1); sys.exit(40 + len(n))" % (name, str(tmp_path / "out.ready")))
    assert in_a_console(tmp_path, coordinator, event, *RUN + ["-q", "--", PY, "-c", got]) == (41, "")


def test_ctrl_c_while_waiting_gives_up_the_place_in_the_queue(start, tmp_path, coordinator):
    start(*RUN, "-q", "--cpu", "2", "--", PY, "-c", SLEEP)
    until(lambda: [l for l in coordinator.api("/leases") if l["status"] == "granted"], "the first lease")
    watch = ("import json, subprocess, sys, time, urllib.request\n"
             "p = subprocess.Popen(sys.argv[2:])\n"
             "import signal; signal.signal(signal.SIGINT, lambda *a: None)\n"
             "while not any(l['status'] == 'queued' for l in json.load(urllib.request.urlopen(%r))): time.sleep(0.1)\n"
             "open(sys.argv[1], 'w').close(); sys.exit(p.wait())" % (coordinator.url + "/leases"))
    code, err = in_a_console(tmp_path, coordinator, 0, PY, "-c", watch, str(tmp_path / "out.ready"),
                             *RUN + ["--cpu", "2", "--label", "gave up", "--", PY, "-c", SLEEP])
    assert code == 130, err
    assert job_of(coordinator, "gave up")["state"] == "finished"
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
    assert p.returncode == 0 and "first" in text and "second" in text and "Queued leases: 1" in text, text
    first.communicate(b"go\n", timeout=60)
    out, err = second.communicate(timeout=60)
    assert out.strip() == b"ran" and b"queued" in err and first.poll() == 0


def test_a_nested_run_uses_the_lease_around_it(start):
    p = start(*RUN, "-q", "--cpu", "2", "--", *RUN, "--cpu", "2", "--", PY, "-c", "import sys; sys.exit(7)")
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 7 and b"already inside a loadcap job" in err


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
    until(lambda: not alive(started), "the command to be gone", 10)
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
            assert (n % 10 or moves(tmp_path) == []) and windows.group_stopped(windows.group_members(p.pid))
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


@pytest.fixture
def group():
    """A command in a job, without a coordinator. -> its Popen"""
    p = windows.start([getattr(sys, "_base_executable", PY), "-c", SLEEP])
    until(lambda: psutil.Process(p.pid).num_threads(), "its start")
    yield p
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


def test_the_watchdog_resumes_also_what_was_only_half_suspended():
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


def test_the_cpu_cap_holds_the_jobs_back_shares_it_out_and_lets_them_go(start, tmp_path, coordinator):
    (tmp_path / "burn.py").write_text(BURN)
    pids = []
    for label, cmd in (("burn 1", [str(tmp_path / "burn.py")]), ("idle", ["-c", SLEEP]), ("burn 2", [str(tmp_path / "burn.py")])):
        start(*RUN, "-q", "--cpu", "0.5", "--label", label, "--", PY, *cmd)
        pids.append(until(lambda: (job_of(coordinator, label) or {}).get("pid"), "its pid"))
    until(lambda: sum(share(pids, 1)) > 70, "the load")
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
    until(lambda: sum(share(pids, 1)) > 70, "full speed")
    assert not coordinator.api("/state")["cpu_cap"]["active"]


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
            until(lambda: share([pid], 1)[0] > 70, "full speed")
        finally:
            p.kill()
            p.wait()


# ------------------------------------------------------------------------------------- the coordinator, refusals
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
    assert b"stopped pid" in out
    with pytest.raises((urllib.error.URLError, OSError)):
        urllib.request.urlopen(inst.url + "/health", timeout=3)


def test_after_shutdown_the_port_is_free_also_in_a_virtual_environment(tmp_path, monkeypatch):
    import socket
    subprocess.run([PY, "-m", "venv", "--without-pip", str(tmp_path / "venv")], check=True, timeout=60)
    packages = os.path.dirname(os.path.dirname(psutil.__file__))
    monkeypatch.setenv("PYTHONPATH", packages)
    starter = str(tmp_path / "venv" / "Scripts" / "python.exe")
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
    assert b"stopped pid" in out and entry() is None and not (home / "my data").exists()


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
    (["awake"], b"not supported on Windows"),
    (["awake", "--", "cmd", "/c", "exit"], b"not supported on Windows"),
])
def test_what_does_not_work_says_so(start, args, words):
    p = start(*CLI + args)
    err = p.communicate(timeout=30)[1]
    assert p.returncode != 0 and words in err, err


def test_a_users_text_file_keeps_its_characters_and_line_ends(tmp_path):
    from loadcap import agents
    f = tmp_path / "CLAUDE.md"
    mine = "# Übersicht ✅\r\n\r\nLine two\r\n".encode("utf-8")
    f.write_bytes(mine)
    agents.install_block(str(f), say=lambda *_: None)
    got = f.read_bytes()
    assert got.startswith(mine) and b"loadcap run" in got and b"\n" not in got.replace(b"\r\n", b"")
