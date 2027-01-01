"""Named slots (`loadcap run --slot`): who gets one, who waits, and when it is free again. (The random runs of test_liveness.py
take slots, too.)"""
# ruff: noqa: F811 (fixtures that are imported)
import json
import shlex
import signal
import subprocess
import sys

import pytest

from liveness_sim import Client, machine
from loadcap import cli, core, run_cmd, run_wait, sandbox_queue, sandbox_server, sandbox_status, slots_cmd, system
from loadcap.core import ApiError, Core
from loadcap.db import DB
from test_run_nested import RUN, coordinator, leases, start, until  # noqa: F401 (fixtures)
from test_run_retry import run, runs, world  # noqa: F401
from test_sandbox_queue import heard, world as boxes  # noqa: F401


@pytest.fixture
def sim(tmp_path):
    with machine(tmp_path, relaunch=True) as s:
        yield s


def job(sim, *slots, **kw):
    """A client that wants 1 core, 1 GB and these slots; it has had two rounds to get them."""
    c = Client(sim, kw.pop("kind", "run"), slots=list(slots), **kw)
    sim.clients.append(c)
    ticks(sim)
    return c


def ticks(sim, n=2):
    for _ in range(n):
        sim.tick()


def lease(sim, c):
    return sim.core.db.one("SELECT * FROM leases WHERE job_id=? ORDER BY rowid DESC", (c.jid,))


def have(sim, *clients):
    return [lease(sim, c)["status"] == "granted" for c in clients]


def why(sim, c):
    return lease(sim, c)["reason"]


# --------------------------------------------------------------------------------------------- who gets one
def test_a_name_nobody_set_up_has_one_place(sim):
    a, b = job(sim, "simulator"), job(sim, "simulator")
    assert have(sim, a, b) == [True, False]
    assert why(sim, b) == "waiting for the slot simulator, held by 'run'"
    sim.w.kill(a.pid)
    ticks(sim)
    assert have(sim, b) == [True]


def test_a_busy_slot_needs_no_whole_job_records_to_tell_who_holds_it(sim):
    holder = job(sim, "simulator")
    waiting = [job(sim, "simulator") for _ in range(5)]
    sim.core.db.update("jobs", "id", holder.jid, {"label": "new label"})
    seen = []
    sim.core.db.conn.set_trace_callback(seen.append)
    try:
        sim.core.schedule()
    finally:
        sim.core.db.conn.set_trace_callback(None)
    assert all(why(sim, c) == "waiting for the slot simulator, held by 'new label'" for c in waiting)
    assert not any("SELECT * FROM jobs WHERE id=" in q for q in seen)


def test_places_and_values(sim):
    sim.core.update_settings({"slots": {"simulator": {"values": ["A", "B"]}, "db": {"places": 2}}})
    a, b, c = job(sim, "simulator", "db"), job(sim, "simulator"), job(sim, "simulator")
    assert [lease(sim, x)["slots"] for x in (a, b, c)] == [{"simulator": "A", "db": None}, {"simulator": "B"}, {"simulator": None}]
    assert have(sim, a, b, c) == [True, True, False] and why(sim, c).endswith("held by 'run' and 1 more")
    sim.w.kill(a.pid)
    ticks(sim)
    assert lease(sim, c)["slots"] == {"simulator": "A"}         # (the one that became free, not the one still in use)


@pytest.mark.parametrize("places, more", [(2, ", with 'first' ahead of it for the free place"),
                                          (3, ", with 'first' and others ahead of it for the 2 free places")])
def test_a_free_place_that_goes_to_a_job_ahead_is_explained(sim, places, more):
    """`loadcap slots` shows a free place, and the job waits all the same."""
    sim.core.update_settings({"slots": {"x": {"places": places}}, "max_cpu_cores": 2})
    job(sim, "x")
    ahead = [job(sim, "x", cores=2) for _ in range(places - 1)]         # (they wait for cores)
    sim.core.db.update("jobs", "id", ahead[0].jid, {"label": "first"})
    last = job(sim, "x")
    ticks(sim)
    assert why(sim, last) == "waiting for the slot x, held by 'run'" + more


def test_all_at_once_or_nothing(sim):
    """One that waits for two slots holds neither."""
    a, b = job(sim, "x"), job(sim, "x", "y")
    assert have(sim, a, b) == [True, False]
    assert sim.core.slots_view()["slots"][1]["held_by"] == []
    # y is free, but b is next in line for it: jobs that need only y can't keep it away for ever
    c = job(sim, "y")
    assert have(sim, c) == [False] and why(sim, c) == "waiting for the slot y, with 'run' ahead of it in the queue"
    sim.w.kill(a.pid)
    ticks(sim)
    assert have(sim, b, c) == [True, False]


def test_who_lacks_a_slot_holds_up_nobody_else(sim):
    a, b, c = job(sim, "x"), job(sim, "x"), job(sim)
    assert have(sim, a, b, c) == [True, False, True]
    big = job(sim, cores=8)         # this one waits for cores: it does hold up the queue, as ever
    d = job(sim)
    assert have(sim, big, d) == [False, False]


def test_who_lacks_a_slot_does_not_stop_the_clocks_of_the_one_that_holds_up_the_queue(sim):
    """alone.py and fit_guess count how long a lease has been the first that cannot start."""
    waits = Client(sim, "run", slots=["x"], prio=1, cores=8, ram=11.0, guessed=["cpu_cores"])
    sim.core.request_pause(waits.jid)
    big = Client(sim, "run", ram=10.5, guessed=["cpu_cores"])
    sim.clients += [waits, big]
    since = sim.core._guess_first[big.lid]
    ticks(sim, 5)
    assert have(sim, waits, big) == [False, False] and sim.core._guess_first[big.lid] == since
    ticks(sim, 20)
    assert have(sim, waits, big) == [False, True]


def test_the_reason_is_kept_up_to_date_behind_a_job_that_holds_up_the_queue(sim):
    a, b = job(sim, "x"), job(sim, "x", prio=3)
    big = job(sim, cores=8)
    assert "held by" in why(sim, b)
    keep = job(sim, prio=1)
    sim.w.kill(a.pid)
    ticks(sim)
    assert have(sim, keep, big, b) == [True, False, False] and why(sim, b) == "waiting"


def test_the_waiting_line_names_the_holder_and_not_the_biggest_job(sim):
    a, _big, b = job(sim, "x"), job(sim, ram=4.0), job(sim, "x")
    row = next(l for l in sim.core.explain_waits(sim.core.db.q("SELECT * FROM leases")) if l["job_id"] == b.jid)
    assert [h["job_id"] for h in row["held_by"]] == [a.jid]
    row["held_by"][0]["since"] = 1000
    assert run_wait.describe(dict(row, waiting_since=1080), 1090) == (
        "loadcap run: queued for 10 s, number 1 in the queue (waiting for the slot x, held by 'run'); 'run' has held it for 1 min")


# --------------------------------------------------------------------------------------------- when it is free again
def test_a_paused_job_keeps_it_and_a_stopped_one_does_not(sim):
    a, b = job(sim, "x"), job(sim, "x")
    sim.core.request_pause(a.jid)
    ticks(sim, 5)
    assert a.proc.stopped == "us" and have(sim, a, b) == [True, False]
    assert why(sim, b) == "waiting for the slot x, held by 'run' (paused)"
    sim.core.request_stop(a.jid)
    ticks(sim, 5)
    assert not a.proc.alive and have(sim, a, b) == [False, True]


def test_a_job_paused_before_it_started_holds_nothing(sim):
    a, b, c = job(sim, "x"), job(sim, "x"), job(sim, "x")
    sim.core.request_pause(b.jid)
    sim.w.kill(a.pid)
    ticks(sim)
    assert have(sim, b, c) == [False, True] and why(sim, b).startswith("paused; `loadcap resume ")
    sim.core.request_resume(b.jid)
    ticks(sim)
    assert why(sim, b).startswith("waiting for the slot x, held by")
    sim.w.kill(c.pid)
    ticks(sim)
    assert have(sim, b) == [True]


def test_a_killed_loadcap_run_keeps_it_while_its_command_runs(sim):
    a, b = job(sim, "x"), job(sim, "x")
    a.gone = True
    sim.w.wrappers.discard(a.wrapper)
    ticks(sim, 100)
    assert a.proc.alive and have(sim, a, b) == [True, False]
    sim.w.kill(a.pid)
    ticks(sim, 60)
    assert have(sim, b) == [True]


@pytest.mark.parametrize("what", ["sleep", "restart", "crash"])
def test_sleep_and_a_restart_change_nothing(sim, what):
    sim.core.update_settings({"slots": {"x": {"values": ["A"]}}})
    a, b = job(sim, "x"), job(sim, "x")
    sim.op(what, 0.5, 0.1, 0)
    ticks(sim, 3)
    assert have(sim, a, b) == [True, False] and lease(sim, a)["slots"] == {"x": "A"}


def test_a_relaunched_job_asks_for_it_again(sim, monkeypatch):
    sim.core.update_settings({"slots": {"x": {"values": ["A", "B"]}}})
    a = job(sim, "x", kind="train")
    sim.core.request_stop(a.jid)
    ticks(sim, 5)
    assert not a.proc.alive and have(sim, a) == [False]
    b = job(sim, "x")
    env = {}
    launch = core.relaunch.subprocess.Popen
    monkeypatch.setattr(core.relaunch.subprocess, "Popen", staticmethod(lambda cmd, **kw: env.update(kw["env"]) or launch(cmd, **kw)))
    sim.core.request_resume(a.jid)
    ticks(sim)
    assert lease(sim, b)["slots"] == {"x": "A"} and lease(sim, a)["slots"] == {"x": "B"} == {"x": env["LOADCAP_SLOT_X"]}


def test_fewer_places_end_nothing(sim):
    sim.core.update_settings({"slots": {"x": {"places": 2}}})
    a, b, c = job(sim, "x"), job(sim, "x"), job(sim, "x")
    sim.core.update_settings({"slots": {"x": None}})
    sim.w.kill(a.pid)
    ticks(sim)
    assert have(sim, b, c) == [True, False]
    sim.core.update_settings({"slots": {"x": {"places": 2}}})       # (and a change is seen at once)
    assert have(sim, c) == [True]


# --------------------------------------------------------------------------------------------- asking and setting
@pytest.fixture
def quiet(tmp_path):
    c = Core(DB(str(tmp_path / "s.db")))
    yield c
    c.db.conn.close()
    c.rdb.conn.close()


@pytest.mark.parametrize("bad", ["x", ["X"], ["-x"], ["x" * 33], ["x\n"], [1], ["a", "b", "c", "d", "e"], {"x": 1}])
def test_a_wrong_request_is_refused(quiet, bad):
    sid = quiet.register_session({"name": "s"})["session_id"]
    with pytest.raises(ApiError) as e:
        quiet.request_lease({"session_id": sid, "slots": bad})
    assert e.value.status == 400 and quiet.queue() == []


@pytest.mark.parametrize("bad", [[], {"X": {"places": 1}}, {"x": 2}, {"x": {}}, {"x": {"places": 0}}, {"x": {"places": True}},
                                 {"x": {"places": "2"}}, {"x": {"places": 1.0}}, {"x": {"values": []}}, {"x": {"values": ["a", "a"]}},
                                 {"x": {"values": ["a,b"]}}, {"x": {"values": ["a\x1b"]}}, {"x": {"values": [1]}},
                                 {"x": {"places": 1, "values": ["a"]}}, {"x": {"place": 1}}])
def test_a_wrong_setting_is_refused(quiet, bad):
    quiet.update_settings({"slots": {"ok": {"places": 3}}})
    with pytest.raises(ApiError) as e:
        quiet.update_settings({"slots": bad})
    assert e.value.status == 400 and quiet.settings()["slots"] == {"ok": {"places": 3}}


def test_settings_are_merged_by_name_and_only_private_events_tell(quiet):
    quiet.update_settings({"slots": {"a": {"places": 3}}})
    quiet.update_settings({"slots": {"b": {"values": ["1"]}}})
    assert quiet.update_settings({"slots": {"a": None}})["slots"] == {"b": {"values": ["1"]}}
    assert all(e["private"] for e in quiet.db.q("SELECT * FROM events"))
    assert core.settings_table.defaults()["slots"] == {}


def test_nothing_of_it_is_published(sim):
    sim.core.update_settings({"slots": {"secret-port": {"values": ["4711"]}}})
    a, b = job(sim, "secret-port"), job(sim, "secret-port")
    assert have(sim, a, b) == [True, False]
    out = json.dumps(sim.core.public_snapshot())
    assert "secret-port" not in out and "4711" not in out and a.jid in out


def test_the_dry_run(sim):
    job(sim, "x"), job(sim, "x")
    ask = lambda **kw: sim.core.check_lease(dict({"cpu_cores": 1, "ram_gb": 1}, **kw))      # noqa: E731
    assert ask()["status"] == "granted"             # (the one that waits for x is ahead of it, and not in its way)
    r = ask(slots="x")
    assert (r["status"], r["slots"]) == ("queued", ["x"]) and r["reason"].startswith("waiting for the slot x, held by 'run'")
    assert ask(slots="y")["status"] == "granted"


# --------------------------------------------------------------------------------------------- loadcap run
def test_run_waits_says_why_and_passes_the_value_on(coordinator, start):
    coordinator.api("/settings", "PUT", {"slots": {"sim-ulator": {"values": ["UDID1"]}}, "max_cpu_cores": 0})
    try:
        show = 'echo "[$LOADCAP_SLOT_SIM_ULATOR] [$LOADCAP_SLOT_OLD]"'
        a = start("--cpu", "0", "--ram", "0.1", "--label", "ios tests", "--slot", "sim-ulator", "--", "sleep", "300")
        until(lambda: [l for l in leases(coordinator, "granted") if coordinator.api("/jobs/" + l["job_id"])["pid"]], "the first job")
        b = start("--cpu", "0", "--ram", "0.1", "--slot", "sim-ulator", "--slot", "sim-ulator", "--", "sh", "-c", show, LOADCAP_SLOT_OLD="1")
        until(lambda: leases(coordinator, "queued"), "the second one")
        env = coordinator.env()
        text = subprocess.run(RUN[:-1] + ["status"], env=env, stdout=subprocess.PIPE, universal_newlines=True).stdout
        reason = "waiting for the slot sim-ulator, held by 'ios tests'"
        assert "[holds the slot sim-ulator=UDID1]" in text and "[number 1 in the queue, %s]" % reason in text
        rows = json.loads(subprocess.run(RUN[:-1] + ["status", "--json"], env=env, stdout=subprocess.PIPE).stdout.decode())["jobs"]
        assert [j["reason"] for j in rows if j["state"] == "queued"] == [reason]
        text = subprocess.run(RUN[:-1] + ["slots"], env=env, stdout=subprocess.PIPE, universal_newlines=True).stdout
        assert "sim-ulator: 1 of 1 place taken (values: UDID1)\n  held by 'ios tests' with UDID1  j_" in text and ", running, for " in text and "  waiting: 'sh -c" in text
        a.send_signal(signal.SIGTERM)
        out, err = b.communicate(timeout=45)
        assert out == "[UDID1] []\n" and "(%s); 'ios tests' has held it for " % reason in err
        assert "loadcap run: got sim-ulator=UDID1" in err
    finally:
        coordinator.api("/settings", "PUT", {"slots": {"sim-ulator": None}, "max_cpu_cores": 2})


def test_inside_a_job_that_holds_it_or_not(start):
    inner = lambda *names: shlex.join(RUN + ["-q"] + [x for n in names for x in ("--slot", n)] + ["--", "echo", "ran"])      # noqa: E731
    p = start("-q", "--cpu", "1", "--ram", "0.1", "--slot", "db", "--", "sh", "-c", inner("db") + "; " + inner("db", "x"))
    out, err = p.communicate(timeout=45)
    assert out == "ran\n" and p.returncode == 69
    assert "doesn't hold the slot x" in err and "loadcap run --slot db --slot x -- ..." in err and "NOT started" in err


NOT = "the command was NOT started. Leave out --slot x to run it all the same"
START = "the command was NOT started. Run `loadcap start`, then the same command again. Leave out --slot x to run it all the same"


def test_without_a_coordinator_it_does_not_start(world, run, runs, monkeypatch):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(sandbox_queue, "connect", lambda: None)
    rc, ran, err = run("--slot", "x", "-q")
    assert (rc, ran) == (69, 0) and "--slot x can't be confirmed without the coordinator" in err and START in err
    monkeypatch.setenv("GITHUB_ACTIONS", "true")        # (the runner would end that coordinator with the job)
    assert "Run `loadcap start`" not in run("--slot", "x", "-q")[2]
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert run("-q")[:2] == (5, 1)          # (any other command does)
    runs[0] = 0                             # (world counts the calls of its own ensure_up)


def test_a_coordinator_that_goes_away_while_it_waits(world, run):
    world.at = [(10, world.down), (75, world.up)]
    rc, ran, err = run("--slot", "x")
    assert (rc, ran) == (69, 0) and START in err and "then loadcap gives up (--slot x)" in err


def test_an_older_coordinator_that_ignores_it(world, run, monkeypatch):
    real = world.core.request_lease
    monkeypatch.setattr(world.core, "request_lease", lambda b: {k: v for k, v in real(
        {k: v for k, v in b.items() if k != "slots"}).items() if k != "slots"})
    rc, ran, err = run("--slot", "x", "-q")
    assert (rc, ran) == (69, 0) and world.t == 0 and "an older version" in err and NOT in err      # (said at once, not after the wait)
    j, = world.mine()
    assert (j["state"], j["end_reason"]) == ("finished", "cancelled") and world.core.queue() == []
    assert run("-q", "--max-wait", "1")[0].code == 75       # (without --slot it waits as ever)


def test_an_older_coordinator_that_takes_over_while_it_waits(world, run, monkeypatch):
    look, column = run_cmd.Run.look, json.dumps({"x": None})        # (0.5.0 passes on the column as it is)
    monkeypatch.setattr(run_cmd.Run, "look", lambda self, waiting: (r := look(self, waiting)) and dict(r, slots=column))
    world.at = [(20, world.free)]
    rc, ran, err = run("--slot", "x", "-q")
    assert (rc, ran) == (69, 0) and "--slot x can't be confirmed by the coordinator that runs, an older version" in err


@pytest.mark.parametrize("args", [["--slot", "Bad Name"], ["--slot", "a", "--slot", "b", "--slot", "c", "--slot", "d", "--slot", "e"]])
def test_wrong_options(args):
    with pytest.raises(SystemExit) as e:
        cli.main(["run"] + args + ["--", "true"])
    assert e.value.code == 2


def test_slots_json(coordinator, monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: coordinator.api(path, method, body))
    for settings in ({}, {"db": {"places": 2}}):
        if settings:
            coordinator.api("/settings", "PUT", {"slots": settings})
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["slots", "--json"])
        assert exit_info.value.code == 0
        rows = coordinator.api("/slots")["slots"]
        assert len(rows) == len(settings)
        assert json.loads(capsys.readouterr().out) == {"schema": 1, "slots": rows}


def test_set_and_remove(coordinator, monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: coordinator.api(path, method, body))
    for args, code, says in (
            (["set", "db", "2"], 0, "db has 2 places"), (["set", "db", "--values", "a, b,c"], 0, "db has 3 places: a, b, c"),
            ([], 0, "db: 0 of 3 places taken (values: a, b, c)"), (["remove", "typo"], 1, "no settings for the slot typo: nothing changed. Set up: db"),
            (["remove", "db"], 0, "db has 1 place again"), ([], 0, "no slots are set up or in use"),
            (["set", "db"], 2, "usage:"), (["set", "db", "2", "--values", "a"], 2, "usage:"), (["set", "DB", "1"], 2, "usage:")):
        with pytest.raises(SystemExit) as e:
            cli.main(["slots"] + args)
        out = capsys.readouterr()
        assert e.value.code == code and (out.err if code else out.out).startswith(says), args


def test_set_and_remove_undo(coordinator, monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: coordinator.api(path, method, body))

    def call(*args):
        with pytest.raises(SystemExit) as e:
            cli.main(["slots"] + list(args))
        return e.value.code, capsys.readouterr()

    try:
        # Clear any leftover slots before testing.
        for name in list(coordinator.api("/settings").get("slots") or {}):
            coordinator.api("/settings", "PUT", {"slots": {name: None}})
        assert coordinator.api("/settings")["slots"] == {}

        cases = [
            ({}, ["set", "simulator", "2"], 0, "simulator has 2 places", "Undo: loadcap slots remove simulator"),
            ({"simulator": {"places": 2}}, ["set", "simulator", "2"], 0, "simulator has 2 places", None),
            ({"simulator": {"places": 2}}, ["set", "simulator", "--values", "A,B"], 0, "simulator has 2 places: A, B",
             "Undo: loadcap slots set simulator 2"),
            ({"simulator": {"values": ["A", "B"]}}, ["set", "simulator", "--values", "A,B"], 0,
             "simulator has 2 places: A, B", None),
            ({"simulator": {"values": ["A", "B"]}}, ["set", "simulator", "--values", "A, B"], 0,
             "simulator has 2 places: A, B", None),
            ({"simulator": {"values": ["A", "B"]}}, ["set", "simulator", "1"], 0, "simulator has 1 place",
             "Undo: loadcap slots set simulator --values A,B"),
            ({"simulator": {"values": ["A", "B"]}}, ["remove", "simulator"], 0, "simulator has 1 place again",
             "Undo: loadcap slots set simulator --values A,B"),
            ({"simulator": {"places": 2}}, ["remove", "simulator"], 0, "simulator has 1 place again",
             "Undo: loadcap slots set simulator 2"),
            ({}, ["remove", "simulator"], 1, "no settings for the slot simulator: nothing changed. No slot is set up", None),
        ]

        for before, args, code, first_line, undo in cases:
            cur = coordinator.api("/settings")["slots"]
            patch = {n: None for n in set(cur) - set(before)}
            patch.update(before)
            if patch:
                coordinator.api("/settings", "PUT", {"slots": patch})
            assert coordinator.api("/settings")["slots"] == before

            rc, out = call(*args)
            assert rc == code, (before, args, out)
            if code:
                assert out.err.splitlines() == [first_line] and "Undo:" not in out.out + out.err
                continue
            lines = out.out.splitlines()
            expected = [first_line] + ([undo] if undo else [])
            assert lines == expected, (before, args, lines)
            if undo:
                # Round-trip non-space Undo line via shlex.split and confirm state matches `before`.
                parts = shlex.split(undo[6:])
                assert parts[:2] == ["loadcap", "slots"]
                undo_rc, _ = call(*parts[2:])
                assert undo_rc == 0 and coordinator.api("/settings")["slots"] == before

        # Plain `loadcap slots` output is unchanged (no Undo line).
        coordinator.api("/settings", "PUT", {"slots": {"simulator": {"values": ["A", "B"]}}})
        rc, out = call()
        assert rc == 0 and out.out.splitlines() == ["simulator: 0 of 2 places taken (values: A, B)"]

        # Values with spaces use shell quoting via system.command_line and round-trip via system.split_line.
        spaced = {"simulator": {"values": ["iPhone 16", "iPhone 15"]}}
        coordinator.api("/settings", "PUT", {"slots": spaced})
        rc, out = call("set", "simulator", "1")
        undo_cmd = system.command_line(["loadcap", "slots", "set", "simulator", "--values", "iPhone 16,iPhone 15"])
        assert rc == 0 and out.out.splitlines() == ["simulator has 1 place", "Undo: " + undo_cmd]
        assert ("\"iPhone 16,iPhone 15\"" if system.WINDOWS else "'iPhone 16,iPhone 15'") in undo_cmd
        parts = system.split_line(undo_cmd)
        assert parts[0] == "loadcap" and parts[1] == "slots"
        assert call(*parts[2:])[0] == 0 and coordinator.api("/settings")["slots"] == spaced

        # Older coordinator whose GET /settings omits "slots" prints no Undo line.
        real_api = lambda method, path, body=None: coordinator.api(path, method, body)      # noqa: E731
        monkeypatch.setattr(cli, "api", lambda method, path, body=None:
                            {k: v for k, v in real_api(method, path, body).items() if k != "slots"}
                            if (method, path) == ("GET", "/settings") else real_api(method, path, body))
        coordinator.api("/settings", "PUT", {"slots": {"simulator": None}})
        rc, out = call("set", "simulator", "2")
        assert rc == 0 and out.out.splitlines() == ["simulator has 2 places"]
    finally:
        monkeypatch.setattr(cli, "api", lambda method, path, body=None: coordinator.api(path, method, body))
        coordinator.api("/settings", "PUT", {"slots": {"simulator": None}})


def test_undo_with_a_value_that_looks_like_an_option():
    words = system.split_line(slots_cmd._undo("x", {"values": ["-a", "b"]}))
    assert cli.build_parser().parse_args(words[1:]).values == "-a,b"


# --------------------------------------------------------------------------------------------- Codex's sandbox
def test_in_a_sandbox(boxes):
    boxes.core.update_settings({"slots": {"x": {"values": ["A"]}}})
    sid = boxes.core.register_session({"name": "s"})["session_id"]
    jid = boxes.core.create_job({"session_id": sid, "label": "npm run secret"})["job_id"]
    lid = boxes.core.request_lease({"session_id": sid, "job_id": jid, "slots": ["x"]})["lease_id"]
    p = boxes.run("--cpu", "1", "--ram", "0.1", "--slot", "x", "--", "sh", "-c", "echo got $LOADCAP_SLOT_X")
    boxes.until(lambda: any(l["slots"] == {"x": None} for l in boxes.core.queue()), "it waits for the slot")
    mine = boxes.core.queue()[0]["job_id"]
    shown = sandbox_status.view(boxes.core, {mine: False})
    assert "waiting for the slot x" in [j["reason"] for j in shown["jobs"]] and "held by" not in json.dumps(shown)
    boxes.until(lambda: "waiting for the slot x, held by 'npm run secret'" in heard(p), "it says so")
    boxes.core.release_lease(lid)
    boxes.until(lambda: p.poll() is not None, "it runs")
    assert "got A" in p.communicate()[0]


def test_in_a_sandbox_with_an_older_coordinator(boxes, monkeypatch):
    monkeypatch.setattr(sandbox_server, "CAN", [c for c in sandbox_server.CAN if c != "slots"])
    p = boxes.run("--cpu", "1", "--ram", "0.1", "--slot", "x", "--", "echo", "ran")
    boxes.until(lambda: p.poll() is not None, "it gives up")
    out, err = p.communicate()
    assert (p.returncode, out) == (69, "") and NOT in err
    boxes.until(lambda: not boxes.held(), "its lease is gone")


@pytest.mark.parametrize("slots,ok", [(["x"], True), ([], True), (["X"], False), (["a"] * 5, False), ("x", False), ([1], False)])
def test_what_a_sandboxed_process_may_ask_for(slots, ok):
    msg = {"op": "lease", "q": 3, "cpu": 1, "ram": 1, "gpu": False, "vram": 0, "est": 10, "guessed": [], "slots": slots}
    assert sandbox_queue.valid(msg) is ok
    longest = dict(msg, slots=["x" * 32] * slots_cmd.MOST, guessed=["cpu_cores", "ram_gb"], cpu=1234.123456789012, ram=1234.123456789012)
    assert sandbox_queue.encode(1, 3, longest)


def test_an_inner_run_in_a_sandbox_knows_the_slots_around_it(boxes):
    inner = shlex.join([sys.executable, "-c", "from loadcap.cli import main; main()", "run", "-q", "--slot", "x", "--", "echo", "inner"])      # (PYTHONPATH is there)
    p = boxes.run("--cpu", "1", "--ram", "0.1", "--slot", "x", "--", "sh", "-c", inner)
    boxes.until(lambda: p.poll() is not None, "it runs")
    assert "inner" in p.communicate()[0]


def test_a_false_coordinator_names_no_other_slots_and_no_control_characters():
    """While loadcap is off, a program of another user can answer on its port."""
    given = {"sim": "\x1b]0;x\x07", "path": "/tmp/x", "port-3000": "3000", "db": None}
    assert slots_cmd.taken(given, ["sim", "port-3000", "db"]) == {"sim": None, "port-3000": "3000", "db": None}
    assert slots_cmd.taken(None, ["sim"]) == slots_cmd.taken("text", []) == {}
    import io
    import urllib.error
    from loadcap import run_retry
    error = urllib.error.HTTPError("", 400, "", {}, io.BytesIO(b'{"error": "no\\u001b[2J\\nmore"}'))
    assert run_retry.http_error_text(error) == "no [2J\nmore"
