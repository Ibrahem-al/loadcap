"""The lines for somebody who has just installed loadcap: what they will see of it on this computer (loadcap/first_day.py)."""
import pytest

from loadcap import check, doctor, first_day, job_words, system


def state(cores=8.0, ram=6.6, **more):
    st = {"mac": {"cores": 8}, "free": {"cpu_cores": cores, "ram_gb": ram}, "jobs": [], "jobs_left_out": 0,
          "limits": {"now": {"max_cpu_cores": 0, "max_ram_gb": 0, "max_mac_jobs": 0, "cpu_cap_pct": 0, "jobs_cap_pct": 0}}, "settings": {}}
    st.update(more)
    return st


@pytest.fixture(autouse=True)
def seen(monkeypatch):
    monkeypatch.setattr(first_day, "_seen", lambda: True)


def test_a_small_computer_is_told_that_builds_take_turns():
    out = first_day.lines(state())
    assert "`npm run build` asks for up to 4 cores and 4 GB the first time" in out[0] and "8 cores and 6.6 GB" in out[0]
    assert "take turns" in out[1] and "loadcap limits when active 50% " in out[2]


def test_a_big_computer_is_told_that_it_may_see_nothing():
    out = first_day.lines(state(cores=18.0, ram=37.0))
    assert "4 of them start at once, as without loadcap" in out[1]


def test_a_limit_of_jobs_counts_and_whoever_has_limits_is_not_told_about_them():
    now = dict(state()["limits"]["now"], max_mac_jobs=1)
    out = "\n".join(first_day.lines(state(cores=18.0, ram=37.0, limits={"now": now})))
    assert "take turns" in out and "limits" not in out
    assert "limits" not in "\n".join(first_day.lines(state(settings={"limit_rules": {"active": {"max_mac_jobs": 1}}})))


def test_where_nobody_can_tell_who_is_there_the_limit_holds_always(monkeypatch):
    monkeypatch.setattr(first_day, "_seen", lambda: False)
    assert "loadcap limits 50% " in first_day.lines(state())[2]


def test_only_until_the_first_job_of_the_user():
    doctors = [dict(label=label, resume_cmd=system.command_line(argv)) for label, argv in zip(job_words.TEST_LABELS, system.TEST_JOBS)]
    assert first_day.lines(state(jobs=doctors))
    assert first_day.lines(state(jobs=doctors + [dict(label="npm run build", resume_cmd="npm run build")])) == []
    assert first_day.lines(state(jobs_left_out=3)) == []
    assert first_day.lines(state(guard={"status": "tripped", "reason": "x"})) == []


@pytest.mark.parametrize("queue, told", [(check.OK, True), (check.TODO, False)])
def test_doctor_and_init_say_it_if_the_queue_works(monkeypatch, queue, told):
    monkeypatch.setattr(check, "queue_line", lambda say: (queue, "words"))
    monkeypatch.setattr(check, "agent_lines", lambda *_: [])
    monkeypatch.setattr(check, "_get", lambda *_: state())
    monkeypatch.setattr(doctor, "installed", lambda: [(check.OK, "coordinator", "runs")])
    for run in (check.show, doctor.run):
        out = []
        run(out.append)
        assert any(ln.startswith("What you will notice") for ln in out) is told
    monkeypatch.setattr(check, "_get", lambda *_: None)         # (an answer that can't be read ends nothing)
    out = []
    check.show(out.append)
    assert len(out) == 1


def test_init_says_it_after_the_first_job_too():
    """The README sends people to `loadcap init` for how many builds fit, after they have tried a build of their own."""
    st = state(jobs=[dict(label="npm run build", resume_cmd="npm run build")])
    assert first_day.lines(st) == [] and "take turns" in first_day.lines(st, always=True)[1]


def test_with_less_memory_than_a_build_asks_for_it_says_what_happens_then():
    out = first_day.lines(state(ram=1.4))
    assert "4 GB" in out[0] and "1.4 GB" in out[0] and "less than it asks for" in out[1] and "waits until there is more" in out[1]
