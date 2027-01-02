"""`loadcap run --max-wait` and `--strict`: the command is not started, it says so, and a kept place is given back to the
one who gave it up and to nobody else."""
# ruff: noqa: F811 (fixtures that are imported)
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from loadcap import cli, core, process_id, run_cmd, run_endings, run_max_wait, sandbox_queue, sandbox_server, service
from instance import Instance
from made_up import coordinator
from test_run_retry import http_error, run, runs, world  # noqa: F401 (fixtures)
from test_sandbox_queue import world as boxes  # noqa: F401

KEPT = "its place in the queue is kept for 10 min"
NOT_KEPT = "its place in the queue could not be kept"
ID = "CLAUDE_CODE_SESSION_ID"


def ask(w, name="someone", **lease):
    """Another session asks for a lease. -> lease id"""
    sid = w.core.register_session({"name": name})["session_id"]
    return w.core.request_lease(dict({"session_id": sid, "backend": "mac", "cpu_cores": 2, "ram_gb": 1}, **lease))["lease_id"]


def gave_up(result):
    rc, ran, err = result
    return isinstance(rc, SystemExit) and rc.code == 75 and ran == 0 and "was NOT started" in err


# --------------------------------------------------------------------------------------------- giving up, coming back
def test_it_gives_up_and_says_what_to_do(world, run, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["/x/loadcap", "run", "--max-wait", "90", "--", "npm", "test"])
    monkeypatch.delenv("GIT_PREFIX", raising=False)
    r = run("--max-wait", "90", "-q")
    assert gave_up(r) and world.t == 90
    assert "gave up after waiting 90 s (--max-wait); it was number 1 in the queue: waiting for CPU cores (8 of 8 asked for)" in r[2]
    assert KEPT in r[2] and r[2].rstrip().endswith("from the same folder: loadcap run --max-wait 90 -- npm test")
    j, = world.mine()
    assert (j["state"], j["end_reason"], j["reason"], j["exited"]) == ("finished", "cancelled", "gave up waiting (--max-wait)", True)
    assert world.core.queue() == [] and world.mine("leases")[-1]["status"] == "released"
    assert world.core.db.one("SELECT status FROM sessions WHERE id=?", (j["session_id"],))["status"] == "ended"


def test_in_a_git_hook_it_names_the_git_command(world, run, monkeypatch):
    """`npm test` run by itself would use the place up, and `git commit` would wait from the start again."""
    monkeypatch.setattr(sys, "argv", ["/x/loadcap", "run", "--max-wait", "90", "--", "npm", "test"])
    monkeypatch.setenv("GIT_PREFIX", "")        # (as Git sets it for a hook)
    r = run("--max-wait", "90")
    assert gave_up(r) and KEPT in r[2] and "run the same Git command again from the same folder: Git started this one" in r[2]
    assert "npm test" not in r[2].splitlines()[-1]


@pytest.mark.skipif(os.name == "nt", reason="a SIGTERM there ends the process at once")
@pytest.mark.parametrize("options", [(), ("-q",)])
def test_ended_by_a_time_limit_while_it_waited_it_says_that_nothing_ran(world, run, options):
    world.at = [(120, lambda: signal.raise_signal(signal.SIGTERM))]
    rc, ran, err = run(*options)
    assert (rc.code, ran) == (143, 0) and "it waited; the command was NOT started" in err and "With --max-wait TIME" in err


def test_it_does_not_give_up_when_its_turn_comes_in_time(world, run):
    world.at = [(80, world.free)]
    assert run("--max-wait", "90")[:2] == (5, 1) and world.core.places() == []


def test_the_first_in_the_queue_looks_more_often(world, run):
    def looks(until):
        """How often it asks in the 20 s before `until`."""
        n = []
        world.at += [(until - 20, lambda: n.append(len(world.log))), (until, lambda: n.append(len(world.log)))]
        return n
    ahead = ask(world)
    second, first, paused = looks(30), looks(60), looks(100)
    world.at += [(35, lambda: world.core.release_lease(ahead)),
                 (70, lambda: world.core.request_pause(world.mine()[0]["id"])),
                 (110, lambda: world.core.request_resume(world.mine()[0]["id"])), (110, world.free)]
    assert run()[:2] == (5, 1)
    assert [b - a for a, b in (second, first, paused)] == [10, 40, 10]


def test_it_comes_back_to_its_old_place(world, run):
    assert gave_up(run("--max-wait", "90"))
    asked = world.core.places()[0]["asked_at"]
    later, order = ask(world), []
    world.at = [(100, lambda: order.extend(q["id"] for q in world.core.queue())), (110, world.free)]
    rc, ran, err = run("--max-wait", "90")
    assert (rc, ran) == (5, 1) and "took its place in the queue back" in err
    assert order[1:] == [later] and world.core.places() == []
    assert world.core.db.one("SELECT created_at FROM leases WHERE id=?", (order[0],))["created_at"] == asked


def test_giving_up_again_keeps_the_first_place(world, run):
    assert gave_up(run("--max-wait", "90"))
    first = world.core.places()
    ask(world)
    assert gave_up(run("--max-wait", "90"))
    again = world.core.places()
    assert len(again) == 1 and again[0]["asked_at"] == first[0]["asked_at"] and again[0]["id"] != first[0]["id"]


def test_without_the_option_it_also_gets_its_place_back(world, run):
    assert gave_up(run("--max-wait", "90"))
    world.at = [(100, world.free)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1) and "took its place" in err


def test_a_place_nobody_comes_back_for_holds_nobody_up(world, run):
    assert gave_up(run("--max-wait", "90"))
    later = ask(world, cpu_cores=8)
    world.free()
    assert world.core.db.one("SELECT status FROM leases WHERE id=?", (later,))["status"] == "granted"


@pytest.mark.parametrize("shift", [601, -3600])        # (too late; the clock was set back)
def test_a_place_runs_out(world, run, monkeypatch, shift):
    assert gave_up(run("--max-wait", "90"))
    t = core.now() + shift
    monkeypatch.setattr(core, "now", lambda: t)
    assert world.core.places() == []
    world.at = [(100, world.free)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1) and "took its place" not in err


def test_a_place_survives_a_restart_of_the_coordinator(world, run):
    assert gave_up(run("--max-wait", "90"))
    world.core = coordinator(world.core.db.path)
    world.at = [(100, world.free)]
    rc, ran, err = run()
    assert (rc, ran) == (5, 1) and "took its place" in err


# --------------------------------------------------------------------------------------------- whose place it is
def test_another_agent_does_not_get_it(world, run, monkeypatch):
    monkeypatch.setenv(ID, "a")
    assert gave_up(run("--max-wait", "90"))
    monkeypatch.setenv(ID, "b")
    r = run("--max-wait", "30")
    assert gave_up(r) and "took its place" not in r[2] and len(world.core.places()) == 2
    monkeypatch.setenv(ID, "a")
    r = run("--max-wait", "30")
    assert "took its place" in r[2] and "number 1 in the queue" in r[2] and len(world.core.places()) == 2


def test_the_key_is_the_command_the_folder_and_the_agent(monkeypatch, tmp_path):
    def key(cmd=("npm", "test"), session=""):
        args = cli.build_parser().parse_args(["run", "--session", session, "--", "x"])
        return run_max_wait.Limit(args, list(cmd)).place()
    for k in run_max_wait.AGENT_IDS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)
    one = key()
    assert one == key() and not one["agent"]
    others = [key(("npm", "tes", "t")), key(session="s_1")]
    monkeypatch.setenv("CODEX_THREAD_ID", "t")
    others.append(key())
    assert others[1]["agent"] and others[2]["agent"]
    monkeypatch.delenv("CODEX_THREAD_ID")
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    others.append(key())
    assert len({k["key"] for k in others + [one]}) == 5


@pytest.fixture
def families():
    """Two agents, each with two commands: [(agent process, [pid, pid])]"""
    out = []
    for _ in range(2):
        p = subprocess.Popen(["sh", "-c", "sleep 300 & echo $!; sleep 300 & echo $!; wait"], stdout=subprocess.PIPE, text=True,
                             start_new_session=True)
        out.append((p, [int(p.stdout.readline()) for _ in range(2)]))
    yield out
    for p, _ in out:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()


def waits(w, pid, **who):
    """A `loadcap run` with this pid asks for a lease. -> (lease id, did it get a place back)"""
    sid = w.core.register_session({"name": "x"})["session_id"]
    jid = w.core.create_job({"session_id": sid, "waiter": {"pid": pid, "birth": process_id.birth(pid)}})["job_id"]
    r = w.core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 1, "place": dict({"key": "a" * 32}, **who)})
    return r["lease_id"], "asked_at" in r


@pytest.mark.parametrize("who", [{}, {"agent": True, "boxed": True}])
def test_without_a_session_id_the_processes_decide(world, families, who):
    (_, (a1, a2)), (_, (b1, _)) = families
    lid, back = waits(world, a1, **who)
    assert not back
    assert world.core.leave_queue(lid, {"place": dict({"key": "a" * 32}, **who)})["kept_s"] == 600
    os.kill(a1, signal.SIGKILL)         # (it has ended, as it does)
    assert not waits(world, b1, **who)[1]
    assert waits(world, a2, **who)[1]
    assert not waits(world, a2, **who)[1]       # (once)


def test_each_of_two_equal_commands_has_its_own_place(world, families):
    (_, (a1, a2)), _ = families
    first, second = waits(world, a1)[0], waits(world, a2)[0]
    asked = [world.core.db.one("SELECT created_at FROM leases WHERE id=?", (x,))["created_at"] for x in (first, second)]
    for x in (second, first):
        world.core.leave_queue(x, {"place": {"key": "a" * 32}})
    got = [waits(world, a1), waits(world, a2)]
    assert [b for _, b in got] == [True, True]
    assert [world.core.db.one("SELECT created_at FROM leases WHERE id=?", (x,))["created_at"] for x, _ in got] == asked


def test_no_proof_no_place(world):
    sid = world.core.register_session({"name": "x"})["session_id"]
    for place in (None, "a" * 32, {"key": "zz"}, {"key": "a" * 32}):       # (the last: nobody knows which process waited)
        jid = world.core.create_job({"session_id": sid})["job_id"]
        lid = world.core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 1, "place": place})["lease_id"]
        assert world.core.leave_queue(lid, {"place": place})["kept_s"] == 0
    assert world.core.places() == []


def test_sandboxed_processes_cannot_push_out_the_places_of_others(world, families):
    (_, (a1, _)), _ = families
    world.core.leave_queue(waits(world, a1)[0], {"place": {"key": "b" * 32}})
    for i in range(30):
        who = {"key": "%032x" % i, "boxed": True}
        world.core.leave_queue(waits(world, a1, **who)[0], {"place": who})
    kept = world.core.places()
    assert len(kept) == 21 and kept[0]["key"] == "b" * 32 and kept[-1]["key"] == "%032x" % 29


# --------------------------------------------------------------------------------------------- races and outages
def test_granted_at_the_last_moment_it_runs(world, run):
    world.fail = lambda method, path: world.free() if path.endswith("/leave") else None
    assert run("--max-wait", "90")[:2] == (5, 1) and world.core.places() == []


def test_asked_twice_it_answers_the_same(world, families):
    (_, (a1, _)), _ = families
    lid, who = waits(world, a1)[0], {"place": {"key": "a" * 32}}
    one, two = world.core.leave_queue(lid, who), world.core.leave_queue(lid, who)
    assert dict(one, kept_s=0) == dict(two, kept_s=0) and 590 < two["kept_s"] <= 600 and len(world.core.places()) == 1


@pytest.mark.parametrize("code", [404, 405])
def test_an_older_coordinator_keeps_no_place(world, run, code):
    world.fail = lambda method, path: http_error(code) if path.endswith("/leave") else None
    r = run("--max-wait", "90")
    assert gave_up(r) and NOT_KEPT in r[2]
    assert world.core.queue() == [] and world.mine()[0]["state"] == "finished"


def test_a_restart_at_that_moment_does_not_cost_the_place(world, run):
    world.at = [(89, world.down), (93, world.up)]
    r = run("--max-wait", "90")
    assert gave_up(r) and KEPT in r[2] and world.t < 96


def test_the_time_runs_out_while_the_coordinator_is_away(world, run):
    world.at = [(70, world.down)]
    r = run("--max-wait", "90")
    assert gave_up(r) and NOT_KEPT in r[2] and world.t <= 98


def test_an_outage_before_that_still_ends_in_running_directly(world, run):
    world.at = [(3, world.down)]
    rc, ran, err = run("--max-wait", "900")
    assert (rc, ran) == (5, 1) and "running the command directly" in err


# --------------------------------------------------------------------------------------------- --strict
def test_strict_with_no_coordinator(monkeypatch, capfd, tmp_path):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(sandbox_queue, "connect", lambda: None)
    for problem in ("port 7809 is in use\nmore", None):
        monkeypatch.setattr(service, "problem", problem)
        args = ["run", "--strict", "-q", "--", "touch", str(tmp_path / "ran")]
        assert cli.cmd_run(cli.build_parser().parse_args(args)) == 69
        err = capfd.readouterr().err
        assert "coordinator unavailable%s; the command was NOT started (--strict)" % (
            " (port 7809 is in use)" if problem else "") in err and "more" not in err
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("inside", [True, False])
def test_strict_says_where_the_coordinator_can_be_started(monkeypatch, capfd, inside):
    """And not that the option can go: an agent might do just that. In CI there is no coordinator to start, so it says it there."""
    monkeypatch.setattr(run_max_wait.run_ci, "name", lambda: None)
    monkeypatch.setattr(service, "sandboxed", lambda: inside)
    limit = run_max_wait.Limit(cli.build_parser().parse_args(["run", "--strict", "--", "true"]), ["true"])
    assert limit.refuse("") == 69
    err = capfd.readouterr().err
    assert "`loadcap start`%s\n" % (" in a terminal outside the sandbox" if inside else "") in err and "leave out" not in err
    monkeypatch.setattr(run_max_wait.run_ci, "name", lambda: "GitHub Actions")
    assert limit.refuse("") == 69 and "leave out --strict" in capfd.readouterr().err


def test_strict_when_the_coordinator_goes_away(world, run):
    world.at = [(3, world.down)]
    rc, ran, err = run("--strict")
    assert (rc, ran) == (69, 0) and "then loadcap gives up (--strict)" in err and "directly" not in err


@pytest.mark.parametrize("options,end,reason", [
    (("--strict",), "cancelled", run_max_wait.NOT_WITHOUT),
    (("--max-wait", "9"), "cancelled", run_max_wait.GAVE_UP),
    ((), "failed", "exit code 5")])
def test_what_is_recorded_when_the_coordinator_stays_away(world, run, monkeypatch, options, end, reason):
    """A command that was not started has not failed, and the history says why it did not run."""
    left = []
    monkeypatch.setattr(run_endings, "leave", lambda jid, body, *_: left.append((body["end_reason"], body.get("reason"))))
    world.at = [(3, world.down)]
    run(*options)
    assert left == [(end, reason)]


# --------------------------------------------------------------------------------------------- the option, the lists
@pytest.mark.parametrize("text,want", [("90", 90), ("90s", 90), ("5m", 300), ("1.5h", 5400), ("1h30m", 5400), ("2m30s", 150), ("0", 0), ("0m", 0)])
def test_seconds_with_a_unit(text, want):
    assert run_max_wait.seconds(text) == want


@pytest.mark.parametrize("text", ["-1", "-5m", "m", "5min", "inf", "nan", "", "30m1h", "1h1h", "1h30", "1h 30m", "hm", "9" * 400 + "h", "\u0661h\u0663\u0660m"])
def test_seconds_rejects(text):
    with pytest.raises(argparse.ArgumentTypeError):
        run_max_wait.seconds(text)


def test_the_value(monkeypatch, capsys):
    def value(*argv):
        return cli.build_parser().parse_args(["run"] + list(argv) + ["--", "x"]).max_wait
    monkeypatch.delenv("LOADCAP_MAX_WAIT", raising=False)
    assert value() is None and value("--max-wait", "1.5") == 1.5
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "")
    assert value() is None
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "90")
    assert value() == 90 and value("--max-wait", "5") == 5
    assert value("--max-wait", "5m") == 300
    monkeypatch.setenv("LOADCAP_MAX_WAIT", "5m")
    assert value() == 300
    with pytest.raises(SystemExit) as e:
        value("--max-wait=")
    assert e.value.code == 2
    assert run_max_wait.Limit(cli.build_parser().parse_args(["run", "--max-wait", "0", "--", "x"]), ["x"]).end is None
    for bad in ("soon", "-1", "nan", "inf"):
        monkeypatch.setenv("LOADCAP_MAX_WAIT", bad)
        with pytest.raises(SystemExit) as e:
            value()
        assert e.value.code == 2 and "LOADCAP_MAX_WAIT" in capsys.readouterr().err
        assert cli.build_parser().parse_args(["status"])


def test_what_is_shown_meanwhile(world, run, monkeypatch, capfd):
    assert gave_up(run("--max-wait", "90"))
    state = world.core.build_state()
    assert set(state["places"][0]) == {"id", "label", "asked_at", "until", "position", "private", "held"}
    assert "places" not in world.core.public_snapshot()
    assert any("gave up waiting for its lease (--max-wait); its place in the queue is kept for 10 min" in e["msg"]
               for e in state["events"])
    monkeypatch.setattr(cli, "api", lambda *a: json.loads(json.dumps(state)))
    cli.cmd_status(None)
    out = capfd.readouterr().out
    assert "Kept places (gave up waiting, nothing is held for them): 1\n  sh -c echo x" in out and "kept for 9 min more" in out


# --------------------------------------------------------------------------------------------- in a sandbox, and for real
def boxed(w, *args, **env):
    p = w.run("--max-wait", "0.5", "--cpu", "8", "--ram", "0", *args, **env)
    w.until(lambda: p.poll() is not None, "it has ended")
    w.until(lambda: not w.server.clients, "it is forgotten")
    return p.returncode, p.communicate()[1]


def test_in_a_sandbox(boxes):
    ask(boxes, "other", cpu_cores=8, ram_gb=0)
    rc, err = boxed(boxes, "--", "true")
    assert rc == 75 and KEPT in err
    j, = boxes.jobs()
    assert (j["state"], j["end_reason"]) == ("finished", "cancelled") and len(boxes.held()) == 1
    asked = boxes.core.places()[0]["asked_at"]
    rc, err = boxed(boxes, "--", "true")
    assert rc == 75 and "took its place in the queue back" in err and boxes.core.places()[0]["asked_at"] == asked


@pytest.mark.parametrize("options", [(), ("--max-wait", "1")])
def test_a_refusal_is_final_in_a_sandbox_too(boxes, options):
    other = ask(boxes, "other", cpu_cores=8, ram_gb=0)
    p = boxes.run(*options + ("--cpu", "8", "--ram", "0", "--", "echo", "ran"))
    boxes.until(lambda: len(boxes.held()) == 2, "it waits")
    boxes.core.update_settings({"max_cpu_cores": 1})
    boxes.core.update_settings({"max_cpu_cores": 0})
    boxes.core.release_lease(other)
    boxes.until(lambda: p.poll() is not None, "it has ended")
    out, err = p.communicate()
    assert (p.returncode, out) == (1, "") and "lease refused: asks for 8 CPU cores, more than your cap of 1" in err
    assert boxes.jobs()[0]["end_reason"] == "refused" and not boxes.held()


def test_in_a_sandbox_with_an_older_coordinator(boxes, monkeypatch):
    monkeypatch.setattr(sandbox_server, "CAN", None)
    ask(boxes, "other", cpu_cores=8, ram_gb=0)
    rc, err = boxed(boxes, "--", "true")
    assert rc == 75 and NOT_KEPT in err and boxes.jobs()[0]["state"] == "finished" and len(boxes.held()) == 1


def test_with_a_running_coordinator(tmp_path):
    with Instance() as inst:
        def go(*args, **env):
            return subprocess.run([sys.executable, "-m", "loadcap"] + list(args), env=inst.env(**env), cwd=str(tmp_path),
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        hold = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", str(os.cpu_count()), "--ram", "0", "--",
                                 "sleep", "300"], env=inst.env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def state():
                with urllib.request.urlopen(inst.url + "/state", timeout=10) as r:
                    return json.load(r)
            for _ in range(200):
                if any(j["pid"] for j in state()["jobs"]):
                    break
                subprocess.run(["sleep", "0.1"])
            r = go("run", "--cpu", "1", "--ram", "0", "--", "echo", "ran", LOADCAP_MAX_WAIT="1")
            assert (r.returncode, r.stdout) == (75, "") and KEPT in r.stderr
            assert "Kept places" in go("status").stdout
            assert not [x for x in state()["leases"] if x["status"] == "queued"]
        finally:
            hold.terminate()
            hold.wait(20)
        r = go("run", "--cpu", "1", "--ram", "0", "--", "echo", "ran")
        assert (r.returncode, r.stdout) == (0, "ran\n") and "took its place in the queue back" in r.stderr
        assert "Kept places" not in go("status").stdout


def test_a_slow_job_reply_does_not_start_a_command_past_its_deadline(world, run):
    world.free()
    create = world.core.create_job

    def slow_reply(body):
        reply = create(body)
        world.sleep(7)  # longer than the deadline and the five seconds allowed for a restart
        return reply

    world.core.create_job = slow_reply
    assert gave_up(run("--max-wait", "1"))


def test_the_time_asleep_counts(world, run, monkeypatch):
    """The monotonic clock stands still while a Mac or Linux sleeps. The turn comes after the wake: too late."""
    asleep = []
    monkeypatch.setattr(run_max_wait.time, "time", lambda: time.time() + sum(asleep))
    world.at = [(10, lambda: asleep.append(8 * 3600)), (10, world.free)]
    assert gave_up(run("--max-wait", "90")) and world.t < 90
