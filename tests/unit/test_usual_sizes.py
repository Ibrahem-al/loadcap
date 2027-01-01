"""The sizes of well-known commands, used until loadcap has measured a command itself."""
import importlib.util
import json
import os
import sys
from types import SimpleNamespace

import pytest

from loadcap import agent_hooks, cli, project_file, run_sizes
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


@pytest.mark.parametrize("cores, gb, lines", [
    # the program and its subcommand, also behind what only starts it
    (6, 8, ["cargo build --release", "cargo +nightly build", "xcodebuild -scheme App", "env CI=1 timeout 600 cargo build"]),
    (6, 6, ["./gradlew build"]), (6, 4, ["/opt/homebrew/bin/cargo test", "npx vitest run", "jest"]),
    (4, 6, ["next build", "npx next build", "bun x next build"]), (2, 3, ["npx tsc --noEmit"]),
    (4, 4, ["npm run build", "npm test", "pnpm build", "pnpm run build", "yarn build", "yarn run build", "bun run build",
            "pytest -q", "python3 -m pytest tests", "py.test -q", "uv run pytest -q"]),
    (2, 2, ["echo hi", "echo -j8", "sh -c true"]),
    # the value of an option is no subcommand
    (4, 4, ["make -C dir build", "pnpm --filter web build", "yarn workspace web build", "yarn workspaces foreach -Apt run build", "yarn vite build",
            "yarn run -T vite build", "yarn workspaces run build", "npm --prefix web run build", "docker compose -f a.yml build", "docker-compose -p x build"]),
    (6, 4, ["pnpm --filter web vitest run"]),
    # a script of the project is no program in the table
    (2, 2, ["pnpm lint", "yarn dev", "pnpm --filter jest lint", "yarn --cwd next lint", "pnpm", "nx run web:lint", "turbo run lint"]),
    # CMake builds with a flag, not with a subcommand
    (2, 2, ["cmake -S . -B out", "cmake --install out", "cmake"]),
    (6, 4, ["/usr/bin/cmake --build out"]), (3, 4, ["cmake --build out -j 3"]),
])
def test_the_table_is_matched_by_program_and_subcommand(cores, gb, lines):
    for line in lines:
        assert sizes(None, None, line.split()) == (cores, gb), line


@pytest.mark.parametrize("cores, gb, lines", [
    (3, 4, ["pytest -n 3", "pytest -n3", "uv run pytest -n 3", "make --jobs=3", "make --jobs 3", "jest -w 3"]),
    (2, 4, ["pytest --numprocesses=2", "py.test -n2", "jest --maxWorkers=2", "vitest run --maxWorkers 2", "jest --max-workers=2",
            "go test -p 2 ./...", "go test -p 2 -parallel 9 ./...", "go test -p 2 ./... -args -p 9", "ffmpeg -i a -threads 2 b"]),
    (5, 4, ["pytest --numprocesses 5"]), (6, 4, ["python3 -m pytest -n 6", "cypress run --workers 6"]),
    (8, 4, ["make -j8", "make -j 8 build", "make -skj8", "ctest -j8", "playwright test -j 8", "mvn -T 8 verify"]),
    (4, 4, ["swift build -j 4", "cmake --build out --parallel 4", "cmake --build out -- -j4", "bazel build --jobs=4 //...", "blender -b a -t 4 -a"]),
    (4, 3, ["bun test --parallel=4"]), (4, 8, ["xcodebuild -jobs 4 build"]), (2, 8, ["cargo build -j2", "cargo build -j 2"]),
    (2, 6, ["gradle build --max-workers=2", "gradle build -Dorg.gradle.workers.max=2"]),
    # xdist takes the last worker count, even when disabling workers.
    (3, 4, ["pytest -n auto --numprocesses=3"]),
    (4, 4, ["pytest --numprocesses=10 -n 0"]),
    (6, 4, ["pytest -n2 --numprocesses auto"]),
    (6, 4, ["pytest -n 2 -nlogical"]),
    (10, 5, ["pytest -n 0 -n 10", "pytest -n auto --numprocesses=10"]),
    # and no more than this
    (3, 4, ["pytest -n auto --maxprocesses 3", "pytest -nlogical --maxprocesses=3 tests", "pytest --maxprocesses 3 -n 8"]),
    (2, 4, ["pytest -n 2 --maxprocesses 8"]), (4, 4, ["pytest --maxprocesses 3", "pytest -n 0 --maxprocesses 3"]),
    # one for every core
    (6, 4, ["pytest -n auto --maxprocesses 64"]),
    (6, 4, ["pytest -n auto", "pytest -nauto", "pytest --numprocesses=logical", "make -j", "make -j build", "pest --parallel", "mvn -T1C verify",
            "ctest -j 0", "ctest --parallel=0", "meson compile -C out -j 0",
            "make -j12", "cmake --build out -j 12", "pytest -n 12"]),       # (`-j$(nproc)`, as `loadcap run` gets it)
    (6, 3, ["bun test --parallel"]),
    # a share of the 12 cores
    (6, 4, ["jest --maxWorkers=50%", "playwright test --workers=50%"]), (3, 4, ["vitest run --maxWorkers=25%"]),
    (1, 4, ["jest --runInBand", "jest -i", "jest --detectOpenHandles", "vitest run --no-file-parallelism", "playwright test --workers=1", "go test -p=1 ./...",
            "flutter test -j 1"]),
    # many workers: half a GB for each
    (10, 5, ["ninja -j10", "scons -Qj10 target=editor"]), (3, 4, ["scons platform=macos -j 3", "mix test --max-cases 3"]), (99, 6, ["ninja -j99"]),
    # one test after another, unless told otherwise
    (2, 2, ["ctest", "sphinx-build docs out", "python manage.py test", "php artisan test"]),
    # not in the table, with and without a number of its own; behind -- it is for the program that cargo starts
    (9, 2, ["cargo run -j 9"]), (3, 2, ["cargo b -j 3"]), (2, 2, ["cargo run -- -j 9", "deno serve --parallel a.ts"]),
    # how many commands are started at once, whatever these do
    (8, 2, ["xargs -P 8 -n1 cargo build", "xargs -0 -P8 -I{} make -j2 -C {}", "xargs --max-procs=8 ./a.sh", "parallel -j 8 make -j2 ::: a b", "parallel --jobs=8 ./a.sh"]),
    (2, 2, ["xargs -n1 ./a.sh", "xargs cp -P", "parallel ./a.sh ::: a b"]),
    # no number of workers for the whole command: the table counts
    (4, 4, ["pytest -n 0", "make -j" + "9" * 400]),
    (4, 4, ["cargo nextest run -j 4 --build-jobs 4", "cargo nextest run --build-jobs=4 --test-threads 2", "cargo nextest run --build-jobs 1 -j4"]),
    (6, 4, ["cargo nextest run -j 1", "cargo nextest run --build-jobs 2", "cargo nextest run -j num-cpus --build-jobs 2", "go test -parallel 9 ./...",      # (tests at once, inside each package)
            "bazel build --jobs=200 //..."]),                           # (for builds on other machines)
])
def test_parallelism_in_the_command_sets_cpu(cores, gb, lines):
    for line in lines:
        assert sizes(None, None, line.split()) == (cores, gb), line


@pytest.mark.parametrize("line, expected", [
    ("jest --maxWorkers=3 -- -i", (3, 4)), ("vitest run -- --no-file-parallelism", (6, 4)),
    ("cargo test -j2 -- nextest", (2, 4)), ("python manage.py test -- --parallel", (2, 2)),
    ("jest -i -- --maxWorkers=3", (1, 4)), ("pytest -n 3 -- -n8", (3, 4)), ("pytest -n auto --maxprocesses 3", (3, 4)),
    ("pytest -n auto --maxprocesses 64", (6, 4)),
    ("cmake --build out -- -j3", (3, 4)), ("npm exec -- jest -i -- --maxWorkers=3", (1, 4)),
    ("playwright test --workers=3 -- --workers=8", (3, 4)), ("--", (2, 2)),
])
def test_runner_separator_sizes(line, expected, tmp_path):
    cmd = line.split()
    assert sizes(None, None, cmd) == expected
    hit = project_file.heavy(cmd, str(tmp_path))
    if expected == (2, 2):
        assert hit is None
    else:
        assert hit and (6 if hit[1] == "all" else hit[1], hit[2]) == expected


@pytest.mark.parametrize("generator, line, env, cores", [
    ("Unix Makefiles", "cmake --build out", {}, 2), ("Unix Makefiles", "env A=1 cmake --build out --target app", {}, 2), ("NMake Makefiles", "cmake --build out", {}, 2),
    ("Ninja", "cmake --build out", {}, 6), ("NMake Makefiles JOM", "cmake --build out", {}, 6), ("Unix Makefiles", "cmake --build elsewhere", {}, 6),
    ("Unix Makefiles", "cmake --build out -j 3", {}, 3), ("Unix Makefiles", "cmake --build out --parallel", {}, 6),
    ("Unix Makefiles", "cmake --build out -- -kj8", {}, 6),
    ("Unix Makefiles", "cmake --build out", {"CMAKE_BUILD_PARALLEL_LEVEL": "8"}, 6), ("Unix Makefiles", "cmake --build out", {"MAKEFLAGS": "-j8"}, 6),
    ("Unix Makefiles", "env CMAKE_BUILD_PARALLEL_LEVEL=8 cmake --build out", {}, 6), ("Unix Makefiles", "env MAKEFLAGS=-j8 cmake --build out", {}, 6),
])
def test_cmake_with_make_builds_one_file_at_a_time(tmp_path, monkeypatch, generator, line, env, cores):
    """Six cores for a build that uses one kept every other job waiting."""
    for name in ("CMAKE_BUILD_PARALLEL_LEVEL", "MAKEFLAGS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=%s\n" % generator)
    cmd = line.split()
    s = run_sizes.choose(None, None, None, None, "cmake", usual(cmd, project_file.heavy(cmd, str(tmp_path)), str(tmp_path)))
    assert (s.cpu, s.ram) == (cores, 4)


@pytest.mark.parametrize("line, expected", [
    ("ffmpeg -i a.mov -c copy b.mp4", (2, 2)), ("nice ffmpeg -ss 5 -i a.mp4 -frames:v 1 b.jpg", (2, 2)), ("ffmpeg -i a.mp4 b.mp3", (2, 2)),
    ("ffmpeg -i a.mov b.mp4", (6, 4)), ("ffmpeg -threads 3 -i a.mov b.mp4", (3, 4)),
    ("timeout 600 ffmpeg -i a.mov b.mp4", (6, 4)), ("timeout 600 ffmpeg -i a.mov -c copy b.mp4", (2, 2)), ("ffmpeg -i", (6, 4)),
    ("ffmpeg -re -i a.mov -c:v libx264 -f flv rtmp://host/live", (6, 4)), ("ffmpeg -f avfoundation -i 1 b.mp4", (6, 4)),
])
def test_ffmpeg_without_encoding_a_video_is_light(tmp_path, line, expected):
    """Half of the machine for a copy of one second kept it waiting behind every build."""
    cmd = line.split()
    s = run_sizes.choose(None, None, None, None, "ffmpeg", usual(cmd, project_file.heavy(cmd, str(tmp_path)), str(tmp_path)))
    assert (s.cpu, s.ram) == expected


def test_runner_separator_in_a_package_script(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"test":"jest"}}')
    for line in ("npm test -- --maxWorkers=3", "npm run test -- --maxWorkers=3 -- -i"):
        cmd = line.split()
        hit = project_file.heavy(cmd, str(tmp_path))
        assert hit and hit[1:3] == (3, 4)
        assert run_sizes.choose(None, None, None, usual=usual(cmd, hit)).cpu == 3
    assert project_file.heavy("npm test -- -- src/a.test.ts".split(), str(tmp_path)) is None


def test_explicit_flags_win_over_parallelism_and_the_table_per_flag():
    assert sizes(3, None, "pytest -n 0 -n 10".split()) == (3, 5)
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
    # (sbt 2 too: `sbt test` is a small client, and its server stays)
    assert sizes(None, None, ["sbt", "test"], {"cpu_cores": 1.0, "ram_gb": 1.0, "runs": 4}, None, "sbt") == (4.0, 4.0)


def test_the_line_says_where_a_size_comes_from():
    line = lambda *cmd: run_sizes.choose(None, None, None, usual=usual(cmd)).line({})  # noqa: E731
    assert line("cargo", "build") == "loadcap run: asks the queue for 6 cores and 8 GB (usual for cargo build)"
    assert line("make", "-j8") == "loadcap run: asks the queue for 8 cores and 4 GB (8 workers in the command; usual for make)"


def test_the_agents_hook_asks_for_the_same(monkeypatch, tmp_path):
    """One table, loadcap/agents/sizes.json: the hook can't import loadcap, so it reads the file itself."""
    spec = importlib.util.spec_from_file_location("hook_for_sizes", agent_hooks.SCRIPT)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    # 16 GB. (On Windows the hook asks the module beside it.)
    monkeypatch.setattr(hook.os, "sysconf", lambda k: 4096 if k == "SC_PAGE_SIZE" else 4 * 1024 ** 2, raising=False)
    monkeypatch.setitem(sys.modules, "powershell_line", SimpleNamespace(total_gb=lambda: 16.0))
    st = {"max_cpu_cores": 0, "ram_headroom_gb": 2.4, "finds_sizes": True}
    (tmp_path / "package.json").write_text("{}")
    seen = set()
    for line in ("next build", "npx vite build", "webpack", "turbo run build", "nx affected", "playwright test", "cargo build", "cargo +nightly b",
                 "cargo test -j 3", "cargo nextest run", "npx tauri build", "pnpm tauri build", "cargo tauri build", "go test ./...", "swift build", "xcodebuild -scheme App build", "./gradlew assembleDebug",
                 "mvn package", "dotnet test", "flutter build apk", "make -j8", "make -j", "gmake -j 10 all", "ninja", "ninja -j10",
                 "cmake --build out", "cmake --build out -j 3", "bazel test //...", "pytest -n 4", "pytest -n auto", "py.test -n10",
                 "node node_modules/jest/bin/jest.js --detect-open-handles", "jest --detectOpenHandles", "pytest -n auto --numprocesses=3",
                 "pytest -n2 --numprocesses auto", "pytest -n 2 -nlogical", "pytest --numprocesses=10 -n 0",
                 "pytest -n 0 -n 10", "pytest -n auto --numprocesses=10", "pytest -n 2 -qnlogical",
                 "python3 -m pytest -nauto", "docker build .", "docker compose build web", "docker compose -f a.yml build", "docker buildx bake", "docker compose up -d --build", "bun test", "npx jest -w 3", "ffmpeg -i a.mov b.mp4",
                 "blender -b x.blend", "npx jest -i", "jest --maxWorkers=25%", "vitest run --no-file-parallelism", "vitest run --maxWorkers=2",
                 "playwright test --workers=1", "playwright test -j 8", "cypress run --workers 6", "cargo nextest run -j 1", "go test -p 2 ./...",
                 "go test -p 2 -parallel 9 ./...", "go test -p 2 ./... -args -p 9",
                 "go test -parallel 9 ./...", "swift build -j 4", "xcodebuild -jobs 4 build", "./gradlew build --max-workers=2", "mvn -T 1C verify",
                 "mvn -T 3 verify", "cmake --build out --parallel 4", "cmake --build out -- -j4", "bazel build --jobs=4 //...", "bazel build --jobs=200 //...",
                 "flutter test -j 1", "ffmpeg -threads 2 -i a.mov b.mp4", "blender -b x.blend -t 4 -a", "npx remotion render", "remotion render --concurrency=2",
                 "make -skj8", "make -sj 8", "pytest -n 1", "bun test --parallel",
                 "bun test --parallel=4", "deno test --parallel", "vue-tsc -b", "npx expo export --max-workers 2", "lerna run build", "rollup -c",
                 "webpack-cli build", "react-router build", "ng test --no-watch", "go vet ./...", "golangci-lint run -j 4", "gotestsum",
                 "make -j12", "pytest -n12", "ctest -j8", "ctest --parallel", "ctest -j 0", "ctest -j0", "meson compile -C out -j 4", "meson compile -j 0", "meson test -C out",
                 "meson test --num-processes 3",
                 "npx docusaurus build", "npx storybook build", "npx vitepress build docs", "sphinx-build -j auto docs out",
                 "sphinx-build -j 3 docs out", "python -m sphinx --jobs=3 docs out", "buck2 build --num-threads 3 //...", "cargo fix --lib", "python manage.py test --parallel", "./manage.py test --parallel 3",
                 "maturin build", "maturin develop -j 3", "bundle exec rspec", "bin/rails test", "parallel_rspec -n 3", "vendor/bin/paratest -p8", "vendor/bin/phpstan analyse",
                 "php vendor/bin/psalm --threads=8", "vendor/bin/rector", "php artisan test --parallel --processes=3",
                 "coverage run -m pytest -n 3", "dotnet pack", "dotnet msbuild a.sln", "msbuild a.sln",
                 "mix compile", "mix test", "mix test --max-cases 2", "mix dialyzer", "mix precommit", "dune build -j 3", "dune test", "zig build", "zig build test -j4",
                 "dart test", "dart test -j 3", "fvm flutter test --concurrency=2", "mvnd verify", "mvnd -T 3 verify", "sbt test",
                 "cargo llvm-cov --html", "cargo --color always build", "go -C a build ./...", "bazel --bazelrc x test //...", "buck2 --isolation-dir a build //...",
                 "pnpm vitest run", "yarn jest -w 3", "pnpm next build", "yarn tsc",
                 "pnpm turbo run build", "turbo run lint build", "turbo lint test", "nx run web:build", "nx run web:build:production"):
        label, cpu, ram = hook.heavy(line.split(), str(tmp_path))[:3]
        if line != "cargo +nightly b":          # (only the hook knows cargo's short names)
            assert hook.lease_size(cpu, ram, st) == sizes(None, None, line.split()), line
        seen.add(line.split()[0])
    assert len(seen) > 15


def test_every_size_in_the_table_is_one():
    with open(os.path.join(os.path.dirname(agent_hooks.SCRIPT), os.pardir, "sizes.json"), encoding="utf-8") as f:
        table = json.load(f)["sizes"]
    for command, (cpu, ram) in table.items():
        assert (cpu == "all" or 1 <= cpu <= 8) and 2 <= ram <= 8 and 1 <= len(command.split()) <= 3, command
