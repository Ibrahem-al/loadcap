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

from loadcap import agent_hooks

spec = importlib.util.spec_from_file_location("loadcap_pre_tool_use", agent_hooks.SCRIPT)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

SETTINGS = {"backends": {"mac": True}, "max_cpu_cores": 0, "max_ram_gb": 0, "ram_headroom_gb": 0.1}


@pytest.fixture
def env(tmp_path, home, monkeypatch):
    """A PATH with fake tools and a fake loadcap, no permission rules, and a coordinator that answers."""
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "LOADCAP_JOB_ID", "LOADCAP_HOOK", "CLAUDE_CODE_SESSION_ATTENDED",
              "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.delenv(k, raising=False)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for n in ("loadcap", "next", "vite", "npx", "npm", "yarn", "pnpm", "cargo", "make", "pytest", "python3", "uv", "ffmpeg", "docker",
              "timeout", "gradle", "xcodebuild", "playwright", "go", "env", "nice", "nohup"):
        (bin_ / n).write_text("#!/bin/sh\n")
        (bin_ / n).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_))
    monkeypatch.setattr(hook, "coordinator_settings", lambda: dict(SETTINGS))
    proj = tmp_path / "proj"
    proj.mkdir()
    return proj


def wrapped(command, cwd, agent="claude"):
    """The rewritten command with every inserted prefix shortened to «label», or None."""
    try:
        new = hook.rewrite(command, str(cwd), agent)
    except (hook.Unsure, ValueError, IndexError):
        return None
    return new and re.sub(r"\S*/bin/loadcap run (-q )?--cpu \d+ --ram [\d.]+ --label ('[^']*'|\S+) -- ",
                          lambda m: "<%s%s>" % ("q " if m.group(1) else "", m.group(2).strip("'")), new)


@pytest.mark.parametrize("command, label", [
    ("next build", "next build"), ("npx next build", "next build"), ("npx -y playwright@latest test", "playwright test"),
    ("yarn vite build --mode staging", "vite build"), ("pnpm exec vite build", "vite build"),
    ("cargo build --release", "cargo build"), ("cargo +nightly t", "cargo test"), ("cargo nextest run", "cargo nextest"),
    ("cargo test -- --help", "cargo test"),
    ("go test ./...", "go test"), ("xcodebuild -scheme App build", "xcodebuild build"), ("./gradlew :app:assembleDebug", "gradle assembleDebug"),
    ("pytest -n 4 tests", "pytest -n"), ("pytest -nauto", "pytest -n"), ("python3 -m pytest -n auto", "pytest -n"),
    ("uv run --frozen pytest -n 8", "pytest -n"),
    ("playwright test", "playwright test"), ("ffmpeg -i a.mov -c:v libx264 out.mp4", "ffmpeg"),
    ("docker build -t x .", "docker build"), ("docker compose build web", "docker compose build"), ("docker buildx build .", "docker buildx build"),
    ("make -j8", "make -j"), ("make -j", "make -j"), ("make -C sub -j $(nproc) all", "make -j"), ("timeout 600 cargo build", "cargo build"),
    ("nice -n 10 make -j 8", "make -j"),
])
def test_heavy_commands_get_a_prefix_and_nothing_else_changes(env, command, label):
    assert wrapped(command, env) == "<%s>%s" % (label, command)


@pytest.mark.parametrize("command", [
    "ls -la", "git status", "cargo --version", "cargo fmt", "cargo run", "next dev", "vite", "vite build --watch", "npx next dev",
    "pytest", "pytest tests/unit", "pytest -n 0", "pytest -n 1", "make", "make -j1", "make -n -j8", "docker ps", "docker run x", "docker compose up",
    "ffmpeg -version", "gradle tasks", "gradle --stop", "gradle buildEnvironment", "xcodebuild -list", "go build", "echo cargo build",
    "grep -r 'next build' .", "echo 'cargo build && make -j8'", "npm install", "playwright test --ui", "npm run missing", "sudo make -j8",
    "bash -c 'cargo build'", "xargs ffmpeg -i x y",
])
def test_other_commands_are_left_alone(env, command):
    assert wrapped(command, env) is None


@pytest.mark.parametrize("command, want", [
    ("cd web && next build", "cd web && <next build>next build"),
    ("cargo build 2>&1 | tail -20", "<q cargo build>cargo build 2>&1 | tail -20"),
    ("cargo build > out.log 2>&1", "<q cargo build>cargo build > out.log 2>&1"),
    ("cat in | ffmpeg -i - out.mp4", "cat in | <q ffmpeg>ffmpeg -i - out.mp4"),
    ("set -e; cargo build && cargo test || echo no", "set -e; <cargo build>cargo build && <cargo test>cargo test || echo no"),
    ("# build it\ncargo build \\\n  --release\necho done", "# build it\n<cargo build>cargo build \\\n  --release\necho done"),
    ("RUST_LOG=info CI=1 cargo test 'a b' \"$X\" it\\'s", "RUST_LOG=info CI=1 <cargo test>cargo test 'a b' \"$X\" it\\'s"),
    ("PYTHONPATH=src pytest -n 4", "<pytest -n>env PYTHONPATH=src pytest -n 4"),
    ("time cargo build", "time <cargo build>cargo build"),
    ("loadcap run -- cargo build && cargo test", "loadcap run -- cargo build && <cargo test>cargo test"),
    ("source .venv/bin/activate && py.test -n 4", "source .venv/bin/activate && <pytest -n>py.test -n 4"),
])
def test_compound_commands(env, command, want):
    assert wrapped(command, env) == want


@pytest.mark.parametrize("command", [
    "loadcap run -- cargo build", "/opt/x/loadcap run --cpu 4 -- next build", "nohup loadcap run -- cargo build",
    "cargo build &", "cargo build & wait", "(cd web && next build)", "{ cargo build; }", "if true; then cargo build; fi",
    "for i in 1 2; do cargo build; done", "while cargo build; do :; done", "cargo build <<EOF\nx\nEOF", "cargo build <<< x",
    "echo $(cargo build)", "echo `cargo build`", "cargo build $(echo `x`)", "diff <(cargo build) x", "f() { cargo build; }", "! cargo build",
    "cargo build 3>x", "exec cargo build", "alias cargo=x; cargo build", "cargo build 'unclosed", 'cargo build "unclosed', "cargo build \\",
    "[[ -f x ]] && cargo build", "$CARGO build", "cargo build > ", "echo $'a' && cargo build", "case x in x) cargo build;; esac",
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
    for c in ("npm run dev", "npm test", "npm run loop", "npm run wrapped", "npm run build --workspace=x", "npm run build -- --watch",
              'cd "$D" && npm run build', "cd .. && npm run build", "npm build"):
        assert wrapped(c, web) is None, c


def test_the_shell_runs_the_same_command_after_the_rewrite(env, tmp_path):
    """Run original and rewritten text in a real shell, with a loadcap that only runs what follows `--`."""
    real = tmp_path / "bin"
    (real / "loadcap").write_text('#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done; shift\necho wrapped >>"$FLAG"; exec "$@"\n')
    for n in ("cargo", "pytest", "ffmpeg"):
        (real / n).write_text('#!%s -S\nimport os, sys\nprint([os.path.basename(sys.argv[0])] + sys.argv[1:], os.environ.get("A"), '
                              'os.environ.get("PYTHONPATH"))\nsys.exit(3)\n' % sys.executable)
    (real / "env").unlink()
    os.symlink("/usr/bin/env", str(real / "env"))
    for command in ("""A='x  y' cargo build "$HOME" 'it'"'"'s' a\\ b '*' "q\\"q" \\$X -- --label z""", "PYTHONPATH='s p' pytest -n 4 -k 'a or b'",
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


def test_commands_with_a_permission_rule_are_left_alone(env, home, monkeypatch):
    (home / ".claude").mkdir()
    settings = home / ".claude" / "settings.json"
    def rules(**kw): settings.write_text(json.dumps({"permissions": kw}))
    for kw in ({"deny": ["Bash(cargo build:*)"]}, {"ask": ["Bash(cargo *)"]}, {"allow": ["Bash(cargo build)"]}, {"deny": ["Bash(*cargo*)"]}):
        rules(**kw)
        assert wrapped("cargo build", env) is None, kw
        assert wrapped("next build", env), kw
    rules(allow=["Bash", "Bash(*)", "Bash(cargo fmt:*)", "Read(cargo)", "Bash(*loadcap run * -- cargo build *)"])
    assert wrapped("cargo build", env)
    settings.unlink()
    (env / ".claude").mkdir()
    (env / ".claude" / "settings.local.json").write_text('{"permissions": {"deny": ["Bash(npx next:*)"]}}')
    assert wrapped("npx next build", env) is None and wrapped("next build", env)

    codex = home / "cx"
    (codex / "rules").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex))
    (codex / "rules" / "default.rules").write_text('prefix_rule(pattern=["cargo", ["build", "test"]], decision="allow")\n'
                                                   'prefix_rule(\n  pattern = ["docker", "ps"],\n  decision = "forbidden",\n)\n')
    assert wrapped("cargo build", env, "codex") is None
    assert wrapped("cargo clippy", env, "codex") and wrapped("docker build .", env, "codex")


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


def test_lease_size_stays_within_the_machine_and_the_caps(monkeypatch):
    monkeypatch.setattr(hook.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(hook.os, "sysconf", lambda k: 1024 if k == "SC_PAGE_SIZE" else 16 * 1024 ** 2)      # 16 GB
    st = dict(SETTINGS, ram_headroom_gb=2.4)
    assert hook.lease_size(hook.ALL, 4, st) == (4, 2.0)
    assert hook.lease_size(32, 1.5, st) == (8, 1.5)
    assert hook.lease_size(4, 4, dict(st, max_cpu_cores=2, max_ram_gb=1)) == (2, 1)
    assert hook.lease_size(4, 4, dict(st, ram_headroom_gb=15)) is None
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


def test_a_rewritten_command_runs_through_a_real_coordinator(env, tmp_path, monkeypatch):
    """The whole way on an isolated instance (never port 7777): hook script, `loadcap run`, the command."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from instance import Instance
    bin_ = tmp_path / "bin"
    root = os.path.dirname(os.path.dirname(os.path.abspath(hook.__file__)))
    (bin_ / "loadcap").write_text("#!%s\nimport sys\nsys.path.insert(0, %r)\nfrom loadcap.cli import main\nmain()\n"
                                  % (sys.executable, os.path.dirname(os.path.dirname(root))))
    (bin_ / "cargo").write_text("#!%s\nimport os, sys\nprint(sys.argv[1:], bool(os.environ.get('LOADCAP_JOB_ID')))\nsys.exit(3)\n"
                                % sys.executable)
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


def test_estimates_are_marked_only_for_the_loadcap_the_coordinator_names(env, tmp_path, monkeypatch):
    """A loadcap that does not know --approx-cpu would not run the user's command at all."""
    exe = tmp_path / "bin" / "loadcap"
    real = tmp_path / "Cellar" / "libexec" / "bin" / "loadcap"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    exe.unlink()
    exe.symlink_to(real)                    # as Homebrew, pipx and uv do it
    monkeypatch.delenv("PYTHONPATH", raising=False)

    def options(**extra):
        monkeypatch.setattr(hook, "coordinator_settings", lambda: dict(SETTINGS, **extra))
        words = shlex.split(hook.rewrite("cargo build", str(env), "claude"))
        return [w for w in words[:words.index("--")] if w.startswith("--")]
    plain = ["--cpu", "--ram", "--label"]
    own = os.path.realpath(str(real))
    assert options(approx_command=own) == ["--approx-cpu", "--approx-ram", "--label"]
    for other in (None, 7, "", own + "2", str(exe), os.path.dirname(own)):
        assert options(approx_command=other) == plain, other
    assert options() == plain               # an older coordinator
    monkeypatch.setenv("PYTHONPATH", "/some/older/clone")
    assert options(approx_command=own) == plain


@pytest.mark.parametrize("command, want", [
    ("nice -10 cargo build", ("cargo build", hook.ALL, 4)),
    ("nice -n 10 cargo build", ("cargo build", hook.ALL, 4)),
    ("nice -n10 cargo build", ("cargo build", hook.ALL, 4)),
    ("nice --adjustment=10 cargo build", ("cargo build", hook.ALL, 4)),
    ("env -u CI cargo build", ("cargo build", hook.ALL, 4)),
    ("env --unset=CI FOO=1 cargo build", ("cargo build", hook.ALL, 4)),
    ("env -i -u CI cargo build", ("cargo build", hook.ALL, 4)),
    ("caffeinate -i cargo build", ("cargo build", hook.ALL, 4)),
    ("caffeinate -di cargo build", ("cargo build", hook.ALL, 4)),
    ("caffeinate -i -t 60 cargo build", ("cargo build", hook.ALL, 4)),
    ("cross-env NODE_ENV=production webpack", ("webpack", 4, 4)),
    ("npx cross-env NODE_ENV=production webpack", ("webpack", 4, 4)),
    ("npx -y cross-env@7 NODE_ENV=production webpack", ("webpack", 4, 4)),
])
def test_heavy_unwraps_cross_env_caffeinate_env_options_and_nice_shorthand(command, want):
    assert hook.heavy(command.split(), None) == want


@pytest.mark.parametrize("command", [
    "env",
    "env -i",
    "env -u CI",
    "env CI=1",
    "env -Z cargo build",
    "env --unset-extra cargo build",
    "env -C /tmp cargo build",
    "caffeinate",
    "caffeinate -t 60",
    "caffeinate -z cargo build",
    "caffeinate -iz cargo build",
    "nice -10",
    "nice -x cargo build",
    "cross-env NODE_ENV=production",
    "cross-env -x NODE_ENV=production webpack",
    "sudo make -j8",
])
def test_heavy_leaves_unknown_options_and_bare_wrappers_alone(command):
    assert hook.heavy(command.split(), None) is None


def test_package_scripts_with_cross_env_are_queued(env):
    (env / "web").mkdir()
    (env / "web" / "package.json").write_text(json.dumps({"scripts": {
        "build": "cross-env NODE_ENV=production webpack",
        "build-npx": "npx cross-env NODE_ENV=production next build",
        "dev": "cross-env NODE_ENV=development next dev",
    }}))
    web = env / "web"
    assert wrapped("npm run build", web) == "<npm run build>npm run build"
    assert wrapped("npm run build-npx", web) == "<npm run build-npx>npm run build-npx"
    assert wrapped("npm run dev", web) is None


@pytest.mark.parametrize("command, want", [
    ("ctest -j8", ("ctest -j", 8, 4)),
    ("ctest -j 6", ("ctest -j", 6, 3)),
    ("ctest --test-dir build --parallel 8", ("ctest -j", 8, 4)),
    ("ctest --parallel=4", ("ctest -j", 4, 2)),
    ("ctest -j", ("ctest -j", hook.ALL, 4)),
    ("ctest -j --output-on-failure", ("ctest -j", hook.ALL, 4)),
    ("ctest --parallel", ("ctest -j", hook.ALL, 4)),
    ("meson compile", ("meson compile", hook.ALL, 4)),
    ("meson compile -C build", ("meson compile", hook.ALL, 4)),
    ("meson compile -C build -j 6", ("meson compile", 6, 3)),
    ("meson compile -C build -j6", ("meson compile", 6, 3)),
    ("meson compile --jobs 6", ("meson compile", 6, 3)),
    ("meson compile --jobs=8", ("meson compile", 8, 4)),
    ("meson compile -j", ("meson compile", hook.ALL, 4)),
])
def test_heavy_queues_ctest_and_meson_compile(command, want):
    assert hook.heavy(command.split(), None) == want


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
    "meson test -C build",
    "meson compile -j 1",
    "meson compile -j2",
    "meson compile --jobs 2",
    "meson compile --jobs=1",
    "meson compile --help",
])
def test_heavy_leaves_light_ctest_and_other_meson_commands_alone(command):
    assert hook.heavy(command.split(), None) is None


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
    assert wrapped("npm run with-missing", vue) == "<npm run with-missing>npm run with-missing"
    assert hook.heavy("npm run build".split(), str(vue)) == ("npm run build", 4, 4)
    assert hook.heavy("npm run all-glob".split(), str(vue)) == ("npm run all-glob", hook.ALL, 4)
    assert hook.heavy("npm run all-deep".split(), str(vue)) == ("npm run all-deep", hook.ALL, 4)
    assert hook.heavy(["run-p", "type-check", "build-only {@}", "--"], str(vue)) == ("run-p", 4, 4)
    assert hook.heavy("npx run-p build:*".split(), str(vue)) == ("run-p", hook.ALL, 4)
    for c in ("npm run dev", "npm run only-missing", "npm run loop"):
        assert wrapped(c, vue) is None, c
