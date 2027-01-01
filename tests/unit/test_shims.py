"""`loadcap shims` (loadcap/shims.py) and the programs it writes (shim.sh, agents/hooks/shim.py)."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from instance import Instance, clean_env, free_port  # noqa: E402

from loadcap import shims, system  # noqa: E402

pytestmark = pytest.mark.skipif(system.WINDOWS, reason="refused on Windows (test_unsupported.py)")
if not system.WINDOWS:
    sys.path.insert(0, shims.HOOKS)
    import pre_tool_use as hook
    import shim
    sys.path.remove(shims.HOOKS)

SYSTEM = "/usr/bin:/bin:/usr/sbin:/sbin"
TELL = '#!/bin/sh\necho "real job=${LOADCAP_JOB_ID:+yes}" "$@"\n'


class Place(object):
    """A folder with stand-ins for the real programs, and shims for them."""

    def __init__(self, tmp, monkeypatch, env):
        self.bin, self.tmp = tmp / "bin", tmp
        self.bin.mkdir()
        self.env = dict(env, LOADCAP_HOME=str(tmp / "home with space"))
        for k in ("LOADCAP_SHIM", "LOADCAP_SHIMS", "LOADCAP_RUN", "MAKEFLAGS", "CARGO_MAKEFLAGS", "PYTHONPATH", "LOADCAP_MAX_WAIT"):
            self.env.pop(k, None)
        monkeypatch.setenv("LOADCAP_HOME", self.env["LOADCAP_HOME"])
        self.shims = shims.folder()
        monkeypatch.setenv("PATH", "%s:%s" % (self.bin, SYSTEM))
        self.env["PATH"] = "%s:%s:%s" % (self.shims, self.bin, SYSTEM)
        # the `loadcap` that the shim finds: this checkout
        self.program("loadcap", "#!/bin/sh\nPYTHONPATH='%s' exec '%s' -m loadcap \"$@\"\n" % (ROOT, sys.executable))

    def program(self, name, text=TELL, where=None):
        p = (where or self.bin) / name
        p.write_text(text)
        p.chmod(0o755)
        return str(p)

    def add(self, *names, **kw):
        for n in names:
            self.program(n, kw.get("text", TELL))
        assert shims.add(names) == 0

    def run(self, *cmd, **kw):
        env = dict(self.env, **kw.pop("env", {}))
        kw.setdefault("stdin", subprocess.DEVNULL)
        return subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                              cwd=str(self.tmp), timeout=60, **kw)


@pytest.fixture
def place(tmp_path, monkeypatch):
    """Without a coordinator."""
    return Place(tmp_path, monkeypatch, clean_env(LOADCAP_PORT=str(free_port())))


@pytest.fixture(scope="module")
def coordinator():
    with Instance() as inst:
        subprocess.run([sys.executable, "-c", "import json, sys, urllib.request as u; u.urlopen(u.Request(sys.argv[1], sys.argv[2].encode(), "
                        "{'Content-Type': 'application/json'}, method='PUT'))", inst.url + "/settings",
                        json.dumps({"ram_headroom_gb": 0, "throttle_agent_children": False})], check=True)
        yield inst


@pytest.fixture
def queue(tmp_path, monkeypatch, coordinator):
    return Place(tmp_path, monkeypatch, {k: v for k, v in coordinator.env().items() if k != "LOADCAP_URL"})


def asks(place, *cmd, **env):
    """Does the shim start Python for this call? (A stand-in for Python says so on the real program's behalf.)"""
    path, spy = os.path.join(place.shims, cmd[0]), str(place.tmp / "spy")
    with open(path) as f:
        text = f.read()
    if spy not in text:
        python = "%s -S -E %s" % tuple(shims.shlex.quote(shims.service.stable_path(p)) for p in (sys.executable, shims.SCRIPT))
        assert text.count(python) == 1
        place.program("spy", "#!/bin/sh\necho echo; echo asked\n", place.tmp)
        with open(path, "w") as f:
            f.write(text.replace(python, spy))
    return place.run(*cmd, env=env).stdout.startswith("asked")


HEAVY = ["cargo +nightly --locked b", "cargo test -- --help", "cargo nextest run", "go test -race ./...", "swift build", "dotnet publish",
         "flutter test", "xcodebuild", "xcodebuild -scheme A build", "ninja", "ninja -C out", "cmake --build out", "make -j8", "make -j 8 all",
         "gmake --jobs=8", "scons -Qj8", "gradle :app:assembleDebug", "mvn -q verify", "bazel build //...", "bazelisk test //a", "pytest", "pytest -n auto",
         "pytest -n4", "uv run pytest -n 4", "docker build .", "docker buildx bake", "docker compose build", "podman build .",
         "docker-compose build", "ffmpeg -i a b", "HandBrakeCLI -o b -i a", "blender -b a", "npx next build", "npx -y playwright test",
         "npm run build", "npm test", "npm exec -- next build", "pnpm build", "yarn build", "yarn next build", "bun run build",
         "bun x next build", "make -j8 -w", "docker compose -f a.yml build", "flutter build apk --debug", "bun test", "bun --filter web build",
         "pnpm -r build", "npm run build -w web", "bun types",
         "make -kj8", "golangci-lint run", "gotestsum", "ctest -j8", "meson compile", "buck2 build //...", "cmake --workflow --preset ci", "cargo d", "cargo tauri build", "mvnd verify", "sbt clean test", "sbt clean;test;coverageReport", "gradle jvmTest", "gradle bootJar", "gradle nativeCompile", "gradle :shared:linkDebugFrameworkIosArm64", "gradle jsBrowserDistribution",
         "gradle jsBrowserProductionWebpack", "gradle publishToMavenLocal", "mvn native:compile", "dart test", "fvm flutter test", "uvx pytest", "coverage run -m pytest", "maturin build", "bundle exec rspec",
         "rspec", "rails test", "rails test:system", "rake spec", "rake parallel:spec", "php vendor/bin/phpstan analyse", "php artisan test --parallel",
         "docker compose up -d --build", "mix compile", "mix precommit", "mix do compile + test", "dune build", "zig build"]


def test_no_heavy_call_is_taken_for_a_light_one(place):
    (place.tmp / "package.json").write_text(json.dumps({"scripts": {"build": "next build", "test": "playwright test", "types": "tsc -b"}, "workspaces": ["web"]}))
    (place.tmp / "web").mkdir()
    (place.tmp / "web" / "package.json").write_text(json.dumps({"name": "web", "scripts": {"build": "next build"}}))
    place.add(*shims.WORDS)
    assert {c.split()[0] for c in HEAVY} == set(shims.WORDS)
    for c in HEAVY:
        assert hook.heavy(c.split(), str(place.tmp)), c
        assert asks(place, *c.split()), c


@pytest.mark.parametrize("call", ["cargo --version", "cargo metadata --format-version 1", "cargo", "cargo build --help", "cargo run -- build",
                                  "make", "make build", "make -n", "go version", "docker ps", "npm --version", "npm install",
                                  "ninja cmTC_1a2b3", "ninja -v cmTC_1a2b3"])
def test_a_light_call_starts_no_python(place, call):
    place.add(call.split()[0])
    assert not asks(place, *call.split())


def test_the_tab_key_never_queues(place):
    """argcomplete calls plain `pytest`, which is a heavy call otherwise, and reads the words from open file 8."""
    place.add("pytest", text="#!/bin/sh\necho --collect-only >&8\n")
    assert asks(place, "pytest") and not asks(place, "pytest", _ARGCOMPLETE="1")
    assert place.run("sh", "-c", "pytest 8>&1 >/dev/null", env={"_ARGCOMPLETE": "1"}).stdout == "--collect-only\n"


def test_a_call_inside_a_job_starts_no_python(place):
    """A build script may call a tool a thousand times, and what it starts doesn't pass through the shims any more."""
    place.add("cargo", text='#!/bin/sh\necho "$PATH"\n')
    job = {"LOADCAP_JOB_ID": "j", "LOADCAP_RUN": "%d:s" % os.getpid()}
    assert not asks(place, "cargo", "build", **job)
    assert place.shims not in place.run("cargo", "build", env=job).stdout


def test_what_a_job_left_behind_is_not_inside_it(place):
    """A tmux server that a job started keeps its variables. The `loadcap run` they name is gone."""
    place.add("cargo")
    gone = subprocess.Popen(["true"])
    gone.wait()
    job = {"LOADCAP_JOB_ID": "j", "LOADCAP_RUN": "%d:s" % gone.pid}
    assert asks(place, "cargo", "build", **job) and not asks(place, "cargo", "metadata", **job)
    assert asks(place, "cargo", "build", LOADCAP_JOB_ID="j")


def project(place, commands, folder=None):
    folder = folder or place.tmp
    (folder / ".git").mkdir(exist_ok=True)
    (folder / ".loadcap.json").write_text(commands if isinstance(commands, str) else json.dumps({"commands": commands}, indent=2))


@pytest.mark.parametrize("listed, call, asked", [
    ("cargo xtask db", "cargo xtask db", True), ("cargo", "cargo metadata", True), ("make", "make", True), ("make  test", "make test", True),
    ("npm run build", "make test", False), ("make test", "make lint", False), ("make test", "cargo test-db", False),
    ("make test", "make test --version", False)])
def test_a_light_call_starts_python_only_when_the_project_may_list_it(place, listed, call, asked):
    place.add(call.split()[0])
    project(place, {"npm test": {"cpu": 1}, listed: {"slot": "db"}})
    assert asks(place, *call.split()) is asked


def test_where_the_shim_looks_for_the_project_file(place):
    place.add("make")
    repo, deep = place.tmp / "repo", place.tmp / "repo" / "a" / "b"
    deep.mkdir(parents=True)
    os.symlink(str(deep), str(place.tmp / "link"))

    def asked(folder, **env):
        return asks(place, "make", "test", **env) if folder is None else subprocess.run(
            ["make", "test"], cwd=str(folder), env=dict(place.env, PWD=str(folder), **env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, universal_newlines=True).stdout.startswith("asked")
    assert not asked(None)
    project(place, '{"commands": {"\\u006dake test": "heavy"}}', repo)
    assert asked(repo) and asked(deep) and asked(place.tmp / "link")
    assert not asked(place.tmp) and not asked(deep, HOME=str(repo))
    (deep / ".git").mkdir()
    assert not asked(deep)          # (another repository, which says nothing)


@pytest.mark.skipif(not system.WINDOWS and os.getuid() == 0, reason="root can enter every folder")
@pytest.mark.parametrize("mode", ["600", "0"])
def test_a_folder_above_that_cannot_be_entered_ends_the_search(place, mode):
    place.add("make")
    closed = place.tmp / "closed"
    (closed / "in").mkdir(parents=True)
    try:
        r = subprocess.run(["/bin/sh", "-c", 'cd "$1/in" && chmod "$2" "$1" && exec make lint', "sh", str(closed), mode], env=place.env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, universal_newlines=True, timeout=20)
    finally:
        closed.chmod(0o700)
    assert r.stdout == "real job= lint\n"


def test_a_project_file_of_very_many_lines_is_not_read_to_its_end_by_the_shim(place):
    place.add("make")
    project(place, '{"commands": {}}' + "\n" * 5100)
    assert asks(place, "make", "lint")          # (Python, which reads no more than 64 KB of it)
    project(place, '{"commands": {}}' + "\n" * 1000)
    assert not asks(place, "make", "lint")


def test_a_light_call_takes_the_slot_that_the_project_gives_it(queue):
    queue.add("make")
    project(queue, {"make test": {"slot": "db", "cpu": 1, "ram": 0.1}})
    holder = subprocess.Popen(["loadcap", "run", "-q", "--cpu", "1", "--ram", "0.1", "--slot", "db", "--", "sh", "-c", "echo held; read x"],
                              env=queue.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, universal_newlines=True)
    assert holder.stdout.readline() == "held\n"
    r = queue.run("make", "test", env={"LOADCAP_MAX_WAIT": "1"})
    holder.communicate("\n", timeout=30)
    assert (r.returncode, r.stdout) == (75, "") and "waiting for the slot db" in r.stderr
    assert queue.run("make", "test").stdout == "real job=yes test\n"
    assert queue.run("make", "lint").stdout == "real job= lint\n"


def test_only_a_terminal_is_told_about_the_queue(queue):
    """`cargo build --message-format=json 2>&1 | parser`: no line of loadcap's in between."""
    queue.add("cargo")
    r = queue.run("cargo", "build")
    assert (r.stdout, r.stderr) == ("real job=yes build\n", "")
    ours, its = os.openpty()
    subprocess.run(["cargo", "build"], env=queue.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=its, timeout=60)
    os.set_blocking(ours, False)
    assert b"loadcap run: asks the queue for " in os.read(ours, 10000)
    os.close(its)           # (not before: macOS drops what nobody has read yet)
    os.close(ours)


def test_vitest_in_a_terminal_is_not_queued(queue):
    """It watches there, and would keep its place."""
    (queue.tmp / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"}}))
    queue.add("npm")
    ours, its = os.openpty()
    r = queue.run("npm", "test", env={"CI": ""}, stdin=its)
    assert r.stdout == "real job= test\n" and queue.run("npm", "test").stdout == "real job=yes test\n"
    assert queue.run("npm", "test", env={"CI": "1"}, stdin=its).stdout == "real job=yes test\n"
    os.close(its)
    os.close(ours)


def test_the_program_gets_its_arguments_its_stdin_and_its_environment(place):
    place.add("cargo", text='#!/bin/sh\nprintf "[%s]" "$@"; cat; echo "$name $IFS_SEEN"; exit 7\n')
    r = place.run("cargo", "a b", "*", "", "it's", "$HOME", env={"name": "mine"}, stdin=None, input="in")
    assert (r.stdout, r.returncode) == ("[a b][*][][it's][$HOME]inmine \n", 7)
    r = place.run("cargo", "build", "a b", "*", "", stdin=None, input="in")       # (heavy, but nobody answers)
    assert (r.stdout, r.returncode, r.stderr) == ("[build][a b][*][]in \n", 7, "")


def test_a_heavy_call_is_queued_with_its_arguments_and_exit_code(queue):
    queue.add("cargo", text='#!/bin/sh\nprintf "[%s]" "$@"; echo "job=${LOADCAP_JOB_ID:+yes}"; exit 7\n')
    r = queue.run("cargo", "build", "a b", "*", "")
    assert (r.stdout, r.returncode) == ("[build][a b][*][]job=yes\n", 7), r.stderr
    assert "job=\n" in queue.run("cargo", "metadata").stdout
    assert "job=\n" in queue.run("cargo", "build", env={"LOADCAP_SHIMS": "off"}).stdout


def test_a_pipeline_of_two_heavy_calls_does_not_wait_for_itself(queue):
    queue.add("ffmpeg", text='#!/bin/sh\necho "job=${LOADCAP_JOB_ID:+yes}"; [ "$2" = - ] && cat; exit 0\n')
    r = queue.run("sh", "-c", "ffmpeg -i a x | ffmpeg -i - y")
    assert r.stdout == "job=\njob=yes\n"


def test_only_the_calls_own_stdin_says_whether_it_reads_a_pipe(queue):
    """On macOS [ -p /dev/stdin ] sometimes answered for another process that asked at that moment: here one asks all the time."""
    queue.add("ffmpeg")
    other = subprocess.Popen(["sh", "-c", "while :; do [ -p /dev/stdin ]; done"], stdin=subprocess.DEVNULL)
    try:
        for given, queued in ((subprocess.PIPE, False), (subprocess.DEVNULL, True)) * 3:
            p = subprocess.Popen([sys.executable, "-S", "-E", shims.SCRIPT, "ffmpeg", "-i", "a", "b"], env=queue.env, stdin=given,
                                 stdout=subprocess.PIPE, universal_newlines=True)
            assert ("run" in p.communicate()[0].split()) is queued
    finally:
        other.kill()
        other.wait()


def test_the_call_gets_all_of_its_stdin(queue):
    """Also what is no pipe: Python looks at it before the program does."""
    queue.add("cargo", text="#!/bin/sh\ncat\n")
    (queue.tmp / "in").write_text("one\ntwo\n")
    with open(str(queue.tmp / "in")) as f:
        assert queue.run("cargo", "build", stdin=f).stdout == "one\ntwo\n"
    r = queue.run("sh", "-c", "cargo build <&-; echo rc=$?")
    assert r.stdout == "rc=0\n" or "Bad file descriptor" in r.stderr       # (closed: `cat` complains, and nothing hangs)


@pytest.mark.skipif(not shutil.which("bash"), reason="no Bash here")
def test_a_call_with_a_process_substitution_can_read_it(queue):
    """`loadcap run` passes on stdin, stdout and stderr, and no other open file."""
    queue.add("ffmpeg", "docker", text='#!/bin/sh\nfor a; do :; done; cat "${a#--file=}"\n')
    for call in ("ffmpeg -f concat -i", "docker build . -f", "docker build . --file="):
        r = queue.run("bash", "-c", "%s%s<(echo list)" % (call, "" if call.endswith("=") else " "))
        assert (r.stdout, r.returncode) == ("list\n", 0), r.stderr


def test_a_job_server_of_make_is_left_alone(queue):
    queue.add("cargo")
    assert "job= " in queue.run("cargo", "build", env={"MAKEFLAGS": " -j8 --jobserver-auth=3,4"}).stdout


def test_inside_a_job_nothing_queues(queue):
    """The outer job holds every core: a second lease would never come. Also when the tool in between drops the variables (tox)."""
    queue.add("cargo", "make")
    queue.program("make", "#!/bin/sh\ncargo build\nenv -i PATH='%s' LOADCAP_PORT=$LOADCAP_PORT LOADCAP_HOME=\"$LOADCAP_HOME\" cargo build\n" % queue.env["PATH"])
    before = len(jobs(queue))
    r = queue.run("make", "-j")     # (make -j1 and -j2 are light commands)
    assert r.stdout == "real job=yes build\nreal job= build\n", r.stderr
    assert len(jobs(queue)) == before + 1


def jobs(place):
    out = subprocess.check_output(["curl", "-s", "--noproxy", "*", "http://127.0.0.1:%s/jobs" % place.env["LOADCAP_PORT"]])
    return json.loads(out.decode())


def test_a_project_can_keep_a_command_out(place, monkeypatch):
    from loadcap import project_file
    st = {"max_cpu_cores": 0, "ram_headroom_gb": 8, "finds_sizes": True}
    monkeypatch.setattr(hook, "settings_started", lambda: st)
    assert shim.front(["pytest"], str(place.tmp))[1:] == ["run", "--"] and shim.front(["cargo", "build"], str(place.tmp), True)[1:] == ["run", "-q", "--"]
    (place.tmp / ".git").mkdir()
    (place.tmp / ".loadcap.json").write_text(json.dumps({"commands": {"cargo build": "never"}}))
    assert shim.front(["cargo", "build"], str(place.tmp))       # (not agreed to yet)
    monkeypatch.setitem(sys.modules, "project_commands", project_file.commands)
    monkeypatch.setattr(project_file.commands, "agreed", lambda file: True)
    assert shim.front(["cargo", "build"], str(place.tmp)) == [] and shim.front(["cargo", "test"], str(place.tmp))


@pytest.mark.parametrize("call", ['exec "$real"', '"$real"'])
def test_another_shim_that_finds_this_one_again(place, call):
    """pyenv looks for the "system" program in PATH without its own folder, finds ours, and leaves PATH as it is."""
    place.add("cargo")
    manager = place.tmp / "manager"
    manager.mkdir()
    place.program("cargo", "#!/bin/sh\necho round >&2\n[ \"$TIMES\" = xxxxxxxxxxxx ] && exit 1\nexport TIMES=x$TIMES\n"
                  "real=$(PATH=$(echo \"$PATH\" | sed 's#%s:##'); command -v cargo)\n%s \"$@\"\n" % (manager, call), manager)
    r = place.run("cargo", "metadata", env={"PATH": "%s:%s:%s:%s" % (place.shims, manager, place.bin, SYSTEM)})
    assert r.stdout == "real job= metadata\n", r.stderr
    assert r.stderr.count("round") == (2 if call.startswith("exec") else 6)


def test_a_copy_of_a_shim_does_not_call_itself_for_ever(place):
    place.add("cargo")
    shutil.copy(os.path.join(place.shims, "cargo"), str(place.bin / "cargo"))
    r = place.run("cargo", "metadata")
    assert r.returncode == 126 and "is called by what it calls" in r.stderr


def test_other_folders_of_shims_are_passed_over(place):
    place.add("cargo")
    os.symlink(place.shims, str(place.tmp / "link"))
    path = "%s/:%s:%s" % (place.shims, place.tmp / "link", place.env["PATH"])
    assert place.run("cargo", "metadata", env={"PATH": path}).stdout == "real job= metadata\n"
    os.remove(str(place.bin / "cargo"))
    r = place.run("cargo", "metadata", env={"PATH": "%s:%s" % (place.shims, place.bin)})       # (/usr/bin can have a real one)
    assert r.returncode == 127 and "cargo: command not found" in r.stderr


def test_it_still_works_when_loadcap_is_gone(place):
    place.add("cargo")
    path = os.path.join(place.shims, "cargo")
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(text.replace(sys.executable, "/nowhere/python3"))
    r = place.run("cargo", "build")
    assert (r.stdout, r.stderr) == ("real job= build\n", "")


def test_ctrl_c_and_sigterm_reach_the_program(queue):
    queue.add("cargo", text="#!/bin/sh\ntrap 'echo got; exit 9' INT TERM\necho ready\nwhile :; do sleep 0.1; done\n")
    for args, sig in ((["metadata"], signal.SIGTERM), (["build"], signal.SIGTERM), (["build"], signal.SIGINT)):
        p = subprocess.Popen(["cargo"] + args, env=queue.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             universal_newlines=True, start_new_session=True)
        assert p.stdout.readline() == "ready\n"
        time.sleep(0.1)
        os.killpg(p.pid, sig)
        out, _ = p.communicate(timeout=30)
        assert (out, p.returncode) == ("got\n", 9)


def test_add_writes_only_what_it_can_stand_for(place, capsys):
    place.program("cargo")
    assert shims.add(["cargo", "gradlew", "next", "docusaurus", "ls", "swift-not-there"]) == 1
    out, err = capsys.readouterr()
    assert "./gradlew" in err and "next usually" in err and "docusaurus usually" in err and "npx" in err and "doesn't know which calls of ls" in err
    assert "cargo: added" in out and "loadcap shims: not added:" in err and shims.there() == ["cargo"]
    assert shims.remove([]) == 0 and shims.add(["ls"]) == 1 and not os.path.exists(shims.folder())
    os.makedirs(shims.folder())
    mine = os.path.join(shims.folder(), "cargo")
    with open(mine, "w") as f:
        f.write("mine")
    assert shims.add(["cargo"]) == 1 and shims.remove([]) == 0
    with open(mine) as f:
        assert f.read() == "mine"


@pytest.mark.skipif(not shutil.which("bash"), reason="no Bash here")
def test_bash_is_told_to_forget_a_removed_shim(place):
    place.add("cargo", "make")
    r = place.run("bash", "-c", "cargo 1; loadcap shims remove cargo; cargo 2; echo $?; hash -r; cargo 3")
    assert "not found in this terminal now: hash -r" in r.stdout, r.stderr
    assert r.stdout.splitlines()[-2:] == ["127", "real job= 3"]        # (what the hint is about, and that it helps)
    r = place.run("bash", "-c", "PATH=${PATH#*:}; loadcap shims remove make; echo")
    assert "make: removed" in r.stdout and "hash -r" not in r.stdout


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_a_shell_is_told_to_look_for_a_program_again_that_gets_a_shim(place, shell):
    if not shutil.which(shell):
        pytest.skip("no %s here" % shell)
    place.add("cargo")
    place.program("make", '#!/bin/sh\necho "real shim=${LOADCAP_SHIM:+yes}" "$@"\n')
    r = place.run(shell, "-c", "make 1; loadcap shims add make; make 2; hash -r; make 3; loadcap shims add make; echo")
    assert "If you have used make in this terminal before: hash -r" in r.stdout, r.stderr
    assert [n for n in r.stdout.splitlines() if n.startswith("real")] == ["real shim= 1", "real shim= 2", "real shim=yes 3"]
    assert r.stdout.count("hash -r") == 1           # (not for one that was there already)


def test_other_shells_find_the_real_program_themselves(place, capsys, monkeypatch):
    place.add("cargo")
    monkeypatch.setenv("PATH", place.env["PATH"])
    monkeypatch.setattr(shims.psutil.Process, "name", lambda self: "zsh")
    assert shims.remove(["cargo"]) == 0 and "hash -r" not in capsys.readouterr().out


@pytest.mark.parametrize("platform, shell, file", [("darwin", "bash", "~/.bash_profile"), ("linux", "bash", "~/.bashrc"), ("darwin", "zsh", "~/.zshrc")])
def test_the_startup_file_is_one_that_a_new_terminal_reads(monkeypatch, platform, shell, file):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("SHELL", "/bin/" + shell)
    assert "(at the end of %s, then" % file in shims.how()


def test_add_show_and_remove(place, capsys, monkeypatch):
    from loadcap import doctor
    assert doctor.check_shims() is None and shims.left() is None
    place.add("cargo", "make")
    out = capsys.readouterr().out
    assert "cargo: added, runs %s" % (place.bin / "cargo") in out and "PATH_add '%s'" % place.shims in out
    assert doctor.check_shims()[0] == doctor.NOTE and "cargo, make" in shims.left()
    monkeypatch.setenv("PATH", place.env["PATH"])
    assert doctor.check_shims()[0] == doctor.OK
    with open(os.path.join(place.shims, "make"), "a") as f:
        f.write("# older\n")
    assert doctor.check_shims()[0] == doctor.TODO and "loadcap shims add make" in doctor.check_shims()[2]
    assert shims.remove(["ninja"]) == 1 and shims.remove(["make", "make"]) == 0 and shims.there() == ["cargo"]
    assert shims.remove([]) == 0 and not os.path.exists(place.shims)
