"""Between the grant of a lease and the start of the command: whatever happens in that moment, nobody else gets what the
command is about to use, and nothing starts without it."""
# ruff: noqa: F811 (fixtures that are imported)
import os
import signal
import subprocess
import urllib.error

import pytest

from loadcap import process_id, run_endings, run_nested, run_wait, run_workers, service
from loadcap.core.config import ENDED_UNSEEN
from made_up import ask as run_asks, coordinator, lease
from real_runs import gone, until
from test_paused_in_queue import WAITER, core  # noqa: F401 (core is a fixture)
from test_run_retry import http_error, run, runs, world  # noqa: F401 (fixtures)
from test_sandbox_queue import world as boxes  # noqa: F401


@pytest.fixture(autouse=True)
def waiters(monkeypatch):
    """The `loadcap run` processes that are there (made up, by number)."""
    there = set(range(1, 10))
    monkeypatch.setattr("loadcap.core.jobs.waiter_known", lambda w: (w["pid"], w["birth"]) if w else (None, None))
    monkeypatch.setattr("loadcap.core.jobs.waiter_gone", lambda pid, birth: pid not in there if pid < 10 else
                        pid != os.getpid() and process_id.is_gone(pid, birth))
    return there


def ask(c, waiter=None, claims=True, slots=("sim",)):
    """A `loadcap run --slot sim`. claims=None: an older one. -> (job id, lease id)"""
    who = dict(WAITER, pid=waiter or WAITER["pid"])
    jid, got = run_asks(c, job={"waiter": who, **({"claims": True} if claims else {})}, slots=list(slots))
    return jid, got["lease_id"]


def holds(c, *jobs):
    return [lease(c, lid)["status"] == "granted" for _, lid in jobs]


@pytest.fixture
def started():
    """Start a real command and report it, as `loadcap run` does."""
    procs = []

    def go(c, jid):
        p = subprocess.Popen(["sleep", "60"], start_new_session=True)
        procs.append(p)
        c.progress(jid, {"pid": p.pid, "self_pid": True, "self_pgid": True, "step": 0})
        return p
    yield go
    for p in procs:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


# ------------------------------------------------------------------------------------------- `loadcap run`
def one_place(world):
    """Another job asks for the slot `sim`. -> its lease id"""
    sid = world.core.register_session({"name": "second"})["session_id"]
    return world.core.request_lease({"session_id": sid, "cpu_cores": 1, "ram_gb": 1, "slots": ["sim"]})["lease_id"]


def test_paused_after_its_last_look_its_slot_is_still_its_own(world, run, monkeypatch):
    world.free()
    seen, apply = [], run_workers.Workers.apply

    def right_before_the_start(self, env):
        job = world.mine()[0]
        world.core.request_pause(job["id"])
        second = one_place(world)
        seen.append([lease(world.core, second)["status"], env["LOADCAP_JOB_ID"] == job["id"]])
        return apply(self, env)
    monkeypatch.setattr(run_workers.Workers, "apply", right_before_the_start)
    assert run("--slot", "sim")[:2] == (5, 1) and seen == [["queued", True]]


def test_resumed_after_its_slot_went_to_another_it_waits_again(world, run):
    world.free()
    request, second = world.core.request_lease, []

    def pause_before_reply(body):
        world.core.request_lease = request
        reply = request(body)
        world.core.request_pause(body["job_id"])
        second.append(one_place(world))
        assert lease(world.core, second[0])["status"] == "granted"
        return reply
    world.core.request_lease = pause_before_reply
    world.at = [(10, lambda: world.core.request_resume(world.mine()[0]["id"])),
                (30, lambda: world.core.release_lease(second[0]))]
    assert run("--slot", "sim")[:2] == (5, 1) and world.t >= 30


def test_it_gets_the_value_that_it_holds_when_it_starts(world, run, monkeypatch):
    world.free()
    world.core.update_settings({"slots": {"sim": {"values": ["A", "B"]}}})
    request, seen, apply = world.core.request_lease, [], run_workers.Workers.apply

    def paused_and_resumed(body):
        world.core.request_lease = request
        reply = request(body)
        assert reply["slots"] == {"sim": "A"}
        world.core.request_pause(body["job_id"])
        one_place(world)
        world.core.request_resume(body["job_id"])
        return reply
    world.core.request_lease = paused_and_resumed
    monkeypatch.setattr(run_workers.Workers, "apply", lambda self, env: seen.append(env["LOADCAP_SLOT_SIM"]) or apply(self, env))
    assert run("--slot", "sim")[:2] == (5, 1) and seen == ["B"]


@pytest.mark.parametrize("code", [404, 405])
def test_an_older_coordinator_is_asked_as_before(world, run, code):
    world.free()
    world.fail = lambda method, path: http_error(code) if path.endswith("/claim") else None
    assert run()[:2] == (5, 1) and world.t == 0


def test_a_coordinator_that_is_away_right_before_the_start(world, run):
    world.free()
    away = urllib.error.URLError("away")
    world.fail = lambda method, path: away if path.endswith("/claim") and world.t < 20 else None
    rc, ran, err = run("--slot", "sim")
    assert (rc, ran) == (5, 1) and 20 <= world.t < 30 and "directly" not in err.replace("runs directly", "")
    world.t, world.fail = 0.0, lambda method, path: away if world.log[-1][1].endswith("/claim") or world.t else None
    rc, ran, err = run("--slot", "sim")         # (it can't be known whether it still holds the slot)
    assert (rc, ran) == (69, 1) and "NOT started" in err


def test_a_coordinator_that_has_forgotten_the_job(world, run):
    world.free()
    request = world.core.request_lease

    def forgotten(body):
        reply = request(body)
        world.new_core("b")
        world.free()
        return reply
    world.core.request_lease = forgotten
    assert run()[:2] == (5, 1)
    assert [j["end_reason"] for j in world.mine()] == ["failed"]        # (it is a job of the new one, with a lease)


# ------------------------------------------------------------------------------------------- the core
def test_a_claim_is_only_for_who_holds_a_lease(core):
    a, b = ask(core), ask(core)
    assert core.claim(b[0])["claimed"] is False
    core.request_pause(a[0])
    assert core.claim(a[0])["claimed"] is False and holds(core, a, b) == [False, True]
    assert core.claim(b[0])["slots"] == {"sim": None} and core.claim(b[0])["claimed"] is True       # (asked twice: the same)
    core.request_resume(a[0])
    assert core.claim(a[0])["claimed"] is False
    core.request_stop(a[0])
    assert core.claim(a[0])["over"] is True


@pytest.mark.parametrize("claims", [True, None])
@pytest.mark.parametrize("how, state", [("request_pause", "paused"), ("request_stop", "finished"), ("cancel", "finished")])
def test_what_the_user_asks_for_while_the_command_starts(core, started, how, state, claims):
    a, b = ask(core, claims=claims), ask(core)
    if claims:
        assert core.claim(a[0])["claimed"] is True          # (an older one doesn't say when it starts: any time from the grant on)
    getattr(core, how)(a[0])
    assert core.job(a[0])["state"] == state and holds(core, a, b) == [True, False]
    p = started(core, a[0])
    assert holds(core, a, b) == [True, False]
    if how == "request_pause":
        assert a[0] in core._frozen
        core.request_resume(a[0])
        assert p.poll() is None
        return
    p.wait(10)                                              # (the command is ended at once...)
    core._stops_tick(False)
    core.check_jobs()
    j = core.job(a[0])
    assert (j["state"], bool(j["exited"])) == (state, True) and holds(core, a, b) == [False, True]      # (...and then its place is free)
    assert j["end_reason"] == {"request_stop": "stopped", "cancel": "cancelled"}[how]


@pytest.mark.parametrize("claims", [True, None])
@pytest.mark.parametrize("how", ["request_pause", "request_stop", "cancel", None])
def test_one_that_does_not_start_gives_its_place_back(core, waiters, how, claims):
    def killed(jid):
        waiters.discard(5)
        for _ in range(2):
            core.check_jobs()

    def says_so(jid):
        core.report_state(jid, {"state": "finished", "exited": True, "end_reason": "cancelled"})
    for end in (killed, says_so):
        a, b = ask(core, waiter=5, claims=claims), ask(core)
        if claims:
            core.claim(a[0])
        if how:
            getattr(core, how)(a[0])
        core.end_session(core.job(a[0])["session_id"])
        core.reap()
        assert holds(core, a, b) == [True, False]
        end(a[0])
        assert holds(core, a, b) == [False, True]
        waiters.add(5)
        core.cancel(b[0])
        core.report_state(b[0], {"state": "finished", "exited": True})


@pytest.fixture
def unheard(monkeypatch, tmp_path):
    """Start a real command as `loadcap run` does, whose word about it doesn't arrive: only the file is there."""
    where, procs, killed = run_endings.folder(os.path.join(service.home(), "run"), service.port()), [], set()
    os.makedirs(service.home(), exist_ok=True)
    monkeypatch.setattr("loadcap.core.jobs.ENDINGS_DIR", where)
    monkeypatch.setattr("loadcap.core.held.ENDINGS_DIR", where)
    monkeypatch.setattr("loadcap.core.jobs.waiter_gone", lambda pid, birth: pid in killed if pid == 5 else
                        pid != os.getpid() and process_id.is_gone(pid, birth))

    def go(jid):
        p = subprocess.Popen(["sleep", "60"], start_new_session=True)
        procs.append(p)
        assert run_endings.begun(jid, p.pid)
        killed.add(5)                   # (its `loadcap run`)
        return p
    yield go
    for p in procs:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def looks(c):
    for _ in range(2):
        c.check_jobs()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("how", [None, "request_pause", "request_stop", "cancel"])
def test_killed_before_its_word_about_the_command_arrived(core, unheard, how, restart):
    """The coordinator was away for a while, say, and `loadcap run` was killed (kill -9) meanwhile. The command runs on in its slot."""
    a, b = ask(core, waiter=5), ask(core)
    core.claim(a[0])
    p = unheard(a[0])
    if how:
        getattr(core, how)(a[0])
    if restart:
        core = coordinator(core.db.path)
        core.on_startup()
    core.check_jobs()
    assert holds(core, a, b) == [True, False]
    core.check_jobs()
    assert core.job(a[0])["pid"] == p.pid
    if how in ("request_stop", "cancel"):
        p.wait(10)                                      # (it is ended now, as was asked for)
    else:
        assert holds(core, a, b) == [True, False] and (a[0] in core._frozen) == (how is not None)
        p.kill()
        p.wait()
    looks(core)
    j = core.job(a[0])
    assert holds(core, a, b) == [False, True] and (j["state"], j["end_reason"], j["reason"]) == {
        "request_stop": ("finished", "stopped", None), "cancel": ("finished", "cancelled", None)}.get(how, ("finished", "unknown", ENDED_UNSEEN))


def test_nobody_waits_for_a_command_found_like_that(core, unheard, monkeypatch):
    a = ask(core, waiter=5)
    core.claim(a[0])
    unheard(a[0])
    monkeypatch.setattr("loadcap.core.unwaited.waiter_gone", lambda pid, birth: pid == 5)
    looks(core)
    looks(core)
    assert core.unwaited == {a[0]: run_wait.RUN}


def test_killed_and_its_command_has_ended_too(core, unheard):
    a, b = ask(core, waiter=5), ask(core)
    core.claim(a[0])
    p = unheard(a[0])
    p.kill()
    p.wait()
    looks(core)
    assert holds(core, a, b) == [False, True] and core.job(a[0])["end_reason"] == "unknown"     # (not: it was never started)
    assert run_endings.running(run_endings.folder(os.path.join(service.home(), "run"), service.port()), a[0]) is None


def test_loadcap_run_leaves_word_of_the_command_until_it_is_heard(world, run, monkeypatch):
    """(the requests of its threads get no answer here)"""
    world.free()
    seen, tell = [], run_endings.tell

    def at_the_end(api, jid, body, pid=None, session=None):
        where = run_endings.folder(os.path.join(service.home(), "run"), service.port())
        seen.append((run_endings.running(where, jid) or [None])[0] == pid)
        answer = tell(api, jid, body, pid, session)
        seen.append(run_endings.running(where, jid))
        return answer
    os.makedirs(service.home(), exist_ok=True)
    monkeypatch.setattr(run_endings, "tell", at_the_end)
    assert run()[:2] == (5, 1) and seen == [True, None]


def test_nothing_is_said_of_a_cpu_limit_before_the_command_runs(core, started):
    """While it waited nobody could hold it: said after the start, a `loadcap run --max-cpu` inside it would be refused."""
    a = ask(core)
    core.db.update("jobs", "id", a[0], {"max_cpu": 2})
    core.limits_tick()
    core.claim(a[0])
    started(core, a[0])
    assert run_nested.cpu_limit(core.job_view(core.job(a[0]))) == 2


def test_a_restart_in_that_moment(core, started):
    a, b = ask(core), ask(core)
    core.claim(a[0])
    core.request_pause(a[0])
    again = coordinator(core.db.path)
    again.on_startup()
    again.schedule()
    assert holds(again, a, b) == [True, False]
    started(again, a[0])
    assert holds(again, a, b) == [True, False] and a[0] in again._frozen
    again.request_resume(a[0])


def test_a_stopped_one_is_not_relaunched_while_it_may_still_start(core, monkeypatch, tmp_path):
    monkeypatch.setattr("loadcap.core.jobs.ALLOW_RELAUNCH", True)
    launched = []
    monkeypatch.setattr(core, "launch_mac_job", lambda j: launched.append(j["id"]) or (True, ""))
    a = ask(core)
    core.db.update("jobs", "id", a[0], {"resume_cmd": "true", "cwd": str(tmp_path)})
    core.claim(a[0])
    core.request_stop(a[0])
    core.request_resume(a[0])
    assert not launched and core.job(a[0])["state"] == "resuming"


def test_nobody_else_can_give_that_lease_back(core):
    a = ask(core)
    core.claim(a[0])
    with pytest.raises(Exception) as e:
        core.give_back_lease(a[1])
    assert e.value.status == 409


# ------------------------------------------------------------------------------------------- Codex's sandbox
JOIN = """
    c.call('hello', 20, v=sq.VERSION, n=c.nonce)
    c.call('job', 20, name='x', label='y', priority=2%s)
    c.call('lease', 20, cpu=1, ram=0.1, gpu=False, vram=0, est=10, guessed=[], slots=['sim'])
"""


def second(boxes):
    sid = boxes.core.register_session({"name": "s"})["session_id"]
    lid = boxes.core.request_lease({"session_id": sid, "slots": ["sim"]})["lease_id"]
    return boxes.core.db.one("SELECT * FROM leases WHERE id=?", (lid,))["status"]


@pytest.mark.parametrize("claims, says, other", [
    (", claims=True", [], "granted"),                                       # it hasn't claimed it: the pause takes it back
    (", claims=True", ["True"], "queued"),
    ("", [], "queued")])                                                    # an older client may start at any moment
def test_a_pause_in_a_sandbox(boxes, claims, says, other):
    _, said = boxes.actor(JOIN % claims + ("    says(c.call('claim', 20)['claim']['claimed'])\n" if says else ""))
    assert said == says
    boxes.core.request_pause(boxes.jobs()[0]["id"])
    assert second(boxes) == other


def test_paused_in_a_sandbox_its_slot_goes_to_another_and_it_waits_again(boxes):
    _, said = boxes.actor(JOIN % ", claims=True" + "    says('ready')")
    jid = boxes.jobs()[0]["id"]
    boxes.core.request_pause(jid)
    assert second(boxes) == "granted"
    boxes.core.request_resume(jid)
    assert boxes.core.claim(jid)["claimed"] is False


@pytest.mark.parametrize("heard", [True, False])
def test_the_whole_of_it_in_a_sandbox(boxes, tmp_path, heard):
    """heard: the coordinator hears of the command while that runs. Otherwise it is over before. Then nobody will ever say that it runs, so
    the claim is taken back: it would hold the slot."""
    ran, go = tmp_path / "ran", tmp_path / "go"
    p = boxes.run("--cpu", "1", "--ram", "0.1", "--slot", "sim", "--", "sh", "-c",
                  "echo $$ >'%s'; until [ -e '%s' ]; do sleep 0.02; done" % (ran, go))
    if not heard:
        go.touch()
    boxes.until(lambda: boxes.jobs() and boxes.jobs()[0]["pid" if heard else "claimed"], "it may start, or runs")
    if heard:
        assert boxes.jobs()[0]["claimed"] is True and second(boxes) == "queued"
        go.touch()
    else:       # (nobody listens to it until the command is over)
        until(lambda: ran.exists() and ran.read_text().endswith("\n") and gone(int(ran.read_text())), "the end of the command")
        assert boxes.jobs()[0]["pid"] is None
    boxes.until(lambda: p.poll() is not None and boxes.jobs()[0]["state"] == "finished", "it is over")
    assert p.returncode == 0 and (boxes.jobs()[0]["pid"] is not None, boxes.jobs()[0]["claimed"]) == (heard, heard)
    assert boxes.core.db.one("SELECT status FROM leases WHERE job_id=?", (boxes.jobs()[0]["id"],))["status"] == "released"
    assert second(boxes) == ("queued" if heard else "granted")      # (heard: behind the one that has it now)


def test_a_pause_with_a_quiet_session_while_the_command_starts(core, started):
    """(its session had gone quiet: a laptop that slept, say)"""
    a, b = ask(core), ask(core)
    core.claim(a[0])
    core.db.x("UPDATE sessions SET status='stale'")
    core.request_pause(a[0])
    assert core.job(a[0])["state"] == "paused" and holds(core, a, b) == [True, False]
    p = started(core, a[0])
    assert a[0] in core._frozen and holds(core, a, b) == [True, False]
    core.request_resume(a[0])
    assert p.poll() is None


@pytest.mark.parametrize("claimed", [True, False])
def test_paused_right_after_its_loadcap_run_was_killed_it_is_over(core, waiters, claimed):
    """(and its session had gone quiet) A Pause and a Resume left it as "needs relaunch" for good."""
    jid, lid = ask(core, waiter=5)
    if claimed:
        core.claim(jid)
    waiters.discard(5)
    core.db.x("UPDATE sessions SET status='stale'")
    core.request_pause(jid)
    core.request_resume(jid)
    for _ in range(2):
        core.check_jobs()
    assert core.job(jid)["state"] == "finished" and lease(core, lid)["status"] == "released"


def test_paused_right_after_its_loadcap_run_was_killed_its_command_is_frozen(core, waiters, started, monkeypatch):
    """...when it had started one, which nobody had heard of yet."""
    jid = ask(core, waiter=5)[0]
    core.claim(jid)
    waiters.discard(5)
    core.db.x("UPDATE sessions SET status='stale'")
    monkeypatch.setattr(core, "_unheard", lambda j: started(core, j["id"]) is not None)
    core.request_pause(jid)
    assert jid in core._frozen and core.job(jid)["state"] == "paused"


def test_a_pause_leaves_a_loadcap_run_that_waits_in_the_queue_although_its_session_was_quiet(core):
    """(the computer has just woken up, or its clock was set) It was taken to be stopped, and a Resume asked for a relaunch."""
    ask(core)
    jid, lid = ask(core)
    core.db.x("UPDATE sessions SET status='stale'")
    core.request_pause(jid)
    assert not core.job(jid)["exited"] and lease(core, lid)["status"] == "queued"
    core.request_resume(jid)
    assert core.job(jid)["state"] == "running" and lease(core, lid)["status"] == "queued"
