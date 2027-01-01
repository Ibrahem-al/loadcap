"""The PreToolUse hook (loadcap/agents/hooks/pre_tool_use.py): matching, rewriting, failing open."""
import importlib.util
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
from hook_tools import SETTINGS, agree, program, programs, put

from loadcap import agent_hooks, kept_out, project_file, run_ci

spec = importlib.util.spec_from_file_location("loadcap_pre_tool_use", agent_hooks.SCRIPT)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

# The first lines of a program in Python. The path of a Python with a space in it can't stand behind "#!", so sh starts it.
# For Python itself the second line is only a text.
PYTHON = '#!/bin/sh\n"exec" "%s" "$0" "$@"\n' % sys.executable

REAL_SETTINGS = hook.coordinator_settings


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    """The folder of the fake tools, for all tests: one that needs another program puts it into tmp_path/bin, which comes first."""
    return programs(tmp_path_factory.mktemp("tools") / "bin", "loadcap next vite npx npm yarn pnpm cargo make pytest python3 uv ffmpeg docker "
                    "vitest jest tsc timeout gradle xcodebuild playwright go env nice nohup")


@pytest.fixture
def env(tmp_path, home, monkeypatch, tools):
    """A PATH with fake tools and a fake loadcap, no permission rules, and a coordinator that answers."""
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "LOADCAP_JOB_ID", "LOADCAP_HOOK", "CLAUDE_CODE_SESSION_ATTENDED",
              "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PROJECT_DIR", "PASEO_AGENT_ID", "VK_WORKSPACE_ID"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + tools)
    monkeypatch.setattr(hook, "coordinator_settings", lambda: dict(SETTINGS))
    proj = tmp_path / "proj"
    proj.mkdir()
    return proj


def wrapped(command, cwd, agent="claude"):
    """The rewritten command with every inserted prefix shortened to the label that `loadcap run` finds, or None."""
    hits = []
    try:
        new = hook.rewrite(command, str(cwd), agent, sizes=hits)
    except (hook.Unsure, ValueError, IndexError):
        return None
    hits = iter(hits)
    return new and re.sub(r"\S*/bin/loadcap run (-q )?-- ", lambda m: "<%s%s>" % ("q " if m.group(1) else "", next(hits)[0]), new)


@pytest.mark.parametrize("command, label", [
    ("next build", "next build"), ("npx -y playwright@latest test", "playwright test"),
    ("yarn vite build --mode staging", "vite build"), ("pnpm exec vite build", "vite build"),
    ("cargo +nightly t", "cargo test"), ("cargo nextest run", "cargo nextest"),
    ("cargo test -- --help", "cargo test"),
    ("xcodebuild -scheme App build", "xcodebuild build"),
    ("pytest -n 4 tests", "pytest -n"), ("pytest -nauto", "pytest -n"), ("python3 -m pytest -n auto", "pytest -n"),
    ("uv run --frozen pytest -n 8", "pytest -n"),
    ("playwright test", "playwright test"), ("ffmpeg -i a.mov -c:v libx264 out.mp4", "ffmpeg"),
    ("docker build -t x .", "docker build"), ("docker compose build web", "docker compose build"), ("docker buildx build .", "docker buildx build"),
    ("make -j", "make -j"), ("make -C sub -j $(nproc) all", "make -j"),
    ("nice -n 10 make -j 8", "make -j"),
    ("python3 -m pytest -q -x tests/", "pytest"), ("uv run pytest --cov=src --tb short", "pytest"), ("pytest -n 0", "pytest"),
    # all but a few
    ('pytest -m "not slow"', "pytest"), ("uv run pytest -q -m 'not slow and not gpu' tests/", "pytest"), ('pytest -n auto -k "not slow"', "pytest -n"),
    ("pytest -n auto --maxprocesses 1", "pytest"),
    ("vitest run", "vitest"), ("npx vitest", "vitest"), ("pnpm vitest run --coverage --reporter dot", "vitest"), ("vitest --watch=false", "vitest"),
    ("npx jest --ci", "jest"), ("jest --watchAll=false -c jest.config.js", "jest"),
    ("tsc", "tsc"), ("npx tsc --noEmit -p tsconfig.json", "tsc"), ("tsc -b packages/a", "tsc"),
])
def test_heavy_commands_get_a_prefix_and_nothing_else_changes(env, command, label):
    assert wrapped(command, env) == "<%s>%s" % (label, command)


@pytest.mark.parametrize("command", [
    "ls -la", "git status", "cargo --version", "cargo run", "next dev", "vite", "vite build --watch",
    # one file, one name, a watcher or another job of the same program: seconds of work, or no end
    "pytest tests/unit", "pytest tests/test_a.py::test_b", "pytest -k login", "pytest -xqk login", "pytest -klogin", "pytest -m slow", "pytest --lf",
    'pytest -m "slow and not gpu"', 'pytest -m "not slow or gpu"', 'pytest -m "not slow" tests/test_a.py', 'pytest -m "not slow" -k login',
    "pytest --unknown tests/x", "pytest --fixtures", "pytest $FILES",
    "vitest run src/a.test.ts", "vitest run -t login", "vitest watch", "vitest --watch", "vitest --ui", "vitest related src/a.ts", "vitest bench",
    "vitest list", "vitest run --changed", "vitest run --project unit -t adds",
    "jest src/a.test.ts", "jest -t login", "jest --watch", "jest --watchAll", "jest --listTests", "jest --findRelatedTests a.ts", "jest -o",
    "jest --testNamePattern=login", "tsc --watch", "tsc -w", "tsc --init", "tsc a.ts", "tsc --version", "tsc -v", "tsc -b --clean", "tsc --showConfig",
    "make -j1", "make -n -j8", "docker ps", "docker run x", "docker compose up",
    "ffmpeg -i a.mp4", "ffmpeg -version", "gradle tasks", "gradle --stop", "gradle buildEnvironment", "go build", "echo cargo build",
    "grep -r 'next build' .", "echo 'cargo build && make -j8'", "playwright test --ui", "npm run missing", "sudo make -j8",
    "bash -c 'cargo build'", "xargs ffmpeg -i x y",
])
def test_other_commands_are_left_alone(env, command):
    assert wrapped(command, env) is None


@pytest.mark.parametrize("command, want", [
    ("cd web && next build", "cd web && <next build>next build"),
    ("cargo build 2>&1 | tail -20", "<q cargo build>cargo build 2>&1 | tail -20"),
    ("cargo build > out.log 2>&1", "<q cargo build>cargo build > out.log 2>&1"),
    ("cargo test 2>&1 | tail -5; echo \"exit ${PIPESTATUS[0]}\"", "<q cargo test>cargo test 2>&1 | tail -5; echo \"exit ${PIPESTATUS[0]}\""),
    ("cargo test | tail; exit ${pipestatus[1]}", "<q cargo test>cargo test | tail; exit ${pipestatus[1]}"),
    ("cat in | ffmpeg -i - out.mp4", "cat in | <q ffmpeg>ffmpeg -i - out.mp4"),
    ("set -e; cargo build && cargo test || echo no", "set -e; <cargo build>cargo build && <cargo test>cargo test || echo no"),
    ("# build it\ncargo build \\\n  --release\necho done", "# build it\n<cargo build>cargo build \\\n  --release\necho done"),
    ("RUST_LOG=info CI=1 cargo test 'a b' \"$X\" it\\'s", "RUST_LOG=info CI=1 <cargo test>cargo test 'a b' \"$X\" it\\'s"),
    ("PYTHONPATH=src pytest -n 4", "<pytest -n>env PYTHONPATH=src pytest -n 4"),
    ("time cargo build", "time <cargo build>cargo build"),
    ("time cargo build 2>&1 | tail -3", "time <cargo build>cargo build 2>&1 | tail -3"),            # (it says that it waited)
    ("/usr/bin/time -l cargo build", "<cargo build>/usr/bin/time -l cargo build"),
    ("make -j$(nproc 2>/dev/null || sysctl -n hw.ncpu)", "<make -j>make -j$(nproc 2>/dev/null || sysctl -n hw.ncpu)"),
    ("cargo build --target ${TARGET:-wasm32-wasip1}", "<cargo build>cargo build --target ${TARGET:-wasm32-wasip1}"),
    ("~/.cargo/bin/cargo build", "<cargo build>~/.cargo/bin/cargo build"),
    ('"$HOME/.cargo/bin/cargo" build', '<cargo build>"$HOME/.cargo/bin/cargo" build'),
    ("loadcap run -- cargo build && cargo test", "loadcap run -- cargo build && <cargo test>cargo test"),
    ("source .venv/bin/activate && py.test -n 4", "source .venv/bin/activate && <pytest -n>py.test -n 4"),
])
def test_compound_commands(env, command, want):
    assert wrapped(command, env) == want


@pytest.mark.parametrize("command", [
    "loadcap run -- cargo build", "/opt/x/loadcap run --cpu 4 -- next build", "nohup loadcap run -- cargo build",
    "cargo build &", "cargo build & wait", "(cd web && next build)", "{ cargo build; }", "if true; then cargo build; fi",
    "for i in 1 2; do cargo build; done", "while cargo build; do :; done", "cargo build <<EOF\nx\nEOF", "cargo build <<< x",
    "echo $(cargo build)", "echo `cargo build`", "cargo build $(echo `x`)", "cargo build; echo ${x[$(cargo test)]}", "diff <(cargo build) x", "f() { cargo build; }", "! cargo build",
    "cargo build 3>x", "exec cargo build", "alias cargo=x; cargo build", "cargo build 'unclosed", 'cargo build "unclosed', "cargo build \\",
    "[[ -f x ]] && cargo build", "$CARGO build", "$HOME/$X/cargo build", "~x/cargo build", "echo ${X:-$(cargo build)}; cargo build", "cargo build > ", "echo $'a' && cargo build", "case x in x) cargo build;; esac",
    "ffmpeg -i a -f mpegts - | ffmpeg -i - out.mp4",                # two leases in one pipeline could deadlock
    "LOADCAP_PORT=1 cargo build", "LOADCAP_HOOK=off cargo build", "DYLD_LIBRARY_PATH=x cargo build", "PYTHONPATH=$X pytest -n 4",
    "PYTHONPATH=~/x pytest -n 4", "export PYTHONPATH=src && pytest -n 4", "bazel build //...",       # (bazel is not on the PATH)
])
def test_unsafe_or_already_wrapped_commands_are_left_alone(env, command):
    assert wrapped(command, env) is None


def test_package_scripts_are_looked_up(env):
    (env / "web" / "src").mkdir(parents=True)
    (env / "web" / "package.json").write_text(json.dumps({"scripts": {
        "build": "tsc && NODE_ENV=production next build", "all": "npm run build", "test": "jest", "e2e": "playwright test",
        "dev": "next dev", "loop": "npm run loop", "wrapped": "loadcap run -- next build"}}))
    web = env / "web"
    assert wrapped("npm run build", web) == "<npm run build>npm run build"
    assert wrapped("npm run all", web) == "<npm run all>npm run all"
    assert wrapped("yarn e2e", web / "src") == "<yarn e2e>yarn e2e"
    assert wrapped("cd web && pnpm build", env) == "cd web && <pnpm build>pnpm build"
    assert wrapped("npm test", web) == "<npm test>npm test"
    for c in ("npm run dev", "npm run loop", "npm run wrapped", "npm run build --workspace=x", "npm run build -- --watch",
              'cd "$D" && npm run build', "cd .. && npm run build", "npm build"):
        assert wrapped(c, web) is None, c


def test_package_scripts_after_a_cd_into_the_home_folder(env, home):
    put(home / "web" / "package.json", {"scripts": {"build": "next build"}})
    for cd in ("cd ~/web", "cd ~/web/", "cd $HOME/web", 'cd "${HOME}/web"', 'cd "$X" && cd ~/web', 'cd "$X" && cd %s' % (home / "web")):
        assert wrapped(cd + " && npm run build", env) == cd + " && <npm run build>npm run build"
    for cd in ("cd '~/web'", "cd ~/lib", 'cd ~/web && cd "$X"', "cd ~/web/$X", "cd ~/web && cd -"):
        assert wrapped(cd + " && npm run build", env) is None, cd


def test_a_package_script_that_cannot_be_read_keeps_no_other_command_out(env):
    put(env / "package.json", {"scripts": {"icons": "for f in icons/*.svg; do svgo $f; done", "gen": "(cd api && node gen.js)", "build": "next build"}})
    assert wrapped("npm run icons && npm run build", env) == "npm run icons && <npm run build>npm run build"
    assert wrapped("cargo build; npm run gen; cargo test", env) == "<cargo build>cargo build; npm run gen; <cargo test>cargo test"
    for c in ("npm run gen", "npm run gen | cargo build", "cargo build | npm run gen"):       # (it could wait inside for the other one)
        assert wrapped(c, env) is None, c


def test_the_test_scripts_of_a_project(env):
    """What an agent types all day. One file or one name never waits, however it is given."""
    def scripts(**s):
        (env / "package.json").write_text(json.dumps({"scripts": s}))
    scripts(test="vitest", types="tsc --noEmit", unit="NODE_ENV=test jest --runInBand", lint="eslint .", ci="npm run lint && npm run types && npm test",
            build="tsc && cp a dist", watch="vitest --watch", both="tsc -p . && jest src/a.test.ts")
    for c in ("npm test", "npm t", "yarn test", "pnpm test", "npm run types", "npm run unit", "npm run ci", "npm run build", "npm test -- --coverage",
              "npm run both"):
        assert wrapped(c, env), c
    for c in ("npm test -- src/a.test.ts", "npm test src/a.test.ts", "yarn test src/a.test.ts", "pnpm test src/a.test.ts", "npm test -- -t login",
              "yarn test -t login", "npm run watch", "npm run lint", "npm test -- --watch", "npm run ci -- src/a.test.ts --watch"):
        assert wrapped(c, env) is None, c
    # a type check in front of a program that may run for hours
    scripts(start="tsc && node dist/server.js", dev="npm run build && ./bin/app", build="tsc", deploy="tsc && npm run missing", up="tsc && docker compose up",
            app="next build && cp a b", **{"build:app": "next build && node scripts/copy.js"}, gone="tsc && vitest watch", w="next build && tsc -w")
    for c in ("yarn start", "npm run start", "npm run dev", "npm run deploy", "npm run up", "npm run gone", "npm run w"):
        assert wrapped(c, env) is None, c
    assert wrapped("npm run build", env) and wrapped("npm run app", env) and wrapped("npm run build:app", env)


def test_only_tests_and_type_checks_may_pass_the_queue_when_they_are_short(env, monkeypatch):
    (env / "package.json").write_text(json.dumps({"scripts": {"test": "vitest", "ci": "tsc && next build"}}))
    for c, short in ([(c, True) for c in ("npm test", "pytest", "tsc", "npx jest")] +
                     [(c, False) for c in ("npm run ci", "next build", "cargo test", "pytest -n 4")]):
        hits = []
        assert hook.rewrite(c, str(env), "claude", sizes=hits) and (hits[0][3:] == hook.MAY_BE_SHORT) is short, c
        assert project_file.heavy(c.split(), str(env)) == hook.heavy(c.split(), str(env)), c        # (which decides it)


def test_package_scripts_with_run_p_run_s_and_npm_run_all(env):
    (env / "vue").mkdir()
    (env / "vue" / "package.json").write_text(json.dumps({"scripts": {
        "build": 'run-p type-check "build-only {@}" --',
        "build-only": "vite build",
        "type-check": "vue-tsc --build",
        "build:site": "vite build",
        "build:native": "cargo build",
        "build:nested:app": "next build",
        "all-glob": "run-p build:*",
        "all-deep": "run-s build:**",
        "seq": "run-s --continue-on-error type-check build-only",
        "all-cli": "npm-run-all --parallel --max-parallel 2 type-check build-only",
        "with-missing": "run-p does-not-exist build-only",
        "dev": "run-p type-check serve",
        "serve": "vite",
        "only-missing": "run-s does-not-exist",
        "loop": "run-p loop",
    }}))
    vue = env / "vue"
    assert wrapped("npm run build", vue) == "<npm run build>npm run build"
    assert wrapped("npm run seq", vue) == "<npm run seq>npm run seq"
    assert wrapped("npm run all-cli", vue) == "<npm run all-cli>npm run all-cli"
    assert hook.heavy("npm run build".split(), str(vue)) == ("npm run build", 4, 4)
    assert hook.heavy("npm run all-glob".split(), str(vue)) == ("npm run all-glob", hook.ALL, 8)
    assert hook.heavy("npm run all-deep".split(), str(vue)) == ("npm run all-deep", hook.ALL, 8)
    assert hook.heavy(["run-p", "type-check", "build-only {@}", "--"], str(vue)) == ("run-p", 4, 4)
    assert hook.heavy("npx run-p build:*".split(), str(vue)) == ("run-p", hook.ALL, 8)
    for c in ("npm run dev", "npm run with-missing", "npm run only-missing", "npm run loop", "npx run-p build-only serve", "npx run-s build:site dev"):
        assert wrapped(c, vue) is None, c       # (a server among them would keep the place in the queue until it ends)


def test_a_package_script_that_starts_a_server_keeps_no_place(env):
    """Its lease would end only with the server, and every other command would wait for that."""
    web = env / "web"
    web.mkdir()
    servers = {"start": "next build && next start", "preview": "vite build && vite preview --port 3000", "vite": "vite build && vite",
               "all": "turbo run build && turbo run dev", "nested": "next build && npm run start", "npm": "npm run build && npm start",
               "nodemon": "next build && npx nodemon dist/server.js"}
    builds = {"build": "next build", "build:post": "next build && node scripts/start.js", "types": "npm run dev:types && next build",
              "e2e": "next build && playwright test"}
    (web / "package.json").write_text(json.dumps({"scripts": dict(servers, **builds)}))
    for name in servers:
        assert wrapped("npm run " + name, web) is None, name
    for name in builds:
        assert wrapped("npm run " + name, web) == "<npm run {0}>npm run {0}".format(name)


def test_the_shell_runs_the_same_command_after_the_rewrite(env, tmp_path):
    """Run original and rewritten text in a real shell, with a loadcap that only runs what follows `--`."""
    real = tmp_path / "bin"
    program(real / "loadcap", '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift\necho wrapped >>"$FLAG"; exec "$@"\n')
    for n in ("cargo", "pytest", "ffmpeg"):
        program(real / n, PYTHON + 'import os, sys\nprint([os.path.basename(sys.argv[0])] + sys.argv[1:], os.environ.get("A"), '
                          'os.environ.get("PYTHONPATH"))\nsys.exit(3)\n')
    os.symlink("/usr/bin/env", str(real / "env"))
    for command in ("""A='x  y' cargo build "$HOME" 'it'"'"'s' a\\ b '*' "q\\"q" \\$X -- --label z""", "PYTHONPATH='s p' pytest -n 4 -m 'a or b'",
                    "cargo test 2>&1 | /bin/cat; echo $?", "cargo build || echo failed", "cargo build >f; /bin/cat f",
                    "/bin/echo in | ffmpeg -i - 'o u t'", "cd / && cargo build; echo $?"):
        new = hook.rewrite(command, str(env), "claude")
        assert new and new != command
        for shell in ("/bin/sh", "/bin/bash", "/bin/zsh"):
            if not os.path.exists(shell):
                continue
            flag = tmp_path / "flag"
            runs = [subprocess.run([shell, "-c", c + "\n"], cwd=str(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=dict(os.environ, FLAG=str(flag)))
                    for c in (command, new)]
            assert (runs[0].returncode, runs[0].stdout, runs[0].stderr) == (runs[1].returncode, runs[1].stdout, runs[1].stderr), command
            assert flag.read_text() == "wrapped\n"
            flag.unlink()


def claude_rules(folder, name="settings.json", **kinds):
    """The user's permission rules, for the commands of Claude Code's Bash tool: claude_rules(home, deny=["cargo *"])."""
    put(folder / ".claude" / name, {"permissions": {k: ["Bash(%s)" % r for r in v] for k, v in kinds.items()}})


@pytest.fixture
def set_rules(monkeypatch):
    """claude_rules() for tests that ask about many commands with the same rules: the files are read once for all of them."""
    read, known = hook.RULES["claude"], {}

    def rules(cwd, queued=False):
        key = cwd, tuple(sys.modules["permission_rules"]._session), queued
        if key not in known:
            known[key] = list(read(cwd, queued))
        return known[key]
    monkeypatch.setitem(hook.RULES, "claude", rules)
    return lambda folder, **kinds: (claude_rules(folder, **kinds), known.clear())


@pytest.mark.parametrize("rule, kept, others", [
    ("cargo build:*", ["cargo build"], ["next build"]), ("cargo *", ["cargo build"], ["next build"]), ("cargo build", ["cargo build"], ["next build"]),
    ("*cargo*", ["cargo build"], ["next build"]), ("car*", ["cargo build"], ["make -j8", "OUT=target/ make -j8"]),
    ('xcodebuild -scheme "My App":*', ['xcodebuild -scheme "My App" test'], ["xcodebuild -scheme Your test"]),
    ("xcodebuild test -scheme 'App' *", ["xcodebuild test -scheme App -quiet"], ["xcodebuild test -scheme Your"]),
    ("CI=1 cargo test:*", ["CI=1 cargo test --release"], ["cargo test"]),
    ("PYTHONPATH=src pytest:*", ["PYTHONPATH=src pytest -n 4"], ["PYTHONPATH=lib pytest -n 4"]),
    ("time cargo build", ["time cargo build"], ["cargo build"]), ("cargo test it's", ["cargo test \"it's\""], ["cargo build"]),
    # every form of the command: Claude Code looks through `nice`, `nohup` and the like too
    ("npx:*", ["nice npx next build", "env CI=1 npx next build"], ["make -j8", "OUT=target/ make -j8"]),
    ("npx next build", ["nohup npx next build"], ["make -j8"]), ("uv run:*", ["nice -n 5 uv run pytest -n 4"], ["make -j8"]),
    ("CI=1 cargo build:*", ["CI=1 cargo build"], ["make -j8", "OUT=target/ make -j8"]),
    # the whole line, which no longer fits when `loadcap run` stands in it, and words of a quote
    ("cd web && cargo build", ["cd web && cargo build", "cd web && cargo build && ls"], ["cd web && next build", "cargo build", "cd lib && cargo build"]),
    ("cd web && cargo build:*", ["cd web && cargo build", "cd web && cargo build && ls", "cd web && cargo build --release"], ["cd web && next build", "cargo build"]),
    ("cd web && cargo *", ["cd web && cargo build", "cd web && cargo build && ls"], ["cd web && next build", "cargo build"]),
    ("cd web && cargo:*", ["cd web && cargo build", "cd web && cargo build && ls"], ["cd web && next build", "cargo build"]),
    ("cd *", [], ["cd web && cargo build"]), ("cd web", [], ["cd web && cargo build"]), ("cd web && ls *", [], ["cd web && cargo build"]),
    ("ls && cargo *", [], ["cd web && cargo build"]), ('cd "my web"; cargo build', ['cd "my web"; cargo build'], ["cd web; cargo build"]),
    ("npm ci && npm run build *", ["npm ci && npm run build"], ["npm test && npm run build"]),
    ("cd web\ncargo build", ["cd web\ncargo build"], ["cd web\nnext build"]), ("cargo test a b", ['cargo test "a b"'], ['cargo test "a c"']),
    # by its path, and with the backslashes that Claude Code writes in front of a bracket ("don't ask again")
    ("gradlew:*", ["./gradlew build"], ["cargo build"]), ("cargo build", ["cd web && /opt/x/bin/cargo build"], ["/opt/x/bin/cargo test"]),
    ("nice:*", ["/usr/bin/nice cargo build"], ["cargo build"]),
    (r"cargo test 'a \(b\)':*", ["cargo test 'a (b)' --lib", "cargo test 'a (b)' --release"], ["cargo test 'a (c)'"]),
    (r"cd web && cargo test 'a \(b\)'", ["cd web && cargo test 'a (b)'"], ["cd web && cargo test 'a (c)'"]),
    (r"cargo test 'a\\.b'", [r"cargo test 'a\.b'"], ["cargo test a.c"]), (r"cargo test 'c\\\\.d'", [r"cargo test 'c\\.d'"], ["cargo test c.d"]),
    (r"cargo build -p a\ b", [r"cd web && cargo build -p a\ b"], ["cargo build -p a"]),
    # a rule for a longer command is none for this one, but ` *` at its end can be nothing
    ("cargo test parser", ["cargo test parser --lib"], ["cargo test"]), ("cargo test parser:*", ["cargo test parser --lib"], ["cargo test"]),
    ("cargo test --lib *", ["cargo test --lib parser"], ["cargo test"]), ("cargo test *", ["cd web && cargo test 2>&1"], []),
    ("cargo test 2>&1", ["cd web && cargo test 2>&1"], []), ("cargo test > *", ["cd web && cargo test 2>&1"], []),
    # a folder or package named loadcap: no rule about `loadcap run`
    ("cd loadcap && cargo build", ["cd loadcap && cargo build"], []), ("cd loadcap && cargo *", ["cd loadcap && cargo build --release"], []),
    ("cargo build -p loadcap", ["cargo build -p loadcap"], []), ("*cargo build -p loadcap*", ["cargo build -p loadcap"], []),
    ("cargo test --manifest-path loadcap/Cargo.toml:*", ["cargo test --manifest-path loadcap/Cargo.toml --lib"], []),
])
def test_a_command_that_a_rule_names_stays_as_it_is(env, home, set_rules, rule, kept, others):
    """Seen in Claude Code 2.1.358: each of these as a deny rule stops the command, and would no longer do so behind `loadcap run`."""
    (env / "package.json").write_text('{"scripts": {"build": "next build"}}')
    assert all(wrapped(c, env) for c in kept + others)
    # (a deny or ask rule for a line keeps each command in it out wherever it stands: the safe side)
    whole = re.search("&&|;|\n", rule)
    for rules in ({"allow": ["cd *", "cd:*", rule]}, {"allow": ["cd *", "cd:*"], "ask": [rule]}, {"allow": ["cd *", "cd:*"], "deny": [rule]}):
        set_rules(home, **rules)
        assert [c for c in kept if wrapped(c, env)] == [], rules
        assert whole and len(rules) == 2 or all(wrapped(c, env) for c in others), rules
    # rules for its form behind `loadcap run` are no reason
    set_rules(home, allow=["*loadcap*cargo*"] + ["*loadcap run * -- %s" % c.split(" && ")[-1] for c in kept])
    assert all(wrapped(c, env) for c in kept)


def test_rules_that_name_no_command_and_those_of_a_project(env, home):
    put(home / ".claude" / "settings.json", {"permissions": {"allow": ["Bash", "Bash(*)", "Bash(cargo fmt:*)", "Read(cargo)"]}})
    assert wrapped("cargo build", env)
    claude_rules(env, "settings.local.json", deny=["npx next:*"])
    assert wrapped("npx next build", env) is None and wrapped("next build", env)


@pytest.mark.parametrize("rule, named, others", [
    ("cargo publish*", [], ["cargo build", "cargo test"]), ("cargo b*", ["cargo build", "cargo bench"], ["cargo test"]),
    ("cargo b*d", ["cargo build", "cargo build -p old"], ["cargo test"]), ("cargo *", ["cargo build"], []),
    ("cargo test --p*", ["cargo test --package x"], ["cargo test --lib", "cargo test"]),
    ("cargo *uild --release", ["cargo build --release"], []), ('cargo "te*', ['cargo "test"'], []),
    ("cargo build 2>*", ["cd . && cargo build 2>log --release"], ["cargo test"])])
def test_a_star_inside_a_word_stands_for_the_rest_of_the_line(env, rule, named, others):
    """Claude Code: `*` is any text, spaces too, and what stands before it must be there."""
    claude_rules(env, deny=[rule])
    assert [c for c in named + others if not wrapped(c, env)] == named


@pytest.mark.parametrize("command", ["cargo build --release", "CI=1 npx next build", 'xcodebuild -scheme "My App" build', "xcodebuild -scheme 'My App' test",
                                     "cargo 2>/dev/null build", "cargo build 2>&1", 'cargo b"uil"d', "nice -n 5 cargo build -p foo\\ bar"])
def test_a_rule_cut_from_the_text_of_a_command_keeps_it_out(env, set_rules, command):
    """`xcodebuild -scheme "My *`: wherever the star is, and wherever the command stands in the line."""
    (env / "web").mkdir()
    lines = [front + command + back for front in ("", "cd web && ") for back in ("", " | tail -5")]
    assert all(wrapped(line, env) for line in lines)
    for i in range(1, len(command) + 1):
        for rule in (command[:i] + "*", command[:max(i - 1, 1)] + "*" + command[-1]):
            set_rules(env, deny=[rule])
            assert [line for line in lines if wrapped(line, env)] == [], rule
    set_rules(env, deny=["* " + command.split()[-1]])       # (this one fits the new line too, but that needn't be known)
    assert bool(wrapped(lines[2], env)) is command.endswith("2>&1")


ALL_THREE = ["cargo build", "ffmpeg -i a b", "make -j8 test"]


@pytest.mark.parametrize("place", ["user", "project"])
@pytest.mark.parametrize("text, kept, others", [
    ('prefix_rule(pattern=["cargo", ["build", "test"]], decision="allow")\nprefix_rule(\n  pattern = ["docker", "ps"],\n  decision = "forbidden",\n)\n',
     # (`codex execpolicy check --resolve-host-executables`, as the program itself does it, says "forbidden" for the path too)
     ["cargo build", "nice /opt/homebrew/bin/cargo build"], ["cargo clippy", "docker build .", "/opt/homebrew/bin/cargo clippy"]),
    ('prefix_rule(pattern=["cargo", "test", ["--lib", "--doc"]], decision="allow")\n', ["cargo test --doc"], ["cargo test"]),
    # "don't ask again" for a line that Codex can't take apart
    ('prefix_rule(pattern=["/bin/zsh", "-lc", "cargo build 2>&1 | tail -20"], decision="allow")\n', ["cargo build 2>&1 | tail -20"], ["cargo build 2>&1 | tail"]),
    ('prefix_rule(pattern=["/bin/zsh", "-lc", "cd web && cargo build > log"], decision="allow")', ["cd web && cargo build > log"], ["cd web && cargo build"]),
    # variables: one that can't be read may be any word, and doesn't stop the hook for other commands
    ('prefix_rule(pattern=["git", BRANCH], decision="allow")', [], ALL_THREE),
    ('prefix_rule(pattern=["cargo", SUB], decision="allow")', ALL_THREE[:1], ALL_THREE[1:]),
    ('SUB = "test"\nprefix_rule(pattern=["cargo", SUB], decision="allow")', [], ALL_THREE),
    ('SUBS = ["test", "build"]\nprefix_rule(pattern=["cargo", SUBS], decision="forbidden")', ALL_THREE[:1], ALL_THREE[1:]),
    ('for t in ["x"]:\n    prefix_rule(pattern=[t, "build"], decision="forbidden")', ALL_THREE[:1], ALL_THREE[1:]),       # (any program)
    ('prefix_rule(pattern=[TOOL], decision="forbidden")', ALL_THREE, []),
    ('SUB = "test"\nfor SUB in ["build"]:\n    prefix_rule(pattern=["cargo", SUB], decision="forbidden")', ALL_THREE[:1], ALL_THREE[1:]),
    # other ways to write a rule
    ('prefix_rule(["cargo", "build"], decision="forbidden")', ALL_THREE[:1], ALL_THREE[1:]),
    ('HEAVY = ["cargo", "build"]\nprefix_rule(pattern=HEAVY, decision="forbidden")', ALL_THREE[:1], ALL_THREE[1:]),
    ('prefix_rule(pattern=["cargo", "test", "["], decision="forbidden")\n# prefix_rule(x)', [], ALL_THREE),
] + [('prefix_rule(pattern=["git", "push"], decision="allow")\n' + rest, ALL_THREE, []) for rest in (     # (any command)
    'def deny(p):\n    prefix_rule(pattern=p, decision="forbidden")\ndeny(["cargo"])', 'deny = prefix_rule\ndeny(pattern=["cargo"])',
    '[prefix_rule(pattern=p, decision="forbidden") for p in [["cargo"]]]', 'prefix_rule(**{"pattern": ["cargo"]})',
    'prefix_rule(pattern=["car" + "go"] + MORE)', 'prefix_rule(pattern=[*HEAVY, "build"])', 'prefix_rule(pattern=["cargo"',
    'HEAVY = []\nHEAVY.append("cargo")\nprefix_rule(pattern=HEAVY)',
    'A = ["git"]\nB = A\nB[0] = "cargo"\nprefix_rule(pattern=A)')])
def test_a_command_that_a_rule_of_codex_names_stays_as_it_is(env, home, monkeypatch, place, text, kept, others):
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    assert all(wrapped(c, env, "codex") for c in kept + others)
    put({"user": home / "cx", "project": env / ".codex"}[place] / "rules" / "default.rules", text)
    assert [c for c in kept if wrapped(c, env, "codex")] == [] and all(wrapped(c, env, "codex") for c in others)


def test_a_command_that_runs_outside_claude_codes_sandbox_stays_outside(env, home):
    def sandbox(**kw): put(home / ".claude" / "settings.json", {"sandbox": kw})
    for pattern in ("docker *", "docker build:*", "docker build ."):
        sandbox(enabled=True, excludedCommands=[pattern])
        assert wrapped("docker build .", env) is None and wrapped("cargo build", env), pattern
    # (its guide says of a full path that it can stay in the sandbox: so an entry for the new line is no way out)
    sandbox(enabled=True, excludedCommands=["docker *", "/x/loadcap run -- docker *"])
    assert wrapped("docker build .", env) is None
    sandbox(excludedCommands=["docker *"])                          # no sandbox
    assert wrapped("docker build .", env)
    put(env / ".claude" / "settings.local.json", {"sandbox": {"enabled": True}})        # /sandbox writes it there
    assert wrapped("docker build .", env) is None


@pytest.mark.parametrize("rule, command", [
    ("cd loadcap && cargo build", "cd loadcap && cargo build"), ("cd loadcap && cargo *", "cd loadcap && cargo build --release"),
    ("cargo build -p loadcap", "cargo build -p loadcap"), ("cargo build -p loadcap *", "cargo build -p loadcap --release"),
    ("cargo test --manifest-path loadcap/Cargo.toml:*", "cargo test --manifest-path loadcap/Cargo.toml --lib"),
    ("./loadcap/gradlew:*", "./loadcap/gradlew build"),
    ("*loadcap* && cargo build", "cd loadcap && cargo build"), ("*loadcap*; cargo *", "cd loadcap-web; cargo build"),
    ("./loadcap*/gradlew build", "./loadcap-web/gradlew build")])
@pytest.mark.parametrize("kind", ["deny", "ask"])
def test_a_rule_with_a_folder_or_package_named_loadcap_counts(env, home, kind, rule, command):
    (home / ".claude").mkdir()
    settings = home / ".claude" / "settings.json"
    assert wrapped(command, env)
    settings.write_text(json.dumps({"permissions": {kind: ["Bash(%s)" % rule]}}))
    assert wrapped(command, env) is None


@pytest.mark.parametrize("rule", ["loadcap run * -- cargo *", "*loadcap run * -- cargo *", "*/loadcap run -- cargo build", "loadcap * -- cargo *",
                                  "*loadcap*cargo*", "cd * && loadcap run -- cargo build"])
def test_a_rule_for_loadcap_run_itself_keeps_no_command_out(env, home, rule):
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(%s)" % rule]}}))
    assert wrapped("cargo build", env) and wrapped("cd web && cargo build", env)


def test_the_rules_of_the_session_count_after_a_cd(env, home, monkeypatch):
    (env / "repo" / ".git").mkdir(parents=True)
    claude_rules(env, deny=["cargo build:*"])
    for cd in ("repo", "~", '"$X"'):
        assert wrapped("cd %s && cargo build" % cd, env) is None
        assert wrapped("cd %s && next build" % cd, env)
    assert wrapped("cargo build", env / "repo")                 # another session, in the repository itself
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(env))          # this one, after a `cd` of its own
    assert wrapped("cargo build", env / "repo") is None
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(home))         # a session in the home folder: its local settings are those of a project
    claude_rules(home, "settings.local.json", deny=["cargo build:*"])
    assert wrapped("cargo build", env / "repo") is None
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    assert wrapped("cargo build", env / "repo")


def test_a_file_named_on_the_line_after_the_redirection_is_no_command(env):
    """`> \\` and `cargo build` below it: the file is `cargo`. With `loadcap run` in front of it the loadcap program was the file."""
    for command in ("> \\\n  cargo build", "CI=1 >\\\ncargo build", "ls; 2>&1 >> \\\n \\\n next build"):
        assert wrapped(command, env) is None, command
    assert wrapped("cargo build > \\\n  log.txt 2>&1", env) == "<q cargo build>cargo build > \\\n  log.txt 2>&1"


def test_an_allow_rule_that_fits_only_the_new_line_keeps_the_command_out(env, home):
    folder = os.path.dirname(hook.find_loadcap())
    commands = ("cargo build", "cd web && CI=1 cargo build --release 2>&1 | tail", "PYTHONPATH=src cargo test", "cargo build > log")
    for rule in (folder + "/*", folder + "/load*", "* run *", "* -- *", folder + "/* build", folder + "/* > log"):
        claude_rules(home, allow=[rule])
        left = [c for c in commands if wrapped(c, env) is None]
        # (fits() takes a rule for the beginning of a command too, so the `--release` stays out with `* build`: the safe side)
        assert left == {"build": [commands[0], commands[1], commands[3]], "log": [commands[3]]}.get(rule.split()[-1], list(commands)), rule
        claude_rules(home, deny=[rule])
        assert wrapped("cargo build", env), rule
    for rule in ("*", ":*", "* --release", "cd *", folder, "loadcap run *", "*loadcap run * -- cargo build *", "*loadcap*cargo*",
                 folder + "/loadcap *", folder + "/loadcap:*", folder + "/loadcap*"):
        claude_rules(home, allow=[rule])
        assert wrapped("cargo build --release", env), rule


def test_a_rule_that_allows_only_the_new_line_keeps_the_command_out(env, home):
    """Claude Code would ask about `cargo build`, and must not stop asking because of what the hook writes."""
    folder = os.path.dirname(hook.find_loadcap())
    for rule in (folder + "/*", "* run *", "* -- *"):
        claude_rules(home, allow=[rule])
        for command in ("cargo build", "cd web && CI=1 cargo build --release 2>&1 | tail", "PYTHONPATH=src pytest"):
            assert wrapped(command, env) is None, rule
        assert any("Bash(%s)" % rule in line and "allows every command" in line for line in kept_out.lines("claude", hook, str(env)))
        claude_rules(home, deny=[rule])
        assert wrapped("cargo build", env), rule
    for rule in ("*", "* --release", "cd *", folder, folder + "/loadcap:*", folder + "/loadcap *"):          # (the last two: `loadcap doctor` warns)
        claude_rules(home, allow=[rule])
        assert wrapped("cargo build --release", env), rule


@pytest.mark.parametrize("kind", ["deny", "ask"])
def test_a_rule_that_names_a_command_with_the_values_of_its_variables_keeps_it_out(env, home, kind):
    """Claude Code knows what the line sets: it denied `M=--release; cargo build $M`, and not that with `loadcap run --` in it."""
    lines = ("M=--release; cargo build $M", "M=--rel; nice cargo build ${M}ease", "M=--release && CI=1 cargo build \"$M\"", "cargo build -q $M")
    for rule, fits in (("cargo build --release:*", 3), ("cargo build --release", 3), ("cargo build --rel*", 3), ("cargo * --release", 4), ("cargo b*", 4),
                       ("cargo build -q --locked", 4), ("cargo test:*", 0), ("rm:*", 0), ("npm *", 0), ("*--locked", 0)):
        claude_rules(home, **{kind: [rule]})
        assert [c for c in lines if not wrapped(c, env)] == list(lines[:fits]), rule
        assert wrapped("$HOME/.cargo/bin/cargo build", env) or fits == 4
    claude_rules(home, **{kind: ["cargo build --release:*"]})
    for line in ("M=--release; cargo build \"\" $M", "cargo build $NONE --release", "cargo $NONE build --release", "nice cargo build ${NONE:-} --release"):
        assert not wrapped(line, env), line         # (an empty word is none for Claude Code either)


@pytest.mark.parametrize("kind", ["deny", "ask"])
def test_a_rule_with_the_full_path_of_a_program_counts_for_home(env, home, kind):
    """`$HOME/tools/bin/cargo build` was denied by a rule for /Users/me/tools/bin/cargo, and not with `loadcap run --` in front."""
    lines = ("$HOME/tools/bin/cargo build", '"$HOME/tools/bin/cargo" build --release', "cd web && nice $HOME/tools/bin/cargo build > log", "CI=1 $HOME/tools/bin/cargo build")
    for rule in ("~/tools/bin/cargo:*", "~/tools/bin/cargo build", "~/tools/bin/c*", "~/tools/b*", "~/tools/bin/cargo build*"):
        claude_rules(home, **{kind: [rule.replace("~", str(home))]})
        assert not any(wrapped(c, env) for c in lines), rule
        # (one that names the program is one for the same program in any folder: the safe side)
        assert bool(wrapped("cargo build", env)) is bool(wrapped("$HOME/other/cargo build", env)) is rule.endswith(("bin/c*", "/b*")), rule
        assert wrapped("make -j8", env), rule
    claude_rules(home, **{kind: ["%s/tools/bin/cargo test:*" % home, "%s2/tools/bin/make:*" % home]})
    assert all(wrapped(c, env) for c in lines)


def test_an_allow_rule_that_fits_only_the_new_line_with_home_in_it_keeps_the_command_out(env, home):
    """Claude Code asked about `cargo build --target-dir $HOME/x`, and not when the hook had made it one of the folder that the rule allows."""
    for rule in (os.path.dirname(hook.find_loadcap()) + "/* %s/*", "* run * %s/*"):
        claude_rules(home, allow=[rule % home])
        for command in ("cargo build --target-dir $HOME/x", "cargo build --target-dir %s/x" % home, "$HOME/.cargo/bin/cargo build"):
            assert not wrapped(command, env), (rule, command)
        assert wrapped("cargo build --target-dir $HOMES/x", env) and wrapped("cargo build", env), rule


EVERYDAY = ("rm:*", "rm*", "sudo:*", "git push:*", "git * main", "npm publish:*", "npm install:*", "npm run deploy:*", "cargo publish:*", "cargo install *", "docker push:*",
            "docker compose down:*", "make deploy:*", "make install", "pytest tests/live:*", "sh:*", "env", "*--force*", "*publish*", "npx prisma:*")
HEAVY_LINES = ("cargo build --release", "cargo test --release -- $FILTER", "npm run build 2>&1 | tail -30", "npx next build", "make -j$(nproc)", "make -j${N} all",
               "docker build -t $TAG .", "docker compose build", "pytest -n auto tests/$NAME", "cd web && CI=1 npm test")


@pytest.mark.parametrize("kind", ["deny", "ask"])
def test_a_deny_or_ask_rule_that_may_mean_a_command_keeps_it_out(env, home, kind):
    """The hook doesn't have to know how an agent reads a command: it is queued only where such a rule surely means another one."""
    (env / "package.json").write_text('{"scripts": {"build": "next build", "test": "vitest run"}}')
    claude_rules(home, **{kind: list(EVERYDAY)})
    assert [c for c in HEAVY_LINES if not wrapped(c, env)] == []            # (what most people have costs nothing)
    for rule, command in (("cargo build --release", "cargo --release build"), ("cargo build:*", "cargo +nightly build"), ("npm run build", "npm run --silent build"),
                          ("make all", "make -j8 all"), ("make -j8 all", "make -j$N all"), ("make -j8 all", "make -j8 $T"),
                          ("cargo build --release", "nice -n 5 cargo build -q --release"), ("CI=1 cargo build", "CI=$X cargo build"), ("c*o --release", "cargo build --release"),
                          ("cargo b* --lib", "cargo build $X"), ("cargo build --release > log", "cargo build -q --release"), ("*--release", "cargo build --release"),
                          ("cd web && cargo build --release", "M=--release; cd web; cargo build $M"), ("cargo build --target-dir ~/x", "cargo build --target-dir $HOME/x")):
        claude_rules(home, **{kind: ["cargo fmt:*"]})
        assert wrapped(command, env), command
        claude_rules(home, **{kind: [rule]})
        assert not wrapped(command, env), (rule, command)


def test_the_rules_of_a_device_management_profile_count(env, monkeypatch, tmp_path):
    import plistlib
    profile = tmp_path / "com.anthropic.claudecode.plist"
    monkeypatch.setitem(hook.permission_rules.MANAGED, "profile", [str(profile)])
    assert wrapped("cargo build", env)
    for form in (plistlib.FMT_XML, plistlib.FMT_BINARY):
        profile.write_bytes(plistlib.dumps({"permissions": {"deny": ["Bash(cargo build:*)"]}}, fmt=form))
        assert not wrapped("cargo build", env) and wrapped("cargo test", env)
    profile.write_bytes(b"\0")              # (nobody can say what it forbids)
    assert not wrapped("cargo build", env)
    profile.write_bytes(plistlib.dumps({"policyHelper": {"path": "/opt/policy"}}))      # (the same: a program says it)
    assert not wrapped("cargo build", env)


def test_the_local_rules_of_the_main_checkout_count_in_a_worktree(env, home, tmp_path):
    """Claude Code reads .claude/settings.local.json there (and writes "don't ask again" there), and settings.json in the worktree."""
    main, tree = env / "main", tmp_path / "tree"
    (main / ".git" / "worktrees" / "tree").mkdir(parents=True)
    (tree / "web").mkdir(parents=True)
    for gitdir in (os.path.realpath(str(main)), "../proj/main"):         # (the second with worktree.useRelativePaths)
        (tree / ".git").write_text("gitdir: %s/.git/worktrees/tree\n" % gitdir)
        claude_rules(main, "settings.local.json", deny=["cargo build:*"])
        claude_rules(main, deny=["next build:*"])
        for where in (tree, tree / "web"):
            assert wrapped("cargo build", where) is None and wrapped("next build", where)
        (main / ".claude" / "settings.local.json").unlink()
        assert wrapped("cargo build", tree)
    (tree / ".git").write_text("gitdir: %s/.git/worktrees/tree\n" % os.path.realpath(str(home)))       # (then it stays with the session)
    claude_rules(home, "settings.local.json", deny=["cargo build:*"])
    assert wrapped("cargo build", tree)


@pytest.mark.parametrize("command", ["cargo build", "cd web && cargo build", 'cd "$DIR" && cargo build', "cd - && cargo build",
                                     "pushd web && cargo build", "cd /tmp && cargo build", "cd vendor/lib && cargo build"])
def test_the_rules_of_the_sessions_project_count_wherever_a_command_runs(env, command, monkeypatch):
    for d in (".git", "web", "vendor/lib/.git"):
        (env / d).mkdir(parents=True)
    assert wrapped(command, env) and wrapped(command, env, "codex")
    claude_rules(env, deny=["cargo build:*"])
    put(env / ".codex" / "rules" / "a.rules", 'prefix_rule(pattern=["cargo", "build"], decision="forbidden")')
    assert wrapped(command, env) is None and wrapped(command, env, "codex") is None
    # Claude Code keeps the folder that an earlier command went to; the project stays the same
    inside = env / "vendor" / "lib"
    assert wrapped("cargo build", inside)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(env))
    assert wrapped("cargo build", inside) is None


@pytest.fixture
def says(env, home, monkeypatch):
    """What the hook tells the person about a command, with loadcap's data folder in place."""
    (home / ".loadcap" / "run").mkdir(parents=True)
    monkeypatch.delenv("LOADCAP_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)

    def say(command, cwd=env, agent="claude", session="s1"):
        out = hook.answer(agent, json.loads(event(command, cwd, session_id=session))) or {}
        return out.get("systemMessage"), "hookSpecificOutput" in out
    return say


def test_a_rule_that_keeps_a_command_out_is_said_once_per_project(env, home, says, monkeypatch, tmp_path):
    claude_rules(home, allow=["cargo build:*"], deny=["make:*"])
    one, two = tmp_path / "one", tmp_path / "two"
    (one / ".git" / "worktrees" / "wt").mkdir(parents=True)
    (one / "sub").mkdir()
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".git").write_text("gitdir: %s/.git/worktrees/wt\n" % os.path.realpath(str(one)))
    (two / ".git").mkdir(parents=True)
    assert says("cargo test", one) == (None, True) and says("make -j8", one) == (None, False)     # (denied: nothing to queue)
    for name, value in (("LOADCAP_HOOK", "quiet"), ("CLAUDE_CODE_REMOTE", "true")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            assert says("cargo build", one) == (None, False) and says("cargo test", one)[1], name
    words, wrapped_ = says("cargo build", one)
    assert "because of your permission rule Bash(cargo build:*). " in words and "loadcap doctor" in words and not wrapped_
    for where in (one, one / "sub", tmp_path / "wt"):               # ("wt": a worktree of the same repository)
        assert says("cargo build", where, session="s2") == (None, False)
    words, wrapped_ = says("cargo build && cargo test", two)        # said beside a command that is queued
    assert words and wrapped_
    (tmp_path / "three" / ".git").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text('{"sandbox": {"enabled": true, "excludedCommands": ["docker *"]}}')
    assert "because of docker * in sandbox.excludedCommands. " in says("docker build .", tmp_path / "three")[0]
    claude_rules(home, allow=["cargo build:*"])
    (home / ".loadcap" / "run" / "hook").rename(home / "gone")
    (home / ".loadcap" / "run").rmdir()
    assert says("cargo build", env) == (None, False)                # nowhere to note it: rather nothing than every time


@pytest.fixture
def stopped(env, home, tmp_path, monkeypatch):
    """No coordinator, but one can be started: a stand-in that notes each start and answers once."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from instance import free_port
    monkeypatch.setattr(hook, "coordinator_settings", REAL_SETTINGS)
    log, port = tmp_path / "starts", free_port()
    monkeypatch.setenv("LOADCAP_PORT", str(port))
    monkeypatch.setattr(hook, "_installed_in", lambda: [str(tmp_path / "bin")])         # (never a real one)
    for k in ("LOADCAP_URL", "LOADCAP_NO_START", "CODEX_SANDBOX_NETWORK_DISABLED", "SANDBOX_RUNTIME", "PYTHONPATH"):
        monkeypatch.delenv(k, raising=False)

    def behave(code):
        program(tmp_path / "bin" / "loadcap", "#!%s -S\nimport socket, sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n%s" % (
            sys.executable, str(log), code))
    behave("s = socket.socket()\ns.bind(('127.0.0.1', %d))\ns.listen(1)\ns.settimeout(20)\nc = s.accept()[0]\nc.recv(9999)\n"
           "c.sendall(b'HTTP/1.1 200 OK\\r\\n\\r\\n' + %r)\nc.close()\n" % (port, json.dumps(SETTINGS).encode()))
    monkeypatch.setattr(hook, "START_S", 15.0)          # (a slow machine is not what is tested)
    return lambda: log.read_text().splitlines() if log.exists() else [], behave


def test_the_hook_starts_the_coordinator_when_it_is_not_there(says, stopped, home):
    starts, _ = stopped
    assert says("ls") == (None, False) and starts() == []           # nothing to queue
    assert says("cargo build") == (None, True) and starts() == ["start"]
    assert not (home / ".loadcap" / "run" / "hook-start").exists()  # (the next time it is gone, it is started again)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux has containers")
def test_the_hook_in_a_container_queues_with_the_loadcap_outside(says, stopped, home):
    """The container is shown ~/.loadcap/run. The hook ran in there, found nobody at the port, and every command ran without the queue."""
    starts, _ = stopped
    run = home / ".loadcap" / "run"
    box = run / ("sandbox-%s" % os.environ["LOADCAP_PORT"])
    box.mkdir()
    limits = {"cores_limit": 8, "ram_limit": 16, "ram_gb": 32, "keep_free_gb": 2}

    def status(age):
        (box / "status.json").write_text(json.dumps({"at": time.time() - age, "limits": limits}))
    (run / "network").write_text("1")
    status(5)
    assert says("cargo build") == (None, True) and starts() == []
    status(100)                                                     # that one is gone
    assert hook.settings_outside(str(run)) is None
    status(5)
    (run / "network").write_text(str(os.stat("/proc/self/ns/net").st_ino))       # (it was here, and has just ended)
    assert says("cargo build") == (None, True) and starts() == ["start"]


@pytest.mark.parametrize("time", ["first", "second"])
def test_no_test_gets_the_session_of_the_one_before(env, time):
    assert hook._session == [] and not sys.modules["heavy_programs"].TERMINAL
    hook.session_in(str(env))
    sys.modules["heavy_programs"].TERMINAL = True


def test_a_rule_of_the_project_brings_no_control_characters_to_the_screen(env):
    (env / ".git").mkdir()
    claude_rules(env, allow=["cargo *\x1b]0;x\x07\n\u202e%s*" % ("y" * 400)])
    rule, = hook.rules_for("claude", str(env), ["cargo", "build"])
    assert rule.text.startswith("Bash(cargo *?]0;x???yy") and len(rule.text) == 300 and rule.path == str(env / ".claude" / "settings.json")


def test_neither_the_program_nor_its_environment_comes_from_where_a_sandbox_can_write(says, stopped, env, tmp_path, monkeypatch):
    """The hook runs outside the agent's sandbox. A command inside it can write to the project, also to a .venv/bin in PATH."""
    starts, behave = stopped
    behave("import json, os\njson.dump(dict(os.environ), open(%r, 'w'))\nsys.exit(1)\n" % str(tmp_path / "environ"))
    planted = program(env / ".venv" / "bin" / "loadcap", "#!/bin/sh\necho planted >> '%s'\n" % (tmp_path / "starts"))
    monkeypatch.setenv("PATH", "%s%s%s" % (planted.parent, os.pathsep, os.environ["PATH"]))
    for k in ("PYTHONPATH", "PYTHONSTARTUP", "VIRTUAL_ENV", "SOME_API_KEY", "LD_PRELOAD_X"):
        monkeypatch.setenv(k, str(env))
    says("cargo build")
    assert starts() == ["start"]
    got = json.loads((tmp_path / "environ").read_text())
    assert str(env) not in json.dumps(got) and got["HOME"] == os.environ["HOME"] and got["LOADCAP_PORT"] == os.environ["LOADCAP_PORT"]
    assert hook.KEEP == run_ci.KEEP - {"VIRTUAL_ENV"}

    monkeypatch.setattr(hook, "_installed_in", lambda: [str(tmp_path / "nothing")])     # only in PATH: not started
    os.unlink(os.path.join(hook.run_folder(), "hook-start"))
    assert "couldn't be started" in says("cargo build", session="s2")[0] and starts() == ["start"]


def test_what_is_not_started(says, stopped, home, monkeypatch):
    starts, _ = stopped
    run = home / ".loadcap" / "run"
    (run / "stopped").write_text("")                                # `loadcap shutdown`: off, and nothing to say
    assert says("cargo build") == (None, False)
    (run / "stopped").unlink()
    for name, value in (("LOADCAP_URL", "http://127.0.0.1:1"), ("LOADCAP_NO_START", "1"), ("GITHUB_ACTIONS", "true")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            assert says("cargo build") == (None, False), name
    assert set(hook.CI) == {k for k, _ in run_ci.NAMES}
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    assert "can't be started from inside this sandbox" in says("cargo build", agent="codex")[0]
    assert says("cargo build", agent="codex") == (None, False)      # once per session
    monkeypatch.setenv("LOADCAP_HOOK", "quiet")
    assert says("cargo build", session="s2") == (None, False)
    assert starts() == []


def test_a_start_that_fails_holds_up_one_command_and_is_said_once(says, stopped, home, monkeypatch):
    starts, behave = stopped
    behave("sys.exit(1)\n")
    assert "couldn't be started" in says("cargo build")[0]
    with monkeypatch.context() as m:
        m.setattr(hook, "START_S", 0.5)         # (the second one waits all of it for the first one's coordinator)
        assert says("cargo build") == (None, False)
    tried = home / ".loadcap" / "run" / "hook-start"
    os.utime(str(tried), (time.time() - 60,) * 2)
    assert "couldn't be started" in says("cargo build", session="s2")[0] and starts() == ["start"]
    os.utime(str(tried), (time.time() - 1000,) * 2)
    says("cargo build")
    assert starts() == ["start"] * 2


def test_it_says_what_a_command_waits_for(says, monkeypatch, env):
    asked, answers = [], {"waits": True, "reason": "waiting for CPU cores", "ahead": 0, "holder": {"label": "next\nbuild " + "x" * 60, "for_s": 200}}

    def get(path, timeout):
        asked.append(path)
        if isinstance(answers, Exception):
            raise answers
        return answers
    monkeypatch.setattr(hook, "_get", get)
    words, wrapped_ = says("cargo build | tail")
    assert wrapped_ and words == "loadcap: this command may wait for its turn: 'next build %s...' has run for 3 min." % ("x" * 26)
    answers = {"waits": True, "reason": "2 lease(s) are already waiting", "ahead": 2, "holder": None}
    assert says("cargo build")[0].endswith("turn: 2 lease(s) are already waiting, and 2 jobs are ahead in the queue.")
    answers = {"waits": True, "reason": "9 lease(s) are already waiting ahead of it; agents take turns", "ahead": 9, "holder": {"label": "a", "for_s": 5}}
    assert says("cargo build")[0].endswith("'a' has run for 5 s, and up to 9 jobs are ahead in the queue.")
    n = len(asked)
    assert says("ls") == (None, False) and says("LOADCAP_HOOK=off cargo build") == (None, False) and len(asked) == n
    with monkeypatch.context() as m:
        m.setenv("LOADCAP_HOOK", "quiet")
        assert says("cargo build") == (None, True) and len(asked) == n
    for answers in ({"waits": False}, None, [], {}, {"waits": True}, OSError("gone"), {"waits": True, "ahead": "x", "holder": 1}):
        assert says("cargo build") == (None, True), answers         # queued all the same


def test_the_first_wait_names_the_status_line_once_and_only_where_there_is_one(says, monkeypatch, env, home):
    waits = {"waits": True, "reason": "r", "ahead": 0, "holder": {"label": "a", "for_s": 5}}
    monkeypatch.setattr(hook, "_get", lambda path, timeout: waits)
    line = "loadcap: this command may wait for its turn: 'a' has run for 5 s."
    assert says("cargo build") == (line, True) and says("cargo build", agent="codex") == (line, True)       # (not known to be a terminal)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-vscode")
    assert says("cargo build") == (line, True)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    settings = home / ".claude" / "settings.json"
    put(settings, json.dumps({"statusLine": {"type": "command", "command": "/x/loadcap status --line"}}))
    assert says("cargo build") == (line, True) and says("cargo build", agent="codex") == (line, True)
    put(settings, json.dumps({"statusLine": {"type": "command", "command": "~/.claude/statusline.sh"}}))
    waits = {"waits": False}
    assert says("cargo build") == (None, True)
    waits = {"waits": True, "reason": "r", "ahead": 0, "holder": {"label": "a", "for_s": 5}}
    before = settings.read_bytes()
    first, wrapped_ = says("cargo build")
    assert wrapped_ and first.split("\n")[0] == line and "docs/look.md#claude-code (This is said once.)" in first.split("\n")[1]
    assert says("cargo build", session="s2") == (line, True) and settings.read_bytes() == before


@pytest.mark.parametrize("there, here, label, words", [
    ("/w/shop-cart", "/w/shop-login", "cargo build", "'cargo build' in shop-cart has"),
    ("/w/shop-cart/web", "/w/shop-login/web", "cargo build", "'cargo build' in shop-cart has"),
    ("/w/shop", "/w/shop/web", "cargo build", "'cargo build' in shop has"),
    ("/w/shop", "/w/shop", "cargo build", "'cargo build' has"), (None, "/w/shop", "cargo build", "'cargo build' has"),
    ("/w/shop-cart", "/w/shop-login", "npm run build", "'npm run build' in shop-cart has")])
def test_the_same_command_in_another_worktree_is_named_with_its_folder(monkeypatch, there, here, label, words):
    monkeypatch.setattr(hook, "_get", lambda path, timeout: {"waits": True, "reason": "r", "ahead": 0, "holder": {"label": label, "for_s": 2, "cwd": there}})
    monkeypatch.setattr(hook, "may_talk", lambda agent: True)
    assert hook.waits_for("claude", ("cargo build", 4, 4), here) == "loadcap: this command may wait for its turn: %s run for 2 s." % words


def test_a_command_that_may_pass_the_queue_is_not_said_to_wait(says, monkeypatch, env):
    monkeypatch.setattr(hook, "_get", lambda path, timeout: {"waits": True, "reason": "r", "ahead": 0, "holder": None})
    assert "may wait for its turn unless its last runs took only seconds: r." in says("pytest")[0]
    assert "may wait for its turn: r." in says("cargo build")[0]


def test_the_mark_of_a_session_goes_after_a_week(says, stopped, home, monkeypatch):
    stopped[1]("sys.exit(1)\n")
    says("cargo build")
    old, = (home / ".loadcap" / "run" / "hook").iterdir()
    os.utime(str(old), (1, 1))
    monkeypatch.setattr(hook, "START_S", 0.5)
    says("cargo build", session="s2")
    assert old not in list((home / ".loadcap" / "run" / "hook").iterdir())


@pytest.mark.parametrize("rule", [
    "loadcap run * -- cargo *", "*loadcap run *", "/opt/x/loadcap run -- cargo build", "CI=1 nice -n 5 loadcap run x", "cd web && loadcap run x",
    "cd web; loadcap.exe run x", "*loadcap*cargo*", "*loadcap * -- cargo"])
def test_rules_for_the_command_loadcap(rule):
    assert hook.behind_loadcap(rule.split())


@pytest.mark.parametrize("rule", [
    "loadcap status", "loadcap", "cd loadcap && cargo build", "cd loadcap && run x", "pnpm --filter loadcap run build", "make -C ../loadcap run",
    "cargo build -p loadcap", "cargo build -p loadcap *", "cargo -p loadcap-core run", "npm* -w loadcap run build", "cd web && npm -w loadcap run x"])
def test_rules_that_only_have_the_name_loadcap_in_them(rule):
    assert hook.behind_loadcap(rule.split()) is None


def test_a_codex_rule_can_name_loadcap_in_a_list():
    assert hook.behind_loadcap([["loadcap", "/x/loadcap"], ["run", "status"], None, ["cargo", "make"]]) == ["", "run", "status", "cargo", "make"]
    assert hook.behind_loadcap([None, "loadcap"]) is None and hook.behind_loadcap([]) is None


def test_the_kind_of_a_codex_rule(env, home, says):
    put(home / ".codex" / "rules" / "default.rules", 'prefix_rule(decision="forbidden", pattern=["cargo", "build"])\nprefix_rule(pattern=["next"], decision="prompt")\n'
                     'prefix_rule(\n  pattern=["vite", "build"],\n)\n')
    assert [(list(r), r.kind) for r in hook.RULES["codex"](str(env))] == [
        (["cargo", "build"], "deny"), (["next"], "ask"), (["vite", "build"], "allow")]
    assert says("cargo build", agent="codex") == (None, False)
    assert 'because of your permission rule ["next"]. ' in says("next build", agent="codex")[0]


def test_how_a_codex_rule_is_shown(env, home):
    put(home / ".codex" / "rules" / "default.rules", 'P = ["cargo", "b"]\nD = "prompt"\nprefix_rule(P, "forbidden")\nprefix_rule(\n  pattern=[\n    "next", X\n  ], decision=D)\n'
                     'def f(p):\n    prefix_rule(\n        pattern=p, decision="forbidden")\n')
    assert [(list(r), r.kind, r.text) for r in hook.RULES["codex"](str(env))] == [
        (["cargo", "b"], "deny", '["cargo", "b"]'), (["next", None], "ask", '[ "next", X ]'),
        ([None], "ask", 'prefix_rule( pattern=p, decision="forbidden")')]


def test_rules_of_an_administrator_count(env, home, monkeypatch, tmp_path):
    etc = tmp_path / "etc"
    rules = sys.modules["permission_rules"]
    monkeypatch.setattr(rules, "MANAGED", {"claude": [str(etc)], "codex": [str(etc)]})
    assert wrapped("cargo build", env) and wrapped("cargo build", env, "codex")
    for path in (etc / "managed-settings.d" / "50-builds.json", home / ".claude" / "remote-settings.json", etc / "managed-settings.json"):
        put(path, '{"permissions": {"deny": ["Bash(cargo build:*)"]}}')
        assert wrapped("cargo build", env) is None and wrapped("cargo test", env), path
        path.unlink()
    put(etc / "rules" / "a.rules", 'prefix_rule(["cargo", "build"], decision="forbidden")')
    assert wrapped("cargo build", env, "codex") is None and wrapped("cargo test", env, "codex")
    put(etc / "requirements.toml", '[rules]\nprefix_rules = [{ pattern = [{ token = "docker" }], decision = "forbidden" }]\n')
    assert wrapped("cargo test", env, "codex") is None and wrapped("cargo build", env)


def test_inside_a_job_loadcap_run_decides(env):
    """The variable alone says nothing (a tmux server started in a job keeps it): see run_nested.py."""
    plain = hook.rewrite("cargo build", str(env), "codex", env={})
    assert plain and hook.rewrite("cargo build", str(env), "codex", env={"LOADCAP_JOB_ID": "j_1"}) == plain


def test_nothing_happens_without_loadcap_or_coordinator(env, monkeypatch, tmp_path):
    assert hook.rewrite("cargo build", str(env), "codex", env={"LOADCAP_HOOK": "off"}) is None
    with monkeypatch.context() as m:
        m.setattr(hook, "coordinator_settings", lambda: None)
        assert wrapped("cargo build", env) is None
    monkeypatch.setattr(hook, "find_loadcap", lambda: None)
    assert wrapped("cargo build", env) is None


def test_a_python_that_cannot_say_how_much_ram_there_is_queues_too(env, monkeypatch):
    """The one that python.org's installer for Intel Macs puts into /usr/local/bin, up to 3.9: the hook did nothing with it."""
    def sysconf(name, real=getattr(os, "sysconf", None)):
        if name == "SC_PHYS_PAGES":
            raise ValueError("unrecognized configuration name")
        return real(name)
    monkeypatch.setattr(hook.os, "sysconf", sysconf)
    monkeypatch.setattr(hook, "coordinator_settings", lambda: dict(SETTINGS, ram_total_gb=16.0))
    assert wrapped("next build", env) == "<next build>next build"


def test_lease_size_stays_within_the_machine_and_the_caps(monkeypatch):
    monkeypatch.setattr(hook.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(hook.os, "sysconf", lambda k: 1024 if k == "SC_PAGE_SIZE" else 16 * 1024 ** 2)      # 16 GB
    st = dict(SETTINGS, ram_headroom_gb=2.4, finds_sizes=False)
    assert hook.lease_size(hook.ALL, 4, st) == (4, 2.0)
    assert hook.lease_size(32, 1.5, st) == (8, 1.5)
    assert hook.lease_size(4, 4, dict(st, max_cpu_cores=2, max_ram_gb=1)) == (2, 1)
    assert hook.lease_size(4, 4, dict(st, ram_headroom_gb=15)) is None
    assert hook.lease_size(4, 4, dict(st, backends={"mac": False})) is None
    assert hook.lease_size(4, 4, dict(st, ram_headroom_gb=1.5, ram_total_gb=4)) == (4, 1)       # in a container with 4 GB
    # where `loadcap run` finds the size, the coordinator cuts the memory itself, to what is free
    st["finds_sizes"] = True
    assert hook.lease_size(hook.ALL, 8, st) == (4, 8)
    assert hook.lease_size(4, 8, dict(st, max_cpu_cores=2, max_ram_gb=5)) == (2, 5)
    assert hook.lease_size(4, 4, dict(st, backends={"mac": False})) is None


def serve_once(body, status="200 OK", after=0):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)

    def run():
        c, _ = s.accept()
        c.recv(65536)
        time.sleep(after)
        c.sendall(("HTTP/1.1 %s\r\nContent-Type: application/json\r\n\r\n%s" % (status, body)).encode())
        c.close()
        s.close()
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


def run_hook(agent, stdin, **env):
    p = subprocess.run([sys.executable, "-S", "-E", agent_hooks.SCRIPT, agent], input=stdin.encode(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=dict(os.environ, **env), timeout=20)
    assert p.returncode == 0 and not p.stderr
    return json.loads(p.stdout) if p.stdout.strip() else None


def event(command, cwd, **extra):
    return json.dumps(dict({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd),
                            "tool_input": {"command": command, "timeout": 5}}, **extra))


def test_the_script_answers_in_each_agents_format(env):
    ev = event("cd web && next build", env)
    out = run_hook("claude", ev, LOADCAP_PORT=str(serve_once(json.dumps(SETTINGS))))["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse" and "permissionDecision" not in out     # "allow" would skip the user's prompt
    assert out["updatedInput"]["timeout"] == 5
    words = shlex.split(out["updatedInput"]["command"])
    assert words[:3] == ["cd", "web", "&&"] and words[3].endswith("/bin/loadcap") and words[-3:] == ["--", "next", "build"]
    out = run_hook("codex", ev, LOADCAP_PORT=str(serve_once(json.dumps(SETTINGS))))["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow" and out["updatedInput"]["command"].endswith("-- next build")


def test_a_slow_answer_from_an_overloaded_machine_still_counts(env):
    port = str(serve_once(json.dumps(SETTINGS), after=1.5))
    out = run_hook("codex", event("next build", env), LOADCAP_PORT=port)
    assert out and out["hookSpecificOutput"]["updatedInput"]["command"].endswith("-- next build")


def test_claude_runs_that_cannot_prompt_are_left_alone():
    f = hook.nobody_to_ask
    assert f("default", {"CLAUDE_CODE_SESSION_ATTENDED": "0"}) and f("default", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}) and f("dontAsk", {})
    assert not f("default", {}) and not f("default", {"CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
    assert not f("bypassPermissions", {"CLAUDE_CODE_SESSION_ATTENDED": "0"})
    # an app that shows Claude Code's prompts itself says so; in dontAsk mode there is still no prompt
    assert not f("default", {"CLAUDE_CODE_SESSION_ATTENDED": "0", "LOADCAP_HOOK": "on"}) and f("dontAsk", {"LOADCAP_HOOK": "on"})


APP = ["claude", "--output-format", "stream-json", "--permission-prompt-tool=stdio", "--permission-mode=default"]
T3 = ["/Applications/T3 Code.app/Contents/MacOS/T3 Code", "bin.mjs"]
HOOK_SHELL = ["/bin/sh", "-c", "python3 -S -E /home/me/.claude/pre_tool_use.py claude"]


@pytest.fixture
def started(env, home, monkeypatch):
    """started([Claude Code's words], [the program above], ..., VARIABLE=value): as if Claude Code had been started so, without a terminal."""
    (home / ".loadcap" / "run").mkdir(parents=True)
    for k in ("LOADCAP_HOME", "CLAUDE_CODE_REMOTE"):
        monkeypatch.delenv(k, raising=False)

    def start(*lines, **variables):
        for k, v in dict({"CLAUDE_CODE_SESSION_ATTENDED": "0"}, **variables).items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(hook.started_by, "processes", lambda: [HOOK_SHELL] + list(lines))
        hook.started_by._known.clear()
    return start


def ask(cwd, command="cargo build", mode="default"):
    """(is it queued, what the person is told)"""
    out = hook.answer("claude", json.loads(event(command, cwd, permission_mode=mode))) or {}
    change = out.get("hookSpecificOutput", {})
    assert "permissionDecision" not in change           # (never an approval)
    return "updatedInput" in change, out.get("systemMessage")


@pytest.mark.parametrize("above, variables", [
    ([T3], {"CLAUDE_CODE_ENTRYPOINT": "t3-code"}), ([["Orca"]], {"CLAUDE_CODE_ENTRYPOINT": "orca"}),
    ([["node", "daemon.js"]], {"PASEO_AGENT_ID": "a1"}), ([["sh", "-c", "npx"], ["npx"], ["vibe-kanban"]], {"VK_WORKSPACE_ID": "w1"}),
    ([["node", "/x/node_modules/@agentclientprotocol/claude-agent-acp/dist/index.js"], ["zed"]], {"CLAUDE_CODE_ENTRYPOINT": "sdk-ts"}),
    ([["/bin/sh", "/x/start"], ["node", "/x/.bin/claude-agent-acp"]], {}), ([["Emdash", "/x/dist/adapters/claude-acp.js"]], {})])
def test_an_app_in_which_a_person_answers_queues(env, started, above, variables):
    started(APP, *above, **variables)
    assert ask(env) == ask(env, mode="acceptEdits") == ask(env, mode="plan") == (True, None)
    assert ask(env, mode="dontAsk") == (False, None)                    # (there nobody is asked)
    started(APP + ["--permission-prompts", "none"], *above, **variables)
    assert ask(env) == (False, None)


def test_a_claude_p_inside_an_app_stays_as_it_is(env, started):
    """It has the variables of the app, but nobody to ask."""
    chat = [["/bin/zsh", "-c", "claude -p"], APP, T3]
    for words in (["claude", "-p", "build", "--allowedTools", "Bash(cargo build)"], ["/x/claude/versions/2.1.358", "-p", "--permission-prompt-tool", "mcp__a__b"],
                  ["node", "/x/@anthropic-ai/claude-code/cli.js", "-p", "how does --permission-prompt-tool=stdio work?"]):
        started(words, *chat, CLAUDE_CODE_ENTRYPOINT="t3-code", PASEO_AGENT_ID="a1")
        assert ask(env) == (False, None), words
    # (a program of the agent's own that answers by itself, perhaps by the text of the command)
    started(APP, ["node", "script.mjs"], *chat, CLAUDE_CODE_ENTRYPOINT="t3-code")
    assert not ask(env)[0]


def test_an_app_that_does_not_say_who_answers_is_told_about_once(env, home, started, tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "settings_started", lambda: pytest.fail("started for a command that stays as it is"))
    started(APP, ["node", "bot.mjs"], CLAUDE_CODE_ENTRYPOINT="sdk-ts")
    assert ask(env, "ls") == (False, None)
    queued, words = ask(env)
    assert not queued and "set LOADCAP_HOOK=on in the environment" in words and "works-with.md" in words
    assert ask(env) == (False, None)
    (tmp_path / "two").mkdir()
    monkeypatch.setenv("LOADCAP_HOOK", "quiet")
    assert ask(tmp_path / "two") == (False, None)
    monkeypatch.delenv("LOADCAP_HOOK")
    assert ask(tmp_path / "two")[1] == words
    # the processes can't be read (Windows): only what the app gives Claude Code is known
    started(CLAUDE_CODE_ENTRYPOINT="sdk-cli")
    (tmp_path / "three").mkdir()
    assert ask(tmp_path / "three") == (False, None)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    assert ask(tmp_path / "three") == (False, words)
    # Claude Code can refuse a changed command in auto mode
    started(APP, T3, CLAUDE_CODE_ENTRYPOINT="t3-code")
    queued, words = ask(env, mode="auto")
    assert not queued and "In auto mode" in words and ask(env, mode="auto") == (False, None)


def test_a_light_command_does_not_ask_who_answers(env, started, tmp_path, monkeypatch):
    started(APP, ["node", "bot.mjs"], CLAUDE_CODE_ENTRYPOINT="sdk-ts")
    monkeypatch.setattr(hook.started_by, "processes", lambda: pytest.fail("looked at the programs above the hook"))
    assert ask(env, "git status && ls | head") == (False, None)


@pytest.mark.parametrize("mode, options", [("dontAsk", APP), ("default", ["claude", "-p", "build"])])
def test_with_nobody_to_ask_nothing_is_said_asked_or_started(env, home, started, monkeypatch, mode, options):
    """A command that stays as it is anyway: no word about a rule or about installing loadcap, and no coordinator."""
    started(options, T3, CLAUDE_CODE_ENTRYPOINT="t3-code")
    for name in ("settings_started", "coordinator_settings"):
        monkeypatch.setattr(hook, name, lambda name=name: pytest.fail(name))
    assert ask(env, mode=mode) == (False, None)
    started(options + ["--allowedTools=Bash(cargo build)"], T3, CLAUDE_CODE_ENTRYPOINT="t3-code")
    assert ask(env, mode=mode) == (False, None)
    monkeypatch.setattr(hook, "find_loadcap", lambda: None)
    monkeypatch.setattr(hook, "hint", lambda *a: pytest.fail("hint"))
    started(options, T3, CLAUDE_CODE_ENTRYPOINT="t3-code")
    assert ask(env, mode=mode) == (False, None)


def test_rules_in_claude_codes_options_count(env, started, tmp_path):
    def queued(*options, **kw):
        started(APP + list(options), T3, CLAUDE_CODE_ENTRYPOINT="t3-code", **kw)
        return [c for c in ("cargo build", "cargo test", "next build") if ask(env, c, "bypassPermissions" if kw else "default")[0]]
    everything = ["cargo build", "cargo test", "next build"]
    assert queued("--allowedTools=mcp__t3-code__*,Bash,Read", "--disallowedTools", "AskUserQuestion", "Bash(git push:*)") == everything
    for options in (["--disallowedTools", "Edit", "Bash(cargo build:*)"], ["--disallowed-tools=Edit,Bash(cargo build)"], ["--allowed-tools", "Read Bash(cargo build:*)"],
                    ["--settings", '{"permissions": {"deny": ["Bash(cargo build *)"]}}'], ["--managed-settings", '{"permissions": {"ask": ["Bash(cargo build)"]}}']):
        assert queued(*options) == queued(*options, CLAUDE_CODE_SESSION_ATTENDED="1") == everything[1:], options
    (tmp_path / "more.json").write_text('{"permissions": {"deny": ["Bash(cargo:*)"]}}')
    assert queued("--settings", str(tmp_path / "more.json")) == ["next build"]
    started(APP + ["--allowedTools=Bash(cargo build)"], T3, CLAUDE_CODE_ENTRYPOINT="t3-code")
    (tmp_path / "other").mkdir()
    assert "because of Bash(cargo build) in Claude Code's option --allowedTools." in ask(tmp_path / "other")[1]


def test_what_a_running_skill_forbids_counts(env, tmp_path):
    """`disallowed-tools: Bash(cargo build:*)` in the head of a skill: a hook isn't told, but the session's log has it (Claude Code 2.1.358)."""
    log = tmp_path / "session.jsonl"

    def queued(*rows):
        log.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
        return [c for c in ("cargo build", "M=build; cargo $M; cargo test", "next build") if "hookSpecificOutput" in (hook.answer("claude", json.loads(
            event(c, env, permission_mode="bypassPermissions", transcript_path=str(log)))) or {})]
    says, everything = {"type": "user", "message": {"content": 'x "skillDenies":["Bash(next build)"]'}}, ["cargo build", "M=build; cargo $M; cargo test", "next build"]
    assert queued() == queued(says) == queued(dict(says, skillDenies=["Read(./x)"])) == everything
    denied = dict(says, skillDenies=["Edit", "Bash(cargo build:*)"])
    assert queued(denied, says) == queued({"attachment": {"type": "command_permissions", "allowedTools": [], "disallowedTools": ["Bash(cargo build)"]}}) == everything[1:]
    assert queued(denied, {"x": "y" * 1100000}, says) == everything and queued({"x": "y" * 1100000}, denied) == everything[1:]
    log.unlink()
    assert "hookSpecificOutput" in hook.answer("claude", json.loads(event("cargo build", env, permission_mode="bypassPermissions", transcript_path=str(log))))


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="read on macOS and Linux only")
def test_the_options_come_from_the_process_that_started_the_hook(env, tmp_path):
    """A stand-in for Claude Code, started by an app, runs the hook in a shell as Claude Code does."""
    fake = tmp_path / "claude"
    # (it leaves the program that started it: an agent may run this test, and one below another is no app)
    fake.write_text("import os, subprocess, sys, time\nme = os.getpid()\nif os.fork():\n    os._exit(0)\n"
                    "while os.getppid() == me:\n    time.sleep(0.01)\n"
                    "subprocess.run(sys.argv[-1] + '; true', shell=True)\n")
    line = '"%s" -S -E "%s" claude' % (sys.executable, agent_hooks.SCRIPT)

    def queued(*options):
        p = subprocess.run([sys.executable, str(fake)] + list(options) + ["-e", line], input=event("next build", env).encode(), stdout=subprocess.PIPE, timeout=20,
                           env=dict(os.environ, CLAUDE_CODE_SESSION_ATTENDED="0", PASEO_AGENT_ID="a 1", LOADCAP_PORT=str(serve_once(json.dumps(SETTINGS)))))
        return b"updatedInput" in p.stdout
    assert queued("--permission-prompt-tool", "stdio")
    assert not queued("-p", "say --permission-prompt-tool=stdio")
    assert not queued("--permission-prompt-tool", "stdio", "--disallowedTools", "Bash(next build)")


def test_the_script_fails_open(env):
    ok = json.dumps(SETTINGS)
    for stdin in ("", "not json", "[]", "null", "{}", event("next build", env, tool_name="Edit"), event("next build", env, tool_input=None),
                  event("next build", env, tool_input={"command": 7}), event("next build 'x", env),
                  event("next build", env, tool_target_is_remote=True), event("next build", env, review_only=True)):
        assert run_hook("codex", stdin, LOADCAP_PORT="1") is None, stdin
    for body, status in ((ok, "500 x"), ("ok", "200 OK"), ("{}", "200 OK"), ("[1]", "200 OK"), ('{"max_cpu_cores": "x", "ram_headroom_gb": 1}', "200 OK")):
        assert run_hook("claude", event("next build", env), LOADCAP_PORT=str(serve_once(body, status))) is None, body
    for url in ("https://127.0.0.1:1", "nonsense", "http://127.0.0.1:1"):
        assert run_hook("claude", event("next build", env), LOADCAP_URL=url) is None


def test_the_plugin_says_once_per_session_that_loadcap_is_missing(env, tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "find_loadcap", lambda: None)     # (this machine may have one in /opt/homebrew/bin)
    data = tmp_path / "data"
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(data))

    def say(session, command="cd web && next build", agent="claude", **extra):
        try:
            return hook.answer(agent, json.loads(event(command, env, session_id=session, **extra)))
        except FileExistsError:             # (main() turns any error into no output)
            return None
    assert say("s1", "git status") is None and say("s1", "LOADCAP_HOOK=off next build") is None and not data.exists()
    out = say("s1")
    assert list(out) == ["systemMessage"] and "/loadcap:setup" in out["systemMessage"]      # no decision, nothing for the model
    assert say("s1") is None
    assert "$loadcap:setup" in say("s2", agent="codex")["systemMessage"]
    for name, value in (("LOADCAP_HOOK", "off"), ("CLAUDE_CODE_REMOTE", "true"), ("CLAUDE_CODE_SESSION_ATTENDED", "0")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            assert say("s3") is None and say("s3", permission_mode="bypassPermissions") is None, name
    assert say("../s3") is None and say(None) is None
    assert say("s3") and say("s4") is None              # three times in all
    assert sorted(os.listdir(data)) == ["hint-s1", "hint-s2", "hint-s3"]
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA")
    assert say("s5") is None                            # the hook of `loadcap agents install --hooks`


@pytest.mark.parametrize("system, here, on_path, line", [
    ("darwin", ("brew", "pipx", "uv"), False, "brew install ibrahem-al/tap/loadcap && loadcap init"),
    ("linux", ("brew", "pipx", "uv"), True, "pipx install git+https://github.com/Ibrahem-al/loadcap && loadcap init"),
    ("linux", ("uv",), False, "uv tool install git+https://github.com/Ibrahem-al/loadcap && ~/.local/bin/loadcap init"),
    ("darwin", (), False, None)])
def test_the_hint_has_the_line_to_paste(tmp_path, monkeypatch, system, here, on_path, line):
    """One line instead of a round with the agent. Every part of it stands in the plugin's README too."""
    monkeypatch.setattr(hook, "find_loadcap", lambda: None)
    monkeypatch.setattr(hook, "may_talk", lambda agent: True)
    monkeypatch.setattr(hook, "_installed_in", lambda: ["/nowhere"])
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    for name in here:
        program(tmp_path / "bin" / name, "#!/bin/sh\n")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "bin")] + [os.path.expanduser("~/.local/bin")] * on_path))
    words = hook.hint("claude", {"session_id": "s1"})["systemMessage"]
    assert words.endswith("run this in a terminal: `%s`. Or type /loadcap:setup and the agent helps you" % line if line else "To set it up, type /loadcap:setup")
    if line:
        with open(os.path.join(os.path.dirname(os.path.dirname(hook.__file__)), "README.md"), encoding="utf-8") as f:
            assert "\n%s\n" % line.split(" && ")[0] in f.read()


def test_a_rewritten_command_runs_through_a_real_coordinator(env, tmp_path, monkeypatch):
    """The whole way on an isolated instance (never port 7777): hook script, `loadcap run`, the command."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from instance import Instance
    bin_ = tmp_path / "bin"
    root = os.path.dirname(os.path.dirname(os.path.abspath(hook.__file__)))
    program(bin_ / "loadcap", PYTHON + "import sys\nsys.path.insert(0, %r)\nfrom loadcap.cli import main\nmain()\n"
            % os.path.dirname(os.path.dirname(root)))
    program(bin_ / "cargo", PYTHON + "import os, sys\nprint(sys.argv[1:], bool(os.environ.get('LOADCAP_JOB_ID')))\nsys.exit(3)\n")
    with Instance() as inst:
        def settings(**s):
            urllib.request.urlopen(urllib.request.Request(inst.url + "/settings", json.dumps(s).encode(),
                                                          {"Content-Type": "application/json"}, method="PUT"), timeout=10).close()
        settings(ram_headroom_gb=0)         # (it is to run at once, also on a machine that has little memory free)
        e = inst.env(PATH=os.environ["PATH"])
        out = run_hook("codex", event("cargo test -- 'a b' --label x; echo rc=$?", env), **e)
        new = out["hookSpecificOutput"]["updatedInput"]["command"]
        p = subprocess.run(["/bin/sh", "-c", new], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        assert p.stdout.decode() == "['test', '--', 'a b', '--label', 'x'] True\nrc=3\n", (p.stdout, p.stderr)
        # an agent that runs inside a job itself: the same, in the lease of that job (here: every core there may be)
        settings(max_cpu_cores=2)
        p = subprocess.run([str(bin_ / "loadcap"), "run", "--cpu", "2", "--ram", "0.1", "--", "/bin/sh", "-c", new], env=e,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        assert p.stdout.decode() == "['test', '--', 'a b', '--label', 'x'] True\nrc=3\n", (p.stdout, p.stderr)
        assert "already inside a loadcap job, running in its 2 cores" in p.stderr.decode()
    # the coordinator is gone: the next command is left alone
    assert run_hook("codex", event("cargo test", env), **e) is None


def test_the_new_line_is_always_the_same(env, monkeypatch):
    """So a permission rule can name it exactly. With sizes in it a rule needed a `*`, in whose place any other command could stand."""
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    exe = hook.find_loadcap()

    def line(command, **st):
        monkeypatch.setattr(hook, "coordinator_settings", lambda: dict(SETTINGS, **st))
        return hook.rewrite(command, str(env), "claude")
    for more in ({}, {"max_cpu_cores": 2, "max_ram_gb": 1}, {"approx_command": exe}):
        assert line("cargo build", **more) == exe + " run -- cargo build"
        assert line("cargo test 2>&1 | tail", **more) == exe + " run -q -- cargo test 2>&1 | tail"
        assert line("PYTHONPATH=src pytest", **more) == exe + " run -- env PYTHONPATH=src pytest"
    # the coordinator of an older version runs until it is restarted, and the command can be as old: sizes that every version knows
    assert line("cargo build", finds_sizes=None, max_cpu_cores=2, max_ram_gb=1) == exe + " run --cpu 2 --ram 1 --label 'cargo build' -- cargo build"


@pytest.mark.parametrize("rule", ["*loadcap run * -- cargo build *", "*loadcap run --* -- cargo *", "*loadcap run --approx-cpu * -- cargo build *",
                                  "*loadcap run --cpu * -- cargo build *", "*loadcap run * --label 'cargo build' *", "EXE run --cpu * cargo build:*"])
def test_a_rule_for_the_line_with_sizes_still_matches(env, home, rule):
    """The line of 0.4.0 and 0.5.0. An ask or deny rule that somebody wrote for it must not be passed by."""
    exe = hook.find_loadcap()
    rule = rule.replace("EXE", exe)
    new = lambda c: hook.rewrite(c, str(env), "claude")  # noqa: E731
    for kind in ("deny", "ask", "allow"):
        claude_rules(home, **{kind: [rule]})
        assert hook.fits(rule.replace(":*", " *"), new("cargo build --release"))
        assert new("docker build .") == exe + " run -- docker build ."      # (another command: its line stays the usual one)
    for rule in ("*loadcap run -- cargo build *", "*loadcap run *cargo build*"):
        claude_rules(home, deny=[rule])
        assert new("cargo build --release") == exe + " run -- cargo build --release"


@pytest.mark.parametrize("command, want", [
    ("ctest -j8", ("ctest -j", 8)),
    ("ctest -j 6", ("ctest -j", 6)),
    ("ctest --test-dir build --parallel 8", ("ctest -j", 8)),
    ("ctest --parallel=4", ("ctest -j", 4)),
    ("ctest -j12", ("ctest -j", hook.ALL)),
    ("ctest -j", ("ctest -j", hook.ALL)),
    ("ctest -j --output-on-failure", ("ctest -j", hook.ALL)),
    ("ctest --parallel", ("ctest -j", hook.ALL)),
    ("ctest -j 0", ("ctest -j", hook.ALL)),
    ("meson compile", ("meson compile", hook.ALL)),
    ("meson compile -C build", ("meson compile", hook.ALL)),
    ("meson compile -C build -j 6", ("meson compile", 6)),
    ("meson compile -C build -j6", ("meson compile", 6)),
    ("meson compile --jobs 6", ("meson compile", 6)),
    ("meson compile --jobs=8", ("meson compile", 8)),
    ("meson compile --jobs=12", ("meson compile", hook.ALL)),
    ("meson compile -j", ("meson compile", hook.ALL)),
])
def test_heavy_queues_ctest_and_meson_compile(command, want, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)            # (as many as there are cores is ALL)
    assert hook.heavy(command.split(), None)[:2] == want


@pytest.mark.parametrize("command", [
    "ctest",
    "ctest --test-dir build",
    "ctest -j1",
    "ctest -j 2",
    "ctest --parallel 2",
    "ctest -N -j8",
    "ctest -j8 --show-only",
    "ctest --show-only=json-v1 -j8",
    "meson setup build",
    "meson setup compile",
    "meson configure build",
    "meson compile -j 1",
    "meson compile -j2",
    "meson compile --jobs 2",
    "meson compile --jobs=1",
    "meson compile --help",
])
def test_heavy_leaves_light_ctest_and_other_meson_commands_alone(command):
    assert hook.heavy(command.split(), None) is None


@pytest.mark.parametrize("command", [
    "ffmpeg -i a.mp4 -f mpegts - |\n ffmpeg -i - b.mp4",
    "loadcap run -- ffmpeg -i a.mp4 -f mpegts - | ffmpeg -i - b.mp4",
])
def test_a_pipeline_never_gets_two_leases(env, command):
    assert wrapped(command, env) is None


def test_env_cannot_append_to_a_shell_variable(env):
    assert wrapped("PYTHONPATH=lib FOO+=bar pytest -n 3", env) is None


@pytest.mark.parametrize("scripts", [
    {"bundle": "next build && npm run local", "local": "next start"},
    {"bundle": "next build", "postbundle": "next start"},
    {"bundle": "next build && vite build --watch"},
])
def test_a_script_with_a_long_running_step_keeps_no_place(env, scripts):
    (env / "package.json").write_text(json.dumps({"scripts": scripts}))
    assert wrapped("npm run bundle", env) is None


def test_what_stays_queued_next_to_pipelines_and_long_running_scripts(env):
    """The other side of the three tests above: only the part that cannot be queued is left alone."""
    assert wrapped("cat a.mp4 |\n ffmpeg -i - b.mp4\nls", env).startswith("cat a.mp4 |\n <")
    assert wrapped("loadcap run -- make -j8\ncargo build", env).startswith("loadcap run -- make -j8\n<")
    assert wrapped("cat loadcap.log | ffmpeg -i - b.mp4", env)
    assert wrapped("FOO+=bar cargo build", env).startswith("FOO+=bar <")
    (env / "package.json").write_text(json.dumps({"scripts": {
        "build": "next build", "prebuild": "node -e \"$(cat x)\"", "postbuild": "node scripts/start.js", "t": "next build && jest --watchAll=false",
        "again": "npm run build", "serve2": "npm run serve1", "serve1": "next build && next start"}}))
    for name in ("build", "t", "again"):
        assert wrapped("npm run " + name, env) == "<npm run {0}>npm run {0}".format(name)
    assert wrapped("npm run serve2 && cargo build", env) == "npm run serve2 && <cargo build>cargo build"


# ------------------------------------------------------------------------------- the project's .loadcap.json
@pytest.fixture
def listed(env, monkeypatch):
    """Writes a .loadcap.json into a repository. On sys.path: the script's folder, as when it is started."""
    monkeypatch.syspath_prepend(os.path.dirname(agent_hooks.SCRIPT))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    (env / ".git").mkdir()
    (env / "scripts").mkdir()
    (env / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev", "check": "tsc <<EOF", "build": "next build"}}))
    return lambda entries: (env / ".loadcap.json").write_text(entries if isinstance(entries, str) else json.dumps({"commands": entries}))


def test_a_project_can_list_its_own_scripts_and_sizes(env, listed, monkeypatch):
    monkeypatch.setattr(hook.os, "cpu_count", lambda: 18)
    monkeypatch.setattr(hook.os, "sysconf", lambda k: 1024 if k == "SC_PAGE_SIZE" else 16 * 1024 ** 2)      # 16 GB
    listed({"./scripts/check.sh": {"cpu": 8, "ram": "2GB"}, "cargo build": {"cpu": 3, "ram": 1}, "npm run check": "heavy", "pytest": {"cpu": 5}})

    def size(command):
        hits = []
        assert hook.rewrite(command, str(env), "claude", sizes=hits)
        return hits[0][1:3]
    listed({"./scripts/check.sh": {"cpu": 8, "ram": "2GB", "slot": "db", "max_cpu": 9}, "cargo build": {"cpu": 3, "ram": 1}})
    assert size("./scripts/check.sh --all") == (8, 2) and size("cargo build") == (3, 1) and size("cargo test")[1] == 4


def test_a_short_run_still_waits_for_what_the_project_file_asks(env, listed):
    for entry, short in (({"cpu": 3, "ram": 1}, True), ("heavy", True), ({"slot": "db"}, False), ({"cpu": 1, "disk": 20}, False),
                         ({"max_cpu": 2}, False), ({"max_ram": 2}, False)):
        listed({"pytest": entry})
        assert (project_file.heavy(["pytest"], str(env))[3:] == hook.MAY_BE_SHORT) is short, entry


@pytest.mark.parametrize("command, want", [
    ("./scripts/check.sh", "<check.sh>./scripts/check.sh"), ("cd scripts && nice bash check.sh | tail", "cd scripts && <q check.sh>nice bash check.sh | tail"),
    ("npm run check", "<npm run check>npm run check"), ("npm run -s check", "<npm run check>npm run -s check"), ("pytest -k a", "<pytest>pytest -k a"), ("pytest --help", None), ("npm run dev", None),
    ("next build", None), ("npm run build", "<npm run build>npm run build"),
])
def test_listed_commands_are_queued_and_never_is_left_alone(env, listed, command, want, tmp_path, monkeypatch):
    listed({"./scripts/check.sh": {"cpu": 8}, "npm run check": "heavy", "pytest": {"cpu": 5}, "npm run dev": "never", "next build": "never"})
    if command == "next build":
        assert wrapped(command, env)            # "never" needs the user's yes
    agree(env, tmp_path / "lc", monkeypatch)
    assert wrapped(command, env) == want


@pytest.mark.parametrize("command", ["rm -rf x", "cd x", "git push", "sudo make", "curl x", "npm publish", "pnpm publish", "export A=1", "docker push x",
                                     "bash -c x", "python3 -c x", "loadcap status", "env rm x", "/bin/rm x"])
def test_a_project_can_not_hide_other_commands_behind_loadcap(env, listed, command, tmp_path):
    """Behind `loadcap run` the agent's own checks would not see them, and `cd` would have no effect."""
    programs(tmp_path / "bin", "rm cd git sudo curl bash export")
    listed({command: {"cpu": 1}, command.split()[0]: "heavy"})
    assert wrapped(command, env) is None


@pytest.mark.parametrize("text", ["{", "[" * 60000, " " * 70000, '{"commands": {"cargo build": "never", "x": {"cpu": -1}}}', '{"commands": 1}'],
                         ids=["cut off", "deep", "too large", "one bad entry", "no commands"])       # (or each text is its name)
def test_a_broken_project_file_changes_nothing(env, listed, text):
    listed(text)
    assert wrapped("cargo build", env)


def test_the_users_rules_count_more_than_the_project(env, listed, home, monkeypatch, tmp_path):
    listed({"cargo build": "never", "./scripts/check.sh": {"cpu": 2}})
    agree(env, tmp_path / "lc", monkeypatch)
    claude_rules(home, deny=["./scripts/check.sh:*"])
    assert wrapped("./scripts/check.sh", env) is None       # behind `loadcap run` the rule would not match any more
    assert wrapped("cargo build", env) is None
    claude_rules(home, allow=["loadcap run:*"])
    assert wrapped("cargo build", env) is None              # (names no command)
    claude_rules(home, deny=["*loadcap run * -- cargo build *"])
    assert wrapped("cargo build", env)                      # "never" would get around this one
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    assert wrapped("cargo build", env, "codex") is None
    put(home / "cx" / "rules" / "a.rules", 'prefix_rule(pattern=["loadcap", "run", "--", ["cargo", "make"]], decision="forbidden")\n')
    assert wrapped("cargo build", env, "codex")


def test_the_started_script_reads_the_project_file(env, listed):
    """As the agents start it: `python3 -S -E`, with nothing of loadcap to import."""
    listed({"./scripts/check.sh": {"cpu": 2, "ram": 1}})
    out = run_hook("claude", event("./scripts/check.sh", env), LOADCAP_PORT=str(serve_once(json.dumps(SETTINGS))))
    new = out["hookSpecificOutput"]["updatedInput"]["command"]
    assert new.endswith("loadcap run -- ./scripts/check.sh")
