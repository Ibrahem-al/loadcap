"""Learned sizes: the keys, what a run teaches, and that a guess never stops a command from running."""
import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys

import pytest

from loadcap import cli, core as core_pkg, project_file, run_cmd, run_sizes, run_workers
from loadcap.core import Core, learned
from loadcap.db import DB
from loadcap.leftover_kinds import MARKERS

ASK = {"backend": "mac", "cpu_cores": 2, "ram_gb": 2}


def norm(line):
    return run_sizes.normalise(line.split())


def same(a, b, which=0):
    return norm(a)[which] is not None and norm(a)[which] == norm(b)[which]

def test_npm_cli_entrypoint_uses_npm_size_family():
    assert norm("npm-cli run test") == norm("npm run test")
    assert norm("node /a/node_modules/npm/bin/npm-cli.js run test") == norm("npm run test")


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


def measure(c, jid, gb, samples=3):
    c.gb[jid] = gb
    for _ in range(samples):
        c._learning[jid]["due"] = 0.0
        c.learn_tick()


def ended(c, jid, reason="done", run_s=60.0, cpu_s=180.0):
    c.report_state(jid, {"state": "finished", "exited": True, "end_reason": reason, "run_s": run_s, "cpu_s": cpu_s})


def run(c, gb, reason="done", run_s=60.0, cores=3.0, samples=3, mark=None, **kw):
    """One whole run of a command. -> what the coordinator said about it when it started."""
    r = start(c, **kw)
    jid = r["job_id"]
    measure(c, jid, gb, samples)
    if mark:            # (it was slowed, paused or asked to stop for a moment)
        getattr(c, mark)[jid] = {}
        c.learn_tick()
        getattr(c, mark).pop(jid)
    c.groups.pop(jid)
    ended(c, jid, reason, run_s, cores * run_s)
    return r.get("learned")


def ask(c, **kw):
    return c.request_lease(dict(ASK, session_id=c.sid, **kw))


def lease(c, r):
    """What has become of the lease in this answer: (status, cores, GB)."""
    row = c.db.one("SELECT * FROM leases WHERE id=?", (r["lease_id"],))
    return row["status"], row["cpu_cores"], row["ram_gb"]


def chosen(*a, **k):
    """-> (cores, GB, which of them are guesses, the line about it)"""
    s = run_sizes.choose(*a, **k)
    return s.cpu, s.ram, s.guessed, s.line({})


# -------------------------------------------------------------------------------------------------- the keys
def test_pytest_family_uses_the_last_worker_option():
    assert not same("pytest -n 10 -n 0 a", "pytest -n 0 -n 10 b", 1)
    assert same("pytest -n 10 -n 0 a", "pytest --numprocesses=0 b", 1)
    assert same("pytest -n 2 -qnlogical a", "pytest -n logical b", 1)
    assert not same("pytest -n2 -n10 a", "pytest -n10 a")
    assert not run_sizes.whole_suite("pytest a -n 10 -n 0".split())


def test_a_marker_that_only_leaves_tests_out_is_the_whole_suite():
    assert run_sizes.whole_suite(["pytest", "-m", "not slow and not gpu"])
    assert not run_sizes.whole_suite(["pytest", "-m", "gpu and not slow"])
    assert not run_sizes.whole_suite(["jest", "-t", "not found"])       # (the name of a test)
    assert run_sizes.whole_suite(["rspec", "--tag", "~slow", "spec/"])
    assert not run_sizes.whole_suite(["rspec", "--tag", "slow"])


def test_a_limit_on_the_workers_of_pytest_has_a_size_of_its_own():
    family = [run_sizes.normalise(c.split())[1] for c in ("pytest -n auto", "pytest -n auto --maxprocesses 3", "pytest a.py -n auto --maxprocesses=3")]
    assert family[0] != family[1] == family[2]
    assert same("mix test a --max-cases 2", "mix test b --max-cases=2", 1) and not same("mix test a --max-cases 2", "mix test b", 1)


def test_what_counts_as_the_same_command():
    assert not same("npm run build", "npm run dev")
    assert not same("cargo build", "cargo build --release")
    assert same("/opt/homebrew/bin/npm run build", "npm run build")
    assert same("npx -y next build", "next build") and same("NODE_ENV=production next build", "next build")
    assert same("python3.12 -m pytest -q", "pytest -q") and same("uv run --frozen pytest -q", "pytest -q")
    assert same("php8.2 artisan serve", "php artisan serve")
    assert same("timeout -k 5 600 cargo build", "cargo build") and same("nice -n 10 make all", "make all")
    assert run_sizes.normalise(["bash", "-lc", "npm run build"]) == norm("npm run build")
    assert run_sizes.normalise(["sh", "-c", "a && b"])[0] == ["sh", "-c", "a && b"]
    assert same("docker build -t app:3f2a91c .", "docker build -t app:9b1c0de .")        # a commit id
    assert same("tool --out /tmp/abc123/x", "tool --out /tmp/zzz/y") and same("tool 2026-12-25", "tool 2026-12-26")
    # a script is the program: only its folder may change
    assert same("python /tmp/abc123/a.py", "python /private/tmp/zzz/a.py") and not same("python /tmp/a.py", "python /tmp/b.py")
    for line in ("node /tmp/%s.mjs && x", "node /tmp/%s.mjs; x", "node '/tmp/%s.mjs' | x"):
        assert run_sizes.normalise(["sh", "-c", line % "a"]) != run_sizes.normalise(["sh", "-c", line % "b"])
    assert not same("python a.py --rows 1000000", "python a.py --rows 50000000")
    assert same("python a.py --day 20261229", "python a.py --day 20261230")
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
    assert not same("jest -i a", "jest a", 1) and not same("vitest run --no-file-parallelism", "vitest run", 1)
    assert not same("dart test --concurrency=1", "dart test", 1) and same("jest --runInBand a", "jest b -i", 1)
    assert norm("npm run build")[1] is None and norm("cargo build --test")[1] is None


def test_go_test_package_and_test_parallelism():
    a = "go test -p 2 -parallel 4 ./a"
    assert same(a, "go test -p=2 -parallel=4 ./b", 1)
    assert not same(a, "go test -p 1 -parallel 4 ./b", 1)
    assert not same(a, "go test -p 2 -parallel=8 ./b", 1)
    assert same("go test -parallel 8 -parallel=4 ./a", "go test -parallel 4 ./b", 1)
    assert not same("go test -parallel 8 -parallel=4 ./a", "go test -parallel 4 -parallel=8 ./b", 1)
    assert run_sizes.whole_suite("go test -parallel 4 ./...".split())
    assert not run_sizes.whole_suite("go test ./a -parallel=4".split())


def test_go_test_parallel_only_takes_an_integer_before_args():
    for option in ("-parallel4", "-parallel=50%", "-parallel auto", "-parallel=logical", "-parallel"):
        assert same("go test ./a " + option, "go test ./b", 1)
    assert same("pytest a -- -parallel=4", "pytest b", 1)
    line = "go test -p 2 ./a -args -parallel=8 -p 9"
    assert same(line, "go test -p 2 ./b", 1)
    assert not same(line, "go test -p 2 ./a")


@pytest.mark.parametrize("line, whole", [
    ("pytest", True), ("pytest -q -n 4 tests/", True), ("pytest -k login", False), ("pytest tests/a.py", False), ("npx vitest run", True),
    ("vitest run src/a", False), ("go test ./...", True), ("go test ./a", False), ("cargo test --release", True), ("cargo test parser", False),
    ("npm test", True), ("npm test -- a", False), ("npx playwright test", True), ("playwright test a.spec.ts", False), ("cargo build", False)])
def test_the_size_of_some_tests_does_not_lower_that_of_the_whole_suite(line, whole):
    assert run_sizes.whole_suite(line.split()) is whole
    some = {"cpu_cores": 2.0, "ram_gb": 6.0, "runs": 1, "similar": True}
    usual = [({"cpu_cores": 4.0, "ram_gb": 4.0}, "usual")]
    assert chosen(None, None, some, usual=usual, whole=whole)[:2] == (4.0 if whole else 2.0, 6.0)
    assert chosen(None, None, dict(some, similar=False), usual=usual, whole=whole)[0] == 2.0           # (measured itself)


@pytest.mark.parametrize("known, whole", [({"similar": True}, True), ({"minimum": True}, False)])
def test_the_workers_in_the_command_count_after_a_run_that_was_only_a_part(known, whole):
    """The usual cores of a tool may not take their place, only because that run needed as many as the command says."""
    usual = [({"cpu_cores": 2.0}, "2 workers in the command"), ({"cpu_cores": 9.0, "ram_gb": 4.0}, "usual for jest")]
    some = dict({"cpu_cores": 2.0, "ram_gb": 2.0, "runs": 1}, **known)
    assert chosen(None, None, some, usual=usual, whole=whole)[:2] == (2.0, 4.0)
    assert chosen(None, None, dict(some, cpu_cores=1.0), usual=usual, whole=whole)[:2] == (2.0, 4.0)
    assert chosen(None, None, dict(some, cpu_cores=3.0), usual=usual, whole=whole)[:2] == (3.0, 4.0)


@pytest.mark.parametrize("flag", ["--detect-open-handles", "--detectOpenHandles"])
def test_jest_handle_detection_uses_the_serial_family(flag):
    cmd = "node node_modules/jest/bin/jest.js a " + flag
    assert same(cmd, "jest -i b", 1)
    assert not same(cmd, "jest b", 1)
    assert not run_sizes.whole_suite(cmd.split())


def test_jest_handle_detection_alias_does_not_change_other_runners():
    assert same("pytest a -- --detect-open-handles", "pytest b", 1)
    assert same("vitest run a --detect-open-handles", "vitest run b", 1)


@pytest.mark.parametrize("line, other", [
    ("jest a -- -i", "jest b"), ("jest a -- --detect-open-handles", "jest b"),
    ("npm exec -- jest -i -- --maxWorkers=3", "jest -i b"),
    ("vitest run a -- --no-file-parallelism", "vitest run b"),
    ("pytest -n 3 a -- -n8", "pytest -n 3 b"), ("playwright test a -- --workers=8", "playwright test b"),
    ("cargo test -j2 a -- -j8", "cargo test -j2 b"), ("go test ./a -- -parallel=4 -p 8", "go test ./b"),
])
def test_runner_separator_keeps_the_filter_out_of_worker_options(line, other):
    assert same(line, other, 1) and not same(line, other)


def test_runner_separator_preserves_forwarded_workers():
    assert not same("jest a -- -i", "jest b -i", 1)
    assert not run_sizes.whole_suite("jest a -i".split())
    assert not same("npm test -- --maxWorkers=2 a", "npm test -- --maxWorkers=4 b", 1)
    assert not same("cargo test a -- --test-threads 2", "cargo test b -- --test-threads=4", 1)


def test_playwright_install_is_no_test_run():
    assert norm("npx playwright install")[1] is None and norm("npx playwright test a")[1] == ["playwright", "test"]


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


def test_a_worktree_shares_its_keys_where_text_files_are_not_utf8(tmp_path, monkeypatch):
    """Git writes these paths in UTF-8; open() on a Western Windows reads cp1252."""
    main, tree = tmp_path / "Jürgen" / "main", tmp_path / "Jürgen" / "tree"
    ours = main / ".git" / "worktrees" / "tree"
    ours.mkdir(parents=True)
    tree.mkdir()
    (ours / "commondir").write_text("../..\n")
    (tree / ".git").write_bytes(("gitdir: %s\n" % ours).encode("utf-8"))
    monkeypatch.setattr(run_sizes, "open", lambda f, mode="r", encoding="cp1252", **k: open(f, mode, encoding=encoding, **k), raising=False)
    assert run_sizes.project(str(tree))[0] == run_sizes.project(str(main))[0]


@pytest.mark.skipif(os.name == "nt", reason="/dev/null")
def test_a_git_that_is_neither_folder_nor_file_is_no_repository(tmp_path):
    """...as where a sandbox puts /dev/null over it."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "web").mkdir()
    before = run_sizes.project(str(tmp_path / "web"))
    (tmp_path / "web" / ".git").symlink_to(os.devnull)
    assert run_sizes.project(str(tmp_path / "web")) == before and before[1] == os.path.realpath(str(tmp_path))


def test_direct_scripts_keep_their_directory_in_the_key_only(tmp_path):
    def fields(*cmd):
        return run_sizes.job_fields(cmd, str(tmp_path))

    script = fields("./bin/check.sh")
    assert script["size_name"] == "check.sh" and len(script["size_keys"]) == 1
    assert script == fields("env", "bin/check.sh") == fields(str(tmp_path / "bin" / "check.sh"))
    assert script != fields("./scripts/check.sh")
    assert script != fields("check.sh")
    assert script != fields("./bin/check.sh", "--all")


def test_the_fields_hold_no_path_and_no_command(tmp_path):
    f = run_sizes.job_fields(["/opt/x/npm", "run", "build", "--token=hunter2"], str(tmp_path))
    assert f["size_name"] == "npm" and all(learned.KEY_RE.match(k) for k in f["size_keys"])
    assert "hunter2" not in json.dumps(f) and "tmp" not in json.dumps(f)
    assert run_sizes.job_fields([], str(tmp_path)) == {}


@pytest.mark.parametrize("line, stdin", [
    ("python3 -", True), ("uv run python -u - --day 3", True), ("python", True), ("bash -s x", True), ("duckdb shop.db", True), ("node -", True),
    ("bash -euo pipefail", True), ("bash -es", True), ("bash -eu a.sh", False), ("duckdb shop.db -cmd 'set threads=2'", True),
    ("python a.py", False), ("python -c 1", False), ("python -m build", False), ("bash a.sh", False), ("node --test", False),
    ("duckdb shop.db -c 1", False), ("duckdb -f a.sql", False), ("duckdb shop.db 'select 1'", False),
])
def test_a_program_that_comes_from_stdin_is_not_taken_for_the_one_before(tmp_path, line, stdin):
    f = run_sizes.job_fields(shlex.split(line), str(tmp_path))
    assert ("size_keys" not in f) == stdin and f["size_name"] in ("python", "bash", "node", "duckdb", "build")


# ------------------------------------------------------------------------------------------------ choosing
def test_explicit_sizes_win_each_on_its_own():
    known = {"ram_gb": 7.5, "cpu_cores": 4.0, "runs": 6, "similar": False}
    assert chosen(None, None, known) == (4.0, 7.5, ["cpu_cores", "ram_gb"],
                                       "loadcap run: asks the queue for 4 cores and 7.5 GB (learned from 6 earlier runs)")
    assert chosen(1.0, None, known)[:3] == (1.0, 7.5, ["ram_gb"]) and "memory: learned" in chosen(1.0, None, known)[3]
    assert chosen(None, 1.0, known)[:3] == (4.0, 1.0, ["cpu_cores"]) and "cores: learned" in chosen(None, 1.0, known)[3]
    assert chosen(2.0, 2.0, known) == (2.0, 2.0, [], None)
    assert chosen(None, None, None)[:3] == (2.0, 2.0, ["cpu_cores", "ram_gb"]) and "the default" in chosen(None, None, None)[3]
    cut = run_sizes.choose(None, None, dict(known, runs=1)).line({"cpu_cores": 4.0, "ram_gb": 5.0})
    assert "4 cores and 5 GB (learned from 1 earlier run; cut to" in cut


def test_an_estimate_ranks_below_a_learned_size_and_above_the_default():
    known, guess = {"ram_gb": 7.5, "cpu_cores": 4.0, "runs": 6}, {"cpu_cores": 9.0, "ram_gb": 3.0}
    both = ["cpu_cores", "ram_gb"]
    assert chosen(None, None, known, guess, "cargo")[:3] == (4.0, 7.5, both)
    assert chosen(None, None, None, guess) == (9.0, 3.0, both, "loadcap run: asks the queue for 9 cores and 3 GB (estimated from the command)")
    assert chosen(1.0, None, None, guess)[:3] == (1.0, 3.0, ["ram_gb"])
    assert chosen(None, None, None, {"cpu_cores": None, "ram_gb": 3.0})[:3] == (2.0, 3.0, both)
    # the work of docker is done by a daemon, where it is not measured: the larger one, each on its own
    assert chosen(None, None, known, guess, "docker")[:3] == (9.0, 7.5, both)
    assert chosen(None, None, None, guess, "docker")[:3] == (9.0, 3.0, both)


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


@pytest.mark.parametrize("kw", [{"reason": "failed"}, {"mark": "_throttled"}])
def test_a_runaway_is_forgotten_too_while_no_run_counts_as_whole(core, kw):
    """The memory guard stopped it at 40 GB, and the tests stay red (or the CPU cap stays on) after that."""
    run(core, 4.0)
    run(core, 40.0, reason="stopped")
    for i in range(learned.KEEP_RUNS):
        assert run(core, 4.0, cores=3.1 + i / 10, **kw)["ram_gb"] == 48.0       # (a little more CPU doesn't start the count again)
    for _ in range(2 * learned.KEEP_RUNS):
        assert run(core, 4.0, **kw)["ram_gb"] == 5.0


@pytest.mark.parametrize("kw", [{"reason": "cancelled"}, {"reason": "failed", "run_s": 3.0}])
def test_runs_that_were_cut_short_make_nothing_forgotten(core, kw):
    run(core, 9.0, reason="failed")
    for _ in range(2 * learned.KEEP_RUNS):
        run(core, 1.0, **kw)
    assert start(core)["learned"]["ram_gb"] == 11.0


@pytest.mark.parametrize("last", [{"reason": "failed"}, {}])
def test_the_largest_run_since_a_runaway_takes_its_place_not_the_newest(core, last):
    """The tests need 9 GB and stay red. The last run that is counted broke early, or was a small one that ended well."""
    run(core, 40.0, reason="stopped")
    for _ in range(learned.KEEP_RUNS - 1):
        run(core, 9.0, reason="failed")
    assert run(core, 3.0, **last)["ram_gb"] == 48.0
    assert start(core)["learned"]["ram_gb"] == 11.0


def test_a_command_that_always_fails_keeps_its_size(core):
    run(core, 9.0, reason="failed")
    for _ in range(3 * learned.KEEP_RUNS):
        assert run(core, 8.9, reason="failed")["ram_gb"] == 11.0


@pytest.mark.parametrize("kw", [{"reason": "failed"}, {"reason": "cancelled"}, {"run_s": 3.0}, {"samples": 1}])
def test_a_failed_cancelled_or_short_run_only_raises_the_size(core, kw):
    run(core, 1.0, cores=1.0, **kw)
    assert not core.learned_sizes()["sizes"], "a small run that proves nothing was stored"
    run(core, 6.0)
    run(core, 1.0, **kw)
    assert run(core, 6.0, **kw)["runs"] == 1
    run(core, 9.0, **kw)
    assert run(core, 6.0)["ram_gb"] == 11.0


@pytest.mark.parametrize("kw", [{"reason": "failed"}, {"run_s": 3.0}, {"mark": "_frozen"}])
def test_a_first_run_that_was_cut_short_does_not_lower_the_usual_size(core, kw):
    """A compile error after 1.8 GB: the next `cargo build` still gets the usual 8 GB."""
    usual = [({"cpu_cores": 9.0, "ram_gb": 8.0}, "usual for cargo build")]
    pick = lambda known: chosen(None, None, known, None, "cargo", usual)[:2]  # noqa: E731
    run(core, 1.8, cores=1.0, **kw)
    assert pick(run(core, 12.0, cores=1.0, **kw)) == (9.0, 8.0)
    assert pick(run(core, 1.8, cores=1.0)) == (9.0, 14.5)       # (it can raise it)
    core.forget_sizes()
    run(core, 1.8, cores=1.0)
    assert pick(run(core, 1.8, cores=1.0)) == (2.0, 2.5)        # a full run counts as it is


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


def test_after_three_whole_runs_a_small_command_gets_a_small_lease(core):
    for _ in range(3):
        assert (run(core, 0.6, cores=0.7) or {"ram_gb": 2.0, "cpu_cores": 2.0})["ram_gb"] == 2.0
    assert start(core)["learned"] == {"ram_gb": 1.0, "cpu_cores": 1.0, "runs": 3, "similar": False}
    assert core.learned_sizes()["sizes"][0]["ram_gb"] == 1.0
    run(core, 1.1, cores=1.4)           # the largest one counts, with the margin, and at once
    assert run(core, 0.6, cores=0.7) == {"ram_gb": 1.5, "cpu_cores": 2.0, "runs": 4, "similar": False}


@pytest.mark.parametrize("reason", ["failed", "cancelled", "stopped"])
def test_a_run_that_was_cut_short_raises_a_small_size_too(core, reason):
    for before in (2, 3):               # (also when the size is not small yet: the next whole run would make it so)
        core.forget_sizes()
        for _ in range(before):
            run(core, 0.6, cores=0.7)
        run(core, 1.5, cores=0.7, reason=reason)
        run(core, 0.6, cores=0.7)
        assert start(core)["learned"]["ram_gb"] == 2.0, before      # 1.5 x 1.2, up to a half


def test_a_daemon_and_a_filter_that_never_ran_get_no_small_lease(core):
    fam = "f" * 32
    for _ in range(4):
        run(core, 0.1, cores=0.1, keys=("d" * 32,), name="docker")
        run(core, 0.1, cores=0.1, keys=("a" * 32, fam), name="pytest")
    assert start(core, keys=("d" * 32,), name="docker")["learned"]["ram_gb"] == 2.0
    assert start(core, keys=("b" * 32, fam), name="pytest")["learned"] == {"ram_gb": 2.0, "cpu_cores": 2.0, "runs": 4, "similar": True}
    assert start(core, keys=("a" * 32, fam), name="pytest")["learned"]["cpu_cores"] == 1.0


def test_the_list_shows_the_size_that_a_run_would_get(core):
    """Three small filters say nothing about the whole suite, and `loadcap sizes` doesn't say so either."""
    for _ in range(3):
        run(core, 0.5, cores=0.6, keys=("a" * 32, "b" * 32))
    shown = {r["similar"]: (r["cpu_cores"], r["ram_gb"]) for r in core.learned_sizes()["sizes"]}
    assert shown == {False: (1.0, 1.0), True: (2.0, 2.0)}
    got = core.learned_for(["c" * 32, "b" * 32])
    assert (got["cpu_cores"], got["ram_gb"]) == shown[True]


def test_two_small_builds_fit_next_to_each_other_on_three_cores(core):
    core.update_settings({"max_cpu_cores": 3, "max_ram_gb": 4})
    for keys in (("a" * 32,), ("b" * 32,)):
        for _ in range(3):
            run(core, 0.7, cores=1.1, keys=keys)
    for keys in (("a" * 32,), ("b" * 32,)):
        size = start(core, keys=keys)["learned"]
        r = ask(core, cpu_cores=size["cpu_cores"], ram_gb=size["ram_gb"], guessed=["cpu_cores", "ram_gb"])
        assert r["status"] == "granted"


def test_the_total_is_said_with_the_session(core, monkeypatch):
    said = lambda: (core.register_session({"name": "x"})["max_cpu_cores"], project_file.total_cores(lambda *a: core.build_state()))  # noqa: E731
    assert said() == (0, None)
    core.update_settings({"max_cpu_cores": 6, "limit_rules": {"active": {"max_cpu_cores": 3}}})
    monkeypatch.setattr(core.situation, "state", lambda name: (False, "x"))
    assert said() == (6, 6)
    monkeypatch.setattr(core.situation, "state", lambda name: (True, "x"))
    assert said() == (3, 3)


def test_nothing_is_written_while_a_job_runs(core):
    jid = start(core)["job_id"]
    before = core.db.conn.total_changes
    for i in range(50):
        measure(core, jid, 5.0 + i, 1)
    assert core.db.conn.total_changes == before and core._learning[jid]["ram"] == 54.0


def test_a_slow_reading_is_done_less_often(core, monkeypatch):
    jid = start(core)["job_id"]
    ticks = iter([100.0, 102.0])
    monkeypatch.setattr(learned.time, "perf_counter", lambda: next(ticks))
    core.learn_tick()
    assert core._learning[jid]["due"] == 100.0 + 2.0 / learned.SAMPLE_SHARE


def last_digits(core, table):
    return [r["key"][-1] for r in core.db.q("SELECT key FROM %s ORDER BY key" % table)]


def test_old_entries_expire_and_the_table_is_limited(core, clock, monkeypatch):
    monkeypatch.setitem(learned.MAX_KEYS, learned.OUTSIDE, 3)
    for i in range(5):
        clock["now"] += 1
        run(core, 5.0, keys=("%032x" % i,))
    assert last_digits(core, "command_sizes") == ["2", "3", "4"]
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


@pytest.mark.parametrize("total, free, gets", [(8.0, 1.5, 1), (8.0, 2.2, 1), (8.0, 3.0, 1.5), (16.0, 2.4, 1), (16.0, 4.0, 1.6)])
def test_a_guess_starts_on_a_small_machine_where_other_programs_hold_the_memory(core, monkeypatch, total, free, gets):
    monkeypatch.setattr(core_pkg.alone, "ALONE_AFTER_S", 0)
    core.mac.update(cores=8, ram_total_gb=total, ram_available_gb=free)
    r = ask(core, job_id=start(core)["job_id"], **dict(GUESS, ram_gb=4))
    assert lease(core, r)[::2] == ("granted", gets)
    second = ask(core, **dict(GUESS, ram_gb=4))         # (one at a time, as before)
    assert second["status"] == "queued"


def test_the_first_run_of_an_unknown_command_starts_on_a_small_machine_too(core):
    core.mac.update(cores=2, ram_total_gb=3.8, ram_available_gb=3.4)        # (an idle computer with 4 GB)
    first = run_sizes.choose(None, None, None)
    r = ask(core, job_id=start(core)["job_id"], cpu_cores=first.cpu, ram_gb=first.ram, guessed=first.guessed)
    assert (r["status"], r["ram_gb"]) == ("granted", 1.9)


def test_a_guess_known_to_need_more_than_there_is_waits_for_it(core, monkeypatch):
    monkeypatch.setattr(core_pkg.alone, "ALONE_AFTER_S", 0)
    run(core, 1.9)
    core.mac.update(cores=8, ram_total_gb=8.0, ram_available_gb=2.0)
    r = ask(core, job_id=start(core)["job_id"], **dict(GUESS, ram_gb=2.5))
    assert r["status"] == "queued" and "needs 2.0 GB, and other programs leave 1.7 GB" in r["reason"]


def test_a_cap_lowered_while_a_guess_waits_does_not_refuse_it(core):
    first = ask(core, cpu_cores=18)
    r = ask(core, **GUESS)
    assert r["status"] == "queued"
    core.update_settings({"max_cpu_cores": 3, "max_ram_gb": 4})
    core.release_lease(first["lease_id"])
    assert lease(core, r) == ("granted", 3, 4)


def test_a_cap_raised_while_a_guess_waits_counts_too(core):
    core.update_settings({"max_cpu_cores": 3, "max_ram_gb": 4})
    first = ask(core, cpu_cores=3, ram_gb=1)
    r = ask(core, **dict(GUESS, ram_gb=22))
    assert (r["status"], r["cpu_cores"], r["ram_gb"]) == ("queued", 3, 4)
    shown = [q for q in core.explain_waits(core.db.q("SELECT * FROM leases")) + core.queue() + core.build_state()["leases"] if q["status"] == "queued"]
    assert [(q["cpu_cores"], q["ram_gb"]) for q in shown] == [(3, 4)] * 3
    core.update_settings({"max_cpu_cores": 0, "max_ram_gb": 0})
    core.release_lease(first["lease_id"])
    assert lease(core, r) == ("granted", GUESS["cpu_cores"], 22)


def busy(core, gb, lease_gb):
    jid = start(core, keys=("e" * 32,))["job_id"]
    core.gb[jid] = gb
    return ask(core, job_id=jid, ram_gb=lease_gb)["lease_id"]


def test_a_guess_waits_for_other_jobs_but_not_for_other_programs(core, clock):
    core.mac["ram_available_gb"] = 20.0         # 64 GB: other programs hold 34, the job 10; headroom 8
    lid = busy(core, 10.0, 10)
    r = ask(core, **GUESS)
    before = core.db.conn.total_changes
    for free in (20.0, 20.1, 19.9):
        core.mac["ram_available_gb"] = free
        core.schedule()
    assert lease(core, r)[::2] == ("queued", 40), "what was asked for must survive a dip in free memory"
    assert core.db.conn.total_changes - before <= 3          # (the reason names the free memory; the size is not written)
    core.gb.clear()
    core.mac["ram_available_gb"] = 30.0
    core.release_lease(lid)
    assert lease(core, r)[::2] == ("granted", 22.0)


def test_a_guess_is_not_cut_by_the_memory_of_a_job_that_has_just_ended(core):
    core.mac["ram_available_gb"] = 24.0         # 64 GB: other programs hold 30, the job 10; headroom 8
    lid = busy(core, 10.0, 10)
    r = ask(core, **dict(GUESS, ram_gb=22))
    assert r["status"] == "queued"
    core.ram_now = lambda: {"ram_available_gb": 34.0}
    core.gb.clear()
    core.release_lease(lid)                     # (the last sample is from when it was there: with that the guess was cut to 16)
    assert lease(core, r)[::2] == ("granted", 22)
    assert ask(core, ram_gb=6)["status"] == "queued"


def test_a_guess_gives_way_after_half_an_hour_behind_a_long_job(core, clock):
    busy(core, 3.0, 3)
    r = ask(core, **dict(GUESS, ram_gb=43))
    assert r["status"] == "queued"
    clock["now"] += learned.GUESS_PATIENCE_S - 1
    core.schedule()
    assert lease(core, r)[0] == "queued"
    clock["now"] += 2
    core.schedule()
    assert lease(core, r) == ("granted", 2, 42.0)


def test_a_night_asleep_does_not_use_up_the_patience_of_a_guess(core, clock):
    busy(core, 3.0, 3)
    r = ask(core, **dict(GUESS, ram_gb=43))
    core.on_sleep()
    clock["now"] += 8 * 3600
    core.on_wake()
    core.schedule()
    assert lease(core, r)[0] == "queued"
    clock["now"] += learned.GUESS_PATIENCE_S + 1
    core.schedule()
    assert lease(core, r)[0] == "granted"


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
        if p[-1] == "claim":        # (a short run has no lease that it could claim: it must not ask, or it would wait)
            return self.core.claim(p[1])
        return [] if (method, path) == ("GET", "/leases") else {}


@pytest.fixture
def loadcap_run(core, monkeypatch, capsys):
    api = Coordinator(core)
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(run_cmd, "_keep_awake_while", lambda pid: None)
    monkeypatch.setattr(signal, "signal", lambda *a: None)

    def go(*argv):
        api.log.clear()
        rc = cli.cmd_run(cli.build_parser().parse_args(["run"] + list(argv)))
        lease = next((b for m, p, b in api.log if (m, p) == ("POST", "/leases")), None)
        return rc, lease and (lease["cpu_cores"], lease["ram_gb"]), capsys.readouterr().err
    go.api, go.keys = api, lambda: next(b for m, p, b in api.log if p == "/jobs")["size_keys"]
    return go


def test_loadcap_run_uses_and_says_what_it_learned(core, loadcap_run):
    assert loadcap_run("--", "true")[:2] == (0, (2.0, 2.0))
    done = next(b for m, p, b in loadcap_run.api.log if p.endswith("/state"))
    assert done["run_s"] >= 0 and done["cpu_s"] >= 0
    keys = loadcap_run.keys()
    run(core, 6.0, cores=3.2, keys=keys)
    rc, lease, err = loadcap_run("--", "true")
    assert lease == (4.0, 7.5)
    assert err == "loadcap run: asks the queue for 4 cores and 7.5 GB (learned from 1 earlier run)\n"
    assert loadcap_run("--ram", "3", "--", "true")[1] == (4.0, 3.0)
    rc, lease, err = loadcap_run("--cpu", "1", "--ram", "3", "--", "true")
    assert lease == (1.0, 3.0) and err == ""
    assert loadcap_run("-q", "--", "true")[1:] == ((4.0, 7.5), "")


def test_a_run_held_to_the_total_is_remembered_apart(core, loadcap_run, monkeypatch, tmp_path):
    """...and says what it does. A build that shares the cores takes them from the pool, which has the same limit."""
    for k in ("CARGO_BUILD_JOBS", run_workers.OFF, run_workers.SET):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(run_workers, "_cores", lambda: 18)
    stand_in(tmp_path / "cargo")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    def go(*options):
        err = loadcap_run(*options, "--", "cargo", "build")[2]
        return "CARGO_BUILD_JOBS" in err, loadcap_run.keys(), err
    free = go()
    core.update_settings({"max_cpu_cores": 3})
    held = go()
    assert not free[0] and held[0] and free[1] != held[1]
    assert "loadcap run: CARGO_BUILD_JOBS=3, to stay within your limit of 3 cores (--no-worker-limits leaves it out)\n" in held[2]
    assert go("--cpu", "3")[1] == held[1] and go("--no-worker-limits")[1] == free[1]


def stand_in(path):
    """A program that ends at once, with an error when it gets an option."""
    if os.name == "nt":
        path = path.with_suffix(".cmd")
    path.write_text("@if not \"%1\"==\"\" if not \"%1\"==\"build\" exit 1\n" if os.name == "nt" else '#!/bin/sh\ncase "$1" in -*) exit 1; esac\n')
    path.chmod(0o755)
    return [str(path)]


@pytest.mark.parametrize("command, label, size, named", [
    ("npm run build", "npm run build", (4.0, 6.0), True),           # (its package.json says `next build`)
    ("npm run lint", "npm run lint", (2.0, 2.0), False), ("sh -c true", "sh -c true", (2.0, 2.0), False),
    ("env PYTHONPATH=src pytest --tb short", "pytest", (4.0, 4.0), True), ("./check.sh --all", "check.sh", (3.0, 1.0), True),
    ("cargo test --test secret", "cargo test", (9.0, 4.0), True)])
def test_loadcap_run_finds_the_label_and_the_size_that_the_agents_hook_goes_by(core, loadcap_run, monkeypatch, tmp_path, command, label, size, named):
    """The hook writes `loadcap run -- npm run build` and nothing more."""
    monkeypatch.setattr(os, "cpu_count", lambda: 18)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "tsc && next build", "lint": "eslint ."}}))
    (tmp_path / ".loadcap.json").write_text(json.dumps({"commands": {"./check.sh": {"cpu": 3, "ram": 1}}}))
    (tmp_path / "check.sh").write_text("")
    monkeypatch.setattr(run_cmd, "_popen", lambda *a, **kw: pytest.fail("started"), raising=False)
    monkeypatch.setattr(run_cmd.system, "in_no_folder", lambda name: False)         # (cargo need not be installed here)
    monkeypatch.setattr(run_cmd.Run, "start", lambda self, lease: (_ for _ in ()).throw(run_cmd.NotRun(0, end_reason="done")))
    assert loadcap_run("--", *command.split())[1] == size
    job = next(b for m, p, b in loadcap_run.api.log if p == "/jobs")
    assert (job["label"], job["named"]) == (label, named)
    # what the hook of 0.4.0 in a plugin still writes means the same, and a label of one's own counts
    assert loadcap_run("--approx-cpu", "5", "--approx-ram", "3", "--label", "x", "--", *command.split())[1] == (size if "check" in command else (5.0, 3.0))
    assert next(b for m, p, b in loadcap_run.api.log if p == "/jobs")["label"] == "x"


def test_a_command_whose_last_runs_took_seconds_does_not_queue(core, loadcap_run, tmp_path):
    """A type check of 5 seconds must not stand behind a build of ten minutes, whoever puts `loadcap run --` in front of it."""
    tsc, cargo = (stand_in(tmp_path / n) for n in ("tsc", "cargo"))
    assert loadcap_run("--", *tsc)[1] == (2.0, 3.0)                 # not known yet: it waits its turn
    rc, lease, err = loadcap_run("--", *tsc)
    assert (rc, lease, err) == (0, None, "")                        # no lease, and nothing to say
    assert core.db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='finished' AND end_reason='done'")["n"] == 2
    # not when somebody says what it needs, and never a build: one with nothing to do is short, and the next one isn't
    assert loadcap_run("--cpu", "2", "--", *tsc)[1] and loadcap_run("--ram", "2", "--", *tsc)[1] and loadcap_run("--gpu", "--", *tsc)[1]
    assert loadcap_run("--", *cargo, "build")[1] and loadcap_run("--", *cargo, "build")[1]
    loadcap_run("--", *tsc, "--pretty")
    assert loadcap_run("--", *tsc, "--pretty")[1]                   # it failed after a moment: that shows nothing


def test_a_person_is_told_that_a_short_run_does_not_queue(core, loadcap_run, monkeypatch, tmp_path):
    """Two quick tests at once with `loadcap limits --jobs 1`: they ran together, and nothing said why."""
    from loadcap import init_asks
    from loadcap.core import learned
    tsc = stand_in(tmp_path / "tsc")
    loadcap_run("--", *tsc)
    monkeypatch.setattr(init_asks, "person_reads", lambda: True)
    assert loadcap_run("--", *tsc)[2] == "loadcap run: not queued, its last runs took under %d s\n" % learned.SHORT_RUN_S
    assert loadcap_run("-q", "--", *tsc)[2] == ""


def in_a_terminal(monkeypatch, folder, yes=True):
    for name in ("CI", *MARKERS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(folder)
    monkeypatch.setattr(project_file.system, "typed_in", lambda: yes)


@pytest.mark.parametrize("terminal, words, watches", [(True, [], True), (False, [], False), (True, ["run"], False)])
def test_vitest_that_watches_says_so_and_teaches_no_cores(loadcap_run, monkeypatch, tmp_path, terminal, words, watches):
    """An hour of waiting for changes made the same command ask for 2 cores where an agent runs it, on every core."""
    in_a_terminal(monkeypatch, tmp_path, terminal)
    err = loadcap_run("--", *stand_in(tmp_path / "vitest"), *words)[2]
    assert ("until you quit it" in err) == watches
    done = next(b for m, p, b in loadcap_run.api.log if p.endswith("/state"))
    assert ("run_s" not in done and "cpu_s" not in done) == watches
    assert not sys.modules["heavy_programs"].TERMINAL


def test_an_old_vitest_watches_without_a_terminal_and_says_so(loadcap_run, monkeypatch, tmp_path):
    in_a_terminal(monkeypatch, tmp_path, False)
    monkeypatch.setenv("CLAUDECODE", "1")
    (tmp_path / "node_modules" / "vitest").mkdir(parents=True)
    (tmp_path / "node_modules" / "vitest" / "package.json").write_text('{"version": "2.1.9"}')
    vitest = stand_in(tmp_path / "vitest")
    assert "add --run" in loadcap_run("--", *vitest)[2] and "add --run" not in loadcap_run("--", *vitest, "run")[2]
    assert sys.modules["heavy_programs"].OLD_VITEST
    (tmp_path / "vitest.config.ts").write_text("export default { test: { watch: false } }\n")
    assert "add --run" not in loadcap_run("--", *vitest)[2]


def test_what_does_not_watch_in_a_terminal_is_not_called_vitest(loadcap_run, monkeypatch, tmp_path):
    in_a_terminal(monkeypatch, tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".loadcap.json").write_text(json.dumps({"commands": {"./check.sh": {"cpu": 3, "ram": 1}}}))
    (tmp_path / "check.sh").write_text("")
    vitest = stand_in(tmp_path / "vitest")
    assert not project_file.watches(["./check.sh"], str(tmp_path))      # the project lists it, and nothing else is known of it
    assert project_file.watches(vitest, str(tmp_path))
    monkeypatch.setenv("CLAUDECODE", "1")
    assert not project_file.watches(vitest, str(tmp_path))
    monkeypatch.delenv("CLAUDECODE")
    with monkeypatch.context() as m:        # (Windows starts vitest.cmd)
        m.setattr(project_file.system, "WINDOWS", True)
        m.setattr(project_file.system, "program_name", lambda name: os.path.splitext(name)[0])
        assert project_file.watches(["Vitest.CMD"], str(tmp_path)) and not project_file.watches(["vitest.cmd", "run"], str(tmp_path))
    config = tmp_path / "vitest.config.ts"
    config.write_text("export default { test: {\n  // watch: false,\n} }\n")
    assert project_file.watches(vitest, str(tmp_path))
    config.write_text("export default { test: { watch: false } }\n")
    assert not project_file.watches(vitest, str(tmp_path))


def test_a_command_that_ends_at_once_has_run_too():
    """`true` takes 2 ms on Linux, which was rounded to 0 and then meant: not known."""
    assert run_sizes.Usage().fields()["run_s"] > 0


@pytest.mark.parametrize("entry", [{"slot": "db"}, {"disk": 0.01}, {"max_cpu": 2}, {"max_ram": 2}])
def test_a_short_run_keeps_the_slot_the_disk_check_and_the_limits_of_the_project(core, loadcap_run, monkeypatch, tmp_path, entry):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.project_file.commands, "agreed", lambda file: True)
    (tmp_path / ".git").mkdir()
    hooks = ["--"] + stand_in(tmp_path / "tsc")
    loadcap_run(*hooks)
    assert loadcap_run(*hooks)[1] is None
    (tmp_path / ".loadcap.json").write_text(json.dumps({"commands": {"tsc": entry}}))
    rc, lease, err = loadcap_run(*hooks)
    assert rc == 0 and lease, err


@pytest.mark.parametrize("flag", [("--slot", "db"), ("--disk", "0.01"), ("--max-cpu", "2"), ("--max-ram", "2")])
def test_a_short_run_waits_for_what_its_flags_ask_for(loadcap_run, tmp_path, flag):
    command = ["--"] + stand_in(tmp_path / "tsc")
    loadcap_run(*command)
    assert loadcap_run(*command)[1] is None
    rc, lease, err = loadcap_run(*flag + tuple(command))
    assert rc == 0 and lease, err


def test_one_long_run_puts_it_back_in_the_queue(core):
    def took(*seconds, reason="done", mark=None):
        for s in seconds:
            r = core.create_job({"session_id": core.sid, "backend": "mac", "label": "x", "size_keys": ["a" * 32], "size_name": "jest",
                                 "unless_short": True})
            jid = r["job_id"]
            if mark:
                core.groups[jid] = {"pgid": 999999, "started": 0, "child": None, "adopted": True}
                getattr(core, mark)[jid] = {}
                core.learn_tick()
                getattr(core, mark).pop(jid)
                core.groups.pop(jid)
            ended(core, jid, reason, s, s)
        return core.short_run(["a" * 32])
    assert not core.short_run(["a" * 32]) and took(4)
    assert not took(10) and not took(4, 4) and took(4)
    assert not took(60, reason="failed") and took(1, 1, 1)
    assert took(60, mark="_throttled")                              # (slowed by loadcap itself: no normal run)
    assert run(core, 6.0, keys=("a" * 32,)) is None and core.short_run(["a" * 32])      # what else is learned keeps it
    assert not core.short_run(["b" * 32]) and not core.short_run("x") and not core.short_run(["b" * 32, "a" * 32])
    core.update_settings({"learn_sizes": False})
    assert not core.short_run(["a" * 32])


def test_who_waits_hears_how_long_the_running_command_took_before(core, clock):
    def held_by_the_build():
        asks = core.request_lease(dict(ASK, session_id=core.sid, cpu_cores=9))
        rows = core.explain_waits(core.db.q("SELECT * FROM leases WHERE status IN ('granted','queued')"))
        core.release_lease(asks["lease_id"])
        return next(l for l in rows if l["id"] == asks["lease_id"])["held_by"][0]["took_s"]

    def build():
        r = start(core)
        assert core.request_lease(dict(ASK, session_id=core.sid, job_id=r["job_id"], cpu_cores=12))["status"] == "granted"
        took = held_by_the_build()
        core.groups.pop(r["job_id"])
        return r["job_id"], took
    jid, took = build()
    assert took is None                                 # the first run: nobody knows
    ended(core, jid, "done", 240.0, 500.0)
    jid, took = build()
    assert took == 240.0 and not core.short_run(["a" * 32])
    for how, seconds in (("cancelled", 900.0), ("failed", 700.0), ("done", 5.0), ("done", 200.0), ("done", 180.0)):
        ended(core, jid, how, seconds, seconds)         # (only a whole run that took more than seconds counts...
        jid, took = build()
        assert took == 240.0
    ended(core, jid, "done", 190.0, 190.0)
    assert build()[1] == 200.0                          # ...and the last three of these)
    core.forget_sizes()
    assert held_by_the_build() is None


def test_loadcap_run_takes_the_hooks_numbers_as_estimates(core, loadcap_run):
    core.mac.update(cores=4)
    rc, lease, err = loadcap_run("--approx-cpu", "9", "--approx-ram", "3", "--", "true")
    assert rc == 0 and lease == (9.0, 3.0) and "asks the queue for 4 cores and 3 GB (estimated from the command; cut to" in err
    keys = loadcap_run.keys()
    run(core, 6.0, cores=3.2, keys=keys)
    assert loadcap_run("--approx-cpu", "9", "--approx-ram", "3", "--", "true")[1] == (4.0, 7.5)


def test_too_many_cores_are_refused_with_the_number_there_is(core):
    r = core.check_lease({"cpu_cores": 32, "ram_gb": 1})
    assert r["status"] == "refused" and r["reason"].startswith("asks for more cores (32)") and "(18)" in r["reason"], r


@pytest.mark.parametrize("total, headroom, cap, asked, fits", [
    (64.0, 8, 0, 60, 56), (64.0, 8, 20, 60, 20),        # (your own cap is lower)
    (15.99, 2.4, 0, 14, 13.5)])                         # (rounded down, so that what is named is never refused)
def test_refusal_names_the_largest_size_that_fits(core, total, headroom, cap, asked, fits):
    core.mac.update(ram_total_gb=total, ram_available_gb=total - 0.9)
    core.update_settings({"ram_headroom_gb": headroom, "max_ram_gb": cap})
    r = core.check_lease({"cpu_cores": 1, "ram_gb": asked})
    assert r["status"] == "refused" and "ask for at most %g GB" % fits in r["reason"], r
    assert core.check_lease({"cpu_cores": 1, "ram_gb": fits})["status"] != "refused"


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
    assert err.startswith("loadcap run: asks the queue for 2 cores and 2.5 GB (usual for cargo build; cut to what your limits and this machine allow)\n")
    assert loadcap_run("--", tool("make"), "-j19")[0] == 0
    for size in (("--cpu", "3"), ("--ram", "3.5")):         # a size that was given stays as it is
        rc, _asked, err = loadcap_run(*size + ("--", tool("cargo"), "build"))
        assert rc == 1 and "lease refused" in err


@pytest.mark.parametrize("used, cap, free, says", [
    (18.4, 8, 50.0, "this command used up to 18.4 GB before and this one gets 8 GB now, because your limit for all jobs together is 8 GB"),
    (18.4, 0, 16.0, "this command used up to 18.4 GB before and this one gets 8 GB now, because no more was free; with `--ram 19` it waits for that much"),
    (18.4, 12, 16.0, "this command used up to 18.4 GB before and this one gets 8 GB now, because no more was free"),
    (100.0, 0, 64.0, "this command used up to 100 GB before and this one gets 56 GB now, because this machine has no more for jobs"),
    (18.4, 15, 50.0, None),         # (less than a quarter)
    (2.4, 1.6, 50.0, None),         # (less than 1 GB)
    (18.4, 0, 50.0, None)])
def test_a_size_cut_far_below_what_the_command_used_is_said(core, loadcap_run, used, cap, free, says):
    loadcap_run("--", "true")
    keys = loadcap_run.keys()
    run(core, used, keys=keys)
    core.update_settings({"max_ram_gb": cap})
    core.mac["ram_available_gb"] = free
    rc, _asked, err = loadcap_run("--", "true")
    assert rc == 0 and ([x for x in err.splitlines() if "before" in x] == ["loadcap run: " + says] if says else "before" not in err)
    assert loadcap_run("-q", "--", "true")[2] == ""
    assert "before" not in loadcap_run("--ram", "1", "--", "true")[2]


def test_the_usual_size_is_cut_to_the_caps(core, loadcap_run, tool, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    core.update_settings({"max_cpu_cores": 4, "max_ram_gb": 5})
    rc, _asked, err = loadcap_run("--", tool("cargo"), "build")
    assert rc == 0 and "asks the queue for 4 cores and 5 GB (usual for cargo build; cut to" in err
    rc, _asked, err = loadcap_run("--", tool("make"), "-j19")
    assert rc == 0 and "asks the queue for 4 cores and 5 GB (19 workers in the command; usual for make; cut to" in err
    for size in (("--cpu", "6"), ("--ram", "8")):
        rc, _asked, err = loadcap_run(*size + ("--", tool("cargo"), "build"))
        assert rc == 1 and "your cap of" in err
        assert "the command was NOT started" in err


def test_a_command_that_nobody_knows_starts_under_a_limit_of_one_core(core, loadcap_run, tool):
    core.update_settings({"max_cpu_cores": 1, "max_ram_gb": 1})
    rc, _asked, err = loadcap_run("--", tool("something"))
    assert rc == 0 and "asks the queue for 1 core and 1 GB (the default; no earlier run of 10 s or more known; cut to" in err


def test_nothing_is_said_to_be_leased_without_a_coordinator(monkeypatch, capfd, tool):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(run_cmd.sandbox_queue, "connect", lambda: None)
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "--", tool("cargo"), "build"])) == 0
    err = capfd.readouterr().err
    assert "coordinator unavailable" in err and "asks the queue" not in err


# --------------------------------------------------------------------------------- runs in an agent's sandbox
def boxed_run(c, gb, keys=("a" * 32,)):
    jid = start(c, keys=())["job_id"]
    said = c.learn_start(jid, {"size_keys": list(keys), "size_name": "npm"}, boxed=True)
    measure(c, jid, gb)
    ended(c, jid)
    return said


def test_a_sandboxed_run_never_changes_the_size_of_one_outside(core):
    assert boxed_run(core, 40.0) is None
    assert core.learned_for(["a" * 32]) is None and run(core, 5.0) is None
    assert boxed_run(core, 40.0)["ram_gb"] == core.learned_for(["a" * 32])["ram_gb"] == 6.0      # (the one outside counts)
    assert run(core, 5.0)["runs"] == 1


def test_sandboxed_runs_push_out_only_each_other(core, clock, monkeypatch):
    monkeypatch.setitem(learned.MAX_KEYS, learned.BOXED, 3)
    run(core, 5.0)
    for i in range(6):
        clock["now"] += 1
        boxed_run(core, 5.0, keys=("%032x" % i,))
    known = core.learned_sizes()["sizes"]
    assert [s["sandbox"] for s in known] == [True] * 3 + [False]
    clock["now"] += 61 * 86400
    core.housekeeping(force=True)
    assert not core.db.q("SELECT * FROM sandbox_sizes")
    run(core, 5.0)
    boxed_run(core, 5.0)
    assert core.forget_sizes()["forgotten"] == 2 and not core.learned_sizes()["sizes"]


def test_everything_learned_outside_comes_before_what_a_sandbox_taught(core):
    a, b, tests = "a" * 32, "b" * 32, "f" * 32
    run(core, 10.0, keys=(b, tests))            # `pytest test_b.py` outside
    boxed_run(core, 1.75, keys=(a, tests))      # `pytest test_a.py` in a sandbox
    outside = core.learned_for([a, tests])
    assert (outside["ram_gb"], outside["similar"]) == (12.0, True)
    assert core.learned_for([a, tests], boxed=True) == outside
    core.db.x("DELETE FROM command_sizes")      # nothing from outside: its own come, the exact one first
    assert core.learned_for([a, tests], boxed=True) == dict(outside, ram_gb=2.5, similar=False)
    assert core.learned_for(["c" * 32, tests], boxed=True)["similar"] and core.learned_for([a, tests]) is None


def test_sandboxed_jobs_push_no_measurement_of_others_out(core):
    keys = {"size_keys": ["a" * 32]}
    most, boxed = learned.MAX_PENDING[learned.OUTSIDE], learned.MAX_PENDING[learned.BOXED]
    for i in range(most):
        core.learn_start("out%d" % i, keys)
    for i in range(boxed + 5):
        core.learn_start("in%d" % i, keys, boxed=True)
    assert [j for j in core._learning if j.startswith("out")] == ["out%d" % i for i in range(most)]
    assert [j for j in core._learning if j.startswith("in")] == ["in%d" % i for i in range(5, boxed + 5)]
    core.learn_start("out%d" % (most - 1), keys)        # (asked again, after a lost answer: nothing makes room for it)
    core.learn_start("late", keys)
    assert "out0" not in core._learning and "out1" in core._learning and len(core._learning) == most + boxed


def test_an_older_loadcap_loses_nothing_to_sandboxed_runs(core, clock, monkeypatch):
    """0.5.0 and older know one table, and keep its newest 1000 rows whoever taught them."""
    monkeypatch.setitem(learned.MAX_KEYS, learned.OUTSIDE, 3)
    for i in range(3):
        run(core, 5.0, keys=("%032x" % i,))
        clock["now"] += 1
        boxed_run(core, 5.0, keys=("%032x" % (i + 8),))
    core.db.x("DELETE FROM command_sizes WHERE key NOT IN (SELECT key FROM command_sizes ORDER BY updated_at DESC LIMIT ?)", (3,))
    assert last_digits(core, "command_sizes") == ["0", "1", "2"]
    assert last_digits(core, "sandbox_sizes") == ["8", "9", "a"]


# ----------------------------------------------------------------------------------- what the hook asks before it queues
def test_what_a_command_would_wait_for(core, clock):
    core.mac.update(cores=8)
    shop = os.path.abspath("/w/shop")
    ahead = lambda cpu, ram, **kw: core.wait_ahead(dict({"cpu_cores": str(cpu), "ram_gb": str(ram)}, **kw))  # noqa: E731
    assert ahead(4, 4) == {"waits": False}
    j = core.create_job({"session_id": core.sid, "backend": "mac", "label": "next build", "cwd": shop})["job_id"]
    ask(core, job_id=j, cpu_cores=6, ram_gb=4)
    clock["now"] += 90
    assert ahead(2, 2) == {"waits": False}
    r = ahead(4, 4)
    assert r["waits"] and r["ahead"] == 0 and r["holder"] == {"label": "next build", "for_s": 90, "cwd": shop} and "CPU cores" in r["reason"]
    ask(core, cpu_cores=4, ram_gb=4)
    first, rows = dict(core._guess_first), core.db.q("SELECT * FROM leases")
    r = ahead(1, 1, guessed=True)           # it would fit, but one is in front of it
    assert (r["waits"], r["ahead"], r["holder"]["label"]) == (True, 1, "next build")
    assert core._guess_first == first and core.db.q("SELECT * FROM leases") == rows      # a question changes nothing


def test_what_a_command_would_wait_for_when_nothing_of_ours_runs(core):
    core.mac.update(ram_available_gb=3.0)
    r = core.wait_ahead({"cpu_cores": "2", "ram_gb": "4"})
    assert r["waits"] and "other programs leave" in r["reason"] and r["holder"] is None


def test_a_guess_that_will_be_cut_does_not_count_as_waiting(core):
    core.mac.update(ram_available_gb=core.settings()["ram_headroom_gb"] + 3.0)
    assert core.wait_ahead({"cpu_cores": "4", "ram_gb": "8", "guessed": True}) == {"waits": False}


def test_sizes_name_the_last_job_that_taught_them(core, monkeypatch, capsys):
    run(core, 3.0, keys=("a" * 32, "b" * 32))
    core.db.x("UPDATE jobs SET label='cargo test --all', cwd='/home/me/secret/shop'")
    core.db.insert("command_sizes", {"key": "c" * 32, "name": "go", "data": json.dumps({"full": [[3.0, 2.0]], "low": None}),      # (an old row)
                                     "updated_at": 1.0}, replace=True)
    monkeypatch.setattr(cli, "api", lambda method, path, *a, **kw: core.learned_sizes())

    def said(*words):
        with pytest.raises(SystemExit) as e:
            cli.main(["sizes"] + list(words))
        assert not e.value.code
        return capsys.readouterr().out
    lines = said().splitlines()
    assert ["with any filter" in l for l in lines if "shop" in l and "cargo test --all" in l] == [False]
    assert " -  " in next(l for l in lines if l.startswith("go "))
    out = said("--json")
    rows = json.loads(out)["sizes"]
    assert [(r["folder"], r["label"]) for r in rows] == [("shop", "cargo test --all")] * 2 + [(None, None)] and "secret" not in out
    # the table itself holds neither the command nor the folder, and what the history no longer has isn't shown
    assert not any("cargo" in str(r) or "shop" in str(r) for r in core.db.q("SELECT * FROM command_sizes"))
    core.db.x("DELETE FROM jobs")
    assert "cargo" not in said()


def test_limits_that_miss_a_daemon_are_said():
    line = run_sizes.not_held(["./gradlew", "build"], ["--max-cpu", "--max-ram"])
    assert line == "loadcap run: gradlew works in a daemon: when that was started before this job, it is out of reach of --max-cpu and --max-ram"
    assert run_sizes.not_held(["docker", "build", "."], ["--max-ram"]).endswith("out of reach of --max-ram")
    assert run_sizes.not_held(["docker", "build", "."], []) is run_sizes.not_held(["cargo", "build"], ["--max-ram"]) is None


def test_one_test_command_is_listed_once(monkeypatch, capsys):
    """It is remembered as it is, and for the same tests with another filter."""
    npm = {"name": "npm", "cpu_cores": 6.0, "ram_gb": 2.0, "runs": 3, "sandbox": False}
    rows = [dict(npm, updated_at=1000.2), dict(npm, updated_at=1000.1), dict(npm, updated_at=900.0), dict(npm, name="go", updated_at=800.0)]
    monkeypatch.setattr(cli, "api", lambda *a: {"on": True, "sizes": rows})
    cli.cmd_sizes(cli.build_parser().parse_args(["sizes"]))
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["npm", "npm", "go"]


def test_one_core_is_one_core(monkeypatch, capsys):
    row = {"name": "npm", "ram_gb": 2.0, "runs": 3, "sandbox": False, "updated_at": 1000.0, "folder": None, "label": None}
    monkeypatch.setattr(cli, "api", lambda *a: {"on": True, "sizes": [dict(row, cpu_cores=1.0), dict(row, cpu_cores=12.0)]})
    cli.cmd_sizes(cli.build_parser().parse_args(["sizes"]))
    one, twelve = capsys.readouterr().out.splitlines()
    assert "  1 core  " in one and " 12 cores " in twelve and one.index("GB") == twelve.index("GB")
