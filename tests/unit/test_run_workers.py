"""`loadcap run --cpu N` tells the command's tools to start about N workers (run_workers.py)."""
import json
import os
import signal
import sys

import pytest

from loadcap import cli, run_sizes, run_workers
from loadcap.run_workers import SET, Workers

ALWAYS = {"CARGO_BUILD_JOBS", "GOMAXPROCS", "PYTEST_XDIST_AUTO_NUM_WORKERS"}
CMAKE = "CMAKE_BUILD_PARALLEL_LEVEL"


@pytest.fixture(autouse=True)
def machine(monkeypatch, home):
    """16 cores, an empty home folder, and nothing set by a `loadcap run` around the tests."""
    monkeypatch.setattr(run_workers, "_cores", lambda: 16)
    for k in list(run_workers.TOOLS) + [SET, run_workers.OFF, "PYTHON_CPU_COUNT", "CARGO_HOME"]:
        monkeypatch.delenv(k, raising=False)


def given(cpu, cmd="make", cwd="/", env=None, **kw):
    return Workers(cpu, cmd.split(), str(cwd), environ=env or {}, **kw).set


def test_the_tools_get_the_leased_cores():
    assert given(4) == {k: "4" for k in ALWAYS}
    assert given(2.9)["CARGO_BUILD_JOBS"] == "2" and given(0.5)["CARGO_BUILD_JOBS"] == "1"


@pytest.mark.parametrize("cpu", [None, 0, 16, 40])
def test_nothing_is_limited_without_a_reservation_the_user_named_or_with_all_cores(cpu):
    assert given(cpu) == {}


def test_what_the_user_set_stays():
    env = {"CARGO_BUILD_JOBS": "9", "GOMAXPROCS": "", "PYTHON_CPU_COUNT": "3"}
    w = Workers(4, ["make"], "/", environ=env)
    assert w.set == {} and w.apply(dict(env)) == env


@pytest.mark.parametrize("where", ["project/.cargo/config.toml", ".cargo/config", "home/.cargo/config.toml"])
def test_jobs_in_a_cargo_config_file_stays(tmp_path, home, where):
    (tmp_path / "project").mkdir()
    f = tmp_path / where
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[build]\n# jobs = 3\ntarget-dir = 'x'\n")
    assert "CARGO_BUILD_JOBS" in given(4, cwd=tmp_path / "project")
    f.write_text("[build]\njobs = 3\n")
    assert set(given(4, cwd=tmp_path / "project")) == ALWAYS - {"CARGO_BUILD_JOBS"}


def test_a_go_benchmark_keeps_its_cores():
    assert "GOMAXPROCS" not in given(4, "go test -bench=. ./...") and "GOMAXPROCS" not in given(4, "go test -bench . ./...")
    assert "GOMAXPROCS" in given(4, "go test ./...")


@pytest.mark.parametrize("generator, limited", [("Ninja", True), ("Ninja Multi-Config", True), ("Xcode", True), ("Unix Makefiles", False)])
def test_cmake_is_limited_only_where_it_is_parallel_by_default(tmp_path, generator, limited):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "CMakeCache.txt").write_text("X:BOOL=ON\nCMAKE_GENERATOR:INTERNAL=%s\n" % generator)
    assert (CMAKE in given(4, "cmake --build out", tmp_path)) is limited
    assert CMAKE not in given(4, "cmake --build elsewhere", tmp_path) and CMAKE not in given(4, "cmake -S . -B out", tmp_path)


def test_it_can_be_switched_off():
    assert given(4, off=True) == {}
    assert given(4, env={"LOADCAP_WORKER_LIMITS": "0"}) == {} and given(4, env={"LOADCAP_WORKER_LIMITS": "1"})


def test_values_left_over_from_another_job_are_not_the_users():
    """A tmux server that was started inside a job keeps the variables of that job."""
    old = Workers(2, ["make"], "/", environ={}).apply({"HOME": "/h"})
    assert Workers(4, ["make"], "/", environ=old).apply(dict(old))["CARGO_BUILD_JOBS"] == "4"
    assert Workers(None, ["make"], "/", environ=old).apply(dict(old)) == {"HOME": "/h"}
    old["CARGO_BUILD_JOBS"] = "7"           # (changed there by the user)
    assert Workers(4, ["make"], "/", environ=old).apply(dict(old))["CARGO_BUILD_JOBS"] == "7"


@pytest.mark.parametrize("cmd, word", [
    ("cargo build --release", "CARGO_BUILD_JOBS=4"), ("env RUSTFLAGS=-g cargo test", "CARGO_BUILD_JOBS=4"),
    ("go test ./...", "GOMAXPROCS=4"), ("python -m pytest -n auto", "PYTEST_XDIST_AUTO_NUM_WORKERS=4"),
    ("cargo build -j 8", None), ("pytest", None), ("pytest -n 8", None), ("npm run build", None), ("make -j4", None)])
def test_a_command_that_reads_a_limit_is_remembered_with_it(cmd, word):
    w = Workers(4, cmd.split(), "/", environ={})
    assert w.size_word() == word and (w.line() is None) == (word is None)


def test_a_limited_run_teaches_nothing_about_an_unlimited_one(tmp_path):
    def keys(cpu, *cmd):
        return run_sizes.job_fields(list(cmd), str(tmp_path), Workers(cpu, cmd, str(tmp_path), environ={}).size_word())["size_keys"]
    assert not set(keys(4, "cargo", "test")) & set(keys(None, "cargo", "test"))
    assert not set(keys(4, "cargo", "test")) & set(keys(6, "cargo", "test"))
    assert keys(4, "cargo", "test", "a")[1] == keys(4, "cargo", "test", "b")[1]
    assert keys(4, "npm", "run", "build") == keys(None, "npm", "run", "build")


# ------------------------------------------------------------------------------------- through cmd_run
SHOW = [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]


@pytest.fixture
def run(monkeypatch, capfd):
    """run(option...) -> the environment the command got. The coordinator is a table of answers."""
    replies = {"/sessions": {"session_id": "s_1"}, "/jobs": {"job_id": "j_1"}, "/leases": {"lease_id": "l_1", "status": "granted"}}
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, **kw: replies.get(path, {}))
    monkeypatch.setattr(cli, "ensure_up", lambda: True)
    monkeypatch.setattr(cli, "_keep_awake_while", lambda pid: None)
    monkeypatch.setattr(cli, "_box", None)
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}

    def f(*options):
        assert cli.cmd_run(cli.build_parser().parse_args(["run"] + list(options) + ["--"] + SHOW)) == 0
        return json.loads(capfd.readouterr().out)
    yield f
    for s, h in handlers.items():
        signal.signal(s, h)


def test_the_command_gets_the_variables(run):
    env = run("--cpu", "4", "--ram", "1")
    assert {k: env.get(k) for k in ALWAYS} == {k: "4" for k in ALWAYS} and env["LOADCAP_JOB_ID"] == "j_1"


@pytest.mark.parametrize("options", [(), ("--approx-cpu", "4"), ("--cpu", "4", "--no-worker-limits")])
def test_a_guessed_size_and_the_switch_leave_it_alone(run, options):
    assert not (ALWAYS | {SET}) & set(run(*options))


def test_without_a_lease_the_environment_is_untouched(run, monkeypatch):
    monkeypatch.setattr(cli, "ensure_up", lambda: False)
    monkeypatch.setattr(cli.sandbox_queue, "connect", lambda: None)
    monkeypatch.setenv("GOMAXPROCS", "3")
    monkeypatch.setenv(SET, "GOMAXPROCS=3")
    # (macOS adds a variable of its own to every process)
    assert {k: v for k, v in run("--cpu", "4").items() if not k.startswith("__CF")} == \
        {k: v for k, v in os.environ.items() if not k.startswith("__CF")}


def test_a_nested_run_keeps_the_limits_around_it(run, monkeypatch):
    monkeypatch.setattr(cli.run_nested, "outer_lease", lambda ask: {"cpu_cores": 2, "ram_gb": 1})
    monkeypatch.setenv("CARGO_BUILD_JOBS", "2")
    monkeypatch.setenv(SET, "CARGO_BUILD_JOBS=2")
    env = run("--cpu", "8")
    assert env["CARGO_BUILD_JOBS"] == "2" and "GOMAXPROCS" not in env
