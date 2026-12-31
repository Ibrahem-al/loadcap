"""The order of the queue: agents take turns, and a job that waits for something else holds up nobody."""
import os
import sys

import pytest

from loadcap import cli, core as core_pkg, db as db_mod, run_max_wait, run_wait
from loadcap.core import learned, order
from loadcap.core.validate import ApiError
from made_up import coordinator, lease
from test_max_wait import families  # noqa: F401 (fixture)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import order_sim  # noqa: E402

A, B, C = "a" * 32, "b" * 32, "c" * 32


class World(object):
    """16 cores and plenty of memory."""

    def __init__(self, path, clock):
        self.core, self.clock = coordinator(path, 16, 60.0), clock
        self.sid = {p: self.core.register_session({"name": "s%d" % p, "priority": p})["session_id"] for p in (1, 2, 3)}

    def ask(self, cpu, agent=A, priority=2, **kw):
        self.clock["now"] += 1
        return self.core.request_lease(dict({"session_id": self.sid[priority], "agent": agent, "cpu_cores": cpu, "ram_gb": 1}, **kw))["lease_id"]

    def row(self, lid):
        return lease(self.core, lid)

    def runs(self, lid):
        return self.row(lid)["status"] == "granted"

    def job(self, label, **more):
        return self.core.create_job(dict(session_id=self.sid[2], label=label, **more))["job_id"]

    def unknown(self, cpu, monkeypatch, device=True):
        monkeypatch.setattr(self.core, "_agent_process", lambda pid: None)
        jid = self.job("U", waiter=order.process_id.myself())
        lid = self.ask(cpu, agent=None, job_id=jid, slots=["device"] if device else [])
        assert self.row(lid)["agent"] is None
        return lid

    def line(self):
        return [q["id"] for q in self.core.queue()]


@pytest.fixture
def w(tmp_path, monkeypatch):
    clock = {"now": 1.9e9}
    monkeypatch.setattr(core_pkg, "now", lambda: clock["now"])
    return World(str(tmp_path / "o.db"), clock)


# ------------------------------------------------------------------------------------------------ by age alone
def test_without_turns_the_oldest_is_next(w):
    w.core.update_settings({"take_turns": False})
    w.ask(10)
    waiting = [w.ask(12), w.ask(1), w.ask(1, agent=B)]
    assert w.line() == waiting and not any(map(w.runs, waiting))
    assert [q["reason"] for q in w.core.queue()][1:] == ["waiting", "waiting"]
    assert w.core.check_lease({"cpu_cores": 1, "ram_gb": 1})["reason"] == "3 lease(s) are already waiting ahead of it"


@pytest.mark.parametrize("value", ["true", 1, None, "off"])
def test_the_setting_takes_only_true_and_false(w, value):
    with pytest.raises(ApiError) as e:
        w.core.update_settings({"take_turns": value})
    assert e.value.status == 400


def _clock_set(w, by, away):
    """away: while the coordinator was not there."""
    w.core.clock_tick(w.clock["now"], 100.0)
    w.clock["now"] += by
    if away:
        w.core.times_back()                             # (as app.startup does)
    else:
        w.core.clock_tick(w.clock["now"], 100.0)


@pytest.mark.parametrize("away", [False, True])
@pytest.mark.parametrize("turns", [False, True])
def test_a_clock_that_was_set_back_lets_nobody_overtake(w, turns, away):
    w.core.update_settings({"take_turns": turns})
    first = w.ask(16)
    waits = [w.ask(10), w.ask(9)]
    _clock_set(w, -7200, away)
    late = w.ask(10)
    assert w.line() == waits + [late]                   # (it came first, for two hours)
    assert all(w.row(lid)["created_at"] <= w.clock["now"] for lid in waits)
    w.core.release_lease(first)
    assert w.runs(waits[0]) and not w.runs(late)


def test_after_a_clock_was_set_back_an_agent_still_gets_its_turn(w):
    w.ask(10)
    w.ask(6, agent=B)
    a = w.ask(10)
    _clock_set(w, -7200, False)
    assert w.line() == [a]
    b = [w.ask(10, agent=B) for _ in range(3)]
    assert w.line() == [a] + b
    c = w.ask(10, agent=C)
    assert w.line() == [a, b[0], c] + b[1:]             # (its start seemed to lie ahead: the others all had more turns)


@pytest.mark.parametrize("away", [False, True])
def test_a_clock_that_was_set_back_keeps_no_lease_of_a_client_that_is_gone(w, away):
    lid = w.ask(1, job_id=w.job("x"))                   # (one that uses the API, and dies without a word)
    w.core.clock_tick(w.clock["now"], 100.0)
    w.clock["now"] += 300
    w.core.heartbeat(w.sid[2], {})
    _clock_set(w, -7200, away)
    w.clock["now"] += 90
    w.core.reap()
    assert w.runs(lid)                                  # (as if the clock had not been touched)
    w.clock["now"] += 200
    w.core.reap()
    assert w.row(lid)["status"] == "released"           # (it stayed for two hours)


# ------------------------------------------------------------------------------------------------ taking turns
def test_agents_take_turns_and_keep_them_after_each_start(w):
    running = w.ask(16)
    a = [w.ask(16) for _ in range(3)]
    b = [w.ask(16, agent=B) for _ in range(2)]
    c = w.ask(16, agent=C)
    want = [a[0], b[0], c, a[1], b[1], a[2]]
    while want:
        assert w.line() == want
        w.clock["now"] += 60
        w.core.release_lease(running)
        running = want.pop(0)
        assert w.runs(running)


def test_jobs_that_ask_at_the_same_moment_keep_their_order(w):
    w.ask(16)
    moment = w.clock["now"]
    want = []
    for n in range(12):                     # (their ids are random)
        w.clock["now"] = moment
        want.append(w.ask(16, agent="%032x" % n))
    assert w.line() == want


def test_a_job_of_an_unknown_agent_stays_where_its_age_puts_it(w):
    w.ask(16)
    a1, a2 = w.ask(16), w.ask(16)
    jid = w.core.create_job({"session_id": w.sid[2]})["job_id"]
    w.core.db.update("jobs", "id", jid, {"waiter_pid": 1})          # (a `loadcap run`: its session says nothing)
    unknown = w.ask(16, agent=None, job_id=jid)
    b1 = w.ask(16, agent=B)
    assert w.row(unknown)["agent"] is None and w.line() == [a1, b1, unknown, a2]


@pytest.mark.parametrize("slot", [False, True])
@pytest.mark.parametrize("wait", ["pause", "retry", "disk"])
def test_a_held_job_does_not_swap_two_others_in_the_display(w, monkeypatch, slot, wait):
    """An unknown caller stays second. Passing a held job must not reverse the order of the two that can run."""
    def job(label, **more):
        return w.core.create_job(dict(session_id=w.sid[2], label=label, **more))["job_id"]

    holder = w.ask(16, agent=C)
    a = job("A1")
    if wait == "disk":
        monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
        held = w.ask(16, job_id=a, disk_gb=11)
    else:
        held = w.ask(16, job_id=a)
        w.core.request_pause(a)
    other = w.ask(16)
    slots = ["device"] if slot else []
    monkeypatch.setattr(w.core, "_agent_process", lambda pid: None)
    unknown = w.ask(16, agent=None, job_id=job("U", waiter=order.process_id.myself()), slots=slots)
    b = w.ask(16, agent=B, job_id=job("B"), slots=slots)
    w.clock["now"] += 1
    w.core.release_lease(holder)
    assert w.runs(other) and w.row(unknown)["agent"] is None
    if wait == "retry":
        place = {"key": "1" * 32, "agent": True}
        assert w.core.leave_queue(held, {"place": place})["kept_s"]
        a = job("A1")
        held = w.ask(16, job_id=a, place=place)
    for again in (False, True):
        if again:
            w.core.schedule()
        assert w.line() == [held, unknown, b]
        if slot:
            assert "'U' ahead of it" in w.row(b)["reason"]
    if wait == "retry":
        w.core.request_resume(a)      # (now A must wait its turn again)
        assert w.line() == [b, unknown, held]
        if slot:
            assert "'B' ahead of it" in w.row(unknown)["reason"]
    first, last = (b, unknown) if wait == "retry" else (unknown, b)
    w.core.release_lease(other)
    assert w.runs(first) and not w.runs(last) and not w.runs(held)


def test_a_rule_behind_a_blocked_job_does_not_reverse_the_slot_line(w, monkeypatch):
    """A1 would fit without the rule. Nobody can pass X yet, so A1's patience hasn't started."""
    monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
    e, c = w.ask(9, agent="e" * 32), w.ask(7, agent=C)
    job = w.job("A1")
    a1 = w.ask(6, job_id=job)
    w.core.request_pause(job)
    a2 = w.ask(7)
    u = w.unknown(3, monkeypatch)
    b = w.ask(3, agent=B, job_id=w.job("B"), slots=["device"])
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a2)
    x = w.ask(10, priority=1)
    w.core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 10}}})
    w.core.release_lease(e)
    w.core.request_resume(job)
    for again in (False, True):
        if again:
            w.core.schedule()
        assert w.line() == [x, b, u, a1] and w.core._held == {u}
        assert "'B' ahead of it" in w.row(u)["reason"] and not w.row(a1)["passed"]
    w.core.release_lease(x)
    # A1 is older than U. Once B starts, U is still second by age.
    assert w.runs(b) and w.line() == [a1, u] and not w.row(a1)["passed"]
    assert "held by 'B'" in w.row(u)["reason"]
    w.clock["now"] += 1
    w.core.release_lease(b)
    assert w.runs(u) and w.row(a1)["passed"] == w.clock["now"]  # only now did someone pass A1


@pytest.mark.parametrize("anonymous", [False, True])
def test_a_later_caller_cannot_change_the_slot_line_or_start_rule_patience(w, monkeypatch, anonymous):
    monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
    c = w.ask(16, agent=C)
    w.core.update_settings({"max_mac_jobs": 1})
    a0 = w.ask(7)
    a1 = w.ask(6, job_id=w.job("A1"), slots=["device"])
    b = w.ask(3, agent=B, job_id=w.job("B"), slots=["device"])
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a0)
    x = w.ask(10, priority=1)
    tail = [w.unknown(3, monkeypatch, device=False)] if anonymous else []
    w.core.update_settings({"max_mac_jobs": 0, "limit_rules": {"active": {"max_cpu_cores": 10}}})
    assert w.line() == [x, b, a1] + tail
    assert "'B' ahead of it" in w.row(a1)["reason"]
    w.core.release_lease(x)
    assert w.runs(b) and not w.row(a1)["passed"]


@pytest.mark.parametrize("cores", [6, 11])
def test_only_a_job_bigger_than_the_rule_on_its_own_goes_by_age(w, monkeypatch, cores):
    """Both wait for the rule. A2's turn counts against A1 unless A1 could never fit under it."""
    monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
    c = w.ask(16, agent=C)
    job = w.job("A1")
    a1 = w.ask(cores, job_id=job)
    w.core.request_pause(job)
    a2, b = w.ask(7), w.ask(6, agent=B)
    w.core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 10}}})
    w.clock["now"] += 1
    w.core.release_lease(c)
    w.core.request_resume(job)
    assert w.runs(a2) and w.core._held == {a1, b}
    assert w.line() == ([a1, b] if cores > 10 else [b, a1])


@pytest.mark.parametrize("cores", [16, 8])
def test_the_unknown_caller_keeps_its_place_until_all_that_fit_have_started(w, monkeypatch, cores):
    """B and U are next. If only B fits, U is still second by age in the new queue, now behind D."""
    c = w.ask(16, agent=C)
    job = w.job("A1")
    a1 = w.ask(16, job_id=job)
    w.core.request_pause(job)
    a2 = w.ask(16)
    u = w.unknown(cores, monkeypatch)
    b = w.ask(cores, agent=B)
    d = w.ask(cores, agent="d" * 32, job_id=w.job("D"), slots=["device"])
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a2)
    w.core.request_resume(job)
    assert w.line() == [b, u, d, a1] and "'U' ahead of it" in w.row(d)["reason"]
    seen = []
    w.core.db.conn.set_trace_callback(seen.append)
    try:
        w.core.release_lease(a2)
    finally:
        w.core.db.conn.set_trace_callback(None)
    assert sum("l.status='queued'" in q for q in seen) == 1
    assert sum("MAX(l.granted_at)" in q for q in seen) == 3  # A, B and D, even when two can start
    assert w.runs(b)
    if cores == 16:
        for again in (False, True):
            if again:
                w.core.schedule()
            assert w.line() == [d, u, a1]
            assert "'D' ahead of it" in w.row(u)["reason"] and w.core._held == {u}
        w.core.release_lease(b)
        assert w.runs(d) and not w.runs(u) and "held by 'D'" in w.row(u)["reason"]
    else:
        assert w.runs(u) and w.line() == [d, a1] and w.core._held == {d}
        assert "held by 'U'" in w.row(d)["reason"]
        w.core.release_lease(u)
        assert w.runs(d) and w.line() == [a1]


def test_two_places_open_at_once_and_the_promised_slot_goes_to_the_caller_ahead(w, monkeypatch):
    c = w.ask(16, agent=C)
    a0, a1 = w.ask(16), w.ask(8)
    u = w.unknown(8, monkeypatch)
    b = w.ask(8, agent=B)
    d = w.ask(8, agent="d" * 32, slots=["device"])
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a0) and w.line() == [b, u, d, a1]
    assert "'U' ahead of it" in w.row(d)["reason"]
    w.core.release_lease(a0)
    assert w.runs(b) and w.runs(u) and w.line() == [d, a1]
    assert "held by 'U'" in w.row(d)["reason"]


@pytest.mark.parametrize("hold", ["disk", "rule", "already"])
def test_a_hold_created_by_a_start_does_not_give_away_a_promised_slot(w, monkeypatch, hold):
    """X starts and leaves A1 too little room. A2 must not take B's turn for the device."""
    c = w.ask(16, agent=C)
    disk = 0 if hold == "rule" else 6
    if hold == "rule":
        monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
        w.core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 10}}})
    else:
        monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
    x = w.ask(6, agent="e" * 32, priority=1, disk_gb=disk)
    a1 = w.ask(6, disk_gb=11 if hold == "already" else disk)
    a2 = w.ask(3, job_id=w.job("A2"), slots=["device"])
    b = w.ask(3, agent=B, job_id=w.job("B"), slots=["device"])
    first, last, name = (a2, b, "A2") if hold == "already" else (b, a2, "B")
    assert w.line() == [x, a1, first, last] and "'%s' ahead of it" % name in w.row(last)["reason"]
    assert not w.row(a1)["passed"]
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(x) and w.runs(first) and not w.runs(last) and not w.runs(a1)
    assert "held by '%s'" % name in w.row(last)["reason"]
    passed = w.row(a1)["passed"]
    if hold == "rule":
        assert passed == w.clock["now"]
    else:
        assert not passed
    w.clock["now"] += 1
    w.core.release_lease(first)
    assert w.runs(last) and not w.runs(a1) and w.row(a1)["passed"] == passed


@pytest.mark.parametrize("rule", [False, True])
@pytest.mark.parametrize("b_first", [False, True])
def test_one_hold_replacing_another_does_not_cost_two_turns(w, monkeypatch, rule, b_first):
    """A0 can start now, but that holds A1 back. A and B each get one start before the device."""
    c = w.ask(16, agent=C, slots=["alpha"])
    if rule:
        monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
        w.core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 10}}})
    else:
        monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
    disk = 0 if rule else 6
    a0 = w.ask(6, slots=["alpha"], disk_gb=disk)
    if b_first:
        b1, a1 = w.ask(1, agent=B), w.ask(6, disk_gb=disk)
    else:
        a1, b1 = w.ask(6, disk_gb=disk), w.ask(1, agent=B)
    a2 = w.ask(1, job_id=w.job("A2"), slots=["device"])
    b2 = w.ask(1, agent=B, job_id=w.job("B2"), slots=["device"])
    first, last, label = (b2, a2, "B2") if b_first else (a2, b2, "A2")
    assert w.line() == ([a0, b1, a1, b2, a2] if b_first else [a0, a1, b1, a2, b2])
    assert "'%s' ahead of it" % label in w.row(last)["reason"]
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a0) and w.runs(b1) and not w.runs(a1)
    assert w.runs(first) and not w.runs(last) and "held by '%s'" % label in w.row(last)["reason"]
    w.core.release_lease(first)
    assert w.runs(last)


@pytest.mark.parametrize("hold", ["pause", "slot", "disk", "rule"])
@pytest.mark.parametrize("earlier_b", [False, True])
def test_passing_a_held_job_keeps_the_unknown_caller_ahead_for_the_device(w, monkeypatch, hold, earlier_b):
    """A0 starts. A1 cannot run, so B must not take its place ahead of U."""
    if hold == "slot":
        w.ask(1, agent=C, slots=["beta"])
    c = w.ask(15 if hold == "slot" else 16, agent=C, slots=["alpha"])
    if hold == "disk":
        monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
    if hold == "rule":
        monkeypatch.setattr(w.core.situation, "state", lambda name: (True, ""))
        w.core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 10}}})
    disk = 6 if hold == "disk" else 0
    cpu = 6 if hold == "rule" else 1
    a0 = w.ask(cpu, slots=["alpha"], disk_gb=disk)
    ahead = [a0, w.ask(1, agent=B)] if earlier_b else [a0]
    job = w.job("A1")
    a1 = w.ask(cpu, job_id=job, slots=["beta"] if hold == "slot" else [], disk_gb=disk)
    if hold == "pause":
        w.core.request_pause(job)
    u = w.unknown(1, monkeypatch)
    b = w.ask(1, agent=B, job_id=w.job("B"), slots=["device"])
    assert w.line() == ahead + [a1, u, b] and "'U' ahead of it" in w.row(b)["reason"]
    w.core.release_lease(c)
    assert all(map(w.runs, ahead)) and not w.runs(a1)
    assert w.runs(u) and not w.runs(b) and "held by 'U'" in w.row(b)["reason"]


def test_a_runnable_second_job_still_yields_to_another_agent_across_an_unknown_caller(w, monkeypatch):
    c = w.ask(16, agent=C, slots=["alpha"])
    a0 = w.ask(1, slots=["alpha"])
    a1 = w.ask(1, job_id=w.job("A1"), slots=["device"])
    u = w.unknown(1, monkeypatch, device=False)
    b = w.ask(1, agent=B, job_id=w.job("B"), slots=["device"])
    assert w.line() == [a0, a1, u, b] and "'A1' ahead of it" in w.row(b)["reason"]
    w.core.release_lease(c)
    assert w.runs(a0) and w.runs(b) and w.runs(u) and not w.runs(a1)
    assert "held by 'B'" in w.row(a1)["reason"]


@pytest.mark.parametrize("competing", [False, True])
def test_a_held_job_reserves_its_other_slot_only_at_its_agents_turn(w, monkeypatch, competing):
    w.ask(1, agent=C, slots=["beta"])
    c = w.ask(15, agent=C, slots=["alpha"])
    a0 = w.ask(1, slots=["alpha"])
    a1 = w.ask(1, job_id=w.job("A1"), slots=["beta", "device"])
    u = w.unknown(1, monkeypatch, device=False)
    b = w.ask(13 if competing else 1, agent=B, slots=["device"] if competing else [])
    a2 = w.ask(13 if competing else 1, slots=[] if competing else ["device"])
    assert w.line() == [a0, a1, u, b, a2]
    assert "'A1' ahead of it" in w.row(b if competing else a2)["reason"]
    w.core.release_lease(c)
    assert w.runs(a0) and w.runs(u) and w.runs(b) and not w.runs(a2)


def test_an_unknown_caller_behind_both_agents_still_waits_for_a_reserved_slot(w, monkeypatch):
    w.ask(1, agent=C, slots=["beta"])
    c = w.ask(15, agent=C, slots=["alpha"])
    a0 = w.ask(1, slots=["alpha"])
    a1 = w.ask(1, job_id=w.job("A1"), slots=["beta", "device"])
    b = w.ask(1, agent=B)
    u = w.unknown(1, monkeypatch)
    assert w.line() == [a0, a1, b, u] and "'A1' ahead of it" in w.row(u)["reason"]
    w.core.release_lease(c)
    assert w.runs(a0) and w.runs(b) and not w.runs(u)


@pytest.mark.parametrize("pause", [True, False])
def test_a_later_hold_cannot_move_a_device_past_an_unknown_caller_after_equal_starts(w, monkeypatch, pause):
    c = w.ask(16, agent=C, slots=["alpha", "gamma"])
    a0, b0 = w.ask(1, slots=["alpha"]), w.ask(1, agent=B, slots=["gamma"])
    a1 = w.ask(1, job_id=w.job("A1"), slots=["device"])
    u = w.unknown(1, monkeypatch)
    job = w.job("B1")
    if pause:
        b1 = w.ask(1, agent=B, job_id=job)
        w.core.request_pause(job)
    else:
        monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
        b1 = w.ask(1, agent=B, job_id=job, disk_gb=11)
    assert w.line() == [a0, b0, a1, u, b1] and "'A1' ahead of it" in w.row(u)["reason"]
    w.core.release_lease(c)
    assert w.runs(a0) and w.runs(b0) and w.runs(a1)
    assert not w.runs(b1) and not w.runs(u) and "held by 'A1'" in w.row(u)["reason"]


def test_freeing_two_slots_together_does_not_give_an_agent_two_starts(w):
    c = w.ask(16, agent=C, slots=["alpha", "beta"])
    a1, a2 = w.ask(8, slots=["alpha"]), w.ask(8, slots=["beta"])
    b = w.ask(8, agent=B)
    assert w.core._held == {a1, a2}
    w.core.release_lease(c)
    assert w.runs(a1) and w.runs(b) and w.line() == [a2]


def test_a_grant_can_move_an_earlier_slot_waiter_behind_another_agent(w):
    w.ask(1, agent=C, slots=["alpha"])
    c = w.ask(15, agent=C)
    a1 = w.ask(1, job_id=w.job("A1"), slots=["alpha", "beta"])
    a2 = w.ask(7)
    b = w.ask(8, agent=B, slots=["beta"])
    assert "'A1' ahead of it" in w.row(b)["reason"]
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a2) and w.runs(b) and w.line() == [a1]


def test_same_time_starts_leave_the_older_request_first_for_the_slot(w):
    c = w.ask(16, agent=C)
    a, b = w.ask(6), w.ask(6, agent=B)
    b2 = w.ask(8, agent=B, job_id=w.job("B2"), slots=["device"])
    a2 = w.ask(8, job_id=w.job("A2"), slots=["device"])
    w.clock["now"] += 1
    w.core.release_lease(c)
    assert w.runs(a) and w.runs(b) and w.line() == [b2, a2]
    assert "'B2' ahead of it" in w.row(a2)["reason"]


def test_a_job_for_the_cloud_changes_nothing_in_the_order_here(w):
    """Here only A waits, beside a command whose agent is not known. B waits for Colab."""
    running, a1, a2 = w.ask(16), w.ask(16), w.ask(16)
    jid = w.core.create_job({"session_id": w.sid[2]})["job_id"]
    w.core.db.update("jobs", "id", jid, {"waiter_pid": 1})
    unknown = w.ask(16, agent=None, job_id=jid)
    w.core.db.insert("capacity", {"backend": "colab", "data": '{"gpu_count": 0}'})
    cloud = w.ask(0, agent=B, backend="colab", gpu=True)
    w.clock["now"] += 60
    w.core.release_lease(running)
    assert w.runs(a1) and [x for x in w.line() if x != cloud] == [a2, unknown] and cloud in w.line()


def test_priority_comes_before_turns_and_a_kept_age_counts(w):
    w.ask(16)
    a = [w.ask(16) for _ in range(2)]
    urgent = w.ask(16, priority=1)
    b = w.ask(16, agent=B)
    assert w.line() == [urgent, a[0], b, a[1]]
    w.core.db.update("leases", "id", b, {"created_at": 1.8e9})      # (it took its old place back)
    assert w.line() == [urgent, b, a[0], a[1]]


@pytest.mark.parametrize("retry_first", [False, True])
def test_a_kept_place_is_not_an_extra_turn(w, retry_first):
    """A gives up on one build and asks for another while B waits. Whichever A starts first, B is next."""
    holder = w.ask(16, agent=C)
    place = {"key": "1" * 32, "agent": True}
    first = w.ask(16, job_id=w.core.create_job({"session_id": w.sid[2]})["job_id"])
    assert w.core.leave_queue(first, {"place": place})["kept_s"]
    other, b = w.ask(16), w.ask(16, agent=B)
    w.clock["now"] += 1
    if not retry_first:
        w.core.release_lease(holder)
    retry = w.ask(16, job_id=w.core.create_job({"session_id": w.sid[2]})["job_id"], place=place)
    assert w.row(retry)["created_at"] == w.row(first)["created_at"]
    if retry_first:
        w.core.release_lease(holder)
    running, waiting = (retry, other) if retry_first else (other, retry)
    assert w.runs(running) and w.line() == [b, waiting]
    w.core.release_lease(running)
    assert w.runs(b) and not w.runs(waiting)
    w.core.release_lease(b)
    assert w.runs(waiting)


@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("priority", [1, 2])
def test_a_turn_taken_while_a_retry_needs_a_slot_counts_after_restart(w, priority, change):
    slot, holder = w.ask(1, agent=C, slots=["device"]), w.ask(15, agent=C)
    place = {"key": "1" * 32, "agent": True}

    def ask():
        jid = w.core.create_job({"session_id": w.sid[2]})["job_id"]
        return w.ask(15, job_id=jid, slots=["device"], place=place)

    first = ask()
    assert w.core.leave_queue(first, {"place": place})["kept_s"]
    retry = ask()
    sid = w.core.register_session({"name": "other", "priority": priority})["session_id"]
    other, b = w.ask(15, session_id=sid), w.ask(15, agent=B)
    w.clock["now"] += 1
    w.core.release_lease(holder)
    assert w.runs(other) and not w.runs(b)
    if change:
        w.core.set_priority(sid, 3 - priority)  # A already took its turn at the original priority.
    w.core = coordinator(w.core.db.path, 16, 60.0)
    w.core.on_startup()
    w.core.release_lease(slot)
    assert w.row(retry)["created_at"] == w.row(first)["created_at"]
    # A's newer command took its turn, unless it ran at a different priority.
    next_up, last = (b, retry) if priority == 2 else (retry, b)
    assert w.line() == [next_up, last]
    w.core.release_lease(other)
    assert w.runs(next_up) and not w.runs(last)


@pytest.mark.parametrize("put_back", [False, True])
def test_a_command_started_while_queued_takes_its_turn_at_that_priority(w, monkeypatch, put_back):
    monkeypatch.setattr(core_pkg, "proc_started", lambda pid: w.clock["now"])
    monkeypatch.setattr(core_pkg, "waiter_gone", lambda *args: False)
    sid = w.core.register_session({"name": "other"})["session_id"]
    jid = w.core.create_job({"session_id": sid, "claims": True})["job_id"]
    w.core.db.update("jobs", "id", jid, {"waiter_pid": 1234567})
    if put_back:
        other = w.ask(16, session_id=sid, job_id=jid)
        assert w.runs(other)
        w.core.request_pause(jid)
        queued = w.row(other)
        assert queued["granted_at"] is None and queued.get("grant_priority") is None
        w.core.set_priority(sid, 3)
    holder = w.ask(16, agent=C)
    if put_back:
        w.core.request_resume(jid)
    else:
        other = w.ask(16, session_id=sid, job_id=jid)
    a, b = w.ask(16), w.ask(16, agent=B)
    assert w.runs(holder) and not w.runs(other)
    w.clock["now"] += 1
    w.core.progress(jid, {"pid": 1234568})
    assert w.runs(other)
    w.core.release_lease(other)
    w.core.set_priority(sid, 2 if put_back else 1)
    w.core = coordinator(w.core.db.path, 16, 60.0)
    w.core.on_startup()
    # Only a command that started at the default priority took A's turn here.
    first, last = (a, b) if put_back else (b, a)
    assert w.line() == [first, last]
    assert w.row(other)["grant_priority"] == (3 if put_back else 2)
    w.core.release_lease(holder)
    assert w.runs(first) and not w.runs(last)


@pytest.mark.parametrize("priority", [1, 2, None])
def test_turns_from_before_grant_priority_use_the_session_or_default(tmp_path, monkeypatch, priority):
    path = str(tmp_path / "old.db")
    with monkeypatch.context() as m:
        m.setattr(db_mod, "MIGRATIONS", [sql for sql in db_mod.MIGRATIONS if "grant_priority" not in sql])
        old = db_mod.DB(path)
    if priority is not None:
        old.insert("sessions", {"id": "s", "priority": priority})
    old.insert("leases", dict(id="other", agent=A, session_id="s", backend="mac", status="released", granted_at=3))
    assert "grant_priority" not in [r["name"] for r in old.q("PRAGMA table_info(leases)")]
    old.conn.close()
    core = coordinator(path)
    assert lease(core, "other")["grant_priority"] is None
    for p in (1, 2):
        rows = [dict(id=a, agent=a, backend="mac", priority=p, created_at=t) for a, t in ((A, 1), (B, 2))]
        assert next(core.in_turns(rows, core.db))[0]["agent"] == (B if p == (priority or 2) else A)


def test_whose_command_it_is(w, families, monkeypatch):  # noqa: F811
    limit = lambda *cmd: run_max_wait.Limit(cli.build_parser().parse_args(["run", "--"] + list(cmd)), list(cmd)).agent()  # noqa: E731
    for k in run_max_wait.AGENT_IDS:
        monkeypatch.delenv(k, raising=False)
    assert limit("make") is None
    monkeypatch.setenv(run_max_wait.AGENT_IDS[0], "one")
    one = limit("make")
    assert one == limit("npm", "test") and len(one) == 32
    monkeypatch.setenv(run_max_wait.AGENT_IDS[0], "two")
    assert limit("make") != one
    # without an id (and from a sandbox) the processes say it
    (pa, (a1, a2)), (_, (b1, _)) = families
    monkeypatch.setattr(order.leftover_kinds, "agent", lambda argv, exe="": argv[:2] == ["sh", "-c"])
    assert w.core._agent_process(a1) == w.core._agent_process(a2) != w.core._agent_process(b1)
    assert w.core._agent_process(a1).startswith("pid %d " % pa.pid)


# ------------------------------------------------------------------------------------------------ what it says
def test_the_place_is_explained_in_the_same_words_everywhere(w):
    w.ask(16)
    first = w.ask(16)
    jid = w.core.create_job({"session_id": w.sid[2], "label": "a"})["job_id"]
    lid = w.ask(16, job_id=jid)
    reason = lambda x: next(q["reason"] for q in w.core.queue() if q["id"] == x)  # noqa: E731
    assert reason(lid) == "waiting"                     # (nobody has passed it)
    later = w.ask(16, agent=B)
    assert w.line() == [first, later, lid] and reason(later) == "waiting"
    words = "waiting for the jobs ahead of it; agents take turns"
    rows = {l["id"]: l for l in w.core.explain_waits(w.core.db.q("SELECT * FROM leases ORDER BY created_at"))}
    assert (rows[lid]["position"], rows[lid]["reason"]) == (3, words)
    assert "number 3 in the queue (%s)" % words in run_wait.describe(rows[lid], w.clock["now"])
    assert [x[2:] for x in cli._active_jobs(w.core.build_state()) if x[0]["id"] == jid] == [(3, words)]
    assert words not in str(w.core.public_snapshot())


# ------------------------------------------------------------------------------------------------ held back
def test_a_job_that_waits_for_something_else_holds_up_nobody_and_keeps_its_age(w, monkeypatch):
    hold = {"why": "waiting for the slot 'simulator'"}
    monkeypatch.setattr(order, "HOLDS", [lambda core, l, granted: hold["why"] if l["cpu_cores"] == 3 else None])
    held = w.ask(3)
    full = w.ask(14)
    assert w.runs(full) and w.row(held)["reason"] == hold["why"] and w.core._lease_local[held]
    later = w.ask(4)
    assert w.line() == [held, later] and w.row(later)["reason"].startswith("waiting for CPU cores")
    assert hold["why"] not in str(w.core.public_snapshot())
    hold["why"] = None
    w.core.release_lease(full)
    assert w.runs(held) and w.row(held)["created_at"] < w.row(full)["created_at"]
    hold["why"] = "x"
    assert w.core.check_lease({"cpu_cores": 3, "ram_gb": 1}) == {"status": "queued", "reason": "x"}


def test_a_job_that_waits_for_the_gpu_holds_up_no_build(w):
    """A second training used to hold up every build until the first one ended, with cores and memory free."""
    first = w.ask(2, gpu=True)
    second = w.ask(2, agent=B, gpu=True)
    assert w.core.check_lease({"cpu_cores": 2, "ram_gb": 1})["status"] == "granted"
    build = w.ask(2, agent=C)
    assert w.runs(build) and not w.runs(second)
    assert "GPU is in use" in w.row(second)["reason"] and run_wait.what_for(w.row(second)["reason"]) == "the GPU"
    [waits] = [l for l in w.core.explain_waits(w.core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')")) if l["id"] == second]
    assert len(waits["held_by"]) == 1           # (the training, not the build)
    third = w.ask(1, gpu=True)
    w.core.release_lease(first)
    assert w.runs(second) and not w.runs(third)


def test_the_gpu_is_kept_for_the_first_that_waits_for_it(w):
    simulator = w.ask(1, slots=["simulator"])
    first = w.ask(1, agent=B, gpu=True, slots=["simulator"])
    second = w.ask(1, agent=C, gpu=True)
    assert not w.runs(second) and "GPU is kept for a job ahead" in w.row(second)["reason"]
    w.core.release_lease(simulator)
    assert w.runs(first) and not w.runs(second)
    w.core.release_lease(first)
    assert w.runs(second)


# ------------------------------------------------------------------------------------------------ many mixes
def test_turns_help_the_agent_with_few_jobs_and_change_nothing_for_one_alone():
    out = order_sim.compare(range(4))
    assert sum(out["turns"]["few"]) < sum(out["age"]["few"])
    alone = order_sim.compare(range(4), agents=1)
    assert alone["turns"] == alone["age"] and max(alone["age"]["wait"]) > 0


# ------------------------------------------------------------------------------------------------ a round of the queue
def test_a_job_that_is_held_back_takes_no_turn_from_its_agent(w, monkeypatch):
    space = {"free": 10.0}
    monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": space["free"], "total": 100.0})
    running = w.ask(16, agent=B)
    waits, small, next_b = w.ask(1, disk_gb=11), w.ask(16), w.ask(16, agent=B)
    for _ in range(2):
        w.ask(16, agent=B)                  # (B always has another one)
    w.core.release_lease(running)
    assert w.runs(small) and w.line()[:2] == [waits, next_b]
    # ...and A gets no more than its turns for it: an old job that waits for something else is no reason to go first
    again = w.ask(16)
    w.clock["now"] += 60
    w.core.release_lease(small)
    assert w.runs(next_b) and not w.runs(again)
    space["free"] = 100.0
    w.core.release_lease(next_b)
    assert w.runs(waits)                    # it has kept its age


def test_looking_at_the_queue_changes_nothing(w):
    looks = (lambda: w.core.explain_waits(w.core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') ORDER BY created_at")),
             lambda: w.core.check_lease({"cpu_cores": 1, "ram_gb": 1}), w.core.build_state, w.core.queue)
    w.ask(14)
    first, guess = w.ask(4), w.ask(8, guessed=["cpu_cores"])
    for look in looks:
        look()
    w.clock["now"] += 1801
    w.core.release_lease(first)             # only now is the guess the first one, and its patience begins
    assert not w.runs(guess)
    for _ in range(3):
        w.clock["now"] += 700
        for look in looks:
            look()
        w.core.schedule()
    assert w.runs(guess) and w.row(guess)["cpu_cores"] == 2


@pytest.mark.parametrize("what", ["schedule", "explain_waits"])
def test_a_round_reads_the_queue_once(w, what):
    """However many wait for a slot: this runs on the event loop."""
    w.ask(1, slots=["sim"])
    seen, reads = [], {}
    for n in (5, 10, 20):
        while len(w.line()) < n:
            w.ask(1, slots=["sim"], agent="%032x" % len(w.line()))
        rows = w.core.db.q("SELECT * FROM leases ORDER BY created_at")
        w.core.db.conn.set_trace_callback(seen.append)
        w.core.schedule() if what == "schedule" else w.core.explain_waits(rows)
        w.core.db.conn.set_trace_callback(None)
        reads[n] = (sum("l.status='queued'" in q for q in seen), sum("MAX(l.granted_at)" in q for q in seen))
        seen.clear()
    assert reads == {n: (1, n) for n in reads}


def test_what_is_remembered_of_a_waiting_job_goes_with_it(w, monkeypatch):
    monkeypatch.setattr(w.core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 10.0, "total": 100.0})
    held = [w.ask(1, disk_gb=20) for _ in range(3)]
    assert w.core._aside == set(held)
    for lid in held:
        w.core.release_lease(lid)
    assert not w.core._aside and not w.core._held


def test_time_behind_another_job_does_not_cut_a_guess(w):
    """fit_guess: what counts is how long nobody in front of it has held it up."""
    w.ask(14)
    guess = w.ask(8, guessed=["cpu_cores"])
    first = w.ask(16, priority=1)
    w.clock["now"] += learned.GUESS_PATIENCE_S + 100
    w.core.schedule()
    w.core.release_lease(first)
    assert not w.runs(guess)
    w.clock["now"] += learned.GUESS_PATIENCE_S - 1
    w.core.schedule()
    assert not w.runs(guess)
    w.clock["now"] += 1
    w.core.schedule()
    assert w.runs(guess) and w.row(guess)["cpu_cores"] == 2
    w.core.schedule()
    assert not w.core._guess_first          # (nothing is kept of one that runs)


# ------------------------------------------------------------------------------------------------ other programs hold the memory
def test_a_job_that_waits_for_other_programs_does_not_stop_the_queue(w):
    """64 GB, and other programs leave 20. The end of no job of ours lets the big one start, so a small one need not wait for it."""
    w.core.mac["ram_available_gb"] = 20.0
    big = w.ask(1, ram_gb=30)
    assert "other programs leave 18.4 GB for a job: waiting is unlikely to help" in w.row(big)["reason"]
    assert w.core.check_lease({"cpu_cores": 1, "ram_gb": 1})["status"] == "granted"
    small = w.ask(1, B)
    assert w.runs(small) and not w.runs(big) and w.line() == [big]
    second = w.ask(1, B)                                # (while one of ours runs, the big one has its place in front as always)
    assert not w.runs(second) and w.line() == [big, second]
    w.core.release_lease(small)
    assert w.runs(second) and not w.runs(big)
    third = w.ask(1, B)
    w.core.mac["ram_available_gb"] = 60.0               # the other program was closed
    w.core.schedule()
    assert w.runs(big) and w.runs(third)


@pytest.mark.parametrize("why", ["pressure", "stopped"])
def test_a_job_that_may_not_start_alone_yet_does_not_stop_the_queue(w, why, monkeypatch):
    """It fits, but not next to the headroom, and memory pressure is raised, or the guard stopped a job lately."""
    later = {"at": 1000.0}
    monkeypatch.setattr("loadcap.core.alone.time.monotonic", lambda: later["at"])
    w.core.mac.update(ram_available_gb=35.0, pressure="warn" if why == "pressure" else "normal")
    if why == "stopped":
        w.core._guard_stopped_at = w.clock["now"] - 60
    big = w.ask(1, ram_gb=30)
    assert ("once memory pressure is normal" if why == "pressure" else "it starts alone in about 9 min") in w.row(big)["reason"]
    small = w.ask(1, B)
    assert w.runs(small) and not w.runs(big)
    w.core.mac["pressure"], w.core._guard_stopped_at = "normal", 0
    second = w.ask(1, B)
    w.core.release_lease(small)
    assert w.row(big)["reason"].endswith("it starts alone if that stays so for 30 s") and not w.runs(second)
    later["at"] += 31
    w.core.schedule()
    assert w.runs(big) and not w.runs(second)           # (its turn is not lost)


def test_a_guess_that_other_programs_leave_no_room_for_does_not_stop_the_queue(w, monkeypatch):
    """Earlier runs of the build used 3 GB, so it isn't cut below 2, and that is not there. A small one of another agent fits alone."""
    later = {"at": 1000.0}
    monkeypatch.setattr("loadcap.core.alone.time.monotonic", lambda: later["at"])
    w.core.update_settings({"ram_headroom_gb": 1.5})
    w.core.mac.update(ram_total_gb=8.0, ram_available_gb=2.0)
    build = w.job("build")
    monkeypatch.setattr(w.core, "used_before", lambda jid: (3.0 if jid == build else 0, False))
    first = w.ask(1, ram_gb=4, job_id=build, guessed=["cpu_cores", "ram_gb"])
    small = w.ask(1, B, guessed=["cpu_cores", "ram_gb"])
    assert w.row(first)["reason"].startswith("needs 2.0 GB, and other programs leave 1.7 GB")
    later["at"] += 31
    w.core.schedule()
    assert w.runs(small) and not w.runs(first) and w.row(first)["ram_gb"] == 4      # (what it asked for is kept)
    second = w.ask(1, B)
    w.core.mac["ram_available_gb"] = 6.0
    w.core.release_lease(small)
    assert w.runs(first) and w.row(first)["ram_gb"] == 4 and not w.runs(second)


def test_a_guess_cut_to_leave_just_the_headroom_fits(w):
    """In floats 7.3 - 4.9 is less than 2.4: the guess stood aside ("would leave 2.4 GB free, under the 2.4 GB headroom")."""
    w.core.update_settings({"ram_headroom_gb": 2.4})
    w.core.mac.update(ram_total_gb=16.0, ram_available_gb=7.3, pressure="warn")
    guess = w.ask(1, ram_gb=6, guessed=["ram_gb"])
    assert w.runs(guess) and w.row(guess)["ram_gb"] == 4.9


def test_short_jobs_that_raise_the_memory_pressure_do_not_pass_a_job_for_ever(w, monkeypatch):
    """It fits alone with normal pressure. The last sample is from the time of the short job that has just ended, so it is raised each time."""
    later = {"at": 1000.0}
    monkeypatch.setattr("loadcap.core.alone.time.monotonic", lambda: later["at"])
    w.core.mac["ram_available_gb"] = 35.0
    short = w.ask(1, B)
    big, second = w.ask(1, ram_gb=30), w.ask(1, B)
    w.core.mac["pressure"] = "warn"
    w.core.release_lease(short)
    assert w.row(big)["reason"].endswith("it starts alone once memory pressure is normal") and not w.runs(second)
    w.core.mac["pressure"] = "normal"
    w.core.schedule()
    later["at"] += 31
    w.core.schedule()
    assert w.runs(big) and not w.runs(second)
    # (raised for longer than that, others raise it: then nobody waits behind it)
    w.core.release_lease(second)
    third, fourth = w.ask(1, ram_gb=30), w.ask(1)
    w.core.mac["pressure"] = "warn"
    w.core.release_lease(big)
    assert not w.runs(fourth)
    w.clock["now"] += 31
    w.core.schedule()
    assert w.runs(fourth) and not w.runs(third)


def test_memory_of_a_job_that_has_just_ended_is_not_taken_for_that_of_other_programs(w):
    first = w.ask(1)
    w.core.mac["ram_available_gb"] = 25.0               # (the job holds 35 GB, and the next sample is up to 2 s away)
    w.core.ram_now = lambda: {"ram_available_gb": 60.0 if w.row(first)["status"] == "released" else 25.0}
    big, small = w.ask(1, ram_gb=30), w.ask(1, B)
    assert w.line() == [big, small]
    w.core.release_lease(first)
    assert not w.runs(small) and w.line() == [big, small]
    w.core.mac["ram_available_gb"] = 60.0
    w.core.schedule()
    assert w.runs(big) and w.runs(small)
