"""Bugs found by the simulation in liveness_sim.py (and by reading beside it), each as the smallest case that
shows it: a queue that stands still, a job left frozen, too much running at once, a stop nobody follows up."""
import pytest

from liveness_sim import Client, machine


@pytest.fixture
def sim(tmp_path):
    with machine(tmp_path) as s:
        yield s


def _client(sim, kind="run", **kw):
    """A client whose job runs already, if there is room for it."""
    c = Client(sim, kind, **kw)
    sim.clients.append(c)
    ticks(sim, 2)
    return c


def ticks(sim, n):
    for _ in range(n):
        sim.tick()


def test_a_frozen_job_that_is_killed_leaves_nothing_behind(sim):
    a, b = _client(sim, kids=1), _client(sim)
    sim.core.request_pause(a.jid)
    assert a.proc.stopped == "us"
    for p in sim.w.group(a.pid):                        # kill -9 from outside, and `loadcap run` reports the end at once
        sim.w.kill(p.pid)
    ticks(sim, 5)
    assert sim.core.job(a.jid)["state"] == "finished"
    assert not sim.core._frozen and not sim.core._stopped_now
    sim.core.request_pause(b.jid)                       # (the watchdog could not be armed any more: nothing could be
    assert b.proc.stopped == "us"                       # frozen or slowed again until the coordinator restarted)


def test_the_rest_of_a_frozen_group_is_continued_when_its_job_has_ended(sim):
    a = _client(sim, kids=2)
    sim.core.request_pause(a.jid)
    sim.w.kill(a.pid)                                   # only the leader: its workers stay stopped
    ticks(sim, 5)
    assert sim.core.job(a.jid)["state"] == "finished"
    assert [p.stopped for p in sim.w.group(a.pid)] == [None, None]


@pytest.mark.parametrize("how", ["request_stop", "cancel"])
def test_a_worker_left_frozen_without_its_leader_is_ended_by_stop_and_cancel(sim, how):
    a = _client(sim, kids=1)
    sim.core.request_pause(a.jid)
    a.gone = True                                       # `loadcap run` and the main process are killed: nobody reports it
    sim.w.kill(a.pid)
    ticks(sim, 5)
    assert [p.stopped for p in sim.w.group(a.pid)] == ["us"] and sim.core.job(a.jid)["state"] == "paused"
    getattr(sim.core, how)(a.jid)
    ticks(sim, 5)
    assert not sim.w.group(a.pid) and not sim.core._frozen
    assert (sim.core.job(a.jid)["state"], sim.core.job(a.jid)["exited"]) == \
        ("paused" if how == "request_stop" else "finished", True)


def test_a_frozen_process_that_stop_cannot_reach_runs_on(sim):
    a = _client(sim, kids=1)
    sim.core.request_pause(a.jid)
    sim.core.groups[a.jid]["revoked"] = True            # nothing may be signalled for the job any more
    sim.core.request_stop(a.jid)
    assert [p.stopped for p in sim.w.group(a.pid)] == [None, None]


def test_what_is_frozen_for_a_job_that_is_not_paused_any_more_runs_on(sim):
    a = _client(sim, kids=1)
    sim.core.request_pause(a.jid)
    sim.core.db.update("jobs", "id", a.jid, {"state": "running", "desired": "running"})     # another process reports for it
    ticks(sim, 1)
    assert [p.stopped for p in sim.w.group(a.pid)] == [None, None] and not sim.core._frozen


@pytest.mark.parametrize("report", [{"state": "running"}, {"state": "running", "pid": 0}])
def test_a_report_from_before_the_freeze_does_not_wake_a_paused_job(sim, report):
    a = _client(sim, kids=1)
    sim.core.request_pause(a.jid)
    sim.core.report_state(a.jid, dict(report, **({"pid": a.pid} if "pid" in report else {})))
    ticks(sim, 5)
    assert [p.stopped for p in sim.w.group(a.pid)] == ["us", "us"] and sim.core.job(a.jid)["state"] == "paused"
    sim.core.request_resume(a.jid)
    assert [p.stopped for p in sim.w.group(a.pid)] == [None, None] and sim.core.job(a.jid)["state"] == "running"


def test_a_pid_that_went_to_another_process_gets_no_sigcont(sim):
    a = _client(sim, "train", stubborn=True, life=80)
    sim.core.request_pause(a.jid)
    ticks(sim, 60)
    assert a.proc.stopped == "us"
    sim.w.kill(a.pid)
    assert sim.w.spawn(None, reuse=True) == a.pid
    ticks(sim, 5)
    assert not sim.w.wild and not sim.core._stopped_now


def test_a_watchdog_that_died_while_a_job_is_frozen_is_replaced(sim):
    a = _client(sim)
    sim.core.request_pause(a.jid)
    sim.core._wd.dead = True
    ticks(sim, 1)
    assert not sim.core._wd.dead
    sim.down(crash=True)
    assert a.proc.stopped is None


def status(sim, client):
    return sim.core.db.one("SELECT status FROM leases WHERE id=?", (client.lid,))["status"]


def test_a_queued_lease_that_a_raised_headroom_rules_out_does_not_hold_up_the_queue(sim):
    sim.w.pressure = "critical"
    ticks(sim, 3)                                       # the guard is tripped: both have to wait
    big, small = _client(sim, ram=10.0), _client(sim, ram=1.0)
    sim.core.update_settings({"ram_headroom_gb": 7})    # 10 + 7 GB is more than the machine has
    sim.w.pressure = "normal"
    ticks(sim, 5)
    assert status(sim, big) == "refused" and status(sim, small) == "granted"


def test_a_client_that_vanished_while_queued_does_not_keep_the_guard_tripped(sim):
    a = _client(sim, cores=8, life=100)
    b = _client(sim, cores=8)
    assert status(sim, b) == "queued"
    b.gone, b.wrapper = True, None                      # its client has gone, and never said which process it was
    sim.core.db.update("jobs", "id", b.jid, {"waiter_pid": None})
    ticks(sim, 90)                                      # (a has ended, and b's lease went with its session's heartbeats)
    assert status(sim, b) == "released"
    c = _client(sim, cores=8, life=5)
    ticks(sim, 10)
    sim.w.swap += 500                                   # something else on the machine; nothing of ours runs
    ticks(sim, 6)
    assert sim.core.guard["status"] != "tripped", sim.core.guard
    assert a.stage == c.stage == "over"


@pytest.mark.parametrize("granted", [False, True])
def test_a_loadcap_run_that_is_killed_before_its_command_starts_loses_its_place(sim, granted):
    a = None if granted else _client(sim, cores=8)
    b = Client(sim, "run", cores=8)                     # (not among sim.clients: it does nothing by itself)
    c = _client(sim, cores=8)
    assert status(sim, b) == ("granted" if granted else "queued") and status(sim, c) == "queued"
    for _ in range(20):
        sim.core.heartbeat(b.sid, {})                   # an agent's session: it lives on
        ticks(sim, 1)
    assert status(sim, b) != "released"                 # as long as the process is there, whatever it does
    sim.w.wrappers.discard(b.wrapper)
    for _ in range(10):
        sim.core.heartbeat(b.sid, {})
        ticks(sim, 1)
    assert status(sim, b) == "released" and sim.core.job(b.jid)["state"] == "finished"
    assert status(sim, c) == ("granted" if granted else "queued") and (a is None or status(sim, a) == "granted")


@pytest.mark.parametrize("crash", [False, True])
def test_a_paused_job_is_frozen_again_after_a_restart(sim, crash):
    a = _client(sim)
    sim.core.request_pause(a.jid)
    sim.down(crash)                                     # it is continued when the coordinator goes, whatever way
    assert a.proc.stopped is None
    ticks(sim, 4)
    assert a.proc.stopped == "us" and sim.core.job(a.jid)["state"] == "paused"
    sim.core.request_resume(a.jid)
    assert a.proc.stopped is None and sim.core.job(a.jid)["state"] == "running"


def test_a_job_paused_while_it_was_queued_does_not_run_once_it_is_granted(sim):
    first, second = _client(sim, cores=8, life=5), _client(sim, cores=8)
    sim.core.request_pause(second.jid)
    ticks(sim, 15)                                      # the first one ends, the second one's command starts
    assert first.stage == "over" and second.running()
    assert second.proc.stopped == "us"


def test_cancel_reaches_a_training_client_that_was_frozen_while_it_did_not_answer(sim):
    a = _client(sim, "train", stubborn=True, life=80)   # in a step that takes 160 s: it cannot confirm the pause
    sim.core.request_pause(a.jid)
    ticks(sim, 60)
    assert a.proc.stopped == "us"                       # (the 90 s fallback)
    sim.core.cancel(a.jid)
    ticks(sim, 60)
    assert sim.core.job(a.jid)["state"] == "finished" and not sim.w.group(a.pid)


def test_stop_ends_a_worker_that_ignores_sigterm_after_its_leader_has_gone(sim):
    a = _client(sim, kids=1)
    worker = next(p for p in sim.w.group(a.pid) if p.pid != a.pid)
    worker.stubborn = True
    sim.core.request_stop(a.jid)
    assert not a.proc.alive and worker.alive
    ticks(sim, 25)                                      # SIGKILL is due 30 s after the SIGTERM
    assert not worker.alive and sim.core.job(a.jid)["exited"] and not sim.core._stops


def test_sigkill_never_goes_to_a_group_that_only_has_the_same_number(sim):
    a = _client(sim, kids=1)
    worker = next(p for p in sim.w.group(a.pid) if p.pid != a.pid)
    worker.stubborn = True
    sim.core.request_stop(a.jid)
    sim.w.kill(worker.pid)
    others = [sim.w.spawn(None, reuse=True) for _ in range(2)]      # all gone, and the numbers are given out again
    assert sorted(others) == [a.pid, worker.pid]
    ticks(sim, 25)
    assert all(sim.w.procs[pid].alive for pid in others) and not sim.w.wild


def test_a_stop_pressed_while_the_job_was_queued_is_carried_out_when_it_starts(sim):
    first, second = _client(sim, cores=8, life=5), _client(sim, cores=8)
    sim.core.request_stop(second.jid)
    ticks(sim, 15)
    assert first.stage == "over" and not second.running()
    assert sim.core.job(second.jid)["exited"] and status(sim, second) == "released"


def test_the_end_of_a_guard_trip_does_not_take_back_the_users_stop(sim):
    a = _client(sim, "hand")                            # no process on record: its session has to stop it
    sim.core.request_stop(a.jid)
    sim.w.pressure = "critical"
    ticks(sim, 3)
    assert sim.core.guard["status"] == "tripped"
    sim.w.pressure = "normal"
    ticks(sim, 15)                                      # (its next heartbeat fetches the command)
    assert not a.running() and sim.core.job(a.jid)["exited"]


@pytest.mark.parametrize("crash", [False, True])
def test_a_stop_is_followed_up_after_a_restart(sim, crash):
    a = _client(sim, stubborn=True)
    sim.core.request_stop(a.jid)
    sim.down(crash)
    ticks(sim, 25)
    assert not a.running() and sim.core.job(a.jid)["exited"]


@pytest.mark.parametrize("crash", [False, True])
def test_a_guard_stop_that_a_restart_cut_short_is_withdrawn_when_memory_is_fine(sim, crash):
    a = _client(sim)
    sim.w.pressure = "critical"
    ticks(sim, 3)
    assert sim.core.job(a.jid)["exit_after_save"]
    sim.w.pressure = "normal"
    sim.down(crash)
    ticks(sim, 5)
    j = sim.core.job(a.jid)
    assert a.running() and not j["exit_after_save"] and j["desired"] == "running"


def test_a_job_that_cannot_answer_does_not_stay_resuming(sim):
    a = _client(sim)                                    # `loadcap run`: nothing in it ever reports
    sim.core.finish_sleep(sim.core.on_sleep())
    sim.core.on_wake()
    ticks(sim, 3)
    assert sim.core.job(a.jid)["state"] == "running"


def test_a_plain_command_is_stopped_before_sleep_and_goes_on_after_it(sim):
    a = _client(sim)                                    # (it cannot save, so nothing is gained by waiting for it)
    waiting = sim.core.on_sleep()
    j = sim.core.job(a.jid)
    assert waiting == [a.jid] and (j["state"], j["reason"]) == ("paused", "sleep") and a.proc.stopped == "us"
    sim.core.finish_sleep(waiting)
    sim.core.on_wake()
    assert sim.core.job(a.jid)["state"] == "running" and a.running()


def test_the_fan_limit_pauses_a_job_that_runs_and_not_one_that_is_queued(sim):
    a = _client(sim, cores=8)
    b = _client(sim, cores=8, prio=3)
    sim.core.update_settings({"fan_limit": "quiet"})
    sim.w.rpm = 5000
    ticks(sim, 60)                                      # over the limit with every job slowed for more than 60 s
    assert sim.core.job(b.jid)["state"] == "running" and not b.running()
    assert sim.core.job(a.jid)["reason"] == "heat" and a.proc.stopped == "us"


def test_what_somebody_else_has_stopped_is_not_continued_by_pause_and_resume(sim):
    a = _client(sim)
    a.proc.stopped = "other"                            # (kill -STOP by the user, a battery guard, a debugger)
    sim.core.request_pause(a.jid)
    assert sim.core.job(a.jid)["state"] == "paused"
    ticks(sim, 5)
    sim.core.request_resume(a.jid)
    ticks(sim, 5)
    assert a.proc.stopped == "other" and sim.core.job(a.jid)["state"] == "running"


def test_a_job_paused_while_its_slice_has_it_stopped_stays_paused(sim):
    a, b = _client(sim), _client(sim)
    sim.core.update_settings({"cpu_cap_pct": 10})
    ticks(sim, 5)
    assert sim.core._throttled[a.jid]["duty"]
    pauses = [a.jid]
    sim.core.throttle_cycle(sleep=lambda _s: pauses and sim.core.request_pause(pauses.pop()))
    assert sim.core.job(a.jid)["state"] == "paused"
    assert a.proc.stopped == "us" and b.proc.stopped is None
    sim.core.request_resume(a.jid)
    assert a.proc.stopped is None


def test_a_worker_that_has_just_ended_does_not_switch_the_slowing_off(sim):
    a = _client(sim, "train", kids=2)
    b = _client(sim)
    sim.core.update_settings({"cpu_cap_pct": 10})
    ticks(sim, 5)
    assert sim.core._throttled[a.jid]["duty"] and sim.core._throttled[b.jid]["duty"]
    sim.w.kill(next(p.pid for p in sim.w.group(a.pid) if p.pid != a.pid))
    sim.w.spawn(b.jid, pgid=b.pid, ppid=b.pid)          # (what is slowed has changed: a new watchdog is armed)
    sim.core._desc_scan_at = sim.w.t                    # (the list of a's workers is up to 5 s old)
    sim.core._throttle_sync(sim.w.t)
    assert sim.core._throttled[a.jid]["duty"] and sim.core._throttled[b.jid]["duty"]


def test_memory_a_job_took_since_the_last_sample_is_not_counted_twice(sim):
    a = _client(sim, ram=8.0, grow=0.0)
    a.proc.ram = 7.5                                    # it loads its model right after the 2 s sample...
    b = Client(sim, "run", ram=5.0)                     # ...and the next request comes before the next one
    assert status(sim, b) == "queued"
    sim.check_grants()


def test_memory_a_job_gave_back_a_moment_ago_is_still_promised_to_it(sim):
    a = _client(sim, ram=8.0, grow=0.0)
    a.proc.ram = 7.5
    b = _client(sim, ram=5.0)                           # does not fit; a was measured for it just now
    a.proc.ram = 0.5
    sim.tick()
    assert status(sim, b) == "queued"
    sim.check_grants()


def test_the_first_lease_does_not_rely_on_a_sample_from_before(sim):
    sim.w.sys_ram = 12.0                                # another program took 8 GB since the last sample
    assert status(sim, Client(sim, "run", ram=5.0)) == "queued"
    sim.check_grants()


def _lease(sim, client):
    return sim.core.db.one("SELECT * FROM leases WHERE id=?", (client.lid,))


def test_a_size_loadcap_guessed_is_cut_where_one_that_was_asked_for_is_refused(sim):
    sim.w.pressure = "critical"
    ticks(sim, 3)
    asked, guess = _client(sim, ram=10.0), _client(sim, ram=10.0, guessed=["cpu_cores", "ram_gb"])
    sim.core.update_settings({"ram_headroom_gb": 7})    # 10 + 7 GB is more than the machine has
    sim.w.pressure = "normal"
    ticks(sim, 5)
    assert status(sim, asked) == "refused" and status(sim, guess) == "granted"
    assert 2.0 <= _lease(sim, guess)["ram_gb"] < 10.0


def test_a_guessed_size_is_cut_to_the_memory_of_this_moment(sim):
    sim.w.sys_ram = 8.0                                 # another program took 4 GB since the last sample
    a = Client(sim, "run", ram=8.0, guessed=["cpu_cores", "ram_gb"])
    sim.clients.append(a)
    sim.check_grants()                                  # (granted from the old number: into the headroom)
    ticks(sim, 2)
    assert status(sim, a) == "granted" and _lease(sim, a)["ram_gb"] < 8.0
    sim.check_grants()


# ---- a job that fits, but not next to the headroom (2.4 GB here), with nothing of ours running
ALONE_TICKS = 18                                        # 30 s, in ticks of 2 s, and some more


def test_a_job_that_fits_only_without_the_headroom_starts_alone(sim):
    sim.w.sys_ram = 11.5                                # 4.5 GB are free
    a, b = _client(sim, ram=4.0, grow=4, life=60), _client(sim, ram=0.5, life=5)
    assert status(sim, a) == "queued" and "it starts alone if that stays so for 30 s" in _lease(sim, a)["reason"]
    ticks(sim, 5)
    assert status(sim, a) == "queued"                   # (not at once: something may be about to give memory back)
    ticks(sim, ALONE_TICKS)
    assert status(sim, a) == "granted" and _lease(sim, a)["alone"] == 0.5
    ticks(sim, 30)
    assert a.running() and sim.core.guard["status"] != "tripped" and sim.core.job(a.jid)["state"] == "running"
    assert status(sim, b) == "queued"                   # nothing is let in next to it
    ticks(sim, 60)
    assert a.stage == b.stage == "over"


def test_a_job_that_runs_alone_is_still_stopped_when_memory_runs_out(sim):
    sim.w.sys_ram = 11.0
    a = _client(sim, ram=4.0, grow=4, life=10 ** 6)
    ticks(sim, ALONE_TICKS + 5)
    assert a.running() and sim.core.guard["status"] != "tripped"
    b = _client(sim, ram=4.0)
    sim.w.sys_ram = 12.2                                # another program takes 1.2 GB more: 0.2 GB are left of 1.0
    ticks(sim, 4)
    assert sim.core.guard["status"] == "tripped" and sim.core.job(a.jid)["reason"] == "guard"
    ticks(sim, 90)
    assert not a.running()
    sim.w.sys_ram = 11.0                                # and the next one is not sent after it at once
    ticks(sim, 60)
    assert status(sim, b) == "queued" and "10 min after the guard last stopped a job" in _lease(sim, b)["reason"]
    ticks(sim, 300)
    assert status(sim, b) == "granted"


def test_a_job_that_does_not_fit_the_free_memory_waits_and_says_what_to_do(sim):
    sim.w.sys_ram = 13.0
    ticks(sim, 2)
    a = _client(sim, ram=4.0)
    ticks(sim, 60)
    assert status(sim, a) == "queued"
    assert _lease(sim, a)["reason"] == "needs 4.0 GB, and other programs leave 2.5 GB for a job: waiting is unlikely to " \
                                       "help, close some of them, ask for less RAM"
    sim.w.sys_ram = 11.5
    ticks(sim, ALONE_TICKS)
    assert status(sim, a) == "granted"


def test_a_job_starts_alone_on_a_machine_where_other_programs_use_the_headroom(sim):
    sim.w.sys_ram = 14.0                                # 2 GB are free: the guard has tripped, and has nothing to stop
    ticks(sim, 5)
    assert sim.core.guard["status"] == "tripped"
    a = _client(sim, ram=1.0, life=20)
    ticks(sim, 30 + ALONE_TICKS)
    assert status(sim, a) == "granted" and sim.core.guard["status"] == "watch"
    ticks(sim, 5)
    assert a.running() and sim.core.guard["status"] == "watch"


@pytest.mark.parametrize("settings, starts", [({}, True), ({"max_ram_gb": 3}, False), ({"ram_headroom_gb": 4}, False)])
def test_starting_alone_is_no_way_around_what_the_user_has_set(sim, settings, starts):
    sim.w.sys_ram = 11.0
    ticks(sim, 1)
    sim.core.update_settings(settings)                  # (1 GB would be left; of a headroom of 4 GB, 1.6 are the user's)
    a = _client(sim, ram=4.0)
    ticks(sim, 60)
    assert (status(sim, a) == "granted") is starts
    if "ram_headroom_gb" in settings:
        assert "or lower the headroom" in _lease(sim, a)["reason"]


def test_a_job_does_not_start_alone_next_to_one_that_runs_without_a_lease(sim):
    a = _client(sim, "hand", ram=2.0)
    sim.core.release_lease(a.lid)
    sim.w.sys_ram = 9.0
    ticks(sim, 2)
    b = _client(sim, ram=4.0)
    ticks(sim, 60)
    assert a.running() and status(sim, b) == "queued" and "alone" not in _lease(sim, b)["reason"]


def test_a_guess_that_was_cut_to_the_headroom_is_not_stopped_for_using_what_it_used_before(sim):
    sim.w.sys_ram = 9.0                                 # 7 GB free: 4.6 next to the headroom
    ticks(sim, 1)
    a = _client(sim, ram=6.0, guessed=["cpu_cores", "ram_gb"])
    assert _lease(sim, a)["ram_gb"] == 4.6 and _lease(sim, a)["alone"] == 1.0
    a.proc.ram = 6.0
    ticks(sim, 10)
    assert sim.core.guard["status"] != "tripped" and sim.core.job(a.jid)["state"] == "running"


# ---- macOS: "available" contains memory of the jobs that run
def test_what_running_jobs_hold_is_not_given_away_again_on_macos(sim):
    sim.w.macos, sim.w.sys_ram = True, 5.0
    a, b = _client(sim, ram=4.0, grow=4), _client(sim, ram=4.0, grow=4)
    ticks(sim, 5)
    assert a.running() and b.running() and sim.w.ram()["ram_available_gb"] > 6.0 > sim.w.available()
    c = _client(sim, ram=2.0)                           # 3.8 GB are free: 2 GB do not fit next to the headroom
    ticks(sim, 5)
    assert status(sim, c) == "queued"
    assert sim.core.explain_waits(sim.core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')"))[-1]["free"]["ram_gb"] == 0.6
    guess = dict(_lease(sim, c), ram_gb=12.0, guessed="ram_gb")         # what there will be when both have ended
    sim.core.fit_guess(guess, sim.core.db.q("SELECT * FROM leases WHERE status='granted'"))
    assert 8.4 <= guess["ram_gb"] <= 8.6


# What macOS reported on a runner with 3 cores and 7 GB (GB: jobs hold, available, free, file cache, programs)
@pytest.mark.parametrize("jobs, available, free, files, programs, low, high", [
    (0.0, 4.77, 2.60, 0.97, 2.55, 4.77, 4.77),          # nothing of ours: the number as it is
    (1.53, 3.03, 0.05, 1.55, 4.38, 3.0, 3.03),          # one job of 1.5 GB: the second one fits
    (3.05, 2.97, 0.08, 0.68, 5.13, 1.6, 2.0),           # two: 1.7 are free, and a third one does not
    (1.52, 2.82, 0.07, 2.86, 2.62, 2.8, 2.82),          # one, and 3 GB of file cache: that can be given back
    (3.03, 2.78, 0.06, 0.89, 4.53, 1.6, 1.9),           # one of 3 GB
])
def test_the_free_memory_next_to_jobs_as_measured_on_macos(sim, monkeypatch, jobs, available, free, files, programs, low, high):
    monkeypatch.setattr(sim.core, "_held_gb", lambda mine: jobs)
    sim.core.mac = dict(sim.core.mac, ram_available_gb=available, ram_free_gb=free, ram_file_gb=files, ram_app_gb=programs)
    assert low <= sim.core._ram_free([]) <= high


# ---- background priority: on macOS a process inherits it from the one that starts it, and keeps it
def _in_background(sim):
    return sorted(p.pid for p in sim.w.procs.values() if p.bg)


def _capped(sim, kind="run", **kw):
    a = _client(sim, kind, **kw)
    sim.core.update_settings({"cpu_cap_pct": 10})
    ticks(sim, 3)
    assert a.proc.bg
    return a


def _uncap(sim):
    sim.core.update_settings({"cpu_cap_pct": 0})
    ticks(sim, 3)


@pytest.mark.parametrize("kind", ["run", "train"])
@pytest.mark.parametrize("wait", [0, 5])
def test_a_process_started_while_its_job_is_slowed_is_at_normal_priority_afterwards(sim, kind, wait):
    a = _capped(sim, kind)
    child = sim.w.spawn(a.jid, pgid=a.pid, ppid=a.pid)
    grandchild = sim.w.spawn(a.jid, pgid=a.pid, ppid=child)
    assert sim.w.procs[grandchild].bg
    ticks(sim, wait)
    _uncap(sim)
    assert _in_background(sim) == []


def test_a_process_started_while_the_cap_is_taken_off_is_at_normal_priority_too(sim, monkeypatch):
    a = _capped(sim)
    real, born = sim.core._taskpolicy, []

    def taskpolicy(pid, started, on):
        if not on and len(born) < 3:                    # just before its parent is put back
            sim.w.t += 0.01
            born.append(sim.w.spawn(a.jid, pgid=a.pid, ppid=pid))
        return real(pid, started, on)

    monkeypatch.setattr(sim.core, "_taskpolicy", taskpolicy)
    _uncap(sim)
    assert len(born) == 3 and _in_background(sim) == []


def test_a_process_whose_parent_has_exited_is_at_normal_priority_afterwards(sim):
    a = _capped(sim)
    shell = sim.w.spawn(a.jid, pgid=a.pid, ppid=a.pid)
    sim.w.spawn(a.jid, pgid=a.pid, ppid=shell)
    sim.w.kill(shell)
    _uncap(sim)
    assert _in_background(sim) == []


def test_what_somebody_else_put_in_the_background_stays_there_with_its_children(sim):
    a = _client(sim, kids=1)
    kid = next(p for p in sim.w.group(a.pid) if p.pid != a.pid)
    kid.bg = kid.bg_theirs = True
    before = sim.w.spawn(a.jid, pgid=a.pid, ppid=kid.pid)
    sim.core.update_settings({"cpu_cap_pct": 10})
    ticks(sim, 3)
    after = sim.w.spawn(a.jid, pgid=a.pid, ppid=kid.pid)
    ours = sim.w.spawn(a.jid, pgid=a.pid, ppid=a.pid)
    ticks(sim, 3)
    assert sim.w.procs[ours].bg
    _uncap(sim)                                         # (the simulation raises if one of theirs is touched)
    assert _in_background(sim) == sorted([kid.pid, before, after])


def test_children_of_a_slowed_agent_process_are_at_normal_priority_afterwards(sim, monkeypatch):
    from loadcap.core import throttle
    _capped(sim)
    build = sim.w.spawn("agent")

    def found(exclude_pids=(), exclude_pgids=()):
        return {build: (throttle.psutil.Process(build), sim.w.procs[build].started)} if build in sim.w.procs else {}

    monkeypatch.setattr(throttle, "discover_agent_children", found)
    ticks(sim, 5)
    assert sim.w.procs[build].bg and sim.core.cpu_cap["tier3_bg"] == 1
    sim.w.spawn("agent", pgid=build, ppid=build)
    _uncap(sim)
    assert _in_background(sim) == []


def test_an_agent_process_that_becomes_busy_later_is_still_noticed(sim, monkeypatch):
    from loadcap.core import throttle
    _capped(sim)
    build = sim.w.spawn("agent")
    calls = []

    def cpu_percent(self, _interval=None):              # as in psutil: the first call for an object only starts measuring
        calls.append(self)
        return 200.0 if len([c for c in calls if c is self]) > 1 else 0.0

    monkeypatch.setattr(throttle, "discover_agent_children", lambda **kw: {
        build: (throttle.psutil.Process(build), sim.w.procs[build].started)})
    monkeypatch.setattr(type(throttle.psutil.Process(build)), "cpu_percent", cpu_percent)
    ticks(sim, 5)
    assert sim.w.procs[build].bg


# ---- and the whole simulation, for a few seeds (the same every time: its clock, processes and choices are its own).
# To search for new ones: python tests/unit/liveness_sim.py --seeds 0:500 --ticks 250 (see --help)
@pytest.mark.parametrize("seed", range(12))
def test_nothing_stands_still_in_a_random_run(seed):
    from liveness_sim import run
    problem = run(seed, ticks=150)
    assert problem is None, problem
