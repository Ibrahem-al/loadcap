"""Under which run the numbers of a cloud job are kept (Core._relayed_runs)."""
import pytest

from loadcap.core import Core
from loadcap.db import DB


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "r.db")))
    c.sessions = [c.register_session({"name": "s%d" % i})["session_id"] for i in range(2)]
    return c


def job(core, label, session=0, **more):
    return core.create_job(dict({"session_id": core.sessions[session], "label": label, "backend": "colab"}, **more))["job_id"]


def send(core, jid, run, inline):
    if inline:
        core.apply_relay_item(jid, {"step": 2, "run": run, "metrics": {"loss": 0.1}})
    else:
        core.apply_relay_item(jid, {"kind": "metrics", "metrics": [{"run": run, "step": 2, "name": "loss", "value": 0.1, "source": "user"}]})
    return core.db.one("SELECT run, source FROM metrics WHERE job_id=? ORDER BY id DESC LIMIT 1", (jid,))


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("session", [0, 1])
@pytest.mark.parametrize("points", [False, True])
def test_the_curve_of_another_job_stays_as_it_is(core, inline, session, points):
    a, b = job(core, "a"), job(core, "b", session)
    if points:
        core.add_metrics({"job_id": b, "session_id": core.sessions[session], "run": "b", "name": "loss", "step": 1, "value": 0.5})
    assert send(core, a, "b", inline) == {"run": "b (%s)" % a, "source": "agent"}
    assert core.metric_series().get("b|loss", {}).get("points", []) == ([[1.0, 0.5]] if points else [])


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("run, label, more", [
    (None, "x", {}), ("", "x", {}), ("new", "x", {}),
    ("both", "part 2", {"session": 1}),         # two jobs of one session draw one curve
    ("both", "both", {}),                           # a new session goes on with it, and says so in the label
])
def test_what_a_job_may_draw_in(core, inline, run, label, more):
    first = job(core, "part 1", 1)
    send(core, first, "both", inline)
    assert send(core, job(core, label, **more), run, inline)["run"] == (run or label)


def test_another_tab_or_no_session_is_another(core):
    tabs = [core.create_tab({"title": t, "session_id": core.sessions[0]})["tab_id"] for t in "xy"]
    a = job(core, "a", tab_id=tabs[0])
    send(core, a, "r", False)
    b, c = job(core, "b", tab_id=tabs[1]), job(core, "c")
    core.db.update("jobs", "id", c, {"session_id": None})
    assert [send(core, j, "r", False)["run"] for j in (b, c)] == ["r (%s)" % b, "r (%s)" % c]


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("label, mine, run", [("x | y", "a", "x "), ("a|b", "a", None)])
def test_a_bar_in_a_name_does_not_make_it_another_curve(core, inline, label, mine, run):
    """(the dashboard knows a curve as "<run>|<name>")"""
    a, b = job(core, mine), job(core, label)
    core.apply_relay_item(b, {"step": 1, "metrics": {"loss": 0.5}})
    name = label.split("|", 1)[1] + "|loss"
    core.apply_relay_item(a, {"step": 9, "run": run, "metrics": {name: 9}} if inline else
                          {"kind": "metrics", "metrics": [{"run": run, "step": 9, "name": name, "value": 9}]})
    series = core.metric_series()
    assert len(series) == 2 and series[label + "|loss"]["points"] == [[1.0, 0.5]]
