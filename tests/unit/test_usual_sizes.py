"""The sizes of well-known commands, used until loadcap has measured a command itself."""
import importlib.util
import json
import os

import pytest

from loadcap import agent_hooks, cli, run_sizes
from loadcap.usual_sizes import usual


@pytest.fixture(autouse=True)
def twelve_cores(monkeypatch):
    """A tool that uses every core asks for half of them: 6 here."""
    monkeypatch.setattr(os, "cpu_count", lambda: 12)


def sizes(cpu, ram, cmd, learned=None, estimate=None, program=""):
    s = run_sizes.choose(cpu, ram, learned, estimate, program, usual(cmd))
    return s.cpu, s.ram


def test_run_explicit_two_is_given_not_the_default():
    a = cli.build_parser().parse_args(["run", "--cpu", "2", "--ram", "2", "--", "cargo", "build"])
    assert (a.cpu, a.ram) == (2.0, 2.0)
    assert sizes(a.cpu, a.ram, a.cmd[1:]) == (2.0, 2.0)       # not the cargo sizes


def test_command_default_sizes_match_on_basename_and_subcommand():
    cases = [
        (["cargo", "build", "--release"], (6.0, 8.0)),
        (["/opt/homebrew/bin/cargo", "test"], (6.0, 4.0)),
        (["cargo", "+nightly", "build"], (6.0, 8.0)),
        (["next", "build"], (4.0, 6.0)),
        (["xcodebuild", "-scheme", "App"], (6.0, 8.0)),
        (["npm", "run", "build"], (4.0, 4.0)),
        (["./gradlew", "build"], (6.0, 6.0)),
        (["pytest", "-q"], (4.0, 4.0)),
        (["python3", "-m", "pytest", "tests"], (4.0, 4.0)),
        (["py.test", "-q"], (4.0, 4.0)),
        (["npx", "next", "build"], (4.0, 6.0)),
        (["pnpm", "build"], (4.0, 4.0)),
        (["yarn", "run", "build"], (4.0, 4.0)),
        (["uv", "run", "pytest", "-q"], (4.0, 4.0)),
        (["env", "CI=1", "timeout", "600", "cargo", "build"], (6.0, 8.0)),
        (["make", "-C", "dir", "build"], (4.0, 4.0)),          # a flag value in the subcommand slot
        (["echo", "hi"], None),
        (["sh", "-c", "true"], None),
    ]
    for cmd, expected in cases:
        assert sizes(None, None, cmd) == (expected or (2.0, 2.0)), cmd


def test_parallelism_in_the_command_sets_cpu():
    cases = [
        (["pytest", "-n", "3"], (3.0, 4.0)),
        (["pytest", "-n3"], (3.0, 4.0)),
        (["pytest", "--numprocesses", "5"], (5.0, 4.0)),
        (["pytest", "--numprocesses=2"], (2.0, 4.0)),
        (["pytest", "-n", "auto"], (6.0, 4.0)),                # one for every core
        (["pytest", "-nauto"], (6.0, 4.0)),
        (["pytest", "--numprocesses=logical"], (6.0, 4.0)),
        (["pytest", "-n", "0"], (4.0, 4.0)),                   # no workers: the table value
        (["make", "-j8"], (8.0, 4.0)),
        (["make", "-j", "8", "build"], (8.0, 4.0)),
        (["make", "--jobs=3"], (3.0, 4.0)),
        (["make", "--jobs", "3"], (3.0, 4.0)),
        (["make", "-j"], (6.0, 4.0)),                          # bare -j is "unlimited"
        (["make", "-j", "build"], (6.0, 4.0)),
        (["cargo", "build", "-j2"], (2.0, 8.0)),
        (["cargo", "build", "-j", "2"], (2.0, 8.0)),
        (["ninja", "-j10"], (10.0, 5.0)),                      # many workers: half a GB for each
        (["ninja", "-j99"], (99.0, 6.0)),
        (["python3", "-m", "pytest", "-n", "6"], (6.0, 4.0)),
        (["py.test", "-n2"], (2.0, 4.0)),
        (["uv", "run", "pytest", "-n", "3"], (3.0, 4.0)),
        (["cargo", "run", "--", "-j", "9"], (2.0, 2.0)),       # for the program that cargo starts
        (["make", "-j" + "9" * 400], (4.0, 4.0)),              # no number of workers: ignored
        (["echo", "-j8"], (2.0, 2.0)),                         # not a known parallel program: ignored
    ]
    for cmd, expected in cases:
        assert sizes(None, None, cmd) == expected, cmd


def test_explicit_flags_win_over_parallelism_and_the_table_per_flag():
    assert sizes(1.0, None, ["pytest", "-n", "4"]) == (1.0, 4.0)
    assert sizes(None, 1.0, ["make", "-j8"]) == (8.0, 1.0)
    assert sizes(1.0, 1.0, ["cargo", "build", "--release"]) == (1.0, 1.0)
    assert sizes(1.0, None, ["cargo", "build"]) == (1.0, 8.0)


def test_what_was_learned_or_estimated_counts_more():
    learned = {"cpu_cores": 3.0, "ram_gb": 5.0, "runs": 2}
    assert sizes(None, None, ["cargo", "build", "-j", "9"], learned) == (3.0, 5.0)
    assert sizes(None, None, ["cargo", "build"], None, {"cpu_cores": 5.0, "ram_gb": None}) == (5.0, 8.0)
    # a daemon does the work of gradle, so what was measured may be only a part of it: the larger of the two
    assert sizes(None, None, ["gradle", "build"], learned, None, "gradle") == (6.0, 6.0)


def test_the_line_says_where_a_size_comes_from():
    line = lambda *cmd: run_sizes.choose(None, None, None, usual=usual(cmd)).line({})  # noqa: E731
    assert line("cargo", "build") == "loadcap run: leasing 6 cores and 8 GB (usual for cargo build)"
    assert line("make", "-j8") == "loadcap run: leasing 8 cores and 4 GB (8 workers in the command; usual for make)"


def test_the_agents_hook_asks_for_the_same(monkeypatch):
    """One table, loadcap/agents/sizes.json: the hook can't import loadcap, so it reads the file itself."""
    spec = importlib.util.spec_from_file_location("hook_for_sizes", agent_hooks.SCRIPT)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    monkeypatch.setattr(hook.os, "sysconf", lambda k: 4096 if k == "SC_PAGE_SIZE" else 4 * 1024 ** 2, raising=False)     # 16 GB
    st = {"max_cpu_cores": 0, "ram_headroom_gb": 2.4}
    seen = set()
    for line in ("next build", "npx vite build", "webpack", "turbo run build", "nx affected", "playwright test", "cargo build", "cargo +nightly b",
                 "cargo test -j 3", "cargo nextest run", "go test ./...", "swift build", "xcodebuild -scheme App build", "./gradlew assembleDebug",
                 "mvn package", "dotnet test", "flutter build apk", "make -j8", "make -j", "gmake -j 10 all", "ninja", "ninja -j10",
                 "cmake --build out", "cmake --build out -j 3", "bazel test //...", "pytest -n 4", "pytest -n auto", "py.test -n10",
                 "python3 -m pytest -nauto", "docker build .", "docker compose build web", "docker buildx bake", "ffmpeg -i a.mov b.mp4",
                 "blender -b x.blend"):
        label, cpu, ram = hook.heavy(line.split(), None)
        if line != "cargo +nightly b":          # (only the hook knows cargo's short names)
            assert hook.lease_size(cpu, ram, st, True) == sizes(None, None, line.split()), line
        seen.add(line.split()[0])
    assert len(seen) > 15


def test_every_size_in_the_table_is_one():
    with open(os.path.join(os.path.dirname(agent_hooks.SCRIPT), os.pardir, "sizes.json"), encoding="utf-8") as f:
        table = json.load(f)["sizes"]
    for command, (cpu, ram) in table.items():
        assert (cpu == "all" or 1 <= cpu <= 8) and 2 <= ram <= 8 and 1 <= len(command.split()) <= 3, command
