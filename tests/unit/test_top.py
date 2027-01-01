"""`loadcap top`: from GET /state to lines, what a key does, and that the terminal is left as it was."""
import copy
import json
import os
import re
import select
import socket
import subprocess
import sys
import time
import urllib.error

import pytest

from loadcap import cli, service, top

NOW = 1.9e9


class Nobody(object):
    """The agents of made-up jobs."""
    def __init__(self, agents=None):
        self.agents = agents or {}

    def of(self, job):
        return self.agents.get(job["id"])


def uses(cores, gb, **more):
    return {"use": dict({"used_cpu_cores": cores, "used_ram_gb": gb, "over_cpu_cores": None}, **more)}


def state(*jobs, **more):
    """jobs: (id, label, "granted" or "queued", fields of the job, fields of the lease)"""
    st = {"mac": {"cpu_pct": 41.6, "cores": 18, "ram_available_gb": 22.13, "ram_total_gb": 64.0, "swap_used_mb": 0.0},
          "settings": {"ram_headroom_gb": 8}, "sessions": [], "jobs": [], "leases": [], "queue": []}
    for i, (jid, label, status, job, lease) in enumerate(jobs):
        st["sessions"].append({"id": "s" + jid, "name": "shop", "priority": 2})
        st["jobs"].append(dict({"id": jid, "session_id": "s" + jid, "label": label, "state": "running", "cwd": "/w/shop", "reason": None,
                                "pid": 100 + i if status == "granted" else None, "started_at": NOW - 75 if status == "granted" else None,
                                "backend": "mac", "created_at": NOW - 80}, **job))
        l = dict({"id": "l" + jid, "job_id": jid, "session_id": "s" + jid, "status": status, "backend": "mac", "cpu_cores": 4.0, "ram_gb": 8.0,
                  "created_at": NOW - 80, "waiting_since": NOW - 80, "granted_at": NOW - 75}, **lease)
        st["leases"].append(l)
        if status == "queued":
            st["queue"].append(dict(l, position=len(st["queue"]) + 1, reason=l.get("reason", "waiting")))
    return dict(st, **more)


def build(job={}, **lease):
    """One job that runs."""
    return state(("j_1", "build", "granted", job, lease))


def rows(st, columns=80, agents=None, held=None, **kw):
    return top.lines(top.view(st, cli._active_jobs(st), agents or Nobody(), NOW, held), columns, **kw)


def shown(st, columns=80, agents=None, held=None, **kw):
    return [text for _k, text, _r in rows(st, columns, agents, held, **kw)]


TWO = state(("j_1", "web build", "granted", {"max_ram": 10.0, **uses(1.94, 2.06)}, {}),
            ("j_2", "e2e tests", "queued", {}, {"reason": "waiting for CPU cores (4 of your cap of 6 asked for)"}),
            ("j_3", "docs", "queued", {}, {"ram_gb": 1.0}))


def test_who_owns_what_and_why_the_others_wait():
    out = shown(TWO, agents=Nobody({"j_1": "claude"}), held={"lj_2": [{"label": "web build"}]})
    assert out[0] == "CPU 42% of 18 cores (4 asked for) | 22.1 of 64 GB free (8 asked for) | swap 0 MB"
    assert "only jobs started through loadcap" in " ".join(out)
    assert "  AGENT    FOLDER         ASKED     USED       LIMIT TIME   JOB" in out
    assert "  claude   shop           4c 8G     1.9c 2.1G  10G   1m15s  web build" in out
    assert "  1  -        shop           4c 8G     2    1m20s  e2e tests" in out
    assert "      waiting for CPU cores (4 of your cap of 6 asked for), held by 'web build'" in out
    assert out[-2:] == ["  2  -        shop           4c 1G     2    1m20s  docs", "      waiting for the jobs ahead of it"]


def test_both_limits_of_a_job():
    out = shown(state(("j_1", "build", "granted", {"max_cpu": 2.5, "max_ram": 10.0}, {}), ("j_2", "docs", "granted", {"max_cpu": 4.0}, {})))
    assert "2.5c 10G" in next(l for l in out if l.endswith("build")) and " 4c " in next(l for l in out if l.endswith("docs"))


def test_an_odd_command_of_one_job_breaks_nothing():
    assert "build" in "".join(shown(build({"resume_cmd": "x run -q --max-ram 1.2.3 -- y"})))


def test_what_is_not_known_is_left_out_and_never_zero():
    st = build({"use": None})
    row = shown(st)[-3]
    assert row.split() == ["-", "shop", "4c", "8G", "-", "1m15s", "build"] and "LIMIT" not in "".join(shown(st))
    # one of the two is known; the slots it holds are said
    out = shown(build(uses(None, 3.0), slots={"simulator": None}))
    assert " 4c 8G     3.0G " in out[-4] and out[-3] == "      holds simulator"
    out = shown(build(uses(9.0, 3.0, over_cpu_cores=9)))
    assert out[-3] == "      uses far more than it asked for: next time --cpu 9"
    out = shown(build(uses(9.0, 7.0, over_cpu_cores=9, over_ram_gb=7)))
    assert [l.strip() for l in out[-4:-2]] == ["uses far more than it asked for: next time --cpu 9 --ram 7", "now: `loadcap stop j_1` ends it"]


def test_an_older_coordinator_that_does_not_say_what_jobs_use():
    assert any("USED is empty" in l and "loadcap shutdown" in l for l in shown(build(), 200))
    assert "USED is empty" not in "".join(shown(build({"use": None}), 200))


def test_no_jobs_caps_and_the_guard():
    st = state(settings={"max_cpu_cores": 6, "max_ram_gb": 20, "max_mac_jobs": 1, "ram_headroom_gb": 4.8}, cpu_cap={"limit_pct": 50},
               heat={"limit_rpm": 2000}, guard={"status": "tripped", "reason": "swap grew 80 MB"})
    out = shown(st, 200)
    assert out[1] == ("queue totals: 6 cores | 20 GB | 1 job at once | live CPU target 50% | fans at most 2000 RPM | 4.8 GB stay free | "
                      "memory guard active: swap grew 80 MB")
    assert "Running, paused or stopped: nothing" in out and "In the queue: nothing" in out and "jobs: none" in out
    # without a limit, or with one above what there is: what there is, as in `loadcap limits`
    for caps in ({}, {"max_cpu_cores": 30, "max_ram_gb": 64}):
        assert shown(state(settings=dict(caps, ram_headroom_gb=8)), 200)[1] == \
            "queue totals: 18 cores (all there are) | 56 GB (the rest stays free) | 8 GB stay free"
    # what counts is the limit in force, also when it comes from a rule by situation
    st = state(limits={"now": {"max_cpu_cores": 2}, "rules": [{"when": "active", "in_force": True}, {"when": "battery", "in_force": False}]})
    assert shown(dict(st, settings={"max_cpu_cores": 6}), 200)[1] == \
        "queue totals: 2 cores | 64 GB (the rest stays free) | rules in force: when active"


@pytest.mark.parametrize("columns", [20, 40, 59, 60, 80, 200])
@pytest.mark.parametrize("label", ["x" * 300, "اختبار الدفع " * 9, "🧪👨‍👩‍👧é" * 40, "测试" * 60, "a\x1b[2J\nb\u202e"])
def test_no_line_is_wider_than_the_terminal(columns, label):
    st = state(("j_1", label, "granted", dict(uses(17.96, 123.4), cwd="/w/" + label.replace("\n", "")), {}), ("j_2", label, "queued", {}, {"reason": "r" * 300}))
    for line in shown(st, columns, Nobody({"j_1": "claude"})):
        assert top.width(line) <= columns and line.isprintable()


def test_widths():
    assert [top.width(t) for t in ("abc", "测试", "🧪", "e\u0301", "الدفع")] == [3, 4, 2, 1, 5]
    assert top.cut("测试测试", 5) == "测.." and top.pad("测", 4) == "测  " and top.cut("abc", 1) == "."
    assert [top.short(s) for s in (5, 65, 3700, 99 * 3600, 400 * 3600)] == ["5s", "1m05s", "1h01m", "99h00m", "16d"]


@pytest.mark.parametrize("cwd, name", [("/home/a/app/build", "app/build"), ("/home/a/app/cmake-build-debug", "app/cmake-build-debug"),
                                       ("/build", "build"), ("/home/a/builder", "builder"), ("", None)])
def test_a_build_folder_is_named_with_its_project(cwd, name):
    assert top.folders([{"id": "j", "cwd": cwd}]) == {"j": name}


def test_worktrees_with_the_same_folder_name_are_told_apart():
    st = state(("j_1", "a", "granted", {"cwd": "/t/one/app"}, {}), ("j_2", "b", "granted", {"cwd": "/t/two/app"}, {}),
               ("j_3", "c", "granted", {"cwd": "/t/web"}, {}))
    out = "\n".join(shown(st))
    assert " one/app " in out and " two/app " in out and " web " in out and "t/web" not in out


def test_the_session_is_named_beside_its_agent():
    st = state(("j_1", "a", "granted", {}, {}), ("j_2", "b", "granted", {}, {}), ("j_3", "c", "queued", {}, {}))
    st["sessions"][0]["name"], st["sessions"][2]["name"] = "test1", "nightly"       # (the second: named after its folder)
    who = Nobody({"j_1": "codex", "j_2": "codex"})
    out = shown(st, 100, who)
    assert any(l.startswith("  codex (test1) shop ") for l in out) and any(l.startswith("  codex         shop ") for l in out)
    assert any(l.startswith("  1  nightly ") for l in out)
    assert any(l.startswith("  codex    shop ") for l in shown(st, 64, who))        # (no room: the agent alone)


def test_the_message_names_whose_priority_changed():
    st = state(("j_1", "web build", "granted", {}, {}), ("j_2", "b", "granted", {}, {}), ("j_3", "c", "queued", {}, {}))
    st["jobs"][2]["session_id"] = st["leases"][2]["session_id"] = "sj_2"
    st["sessions"][1]["name"] = "test3"
    t, _ = a_top(st)
    t.key("+")
    assert t.message == "priority 1 (first) for 'web build'"
    t.key("down")
    t.key("-")
    assert t.message == "priority 3 (background) for all 2 jobs of session 'test3'"


def test_a_reservation_without_a_job_is_listed():
    st = state()
    st["sessions"] = [{"id": "s", "name": "codex", "priority": 1}]
    st["leases"] = [{"id": "l", "job_id": None, "session_id": "s", "status": "granted", "backend": "mac", "cpu_cores": 2, "ram_gb": 3,
                     "created_at": NOW - 5, "granted_at": NOW - 5}]
    assert "  codex    -              2c 3G     -          5s     (asked for without a job)" in shown(st)


def test_the_chosen_job_stays_in_sight():
    jobs = [("j_%d" % i, "job %d" % i, "queued", {}, {}) for i in range(30)]
    all_rows = rows(state(*jobs))
    for chosen in (0, 14, 29):
        seen = top.window(all_rows, 12, chosen)
        assert len(seen) == 12 and seen[0][1].startswith("CPU")
        assert [k for k, _t, r in seen if r == chosen] == ["row", "note"]
    assert top.window(all_rows, 500, 0) == all_rows


def test_keys():
    assert top.keys_in("\x1b[A\x1bOBkjp+=-\x1b[3~q\x03") == ["up", "down", "up", "down", "p", "+", "+", "-", "q", "q"]
    assert top.keys_in("\x1b[H\x1bOH\x1b[1~\x1b[7~g") == ["home"] * 5
    assert top.keys_in("\x1b[F\x1bOF\x1b[4~\x1b[8~G") == ["end"] * 5
    assert top.keys_in("\x1b[5~\x1b[6~") == ["page_up", "page_down"]
    assert top.keys_in("\x1b") == []


class Coordinator(object):
    def __init__(self, st):
        self.st, self.calls = copy.deepcopy(st), []         # (a test may change it, and TWO is for all of them)

    def __call__(self, method, path, body=None, timeout=10):
        if method == "GET":
            return self.st if path == "/state" else self.st["leases"]
        self.calls.append((path, body))
        return {"job_id": "x", "state": "running"}


def a_top(st):
    c = Coordinator(st)
    t = top.Top(c, cli._active_jobs, cli.connection_error_text)
    t.agents = Nobody()
    t.look()
    return t, c


def test_jumping_through_the_queue_only_changes_the_chosen_job():
    jobs = [("j_%d" % i, "job %d" % i, "queued", {}, {}) for i in range(30)]
    t, c = a_top(state(*jobs))
    for key, chosen in (("page_down", 10), ("page_down", 20), ("page_down", 29),
                        ("page_up", 19), ("page_up", 9), ("page_up", 0),
                        ("end", 29), ("home", 0)):
        assert t.key(key) and t.chosen() == chosen
        assert not t.asking and not c.calls


def test_stop_and_cancel_ask_first_and_mean_the_job_that_was_chosen():
    t, c = a_top(TWO)
    assert t.chosen() == 0 and t.key("s") and "Stop 'web build'? y / n" == t.foot(None, 79) and not c.calls
    t.key("n")
    t.key("down")
    t.key("c")
    c.st = state(("j_9", "new", "granted", {}, {}), ("j_2", "e2e tests", "queued", {}, {}))      # (the rows move meanwhile)
    t.look()
    t.key("y")
    assert c.calls == [("/jobs/j_2/cancel", {})]
    t.key("q")
    assert not t.key("q") or not t.asking


LONG = "編譯測試" * 12


def test_cancel_keeps_a_wide_character_in_the_smallest_terminal():
    t, _ = a_top(state(("j_1", LONG, "granted", {}, {})))
    t.key("c")
    foot = t.foot(None, 19)
    assert "編" in foot and foot.endswith("y/n") and top.width(foot) < 20


@pytest.mark.parametrize("columns", [24, 46, 80])
@pytest.mark.parametrize("name", [LONG, "x" * 90, "short"])
def test_the_question_always_shows_its_keys_and_the_name(columns, name):
    t, _ = a_top(state(("j_1", name, "granted", {}, {})))
    for key, word in (("s", "Stop '"), ("c", "Cancel '")):
        t.key(key)
        foot = t.foot(None, columns - 1)
        assert foot.startswith(word + name[0]) and foot.endswith("'? y / n") and top.width(foot) < columns
        t.key("n")


@pytest.mark.parametrize("columns", [46, 60, 61, 69, 70, 80, 120])
def test_the_name_of_a_job_has_room_in_every_terminal(columns):
    st = state(("j_1", LONG, "granted", dict(uses(17.9, 12.3), max_ram=10.0), {}),
               ("j_2", LONG, "granted", {"state": "needs_relaunch"}, {}), ("j_3", LONG, "queued", {}, {}))
    out = shown(st, columns)
    named = [l for l in out if "編" in l]
    assert len(named) == 3 and all("編譯測試編譯測" in l for l in named)
    assert "needs relaunch" in "\n".join(out)
    # the folder goes first, then the agent
    head = next(l for l in out if " ASKED" in l)
    assert ("FOLDER" in head) == (columns >= 70) and ("AGENT" in head) == (columns >= 61)


@pytest.mark.parametrize("columns, height", [(46, 13), (46, 5), (20, 5), (80, 7)])
def test_the_chosen_job_is_there_in_a_small_window(columns, height):
    jobs = [("j_%d" % i, LONG, "granted" if i < 3 else "queued", {}, {"reason": "waiting for CPU cores (6 of 6 asked for)"}) for i in range(10)]
    st = state(*jobs, settings={"max_cpu_cores": 6, "max_ram_gb": 20, "max_mac_jobs": 3, "ram_headroom_gb": 8},
               cpu_cap={"limit_pct": 50}, heat={"limit_rpm": 2000})
    for chosen in range(10):
        seen = top.window(rows(st, columns), height, chosen)
        assert len(seen) == height and seen[0][1].startswith("CPU")
        assert [t for k, t, r in seen if r == chosen and k == "row" and "編" in t]


@pytest.mark.parametrize("by, columns", [("heat", 80), ("user", 48)])
def test_a_paused_jobs_slots_and_how_it_goes_on_fit_in_the_terminal(by, columns):
    jid = "j_123456789abc"
    paused = dict(by=by, since=NOW - 60, cpu_cores=3, ram_gb=2, slots=["simulator", "test-db"], waiting=1)
    st = state((jid, "ui checks", "granted", {"state": "paused", "paused": paused}, {}))
    output = rows(st, columns)
    assert all(top.width(text) <= columns for _, text, _ in output)
    notes = [text.strip() for kind, text, _ in output if kind == "note"]
    if by == "heat":
        assert "the slots simulator, test-db, goes on by itself" in " ".join(notes)
    else:
        assert any("`loadcap resume %s`" % jid in line for line in notes)
        assert any("`loadcap stop %s`" % jid in line for line in notes)


def test_a_short_window_keeps_the_chosen_jobs_pause_commands_in_view():
    jid = "j_123456789abc"
    paused = dict(by="user", since=NOW - 4260, cpu_cores=3, ram_gb=4.5, slots=["test-db", "simulator"], waiting=1)
    st = state((jid, LONG, "granted", {"state": "paused", "paused": paused, "use": None}, {}),
               ("j_2", "checks", "queued", {"use": None}, {"reason": "waiting for the slot simulator"}))
    seen = top.window(rows(st, 40), 9, 0)  # 40 by 10, one line for the keys
    assert len(seen) == 9 and seen[0][1].startswith("CPU")
    assert any(k == "row" and r == 0 for k, _, r in seen)
    for action in ("resume", "stop"):
        assert any("`loadcap %s %s`" % (action, jid) in text for _, text, r in seen if r == 0)


def test_pause_resume_and_priority():
    t, c = a_top(TWO)
    t.key("p")
    c.st["jobs"][0]["state"] = "paused"
    t.look()
    t.key("p")
    t.key("+")
    c.st["jobs"][0]["state"] = "running"
    t.id = "j_2"
    t.key("p")          # (it waits: it keeps its place, and doesn't start before Resume)
    c.st["jobs"][1].update(state="paused", reason="user")
    c.st["queue"][0]["reason"] = "paused; `loadcap resume j_2` lets it go on"
    t.look()
    row = next(r for r in t.v["waiting"] if r["id"] == "j_2")
    assert row["state"] == "paused" and row["position"] == 1 and row["notes"] == ["paused; `loadcap resume j_2` lets it go on"]
    t.key("p")
    t.key("-")
    assert c.calls == [("/jobs/j_1/pause", {}), ("/jobs/j_1/resume", {}), ("/sessions/sj_1/priority", {"priority": 1}),
                       ("/jobs/j_2/pause", {}), ("/jobs/j_2/resume", {}),
                       ("/sessions/sj_2/priority", {"priority": 3})]
    assert not t.key("q")


@pytest.mark.parametrize("key", ["p", "+", "-"])
def test_a_key_for_a_job_that_has_just_ended_does_nothing_to_another(key):
    t, c = a_top(state(*((i, "job " + i, "granted", {}, {}) for i in ("j_1", "j_2", "j_3"))))
    t.chosen()
    t.key("down")
    t.chosen()
    c.st = state(*((i, "job " + i, "granted", {}, {}) for i in ("j_1", "j_3")))
    t.look()
    t.chosen()          # (it is on the screen before the key comes)
    t.key(key)
    assert not c.calls and t.message == "'job j_2' has ended; chosen now: 'job j_1'"
    t.key(key)
    assert len(c.calls) == 1 and "job j_1" in t.message and "x:" not in t.message


def test_without_a_terminal_it_has_the_usual_size(monkeypatch):
    for e in (OSError(25, "Inappropriate ioctl for device"), ValueError("bad file descriptor")):       # (the second one: Windows)
        def refuse(*_a, e=e):
            raise e
        with monkeypatch.context() as m:
            m.setattr(top.os, "get_terminal_size", refuse)
            assert top.Screen.size() == (80, 24)


def test_no_answer_is_never_shown_as_now():
    t, _ = a_top(TWO)
    assert t.foot(None, 79) == top.HELP and t.foot(None, 45) == top.SHORT_HELP
    assert not t.alert(None, 79) and t.alert("cannot reach it", 79)[0][1] == "NO ANSWER for 0 s: what you see is old"
    assert t.foot("cannot reach it", 79) == "cannot reach it"
    # also after a key, and while a question is open; and it is the first line of the smallest window
    t.key("s")
    t.key("y")
    assert "stop requested" in t.foot(None, 79) and t.foot("cannot reach it", 79) == "cannot reach it"
    t.key("s")
    assert t.foot("cannot reach it", 79).endswith("y / n")
    seen = top.window(t.alert("cannot reach it", 46) + top.lines(t.v, 46), 5, 0)
    assert seen[0][1].startswith("NO ANSWER") and any("web build" in l[1] for l in seen)


def run_top(monkeypatch, api, *args):
    monkeypatch.setattr(cli, "api", api)
    with pytest.raises(SystemExit) as e:
        cli.main(["top"] + list(args))
    return e.value.code


def test_a_slow_lease_lookup_keeps_the_latest_job_states(monkeypatch, capsys):
    def api(method, path, timeout):
        assert method == "GET"
        if path == "/leases":
            raise socket.timeout("timed out")
        assert path == "/state"
        return state(("j_1", "web build", "granted", {"state": "pausing", "exit_after_save": True}, {}),
                     ("j_2", "tests", "queued", {}, {"reason": "waiting for CPU cores"}))
    assert run_top(monkeypatch, api, "--once") == 0
    out = capsys.readouterr().out
    assert "[stopping] web build" in out and "waiting for CPU cores" in out
    assert "timed out" in out and "held by" not in out


@pytest.mark.parametrize("args", [["--once"], []])
def test_without_a_terminal_it_prints_once_and_plainly(monkeypatch, capsys, args):
    assert run_top(monkeypatch, Coordinator(build()), *args) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and re.search(r"^  j_1 +- +shop +4c 8G +- +\S+ +build$", out, re.M)


def test_a_terminal_that_cannot_do_it_gets_one_look_and_the_reason(monkeypatch, capsys):
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    for term, words in (("dumb", "TERM is dumb"), ("", "TERM is not set")):
        monkeypatch.setenv("TERM", term)
        assert run_top(monkeypatch, Coordinator(build())) == 0
        got = capsys.readouterr()
        assert words in got.err and "build" in got.out
        assert run_top(monkeypatch, Coordinator(state()), "--once") == 0 and not capsys.readouterr().err       # (asked for)


def test_coordinator_down_and_in_a_sandbox(monkeypatch, capsys):
    def down(*_a, **_k):
        raise urllib.error.URLError("Connection refused")
    assert run_top(monkeypatch, down, "--once") == 1
    err = capsys.readouterr()
    assert "start it with `loadcap start`" in err.err and "Running" not in err.out
    t, _ = a_top(TWO)       # (the live view cuts it at the width of the terminal)
    assert "`loadcap start`" in top.cut(t.foot(err.err.strip(), 79), 79)
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    assert run_top(monkeypatch, down) == 1
    assert service.works_in_a_sandbox() in capsys.readouterr().err


# (in a terminal of its own: every way out has to put the terminal back)
LIVE = """
import json, signal, sys
from loadcap import cli, top
signal.signal(signal.SIGINT, signal.default_int_handler)        # (ignored in what a shell has started with &)
state = json.loads(sys.argv[1])
calls = []
def api(method, path, body=None, timeout=10):
    calls.append(path)
    if sys.argv[2] == "breaks" and len(calls) > 1:
        raise RuntimeError("a bug")
    return state
class A: once = False
sys.exit(top.main(A, api, cli._active_jobs, cli.connection_error_text))
"""


@pytest.mark.skipif(os.name == "nt", reason="no terminals of this kind on Windows")
@pytest.mark.parametrize("how, code", [("q", 0), ("INT", 0), ("TERM", 143), ("breaks", 1)])
def test_the_terminal_is_left_clean(how, code):
    import pty
    import signal
    import termios
    mine, its = pty.openpty()
    try:
        before = termios.tcgetattr(its)
        p = subprocess.Popen([sys.executable, "-c", LIVE, json.dumps(build()), how], stdin=its, stdout=its,
                             stderr=subprocess.DEVNULL, start_new_session=True,
                             env=dict(os.environ, TERM="xterm", PYTHONPATH=os.pathsep.join(sys.path)))
        out, end, sent = b"", time.time() + 30, False
        while time.time() < end and p.poll() is None:
            if select.select([mine], [], [], 0.1)[0]:
                out += os.read(mine, 65536)
            if b"build" in out and not sent and how != "breaks":
                sent = True
                os.write(mine, b"q") if how == "q" else p.send_signal(getattr(signal, "SIG" + how))
        while select.select([mine], [], [], 0.2)[0]:
            out += os.read(mine, 65536)
        assert p.wait(5) == code and b"\x1b[?1049h" in out
        assert out.endswith(b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
        after, flags = termios.tcgetattr(its), termios.ECHO | termios.ICANON | termios.ISIG     # (macOS sets PENDIN by itself)
        assert after[:3] == before[:3] and after[3] & flags == before[3] & flags and after[6] == before[6]
    finally:
        os.close(mine)
        os.close(its)


def test_narrow_cancel_shows_truncation_and_keeps_the_original_job_after_rename():
    prefix = "a\u0323\u0302"
    t, c = a_top(state(("j_7", prefix + "漢字語", "granted", {}, {})))
    t.key("c")
    c.st = state(("j_7", "renamed", "granted", {}, {}))
    t.look()
    t.chosen()
    foot = t.foot(None, 19)
    t.key("y")
    assert c.calls == [("/jobs/j_7/cancel", {})]
    assert foot == "Cancel '%s漢..'? y/n" % prefix, foot


def test_a_long_reason_is_readable_to_its_end_in_a_narrow_terminal():
    """It ended after 72 characters in "..": what to do about the wait comes behind that."""
    reason = "needs 4.0 GB, and other programs leave 2.2 GB for a job: waiting is unlikely to help. Close some of them " \
             "(an agent asks its user first), or ask for less RAM if the command needs less"
    out = rows(state(("j_1", "build", "queued", {}, {"reason": reason})))
    assert reason in " ".join(text.strip() for kind, text, _r in out if kind == "note") and max(top.width(text) for _k, text, _r in out) <= 80
    gone = " ".join(l.strip() for l in shown(build({"unwaited": "run_gone"})))
    assert "`loadcap cancel j_1` ends it" in gone
