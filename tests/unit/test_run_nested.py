"""`loadcap run` inside `loadcap run`, and one that is killed while it waits: real processes on an isolated coordinator."""
# ruff: noqa: F811 (fixtures that are imported)
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from loadcap import cli, client, process_id, run_endings, run_limits, run_memory, run_nested, run_retry, sandbox_server, service, system, top
from loadcap.core import ApiError, Core, job_limits, nested
from loadcap.core.config import OLD_RUNNING
from loadcap.db import DB
from quick_queue import FrequentChecks
from real_runs import ask, own_words, ROOT, RUN, until
from test_run_retry import http_error, run, runs, world  # noqa: F401 (fixtures)


@pytest.fixture(scope="module")
def coordinator():
    with FrequentChecks() as inst:
        inst.api = lambda path, method="GET", body=None: ask(inst, method, path, body)
        # two cores in all, and no headroom: a busy CI runner grants the tiny leases of these tests
        inst.api("/settings", "PUT", {"max_cpu_cores": 2, "ram_headroom_gb": 0, "throttle_agent_children": False})
        yield inst


@pytest.fixture
def start(coordinator):
    """start(cmd, env...) -> a `loadcap run` of its own session; all of them are ended afterwards."""
    procs = []

    def f(*args, run=RUN, **env):
        procs.append(subprocess.Popen(run + list(args), env=dict(coordinator.env(), **env), stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, universal_newlines=True, start_new_session=True))
        return procs[-1]
    yield f
    for p in procs:
        if p.poll() is None:
            if os.name != "nt":
                p.send_signal(signal.SIGCONT)
            p.terminate()
        try:
            p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()


def leases(coordinator, status):
    return [l for l in coordinator.api("/leases") if l["status"] == status]


SMALL = ("--ram", "0.1")


def holds(coordinator, start, cores):
    """-> (a run that keeps `cores` cores until the test is over, its lease)."""
    p = start("--cpu", cores, *SMALL + ("--", "sleep", "300"))
    return p, until(lambda: leases(coordinator, "granted"), "the first lease")[0]


@pytest.mark.parametrize("without, cpu, less", [([], "8", " (less than the 8 cores asked for)"),
                                                (["env", "-u", "LOADCAP_JOB_ID", "-u", "LOADCAP_SESSION_ID"], "2", "")])
def test_a_nested_run_uses_the_lease_around_it(start, without, cpu, less):
    """Also without the variables: tox starts its commands with few. Queued, it would wait for ever, as the job around it holds all cores."""
    inner = shlex.join(without + RUN + ["--cpu", cpu, "--ram", "0.1", "--", "sh", "-c", "echo inner; exit 7"])
    out, err = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", inner + "; exit $?")).communicate(timeout=45)
    assert (out, own_words(err)) == ("inner\n", "loadcap run: already inside a loadcap job, running in its 2 cores and 0.1 GB%s\n" % less)


def test_a_nested_run_keeps_the_exit_code(start):
    inner = shlex.join(RUN + ["-q", "--", "sh", "-c", "exit 7"])
    p = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", shlex.join(RUN + ["-q", "--", "sh", "-c", inner])))
    out, err = p.communicate(timeout=45)
    assert (out, own_words(err), p.returncode) == ("", "", 7)       # (three deep)


def test_the_variable_alone_does_not_switch_queueing_off_and_a_killed_wait_ends(coordinator, start):
    """On the same queue: a process with a job's variables that is not in the job queues; it keeps its place while it is
    stopped (Ctrl-Z) and loses it when it is killed, although its session lives on."""
    outer, held = holds(coordinator, start, "2")
    until(lambda: coordinator.api("/jobs/" + held["job_id"])["pid"], "its process")
    env = {"LOADCAP_JOB_ID": held["job_id"], "LOADCAP_SESSION_ID": held["session_id"]}      # as in an old tmux server
    p = start("--cpu", "1", *SMALL + ("--", "true"), **env)
    mine = until(lambda: leases(coordinator, "queued"), "the second lease")[0]
    q = start("--cpu", "1", *SMALL + ("--", "true"), **env)
    other = until(lambda: [l for l in leases(coordinator, "queued") if l["id"] != mine["id"]], "the third lease")[0]
    p.send_signal(signal.SIGSTOP)
    q.send_signal(signal.SIGSTOP)
    q.send_signal(signal.SIGKILL)
    # the coordinator has looked at both twice when the killed one is gone
    until(lambda: other["id"] not in [l["id"] for l in leases(coordinator, "queued")], "the killed one to lose its place")
    assert [l["id"] for l in leases(coordinator, "queued")] == [mine["id"]]
    assert coordinator.api("/jobs/" + other["job_id"])["state"] == "finished" and p.poll() is None
    assert outer.poll() is None and [l["id"] for l in leases(coordinator, "granted")] == [held["id"]]


@pytest.mark.parametrize("limit", [(), ("--max-cpu", "1"), ("--max-ram", "1")])
def test_the_command_of_a_nested_run_gets_a_signal_once(start, limit):
    """The second one, a moment later, broke off what a test run cleans up at Ctrl-C. (A limit that the outer one holds needs nobody
    beside the command: max_cpu and max_ram in .loadcap.json count for both.)"""
    count = "import signal, time\ngot = []\nsignal.signal(signal.SIGTERM, lambda *_: got.append(1))\nprint('ready', flush=True)\n" \
            "for _ in range(600):\n    time.sleep(0.05)\n    if got: break\ntime.sleep(0.5)\nprint(len(got), flush=True)"
    p = start(*SMALL + limit + ("-q", "--", "sh", "-c", "trap : TERM; " + shlex.join(
        RUN + ["-q", *limit, "--", sys.executable, "-c", count]) + "; true"))
    assert p.stdout.readline() == "ready\n"
    p.terminate()
    assert p.communicate(timeout=45)[0] == "1\n"


def test_a_nested_run_starts_a_script_without_a_first_line(start, tmp_path):
    (tmp_path / "check").write_text('echo "$1"; exit 3\n')
    (tmp_path / "check").chmod(0o755)
    p = start(*SMALL + ("-q", "--", *RUN, "-q", "--", str(tmp_path / "check"), "a b"))
    assert p.communicate(timeout=45)[0] == "a b\n" and p.returncode == 3


@pytest.mark.parametrize("name, env", [("QUIT", {}), ("QUIT", {"LOADCAP_URL": "http://127.0.0.1:1"}), ("WINCH", {})])
def test_what_the_terminal_sends_reaches_the_command(start, name, env):
    """Ctrl-\\ (also when it runs without a coordinator), and another window size. The terminal tells only its foreground, and the
    command has a group of its own: it would go on out of sight, and vitest or htop keep the old size."""
    p = start(*SMALL + ("-q", "--", "sh", "-c", "trap 'echo got it; exit 9' %s; echo ready; for i in $(seq 100); do sleep 0.1; done" % name), **env)
    assert p.stdout.readline() == "ready\n"
    p.send_signal(getattr(signal, "SIG" + name))
    assert p.communicate(timeout=30)[0] == "got it\n" and p.returncode == 9


def test_ctrl_backslash_leaves_the_queue(coordinator, start):
    holds(coordinator, start, "2")
    p = start("--cpu", "2", *SMALL + ("--label", "gives up", "--", "true"))
    until(lambda: leases(coordinator, "queued"), "the second one in the queue")
    p.send_signal(signal.SIGQUIT)
    assert p.wait(30) == 131
    job, = [j for j in coordinator.api("/state")["jobs"] if j["label"] == "gives up"]
    assert (job["state"], job["end_reason"]) == ("finished", "cancelled")


@pytest.mark.parametrize("how", [(), ("--max-ram", "1")])
def test_ctrl_c_leaves_a_command_alone_that_the_shell_protects_from_it(start, how):
    """A script's `loadcap run ... &`, or its `trap '' INT`: the command goes on, as without loadcap."""
    line = shlex.join(RUN + ["-q", *SMALL, *how, "--", "sh", "-c", "kill -INT $$; echo ready; read x; echo went on"])
    p = start("-c", "trap '' INT; exec " + line, run=["sh"])
    assert p.communicate("\n", timeout=45)[0] == "ready\nwent on\n" and p.returncode == 0


@pytest.mark.parametrize("how", [(), ("--max-ram", "1")])
def test_ctrl_c_in_a_script_reaches_a_command_that_listens_for_it_itself(start, how):
    """npm does, also where the shell protects it: it ends, as without loadcap. The terminal does not reach it there."""
    count = "import signal, time\ngot = []\nsignal.signal(signal.SIGINT, lambda *_: got.append(1))\nprint('ready', flush=True)\n" \
            "for _ in range(600):\n    time.sleep(0.05)\n    if got: break\nprint(len(got), flush=True)"
    p = start("-c", "trap '' INT; exec " + shlex.join(RUN + ["-q", *SMALL, *how, "--", sys.executable, "-c", count]), run=["sh"])
    assert p.stdout.readline() == "ready\n"
    for _ in range(15):         # (again: a busy computer may let the command go first, and `loadcap run` listens a moment later)
        p.send_signal(signal.SIGINT)
        try:
            p.wait(2)
            break
        except subprocess.TimeoutExpired:
            pass
    assert p.communicate(timeout=45)[0] == "1\n" and p.returncode == 0


@pytest.mark.parametrize("how, env", [((), {}), (("--max-ram", "4"), {}), ((), {"LOADCAP_URL": "http://127.0.0.1:1"})])
def test_open_files_and_the_language_are_as_without_loadcap(coordinator, how, env):
    """`diff <(a) <(b)`, `3>log`, the places of `make -j`: these were closed. And Python sets LC_CTYPE where there is no language."""
    r, w = os.pipe()
    env = dict({k: v for k, v in coordinator.env().items() if k != "LANG" and not k.startswith("LC_")}, **env)
    said = ""
    try:
        for more in ({}, {"LC_CTYPE": "C.UTF-8"}):
            p = subprocess.run(RUN + ["-q", "--cpu", "0.1", *SMALL, *how, "--", "sh", "-c", 'echo "$0 ${LC_CTYPE-none}" > /dev/fd/%d' % w, "hello"],
                               env=dict(env, **more), pass_fds=(w,), stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            assert p.returncode == 0, p.stderr
            said += os.read(r, 100).decode()
    finally:
        os.close(r)
        os.close(w)
    assert said == "hello none\nhello C.UTF-8\n"


@pytest.mark.parametrize("waits", [False, True])
def test_ctrl_c_ends_the_script_around_it(coordinator, start, tmp_path, waits):
    """bash and sh go on with the next line when a command exits with 130; they stop when it was ended by the signal."""
    if waits:
        holds(coordinator, start, "2")
    up = tmp_path / "up"
    script = shlex.join(RUN + ["--cpu", "2", "--ram", "0.1", "-q", "--", "sh", "-c", "touch %s; exec sleep 60" % up]) + "\necho DEPLOYED\n"
    p = subprocess.Popen(["bash", "-c", script], env=coordinator.env(), stdout=subprocess.PIPE, start_new_session=True,
                         preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    try:
        until(lambda: leases(coordinator, "queued") if waits else up.exists(), "the script's command")
        time.sleep(0.2)         # (up to `exec sleep`, or into the wait)
        os.killpg(p.pid, signal.SIGINT)         # (as the terminal does)
        assert p.communicate(timeout=30)[0] == b"" and p.returncode == -signal.SIGINT
        until(lambda: not leases(coordinator, "queued") and (waits or not leases(coordinator, "granted")), "the lease is given back")
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()


def test_ctrl_c_ends_what_a_script_left_waiting_in_the_background(coordinator, start, tmp_path):
    """`loadcap run ... &` twice in a script, whose shell lets both ignore Ctrl-C: the one that ran ended, the other one started then."""
    ran, one = tmp_path / "ran", RUN + ["--cpu", "2", "--ram", "0.1", "-q", "--label"]
    holds(coordinator, start, "2")
    p = subprocess.Popen(["bash", "-c", "%s & wait" % shlex.join(one + ["left waiting", "--", "touch", str(ran)])], env=coordinator.env(),
                         stderr=subprocess.PIPE, start_new_session=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    try:
        until(lambda: leases(coordinator, "queued"), "the script's command")
        os.killpg(p.pid, signal.SIGINT)         # (as the terminal does)
        until(lambda: not leases(coordinator, "queued"), "the end of the wait")
        p.communicate(timeout=30)
        job, = [j for j in coordinator.api("/state")["jobs"] if j["label"] == "left waiting"]
        assert (job["state"], job["end_reason"]) == ("finished", "cancelled") and not ran.exists()
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:         # (nobody is left)
            pass


def test_what_a_job_left_behind_opens_its_own_session(start):
    """A terminal that a job started has the variables of a job and of a session that are over."""
    show = "import json, os; print(json.dumps({k: v for k, v in os.environ.items() if k in ('LOADCAP_JOB_ID', 'LOADCAP_SESSION_ID', 'LOADCAP_RUN')}))"
    cmd = ("--cpu", "1") + SMALL + ("-q", "--", sys.executable, "-c", show)
    first = start(*cmd)
    old = json.loads(first.communicate(timeout=45)[0])
    pid, _, session = old["LOADCAP_RUN"].partition(":")
    assert session == old["LOADCAP_SESSION_ID"]
    assert int(pid) == first.pid or os.name == "nt"         # (there python.exe of a venv starts the real one)
    p = start(*cmd, **old)
    out, err = p.communicate(timeout=45)
    assert (p.returncode, err) == (0, "")
    new = json.loads(out)
    assert all(new[k] != old[k] for k in old)
    # a session that somebody chose is not replaced behind their back, also not in such a terminal
    for env in ({}, old):
        p = start("--session", old["LOADCAP_SESSION_ID"], *cmd, **env)
        err = p.communicate(timeout=45)[1]
        assert "has ended; the command was NOT started\n" in err and "without --session" in err and p.returncode == 1
    p = start(*cmd, LOADCAP_SESSION_ID="s_0")
    err = p.communicate(timeout=45)[1]
    assert "unknown session s_0; the command was NOT started\n" in err and "without LOADCAP_SESSION_ID" in err and p.returncode == 1


@pytest.mark.parametrize("run, session, stays", [("12:s_job", "s_job", None), ("12:s_job", "s_mine", "s_mine"), ("12:", "s_mine", "s_mine"),
                                                 (None, "s_mine", "s_mine"), ("12:", None, None)])
def test_only_the_jobs_own_session_is_forgotten(monkeypatch, run, session, stays):
    for k, v in (("LOADCAP_RUN", run), ("LOADCAP_SESSION_ID", session), ("LOADCAP_JOB_ID", "j_1")):
        monkeypatch.setenv(k, v) if v is not None else monkeypatch.delenv(k, raising=False)
    run_nested.forget_job()
    assert [os.environ.get(k) for k in ("LOADCAP_RUN", "LOADCAP_JOB_ID", "LOADCAP_SESSION_ID")] == [None, None, stays]


def test_a_run_left_in_the_background_keeps_the_place(coordinator, start, tmp_path):
    """`nohup loadcap run ... &`, and the outer command ends first. A third one inside the inner one still finds that lease (queued,
    it would wait for the place that its own parent holds)."""
    up, go, third = tmp_path / "up", tmp_path / "go", tmp_path / "third"
    deeper = shlex.join(RUN + ["--cpu", "2", "--ram", "0.1", "-q", "--", "touch", str(third)])
    inner = shlex.join(RUN + ["--cpu", "2", "--", "sh", "-c", "touch %s; while [ ! -e %s ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done; %s; sleep 300" % (up, go, deeper)])
    outer = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", "nohup %s >/dev/null 2>&1 & while [ ! -e %s ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done" % (inner, up)))
    assert outer.wait(45) == 0
    held = leases(coordinator, "granted")
    assert len(held) == 1 and len(held[0]["nested"]) == 1
    pid = held[0]["nested"][0][0]
    try:
        st = coordinator.api("/state")
        assert next(j for j in st["jobs"] if j["id"] == held[0]["job_id"])["state"] == "finished"
        line = run_nested.status_lines(st)[0]
        assert line.startswith("Still asked for: 2 cores and 0.1 GB. 'sh -c nohup") and line.endswith("(pid %d)" % pid)
        rows = top.view(st, cli._active_jobs(st), None, 0)["running"]
        assert [(r["name"], r["asked"]) for r in rows] == [("(left in the background by %s)" % held[0]["job_id"], (2.0, 0.1))]
        second = start("--cpu", "1", *SMALL + ("--", "true"))
        mine = until(lambda: leases(coordinator, "queued"), "the second one to queue")[0]
        go.write_text("")
        until(third.exists, "the command inside the inner one")
        assert [l["id"] for l in leases(coordinator, "queued")] == [mine["id"]] and second.poll() is None
        assert [l["id"] for l in leases(coordinator, "granted")] == [held[0]["id"]]
    finally:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    assert second.wait(45) == 0


def test_only_a_process_inside_the_job_can_keep_its_lease(coordinator, start):
    outer, held = holds(coordinator, start, "1")
    until(lambda: coordinator.api("/jobs/" + held["job_id"])["pid"], "its process")
    for waiter, code in ((process_id.myself(), 400), ({"pid": outer.pid, "birth": 1.0}, 400), (None, 400)):
        with pytest.raises(urllib.error.HTTPError) as e:
            coordinator.api("/leases/%s/nested" % held["id"], "POST", {"waiter": waiter})
        assert e.value.code == code
    assert not leases(coordinator, "granted")[0]["nested"]


@pytest.mark.parametrize("state, exited", [("finished", 1), ("running", 0)])
def test_a_sandboxed_run_inside_one_that_was_left_finds_the_lease_too(tmp_path, state, exited):
    """The sandbox queue finds the job around a client itself. One that queued would wait for its own parent."""
    core, parent = Core(DB(str(tmp_path / "l.db"))), process_id.myself(os.getppid())
    core.db.insert("jobs", {"id": "j_1", "backend": "mac", "label": "x", "state": state, "exited": exited})
    core.db.insert("leases", {"id": "l_1", "job_id": "j_1", "backend": "mac", "status": "granted", "cpu_cores": 2, "ram_gb": 1, "created_at": 1})
    server = sandbox_server.Server(core, str(tmp_path / "box"))
    assert server._outer(os.getpid()) is None
    core.db.update("leases", "id", "l_1", {"nested": [[parent["pid"], parent["birth"]]]})
    assert server._outer(os.getpid())["cpu_cores"] == 2


def test_a_relaunch_waits_for_the_run_that_was_left_in_the_background(tmp_path, monkeypatch):
    """That one still works in the cores and the slot of the job. Both at once would be two in one place."""
    core, inner = Core(DB(str(tmp_path / "l.db"))), [77, 1.0]
    core.mac = dict(core.mac, cores=16, ram_total_gb=64.0, ram_available_gb=40.0)
    ended, launched = [], []
    monkeypatch.setattr("loadcap.core.jobs.ALLOW_RELAUNCH", True)
    monkeypatch.setattr(process_id, "is_gone", lambda pid, born: [pid, born] == inner and bool(ended))
    monkeypatch.setattr(core, "launch_mac_job", lambda j: launched.append(core.db.one(
        "SELECT id FROM leases WHERE job_id=? AND status='granted'", (j["id"],))["id"]) or (True, ""))
    sid = core.register_session({"name": "s"})["session_id"]
    jid = core.create_job({"session_id": sid, "label": "x", "resume_cmd": "true", "cwd": str(tmp_path)})["job_id"]
    lid = core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 16, "ram_gb": 1, "slots": ["sim"]})["lease_id"]
    core.db.update("leases", "id", lid, {"nested": [inner]})
    old = subprocess.Popen(["sleep", "60"])
    core.progress(jid, {"pid": old.pid})
    core.report_state(jid, {"state": "paused", "exited": True})
    core.request_resume(jid)
    core.schedule()
    core.check_jobs()
    assert core.job(jid)["reason"].endswith(OLD_RUNNING)
    old.kill()
    old.wait()
    until(lambda: (core.schedule(), not core.job(jid)["reason"].endswith(OLD_RUNNING))[1], "Windows to let go of it")
    j = core.job(jid)
    assert not launched and j["state"] == "resuming" and "left in the background" in j["reason"]
    ended.append(True)
    core.check_jobs()
    core.schedule()
    assert len(launched) == 1


@pytest.mark.parametrize("code, stays", [(200, True), (409, False), (404, None), (405, None), (400, None)])
def test_a_lease_that_was_given_back_just_then(code, stays):
    """409: it queues. An older coordinator, or one that doesn't see it in the job: it runs, but without a slot of the job."""
    def api(*_a, **_k):
        if code == 200:
            return {"ok": True}
        raise urllib.error.HTTPError("u", code, "", {}, None)
    assert run_nested.stay(run_retry.Patient(api), {"id": "l_1"}) is stays


@pytest.fixture
def posix_groups(monkeypatch):
    """The sandbox queue isn't there on Windows, but what a run around it means is the same."""
    monkeypatch.setattr(sandbox_server, "os", system.os)          # (as loadcap.core has it)


@pytest.fixture
def inside(world, monkeypatch):
    """This process runs inside a job that holds the slot `sim`. -> its (job id, lease id)"""
    world.free()
    parent = process_id.myself(os.getppid())
    sid = world.core.register_session({"name": "outer"})["session_id"]
    jid = world.core.create_job({"session_id": sid, "label": "outer", "waiter": parent, "claims": True})["job_id"]
    lid = world.core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 1, "ram_gb": 1, "slots": ["sim"]})["lease_id"]
    assert world.core.claim(jid)["claimed"]
    real = world.api

    def api(method, path, body=None, **kw):
        got = real(method, path, body, **kw)
        try:
            return nested.join(world.core, path.split("/")[2], body) if path.endswith("/nested") else got
        except ApiError as e:
            raise http_error(e.status)
    monkeypatch.setattr(cli, "api", api)
    return jid, lid


def ends(world, jid):
    world.core.report_state(jid, {"state": "finished", "exited": True})


def test_the_place_is_kept_also_when_the_coordinator_was_away_for_a_moment(world, run, inside):
    away = urllib.error.URLError("away")
    world.fail = lambda method, path: away if path.endswith("/nested") and world.t < 20 else None
    assert run("--slot", "sim", "-q")[:2] == (5, 1) and world.t >= 20
    ends(world, inside[0])
    held = world.core.db.one("SELECT * FROM leases WHERE id=?", (inside[1],))
    assert held["status"] == "granted" and [n[0] for n in held["nested"]] == [os.getpid()]


def test_a_run_in_a_command_whose_own_run_was_killed_finds_its_place(world, inside, posix_groups, tmp_path):
    """The coordinator hasn't looked at the word that was left for it yet. Queued behind that command, this one would wait for ever."""
    jid, lid = inside
    world.core.db.update("jobs", "id", jid, {"waiter_birth": 1.0})          # (not the process that this one runs in)
    server = sandbox_server.Server(world.core, str(tmp_path / "box"))
    assert run_nested.outer_lease(run_retry.Patient(world.api)) is server._outer(os.getpid()) is None
    os.makedirs(service.home(), exist_ok=True)
    assert run_endings.begun(jid, os.getppid())
    assert run_nested.outer_lease(run_retry.Patient(world.api))["id"] == lid and server._outer(os.getpid())["slots"] == ["sim"]
    assert nested.join(world.core, lid, {"waiter": process_id.myself()}) == {"ok": True}


@pytest.mark.parametrize("trouble", [urllib.error.URLError("away"), http_error(500), http_error(400)])
def test_without_a_word_that_the_place_is_kept_no_slot_is_used(world, run, inside, trouble):
    """The outer command may end first, and the next job then gets the slot."""
    world.fail = lambda method, path: trouble if path.endswith("/nested") else None
    rc, ran, err = run("--slot", "sim")
    assert (rc, ran) == (69, 0) and "--slot sim can't be confirmed" in err and "NOT started" in err
    assert run()[:2] == (5, 1)                          # (what needs no slot runs, as without a coordinator)


def test_joined_twice_is_joined_once(world, inside):
    """The first answer got lost, and the outer command has ended meanwhile."""
    me = {"waiter": process_id.myself()}
    nested.join(world.core, inside[1], me)
    ends(world, inside[0])
    assert nested.join(world.core, inside[1], me)
    assert len(world.core.db.one("SELECT nested FROM leases WHERE id=?", (inside[1],))["nested"]) == 1


def test_a_limit_that_is_about_to_be_held_says_so():
    said = "at most 2 cores; the CPU limit is NOT held now: loadcap sets it in a few seconds"
    assert run_limits.words_of({"max_cpu": 2, "max_cpu_problem": job_limits.NOT_YET}) == said


@pytest.mark.parametrize("job, limit", [({}, 2.0), ({"max_cpu_problem": job_limits.NOT_YET}, 2.0), ({"max_cpu_problem": job_limits.TERMINAL}, None),
                                        ({"max_ram_problem": "x"}, 2.0), ({"waiter_birth": 2.0}, 2.0), ({"state": "finished", "exited": 1}, None)])
def test_the_limits_around_it_count_only_while_somebody_holds_them(tmp_path, monkeypatch, posix_groups, job, limit):
    """Nothing holds a job that is over, also not for a run that it left in the background."""
    lease = {"id": "l_1", "job_id": "j_1", "status": "granted", "backend": "mac", "nested": [[os.getppid(), 1.0]]}
    row = {"id": "j_1", "state": "running", "backend": "mac", "exited": 0, "max_cpu": 2.0, "max_ram": 3.0, "waiter_pid": 77, "waiter_birth": 1.0}
    ram = 3.0 if set(job) <= {"max_cpu_problem"} else None
    monkeypatch.setattr(process_id, "birth", lambda pid: 1.0)
    outer = run_nested.outer_lease(lambda method, path, **kw: [lease] if path == "/leases" else dict(row, **job))
    assert outer["id"] == "l_1" and (outer.get("max_cpu"), outer.get("max_ram")) == (limit, ram)
    # (in an agent's sandbox the coordinator looks)
    core = Core(DB(str(tmp_path / "l.db")))
    core.db.insert("jobs", dict(row, label="x", **{k: v for k, v in job.items() if not k.endswith("_problem")}))
    core.db.insert("leases", dict(lease, cpu_cores=2, ram_gb=1, created_at=1))
    monkeypatch.setattr(core, "limit_problem", lambda j: job.get("max_cpu_problem"))
    monkeypatch.setattr(core, "ram_problem", lambda j: job.get("max_ram_problem"))
    outer = sandbox_server.Server(core, str(tmp_path / "box"))._outer(os.getpid())
    assert (outer["max_cpu"], outer["max_ram"]) == (limit, ram)


@pytest.mark.parametrize("own, around, background, left", [(4, 4, False, None), (4, 2, False, None), (2, 4, False, 2), (4, None, False, 4),
                                                           (4, 4, True, 4)])
def test_a_memory_limit_that_the_job_around_it_holds(own, around, background, left):
    """In the background it can go on longer than that job, whose limit then ends."""
    usual = signal.signal(signal.SIGINT, signal.SIG_IGN if background else signal.default_int_handler)
    try:
        limit = run_memory.Limit(own, None, ["make"])
        limit.nested(None, around)
        assert limit.gb == left
    finally:
        signal.signal(signal.SIGINT, usual)


@pytest.mark.parametrize("job", [None, {"state": "finished"}, {"exited": True}, {"pid": 1}, {"backend": "colab"}])
def test_not_nested(monkeypatch, job):
    """The job is unknown, over, or not around this process: the command queues."""
    me = {"state": "running", "backend": "mac", "pid": os.getppid(), "exited": False}
    monkeypatch.setenv("LOADCAP_JOB_ID", "j_1")
    lease = {"job_id": "j_1", "status": "granted", "backend": "mac"}

    def ask(method, path, **kw):
        return [lease] if path == "/leases" else job and dict(me, **job)
    assert run_nested.outer_lease(ask) is None
    job = {}
    ask_ok = lambda m, path, **kw: [lease] if path == "/leases" else me      # noqa: E731
    assert run_nested.outer_lease(ask_ok) == lease
    monkeypatch.delenv("LOADCAP_JOB_ID")
    assert run_nested.outer_lease(ask_ok) == lease
    lease["status"] = "queued"
    assert run_nested.outer_lease(ask_ok) is None


# ------------------------------------------------------- in a container that shares the host's network (docker run --network host)
@pytest.fixture
def container(tmp_path):
    """`loadcap run` as it is in there: in its world every process has another birth than the coordinator sees, and the numbers
    are another count (a pid namespace of its own)."""
    f = tmp_path / "inside.py"
    f.write_text("import sys\nsys.path.insert(0, %r)\nfrom loadcap import cli, process_id\nreal = process_id.birth\n"
                 "process_id.birth = lambda pid: (real(pid) or 0) + 1e6\nprocess_id.where = lambda: 'in there'\nsys.exit(cli.main(sys.argv[1:]))\n" % ROOT)
    return [sys.executable, str(f), "run"]


def test_a_nested_run_in_a_container_uses_the_lease_around_it(coordinator, container, start):
    """It waited for ever: the coordinator has no pid of the job around it. Also three deep, and without the variables (tox)."""
    deepest = shlex.join(["env", "-u", "LOADCAP_JOB_ID", "-u", "LOADCAP_SESSION_ID", "-u", "LOADCAP_RUN"] + container +
                         ["-q", "--cpu", "2", "--", "sh", "-c", "echo deepest; exit 7"])
    inner = shlex.join(container + ["--cpu", "2", "--", "sh", "-c", deepest])
    p = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", inner + "; exit $?"), run=container)
    out, err = p.communicate(timeout=45)
    assert (out, p.returncode) == ("deepest\n", 7)
    assert own_words(err) == "loadcap run: already inside a loadcap job, running in its 2 cores and 0.1 GB\n"
    until(lambda: not leases(coordinator, "granted"), "the lease is given back")


def test_what_a_job_in_a_container_left_behind_queues(coordinator, container, start, tmp_path):
    """A tmux server that such a job started keeps its variables, and is not in it."""
    go = tmp_path / "go"
    outer = start("--cpu", "2", *SMALL + ("-q", "--", "sh", "-c", "while [ ! -e '%s' ] && kill -0 $PPID && kill -0 %d; do sleep 0.1; done" % (go, os.getpid())),
                  run=container)
    held = until(lambda: leases(coordinator, "granted"), "the first lease")[0]
    job = until(lambda: next((j for j in [coordinator.api("/jobs/" + held["job_id"])] if j["reported"]), None), "its command")
    assert job["pid"] is None and [e[0] for e in job["elsewhere"]] == [outer.pid]
    p = start("--cpu", "2", *SMALL + ("-q", "--", "echo", "after it"), LOADCAP_JOB_ID=held["job_id"],
              LOADCAP_RUN="%d:%s" % (outer.pid, held["session_id"]), LOADCAP_SESSION_ID=held["session_id"], run=container)
    until(lambda: leases(coordinator, "queued"), "the second one to queue")
    assert outer.poll() is None and p.poll() is None
    go.write_text("")
    assert p.communicate(timeout=45)[0] == "after it\n"


def test_the_run_around_it_is_the_first_process_of_its_container(monkeypatch):
    """`docker run ... loadcap run -- ./build.sh`: everything in there descends from pid 1, which ancestors() leaves out."""
    births = {1: 500.0, 30: 510.0}
    monkeypatch.setattr(process_id, "birth", births.get)
    job = {"elsewhere": [[1, 500.0]]}
    assert run_nested.inside(job, [30], None)
    births[1] = 900.0           # (another container)
    assert not run_nested.inside(job, [30], None)
    assert run_nested.inside({"elsewhere": [[1, 500.0], [30, 510.0]]}, [30], None)
    assert not run_nested.inside({"elsewhere": [[30, 510.0]]}, [31], None) and not run_nested.inside({"elsewhere": [[30, 509.0]]}, [30], None)


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "l.db")))
    c.db.kv_set("settings", {})
    return c


def silent(core, jid, minutes):
    """Nothing has been heard of the job for so long."""
    t = time.time() - minutes * 60
    core.started_at = core.last_wake_at = t
    core.db.update("jobs", "id", jid, {"last_progress_at": t, "running_since": t, "created_at": t})


def leased(core, sid, jid):
    return core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 0, "ram_gb": 0})["lease_id"]


def status(core, lid):
    return core.db.one("SELECT status FROM leases WHERE id=?", (lid,))["status"]


def test_the_lease_of_a_run_in_a_container_that_was_killed_is_freed(core):
    """Only its silence says so, also when somebody else keeps the session."""
    sid = core.register_session({"name": "agent"})["session_id"]
    jobs = []
    for _ in range(2):
        r = core.create_job({"session_id": sid, "label": "x", "resume_cmd": "make", "claims": True, "waiter": {"pid": os.getpid(), "birth": 5.0}})
        assert r["elsewhere"] is True
        jobs.append((r["job_id"], leased(core, sid, r["job_id"])))
        assert core.claim(r["job_id"])["claimed"]
        core.progress(r["job_id"], {"step": 0})
        silent(core, r["job_id"], 11)
    (gone, its), (there, other) = jobs
    core.heartbeat(sid, {"keepalive": True, "job_id": there})           # (what its `loadcap run` sends every 20 s)
    core.check_jobs()
    j = core.job(gone)
    assert (j["state"], j["end_reason"], j["resume_cmd"], status(core, its)) == ("finished", "unknown", None, "released")
    assert (core.job(there)["state"], status(core, other)) == ("running", "granted")
    core.request_pause(there)
    core.report_state(there, {"state": "paused", "reason": "user"})     # (a training in it)
    core.check_jobs()
    assert status(core, other) == "granted"
    silent(core, there, 11)
    core.check_jobs()
    assert (core.job(there)["state"], status(core, other)) == ("paused", "released")


@pytest.mark.parametrize("runner", [True, False])
def test_a_training_in_a_container_is_never_taken_for_a_program_here(core, runner):
    """client.py says which process it is in there. That number was signalled at Stop, whoever had it here."""
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, start_new_session=True)        # (it ends with this test, however that ends)
    try:
        me = {"pid": other.pid, "self_pid": True, "birth": process_id.birth(other.pid) + 1}
        sid = core.register_session({"name": "agent"})["session_id"]
        if runner:
            jid = core.create_job({"session_id": sid, "label": "x", "claims": True, "waiter": {"pid": other.pid, "birth": 5.0}})["job_id"]
            core.report_state(jid, dict(me, state="running"))
        else:
            jid = core.create_job(dict(me, session_id=sid, label="x", checkpoint_dir="/ckpt"))["job_id"]
        lid = leased(core, sid, jid)
        core.progress(jid, dict(me, step=5, last_checkpoint_at=time.time()))
        j = core.job(jid)
        assert (j["pid"], j["pid_self"], j["step"], core._authority(j)[0]) == (None, False, 5, None)
        assert j["elsewhere"][-1] == [other.pid, me["birth"]] and len(j["elsewhere"]) == 1 + runner
        core.check_jobs()
        core.request_pause(jid)
        assert core.report_state(jid, dict(me, state="paused", reason="user"))["desired"] == "paused"       # (it does that itself)
        core.request_resume(jid)
        core.report_state(jid, dict(me, state="running"))
        assert core.job(jid)["state"] == "running"
        core.report_state(jid, dict(me, state="finished", end_reason="done"))
        if runner:              # the training is over, the command is not
            assert (core.job(jid)["state"], status(core, lid)) == ("running", "granted")
            # the next training of the same command starts at step 0: it was held as one that had lost its checkpoint
            assert core.report_state(jid, dict(me, state="running"))["expected_step"] == 0
            assert core.progress(jid, dict(me, step=0, resumed_from_step=0))["desired"] == "running"
            core.report_state(jid, {"state": "finished", "exited": True, "wrapper": True, "end_reason": "done"})
        assert (core.job(jid)["end_reason"], status(core, lid)) == ("done", "released")
        again = core.create_job(dict(me, session_id=sid, label="y", checkpoint_dir="/ckpt"))["job_id"]
        core.request_stop(again)
        core.cancel(again)
        core._stops_tick(True)
        assert other.poll() is None
        silent(core, again, 11)
        core.check_jobs()
        assert core.job(again)["state"] == "finished"
    finally:
        other.kill()
        other.communicate()


def test_a_training_here_stays_known_by_its_process(core):
    me = dict(process_id.myself(), self_pid=True)
    jid = core.create_job(dict(me, label="x"))["job_id"]
    core.progress(jid, dict(me, step=1))
    j = core.job(jid)
    assert (j["pid"], j["pid_self"], j["elsewhere"]) == (os.getpid(), True, None)
    said = client._myself()
    assert said.pop("birth", None) == (me["birth"] if sys.platform.startswith("linux") else None)
    assert said == {"pid": os.getpid(), "self_pid": True}


def test_what_the_line_says():
    held = {"cpu_cores": 4.0, "ram_gb": 8.0, "gpu": 0}
    say = "loadcap run: already inside a loadcap job, running in its 4 cores and 8 GB"
    assert run_nested.line(held, None, None, False) == run_nested.line(held, 4, 2, False) == say
    assert run_nested.line(held, 6, 16, True) == say + " (less than the 6 cores and 16 GB and the GPU asked for)"
