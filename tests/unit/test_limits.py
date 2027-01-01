"""`loadcap limits` (limits_cmd.py) and the rules by situation (core/when.py)."""
import functools
import json
import os

import pytest

from loadcap import cli, core as core_pkg, limits_cmd, process_id, system, top
from loadcap.core import ApiError, disk, learned, when
from loadcap.core.validate import _Local
from made_up import ask, coordinator, lease


@pytest.fixture
def there(monkeypatch):
    """What the sensors say. Nothing real is read."""
    now = {"active": True, "battery": False}
    monkeypatch.setattr(when, "READ", {k: lambda k=k: now[k] for k in now})
    return now


@pytest.fixture
def core(tmp_path, there):
    c = coordinator(tmp_path / "l.db", 16, 60.0, pressure="normal", ram_app_gb=None)
    c.t = 1000.0
    c.situation.clock = lambda: c.t
    c.update_settings({"ram_headroom_gb": 4})
    return c


def job(c, label, cpu=1, ram=1, **kw):
    return ask(c, label, cpu, ram, **kw)[1]["lease_id"]


def rule(c, situation="active", **caps):
    c.update_settings({"limit_rules": {situation: caps}})


def states(c, *lids):
    return [lease(c, l)["status"] for l in lids]


def pass_time(c, seconds):
    for _ in range(int(seconds / 2)):
        c.t += 2
        c.situation.look(c.settings()["limit_rules"])
        c.schedule()


# ------------------------------------------------------------------------------------------------- the rules
def test_a_job_too_big_for_a_rule_waits_and_holds_up_nobody(core, there):
    rule(core, max_cpu_cores=4)
    big, small, second = job(core, "big", 8), job(core, "small", 3), job(core, "second", 3)
    assert states(core, big, small, second) == ["queued", "granted", "queued"]
    assert lease(core, big)["reason"] == \
        "asks for 8 CPU cores, and your limit is 4 while you are at the computer: it waits until that is over"
    assert lease(core, second)["reason"] == "waiting for CPU cores (3 of 4 asked for, your limit while you are at the computer)"
    there["active"] = False
    pass_time(core, 60)
    assert states(core, big, small, second) == ["granted"] * 3


def test_a_permanent_cap_still_refuses_what_can_never_fit(core):
    rule(core, max_cpu_cores=4)
    big = job(core, "big", 8)
    core.update_settings({"max_cpu_cores": 6})
    assert states(core, big) == ["refused"]


def test_a_permanent_cap_refuses_also_what_stands_behind_others(core):
    core.update_settings({"max_cpu_cores": 6})
    holder, first, big, guess, small = job(core, "holder", 5), job(core, "first", 2), job(core, "big", 4), \
        job(core, "guess", 4, guessed=["cpu_cores"]), job(core, "small", 1)
    assert states(core, holder, first, big, guess, small) == ["granted"] + ["queued"] * 4
    core.update_settings({"max_cpu_cores": 3})
    assert states(core, holder, first, big, guess, small) == ["granted", "queued", "refused", "queued", "queued"]
    assert lease(core, big)["reason"] == "asks for 4 CPU cores, more than your cap of 3"
    assert lease(core, guess)["cpu_cores"] == 4        # (a size that loadcap guessed is cut when it starts)
    core.release_lease(holder)
    assert states(core, first, guess, small) == ["granted", "queued", "queued"]
    core.release_lease(first)
    assert (lease(core, guess)["status"], lease(core, guess)["cpu_cores"]) == ("granted", 3)


def test_a_job_that_only_a_rule_keeps_waiting_holds_up_nobody(core):
    core.update_settings({"max_cpu_cores": 6, "limit_rules": {"active": {"max_cpu_cores": 3}}})
    runs, two, four, one = job(core, "runs", 2), job(core, "two", 2), job(core, "four", 4), job(core, "one", 1)
    assert states(core, runs, two, four, one) == ["granted", "queued", "queued", "granted"]
    assert lease(core, two)["reason"].startswith("waiting for CPU cores (") and "your limit while you" in lease(core, two)["reason"]
    core.release_lease(runs)
    assert states(core, two, four) == ["granted", "queued"]         # (it kept its place)


def test_a_job_that_would_wait_without_the_rule_too_holds_up_the_others(core):
    """Judged by what runs now: 4 of 6 are taken, so the first one waits for a job to end, with the rule or without it."""
    core.update_settings({"max_cpu_cores": 6})
    a, b = job(core, "a", 2), job(core, "b", 2)
    rule(core, max_cpu_cores=5)
    first, one = job(core, "first", 3), job(core, "one", 1)
    assert states(core, a, b, first, one) == ["granted", "granted", "queued", "queued"]
    assert core.check_lease({"cpu_cores": 1, "ram_gb": 1})["reason"].startswith("2 lease(s) are already waiting")
    core.release_lease(a)
    assert states(core, first, one) == ["granted", "queued"]


def test_the_dry_run_passes_a_job_that_only_a_rule_keeps_waiting(core):
    rule(core, max_cpu_cores=3)
    job(core, "runs", 2)
    job(core, "two", 2)
    assert core.check_lease({"cpu_cores": 1, "ram_gb": 1})["status"] == "granted"
    assert core.check_lease({"cpu_cores": 2, "ram_gb": 1})["status"] == "queued"


@pytest.mark.parametrize("runs, reason", [(10, "waiting"), (6, "waiting for CPU cores (6 of 5 asked for, your limit while you are at the computer)")])
def test_a_guess_is_judged_by_what_it_would_ask_for_without_the_rule(core, runs, reason):
    """16 cores. Without the rule it would ask for 8 (and wait for the first job, if that has 10), with it for 5."""
    job(core, "holder", runs)
    rule(core, max_cpu_cores=5)
    guess, last = job(core, "guess", 8, guessed=["cpu_cores"]), job(core, "last", 1)
    assert states(core, guess, last) == ["queued", "queued"] and lease(core, last)["reason"] == reason


def test_two_guesses_behind_a_rule_each_have_their_own_patience(core, monkeypatch):
    clock = {"now": 1.9e9}
    monkeypatch.setattr(core_pkg, "now", lambda: clock["now"])
    rule(core, max_cpu_cores=4)
    job(core, "holder", 1)
    job(core, "other", 1)
    first, second = job(core, "first", 4, guessed=["cpu_cores"]), job(core, "second", 4, guessed=["cpu_cores"])
    clock["now"] += learned.GUESS_PATIENCE_S - 5
    core.schedule()
    assert states(core, first, second) == ["queued", "queued"]
    clock["now"] += 10
    core.schedule()
    assert states(core, first, second) == ["granted", "queued"] and lease(core, first)["cpu_cores"] == 2


def test_the_reason_names_the_tighter_limit(core):
    core.update_settings({"max_cpu_cores": 6, "limit_rules": {"active": {"max_cpu_cores": 2, "max_mac_jobs": 3}}})
    for name in "ab":
        job(core, name, 1)
    waits = job(core, "waits", 1)
    assert lease(core, waits)["reason"] == "waiting for CPU cores (2 of 2 asked for, your limit while you are at the computer)"
    core.update_settings({"max_cpu_cores": 1})
    assert lease(core, waits)["reason"] == "waiting for CPU cores (2 of your cap of 1 asked for)"
    core.update_settings({"max_cpu_cores": 0, "max_mac_jobs": 2, "limit_rules": {"active": {"max_cpu_cores": None}}})
    assert lease(core, waits)["reason"] == core._mac_jobs_words(2)


def test_the_words_of_a_rule_go_with_it(core, there):
    """The rule is over, but somebody else is in front now: "it waits until that is over" would be wrong."""
    rule(core, max_cpu_cores=4)
    job(core, "runs", 4)
    sid = core.register_session({"name": "urgent", "priority": 1})["session_id"]
    core.request_lease({"session_id": sid, "cpu_cores": 4, "ram_gb": 57})
    big = job(core, "big", 8)
    assert "it waits until that is over" in lease(core, big)["reason"]
    there["active"] = False
    pass_time(core, 60)
    assert lease(core, big)["reason"] == "waiting" and big not in core._lease_local


def test_a_new_rule_stops_nothing_that_runs(core):
    a = job(core, "a", 8)
    rule(core, max_cpu_cores=2)
    assert states(core, a) == ["granted"] and states(core, job(core, "b", 1)) == ["queued"]


@pytest.mark.parametrize("caps, words", [({"max_mac_jobs": 1}, "at most 1 job at a time on battery (your rule)"),
                                         ({"max_ram_gb": 5}, "waiting for RAM (4.0 of 5 GB asked for, your limit on battery)")])
def test_jobs_and_memory(core, there, caps, words):
    there["battery"] = True
    rule(core, "battery", **caps)
    a, b = job(core, "a", 1, 4), job(core, "b", 1, 4)
    assert states(core, a, b) == ["granted", "queued"] and lease(core, b)["reason"] == words


@pytest.mark.parametrize("cap,source", [("max_ram_gb", "rule"), ("max_cpu_cores", "rule"), ("max_ram_gb", "permanent"),
                                        ("max_cpu_cores", "permanent"), ("max_cpu_cores", "machine")])
def test_the_first_build_fits_exactly_when_the_limit_rises_at_midnight(core, monkeypatch, cap, source):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "23:59")
    rule(core, "21:00-00:00", **{cap: 5})
    if source == "rule":
        rule(core, "22:00-07:00", **{cap: 6})
    elif source == "permanent":
        core.update_settings({cap: 6})
    else:
        core.mac["cores"] = 6
    job(core, "web", 2.1, 2.1)
    job(core, "server", 2.2, 2.2)
    first = job(core, "app", 1.7, 1.7, slots=["simulator"])
    next_build = job(core, "tests", 1, 1, slots=["simulator"])
    assert states(core, first, next_build) == ["queued", "queued"]
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "00:00")
    core.schedule()
    assert states(core, first, next_build) == ["granted", "queued"]
    assert "held by 'app'" in lease(core, next_build)["reason"]
    core.release_lease(first)
    assert states(core, next_build) == ["granted"]


def test_the_strictest_limit_counts(core, there):
    there["battery"] = True
    core.update_settings({"max_cpu_cores": 8, "limit_rules": {"active": {"max_cpu_cores": 12}, "battery": {"max_cpu_cores": 3}}})
    assert core.limits_now()["max_cpu_cores"] == 3
    assert core.limits_view()["by"] == {"max_cpu_cores": "battery", "max_ram_gb": None, "max_mac_jobs": None, "cpu_cap_pct": None, "jobs_cap_pct": None}
    core.update_settings({"limit_rules": {"battery": None}})
    assert core.limits_now()["max_cpu_cores"] == 8 and core.limits_view()["by"]["max_cpu_cores"] is None


def test_a_flicker_changes_nothing(core, there):
    rule(core, "battery", max_mac_jobs=1)
    assert core.rule_caps() == {}
    there["battery"] = True
    pass_time(core, 14)
    there["battery"] = False
    pass_time(core, 14)
    there["battery"] = True
    pass_time(core, 14)
    assert core.rule_caps() == {}
    pass_time(core, 30)
    assert core.rule_caps() == {"max_mac_jobs": (1, "battery")}


def test_after_sleep_the_battery_is_looked_at_before_a_job_starts(core, there, monkeypatch):
    """The plug was pulled while the computer slept, with a job just granted whose command had not started."""
    from loadcap.core import jobs
    monkeypatch.setattr(jobs, "waiter_known", lambda who: (who["pid"], who["birth"]) if who else (None, None))
    monkeypatch.setattr(jobs, "waiter_gone", lambda pid, birth: False)
    rule(core, "battery", max_cpu_cores=2)
    sid = core.register_session({"name": "a"})["session_id"]
    jid = core.create_job({"session_id": sid, "label": "big", "waiter": {"pid": 4242, "birth": 1.0}, "claims": True})["job_id"]
    lid = core.request_lease({"session_id": sid, "job_id": jid, "cpu_cores": 8, "ram_gb": 1})["lease_id"]
    assert lease(core, lid)["status"] == "granted"
    core.on_sleep()
    assert lease(core, lid)["status"] == "queued"
    there["battery"] = True
    core.on_wake()
    assert lease(core, lid)["status"] == "queued" and "on battery" in lease(core, lid)["reason"]


def test_a_look_from_before_the_sleep_that_ends_after_it_counts_for_nothing(monkeypatch):
    s = when.Situation()
    monkeypatch.setitem(when.READ, "battery", lambda: s.forget() or False)      # (it wakes up while the thread still waits for its answer)
    s.look({"battery": {}})
    monkeypatch.setitem(when.READ, "battery", lambda: True)
    assert s.get("battery") is True


@pytest.mark.parametrize("broken", [False, True])
def test_what_cannot_be_known_is_not_in_force_and_said(core, there, monkeypatch, broken):
    there["active"] = None
    if broken:
        monkeypatch.setitem(when.READ, "active", lambda: open("/no/such/file"))
    core.update_settings({"limit_rules": {"active": {"max_cpu_cores": 1}}})
    assert states(core, job(core, "a", 8)) == ["granted"]
    for r in core.limits_view()["rules"]:
        assert r["in_force"] is None and r["why"].startswith("skipped: ")


def test_no_rule_no_look(core, monkeypatch):
    monkeypatch.setattr(when, "READ", {})
    core.situation.look({})
    core.situation.look({"22:00-07:00": {}})
    assert core.rule_caps() == {} and core.situation.seen == {}


@pytest.mark.parametrize("rule, at, on", [("22:00-07:00", "23:10", True), ("22:00-07:00", "06:59", True), ("22:00-07:00", "07:00", False),
                                          ("09:00-18:00", "09:00", True), ("09:00-18:00", "18:00", False)])
def test_hours(monkeypatch, rule, at, on):
    monkeypatch.setattr(when.time, "strftime", lambda _f: at)
    assert when.Situation().state(rule) == (on, "it is " + at)


def test_a_guess_is_cut_to_the_rule_only_when_it_starts(core):
    rule(core, max_cpu_cores=4)
    first = job(core, "first", 4)
    guess = job(core, "guess", 8, guessed=["cpu_cores"])
    assert (lease(core, guess)["status"], lease(core, guess)["cpu_cores"]) == ("queued", 8)
    core.release_lease(first)
    assert (lease(core, guess)["status"], lease(core, guess)["cpu_cores"]) == ("granted", 4)


def test_the_reason_never_reaches_the_public_page(core):
    rule(core, max_cpu_cores=1)
    big = job(core, "big", 2)
    assert isinstance(core._admit(lease(core, big), [])[1], _Local) and core._lease_local[big]
    shown = json.dumps(core.public_snapshot())
    assert "at the computer" not in shown and "limit_rules" not in shown and '"limits"' not in shown


@pytest.mark.parametrize("bad", [5, [], {"never": {}}, {"25:00-07:00": {}}, {"07:00-7:00": {}}, {"0:00-24:00": {}}, {"active": 4}, {"active": {"cpu": 4}},
                                 {"active": {"max_cpu_cores": "4"}}, {"active": {"max_cpu_cores": True}},
                                 {"active": {"max_cpu_cores": 2.5}}, {"active": {"max_ram_gb": -1}},
                                 {"active": {"max_ram_gb": float("nan")}}, {"active": {"max_ram_gb": float("inf")}},
                                 {"active": {"max_cpu_cores": 10 ** 400}}, {"active": {"max_ram_gb": 100001}}, {"active": {"cpu_cap_pct": 9}},
                                 {"active": {"cpu_cap_pct": 96}}, {"active": {"cpu_cap_pct": 40.5}},
                                 {"active": {"cpu_cap_pct": 40, "jobs_cap_pct": 30}}, {"active": {"max_mac_jobs": 1e300}}])
def test_a_wrong_rule_is_refused_and_changes_nothing(core, bad):
    rule(core, max_cpu_cores=4)
    with pytest.raises(ApiError) as e:
        core.update_settings({"limit_rules": bad, "max_mac_jobs": 2})
    assert e.value.status == 400
    assert core.settings()["limit_rules"] == {"active": {"max_cpu_cores": 4}} and core.settings()["max_mac_jobs"] == 0


def test_rules_are_merged_and_removed(core):
    def put(v):
        return core.update_settings({"limit_rules": v})["limit_rules"]
    assert put({"active": {"max_cpu_cores": 4, "max_ram_gb": 8.5}, "7:00-9:00": {"max_mac_jobs": 1}}) == {
        "active": {"max_cpu_cores": 4, "max_ram_gb": 8.5}, "07:00-09:00": {"max_mac_jobs": 1}}
    assert put({"active": {"max_cpu_cores": 0}, "07:00-09:00": None}) == {"active": {"max_ram_gb": 8.5}}
    assert put({"active": {"max_ram_gb": None}}) == {}
    put({"battery": {"max_mac_jobs": 1}})
    assert put(None) == {}


# ------------------------------------------------------------------------------------------------- the sensors
@pytest.mark.parametrize("seconds, answer", [(0.0, True), (299.9, True), (300.0, False), (90000.0, False), (None, None)])
def test_windows_last_input(monkeypatch, seconds, answer):
    monkeypatch.setattr(when.platform, "system", lambda: "Windows")
    monkeypatch.setattr(when.system, "idle_seconds", lambda: seconds)
    assert when.somebody() is answer


def test_logind(monkeypatch):
    sessions = {}

    def output(*argv):
        return "\n".join("%s 1000 me seat0" % i for i in sessions) if argv[1] == "list-sessions" else sessions[argv[2]]
    monkeypatch.setattr(when, "_output", output)

    def says(*rows):
        sessions.clear()
        for i, (cls, state, idle, since) in enumerate(rows):
            sessions["s%d" % i] = "Class=%s\nState=%s\nIdleHint=%s\nIdleSinceHint=%s\n" % (cls, state, idle, since)
        return when._somebody_logind()
    typed, idle, silent = ("user", "active", "no", "1797138628000000"), ("user", "online", "yes", "1797138628000000"), \
        ("user", "active", "no", "0")
    assert says(typed, idle, silent) is True and says(idle) is False and says() is False
    assert says(silent) is None and says(silent, idle) is None                  # a desktop that never reports it
    assert says(idle, ("greeter", "active", "no", "5"), ("user", "closing", "no", "5")) is False


def test_linux_power(tmp_path):
    def says(**supplies):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        for name, files in supplies.items():
            (root / name).mkdir()
            for k, v in files.items():
                (root / name / k).write_text(v + "\n")
        return when._battery_sysfs(str(root))
    on, off = {"type": "Mains", "online": "1"}, {"type": "Mains", "online": "0"}
    drains, mouse = {"type": "Battery", "status": "Discharging"}, {"type": "Battery", "status": "Discharging", "scope": "Device"}
    assert says(AC=off, BAT0=drains) is True and says(BAT0=drains) is True
    assert says(AC=on, BAT0=drains) is False and says(mouse=mouse) is False and says() is False
    assert says(BAT0={"type": "Battery", "status": "Unknown"}) is None


# ------------------------------------------------------------------------------------------------- the command
@pytest.fixture
def limits(core, monkeypatch, capsys):
    """limits(words...) -> what `loadcap limits words...` prints. The coordinator is `core`, without a network."""
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: json.loads(json.dumps(
        core.update_settings(body) if method == "PUT" else core.build_state())))

    def run(*words, command="limits"):
        args = cli.build_parser().parse_args([command] + list(words))
        assert args.fn(args) == 0
        return capsys.readouterr().out
    return run


def test_status_says_what_is_free_for_a_new_job(core, there):
    """60 GB of 64 are free, and 4 stay free for everything else."""
    said = lambda: limits_cmd.free(dict(core.build_state(), free=core.free_view()))  # noqa: E731
    assert said() == " | Free for jobs: 16 cores, 56 GB"
    job(core, "a", 3, 10)
    assert said() == " | Free for jobs: 13 cores, 46 GB"
    rule(core, max_cpu_cores=4, max_ram_gb=30)
    assert said() == " | Free for jobs: 1 core, 20 GB"
    core.update_settings({"max_cpu_cores": 2})
    assert said() == " | Free for jobs: 0 cores, 20 GB"             # (more runs than the new limit allows)
    core.update_settings({"max_mac_jobs": 1})
    assert said() == " | Free for jobs: nothing, at most 1 job at once"
    core.guard["status"] = "tripped"
    assert said() == " | Free for jobs: nothing"
    assert limits_cmd.free(core.build_state()) == ""                # (an older coordinator doesn't say it)


def line(out, start):
    return next(l for l in out.splitlines() if l.strip().startswith(start))


def test_the_table(core, limits):
    out = limits()
    assert "all this machine has" in line(out, "CPU cores") and "60 GB" in line(out, "Memory  ")
    # (what nobody has set stands only in the long table)
    more = ("Disk kept free", "GPU jobs", "Live CPU target", "Fan speed", "Rules by situation", "Memory of each run", "Time of each run")
    assert not [w for w in more if w in out] and "loadcap limits --all" in out and not [w for w in more if w not in limits("--all")]
    assert "set by you" in line(out, "Memory kept free") and limits("--keep-ram", "auto") and "Memory kept free" not in limits()
    limits("--keep-ram", "4")
    core.update_settings({"max_cpu_cores": 8, "limit_rules": {"active": {"max_cpu_cores": 4}}})
    job(core, "a", 3)
    out = limits()
    assert line(out, "CPU cores").split()[2:5] == ["3", "-", "4"] and "your rule `when active`; permanent cap 8" in line(out, "CPU cores")
    assert "[in force: keyboard or mouse used in the last 5 minutes]" in line(out, "when active")
    doc = json.loads(limits("--json"))
    row = next(r for r in doc["limits"] if r["key"] == "cpu_cores")
    assert (row["limit"], row["asked"], doc["running"], doc["rules"][0]["in_force"]) == (4, 3, 1, True)


def test_status_names_a_limit_only_while_a_rule_sets_it(core, limits, capsys):
    core.update_settings({"max_cpu_cores": 8, "limit_rules": {"active": {"max_cpu_cores": 1, "max_mac_jobs": 2}, "battery": {"max_ram_gb": 8}}})
    assert cli.cmd_status(None) == 0
    assert "\nQueue totals now: 1 CPU core, 2 jobs at once (your rule `when active`)\n" in capsys.readouterr().out
    core.update_settings({"limit_rules": None})
    assert cli.cmd_status(None) == 0
    assert "Queue totals" not in capsys.readouterr().out


def test_a_limit_above_what_there_is_is_not_the_limit(core, limits):
    out = limits("--cpu", "30", "--ram", "62")
    assert "CPU cores: 16 now in force (all this machine has; your limit is 30)" in out
    assert "Memory: 60 GB now in force (all but the memory kept free; your limit is 62 GB)" in out
    assert "--ram 62 GB limits nothing: this machine has 60 GB besides the memory kept free" in out
    # the same number in `loadcap top`
    st = core.build_state()
    assert [v[0] for v in limits_cmd.totals(st).values()] == [16, 60]
    assert top._caps(st)[:2] == ["queue totals: 16 cores (all there are)", "60 GB (the rest stays free)"]


def test_the_memory_shown_after_a_refusal_can_be_requested(core, limits):
    core.mac.update(cores=4, ram_total_gb=7.99, ram_available_gb=7.5)
    core.update_settings({"ram_headroom_gb": 1.5, "max_cpu_cores": 2, "max_mac_jobs": 1})
    assert ask(core, "too big", ram=7)[1]["status"] == "refused"
    # loadcap run points to this table for what to ask for on the next try.
    shown = float(line(limits(), "Memory  ").split()[5])
    assert ask(core, "retry", ram=shown)[1]["status"] != "refused"


@pytest.mark.parametrize("total, keep, mb", [(8, "1152MB", 7039), (7.94, "1.5", 6561)])
def test_a_memory_cap_in_mb_still_counts_at_the_edge_of_the_machine(core, limits, total, keep, mb):
    core.mac.update(ram_total_gb=total, ram_available_gb=total)
    out = limits("--keep-ram", keep, "--ram", "%dMB" % mb)
    assert "limits nothing" not in out
    st = core.build_state()
    assert limits_cmd.memory(st)["limit"] == mb / 1024
    shown = " ".join(line(limits(), "Memory  ").split()[5:7])
    assert top._caps(st)[1] == shown
    size = cli.build_parser().parse_args(["run", "--ram", shown, "--", "true"]).ram
    assert ask(core, "retry", ram=size)[1]["status"] == "granted"


@pytest.mark.parametrize("cap, ram, asked, shown", [
    ("6561MB", 6562 / 1024, "6562 MB", "6561 MB"), ("2.3456789GB", 3, "3.0 GB", "2.3456789 GB"), ("4", 5, "5.0 GB", "4 GB"),
])
def test_the_cap_in_a_refusal_can_be_requested_exactly(core, limits, cap, ram, asked, shown):
    limits("--ram", cap)
    refused = ask(core, "too big", ram=ram)[1]
    assert refused["status"] == "refused"
    assert refused["reason"] == "asks for %s RAM, more than your cap of %s" % (asked, shown)
    retry = refused["reason"].split("cap of ")[1]
    size = cli.build_parser().parse_args(["run", "--ram", retry.replace(" ", ""), "--", "true"]).ram
    assert size == core.settings()["max_ram_gb"]
    assert ask(core, "retry", ram=size)[1]["status"] == "granted"


def test_used_beside_asked(core, limits, monkeypatch):
    def row(which):
        return line(limits(), which)[:60]
    assert row("CPU cores").split()[2:4] == ["0", "0"]
    a, b = job(core, "a", 3, 2), job(core, "b", 4, 5)
    assert row("CPU cores").split()[2:4] == ["7", "-"] and row("Memory  ").split()[1:4] == ["7", "GB", "-"]      # (not measured: not zero)
    use = {lease(core, a)["job_id"]: (1.25, 0.5), lease(core, b)["job_id"]: (None, None)}
    monkeypatch.setattr(core, "use_view", lambda g: dict(zip(("used_cpu_cores", "used_ram_gb"), use[g["job_id"]])))
    assert "  at least 1.2 " in row("CPU cores") and "  at least 0.5 GB " in row("Memory  ")
    use[lease(core, b)["job_id"]] = (2.0, 4.0)
    assert row("CPU cores").split()[2:4] == ["7", "3.2"] and row("Memory  ").split()[1:5] == ["7", "GB", "4.5", "GB"]
    doc = {r["key"]: r for r in json.loads(limits("--json"))["limits"]}
    assert (doc["cpu_cores"]["used"], doc["ram_gb"]["used"], doc["ram_gb"]["used_words"]) == (3.2, 4.5, None)
    second = {k: lease(core, b)[k] for k in ("session_id", "job_id")}
    core.request_lease(dict(second, cpu_cores=1, ram_gb=1))
    assert row("Memory  ").split()[1:5] == ["8", "GB", "4.5", "GB"]             # (a second lease of b: its use counts once)


def test_agents_take_turns_unless_somebody_wants_the_order_by_age(core, limits):
    assert "Next in the queue" not in limits() and "agents take turns" in line(limits("--all"), "Next in the queue")
    assert json.loads(limits("--json"))["take_turns"] is True
    out = limits("--turns", "off")
    assert "--turns off (oldest first): now in force, was on" in out and "Undo: loadcap limits --turns on" in out
    assert core.settings()["take_turns"] is False and "oldest first" in line(limits(), "Next in the queue")
    out = limits("reset")
    assert "\n  --turns off (oldest first)\n" in out and " --turns off" in out[out.index("Undo:"):] and core.settings()["take_turns"] is True
    assert "Nothing to take off" in limits("reset")


def test_a_refusal_takes_no_turn_when_a_lower_cap_lets_the_next_job_start(core, limits):
    core.update_settings({"max_cpu_cores": 8})
    job(core, "running", 4)
    big = job(core, "build", 8, agent="a" * 32)
    first = job(core, "test A", 2, agent="a" * 32, slots=["sim"])
    second = job(core, "test B", 2, agent="b" * 32, slots=["sim"])
    assert states(core, big, first, second) == ["queued"] * 3
    out = limits("--cpu", "6")
    assert states(core, big, first, second) == ["refused", "granted", "queued"]
    assert big not in core._held
    assert "Started now: 'test A'." in out and "waiting for the slot sim, held by 'test A'" in out


def test_with_two_rules_in_force_the_permanent_cap_is_called_that(core, there, limits):
    there["battery"] = True
    core.update_settings({"max_cpu_cores": 6, "limit_rules": {"active": {"max_cpu_cores": 4}, "battery": {"max_cpu_cores": 2}}})
    assert "your rule `when battery`; permanent cap 6" in line(limits(), "CPU cores")
    assert "when battery: 1 CPU core  [in force" in limits("when", "battery", "--cpu", "1")
    assert top._caps(core.build_state())[0] == "queue totals: 1 core"


def test_set_and_reset(core, limits):
    out = limits("--cpu", "12", "--ram", "40GB", "--jobs", "3", "--keep-ram", "8")
    st = core.settings()
    assert (st["max_cpu_cores"], st["max_ram_gb"], st["max_mac_jobs"], st["ram_headroom_gb"]) == (12, 40, 3, 8)
    assert "CPU cores: 12 now in force (set by you), was 16" in out and "No job runs or waits now" in out
    limits("when", "battery", "--ram", "512MB")
    assert core.settings()["limit_rules"] == {"battery": {"max_ram_gb": 0.5}}
    limits("--cpu", "off", "--keep-ram", "auto")
    assert core.settings()["max_cpu_cores"] == 0 and core.settings()["ram_headroom_gb"] == 8.0      # (15 % of 64 GB, at most 8)
    limits("reset")
    st = core.settings()
    assert (st["max_ram_gb"], st["max_mac_jobs"], st["limit_rules"]) == (0, 0, {})


@pytest.mark.parametrize("target", [["--cap", "40"], ["--cap", "40", "--jobs-only"], ["50%"]])
def test_reset_takes_off_the_live_target_too_and_the_undo_brings_all_of_it_back(core, limits, target, monkeypatch):
    monkeypatch.setattr(system, "UNSUPPORTED", {})          # (Windows refuses a fan limit)
    limits("reset")
    fresh = core.settings()
    limits(*target)
    limits("--keep-ram", "12", "--turns", "off")
    limits("when", "battery", "--jobs", "1", "--cap", "30")
    core.update_settings({"fan_limit": "quiet"})
    was, live = core.settings(), "Live CPU target%s: %s" % ("" if target == ["--cap", "40"] else ", jobs only", "50%" if target == ["50%"] else "40%")
    out = limits("reset")
    for words in (live, "Memory kept free: 12 GB (now the default, 8 GB)", "--turns off (oldest first)", "when battery: 1 job at once, live CPU target 30%"):
        assert "\n  " + words in out[:out.index("Still on: Fan speed 2000 RPM (`loadcap fan full` removes it)")], out
    assert core.settings() == dict(fresh, fan_limit="quiet")
    for command in out[out.index("Undo: ") + 6:].splitlines():
        limits(*command.split()[2:])
    assert core.settings() == was
    limits("reset")
    limits("--cap", "40")
    assert "Undo: loadcap cap 40\n" in limits("reset") and core.settings()["cpu_cap_pct"] == 0         # (only the target was set)


def test_the_help_says_what_reset_leaves_on():
    out = "".join(cli.build_parser().commands["limits"].format_help().split())       # (a narrow window breaks lines within --max-cpu)
    for text in ("every other limit but the fan limit and one job's own", "(the fan limit and one job's --max-cpu and --max-ram stay)"):
        assert text.replace(" ", "") in out


def test_cores_to_leave_are_the_same_limit_as_cpu(core, limits):
    """16 cores. "Leave 4 for me" and "--cpu 12" are one limit: stored, counted and shown as that."""
    out = limits("--keep-cpu", "4")
    assert core.settings()["max_cpu_cores"] == 12 and "CPU cores: 12 now in force (set by you), was 16" in out
    assert "4 cores for you: of the 16 there are, all jobs together may ask for 12 (--cpu 12)" in out
    assert "Undo: loadcap limits --cpu off" in out
    assert line(limits(), "CPU cores").split()[4] == "12"
    assert "when active: 6 CPU cores" in limits("when", "active", "--keep-cpu", "10")
    assert core.settings()["limit_rules"] == {"active": {"max_cpu_cores": 6}}
    limits("--keep-cpu", "off")
    assert core.settings()["max_cpu_cores"] == 0


def test_a_part_of_this_machine(core, limits):
    """16 cores and 64 GB. What is stored and shown is the number."""
    out = limits("when", "active", "--cpu", "50%", "--ram", "25%", "--cap", "50", "--jobs-only")
    assert "This machine: 50% of 16 cores is 8, 25% of 64 GB is 16" in out and "when active: 8 CPU cores, 16 GB of memory" in out
    assert core.settings()["limit_rules"] == {"active": {"max_cpu_cores": 8, "max_ram_gb": 16, "jobs_cap_pct": 50}}
    limits("--cpu", "1%")
    assert core.settings()["max_cpu_cores"] == 1        # (never none)


HALF = {"max_cpu_cores": 8, "max_ram_gb": 32, "jobs_cap_pct": 50}


@pytest.mark.parametrize("part, options, want", [
    ("50%", [], {}), ("half", [], {}), ("50%", ["--ram", "40"], {"max_ram_gb": 40}),
    ("50%", ["--jobs", "2", "--jobs-only"], {"max_mac_jobs": 2}), ("50%", ["--cap", "30"], {"cpu_cap_pct": 30, "jobs_cap_pct": 0}),
    ("50%", ["--keep-cpu", "4"], {"max_cpu_cores": 12}), ("50%", ["--cap", "off"], {"jobs_cap_pct": 0})])
def test_a_part_of_the_computer_is_one_word(core, limits, part, options, want):
    before = core.settings()
    assert "Undo: loadcap limits " in limits(*options + [part])
    now_ = core.settings()
    assert {k: v for k, v in now_.items() if v != before[k]} == {k: v for k, v in dict(HALF, **want).items() if v}
    limits("reset")
    for name in ("active", "battery", "09:00-18:00"):
        limits("when", name, part, *options)
    limits(part, "when", "10:00-11:00", *options)
    rules = core.settings()["limit_rules"]
    assert len(rules) == 4 and all(r == {k: v for k, v in dict(HALF, **want).items() if v} for r in rules.values()), rules


def test_the_answer_to_a_part_of_the_computer_is_short(core, limits):
    does = "loadcap's jobs together may ask for 8 of 16 cores and 32 of 64 GB, and are slowed when they use more than 50% of the CPU"
    assert limits("50%") == "From now on %s.\nUndo: loadcap limits --cpu off --ram off --cap off\n" % does
    limits("--cpu", "off", "--ram", "off", "--cap", "off")
    assert limits("when", "active", "50%") == \
        "when active: %s\nIn force: keyboard or mouse used in the last 5 minutes\nUndo: loadcap limits when active --cpu off --ram off --cap off\n" % does
    assert "run at most 2 at once, and are slowed while the whole computer uses more than 30% of the CPU" in \
        limits("when", "battery", "50%", "--jobs", "2", "--cap", "30")
    limits("when", "active", "50%", "--cpu", "4")
    assert "Now a lower limit counts: 4 CPU cores (" in limits("50%") and "lower limit" not in limits("when", "active", "25%")
    assert "together have no limit" in limits("50%", "--cpu", "off", "--ram", "off", "--cap", "off")
    limits("when", "active", "off")
    job(core, "holder", 10)
    assert "Running: 1 job over the limit (10 CPU cores). They go on" in limits("50%")


@pytest.mark.parametrize("words, says", [
    (["50"], ["loadcap limits 50%.", "loadcap limits --cpu 50"]), (["0%"], ["loadcap limits 50% ", "--cpu off --ram off --cap off"]),
    (["150%"], ["loadcap limits 50% "]), (["12.5%"], ["10% to 95%"]), (["off"], ["loadcap limits --cpu off --ram off --cap off"]),
    (["4"], ["loadcap limits 50%.", "For 4 cores: loadcap limits --cpu 4"]), (["0"], ["loadcap limits 50% "]),
    (["when", "active", "50"], ["loadcap limits when active 50%.", "loadcap limits when active --cpu 50"]),
    (["when", "active", "100%"], ["loadcap limits when active 50% ", "loadcap limits when active off"]),
    (["fifty"], ["such as 50%"]), (["50%", "off"], ["such as 50%"]), (["when", "active", "50%", "off"], ["such as 50%"])])
def test_a_wrong_part_is_answered_with_the_line_to_type(core, words, says, capsys):
    args = cli.build_parser().parse_args(["limits"] + words)
    with pytest.raises(SystemExit):
        args.fn(args)
    err = capsys.readouterr().err
    assert all(s in err for s in says), err
    assert core.settings()["max_cpu_cores"] == 0


def test_only_windows_names_the_percent_sign_that_a_cmd_file_drops(core, capsys):
    args = cli.build_parser().parse_args(["limits", "40"])
    with pytest.raises(SystemExit):
        args.fn(args)
    assert ("In a .cmd file: 40%%" in capsys.readouterr().err) is (os.name == "nt")


@pytest.mark.parametrize("short, full", [
    ("9-18", "09:00-18:00"), ("22-7", "22:00-07:00"), ("9:30-18", "09:30-18:00"),
    ("9-18:15", "09:00-18:15"), ("22-24", "22:00-00:00")])
def test_limits_accepts_whole_hours_only_on_the_command_line(core, limits, short, full):
    assert when.situation(short) is None
    assert "when %s: 4 CPU cores" % full in limits("when", short, "--cpu", "4")
    assert core.settings()["limit_rules"] == {full: {"max_cpu_cores": 4}}
    assert full in limits("when", short, "off")
    assert core.settings()["limit_rules"] == {}


@pytest.mark.parametrize("typed, full", [
    ("9am-5pm", "09:00-17:00"), ("9AM-5PM", "09:00-17:00"), ("9 am-5 pm", "09:00-17:00"),
    ("9am-5:30pm", "09:00-17:30"), ("10pm-7am", "22:00-07:00"), ("12am-6am", "00:00-06:00"),
    ("12pm-1pm", "12:00-13:00"), ("9am-17:30", "09:00-17:30")])
def test_limits_accepts_ampm_hours_on_the_command_line(core, limits, typed, full):
    assert when.situation(typed) is None
    assert "when %s: 4 CPU cores" % full in limits("when", typed, "--cpu", "4")
    assert core.settings()["limit_rules"] == {full: {"max_cpu_cores": 4}}
    assert full in limits("when", typed, "off")
    assert core.settings()["limit_rules"] == {}


@pytest.mark.parametrize("bad", ["9", "9-9", "9-18h", "25-7", "nine", "24-7", "9-9:00", "9-18:6",
                                 "5-9pm", "9am-5", "13pm-2pm", "0am-5am", "9am-9am", "9am-5:30", "9:60am-5pm"])
def test_limits_refuses_invalid_hours(limits, capsys, bad):
    with pytest.raises(SystemExit) as exc:
        limits("when", bad, "--cpu", "4")
    assert exc.value.code == 2
    assert "when %s: expected active, battery, or hours such as 22:00-07:00" % bad in capsys.readouterr().err


def test_hours_may_end_at_24(core, limits):
    assert "when 18:00-00:00: 3 CPU cores" in limits("when", "18:00-24:00", "--cpu", "3")
    assert "when 09:00-00:00: 4 CPU cores" in limits("when", "9:00-24:00", "--cpu", "4")
    limits("when", "18:00-24:00", "off")
    assert core.settings()["limit_rules"] == {"09:00-00:00": {"max_cpu_cores": 4}}


@pytest.mark.parametrize("restart", [False, True])
def test_the_live_target_matches_the_saved_rule_before_the_next_reading(core, monkeypatch, restart):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "23:59")
    core.update_settings({"limit_rules": {"22:00-24:00": {"cpu_cap_pct": 20}, "00:00-07:00": {"jobs_cap_pct": 30}}})
    core.cpu_cap.update(active=True, duty=0.5, action="the previous target", unreachable=True)
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "00:00")
    if restart:
        core = coordinator(core.db.path, 16, 60.0)
        core.on_startup()
    for st in (core.build_state(), core.live_view()):
        lines = limits_cmd.live_lines(st)
        assert "Live CPU target, jobs only: 30% of the computer (your rule `when 00:00-07:00`)" in lines
        assert not st["cpu_cap"]["limit_pct"] and not st["cpu_cap"]["unreachable"]
        if not restart:
            assert lines[0] == "Live CPU target: off, but jobs are still slowed"
            assert st["cpu_cap"]["duty"] == 0.5 and core.cpu_cap["limit_pct"] == 20   # a read leaves the controller alone


def test_adjacent_rules_do_not_both_count_when_the_clock_changes_during_a_read(core, monkeypatch):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "08:00")
    core.update_settings({"limit_rules": {"09:00-18:00": {"cpu_cap_pct": 20}, "18:00-22:00": {"jobs_cap_pct": 30}}})
    clock = iter(["17:59"])
    monkeypatch.setattr(when.time, "strftime", lambda fmt: next(clock, "18:00"))
    st = core.live_view()
    assert limits_cmd.live_lines(st) == ["Live CPU target: 20% of the whole computer (your rule `when 09:00-18:00`)"]
    assert [r["in_force"] for r in st["limits"]["rules"]] == [True, False]
    assert [r["in_force"] for r in core.live_view()["limits"]["rules"]] == [False, True]


def test_a_change_of_minute_cannot_open_a_gap_between_two_queue_limits(core, monkeypatch):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "17:40")
    core.update_settings({"limit_rules": {"18:00-09:00": {"max_cpu_cores": 5}, "09:00-18:00": {"max_cpu_cores": 4}}})
    job(core, "running", 3)
    big = job(core, "big", 3)
    small = job(core, "small", 1)
    assert states(core, big, small) == ["queued", "granted"]
    # The big job has waited long enough to hold up the next one. Six cores still fit neither rule.
    lease_passed = lease(core, big)["passed"]
    assert lease_passed
    monkeypatch.setattr(core_pkg, "now", lambda: lease_passed + when.RULE_PATIENCE_S + 1)
    check = when.why_not

    def check_at_boundary(*args):
        clock = iter(["17:59"])
        monkeypatch.setattr(when.time, "strftime", lambda fmt: next(clock, "18:00"))
        return check(*args)
    monkeypatch.setattr(when, "why_not", check_at_boundary)
    core.release_lease(small)
    assert states(core, big) == ["queued"]


@pytest.mark.parametrize("step", ["cap_changed", "cpu_cap_tick"])
def test_the_two_live_targets_are_read_together(core, monkeypatch, step):
    monkeypatch.setattr(system, "limit_cpu", None)
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "17:59")
    core.update_settings({"limit_rules": {"09:00-18:00": {"jobs_cap_pct": 35}, "18:00-09:00": {"cpu_cap_pct": 30}}})
    read = core.limits_now

    def read_at_boundary():
        limits = read()
        monkeypatch.setattr(when.time, "strftime", lambda fmt: "18:00")
        return limits
    monkeypatch.setattr(core, "limits_now", read_at_boundary)
    getattr(core, step)()
    assert (core.cpu_cap["limit_pct"], core.cpu_cap["jobs"]["limit_pct"]) == (0, 35)
    getattr(core, step)()
    assert (core.cpu_cap["limit_pct"], core.cpu_cap["jobs"]["limit_pct"]) == (30, 0)


@pytest.fixture
def volume(monkeypatch):
    """A disk with 42 GB free."""
    monkeypatch.setattr(disk, "measure", lambda path: {"dev": 1, "mount": "/", "free": 42.0, "total": 500.0})


def test_disk_kept_free(core, limits, volume):
    row = line(limits("--all"), "Disk kept free")
    assert "42 GB free" in row and "off" in row and "not set" in row
    out = limits("--keep-disk", "50GB")
    assert "Disk kept free: 50 GB now in force (set by you), was off" in out and "Undo: loadcap limits --keep-disk off" in out
    core._disks.clear()
    core.disk_look(disk.HOME)
    core._disks[disk.HOME]["thread"].join()
    job(core, "waits")
    assert "waiting for disk space: 42 GB free on /, 50 GB kept free" in limits("--jobs", "5")
    row = next(r for r in json.loads(limits("--json"))["limits"] if r["key"] == "keep_disk_gb")
    assert (row["limit"], row["unit"], row["used_words"]) == (50, "GB", "42 GB free")
    out = limits("reset")
    assert core.settings()["keep_disk_gb"] == 0 and "Started now: 'waits'" in out and "--keep-disk 50" in out[out.index("Undo:"):]


def test_it_says_when_less_is_free_than_is_to_be_kept(core, limits, volume):
    words = "new jobs wait until more is free"
    assert words not in limits("--keep-ram", "8", "--keep-disk", "40")
    core.mac["ram_available_gb"] = 25.0
    assert "note: only 25.0 GB is free now, less than you want to keep free: " + words in limits("--keep-ram", "40")
    assert "note: less than that is free now (42 GB free): " + words in limits("--keep-disk", "50")


def test_it_says_what_changes_for_the_jobs(core, limits):
    job(core, "runs", 6)
    job(core, "too big", 12)
    out = limits("--cpu", "4")
    assert "Running: 1 job over the limit (6 CPU cores). They go on" in out
    assert "Refused, as it can never start now: 'too big' (asks for 12 CPU cores, more than your cap of 4)" in out
    job(core, "waits", 3)
    out = limits("when", "active", "--cpu", "3")
    assert "Waiting: 1 job; the first, 'waits': " in out and ", needs 3 cores and 1 GB\n" in out
    assert "Started now: 'waits'" in limits("reset")
    assert "limits nothing further: your limit at all times is 4" in (limits("--cpu", "4") and limits("when", "active", "--cpu", "4"))
    # a rule that was stricter: raising it does change something, so the note must not deny it
    limits("when", "active", "--cpu", "3")
    out = limits("when", "active", "--cpu", "4")
    assert "4 now in force (set by you), was 3" in out and "changes nothing" not in out


def test_what_the_guard_may_stop_is_not_called_unaffected(core, limits):
    """The next line would contradict the note about the memory guard."""
    job(core, "runs", 6)
    assert "Running: 1 job, not affected." in limits("--keep-ram", "8")
    core.mac["ram_available_gb"] = 25.0
    out = limits("--keep-ram", "40")
    assert "the memory guard may stop running jobs" in out and "Running: 1 job." in out and "not affected" not in out
    out = limits("--keep-ram", "40", "--cpu", "4")
    assert "the memory guard may stop running jobs" in out and "They go on" not in out
    assert "1 job over the limit (6 CPU cores). New jobs wait until enough of them have ended." in out


def test_it_says_which_waiting_jobs_it_ends_before_it_does(core, limits, monkeypatch):
    job(core, "runs", 16)
    big, guess = job(core, "big", 8, 2), job(core, "guess", 8, 2, guessed=["cpu_cores"])
    at_change, change = [], limits_cmd._change
    monkeypatch.setattr(limits_cmd, "_change", lambda *a: at_change.append(states(core, big)) or change(*a))
    out = limits("when", "active", "--cpu", "4")
    assert "This ends" not in out and states(core, big, guess) == ["queued"] * 2          # (a rule by situation ends nothing)
    out = limits("--cpu", "4")
    assert "This ends a waiting job that could never start then:\n  'big' (j_" in out and "8 cores and 2 GB)" in out
    assert "loadcap limits when 09:00-18:00 --cpu 4" in out and "'guess' (" not in out
    assert out.index("This ends") < out.index("now in force") < out.index("Refused, as it can never start now: 'big'")
    assert states(core, big, guess) == ["refused", "queued"] and at_change == [["queued"], ["queued"]]
    assert "This ends" not in limits("--cpu", "3")


def test_memory_kept_free_counts_at_once_for_jobs_that_wait(core, limits):
    big = job(core, "big", 1, 30)
    limits("--keep-ram", "40")
    waits = job(core, "waits", 1, 20)
    assert states(core, big, waits) == ["granted", "queued"]
    out = limits("--keep-ram", "4")
    assert "Started now: 'waits'." in out and "Waiting" not in out
    job(core, "fills", 1, 6)
    small = job(core, "small", 1, 16)
    assert states(core, small) == ["queued"]
    out = limits("--keep-ram", "50")
    assert "This ends a waiting job that could never start then:\n  'small' (j_" in out
    assert "Refused, as it can never start now: 'small'" in out and "Waiting" not in out


def test_a_guard_that_waits_for_free_memory_names_the_new_amount_at_once(core, limits):
    limits("--keep-ram", "50")
    for _ in range(2):
        core.guard_tick(dict(core.mac, ram_available_gb=40.0))
    job(core, "waits", 1, 1)
    out = limits("--keep-ram", "45")
    assert "guard is active: only 40.0 GB free, under the 45 GB headroom" in out
    assert "'waits': " in out and "swap/RAM" not in out
    assert "\nJobs that wait start by themselves once that is over.\n" in limits()
    out = limits("--keep-ram", "20")
    assert "guard is active: waiting for free RAM to stay above 21 GB" in out and "45 GB headroom" not in out
    core.guard["reason"] = "only 40.0 GB free, under the 45 GB headroom; memory pressure critical"
    assert "guard is active: memory pressure critical\n" in limits("--keep-ram", "10")
    core.guard["reason"] = "waiting for free RAM to stay above 11 GB"
    assert "guard is active: only 40.0 GB free, under the 46 GB headroom" in limits("--keep-ram", "46")
    for _ in range(3):
        limits("--keep-ram", "10")                      # (asking again is no sample: that alone ends no trip)
    assert core.guard["status"] == "tripped"
    for _ in range(3):
        core.guard_tick(dict(core.mac))
    assert core.guard["status"] != "tripped" and [l["status"] for l in core.db.q("SELECT status FROM leases")] == ["granted"]


@pytest.mark.parametrize("words", [["foo"], ["when"], ["when", "active"], ["when", "active", "on"], ["reset", "--cpu", "3"],
                                   ["when", "active", "off", "--cpu", "3"], ["--cpu", "0"], ["--cpu", "2.5"], ["--ram", "x"],
                                   ["--jobs", "-1"], ["off"], ["--keep-ram", "off"], ["--keep-ram", "64"], ["when", "battery", "--keep-ram", "3"],
                                   ["--keep-disk", "0"], ["--keep-disk", "auto"], ["when", "battery", "--keep-disk", "3"],
                                   ["when", "battery", "--start-below", "50"], ["--start-below", "5"], ["--json", "--cpu", "3"],
                                   ["--all", "--cpu", "3"], ["--turns", "used"], ["when", "active", "--turns", "on"],
                                   ["reset", "--turns", "on"], ["--keep-cpu", "16"], ["--keep-cpu", "0"], ["--keep-cpu", "4", "--cpu", "3"],
                                   ["--job", "j_1", "--keep-cpu", "4"], ["--cap", "4"], ["--cap", "96"], ["--cap", "x"], ["reset", "--cap", "40"], ["--jobs-only"],
                                   ["when", "active", "--cpu", "3", "--jobs-only"], ["--cpu", "101%"], ["--ram", "0%"], ["--jobs", "50%"],
                                   ["when", "night", "--cpu", "3"]])
def test_wrong_words(core, limits, words, capsys):
    before = dict(core.settings())
    with pytest.raises(SystemExit) as e:
        limits(*words)
    assert e.value.code == 2 and "loadcap limits: error:" in capsys.readouterr().err and core.settings() == before


def test_the_undo_line_brings_back_what_was_there(core, limits):
    def undo(out):
        return [l.replace("loadcap cap ", "loadcap limits --cap ").split("loadcap limits ")[1].split() for l in out[out.index("Undo:"):].splitlines()]
    limits("--cpu", "9", "--ram", "20", "--turns", "off", "--keep-disk", "10", "--start-below", "50")
    limits("when", "battery", "--cpu", "3", "--ram", "512MB")
    for words in (["--cpu", "12", "--jobs", "2", "--keep-ram", "6"], ["--ram", "off"], ["--keep-ram", "auto"], ["reset"],
                  ["--keep-disk", "512MB"], ["--keep-disk", "off"], ["--start-below", "70"], ["--start-below", "off"],
                  ["when", "active", "--cpu", "2"], ["when", "battery", "off"], ["when", "battery", "--ram", "off", "--jobs", "1"],
                  ["when", "battery", "--cap", "30"], ["when", "battery", "--cap", "20", "--jobs-only"], ["--cap", "20", "--jobs-only"], ["--cpu", "5", "--cap", "50"],
                  ["--turns", "on", "--jobs", "2"]):
        before = dict(core.settings())
        out = limits(*words)
        assert core.settings() != before and ("Taken off:" if words == ["reset"] else "now in force") in out, words
        for back in undo(out):
            limits(*back)
        assert core.settings() == before, words


@pytest.mark.parametrize("first, later, kept", [
    (["--cpu", "4"], ["--ram", "12"], {"max_ram_gb": 12}),
    (["50%"], ["--jobs", "1"], {"max_mac_jobs": 1})])
def test_undoing_a_new_rule_keeps_limits_added_to_it_later(core, limits, first, later, kept):
    undo = limits("when", "active", *first).split("Undo: loadcap limits ")[1].split()
    limits("when", "active", *later)
    assert "CPU cores" in line(limits(), "when active")
    limits(*undo)
    assert core.settings()["limit_rules"] == {"active": kept}
    assert json.loads(limits("--json"))["rules"][0]["caps"] == kept


def test_a_change_that_was_not_taken_is_an_error(core, limits, monkeypatch, capsys):
    real = cli.api
    monkeypatch.setattr(cli, "api", lambda method, *a: real(method, *a) if method == "GET" else {})
    for words in (["--cpu", "3"], ["when", "battery", "--cpu", "3"]):
        args = cli.build_parser().parse_args(["limits"] + words)
        assert args.fn(args) == 1 and "didn't take this change" in capsys.readouterr().err


def test_a_setting_that_the_running_coordinator_does_not_know_yet(core, limits, monkeypatch, capsys):
    """After an upgrade, before the restart: 0.7.1 takes the change without a word and has no such setting."""
    def older(method, path, *a):
        st = cli_api(method, path, *a) if method == "GET" else {}
        st.get("settings", {}).pop("start_below_pct", None)
        return st
    cli_api = cli.api
    monkeypatch.setattr(cli, "api", older)
    args = cli.build_parser().parse_args(["limits", "--start-below", "70"])
    assert args.fn(args) == 1 and limits_cmd.OLDER in capsys.readouterr().err


def test_two_add_to_the_same_rule_at_once(core, limits, monkeypatch):
    real = cli.api

    def api(method, *a):
        if method == "PUT":
            rule(core, "battery", max_ram_gb=16)      # (the other one, just before)
        return real(method, *a)
    monkeypatch.setattr(cli, "api", api)
    assert "when battery: 6 CPU cores, 16 GB of memory" in limits("when", "battery", "--cpu", "6")


def test_an_older_coordinator(monkeypatch, capsys):
    monkeypatch.setattr(cli, "api", lambda *a: {"settings": {}})
    args = cli.build_parser().parse_args(["limits", "--cpu", "3"])
    assert args.fn(args) == 1 and "Restart it" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------- the live CPU target
@pytest.fixture
def busy(core, monkeypatch):
    """busy(all, others): what the computer uses, in percent, as the fast loop would have measured it."""
    def busy(whole, others):
        core.mac = dict(core.mac, cpu_pct=float(whole))
        core.cpu_cap["others_pct"] = float(others)
    return busy


@pytest.fixture
def cap(limits):
    return functools.partial(limits, command="cap")


def test_a_rule_can_hold_the_live_target_and_it_slows_the_jobs_that_run(core, there, busy, monkeypatch):
    monkeypatch.setattr(system, "limit_cpu", None)          # (Windows holds a share instead: test_cap_by_rate.py)
    busy(90, 10)
    rule(core, cpu_cap_pct=40)
    assert core.throttle_active()
    core.cpu_cap_tick(1000.0)
    assert core.cpu_cap["limit_pct"] == 40 and core.cpu_cap["active"] and core._effective_throttle()[1] < 1
    core.update_settings({"cpu_cap_pct": 30})           # (the smallest one counts)
    core.cpu_cap_tick(1001.0)
    assert core.cpu_cap["limit_pct"] == 30 and core.limits_view()["by"]["cpu_cap_pct"] is None
    core.update_settings({"cpu_cap_pct": 60})
    core.cpu_cap_tick(1002.0)
    assert core.cpu_cap["limit_pct"] == 40 and core.limits_view()["by"]["cpu_cap_pct"] == "active"
    there["active"] = False
    pass_time(core, 60)
    core.cpu_cap_tick(1060.0)
    assert core.cpu_cap["limit_pct"] == 60 and core.limits_view()["by"]["cpu_cap_pct"] is None
    core.update_settings({"cpu_cap_pct": 0})
    core.cpu_cap_tick(1061.0)
    assert core.cpu_cap["limit_pct"] == 0 and not core.cpu_cap["active"] and core._effective_throttle()[1] == 1


def test_a_live_target_in_a_rule_keeps_no_job_waiting(core):
    rule(core, cpu_cap_pct=10)
    assert states(core, job(core, "a", 16)) == ["granted"]


def test_every_view_names_the_rule_that_holds_the_live_target(core, there, busy, limits, monkeypatch, capsys):
    busy(30, 10)
    out = limits("when", "active", "--cap", "40")
    assert "when active: live CPU target 40%  [in force: keyboard or mouse used in the last 5 minutes]" in out
    assert "Live CPU target: 40% now in force (your rule `when active`), was no limit" in out and "Undo: loadcap limits when active --cap off" in out
    limits("--cap", "70")
    assert "your rule `when active`; permanent cap 70%" in line(limits(), "Live CPU target")
    row = next(r for r in json.loads(limits("--json"))["limits"] if r["key"] == "cpu_pct")
    assert (row["limit"], row["unit"]) == (40, "%")
    assert "live CPU target 40% (when active)" in top._caps(core.build_state())
    assert cli.cmd_status(None) == 0
    out = capsys.readouterr().out
    assert "Live CPU target: 40% of the whole computer (your rule `when active`). Now: everything together uses 30%" in out
    assert "Queue totals now" not in out
    assert "--cap 80% limits nothing further: your limit at all times is 70%, and the smallest one counts" in limits("when", "battery", "--cap", "80%")


def test_cap_answers_like_limits(core, busy, cap):
    busy(50, 10)
    assert cap() == ("Live CPU target: not set, so jobs aren't slowed for it.\n"
                     "Now the whole computer uses 50%. Set one: loadcap cap N (10 to 95)\n")
    job(core, "a", 2)
    out = cap("40")
    assert out.splitlines() == [
        "Live CPU target: 40% now in force (set by you), was no limit",
        "While the whole computer uses more than 40%, loadcap slows its jobs, also those that run already.",
        "Now: everything together uses 50%, so jobs are being slowed.", "Running: 1 job.", "Undo: loadcap cap off"]
    assert "Undo: loadcap cap 40" in cap("60%")
    rule(core, "battery", cpu_cap_pct=20)
    out = cap()
    assert out.startswith("Live CPU target: 60% of the whole computer (set by you). Now: ") and "Take it off: loadcap cap off" in out
    assert "when battery      live CPU target 20%  [not now: " in out
    assert "Live CPU target: no limit now in force (not set), was 60%" in cap("off") and core.settings()["cpu_cap_pct"] == 0
    assert "Undo" not in cap("off")         # (nothing has changed)


def test_more_at_night_means_less_by_day(core, limits):
    out = limits("when", "22:00-08:00", "--cpu", "16")
    assert "note: to allow more then than at other times, limit the other times instead: loadcap limits when 08:00-22:00 --cpu N" in out
    limits("--jobs", "2")
    out = limits("when", "22:00-08:00", "--cpu", "4", "--jobs", "6")
    assert out.count("note: to allow more") == 1 and "take off the limit at all times (loadcap limits --jobs off): loadcap limits when 08:00-22:00 --jobs N" in out
    assert "to allow more" not in limits("when", "active", "--jobs", "6")


def test_cap_says_at_once_that_other_programs_use_more_than_the_target(core, busy, cap, limits):
    busy(98, 62)
    out = cap("40")
    assert "Now: other programs alone use 62% of the computer, so jobs are slowed as far as loadcap goes" in out
    assert "a share of their own, whatever your other programs use: loadcap cap 40 --jobs-only" in out
    assert "--jobs-only" not in cap("70")
    assert ": loadcap limits when active --cap 30 --jobs-only" in limits("when", "active", "--cap", "30")


def test_the_target_for_the_jobs_alone(core, there, busy, limits, cap):
    busy(98, 62)
    cap("40")
    out = cap("30", "--jobs-only")
    st = core.settings()
    assert (st["cpu_cap_pct"], st["jobs_cap_pct"]) == (0, 30)
    assert "Live CPU target, jobs only: 30% now in force (set by you), was no limit" in out and "was 40%" in out
    assert "The jobs together get at most 30% of the computer, whatever your other programs use." in out
    assert "Now: the jobs use 0% of the computer: they aren't slowed." in out and "Undo: loadcap cap 40\n" in out
    assert "30%" in line(limits(), "Live CPU target, jobs only") and "live CPU target 30%, jobs only" in top._caps(core.build_state())
    assert cap().startswith("Live CPU target, jobs only: 30% of the computer (set by you). Now: the jobs use")
    assert "Undo: loadcap cap 30 --jobs-only" in cap("50")
    assert "when active: live CPU target 20%, jobs only  [in force" in limits("when", "active", "--cap", "20", "--jobs-only")
    assert core.settings()["limit_rules"] == {"active": {"jobs_cap_pct": 20}}
    assert "Undo: loadcap limits when active --cap 20 --jobs-only" in limits("when", "active", "--cap", "60")
    assert core.settings()["limit_rules"] == {"active": {"cpu_cap_pct": 60}}
    core.update_settings({"cpu_cap_pct": 0, "jobs_cap_pct": 0, "limit_rules": None})
    assert "jobs only" not in limits() and "jobs_cpu_pct" not in limits("--json")


@pytest.mark.parametrize("temporary_jobs", [True, False])
def test_a_fraction_over_the_target_does_not_mean_jobs_were_slowed(core, busy, cap, limits, monkeypatch, temporary_jobs):
    monkeypatch.setattr(system, "limit_cpu", None)
    minute = "11:59"
    monkeypatch.setattr(when.time, "strftime", lambda fmt: minute)
    cpu = 0.0
    monkeypatch.setattr(core, "_controlled_times", lambda: {"j": (0.0, {7: (cpu, 0.0)})})
    busy(22, 0)
    whole, jobs = ("55",), ("40", "--jobs-only")
    cap(*(whole if temporary_jobs else jobs))
    limits("when", "11:00-12:00", "--cap", *(jobs if temporary_jobs else whole))
    core.cpu_cap_tick(1000.0)
    busy(55.2, 15)
    for i, minute in enumerate(("11:59", "12:00"), 1):
        cpu += 0.402 * core.mac["cores"]
        core.cpu_cap_tick(1000.0 + i)
        assert core._effective_throttle() == (False, 1.0, 0)
        out = cap()
        assert "being slowed" not in out
        assert ("everything together uses 55.2%" in out) == (i == 1 or temporary_jobs)
        assert ("the jobs use 40.2%" in out) == (i == 1 or not temporary_jobs)


def test_a_target_that_a_rule_holds_is_taken_off_there(core, there, busy, cap, limits):
    """`loadcap cap off` alone leaves it, and has to say so."""
    busy(50, 10)
    limits("when", "active", "--cap", "30", "--cpu", "4")
    assert "Take it off: loadcap limits when active --cap off\n" in cap()
    cap("60")
    assert "Take it off: loadcap cap off, loadcap limits when active --cap off\n" in cap()
    assert "A rule still holds one. Take it off: loadcap limits when active --cap off" in cap("off")
    assert "A rule" not in limits("when", "active", "--cap", "off") and core.settings()["limit_rules"] == {"active": {"max_cpu_cores": 4}}


def test_a_percentage_rule_says_when_another_rule_is_stricter(core, there, limits, monkeypatch):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "10:00")
    running = job(core, "building", 6, 18)
    limits("when", "09:00-18:00", "25%")
    waiting = job(core, "waiting", 2, 2)
    out = limits("when", "active", "50%")
    assert states(core, running, waiting) == ["granted", "queued"]
    assert core.limits_now()["jobs_cap_pct"] == 25
    assert "new jobs wait until there is room" in out
    assert "Now a lower limit counts: 4 CPU cores, 16 GB of memory, live CPU target 25%, jobs only" in out
    assert "lower limit" not in limits("when", "battery", "50%")
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "18:00")
    core.schedule()
    assert states(core, running, waiting) == ["granted", "granted"]
    assert core.limits_now()["jobs_cap_pct"] == 50
    limits("--cpu", "10", "--ram", "24", "--cap", "40", "--jobs-only")
    there["active"] = False
    pass_time(core, 40)
    now = core.limits_now()
    assert (now["max_cpu_cores"], now["max_ram_gb"], now["jobs_cap_pct"]) == (10, 24, 40)
    last = job(core, "last", 4, 6)
    assert states(core, last) == ["queued"]
    assert "Started now: 'last'" in limits("reset")
    assert states(core, running, waiting, last) == ["granted"] * 3
    assert core.cap_limit("jobs_cap_pct") == 0 and not core.settings()["limit_rules"]


@pytest.mark.parametrize("remove", ["show", "permanent", "rule"])
def test_turning_off_the_live_target_accounts_for_every_active_rule(core, limits, cap, monkeypatch, remove):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "10:00")
    limits("when", "09:00-18:00", "25%")
    limits("when", "active", "50%")
    limits("when", "battery", "--cap", "15")
    cap("20", "--jobs-only")
    out = cap() if remove == "show" else cap("off") if remove == "permanent" else limits("when", "active", "--cap", "off")
    commands = out.split("Take it off: ")[1].splitlines()[0].split(", ")
    for command in commands:
        words = command.split()
        limits(*words[2:], command=words[1])
    assert core.cap_limit("jobs_cap_pct") == 0
    assert core.settings()["limit_rules"] == {
        "09:00-18:00": {"max_cpu_cores": 4, "max_ram_gb": 16},
        "active": {"max_cpu_cores": 8, "max_ram_gb": 32}, "battery": {"cpu_cap_pct": 15}}


@pytest.mark.parametrize("scope", [(), ("when", "active")])
def test_a_percentage_shows_a_whole_machine_target_that_still_counts(core, limits, monkeypatch, scope):
    monkeypatch.setattr(when.time, "strftime", lambda fmt: "10:00")
    limits("when", "09:00-18:00", "--cap", "40")
    out = limits(*scope, "50%")
    assert core.cap_limit() == 40 and core.cap_limit("jobs_cap_pct") == 50
    assert "Still in force: live CPU target 40%" in out
    was = core.settings()
    out = limits(*scope, "50%", "--cap", "off")
    assert core.cap_limit() == 40 and core.cap_limit("jobs_cap_pct") == 0
    assert "Take it off: loadcap limits when 09:00-18:00 --cap off" in out
    limits(*out.split("Undo: ")[1].split()[2:])
    assert core.settings() == was


def test_removing_the_permanent_share_does_not_hide_a_rule(core, limits):
    limits("when", "active", "25%")
    limits("50%")
    out = limits("50%", "--cpu", "off", "--ram", "off", "--cap", "off")
    assert "have no limit." not in out
    assert "Still in force: 4 CPU cores, 16 GB of memory, live CPU target 25%, jobs only" in out


def test_jobs_only_tip_accounts_for_another_whole_machine_target(core, busy, limits, cap):
    busy(90, 62)
    cap("40")
    out = limits("when", "active", "--cap", "30")
    assert "whatever your other programs use" not in out
    assert "loadcap limits when active --cap 30 --jobs-only" in out
    limits("when", "active", "--cap", "30", "--jobs-only")
    assert core.cap_limit() == 40 and core.cap_limit("jobs_cap_pct") == 30


def test_a_rule_for_later_says_nothing_about_now(core, there, busy, limits):
    busy(98, 62)
    there["battery"] = False
    out = limits("when", "battery", "--cap", "30", "--jobs-only")
    assert "While it lasts, the jobs together get at most 30% of the computer" in out and "Now:" not in out
    assert "While it lasts and the whole computer uses more than 30%" in limits("when", "battery", "--cap", "30")


def test_whoever_sets_one_live_target_takes_the_other_away(core):
    """The dashboard and the MCP server know only cpu_cap_pct: 0 has to mean that nothing is slowed any more."""
    for patch, want in (({"jobs_cap_pct": 30}, (0, 30)), ({"cpu_cap_pct": 50}, (50, 0)), ({"jobs_cap_pct": 20}, (0, 20)), ({"cpu_cap_pct": 0}, (0, 0))):
        st = core.update_settings(patch)
        assert (st["cpu_cap_pct"], st["jobs_cap_pct"]) == want
    with pytest.raises(ApiError):
        core.update_settings({"cpu_cap_pct": 40, "jobs_cap_pct": 30})
    core.update_settings({"jobs_cap_pct": 30})
    assert core.update_settings({"max_cpu_cores": 4})["jobs_cap_pct"] == 30


def test_a_line_of_another_part(core, limits, monkeypatch):
    monkeypatch.setattr(limits_cmd, "ROWS", limits_cmd.ROWS + [
        lambda st: limits_cmd.row("other", limits_cmd.QUEUE, "Another limit", 10, "GB", "set by you", ""), lambda st: None])
    assert "10 GB" in line(limits(), "Another limit")


def test_activity_says_what_the_limits_are_now(core):
    def said():
        return core.db.one("SELECT msg, private FROM events WHERE msg LIKE 'Settings changed%' ORDER BY id DESC")
    rule(core, "battery", max_mac_jobs=1)
    core.update_settings({"max_cpu_cores": 12, "max_ram_gb": 0, "take_turns": False,
                          "limit_rules": {"battery": {"max_mac_jobs": 1}, "08:00-23:00": {"max_cpu_cores": 4, "jobs_cap_pct": 30}}})
    assert said() == {"private": 1, "msg": "Settings changed: when 08:00-23:00: 4 CPU cores, live CPU target 30%, jobs only; "
                                           "CPU cores: 12; Memory: no limit; take_turns"}
    core.update_settings({"limit_rules": {"battery": None}})
    assert said()["msg"] == "Settings changed: when battery: no rule"


def test_a_run_that_is_refused_while_it_waits_is_shown_as_over_at_once(tmp_path):
    """Until its `loadcap run` looked again, a second later, `loadcap status` said that it runs."""
    c = coordinator(tmp_path / "s.db")
    ask(c, "first", cpu=8)
    jid, r = ask(c, "second", cpu=6, job={"waiter": process_id.myself()})
    assert r["status"] == "queued"
    c.update_settings({"max_cpu_cores": 4})
    c.schedule()
    j = next(j for j in c.build_state()["jobs"] if j["id"] == jid)
    assert (j["state"], j["end_reason"]) == ("finished", "refused") and "cores" in j["reason"]
    c.report_state(jid, {"state": "running", "direct": True})      # (it had given up on the queue meanwhile)
    assert next(j["state"] for j in c.build_state()["jobs"] if j["id"] == jid) == "running"
