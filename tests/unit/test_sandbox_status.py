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
from loadcap import sandbox_queue as sq
from loadcap import sandbox_status as ss
from loadcap.core import Core
from loadcap.db import DB

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "s.db")))
    c.mac = dict(c.mac, cores=8, ram_total_gb=64.0, ram_available_gb=40.0)
    return c


@pytest.fixture
def server(core, tmp_path, monkeypatch):
    """The coordinator's side in this process; `status` runs in another one, which sees its lock."""
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    monkeypatch.delenv("LOADCAP_URL", raising=False)
    s = sq.Server(core, sq.folder())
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
    e = dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1", **env)
    r = subprocess.run([sys.executable, "-m", "loadcap", "status"] + list(options), env=e, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout, r.stderr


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
    ss.Writer(server).tick()
    rc, out, err = status()
    first, *rest = out.splitlines()
    assert (rc, err) == (0, "")
    assert first.startswith("Short view from inside this agent's sandbox, written ") and " s ago" in first
    assert rest == ["Active jobs (3):", "  running         build 1",
                    "  queued          build 2 [number 1 in the queue, waiting for CPU cores (6 of 8 in use)]",
                    "  queued          build 3 [number 2 in the queue]"]


def test_no_jobs(server):
    ss.Writer(server).tick()
    rc, out, _ = status()
    assert rc == 0 and out.splitlines()[1:] == ["Active jobs: none"]


def test_many_jobs_are_counted(core, server, monkeypatch):
    monkeypatch.setattr(ss, "MOST", 2)
    for n in range(5):
        job(core, "build %d" % n)
    ss.Writer(server).tick()
    rc, out, _ = status()
    assert rc == 0 and "Active jobs (5):" in out and "  and 3 more" in out


def test_a_label_that_was_given_in_the_sandbox_is_shown(core, server):
    """...though such jobs are marked private, for the published snapshot; a command line is not."""
    given, bare = [job(core, "npm run x --token=abc", private=True) for _ in "ab"]
    v = ss.view(core, {given: True, bare: False})
    assert [j["label"] for j in v["jobs"]] == ["npm run x --token=[secret]", ss.UNNAMED] and v["private"] == 0


@pytest.mark.parametrize("named", [True, False])
def test_the_client_says_whether_the_label_was_given(core, server, named):
    argv = ["--label", "my build"] if named else []
    p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0"] + argv + ["--", "sleep", "300"],
                         env=dict(os.environ, PYTHONPATH=ROOT, CODEX_SANDBOX_NETWORK_DISABLED="1"), stderr=subprocess.PIPE)
    try:
        w, end = ss.Writer(server), time.monotonic() + 60
        while not any(c.get("child") for c in server.clients.values()):
            assert time.monotonic() < end and p.poll() is None
            server.step(*server.scan())
            time.sleep(0.02)
        w.tick()
        assert [(j["label"], j["state"]) for j in written(server)["jobs"]] == [("my build" if named else ss.UNNAMED, "running")]
    finally:
        p.terminate()
        p.communicate(timeout=60)


# ------------------------------------------------------------------------------------------- what it keeps back
@pytest.mark.parametrize("how", ["private", "private_session", "private_lease"])
def test_of_a_private_job_only_that_it_is_there(core, server, how):
    job(core, "open", cpu=8)
    job(core, "HIDDEN", cpu=8, **{how: True})
    ss.Writer(server).tick()
    assert "HIDDEN" not in json.dumps(written(server)) and len(written(server)["jobs"]) == 1
    rc, out, _ = status()
    assert rc == 0 and out.splitlines()[1:] == ["Active jobs (2):", "  running         open", "  a private job"]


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
    assert set(doc) == {"v", "at", "jobs", "more", "private"}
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
    monkeypatch.setattr(sq, "CHECK_FILES_S", 0)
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
                  "reason": "waiting for CPU cores (6 of 8 in use)"}]}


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
    for k in ("CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME"):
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
