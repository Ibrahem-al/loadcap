"""Learned sizes: the keys, what a run teaches, and that a guess never stops a command from running."""
import json
import os
import signal
import sqlite3
import subprocess

import pytest

from loadcap import cli, core as core_pkg, run_sizes
from loadcap.core import Core, learned
from loadcap.db import DB

ASK = {"backend": "mac", "cpu_cores": 2, "ram_gb": 2}


def norm(line):
    return run_sizes.normalise(line.split())


def same(a, b, which=0):
    return norm(a)[which] is not None and norm(a)[which] == norm(b)[which]


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1.9e9}
    monkeypatch.setattr(core_pkg, "now", lambda: t["now"])
    return t


@pytest.fixture
def core(tmp_path, clock, monkeypatch):
    """A 64 GB machine with 18 cores and 50 GB free; the footprint of a job is whatever the test says."""
    c = Core(DB(str(tmp_path / "s.db")))
    c.mac = dict(c.mac, cores=18, ram_total_gb=64.0, ram_available_gb=50.0)
    c.gb = {}
    monkeypatch.setattr(c, "_job_rss_gb", lambda j: c.gb.get(j["id"]))
    c.sid = c.register_session({"name": "agent"})["session_id"]
    return c


def start(c, keys=("a" * 32,), name="npm"):
    r = c.create_job({"session_id": c.sid, "backend": "mac", "label": "x", "size_keys": list(keys), "size_name": name})
    c.groups[r["job_id"]] = {"pgid": 999999, "started": 0, "child": None, "adopted": True}
    return r


def run(c, gb, reason="done", run_s=60.0, cores=3.0, samples=3, mark=None, **kw):
    """One whole run of a command. -> what the coordinator said about it when it started."""
    r = start(c, **kw)
    jid = r["job_id"]
    c.gb[jid] = gb
    for _ in range(samples):
        c._learning[jid]["due"] = 0.0
        c.learn_tick()
    if mark:            # (it was slowed, paused or asked to stop for a moment)
        getattr(c, mark)[jid] = {}
        c.learn_tick()
        getattr(c, mark).pop(jid)
    c.groups.pop(jid)
    c.report_state(jid, {"state": "finished", "exited": True, "end_reason": reason, "run_s": run_s, "cpu_s": cores * run_s})
    return r.get("learned")


def ask(c, **kw):
    return c.request_lease(dict(ASK, session_id=c.sid, **kw))


# -------------------------------------------------------------------------------------------------- the keys
def test_what_counts_as_the_same_command():
    assert not same("npm run build", "npm run dev")
    assert not same("cargo build", "cargo build --release")
    assert same("/opt/homebrew/bin/npm run build", "npm run build")
    assert same("npx -y next build", "next build") and same("NODE_ENV=production next build", "next build")
    assert same("python3.12 -m pytest -q", "pytest -q") and same("uv run --frozen pytest -q", "pytest -q")
    assert same("timeout -k 5 600 cargo build", "cargo build") and same("nice -n 10 make all", "make all")
    assert run_sizes.normalise(["bash", "-lc", "npm run build"]) == norm("npm run build")
    assert run_sizes.normalise(["sh", "-c", "a && b"])[0] == ["sh", "-c", "a && b"]
    assert same("docker build -t app:3f2a91c .", "docker build -t app:9b1c0de .")        # a commit id
    assert same("tool --out /tmp/abc123/x", "tool --out /tmp/zzz/y") and same("tool 2026-12-25", "tool 2026-12-26")
    assert not same("node --max-old-space-size=4096 b.js", "node --max-old-space-size=8192 b.js")
    assert run_sizes.normalise([]) == ([], None) and run_sizes.normalise(["env"]) == (["env"], None)


@pytest.mark.parametrize("a, b", [
    ("pytest -k login tests/a.py", "pytest -k logout tests/b.py"), ("cargo test parser", "cargo test lexer"),
    ("npm test -- --grep a", "npm test -- --grep b"), ("npm run test:unit -- a", "npm run test:unit -- b"),
    ("go test ./a/...", "go test -run X ./b/..."), ("npx playwright test a.spec.ts", "npx playwright test b.spec.ts"),
    ("pytest -n 8 a", "pytest b -n 8"),
])
def test_a_changed_filter_is_another_command_of_the_same_tests(a, b):
    assert not same(a, b) and same(a, b, 1), (norm(a), norm(b))


def test_worker_counts_and_other_suites_are_kept_apart_and_builds_have_no_family():
    assert not same("pytest -n 2 a", "pytest -n 8 a", 1) and not same("npm run test:unit", "npm run test:e2e", 1)
    assert norm("npm run build")[1] is None and norm("cargo build --test")[1] is None


def test_worktrees_of_one_repository_share_their_keys_and_folders_do_not(tmp_path):
    main, tree = tmp_path / "main", tmp_path / "tree"
    git = lambda *a, cwd=main: subprocess.run(  # noqa: E731
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(a), cwd=str(cwd), check=True, capture_output=True)
    (main / "web").mkdir(parents=True)
    (main / "web" / "f").write_text("x")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x")
    git("worktree", "add", "-q", str(tree))
    keys = lambda d, *cmd: run_sizes.job_fields(list(cmd) or ["npm", "run", "build"], str(d))["size_keys"]  # noqa: E731
    assert keys(main / "web") == keys(tree / "web") != keys(main)
    assert keys(main, "tool", str(main / "a.cfg")) == keys(tree, "tool", str(tree / "a.cfg"))
    (tmp_path / "other").mkdir()
    assert keys(tmp_path / "other") != keys(main)


def test_the_fields_hold_no_path_and_no_command(tmp_path):
    f = run_sizes.job_fields(["/opt/x/npm", "run", "build", "--token=hunter2"], str(tmp_path))
    assert f["size_name"] == "npm" and all(learned.KEY_RE.match(k) for k in f["size_keys"])
    assert "hunter2" not in json.dumps(f) and "tmp" not in json.dumps(f)
    assert run_sizes.job_fields([], str(tmp_path)) == {}


# ------------------------------------------------------------------------------------------------ choosing
def test_explicit_sizes_win_each_on_its_own():
    known = {"ram_gb": 7.5, "cpu_cores": 4.0, "runs": 6, "similar": False}
    pick = lambda *a: (lambda s: (s.cpu, s.ram, s.guessed, s.line({})))(run_sizes.choose(*a))  # noqa: E731
    assert pick(None, None, known) == (4.0, 7.5, ["cpu_cores", "ram_gb"],
                                       "loadcap run: leasing 4 cores and 7.5 GB (learned from 6 earlier runs)")
    assert pick(1.0, None, known)[:3] == (1.0, 7.5, ["ram_gb"]) and "memory: learned" in pick(1.0, None, known)[3]
    assert pick(None, 1.0, known)[:3] == (4.0, 1.0, ["cpu_cores"]) and "cores: learned" in pick(None, 1.0, known)[3]
    assert pick(2.0, 2.0, known) == (2.0, 2.0, [], None)
    assert pick(None, None, None)[:3] == (2.0, 2.0, []) and "the default" in pick(None, None, None)[3]
    cut = run_sizes.choose(None, None, dict(known, runs=1)).line({"cpu_cores": 4.0, "ram_gb": 5.0})
    assert "4 cores and 5 GB (learned from 1 earlier run; cut to" in cut


def test_an_estimate_ranks_below_a_learned_size_and_above_the_default():
    known, guess = {"ram_gb": 7.5, "cpu_cores": 4.0, "runs": 6}, {"cpu_cores": 9.0, "ram_gb": 3.0}
    pick = lambda *a, **k: (lambda s: (s.cpu, s.ram, s.guessed, s.line({})))(run_sizes.choose(*a, **k))  # noqa: E731
    both = ["cpu_cores", "ram_gb"]
    assert pick(None, None, known, guess, "cargo")[:3] == (4.0, 7.5, both)
    assert pick(None, None, None, guess) == (9.0, 3.0, both, "loadcap run: leasing 9 cores and 3 GB (estimated from the command)")
    assert pick(1.0, None, None, guess)[:3] == (1.0, 3.0, ["ram_gb"])
    assert pick(None, None, None, {"cpu_cores": None, "ram_gb": 3.0})[:3] == (2.0, 3.0, ["ram_gb"])
    # the work of docker is done by a daemon, where it is not measured: the larger one, each on its own
    assert pick(None, None, known, guess, "docker")[:3] == (9.0, 7.5, both)
    assert pick(None, None, None, guess, "docker")[:3] == (9.0, 3.0, both)


# ------------------------------------------------------------------------------------------------ learning
def test_a_run_teaches_the_next_one_its_peak_plus_a_margin(core):
    assert run(core, 6.0, cores=3.2) is None
    assert run(core, 5.0) == {"ram_gb": 7.5, "cpu_cores": 4.0, "runs": 1, "similar": False}     # 6 x 1.2, up to a half
    assert run(core, 5.0)["runs"] == 2
    assert run(core, 5.0, keys=("b" * 32,)) is None


def test_the_test_family_answers_for_a_filter_that_never_ran(core):
    fam = "f" * 32
    run(core, 8.0, keys=("a" * 32, fam))
    assert run(core, 0.5, keys=("b" * 32, fam)) == {"ram_gb": 10.0, "cpu_cores": 3.0, "runs": 1, "similar": True}
    for _ in range(20):         # many small filtered runs do not make the full suite forget its size
        run(core, 0.5, keys=("b" * 32, fam))
    assert run(core, 8.0, keys=("a" * 32, fam))["ram_gb"] == 10.0


def test_one_unusual_run_is_forgotten_after_a_few_more(core):
    run(core, 40.0)
    for _ in range(learned.KEEP_RUNS):
        run(core, 4.0)
    assert run(core, 4.0)["ram_gb"] == 5.0


@pytest.mark.parametrize("kw", [{"reason": "failed"}, {"reason": "cancelled"}, {"run_s": 3.0}, {"samples": 1}])
def test_a_failed_cancelled_or_short_run_only_raises_the_size(core, kw):
    run(core, 1.0, cores=1.0, **kw)
    assert not core.db.q("SELECT * FROM command_sizes"), "a small run that proves nothing was stored"
    run(core, 6.0)
    run(core, 1.0, **kw)
    assert run(core, 6.0, **kw)["runs"] == 1
    run(core, 9.0, **kw)
    assert run(core, 6.0)["ram_gb"] == 11.0


def test_a_slowed_or_stopped_run_teaches_a_minimum(core):
    for mark in ("_throttled", "_frozen", "_stops"):
        core.forget_sizes()
        run(core, 5.0, mark=mark)
        row = core.db.one("SELECT * FROM command_sizes")
        assert row["data"]["full"] == [] and row["data"]["low"][0] == 5.0, (mark, row)


def test_a_learned_size_is_never_below_the_default_nor_more_than_half_the_cores(core):
    run(core, 0.1, cores=0.2)
    assert run(core, 0.1, cores=18.0) == {"ram_gb": 2.0, "cpu_cores": 2.0, "runs": 1, "similar": False}
    assert run(core, 0.1)["cpu_cores"] == 9.0


def test_nothing_is_written_while_a_job_runs(core):
    jid = start(core)["job_id"]
    core.gb[jid] = 5.0
    before = core.db.conn.total_changes
    for i in range(50):
        core._learning[jid]["due"] = 0.0
        core.gb[jid] = 5.0 + i
        core.learn_tick()
    assert core.db.conn.total_changes == before and core._learning[jid]["ram"] == 54.0


def test_a_slow_reading_is_done_less_often(core, monkeypatch):
    jid = start(core)["job_id"]
    ticks = iter([100.0, 102.0])
    monkeypatch.setattr(learned.time, "perf_counter", lambda: next(ticks))
    core.learn_tick()
    assert core._learning[jid]["due"] == 100.0 + 2.0 / learned.SAMPLE_SHARE


def test_old_entries_expire_and_the_table_is_limited(core, clock, monkeypatch):
    monkeypatch.setattr(learned, "MAX_KEYS", 3)
    for i in range(5):
        clock["now"] += 1
        run(core, 5.0, keys=("%032x" % i,))
    assert [r["key"][-1] for r in core.db.q("SELECT key FROM command_sizes ORDER BY key")] == ["2", "3", "4"]
    clock["now"] += 61 * 86400
    assert start(core, keys=("%032x" % 4,)).get("learned") is None
    core.housekeeping(force=True)
    assert not core.db.q("SELECT * FROM command_sizes")


def test_switching_off_and_forgetting(core):
    run(core, 5.0)
    assert core.learned_sizes()["sizes"][0]["name"] == "npm"
    core.update_settings({"learn_sizes": False})
    assert "learned" not in start(core) and not core._learning
    core.update_settings({"learn_sizes": True})
    assert start(core)["learned"]["ram_gb"] == 6.0
    assert core.forget_sizes() == {"ok": True, "forgotten": 1} and "learned" not in start(core)


def test_bad_keys_and_numbers_are_ignored(core):
    for bad in ("x", [], ["../etc"], [1], ["a" * 32] * 3):
        assert "learned" not in core.create_job({"session_id": core.sid, "label": "x", "size_keys": bad})
    run(core, 5.0, run_s=-1)
    assert ask(core, guessed=7)["status"] == "granted"


def test_nothing_learned_is_published(core):
    run(core, 5.0, name="secretprog", keys=("c" * 32,))
    snap = json.dumps(core.public_snapshot())
    assert "secretprog" not in snap and "c" * 32 not in snap and "command_sizes" not in snap and "learn_sizes" not in snap


def test_an_older_loadcap_still_opens_the_file(tmp_path, core):
    run(core, 5.0)
    core.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con = sqlite3.connect(core.db.path)     # what older code does: named columns, no `guessed`, no new table
    con.execute("INSERT INTO leases (id, session_id, backend, cpu_cores, ram_gb, status) VALUES ('l_old','s','mac',1,1,'released')")
    con.commit()
    con.close()
    assert DB(core.db.path).one("SELECT guessed FROM leases WHERE id='l_old'")["guessed"] is None


# ------------------------------------------------------------------------------------------- a guess always fits
GUESS = {"cpu_cores": 9, "ram_gb": 40, "guessed": ["cpu_cores", "ram_gb"]}


def test_a_guess_is_cut_to_the_machine_and_the_caps_an_explicit_size_is_not(core):
    core.mac.update(cores=4, ram_total_gb=16.0, ram_available_gb=14.0)
    explicit = {k: v for k, v in GUESS.items() if k != "guessed"}
    assert ask(core, **explicit)["status"] == "refused"
    r = ask(core, **GUESS)
    assert r["status"] == "granted" and r["cpu_cores"] == 4 and 11 < r["ram_gb"] <= 14 - 2.4
    core.release_lease(r["lease_id"])
    core.update_settings({"max_cpu_cores": 1, "max_ram_gb": 1.5})
    r = ask(core, **GUESS)
    assert (r["status"], r["cpu_cores"], r["ram_gb"]) == ("granted", 1, 1.5)


@pytest.mark.parametrize("total, free", [(8.0, 7.9), (15.99, 9.37), (24.0, 23.33), (36.0, 30.01), (64.0, 63.7)])
def test_a_guess_runs_whenever_the_default_would(core, total, free):
    core.mac.update(cores=8, ram_total_gb=total, ram_available_gb=free)
    r = ask(core)
    assert r["status"] == "granted"
    core.release_lease(r["lease_id"])
    r = ask(core, **dict(GUESS, ram_gb=500))
    assert r["status"] == "granted" and r["ram_gb"] >= 2, r


def test_a_cap_lowered_while_a_guess_waits_does_not_refuse_it(core):
    first = ask(core, cpu_cores=18)
    r = ask(core, **GUESS)
    assert r["status"] == "queued"
    core.update_settings({"max_cpu_cores": 3, "max_ram_gb": 4})
    core.release_lease(first["lease_id"])
    l = core.db.one("SELECT * FROM leases WHERE id=?", (r["lease_id"],))
    assert (l["status"], l["cpu_cores"], l["ram_gb"]) == ("granted", 3, 4)


def busy(core, gb, lease_gb):
    jid = start(core, keys=("e" * 32,))["job_id"]
    core.gb[jid] = gb
    return ask(core, job_id=jid, ram_gb=lease_gb)["lease_id"]


def test_a_guess_waits_for_other_jobs_but_not_for_other_programs(core, clock):
    core.mac["ram_available_gb"] = 20.0         # 64 GB: other programs hold 34, the job 10; headroom 8
    lid = busy(core, 10.0, 10)
    r = ask(core, **GUESS)
    row = lambda: core.db.one("SELECT * FROM leases WHERE id=?", (r["lease_id"],))  # noqa: E731
    before = core.db.conn.total_changes
    for free in (20.0, 20.1, 19.9):
        core.mac["ram_available_gb"] = free
        core.schedule()
    assert row()["status"] == "queued" and row()["ram_gb"] == 40, "what was asked for must survive a dip in free memory"
    assert core.db.conn.total_changes - before <= 3          # (the reason names the free memory; the size is not written)
    core.gb.clear()
    core.mac["ram_available_gb"] = 30.0
    core.release_lease(lid)
    assert row()["status"] == "granted" and row()["ram_gb"] == 22.0


def test_a_guess_gives_way_after_half_an_hour_behind_a_long_job(core, clock):
    busy(core, 3.0, 3)
    r = ask(core, **dict(GUESS, ram_gb=43))
    status = lambda: core.db.one("SELECT * FROM leases WHERE id=?", (r["lease_id"],))  # noqa: E731
    assert r["status"] == "queued"
    clock["now"] += learned.GUESS_PATIENCE_S - 1
    core.schedule()
    assert status()["status"] == "queued"
    clock["now"] += 2
    core.schedule()
    assert (status()["status"], status()["ram_gb"], status()["cpu_cores"]) == ("granted", 42.0, 2)


# ----------------------------------------------------------------------------------- `loadcap run`, end to end
class Coordinator(object):
    """api() answered by a real Core in this process."""

    def __init__(self, core):
        self.core, self.log = core, []

    def __call__(self, method, path, body=None, timeout=10):
        self.log.append((method, path, body))
        p = path.strip("/").split("/")
        if (method, p[0]) == ("POST", "sessions"):
            return self.core.register_session(body) if len(p) == 1 else {}
        if (method, path) == ("POST", "/jobs"):
            return self.core.create_job(body)
        if (method, path) == ("POST", "/leases"):
            return self.core.request_lease(body)
        if method == "POST" and p[-1] == "state":
            return self.core.report_state(p[1], body)
        if method == "DELETE" and p[0] == "leases":
            return self.core.release_lease(p[1])
        return {}


@pytest.fixture
def loadcap_run(core, monkeypatch, capsys):
    api = Coordinator(core)
    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(cli, "_keep_awake_while", lambda pid: None)
    monkeypatch.setattr(signal, "signal", lambda *a: None)

    def go(*argv):
        api.log.clear()
        rc = cli.cmd_run(cli.build_parser().parse_args(["run"] + list(argv)))
        lease = next(b for m, p, b in api.log if (m, p) == ("POST", "/leases"))
        return rc, (lease["cpu_cores"], lease["ram_gb"]), capsys.readouterr().err
    go.api = api
    return go


def test_loadcap_run_uses_and_says_what_it_learned(core, loadcap_run):
    assert loadcap_run("--", "true")[:2] == (0, (2.0, 2.0))
    done = next(b for m, p, b in loadcap_run.api.log if p.endswith("/state"))
    assert done["run_s"] >= 0 and done["cpu_s"] >= 0
    keys = next(b for m, p, b in loadcap_run.api.log if p == "/jobs")["size_keys"]
    run(core, 6.0, cores=3.2, keys=keys)
    rc, lease, err = loadcap_run("--", "true")
    assert lease == (4.0, 7.5)
    assert err == "loadcap run: leasing 4 cores and 7.5 GB (learned from 1 earlier run)\n"
    assert loadcap_run("--ram", "3", "--", "true")[1] == (4.0, 3.0)
    rc, lease, err = loadcap_run("--cpu", "1", "--ram", "3", "--", "true")
    assert lease == (1.0, 3.0) and err == ""
    assert loadcap_run("-q", "--", "true")[1:] == ((4.0, 7.5), "")


def test_loadcap_run_takes_the_hooks_numbers_as_estimates(core, loadcap_run):
    core.mac.update(cores=4)
    rc, lease, err = loadcap_run("--approx-cpu", "9", "--approx-ram", "3", "--", "true")
    assert rc == 0 and lease == (9.0, 3.0) and "leasing 4 cores and 3 GB (estimated from the command; cut to" in err
    keys = next(b for m, p, b in loadcap_run.api.log if p == "/jobs")["size_keys"]
    run(core, 6.0, cores=3.2, keys=keys)
    assert loadcap_run("--approx-cpu", "9", "--approx-ram", "3", "--", "true")[1] == (4.0, 7.5)


def test_refusal_names_the_largest_size_that_fits(core):
    core.mac.update(cores=18, ram_total_gb=64.0, ram_available_gb=60.0)
    core.update_settings({"ram_headroom_gb": 8})
    r = core.check_lease({"cpu_cores": 32, "ram_gb": 1})
    assert r["status"] == "refused"
    assert r["reason"].startswith("asks for more cores (32)") and "(18)" in r["reason"], r

    r = core.check_lease({"cpu_cores": 1, "ram_gb": 60})
    assert r["status"] == "refused" and "ask for at most 56 GB" in r["reason"], r
    assert core.check_lease({"cpu_cores": 1, "ram_gb": 56})["status"] != "refused"

    core.update_settings({"max_ram_gb": 20})            # (your own cap is lower)
    r = core.check_lease({"cpu_cores": 1, "ram_gb": 60})
    assert r["status"] == "refused" and "ask for at most 20 GB" in r["reason"], r
    assert core.check_lease({"cpu_cores": 1, "ram_gb": 20})["status"] != "refused"
    core.update_settings({"max_ram_gb": 0})

    # Fractional RAM rounds down so the suggested ceiling is never refused.
    core.mac.update(ram_total_gb=15.99, ram_available_gb=15.0)
    core.update_settings({"ram_headroom_gb": 2.4})
    r = core.check_lease({"cpu_cores": 1, "ram_gb": 14})
    assert r["status"] == "refused" and "ask for at most 13.5 GB" in r["reason"], r
    assert core.check_lease({"cpu_cores": 1, "ram_gb": 13.5})["status"] != "refused"


# ----------------------------------------------------------------------- the usual size of a well-known command
@pytest.fixture
def tool(tmp_path):
    """Programs with well-known names that do nothing."""
    def make(name):
        p = tmp_path / (name + ".bat" if os.name == "nt" else name)
        p.write_text("@exit /b 0\n" if os.name == "nt" else "#!/bin/sh\n")
        p.chmod(0o755)
        return str(p)
    return make


def test_the_usual_size_is_cut_to_a_small_machine(core, loadcap_run, tool, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)            # (a tool that uses every core asks for half of them)
    core.mac.update(cores=2, ram_total_gb=4.0, ram_available_gb=3.5)
    core.update_settings({"ram_headroom_gb": 1})
    rc, asked, err = loadcap_run("--", tool("cargo"), "build")
    assert rc == 0 and asked == (6.0, 8.0)
    assert err.startswith("loadcap run: leasing 2 cores and 2.5 GB (usual for cargo build; cut to what fits this machine now)\n")
    assert loadcap_run("--", tool("make"), "-j19")[0] == 0
    for size in (("--cpu", "3"), ("--ram", "3.5")):         # a size that was given stays as it is
        rc, _asked, err = loadcap_run(*size + ("--", tool("cargo"), "build"))
        assert rc == 1 and "lease refused" in err


def test_the_usual_size_is_cut_to_the_caps(core, loadcap_run, tool, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    core.update_settings({"max_cpu_cores": 4, "max_ram_gb": 5})
    rc, _asked, err = loadcap_run("--", tool("cargo"), "build")
    assert rc == 0 and "leasing 4 cores and 5 GB (usual for cargo build; cut to" in err
    rc, _asked, err = loadcap_run("--", tool("make"), "-j19")
    assert rc == 0 and "leasing 4 cores and 5 GB (19 workers in the command; usual for make; cut to" in err
    for size in (("--cpu", "6"), ("--ram", "8")):
        rc, _asked, err = loadcap_run(*size + ("--", tool("cargo"), "build"))
        assert rc == 1 and "your cap of" in err


def test_nothing_is_said_to_be_leased_without_a_coordinator(monkeypatch, capfd, tool):
    monkeypatch.setattr(cli, "ensure_up", lambda: False)
    monkeypatch.setattr(cli.sandbox_queue, "connect", lambda: None)
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", tool("cargo"), "build"])) == 0
    err = capfd.readouterr().err
    assert "coordinator unavailable" in err and "leasing" not in err
