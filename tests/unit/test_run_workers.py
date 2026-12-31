"""`loadcap run --cpu N` tells the command's tools to start about N workers (run_workers.py)."""
import json
import os
import signal
import sys

import psutil
import pytest

from loadcap import cli, run_cmd, run_sizes, run_workers, system
from loadcap.run_workers import SET, Workers

ALWAYS = {"CARGO_BUILD_JOBS", "GOMAXPROCS", "PYTEST_XDIST_AUTO_NUM_WORKERS", "DENO_JOBS", "DJANGO_TEST_PROCESSES",
          "PARALLEL_PROCESSOR_COUNT", "MESON_TESTTHREADS"}
CMAKE = "CMAKE_BUILD_PARALLEL_LEVEL"


@pytest.fixture(autouse=True)
def machine(monkeypatch, home):
    """16 cores, an empty home folder, and nothing set by a `loadcap run` around the tests."""
    monkeypatch.setattr(run_workers, "_cores", lambda: 16)
    for k in list(run_workers.TOOLS) + [SET, run_workers.OFF, "PYTHON_CPU_COUNT", "MESON_NUM_PROCESSES", "PARALLEL_TEST_PROCESSORS", "CARGO_HOME"]:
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
    env = dict({k: "9" for k in ALWAYS - {"PYTEST_XDIST_AUTO_NUM_WORKERS", "MESON_TESTTHREADS"}}, GOMAXPROCS="", PYTHON_CPU_COUNT="3",
               MESON_NUM_PROCESSES="3")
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


def test_only_builds_of_dotnet_get_its_number_of_cores():
    assert given(4, "dotnet build a.sln")["DOTNET_PROCESSOR_COUNT"] == given(4, "env A=1 dotnet test")["DOTNET_PROCESSOR_COUNT"] == "4"
    assert not any("DOTNET_PROCESSOR_COUNT" in given(4, c) for c in ("dotnet run", "dotnet bin/app.dll", "make", "dotnet"))


def test_gradle_gets_a_property_unless_a_file_or_the_command_has_it(tmp_path, home):
    assert given(4, "./gradlew build", tmp_path)["GRADLE_OPTS"] == "-Dorg.gradle.workers.max=4"
    assert "GRADLE_OPTS" not in given(4, "make", tmp_path) and "GRADLE_OPTS" not in given(4, "gradle -Dorg.gradle.workers.max=9 build", tmp_path)
    assert "GRADLE_OPTS" not in given(4, "gradle build", tmp_path, env={"GRADLE_OPTS": "-Xmx2g"})
    (tmp_path / "gradle.properties").write_text("org.gradle.parallel=true\norg.gradle.workers.max=3\n")
    assert "GRADLE_OPTS" not in given(4, "gradle build", tmp_path)
    old = Workers(2, ["gradle", "build"], "/", environ={}).apply({})
    assert Workers(None, ["make"], "/", environ=old).apply(dict(old)) == {}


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


def test_parallel_tests_own_variable_wins():
    env = {"PARALLEL_TEST_PROCESSORS": "3"}
    assert Workers(4, ["parallel_rspec"], "/", environ=env).line() is None
    assert Workers(4, ["rake", "parallel:spec"], "/", environ=env).line() is None
    assert "PARALLEL_PROCESSOR_COUNT=4" in Workers(4, ["rubocop"], "/", environ=env).line()        # (it reads only this one)


def test_values_left_over_from_another_job_are_not_the_users():
    """A tmux server that was started inside a job keeps the variables of that job."""
    old = Workers(2, ["make"], "/", environ={}).apply({"HOME": "/h"})
    assert Workers(4, ["make"], "/", environ=old).apply(dict(old))["CARGO_BUILD_JOBS"] == "4"
    assert Workers(None, ["make"], "/", environ=old).apply(dict(old)) == {"HOME": "/h"}
    old["CARGO_BUILD_JOBS"] = "7"           # (changed there by the user)
    assert Workers(4, ["make"], "/", environ=old).apply(dict(old))["CARGO_BUILD_JOBS"] == "7"


@pytest.mark.parametrize("cmd, word", [
    ("cargo build --release", "CARGO_BUILD_JOBS=4"), ("env RUSTFLAGS=-g cargo test", "CARGO_BUILD_JOBS=4"),
    ("cargo test -- --test-threads=1", "CARGO_BUILD_JOBS=4"), ("cargo test -j 2 -- --test-threads 1", None),       # (tests at once, not the build)
    ("cargo nextest run -j 1", "CARGO_BUILD_JOBS=4"), ("cargo nextest run -j 1 --build-jobs 2", None),
    ("cargo nextest run --test-threads 1 --build-jobs=2", None), ("cargo +nightly nextest run -j 1", "CARGO_BUILD_JOBS=4"),
    ("cargo build -j 2 -p nextest", None),
    ("go test ./...", "GOMAXPROCS=4"), ("bun test --parallel", "GOMAXPROCS=4"), ("bun test", None), ("bun run build", None),
    ("gradle test --max-workers=3", None),
    ("python -m pytest -n auto", "PYTEST_XDIST_AUTO_NUM_WORKERS=4"),
    ("pytest -n2 -nlogical -- -n8", "PYTEST_XDIST_AUTO_NUM_WORKERS=4"), ("pytest -nauto -n0", None),
    ("go test -parallel 3 ./...", "GOMAXPROCS=4"), ("go test ./... -args -p 9", "GOMAXPROCS=4"),
    ("golangci-lint run", "GOMAXPROCS=4"), ("golangci-lint run -j 2", None),
    ("deno test --parallel", "DENO_JOBS=4"), ("deno test", None), ("python manage.py test --parallel", "DJANGO_TEST_PROCESSES=4"),
    ("./manage.py test --parallel auto", "DJANGO_TEST_PROCESSES=4"), ("./manage.py test --parallel 2", None), ("./manage.py test", None),
    ("meson test -C out", "MESON_TESTTHREADS=4"), ("meson test --num-processes 3", None), ("meson compile -C out", None), ("ctest -j", None),
    ("bundle exec rubocop", "PARALLEL_PROCESSOR_COUNT=4"), ("parallel_rspec -n 3", None),
    ("bundle exec rake parallel:spec", "PARALLEL_PROCESSOR_COUNT=4"), ("rake parallel:spec[3]", None), ("rake spec", None), ("rails test", None), ("dotnet test", "DOTNET_PROCESSOR_COUNT=4"),
    ("dotnet build -m:3", None), ("dotnet run", None), ("cargo build -j 8", None), ("pytest", None), ("pytest -n 8", None), ("npm run build", None), ("make -j4", None)])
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
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, **kw: [] if (method, path) == ("GET", "/leases") else replies.get(path, {}))
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: True)
    monkeypatch.setattr(run_cmd, "_keep_awake_while", lambda pid: None)
    handlers = {s: signal.getsignal(s) for s in system.END_SIGNALS}

    def f(*options):
        assert cli.cmd_run(cli.build_parser().parse_args(["run"] + list(options) + ["--"] + SHOW)) == 0
        return json.loads(capfd.readouterr().out)
    yield f
    for s, h in handlers.items():
        signal.signal(s, h)


def test_the_command_gets_the_variables(run):
    env = run("--cpu", "4", "--ram", "1")
    assert {k: env.get(k) for k in ALWAYS} == {k: "4" for k in ALWAYS} and env["LOADCAP_JOB_ID"] == "j_1"


@pytest.mark.parametrize("total, asked, workers", [(0, 16, None), (6, 6, "6"), (40, 16, None)])
def test_cpu_all_takes_every_core_that_jobs_may_have(run, monkeypatch, total, asked, workers):
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 16)
    leases, answers = [], cli.api

    def api(method, path, body=None, **kw):
        if path == "/leases" and method == "POST":
            leases.append(body["cpu_cores"])
        return {"session_id": "s_1", "max_cpu_cores": total} if path == "/sessions" else answers(method, path, body, **kw)
    monkeypatch.setattr(cli, "api", api)
    assert run("--cpu", "all", "--ram", "1").get("CARGO_BUILD_JOBS") == workers
    assert leases == [asked]


def test_another_word_for_cpu_is_refused(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "--cpu", "most", "--", "true"])
    assert "for example 4, or all (got most)" in capsys.readouterr().err


@pytest.mark.parametrize("options", [(), ("--approx-cpu", "4"), ("--cpu", "4", "--no-worker-limits")])
def test_a_guessed_size_and_the_switch_leave_it_alone(run, options):
    assert not (ALWAYS | {SET}) & set(run(*options))


@pytest.mark.parametrize("own, given_to_it", [(None, "1"), ("0", "0")])
def test_msbuild_works_in_the_job_and_not_in_a_server_that_other_builds_use(run, monkeypatch, own, given_to_it):
    """Else Pause and Stop miss the build (.NET 11 has such a server by default), or end the one of another job."""
    monkeypatch.delenv("MSBUILDDISABLENODEREUSE", raising=False)
    if own:
        monkeypatch.setenv("MSBUILDDISABLENODEREUSE", own)
    assert run("--ram", "1")["MSBUILDDISABLENODEREUSE"] == given_to_it


@pytest.mark.parametrize("args, cores, source", [
    ((None, None, None, 3), 3, "your limit of 3 cores"), ((None, None, None, 1), 1, "your limit of 1 core"),
    ((2, None, None, 3), 2, "--cpu"), ((None, 2, "--max-cpu", 3), 2, "--max-cpu"), ((None, 6, "--max-cpu", 3), 3, "your limit of 3 cores"),
    ((None, 2, "--max-cpu", 0), 2, "--max-cpu"), ((None, None, "x", 0), None, "x"), ((None, None, "x", None), None, "x")])
def test_the_smallest_limit_of_the_user_counts(args, cores, source):
    assert run_workers.named(*args) == (cores, source)


@pytest.mark.parametrize("options", [(), ("--approx-cpu", "2"), ("--cpu", "2"), ("--max-cpu", "2")])
@pytest.mark.parametrize("session", [None, "s_9"])
def test_the_users_total_reaches_the_tools(run, monkeypatch, options, session):
    """`loadcap limits --cpu 3`: the coordinator says it with the session, a new one or the one that is there."""
    said, monkey = cli.api, {"/sessions": {"session_id": "s_1", "max_cpu_cores": 3},
                             "/state": {"settings": {"max_cpu_cores": 3}, "mac": {"cores": 8, "ram_total_gb": 16}}}
    monkeypatch.setattr(cli, "api", lambda method, path, body=None, **kw: dict(
        monkey[path]) if path in monkey else dict(said(method, path, body), max_cpu=2) if path == "/jobs" else said(method, path, body))
    monkeypatch.delenv("LOADCAP_SESSION_ID", raising=False)
    if session:
        monkeypatch.setenv("LOADCAP_SESSION_ID", session)
    monkeypatch.setenv("GOMAXPROCS", "8")
    env = run(*options)
    assert env["CARGO_BUILD_JOBS"] == ("2" if options and options[0] in ("--cpu", "--max-cpu") else "3")
    assert env["GOMAXPROCS"] == "8"             # (the user's own)


def test_without_a_lease_the_environment_is_untouched(run, monkeypatch):
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(run_cmd.sandbox_queue, "connect", lambda: None)
    monkeypatch.setenv("GOMAXPROCS", "3")
    monkeypatch.setenv(SET, "GOMAXPROCS=3")
    env = run("--cpu", "4")
    assert {k: env.get(k) for k in os.environ} == dict(os.environ)
    assert not set(run_workers.TOOLS) & (set(env) - set(os.environ))    # (the system and Python may add some of their own)


def test_a_nested_run_keeps_the_limits_around_it(run, monkeypatch):
    monkeypatch.setattr(run_cmd.run_nested, "outer_lease", lambda ask: {"id": "l_1", "cpu_cores": 2, "ram_gb": 1})
    monkeypatch.setenv("CARGO_BUILD_JOBS", "2")
    monkeypatch.setenv(SET, "CARGO_BUILD_JOBS=2")
    env = run("--cpu", "8")
    assert env["CARGO_BUILD_JOBS"] == "2" and "GOMAXPROCS" not in env


# --------------------------------------------------------------------------------------------------- sccache
def test_who_compiles_for_cargo(tmp_path, home):
    ask = lambda **env: run_workers.through_sccache(str(tmp_path), env)  # noqa: E731
    assert ask(RUSTC_WRAPPER="/opt/homebrew/bin/sccache") and ask(CARGO_BUILD_RUSTC_WRAPPER="sccache")
    assert not ask() and not ask(RUSTC_WRAPPER="my-wrapper")
    (tmp_path / ".cargo").mkdir()
    (tmp_path / ".cargo" / "config.toml").write_text('[build]\nrustc-wrapper = "sccache"\n')
    assert ask() and not ask(RUSTC_WRAPPER="")


@pytest.mark.skipif(os.name == "nt", reason="a script as cargo")
@pytest.mark.parametrize("wrapper, cores", [("sccache", run_sizes.PLAIN["cpu_cores"]), ("", 1)])
def test_what_was_measured_beside_sccache_makes_no_build_small(run, monkeypatch, tmp_path, wrapper, cores):
    (tmp_path / "cargo").write_text("#!/bin/sh\n")
    (tmp_path / "cargo").chmod(0o755)
    monkeypatch.setenv("RUSTC_WRAPPER", wrapper)
    asked, answers = [], cli.api

    def api(method, path, body=None, **kw):
        if path == "/leases" and method == "POST":
            asked.append(body["cpu_cores"])
        learned = {"cpu_cores": 1, "ram_gb": 1, "runs": 3}
        return {"job_id": "j_1", "learned": learned} if path == "/jobs" else answers(method, path, body, **kw)
    monkeypatch.setattr(cli, "api", api)
    monkeypatch.setattr(run_cmd.usual_sizes, "usual", lambda cmd, heavy, cwd: [({"cpu_cores": run_sizes.PLAIN["cpu_cores"], "ram_gb": 2}, "usual")])
    cli.cmd_run(cli.build_parser().parse_args(["run", "--", str(tmp_path / "cargo"), "build"]))
    assert asked == [cores]
