"""`loadcap report`: its numbers, from a small made-up database."""
import json
import os
import subprocess
import time

import pytest

from loadcap import cli, job_words, report, run_endings, run_max_wait, run_sizes, run_workers, system
from loadcap.core import Core, now, snapshot
from loadcap.db import DB

GUESSED = "cpu_cores,ram_gb"


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "s.db")))
    c.mac.update(cores=18, ram_total_gb=64.0)
    c.folder = tmp_path / "shop"
    c.folder.mkdir()
    c.n = 0
    return c


def job(c, cmd="cargo build", wait=0.0, ran=60.0, end="done", ago=3600.0, cpu=2.0, ram=2.0, guessed=None, cwd=None, **more):
    """One job of a `loadcap run` that asked `ago` seconds ago."""
    c.n += 1
    at = now() - ago
    row = {"id": "j_%d" % c.n, "backend": "mac", "label": cmd[:120], "resume_cmd": cmd, "cwd": str(cwd or c.folder), "state": "finished",
           "end_reason": end, "exited": 1, "created_at": at, "updated_at": at, "waiter_pid": 5, "waiter_birth": 1.0,
           "resources": {"cpu_cores": cpu, "ram_gb": ram, "guessed": guessed}}
    if ran is None:         # it never started
        row["ended_at"] = at + wait
    else:
        row.update(pid=7, pid_started=at + wait, run_s=ran, ended_at=at + wait + ran)
    c.db.insert("jobs", dict(row, **more))


def learned(c, cmd, runs, low=None, cwd=None, workers=None, **more):
    """cmd: a line, or the list of its words."""
    key = run_sizes.job_fields(cmd if isinstance(cmd, list) else cmd.split(), str(cwd or c.folder), workers)["size_keys"][0]
    c.db.insert("command_sizes", {"key": key, "name": "x", "data": json.dumps(dict(more, full=runs, low=low)), "updated_at": now()}, replace=True)


def made(c):
    return report.summary(json.loads(json.dumps(report.build(c, 7))))


def printed(r):
    return "\n".join(report.lines(r))


def test_waiting_and_how_jobs_ended(core):
    job(core, wait=0.4)
    job(core, wait=300, label="web")
    job(core, wait=60, end="failed", reason="ended at its memory limit of 8 GB (--max-ram)")
    job(core, wait=90, ran=None, end="cancelled", reason=run_max_wait.GAVE_UP, label="impatient")
    job(core, end="failed", reason="guard")
    job(core, end="unknown", reason=run_endings.DIRECT_UNKNOWN)
    job(core, ran=None, end="refused", reason="asks for more cores")
    job(core, state="needs_relaunch", end=None, reason="guard")
    job(core, state="running", end=None, exited=0, run_s=None, ended_at=None)
    job(core, ran=None, state="running", end=None, exited=0, ended_at=None)         # it still waits
    job(core, ago=8 * 86400, wait=9999)                                             # too long ago
    core.db.insert("jobs", {"id": "j_x", "backend": "mac", "label": "client.py", "created_at": now(), "updated_at": now()})
    r = made(core)
    assert (r["jobs"], r["started"], r["open"]) == (10, 7, 2)
    assert r["ended"] == {"done": 2, "memory_limit": 1, "gave_up": 1, "guard": 2, "unknown": 1, "refused": 1}
    w = r["waiting"]
    assert (w["jobs"], round(w["total_s"]), round(w["average_s"]), w["at_once"]) == (9, 450, 50, 5)
    assert [(x["job"], x["waited_s"], x["ended"]) for x in w["longest"]] == [
        ("web", 300.0, "done"), ("impatient", 90.0, "gave_up"), ("cargo build", 60.0, "memory_limit")]
    text = printed(r)
    assert "(7 days): 10 jobs asked for through loadcap, 7 started, 2 not over yet (1 still waiting)" in text
    assert "\nDid the queue help?\n  3 of 10 jobs waited, 7m30s altogether, the longest 5m00s:\n" in text and "made no difference" not in text
    assert "impatient (asked " in text and ", then gave up)" in text
    assert "Badly:    1 ended at their memory limit, 2 stopped by the memory guard, 1 gave up waiting (--max-wait), 1 refused" in text
    assert "saved" not in text


def test_a_stopped_job_has_ended_then_and_not_when_its_entry_is_removed(core):
    """...the next morning: neither its wait, nor its run, nor the time in the list of what ended badly."""
    more = dict(state="paused", end=None, reason="guard", ago=10 * 3600, paused_at=now() - 10 * 3600 + 120, ended_at=None)
    for jid, ran in (("j_waits", None), ("j_ran", 0.0)):
        job(core, id=jid, ran=ran, **dict(more, run_s=None))
        core.cancel(jid)
        assert core.job(jid)["state"] == "finished" and core.job(jid)["ended_at"] == pytest.approx(more["paused_at"], abs=1)
    r = made(core)
    assert r["waiting"]["total_s"] == pytest.approx(120, abs=1)
    assert [b["ended_at"] for b in r["ended_badly"]] == pytest.approx([more["paused_at"]] * 2, abs=1)


def test_what_ended_badly_is_listed_by_name_time_and_reason(core):
    job(core, label="fine", ago=100)
    job(core, label="web", ago=7200, ran=60.0, end="failed", reason="ended at its memory limit of 8 GB (job_max_ram_gb in config.json)")
    job(core, label="big", ago=5000, state="needs_relaunch", end=None, reason="guard", paused_at=now() - 4000)
    job(core, label="impatient", ago=4000, ran=None, wait=90, end="cancelled", reason=run_max_wait.GAVE_UP, waited_for="disk space")
    job(core, label="huge", ago=3000, ran=None, end="refused", reason="asks for more cores (40) than the Mac has (18)")
    job(core, label="typo", ago=2000, ran=None, end="not_started", reason="npn: command not found")
    job(core, label="red tests", ago=1000, end="failed", reason="exit code 1")
    job(core, label="older", ago=1100, end="failed")
    job(core, label="mine", ago=50, ran=None, end="cancelled")
    r = made(core)
    assert [(b["job"], b["how"], b["why"]) for b in r["ended_badly"]] == [
        ("typo", "not_started", "could not be started: npn: command not found"),
        ("huge", "refused", "refused: asks for more cores (40) than the Mac has (18)"),
        ("impatient", "gave_up", "gave up waiting (--max-wait) for disk space"),
        ("big", "guard", "stopped by the memory guard, as memory ran short"),
        ("web", "memory_limit", "ended at its memory limit of 8 GB (job_max_ram_gb in config.json)"),
        ("red tests", "failed", "exit code 1"), ("older", "failed", "with an error of its own")]
    bad = r["ended_badly"][4]
    assert bad["id"] == "j_2" and abs(bad["ended_at"] - (now() - 7140)) < 60
    text = printed(r)
    at = time.strftime("%Y-%m-%d %H:%M", time.localtime(bad["ended_at"]))
    assert "\nEnded badly:\n" in text and "  %s  web: ended at its memory limit of 8 GB (job_max_ram_gb in config.json)\n" % at in text
    assert "--max-ram" not in text and "more (--json" not in text
    assert ", waited for disk space; then gave up)" in text
    for n in range(10):
        job(core, label="red tests %d" % n, end="failed", reason="exit code 1")
    lines = report.lines(made(core))
    assert "  and 7 more (--json shows all)" in lines and len([l for l in lines if "red tests" in l]) == 4


def test_a_command_that_fails_all_day_has_one_line(core):
    for ago in (9000, 5000, 7000):
        job(core, "npm test", ago=ago, end="failed", reason="exit code 1")
    job(core, "npm test", ago=8000, end="failed", reason="exit code 2")
    r = made(core)
    bad = [l for l in report.lines(r) if " npm test: " in l]
    last = time.strftime("%Y-%m-%d %H:%M", time.localtime(max(b["ended_at"] for b in r["ended_badly"])))
    assert bad[0] == "  %s  npm test: exit code 1 (the last of 3 times)" % last
    assert len(bad) == 2 and bad[1].endswith("npm test: exit code 2") and len(r["ended_badly"]) == 4


def test_with_several_folders_waits_and_bad_endings_say_which(core, tmp_path):
    job(core, "npm test", wait=60, end="failed", reason="exit code 1")
    assert " in shop" not in printed(made(core))
    job(core, "npm test", cwd=tmp_path / "shop-fix-login")          # (went well there, and isn't in a list)
    assert "npm test in shop: exit" in printed(made(core))
    job(core, "npm test", wait=90, end="failed", reason="exit code 1", cwd=tmp_path / "shop-fix-login")
    text = printed(made(core))
    for line in ("npm test in shop (asked ", "npm test in shop-fix-login (asked ", "npm test in shop: exit", "npm test in shop-fix-login: exit"):
        assert line in text


def test_worktrees_with_the_same_name_are_told_apart(core, tmp_path):
    for name in ("1a2b", "3c4d"):
        cwd = tmp_path / "worktrees" / name / "web"
        cwd.mkdir(parents=True)
        job(core, "npm test", wait=60, end="failed", reason="exit code 1", cwd=cwd)
        learned(core, "npm test", [[1.0, 1.0]], cwd=cwd)
    job(core, "npm test", end="failed", reason="exit code 1")
    r = made(core)
    text = printed(r)
    for line in ("npm test in 1a2b/web (asked ", "npm test in 1a2b/web: exit", "npm test in 3c4d/web: exit", "npm test in shop: exit"):
        assert line in text
    assert "times)" not in text and sorted(c["folder"] for c in r["commands"]) == ["1a2b/web", "3c4d/web"]


def test_jobs_of_one_name_in_several_worktrees_have_their_folder(core):
    job(core, "go build", wait=40, cwd="/w/main")
    job(core, "go build", wait=40, end="failed", reason="exit code 1", cwd="/w/agent-b")
    job(core, "lint", wait=30, end="failed", reason="exit code 2", cwd="/w/main")
    text = printed(made(core))
    assert "  go build in main (asked " in text and "  go build in agent-b (asked " in text
    assert "  go build in agent-b: exit code 1" in text
    assert "  lint (asked " in text and "  lint: exit code 2" in text


def test_the_same_folder_of_a_monorepo_in_two_worktrees_is_told_apart(core):
    job(core, "npm test", wait=40, cwd="/w/main/packages/web")
    job(core, "npm test", wait=40, end="failed", reason="exit code 1", cwd="/w/agent-b/packages/web")
    text = printed(made(core))
    assert "  npm test in main/packages/web (asked " in text and "  npm test in agent-b/packages/web: exit code 1" in text


def test_a_long_wait_says_what_it_was_for(core):
    job(core, wait=300, label="web", waited_for="your limit from 08:00 to 23:59")
    job(core, wait=60, label="docs")
    r = made(core)
    assert [x["waited_for"] for x in r["waiting"]["longest"]] == ["your limit from 08:00 to 23:59", None]
    text = printed(r)
    assert ", waited for your limit from 08:00 to 23:59)" in text and text.count("waited for") == 1


def test_an_older_coordinator_sends_fewer_fields(core):
    job(core, label="big", state="needs_relaunch", end=None, reason="guard")
    job(core, label="impatient", ran=None, wait=90, end="cancelled", reason=run_max_wait.GAVE_UP)
    doc = report.build(core, 7)
    for j in doc["jobs"]:
        for k in ("paused_at", "updated_at", "waited_for"):
            del j[k]
    text = printed(report.summary(doc))
    assert "impatient: gave up waiting (--max-wait)\n" in text and "big: stopped by the memory guard" in text and "waited for" not in text


def test_a_report_without_a_wait_says_so(core):
    job(core)
    text = printed(made(core))
    assert "  The queue made no difference: the only job that started didn't have to wait." in text and "limits 50%" not in text
    job(core)
    text = printed(made(core))
    assert "  The queue made no difference: none of the 2 jobs that started had to wait." in text
    assert "To keep more of the computer for yourself: loadcap limits 50%" in text and "faster" not in text
    job(core, ran=None, state="running", end=None, exited=0, ended_at=None)         # it still waits
    assert "limits 50%" not in printed(made(core))


def test_what_doctor_ran_does_not_count(core):
    for label, cmd in zip(job_words.TEST_LABELS, system.TEST_JOBS):
        job(core, system.command_line(cmd), label=label, wait=5)
    assert made(core)["jobs"] == 0 and report.build(core, 7, short=True) == {"jobs": 0, "waited": 0, "wait_s": 0, "still": 0}
    st = json.loads(json.dumps(core.build_state(), default=str))
    assert len(st["jobs"]) == 2 and report.last_days(None, st) is None
    job(core, "npm test", label="test job 1")               # (somebody's own job of that name)
    assert made(core)["jobs"] == 1


def test_a_job_that_was_over_before_the_guard_ended_it_went_well(core):
    """The guard asks first and waits 45 s: the reason stays with a command that ends by itself in that time."""
    job(core, reason="guard")
    assert made(core)["ended"] == {"done": 1}


def test_a_refusal_is_not_a_start(core):
    job(core, ran=None, end="refused", reason="asks for 2 CPU cores, more than your cap of 1")
    r = made(core)
    assert (r["jobs"], r["started"], r["waiting"]["at_once"], r["waiting"]["jobs"]) == (1, 0, 0, 1)
    text = printed(r)
    assert "1 job asked for through loadcap, 0 started" in text and "1 refused" in text and "that started" not in text
    job(core, ran=None, wait=40, end="cancelled", reason=run_max_wait.GAVE_UP)          # (the time it lost still counts)
    assert made(core)["waiting"]["total_s"] == 40.0 and made(core)["started"] == 0


def test_what_asks_for_too_much_or_too_little(core):
    for _ in range(3):
        job(core, "cargo build", ram=8.0, cpu=3.0)
        job(core, "npm run e2e", ram=2.5, cpu=2.0)
        job(core, "make all", ram=2.0, cpu=12.0)
    learned(core, "cargo build", [[2.9, 2.6], [3.1, 2.4], [1.0, None]])
    learned(core, "npm run e2e", [[4.0, 1.0]] * 3, low=[5.9, 1.0, 4])      # (one that failed had used more)
    learned(core, "make all", [[1.0, 3.2]] * 8)
    r = made(core)
    assert [(h["command"], h["size"], h["kind"], h["write"]) for h in r["hints"]] == [
        ("npm run e2e", "ram_gb", "too_little", 7.5), ("make all", "cpu_cores", "too_much", 4), ("cargo build", "ram_gb", "too_much", 4)]
    text = printed(r)
    assert "- `cargo build` asks for 8 GB and never used more than 3.1 GB in its last 3 runs: leave out `--ram` or write `--ram 4`" in text
    assert "- `npm run e2e` asks for 2.5 GB and used up to 5.9 GB in its last 3 runs: leave out `--ram` or write `--ram 7.5`" in text
    assert "- `make all` asks for 12 cores and used at most 3.2 on average in its last 8 runs: leave out `--cpu` or write `--cpu 4`" in text
    assert "     3          8    3.1             3    2.6  cargo build" in text


def test_no_size_is_suggested_that_would_be_refused(core):
    core.mac.update(cores=8, ram_total_gb=16.0)
    core.update_settings({"ram_headroom_gb": 4, "max_cpu_cores": 3})
    job(core, "cargo build", ram=8.0, cpu=2.0)
    learned(core, "cargo build", [[11.0, 3.9]] * 3)
    r = made(core)
    assert [(h["size"], h["write"]) for h in r["hints"]] == [("cpu_cores", None), ("ram_gb", None)]
    text = printed(r)
    assert "used up to 11.0 GB in its last 3 runs: leave out `--ram` (a job here may ask for 12 GB at most)" in text
    assert "leave out `--cpu` (a job here may ask for 3 cores at most)" in text
    core.update_settings({"ram_headroom_gb": 2, "max_ram_gb": 13.5})
    assert made(core)["hints"][1]["write"] == 13.5
    core.update_settings({"max_ram_gb": 13})
    assert made(core)["hints"][1]["write"] is None
    core.update_settings({"max_cpu_cores": 1})
    job(core, "cargo build", ram=8.0, cpu=1.0)
    text = printed(made(core))
    assert "asks for 1 core and used up to 3.9 on average" in text and "(a job here may ask for 1 core at most)" in text


def test_no_hint_where_the_data_cannot_carry_it(core):
    job(core, "a build", ram=16.0)
    learned(core, "a build", [[1.0, 1.0]] * 2)                      # too few runs
    job(core, "b build", ram=16.0, guessed=GUESSED)
    learned(core, "b build", [[1.0, 1.0]] * 8)                      # loadcap chose the size: it corrects itself
    job(core, "docker build .", ram=16.0)
    learned(core, "docker build .", [[0.1, 0.1]] * 8)               # the daemon does the work, unseen
    job(core, "c build", ram=16.0, ago=7200)
    job(core, "c build", ram=4.0)
    learned(core, "c build", [[3.0, 1.0]] * 8)                      # corrected since
    job(core, "d build", ram=16.0)                                  # nothing learned
    r = made(core)
    assert r["hints"] == [] and r["not_measured"] == 1 and len(r["commands"]) == 4


@pytest.mark.parametrize("line", ["cd android && ./gradlew build", "docker build . | tee build.log", "npm ci; docker build ."])
def test_no_hint_when_a_shell_line_starts_the_daemons_program(core, line):
    argv = ["bash", "-lc", line]
    job(core, system.command_line(argv), ram=16.0)
    learned(core, argv, [[0.1, 0.1]] * 8)
    r = made(core)
    assert len(r["commands"]) == 1 and r["hints"] == []
    assert report.lines(r)[-1] == "  Not measured: what a daemon that ran before did for %s" % ("docker" if "docker" in line else "gradlew")


def test_the_table_says_nothing_of_daemons_where_there_is_none(core):
    job(core, "npm test")
    learned(core, "npm test", [[1.0, 1.0]])
    assert "daemon" not in "\n".join(report.lines(made(core)))


def test_a_command_of_which_only_run_times_are_known_was_not_measured(core):
    job(core, "npm test")
    learned(core, "npm test", [], secs=[4.0, 5.0])
    r = made(core)
    assert r["commands"] == [] and r["not_measured"] == 1
    assert "What the commands used: nothing is known" in report.lines(r)[-1]


@pytest.fixture
def workers(monkeypatch):
    """18 cores, and nothing in the environment that sets the workers of a build."""
    monkeypatch.setattr(run_workers, "_cores", lambda: 18)
    for k in ("CARGO_BUILD_JOBS", run_workers.OFF, run_workers.SET):
        monkeypatch.delenv(k, raising=False)


def test_the_key_is_found_as_run_made_it(core, workers):
    """With a worker limit that --cpu set, and through the --max-ram that is in front of the command for Resume."""
    word = run_workers.Workers(12.0, ["cargo", "build"], str(core.folder)).size_word()
    assert word
    learned(core, "cargo build", [[3.0, 4.0]] * 3, workers=word)
    job(core, "cargo build", cpu=12.0, ram=8.0, resume_cmd="/x/loadcap run -q --max-ram 9 -- cargo build")      # (before 0.6.0)
    job(core, "cargo build", cpu=12.0, ram=8.0, resume_run="/x/loadcap run -q", max_ram=9.0, follows=1)
    c, = made(core)["commands"]
    assert (c["command"], c["jobs"], c["used"]["ram_gb"]) == ("cargo build", 2, 3.0)


@pytest.mark.parametrize("end", ["cancelled", None])
def test_a_command_that_resume_started_again_did_not_wait_all_that_time(core, end):
    """Stopped, resumed (or resumed where loadcap may not start it), and removed from the list hours later."""
    job(core, "python train.py", ran=None, wait=3000, end=end, relaunches=1, pid=7, pid_started=now() - 60,
        **({} if end else {"state": "running", "exited": 0, "ended_at": None}))
    r = made(core)
    assert (r["started"], r["waiting"]["longest"], r["waiting"]["still"]) == (1, [], 0)
    assert report.waits([core.job_view(j) for j in core.db.q("SELECT * FROM jobs")]) == {"jobs": 1, "waited": 0, "wait_s": 0, "still": 0}


@pytest.mark.parametrize("cmd, guessed", [("./gradlew build", None), ("gradle build", GUESSED), ("dotnet build", GUESSED), ("cargo build", GUESSED)])
def test_every_worker_limit_can_be_read_again(core, workers, monkeypatch, cmd, guessed):
    """What loadcap sets for Gradle is an option, no number: the whole report ended with "invalid literal for int()"."""
    monkeypatch.setattr(os, "environ", {"HOME": str(core.folder)})
    word = run_workers.Workers(9.0, cmd.split(), str(core.folder)).size_word()          # (held to 9 cores; one that loadcap chose may be smaller)
    learned(core, cmd, [[3.0, 4.0]] * 3, workers=word)
    job(core, cmd, cpu=5.0 if guessed else 9.0, guessed=guessed)
    r = made(core)
    assert word and r["unread"] == [] and [c["jobs"] for c in r["commands"]] == [1]


def test_a_job_that_cannot_be_read_does_not_end_the_report(core, monkeypatch):
    job(core, wait=300)
    job(core, "make", resources={"cpu_cores": "four", "ram_gb": None})        # (only its size is unknown)
    job(core, "odd time", created_at="yesterday")                              # (GET /report can't take this one)
    job(core, "odd command", wait=60)                                          # (...and the command itself not this one)
    learned(core, "cargo build", [["much", 1.0]])                             # (nor these numbers)
    was = report.key_of
    monkeypatch.setattr(report, "key_of", lambda j, sizes: int("x") if j["label"] == "odd command" else was(j, sizes))
    r = made(core)
    assert (r["jobs"], r["ended"], r["waiting"]["longest_s"], r["commands"], r["not_measured"]) == (2, {"done": 2}, 300.0, [], 2)
    assert [w.split(":")[0] for w in r["unread"]] == ["TypeError", "ValueError"]
    assert "Not counted: 2 jobs that can't be read (TypeError: " in printed(r)
    assert report.build(core, 7, short=True)["jobs"] == 3         # (for `loadcap status`)


def test_the_key_of_a_run_that_was_held_to_the_total(core, workers):
    """`loadcap limits --cpu 3`: three workers, and a lease that loadcap chose and that may be smaller."""
    learned(core, "cargo build", [[0.7, 1.1]] * 3, workers="CARGO_BUILD_JOBS=3")
    job(core, "cargo build", cpu=1.0, ram=1.0, guessed=GUESSED)
    assert [c["command"] for c in made(core)["commands"]] == ["cargo build"]
    job(core, "cargo build", cpu=1.0, ram=1.0)          # (--cpu 1: that one had one worker)
    assert made(core)["commands"][0]["jobs"] == 1


@pytest.mark.parametrize("argv", [
    [".venv\\Scripts\\python.exe", "-m", "pytest", "tests\\unit"], ["C:\\Program Files\\x\\y.exe", "a b\\", "", "tab\there", "c\\"],
    ["cmd", "/c", 'echo "a b" & dir \\"x\\\\"'], ["bash", "-c", "cd web && ./gradlew build"], []])
def test_a_command_stored_on_windows_is_read_back_as_it_was(core, monkeypatch, argv):
    monkeypatch.setattr(system, "WINDOWS", True)
    assert report.argv_of({"resume_cmd": subprocess.list2cmdline(argv)}) == argv


def test_the_same_command_in_two_projects(core, tmp_path):
    (tmp_path / "api").mkdir()
    for cwd in (core.folder, tmp_path / "api"):
        job(core, "npm test", cwd=cwd)
        learned(core, "npm test", [[1.0, 1.0]], cwd=cwd)
    assert sorted(c["folder"] for c in made(core)["commands"]) == ["api", "shop"]


def test_jobs_in_a_folder_that_is_gone_are_named_as_such(core, tmp_path):
    (tmp_path / "wt").mkdir()
    for cwd in (core.folder, tmp_path / "wt"):
        job(core, "npm test", cwd=cwd)
        learned(core, "npm test", [[1.0, 1.0]], cwd=cwd)
    (tmp_path / "wt").rmdir()
    text = printed(made(core))
    assert "Not in the table: 1 job that nothing is known about (too short, failed, in an agent's sandbox, or in a folder that is gone)" in text


def test_nothing_there_and_learning_off(core):
    lines = report.lines(made(core))
    assert lines[0].endswith("0 jobs asked for through loadcap") and lines[-1] == report.NO_JOB
    job(core)
    assert "learned from runs of 10 s and more" in report.lines(made(core))[-1]
    core.update_settings({"learn_sizes": False})
    assert "`loadcap sizes on` turns it on" in report.lines(made(core))[-1]


def test_a_secret_in_the_command_is_not_shown(core):
    job(core, "npm run build --token=hunter2hunter2", wait=30)
    job(core, "npm run build --token=hunter2hunter2", wait=20, label="with --token hunter2hunter2")
    learned(core, "npm run build --token=hunter2hunter2", [[1.0, 1.0]])
    r = made(core)
    assert "hunter2" not in json.dumps(r)
    assert [x["job"] for x in r["waiting"]["longest"]] == ["npm run build --token=[secret]", "with --token [secret]"]


def test_a_long_wait_names_the_command_not_the_path_of_its_interpreter(core):
    script = os.path.join("tools", "build_docs.py")
    job(core, "%s %s" % (core.folder / ".venv" / "bin" / "python", core.folder / script), wait=30)
    assert made(core)["waiting"]["longest"][0]["job"] == "python " + script


def test_scripts_with_absolute_paths_can_be_told_apart(core):
    names = [os.path.join("tools", n) for n in ("build_docs.py", "train_index.py")]
    for name in names:
        cmd = "python %s --token hunter2hunter2" % (core.folder / name)
        for _ in range(3):
            job(core, cmd, ram=8.0)
        learned(core, cmd, [[1.0, 1.0]] * 3)
    assert [h["command"] for h in made(core)["hints"]] == ["python %s --token [secret]" % n for n in names]
    outside = {"cwd": "/w/shop", "resume_cmd": "make -C /w/shop-2 all", "label": "x"}
    assert report.command_of(outside) == "make -C /w/shop-2 all"


def test_the_command(core, monkeypatch, capsys):
    from loadcap.core import ApiError
    for days in (0, 61):
        with pytest.raises(ApiError):
            report.build(core, days)
    job(core)
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, timeout=10: report.build(core, int(path.split("=")[1])))
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--days", "1", "--json"])
    assert e.value.code == 0 and json.loads(capsys.readouterr().out)["days"] == 1


@pytest.mark.parametrize("days, person, options, shown", [
    (5, True, [], True), (2, True, [], False), (5, False, [], False), (5, True, ["--json"], False)])
def test_only_a_person_who_has_used_it_for_some_days_sees_once_where_to_say_so(
        core, tmp_path, monkeypatch, capsys, days, person, options, shown):
    from loadcap import init_asks
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    (tmp_path / "run").mkdir()
    for n in range(6):
        job(core, ago=86400.0 * (n % days) + 60)
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, timeout=10: report.build(core, int(path.split("=")[1])))
    monkeypatch.setattr(init_asks, "person_reads", lambda: person)
    for expected in (shown, False):
        with pytest.raises(SystemExit) as e:
            cli.main(["report"] + options)
        assert e.value.code == 0 and (report.TELL in capsys.readouterr().out) is expected
    assert (tmp_path / "run" / "link-shown").exists() is shown          # (an agent's report doesn't use it up)


def test_the_last_line_of_status_counts_as_the_report_does(core, monkeypatch):
    asked = []
    api = lambda method, path: asked.append(path) or report.build(core, 7, short="short=true" in path)  # noqa: E731
    last = lambda: report.last_days(api, json.loads(json.dumps(core.build_state(), default=str)))  # noqa: E731
    assert last() is None
    core.db.insert("jobs", {"id": "j_x", "backend": "mac", "label": "client.py", "created_at": now(), "updated_at": now()})
    job(core, wait=9999, ago=8 * 86400, updated_at=now())       # (asked for too long ago)
    assert last() is None
    job(core, id="j_now", ran=None, state="running", end=None, exited=0, ended_at=None)
    core.db.insert("leases", {"id": "l_now", "job_id": "j_now", "backend": "mac", "status": "queued", "created_at": now()})
    assert last() == "Last 7 days: 1 job, 1 still waits"        # (not "none waited", right below "1 waiting")
    core.db.x("DELETE FROM jobs WHERE id='j_now'")
    core.db.x("DELETE FROM leases")
    job(core, wait=2.9)              # (its own line said "starting now, after 2 s in the queue")
    assert last() == "Last 7 days: 1 job, none waited 3 s or more"
    job(core, ran=None, state="running", end=None, exited=0, ended_at=None, reason=run_endings.DIRECT_REASON)     # (outside the queue)
    assert last() == "Last 7 days: 2 jobs, none waited 3 s or more"
    job(core, id="j_later", ran=None, state="running", end=None, exited=0, ended_at=None)
    assert last() == "Last 7 days: 3 jobs, 1 yet to start, none of the others waited 3 s or more"
    core.db.insert("leases", {"id": "l_later", "job_id": "j_later", "backend": "mac", "status": "queued", "created_at": now()})
    assert last() == "Last 7 days: 3 jobs, none waited 3 s or more except the 1 still waiting"
    core.db.x("DELETE FROM leases")
    core.db.x("DELETE FROM jobs WHERE state='running'")
    job(core, wait=300)
    job(core, wait=90, ran=None, end="cancelled")               # gave up waiting
    job(core, ran=None, state="running", end=None, exited=0, ended_at=None)         # it still waits
    assert last() == "Last 7 days: 4 jobs, 2 waited, 6 min in all (was that needed? `loadcap report`)"
    assert made(core)["jobs"] == 4 and made(core)["waiting"]["total_s"] == pytest.approx(392.9, abs=0.2)
    assert not asked
    monkeypatch.setattr(snapshot, "MOST_FINISHED", 1)           # (GET /state lists only the newest ones)
    assert last() == "Last 7 days: 4 jobs, 2 waited, 6 min in all (was that needed? `loadcap report`)" and asked == ["/report?days=7&short=true"]
    old = {"jobs": [{"state": "finished", "backend": "mac", "waiter_pid": 5, "created_at": now()}]}    # an older coordinator
    assert report.last_days(None, old) == "Last 7 days: 1 job, none waited 3 s or more"


@pytest.mark.parametrize("days", ["0", "61", "-1", "x"])
def test_bad_days_are_rejected_before_asking_the_coordinator(monkeypatch, capsys, days):
    monkeypatch.setattr(cli, "api", lambda *a, **kw: pytest.fail("unexpected coordinator request"))
    with pytest.raises(SystemExit) as e:
        cli.main(["report", "--days", days])
    assert e.value.code == 2
    error = capsys.readouterr().err
    assert "loadcap report" in error and "--days" in error and "1 to 60" in error and "got %s" % days in error


@pytest.mark.parametrize("days", [1, 60])
def test_days_includes_both_ends_of_the_range(days):
    assert cli.build_parser().parse_args(["report", "--days", str(days)]).days == days
