"""What the dashboard says about limits (web/src/limits.js), on the state of a real core and next to what `loadcap limits` says.

The functions run in node, as they are in the sources. The components around them (limits.jsx) are not tested here."""
import json
import os
import shutil
import subprocess

import pytest

from loadcap import cli, job_words, limits_cmd, report, run_limits, run_wait
from loadcap.core import disk, job_limits, when
from loadcap.core.validate import ApiError

import test_limits

WEB = os.path.join(os.path.dirname(__file__), "..", "..", "web", "src")
core, there, job = test_limits.core, test_limits.there, test_limits.job       # (16 cores, 60 GB for jobs, somebody at the computer)
pytestmark = pytest.mark.skipif(not shutil.which("node") or not os.path.isdir(WEB), reason="needs node and the dashboard's sources")


def js(expression, *values, **kw):
    """The value (awaited) of a JavaScript expression with everything of limits.js, or of `module`, in it as L; values: $0, $1, ..."""
    # (given as text: node takes a drive letter for a scheme, and reads package.json only for files below web/)
    url = "file://" + os.path.realpath(os.path.join(WEB, kw.get("module", "limits.js"))).replace(os.sep, "/")
    code = "import * as L from %s; import { readFileSync } from 'node:fs'; const v = JSON.parse(readFileSync(0, 'utf8'));" \
           "const f = new Function('L', ...v.map((_, i) => '$' + i), 'return ' + %s);" \
           "process.stdout.write(JSON.stringify((await f(L, ...v)) ?? null));" % (json.dumps(url), json.dumps(expression))
    r = subprocess.run(["node", "--input-type=module", "-e", code], input=json.dumps(values, default=str).encode(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert r.returncode == 0, r.stderr.decode()
    return json.loads(r.stdout.decode())


def rows_of(st):
    """The lines of the page's limits, by their setting."""
    return {r["key"]: r for r in js("L.limitRows($0)", st)}


def held_by(c, lid):
    """The labels of the jobs that the dashboard names as holding what this lease waits for."""
    st = c.build_state()
    row = next(q for q in st["queue"] if q["id"] == lid)
    return [x.strip("\u201c\u201d") for x in js("L.holdersOf($1, $0).map((h) => L.leaseLabel($0, h.lease))", st, row)]


@pytest.mark.parametrize("settings", [
    {}, {"max_cpu_cores": 6, "max_ram_gb": 24, "max_mac_jobs": 3, "start_below_pct": 70}, {"max_cpu_cores": 30, "max_ram_gb": 63},
    {"max_cpu_cores": 8, "limit_rules": {"active": {"max_cpu_cores": 4, "max_ram_gb": 16}, "battery": {"max_mac_jobs": 1}}}])
def test_the_card_has_the_numbers_of_loadcap_limits(core, settings):
    core.update_settings(settings)
    job(core, "a", 2, 3), job(core, "b", 1, 1)
    st = core.build_state()
    rows = rows_of(st)
    for key, cli_row in limits_cmd.BY_SETTING.items():
        if key in limits_cmd.LIVE_CAPS:         # (no total of the queue)
            continue
        said = cli_row(st)
        if key in ("keep_disk_gb", "start_below_pct") and not said["limit"]:
            assert key not in rows          # (off, as it is by default: no line on the page)
            continue
        assert (rows[key]["limit"], rows[key]["asked"], rows[key]["what"]) == (said["limit"], said["asked"], said["what"])


def test_the_memory_on_the_card_can_be_requested_after_a_refusal(core):
    core.mac.update(ram_total_gb=7.99, ram_available_gb=7.99)
    core.update_settings({"ram_headroom_gb": 1.5})
    assert test_limits.ask(core, ram=7)[1]["status"] == "refused"
    shown = rows_of(core.build_state())["max_ram_gb"]["limit"]
    assert test_limits.ask(core, ram=shown)[1]["status"] == "granted"
    assert shown == 6.49


@pytest.mark.parametrize("label", ["6.49 GB", "6655 MB", "6561 MB"])
def test_the_memory_confirmed_in_settings_can_be_requested(core, label):
    before = core.build_state()
    patch = {"max_ram_gb": cli._parse_memory_gb(label)}
    core.update_settings(patch)
    words = js("L.changeWords($0, $1, $2)", before, core.build_state(), patch)
    shown = words[0].split("Memory: ")[1].split(" now in force")[0]
    assert test_limits.ask(core, ram=cli._parse_memory_gb(shown))[1]["status"] == "granted"
    assert shown == label
    assert js("L.capsWords($0)", patch) == label + " of memory"


def test_a_cap_that_fits_before_rounding_still_counts_when_memory_is_busy(core):
    core.mac.update(ram_total_gb=8, ram_available_gb=3)
    core.update_settings({"ram_headroom_gb": 1152 / 1024, "max_ram_gb": 7039 / 1024})
    row = rows_of(core.build_state())["max_ram_gb"]
    assert row["limit"] == 7039 / 1024 and row["source"] == "set by you"
    assert core.check_lease({"ram_gb": row["limit"]})["status"] == "queued"
    core.mac["ram_available_gb"] = 8
    assert core.check_lease({"ram_gb": row["limit"]})["status"] == "granted"


def test_removing_a_memory_cap_does_not_put_a_smaller_job_over_the_limit(core):
    core.mac.update(ram_total_gb=7.99, ram_available_gb=7.99)
    core.update_settings({"ram_headroom_gb": 1.5, "max_ram_gb": 6.48})
    job(core, "build", ram=6.48)
    before = core.build_state()
    patch = {"max_ram_gb": 0}
    core.update_settings(patch)
    after = core.build_state()
    assert "over it now" not in " ".join(js("L.changeWords($0, $1, $2)", before, after, patch))
    assert not rows_of(after)["max_ram_gb"]["full"]


def test_the_card_says_where_a_limit_comes_from(core):
    core.update_settings({"max_cpu_cores": 8, "max_ram_gb": 100, "limit_rules": {"active": {"max_cpu_cores": 4}}})
    rows = {k: r["source"] for k, r in rows_of(core.build_state()).items()}
    assert rows["max_cpu_cores"] == "your rule while you are at the computer; at all times 8"
    assert rows["max_ram_gb"] == "all but the memory kept free (you set 100 GB)" and rows["max_mac_jobs"] == "not set"


def test_situations_have_the_words_of_the_queue():
    for name in list(when.WORDS) + ["22:00-07:00"]:
        assert js("L.whenWords($0)", name) == when.words(name)


def test_only_jobs_whose_end_helps_are_named(core):
    core.update_settings({"max_cpu_cores": 6, "limit_rules": {"active": {"max_cpu_cores": 4}}})
    job(core, "big", 3), job(core, "small", 1), job(core, "no cores", 0)
    waits, behind, too_big = job(core, "waits", 2), job(core, "behind", 1), job(core, "too big for the rule", 5)
    assert held_by(core, waits) == ["big", "small"] == held_by(core, behind)        # (only the rule keeps both from starting)
    assert held_by(core, too_big) == []
    core.update_settings({"limit_rules": None, "max_cpu_cores": 5})
    core.schedule()
    assert held_by(core, waits) == ["big", "small"] and held_by(core, behind) == [] == held_by(core, too_big)       # (in line)


def test_the_state_says_who_holds_up_nobody(core):
    """...so that the page doesn't have to tell it from the words of a reason (web/scripts/check-controls.mjs has the page's side)."""
    core.update_settings({"max_cpu_cores": 5, "limit_rules": {"active": {"max_ram_gb": 8}}})
    job(core, "runs", 4, slots=["db"])
    big, slot = job(core, "too big for the rule", 2, 20), job(core, "no slot", 1, slots=["db"])
    paused, waits, behind = job(core, "paused", 2), job(core, "next", 2), job(core, "behind", 1)
    core.request_pause(next(l["job_id"] for l in core.queue() if l["id"] == paused))
    held = lambda: {l["id"]: l["held_back"] for l in core.build_state()["queue"]}      # noqa: E731
    assert held() == {big: True, slot: True, paused: True, waits: False, behind: False}
    core.update_settings({"limit_rules": None})
    core.schedule()
    assert held()[big] is False             # (the rule is over: now it is the first, and the others wait behind it)
    assert "held_back" not in json.dumps(core.public_snapshot())


def test_the_page_says_that_the_limits_are_locked(core):
    st = core.build_state()
    assert js("L.lockWords($0)", st) is None
    st["limits"]["locked"] = True
    assert js("L.lockWords($0)", st) == limits_cmd.lock_lines(st)[0]


@pytest.mark.parametrize("patch", [{"max_cpu_cores": 4}, {"max_ram_gb": 10}, {"ram_headroom_gb": 50}, {"max_mac_jobs": 1}])
def test_the_page_asks_before_a_limit_refuses_what_waits(core, patch):
    job(core, "all", 16)
    big, small = job(core, "big", 8, 20), job(core, "small", 1, 1)
    before = core.build_state()
    said = js("L.wouldRefuse($0, $1).map((l) => l.id)", before, patch)
    core.update_settings(patch)
    core.schedule()
    after = core.build_state()
    refused = [l["id"] for l in after["leases"] if l["status"] == "refused"]
    assert said == refused and small not in refused and refused in ([], [big])
    words = " ".join(js("L.changeWords($0, $1, $2)", before, after, patch))
    assert ("Refused, as it can never start now: \u201cbig\u201d" in words) == bool(refused)


@pytest.mark.parametrize("patch, rule", [
    ({"max_cpu_cores": 4}, None), ({"ram_headroom_gb": None}, None), ({"ram_headroom_gb": 9}, None), ({"max_ram_gb": 0}, None),
    ({"max_cpu_cores": 3, "max_mac_jobs": 2}, "active"), ({"max_cpu_cores": 3}, "22:00-07:00"), (None, "active"),
    ({"cpu_cap_pct": 0, "jobs_cap_pct": 30}, None), ({"cpu_cap_pct": 0, "jobs_cap_pct": 30}, "active"), ({"cpu_cap_pct": 40, "jobs_cap_pct": 0}, "22:00-07:00")])
def test_undo_brings_back_what_was_there(core, patch, rule):
    core.update_settings({"max_ram_gb": 20, "ram_headroom_gb": 6, "limit_rules": {"active": {"max_cpu_cores": 5, "cpu_cap_pct": 60}}})
    before = core.build_state()
    core.update_settings({"limit_rules": {rule: patch}} if rule else patch)
    assert core.settings() != before["settings"]
    core.update_settings(js("L.undoPatch($0, $1, $2)", before, patch or {}, rule))
    assert core.settings() == before["settings"]


def test_the_words_after_a_change(core):
    core.update_settings({"max_cpu_cores": 8})
    job(core, "a", 6)
    before = core.build_state()
    core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 4, "max_ram_gb": 16}}})
    words = js("L.changeWords($0, $1, $2, 'active')", before, core.build_state(), {"max_cpu_cores": 4, "max_ram_gb": 16})
    assert words == [
        "Rule while you are at the computer: 4 CPU cores, 16 GB of memory. In force: keyboard or mouse used in the last 5 minutes.",
        "CPU cores: 4 now in force (your rule while you are at the computer; at all times 8), was 8.",
        "Memory: 16 GB now in force (your rule while you are at the computer), was 60 GB.",
        "Running jobs are over it now. They run on; new jobs wait until enough of them have ended."]


def test_asked_used_and_limit_of_a_job():
    use = {"asked_cpu_cores": 1, "asked_ram_gb": 2, "used_cpu_cores": 3.1, "used_ram_gb": 2.5, "over_cpu_cores": 3}
    assert js("L.useWords({ use: $0 })", use) == {"asked": "1 core, 2 GB", "used": "3.1 cores, 2.5 GB", "limit": None}
    assert js("L.overUse($0)", use) == [{"what": "cores", "short": "Uses about 3 cores, asked for 1", "flag": "--cpu 3"}]
    assert js("L.overUse($0)", dict(use, over_cpu_cores=None, used_ram_gb=3.6, over_ram_gb=4)) == [
        {"what": "memory", "short": "Uses 3.6 GB of memory, asked for 2", "flag": "--ram 4"}]
    more = js("L.useWords({ max_cpu: 4, max_ram: 8, use: $0 })", dict(use, used_cpu_cores=None, used_ram_gb=None))
    assert more["limit"] == "4 cores, 8 GB" and more["used"] is None
    assert js("L.useWords({ use: null })") is None


def test_what_the_owner_has_to_know_about_a_job_is_said_as_in_status():
    job = {"state": "running", "max_cpu": 2, "max_cpu_problem": "it sits in a terminal", "max_ram": 4, "max_ram_problem": "its watcher was ended",
           "use": None}
    notes = js("L.jobNotes($0, {})", job)
    assert [n["short"] for n in notes] == ["CPU limit not held", "Memory limit not held"]
    assert [n["long"].lower() for n in notes] == [s.lower() for s in run_limits.not_held(job)]
    assert not js("L.jobNotes($0, {})", dict(job, max_cpu_problem=None, max_ram_problem=None))
    assert not js("L.jobNotes($0, {})", dict(job, state="finished"))
    # the guard asks a job first when it uses a sixteenth of the machine's memory more than it asked for
    for used, first in ((7.9, False), (8.1, True)):
        use = {"asked_ram_gb": 4, "used_ram_gb": used, "over_ram_gb": 9}
        notes = js("L.jobNotes($0, { mac: { ram_total_gb: 64 } })", {"state": "running", "use": use})
        assert [n["long"] for n in notes] == (["When memory runs short, the guard stops such jobs first"] if first else [])


def test_slots_and_disk_have_a_line_once_they_are_used(core, monkeypatch):
    monkeypatch.setattr(core, "disk_look", lambda path: {"dev": 1, "mount": "/", "free": 30.0, "total": 100.0})
    assert not [k for k in rows_of(core.build_state()) if k.startswith("slot") or "disk" in k]
    core.update_settings({"keep_disk_gb": 10, "slots": {"port": {"values": ["3907", "3908"]}, "db": {"places": 3}}})
    job(core, "a", slots=["simulator"]), job(core, "b", slots=["port", "db"])
    rows = rows_of(core.build_state())
    assert [(rows["slot:" + n]["asked"], rows["slot:" + n]["limit"], rows["slot:" + n]["full"]) for n in ("simulator", "port", "db")] == [
        (1, 1, True), (1, 2, False), (1, 3, False)]
    assert rows["keep_disk_gb"]["limit"] == 10


def test_the_free_disk_space_is_sent_to_the_open_dashboard_only(core, monkeypatch):
    look = {"/": {"dev": 1, "mount": "/", "free": 30.19, "total": 100.0}}
    monkeypatch.setattr(core, "disk_look", lambda path: look["/"])
    assert core.build_state()["mac"]["disk_free_gb"] is None and js("L.diskFree($0)", core.build_state()) is None      # (nobody looks)
    core.update_settings({"keep_disk_gb": 10})
    core.home_free = core.disk_free()                   # (as in app.loop_fast)
    st = core.build_state()
    row = rows_of(st)["keep_disk_gb"]
    assert js("L.diskFree($0)", st) == row["usedWords"] == "30.1 GB free"
    assert "disk_free_gb" not in json.dumps(core.public_snapshot())
    for look["/"] in (None, {}, disk.LOOKS):            # (can't be read, nothing to keep free, no answer yet)
        assert core.disk_free() is None


@pytest.mark.parametrize("windows", [False, True])
def test_a_memory_limit_is_offered_only_where_a_running_job_takes_one(core, monkeypatch, windows):
    monkeypatch.setattr(job_limits.system, "WINDOWS", windows)
    assert js("L.canLimitRam($0, {waiter_pid: 9})", core.build_state()) is not windows
    with pytest.raises(ApiError) as e:
        core._ram_check({"label": "build", "waiter_pid": None}, os.getpid(), 2)
    assert ("on Windows" in e.value.msg) is windows


def test_what_ends_is_called_stopping_as_in_status():
    for j, words in (({"state": "pausing", "exit_after_save": 1, "reason": "guard"}, "stopping"), ({"state": "pausing", "exit_after_save": 0}, "pausing")):
        assert js("L.jobStateText($0)", j, module="format.js").rstrip("\u2026").lower() == words == job_words.shown(j, "pausing")


def test_what_holds_up_many_jobs_is_said_once(core, monkeypatch):
    look = {"dev": 1, "mount": "/", "free": 3.0, "total": 100.0}
    monkeypatch.setattr(core, "disk_look", lambda path: look)
    job(core, "a")
    assert js("L.waitNotes($0)", core.build_state()) == []
    core.update_settings({"keep_disk_gb": 5})
    job(core, "b"), job(core, "c")
    tip = ". Free some space: it may not come back by itself. \u201cloadcap disk\u201d shows what takes most."
    assert js("L.waitNotes($0)", core.build_state()) == ["2 jobs wait for disk space: 3 GB free on /, 5 GB kept free" + tip]
    st = core.build_state()
    st["queue"][0]["reason"] = st["queue"][0]["reason"].replace("3 GB free", "2.9 GB free")      # looked at a moment later
    assert "GB free on /, 5 GB kept free. Free some" in js("L.waitNotes($0)", st)[0]
    job(core, "d", disk_gb=20)
    assert js("L.waitNotes($0)", core.build_state()) == ["3 jobs wait for disk space: 3 GB free on /" + tip]
    st = core.build_state()
    st["queue"][0]["reason"] = "waiting for disk space: 1 GB free on /Volumes/usb, 5 GB kept free"
    assert "1 GB free on /Volumes/usb and 3 GB free on /. Free some" in js("L.waitNotes($0)", st)[0]
    core.update_settings({"keep_disk_gb": 200})          # more than there is: no advice to clean up
    core.schedule()
    assert js("L.waitNotes($0)", core.build_state()) == []


def test_a_jobs_own_limits_are_on_its_line(core):
    sid = core.register_session({"name": "a"})["session_id"]
    jid = core.create_job({"session_id": sid, "label": "a", "max_cpu": 4, "max_ram": 8})["job_id"]
    core.request_lease({"session_id": sid, "job_id": jid, "backend": "mac", "cpu_cores": 1, "ram_gb": 1})
    row = next(j for j in core.build_state()["jobs"] if j["id"] == jid)
    assert js("L.useWords($0)", row)["limit"] == "4 cores, 8 GB"


def test_the_live_event_has_what_moves_without_a_change(core):
    """The dashboard takes limits and jobs[].use from the `sys` event between two states."""
    core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 4}}})
    job(core, "a", 2)
    st, live = core.build_state(), core.live_view()
    assert live["limits"] == st["limits"] and live["use"] == {j["id"]: j["use"] for j in st["jobs"]}
    assert "limits" not in core.public_snapshot()


def test_a_job_that_nobody_waits_for_is_marked():
    job = {"state": "running", "unwaited": "run_gone"}
    assert js("L.jobNotes($0, {}).map((n) => n.short)", job) == ["Nobody gets its result"]
    assert js("L.jobNotes($0, {}).map((n) => n.short)", dict(job, unwaited="agent_gone")) == ["Its agent has ended"]
    assert js("L.jobNotes($0, {})", dict(job, unwaited=None)) == [] == js("L.jobNotes($0, {})", dict(job, state="finished"))


@pytest.mark.parametrize("key", limits_cmd.LIVE_CAPS)
def test_a_live_target_has_the_number_the_source_and_the_words_of_the_command(core, key):
    assert not set(rows_of(core.build_state())) & set(limits_cmd.LIVE_CAPS)
    core.update_settings({"cpu_cap_pct": 70, "limit_rules": {"active": {key: 40}}})
    core.schedule()
    st = core.build_state()
    now = {"limit_pct": 40, "action": "the jobs run at half speed", "active": True}
    st["cpu_cap"].update(now if key == "cpu_cap_pct" else {"jobs": now})
    rows = rows_of(st)
    assert (rows[key]["what"], rows[key]["limit"], rows[key]["rule"]) == (limits_cmd.WHAT[key], 40, True)
    assert rows[key]["source"].startswith("your rule while you are at the computer")
    said, printed = js("L.liveWords($0)", st), " ".join(limits_cmd.live_lines(st))
    assert "Live CPU target now: the jobs run at half speed." in said and "Now: the jobs run at half speed" in printed
    off = dict(st, limits=dict(st["limits"], now={}), cpu_cap={"limit_pct": 0, "active": True, "jobs": {"limit_pct": 0}})
    assert js("L.liveWords($0)", off) == ["Live CPU target: off, but jobs are still slowed."] == [x + "." for x in limits_cmd.live_lines(off)]


def test_a_slowed_job_says_which_limit_slows_it():
    said = lambda level, fans: (js("L.slowedWords($0, $1).short", {"throttle": level}, {"heat": {"level": fans}}),  # noqa: E731
                                job_words.slowed({"throttle": level}, {"heat": {"level": fans}}))
    assert said(2, 0) == said(5, 3) == ("Slowed (CPU target)", "slowed for the live CPU target")
    assert said(3, 3) == ("Slowed (fans) \u00b7 level 3", "slowed for the fan limit, level 3 of 5")
    assert js("L.slowedWords($0, $1)", {"throttle": 0}, {}) is None


def test_a_rule_with_a_live_target_says_what_it_does(core):
    before = core.build_state()
    core.update_settings({"limit_rules": {"active": {"jobs_cap_pct": 40}}})
    words = js("L.changeWords($0, $1, $2, 'active')", before, core.build_state(), {"cpu_cap_pct": 0, "jobs_cap_pct": 40})
    assert words == [
        "Rule while you are at the computer: live CPU target 40%, jobs only. In force: keyboard or mouse used in the last 5 minutes.",
        "Live CPU target, jobs only: 40% now in force (your rule while you are at the computer), was no limit.",
        "While it lasts, the jobs together get at most 40% of the computer, whatever your other programs use. Jobs that run already are slowed too."]


def test_a_rule_that_waits_for_its_situation_doesnt_say_what_counts_now(core):
    before = core.build_state()
    core.update_settings({"limit_rules": {"battery": {"max_mac_jobs": 1}}})
    assert js("L.changeWords($0, $1, $2, 'battery')", before, core.build_state(), {"max_mac_jobs": 1}) == [
        "Rule on battery: 1 job at once. Not now: the computer doesn't run on battery."]


@pytest.mark.parametrize("p", [
    {"by": "user", "cpu_cores": 10, "ram_gb": 2, "slots": [], "waiting": 1}, {"by": "user", "cpu_cores": 1, "ram_gb": 0.5, "slots": ["db", "port"], "waiting": 3},
    {"by": "heat", "cpu_cores": 2, "ram_gb": 0, "slots": [], "waiting": 0}, {"by": "sleep", "cpu_cores": 0, "ram_gb": 0, "slots": ["db"], "waiting": 2}])
def test_a_paused_job_has_the_words_of_status(p):
    for seconds in (5, 754, 4000, 200000):
        parts = run_wait.paused_parts(dict(p, since=1000), "j_1", 1000 + seconds)
        want = parts[0] + "." + (" " + parts[1].split(":")[0] + "." if p["waiting"] else "")
        assert js("L.pausedWords($0, $1)", dict(p, since=1000), (1000 + seconds) * 1000).replace("\u2019", "'").lower() == want.lower()


def test_a_stopped_command_is_not_offered_again():
    """...unless the user lets loadcap start commands again. A job of an agent's session is that session's to start again."""
    ended = {"id": "j_1", "state": "paused", "exited": 1, "waiter_pid": 5, "pid": 6, "resume_cmd": "make"}
    never, session = dict(ended, pid=None), dict(ended, waiter_pid=None)
    off, on = ({"server": {"relaunch": {"allowed": a}}} for a in (False, True))
    assert [js("L.canStartAgain($0, $1)", j, st) for j in (ended, session) for st in (off, on)] == [False, True, True, True]
    for j in (ended, never):
        what = job_words.after_stop(j).split(";")[0].split(":")[0]          # "its process has ended", "never started"
        assert js("L.stoppedWords($0, $1)", j, off).lower().startswith(what)
        assert "run the command again" in js("L.stoppedWords($0, $1)", j, off) and "run the command" not in js("L.stoppedWords($0, $1)", j, on)


def test_a_bad_end_has_the_words_of_the_report():
    for j, how in (({"reason": "guard"}, "guard"), ({"reason": "gave up waiting (--max-wait)", "waited_for": "'ui tests', which was paused"}, "gave_up"),
                   ({"reason": "exit code 3"}, "failed")):
        assert js("L.endReason($0)", j, module="format.js") == report.bad_words(j, how)


def test_times_just_below_a_full_minute_or_hour():
    said = js("$0.map((s) => [L.duration(s), L.ago(0, s * 1000)])", [59.4, 59.7, 3569, 3585, 7175, 86385], module="format.js")
    assert [d for d, _ in said] == ["59 s", "1 min", "59 min", "1 h", "2 h", "24 h"]
    assert [a for _, a in said][:4] == ["59 s ago", "1 min ago", "59 min ago", "1.0 h ago"]
