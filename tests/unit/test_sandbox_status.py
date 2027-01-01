"""`loadcap status` inside an agent's sandbox (loadcap/sandbox_status.py): what the coordinator writes down for it, and
a reader that believes nothing."""
import json
import os
import subprocess
import sys
import time

import pytest

pytest.importorskip("fcntl", reason="the sandbox queue is made of POSIX read locks")

from loadcap import cli
from loadcap import sandbox_queue as sq, sandbox_server as srv
from loadcap import sandbox_status as ss
from made_up import coordinator
from real_runs import ROOT


@pytest.fixture
def core(tmp_path):
    c = coordinator(tmp_path / "s.db")
    return c


@pytest.fixture
def server(core, tmp_path, monkeypatch):
    """The coordinator's side in this process; `status` runs in another one, which sees its lock."""
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    s = srv.Server(core, sq.folder())
    assert s.ready()
    yield s
    s.close()


def job(core, label, cpu=0, command=None, **about):
    sid = core.register_session({"name": "n", "private": about.pop("private_session", False)})["session_id"]
    private_lease = about.pop("private_lease", False)
    jid = core.create_job(dict({"session_id": sid, "label": label, "resume_cmd": command, "cwd": "/secret/folder"}, **about))["job_id"]
    core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": cpu, "ram_gb": 0, "private": private_lease})
    return jid


def status(*options, **env):
    return loadcap("status", *options, **env)


def loadcap(*options, **env):
    e = dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1", **env)
    r = subprocess.run([sys.executable, "-m", "loadcap"] + list(options), env=e, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout, r.stderr


def seen(server):
    """What `status` shows right after the coordinator wrote, without the first line."""
    ss.Writer(server).tick()
    rc, out, err = status()
    first, *rest = out.splitlines()
    assert (rc, err) == (0, "") and first.startswith("Short view from inside this agent's sandbox, written ") and " s ago" in first
    return rest


def written(server):
    with open(os.path.join(server.path, ss.FILE)) as f:
        return json.load(f)


def write(server, doc):
    raw = doc if isinstance(doc, bytes) else json.dumps(dict({"v": 1, "at": time.time(), "jobs": [], "more": 0, "private": 0}, **doc)).encode()
    with open(os.path.join(server.path, ss.FILE), "wb") as f:
        f.write(raw)


# --------------------------------------------------------------------------------------------- what it shows
def test_running_and_waiting_jobs(core, server):
    for n in (1, 2, 3):
        job(core, "build %d" % n, cpu=6)
    assert seen(server) == ["Active jobs (3):", "  running         build 1",
                            "  queued          build 2 [number 1 in the queue, waiting for CPU cores (6 of 8 asked for)]",
                            "  queued          build 3 [number 2 in the queue]"]


def test_a_stopped_job_is_not_shown_as_paused(core, server):
    """Its entry stays until the user cancels it, but nothing goes on there."""
    paused, stopped = job(core, "a"), job(core, "b")
    core._job_update(core.job(paused), {"state": "paused", "desired": "paused", "reason": "user", "exited": 0})
    core._job_update(core.job(stopped), {"state": "paused", "desired": "paused", "reason": "user", "exited": 1})
    assert seen(server)[1:] == ["  paused          a [user]", "  paused          b [stopped: nothing of it runs any more]"]


def test_no_jobs(server):
    assert seen(server) == ["Active jobs: none"]


def test_many_jobs_are_counted(core, server, monkeypatch):
    monkeypatch.setattr(ss, "MOST", 2)
    for n in range(5):
        job(core, "build %d" % n)
    out = seen(server)
    assert out[0] == "Active jobs (5):" and out[-1] == "  and 3 more"


def test_a_label_that_was_given_in_the_sandbox_is_shown(core, server):
    """...though such jobs are marked private, for the published snapshot; a command line is not."""
    given, bare = [job(core, "npm run x --token=abc", private=True) for _ in "ab"]
    v = ss.view(core, {given: True, bare: False})
    assert [j["label"] for j in v["jobs"]] == ["npm run x --token=[secret]", ss.UNNAMED] and v["private"] == 0


def until(server, ok):
    end = time.monotonic() + 60
    while not ok():
        assert time.monotonic() < end
        server.step(*server.scan())
        time.sleep(0.01)


@pytest.mark.parametrize("named", [True, False])
def test_the_client_says_whether_the_label_was_given(core, server, named):
    argv = ["--label", "my build"] if named else []
    p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0"] + argv + ["--", "sleep", "300"],
                         env=dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1"), stderr=subprocess.PIPE)
    try:
        w = ss.Writer(server)
        until(server, lambda: any(c.get("child") for c in server.clients.values()) or p.poll() is not None)
        w.tick()
        assert [(j["label"], j["state"]) for j in written(server)["jobs"]] == [("my build" if named else ss.UNNAMED, "running")]
    finally:
        p.terminate()
        until(server, lambda: p.poll() is not None)         # (it tells how its command ended, and waits for the answer)
        p.communicate()


# ------------------------------------------------------------------------------------------- what it keeps back
@pytest.mark.parametrize("how", ["private", "private_session", "private_lease"])
def test_of_a_private_job_only_that_it_is_there(core, server, how):
    job(core, "open", cpu=8)
    job(core, "HIDDEN", cpu=8, **{how: True})
    assert seen(server) == ["Active jobs (2):", "  running         open", "  a private job"]
    assert "HIDDEN" not in json.dumps(written(server)) and len(written(server)["jobs"]) == 1


@pytest.mark.parametrize("command, shown", [
    ("/secret/bin/deploy --key abc", ss.UNNAMED), ("cargo build --config /secret/x", "cargo build"),
    ("python3 -m pytest /secret/x", "pytest"), ("sh -c 'cd /secret; make'", ss.UNNAMED)])
def test_a_command_line_is_no_label(core, server, command, shown):
    import shlex
    words = shlex.split(command)
    for resume in (command, "loadcap run -q --max-ram 4 -- " + command):
        jid = job(core, " ".join(words)[:120], command=resume)
        assert ss._label(core, core.job(jid), None) == shown
    assert "secret" not in json.dumps(ss.view(core, {}))


def test_nothing_else_is_in_the_file(core, server):
    jid = job(core, "in /Users/someone/project", cpu=8, command="make TOKEN=abc")
    core._job_update(core.job(jid), {"reason": "could not relaunch: /secret/run.sh is missing"})
    waits = job(core, "b", cpu=8)
    ss.Writer(server).tick()
    doc = written(server)
    assert set(doc) == {"v", "at", "jobs", "more", "private", "limits"} and set(doc["limits"]) == set(ss.LIMITS)
    assert all(set(j) == {"label", "state", "position", "reason"} for j in doc["jobs"])
    assert doc["jobs"][0]["reason"] is None
    said = json.dumps(doc)
    for word in ["secret", "someone", "TOKEN", jid, waits] + [r["id"] for r in core.db.q("SELECT id FROM sessions")]:
        assert word not in said


def test_only_the_user_can_read_it(core, server):
    old = os.umask(0)
    try:
        ss.Writer(server).tick()
    finally:
        os.umask(old)
    assert os.stat(os.path.join(server.path, ss.FILE)).st_mode & 0o777 == 0o600


# ------------------------------------------------------------------------------------------- when it is written
def test_it_is_written_when_something_changed_and_at_a_low_rate(core, server, monkeypatch):
    t, puts = [1000.0], []
    monkeypatch.setattr(ss.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(server, "put", lambda name, doc: puts.append(len(doc["jobs"])))
    w = ss.Writer(server)

    def after(s):
        t[0] += s
        w.tick()
        return puts
    assert after(0) == [0] and after(2) == [0]
    job(core, "a")
    assert after(2) == [0, 1]
    core.db.kv_set("x", 1)                              # (nothing that shows)
    assert after(2) == [0, 1] and after(ss.REFRESH_S) == [0, 1, 1]
    job(core, "b")
    job(core, "c")
    assert after(0.5) == [0, 1, 1] and after(0.6) == [0, 1, 1, 3]


def test_a_job_that_joins_the_queue_does_not_stay_listed_as_running(core, server, monkeypatch):
    """The job is there a moment before its lease is asked for."""
    monkeypatch.setattr(ss, "CHANGE_S", 0)
    job(core, "a", cpu=8)
    job(core, "b", cpu=8)
    sid = core.register_session({"name": "n"})["session_id"]
    jid = core.create_job({"session_id": sid, "label": "c"})["job_id"]
    w = ss.Writer(server)
    w.tick()
    core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 8, "ram_gb": 0})
    w.tick()
    assert [(j["label"], j["state"], j["position"]) for j in written(server)["jobs"]] == \
        [("a", "running", None), ("b", "queued", 1), ("c", "queued", 2)]


def test_it_is_written_again_when_the_folder_was_replaced(core, server, monkeypatch):
    monkeypatch.setattr(srv, "CHECK_FILES_S", 0)
    w = ss.Writer(server)
    w.tick()
    os.rename(server.path, server.path + "-old")
    assert server.ready()
    w.tick()
    assert written(server)["jobs"] == []


def test_a_failure_does_not_reach_the_queue(server, monkeypatch):
    monkeypatch.setattr(ss, "view", lambda *a: 1 / 0)
    ss.Writer(server).tick()


# --------------------------------------------------------------------------------------- when it cannot be believed
def refused(words):
    rc, out, err = status()
    assert rc == 1 and out == "" and words in err and "Traceback" not in err, err
    assert "queue status unavailable" in err and "does not mean that the queue is empty" in err      # (#61: or it is built twice)


def test_without_a_coordinator_nothing_old_is_shown(core, server):
    job(core, "OLD")
    ss.Writer(server).tick()
    server.close()
    assert os.path.exists(os.path.join(server.path, ss.FILE))
    refused("it is not running, or its sandbox queue is off")


def test_never_started(server, tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "empty"))
    refused("it is not running")


def test_no_file_yet(server):
    refused("has written no short status yet")


@pytest.mark.parametrize("change, words", [
    ({"age": 600}, "is 10 min old, so it is not shown"), ({"age": -9000}, "in the future"),
    ({"at": "now"}, "cannot be read"), ({"at": float("nan")}, "cannot be read"), ({"v": 2}, "another version"),
    ({"jobs": {}}, "cannot be read"), ({"jobs": [1]}, "cannot be read"), ({"jobs": [{"label": 1, "state": "x"}]}, "cannot be read"),
    ({"jobs": [{"label": "a", "state": "x", "position": "1"}]}, "cannot be read"), ({"private": -1}, "cannot be read"),
    ({"jobs": [{"label": "a", "state": "x"}] * 51}, "cannot be read")])
def test_a_wrong_or_old_file(server, change, words):
    if "age" in change:             # (counted from now: the tests are loaded minutes before the last one runs)
        change = {"at": time.time() - change["age"]}
    write(server, change)
    refused(words)


@pytest.mark.parametrize("raw", [b"", b"{", b"\xff\xfe", b"[]", b"[" * 100000, b'{"v": 1, "x": "' + b"a" * ss.MAX_BYTES + b'"}'],
                         ids=["empty", "cut off", "no text", "a list", "very deep", "very long"])       # (pytest hands the name to `status`)
def test_garbage(server, raw):
    write(server, raw)
    refused("cannot be read")


def test_a_link_or_a_fifo_is_not_opened(server, tmp_path):
    path = os.path.join(server.path, ss.FILE)
    write(server, {})
    os.rename(path, str(tmp_path / "real"))
    os.symlink(str(tmp_path / "real"), path)
    refused("cannot be reached")
    os.unlink(path)
    os.mkfifo(path)
    refused("cannot be reached")


def test_text_cannot_steer_a_terminal(server):
    write(server, {"jobs": [{"label": "a\x1b[2Jb\nActive jobs: none\u202e", "state": "run\rning", "reason": "x\x07" * 1000, "position": 1}]})
    rc, out, _ = status()
    assert rc == 0 and len(out.splitlines()) == 3 and not set(out) & set("\x1b\r\x07\u202e") and len(out) < 800


# ----------------------------------------------------------------------------------------- outside, and switched off
def as_json():
    rc, out, err = status("--json")
    assert err == ""
    return rc, json.loads(out)


def test_as_json(core, server):
    job(core, "build 1", cpu=6)
    job(core, "build 2", cpu=6)
    job(core, "secret", private=True)
    ss.Writer(server).tick()
    rc, doc = as_json()
    assert rc == 0 and doc.pop("observed_at").endswith("Z") and 0 <= doc.pop("age_seconds") < 60
    assert doc == {
        "schema": 1, "snapshot_status": "fresh", "counts": {"running": 1, "queued": 1}, "not_shown": 1,
        "jobs": [{"id": None, "label": "build 1", "state": "running", "position": None, "reason": None},
                 {"id": None, "label": "build 2", "state": "queued", "position": 1,
                  "reason": "waiting for CPU cores (6 of 8 asked for)"}]}


def test_as_json_an_old_or_missing_status_has_no_jobs(server):
    rc, doc = as_json()
    assert rc == 1 and doc.pop("error")
    assert doc == {"schema": 1, "snapshot_status": "unavailable", "observed_at": None, "age_seconds": None}
    write(server, {"at": time.time() - 300, "jobs": [{"label": "old", "state": "running", "position": None, "reason": None}]})
    rc, doc = as_json()
    assert rc == 1 and "old" in doc.pop("error") and doc.pop("observed_at").endswith("Z") and 300 <= doc.pop("age_seconds") < 360
    assert doc == {"schema": 1, "snapshot_status": "stale"}


def test_outside_a_sandbox_nothing_changes(monkeypatch, capsys):
    monkeypatch.setenv("LOADCAP_PORT", "1")
    monkeypatch.setattr(ss, "show", lambda: pytest.fail("must not be used"))
    for k in ("CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME", "SANDBOX"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit) as e:
        cli.main(["status"])
    assert e.value.code == 1 and "cannot reach the coordinator" in capsys.readouterr().err
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setenv("LOADCAP_URL", "http://127.0.0.1:2")     # (another coordinator than the one of this home)
    with pytest.raises(SystemExit):
        cli.main(["status"])


def test_a_coordinator_and_the_switch():
    """The whole way: written, removed at the end, and removed by a coordinator with the queue switched off."""
    from instance import Instance
    with Instance() as inst:
        env = {"LOADCAP_HOME": inst.home, "LOADCAP_PORT": str(inst.port), "LOADCAP_URL": ""}
        path = os.path.join(inst.home, "run", "sandbox-%d" % inst.port, ss.FILE)
        cut_off = "from loadcap import cli\ndef api(*a): raise OSError('blocked')\ncli.api = api\ncli.main(['status'])"

        def short():
            e = dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1", **env)
            r = subprocess.run([sys.executable, "-c", cut_off], env=e, capture_output=True, text=True, timeout=60)
            return r.returncode, r.stdout + r.stderr
        end = time.monotonic() + 30
        while short()[0] and time.monotonic() < end:
            time.sleep(0.2)
        assert short()[0] == 0 and "Active jobs: none" in short()[1]
        inst.stop()
        assert not os.path.exists(path) and "not running" in short()[1]
        with open(path, "w") as f:
            f.write("{}")
        with open(os.path.join(inst.home, "config.json"), "w") as f:
            f.write('{"sandbox_queue": false}')
        inst.start()
        assert not os.path.exists(path)
        rc, said = short()
        assert rc == 1 and "its sandbox queue is off" in said


# ------------------------------------------------------------------------------------------------ `loadcap limits`
@pytest.fixture
def rules_in_force(core, monkeypatch):
    """Three rules, one of each kind."""
    from loadcap.core import when
    monkeypatch.setattr(when, "READ", {"active": lambda: True, "battery": lambda: True})
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "12:00")      # (the third one ends at 23:59)
    core.update_settings({"ram_headroom_gb": 4, "max_cpu_cores": 7, "max_mac_jobs": 5, "limit_rules": {
        "active": {"max_cpu_cores": 6}, "battery": {"max_ram_gb": 20}, "00:00-23:59": {"max_mac_jobs": 3}}})


def test_limits_in_a_sandbox(core, server, rules_in_force):
    job(core, "a", cpu=2)
    ss.Writer(server).tick()
    rc, out, err = loadcap("limits")
    assert (rc, err) == (0, "") and "This machine: 8 CPU cores, 64 GB of memory" in out
    assert [l.split() for l in out.splitlines()[4:]] == [
        ["CPU", "cores", "2", "6"], ["Memory", "0", "GB", "20", "GB"], ["Jobs", "at", "once", "1", "3"], ["Memory", "kept", "free", "-", "4", "GB"]]
    doc = json.loads(loadcap("limits", "--json")[1])
    assert [r["limit"] for r in doc["limits"]] == [6, 20, 3, 4] and doc["rules"] is None and doc["locked"] is False


def test_neither_file_says_which_situation_it_is(core, server, rules_in_force):
    for n in range(2):
        job(core, "big %d" % n, cpu=7)
        job(core, "small %d" % n, cpu=4)
    v = ss.view(core, {})
    said = json.dumps(v)
    assert "your limit is 6 now" in said and "your limit now)" in said
    c = {"job_id": core.queue()[0]["job_id"], "lease_id": core.queue()[0]["id"], "status": "queued"}
    server._status(c)
    said += json.dumps(c)
    for word in ("computer", "battery", "23:59", "active", "keyboard"):
        assert word not in said


def test_no_limit_is_changed_from_a_sandbox(core, server):
    ss.Writer(server).tick()
    rc, out, err = loadcap("limits", "--cpu", "3", LOADCAP_PORT="7809")
    assert rc == 1 and out == "" and "`loadcap limits` (without options) work in here" in err


@pytest.mark.parametrize("change", [{"cores": "8"}, {"cores_asked": -1}, {"ram_limit": float("nan")}, {"jobs": True}, {"locked": 1},
                                    {"why": "x"}, {"keep_free_gb": None}])
def test_wrong_limits_in_the_file(core, server, change):
    write(server, {"limits": dict(ss._limits(core), **change)})
    rc, out, err = loadcap("limits")
    assert rc == 1 and out == "" and "cannot be read" in err and "Traceback" not in err


def test_a_file_without_limits_is_from_an_older_coordinator(server):
    write(server, {})
    assert status()[0] == 0
    rc, _, err = loadcap("limits")
    assert rc == 1 and "an older coordinator" in err
