"""`loadcap run` in a step of a CI runner. No real runner here: Runner below does to real processes what the runners' sources
say (December 2026): which process gets which signal, when, and whom the clean-up at the end of a job kills. What a cancelled step
on Windows does to a command is in test_windows.py; the coordinator's part below runs there too."""
import os
import shlex
import signal
import subprocess
import sys
import threading
import time

import psutil
import pytest

from loadcap import job_memory, run_ci, run_cmd, run_guard, service
from loadcap.core.procs import PROC_ERRORS
from instance import clean_env, free_port
from quick_queue import FrequentChecks
from real_runs import ask, gone, until

RUN_ARGS = [sys.executable, "-m", "loadcap", "run", "--cpu", "2", "--ram", "0"]
RUN = shlex.join(RUN_ARGS)
MARK = "RUNNER_TRACKING_ID"
posix = pytest.mark.skipif(os.name == "nt", reason="signals and process groups are not used on Windows (run_ci.py); "
                                                    "test_windows.py does what a runner does there")
# says its pid, and lives on for a minute. `deaf`: whatever it is asked
BUILD = "import os, signal, sys, time\n" \
        "if sys.argv[2:]: [signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM)]\n" \
        "open(sys.argv[1] + '.new', 'w').write(str(os.getpid())); os.rename(sys.argv[1] + '.new', sys.argv[1])\n" \
        "time.sleep(60)"


class Runner(object):
    """One job of a runner."""

    def __init__(self, env, folder):
        self.mark = "github_%s" % os.urandom(8).hex()
        self.env, self.folder, self.step = dict(env, **{MARK: self.mark}), folder, None
        self.before = set(psutil.pids())

    def run(self, script):
        """A step, `bash -e file`, as GitHub starts them."""
        file = self.folder / "step.sh"
        file.write_text(script + "\n")
        return self.start(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(file)])

    def start(self, argv):
        """A step without a shell."""
        # (as under launchd or systemd, also when these tests run behind a shell's `&`)
        own = {} if os.name == "nt" else {"start_new_session": True, "preexec_fn": lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)}
        self.step = subprocess.Popen(argv, env=self.env, cwd=str(self.folder), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, **own)
        self.said = b""
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self.step

    def _read(self):
        for line in self.step.stdout:
            self.said += line

    def _ended(self, seconds):
        try:
            self.step.wait(seconds)
            return True
        except subprocess.TimeoutExpired:
            return False

    def cancel(self, first=7.5, second=2.5):
        """GitHub, src/Runner.Sdk/ProcessInvoker.cs: INT, TERM and KILL to the step's first process and to no other. first, second:
        less where that is a shell, which takes no notice, and `loadcap run` gets no signal at all."""
        for sig, seconds in ((signal.SIGINT, first), (signal.SIGTERM, second), (signal.SIGKILL, 5)):
            self.step.send_signal(sig)
            if self._ended(seconds):
                return

    def clean_up(self):
        """GitHub, src/Runner.Worker/JobExtension.cs: KILL to every new process that has the job's mark."""
        for pid in set(psutil.pids()) - self.before:
            try:
                p = psutil.Process(pid)
                if p.environ().get(MARK) == self.mark:
                    p.kill()
            except PROC_ERRORS:         # (it has just ended, or is somebody else's)
                pass

    def group(self, *signals):
        """Forgejo (act/common/cmdgroup.go): KILL. Buildkite and GitLab: TERM, and KILL when their time is over."""
        for sig, seconds in signals:
            try:
                os.killpg(self.step.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            self._ended(seconds)


@pytest.fixture(scope="module")
def shared():
    with FrequentChecks() as inst:
        inst.api = lambda path, method="GET", body=None: ask(inst, method, path, body)
        inst.api("/settings", "PUT", {"max_cpu_cores": 2, "throttle_agent_children": False})
        yield inst


@pytest.fixture
def coordinator(shared):
    """One for all tests here. Each leaves it with nothing running."""
    yield shared
    queue_is_free(shared)


@pytest.fixture
def job(coordinator, tmp_path):
    """job(line, deaf, **env) -> (the runner, the pid of the build), once the build runs in a step with this line."""
    runners, pids = [], []

    def start(line, deaf=False, **env):
        r = Runner(dict(coordinator.env(), **(env or {"GITHUB_ACTIONS": "true"})), tmp_path)
        runners.append(r)
        out = tmp_path / "pid"
        r.run(line.format(run=RUN, build=shlex.join([sys.executable, "-c", BUILD, str(out)] + ["deaf"] * deaf)))
        until(lambda: out.exists() or r.step.poll() is not None, "the build starts")
        assert out.exists(), r.said
        pids.append(int(out.read_text()))
        return r, pids[-1]
    yield start
    for r in runners:
        r.group((signal.SIGKILL, 5))
        r.clean_up()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def queue_is_free(coordinator):
    until(lambda: not [l for l in coordinator.api("/leases") if l["status"] in ("granted", "queued")], "the lease is given back")


@posix
def test_github_a_cancelled_step_without_exec_ends_the_build_with_the_job(job, coordinator):
    r, build = job("{run} -- {build}\necho not reached")
    r.cancel(1.5, 1)
    assert not gone(build) and b"not reached" not in r.said
    r.clean_up()
    until(lambda: gone(build), "the guard ends the build")
    queue_is_free(coordinator)


@posix
def test_github_with_exec_the_first_signal_ends_the_build(job, coordinator):
    r, build = job("exec {run} -- {build}")
    r.step.send_signal(signal.SIGINT)
    assert r.step.wait(30) == -signal.SIGINT and gone(build)
    queue_is_free(coordinator)


@posix
def test_github_a_build_that_ignores_every_request_is_left_to_the_guard(job, coordinator):
    r, build = job("exec {run} -- {build}", deaf=True)
    r.cancel()          # (all of the runner's time: `loadcap run` has no limit of its own that would end the build sooner)
    assert r.step.returncode == -signal.SIGKILL and not gone(build)
    os.kill(build, signal.SIGKILL)          # (what the guard does after TERM_S: the next test)
    queue_is_free(coordinator)


@posix
@pytest.mark.parametrize("times", [(1, 60), (1, 1)], ids=["runner waits", "runner kills loadcap run"])
def test_github_with_shell_a_build_that_outlives_its_shell_keeps_the_place_and_is_ended(coordinator, tmp_path, times):
    """`shell: loadcap run ... -- bash {0}`: SIGTERM ends that bash, and the build in it ignores it."""
    r, out = Runner(dict(coordinator.env(), GITHUB_ACTIONS="true"), tmp_path), tmp_path / "pid"
    file = tmp_path / "step.sh"
    file.write_text(shlex.join([sys.executable, "-c", BUILD, str(out), "deaf"]) + "\necho not reached\n")
    r.start(RUN_ARGS + ["--", "bash", "-eo", "pipefail", str(file)])
    until(lambda: out.exists() or r.step.poll() is not None, "the build starts")
    build = int(out.read_text())
    try:
        began = time.monotonic()
        r.cancel(*times)
        until(lambda: gone(build) or not [l for l in coordinator.api("/leases") if l["status"] == "granted"], "one of the two is over")
        assert gone(build), "the lease was given back while the build still ran"
        assert time.monotonic() - began < 30
        queue_is_free(coordinator)
    finally:
        if not gone(build):
            os.kill(build, signal.SIGKILL)


@posix
def test_the_guard_kills_a_build_that_ignores_it(tmp_path, monkeypatch):
    """The guard's own code with a real build, which gets one second and not TERM_S."""
    out, limits, asked, told, wait = tmp_path / "pid", iter((1, 45)), [], [], run_guard._gone
    monkeypatch.setattr(run_guard, "_gone", lambda system, pgid, s: asked.append(s) or wait(system, pgid, next(limits)))
    monkeypatch.setattr(run_guard, "_say_why", told.append)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "job_memory", job_memory)
    build = subprocess.Popen([sys.executable, "-c", BUILD, str(out), "deaf"], start_new_session=True)
    try:
        until(out.exists, "the build starts")
        its = {"pid": build.pid, "born": job_memory.here().info(build.pid)[3], "always": True, "url": "http://127.0.0.1:1"}
        run_guard.main(its)
        assert build.wait(30) == -signal.SIGKILL and told == [its]
        assert asked == [run_guard.TERM_S] * 2 and 2 <= run_guard.TERM_S <= 10       # (time to end well, and soon enough for the next job)
    finally:
        build.kill()
        build.wait()


@posix
def test_github_the_clean_up_does_not_find_a_build_without_the_mark(job):
    """(On macOS nobody can read the environment of Apple's own programs, so the clean-up leaves those alone.)"""
    r, build = job("{run} -- env -u " + MARK + " {build}")
    r.clean_up()
    until(lambda: gone(build), "the guard ends the build")


@posix
def test_forgejo_kills_the_group_at_once(job, coordinator):
    r, build = job("{run} -- {build}", GITHUB_ACTIONS="true", FORGEJO_ACTIONS="true")
    r.group((signal.SIGKILL, 5))
    until(lambda: gone(build), "the guard ends the build")
    queue_is_free(coordinator)


@posix
@pytest.mark.parametrize("ci", ["BUILDKITE", "GITLAB_CI"])
def test_buildkite_and_gitlab_ask_the_group_first(job, ci):
    r, build = job("{run} -- {build}", **{ci: "true"})
    r.group((signal.SIGTERM, 10), (signal.SIGKILL, 5))
    until(lambda: gone(build), "the build ends")


@posix
def test_nohup_makes_no_difference_in_a_step(job):
    r, build = job("nohup {run} -- {build}")
    r.group((signal.SIGKILL, 5))
    until(lambda: gone(build), "the guard ends the build")


@posix
def test_a_waiting_run_leaves_the_queue_with_its_step(job, coordinator, tmp_path):
    job("exec {run} -- {build}")
    second = tmp_path / "second"
    second.mkdir()
    r = Runner(dict(coordinator.env(), GITHUB_ACTIONS="true"), second)
    r.run("exec " + RUN + " -- touch started")
    until(lambda: len([l for l in coordinator.api("/leases") if l["status"] == "queued"]) == 1, "the second one waits")
    r.cancel()
    until(lambda: not [l for l in coordinator.api("/leases") if l["status"] == "queued"], "it leaves the queue")
    assert not (second / "started").exists()


@posix
def test_a_run_in_the_background_outlives_its_step(job):
    r, build = job("{run} -- {build} > out 2>&1 &\nwhile [ ! -e pid ] && [ $((i=i+1)) -lt 1200 ]; do sleep 0.1; done")
    assert r.step.wait(30) == 0
    time.sleep(1)
    assert not gone(build)
    r.clean_up()
    until(lambda: gone(build), "it ends with the job")


# --------------------------------------------------------------------------------------------------- the coordinator
@pytest.fixture
def nothing_runs(tmp_path):
    """The environment of a step on a machine without a coordinator."""
    env = clean_env(LOADCAP_HOME=str(tmp_path / "lc"), LOADCAP_PORT=str(free_port()), LOADCAP_NO_SLEEPWATCH="1", GITHUB_ACTIONS="true",
                    NPM_TOKEN="a secret")
    yield env
    subprocess.run([sys.executable, "-m", "loadcap", "shutdown"], env=env, stdout=subprocess.DEVNULL, timeout=60)


@pytest.mark.parametrize("strict, code", [([], 0), (["--strict"], 69)])
def test_a_job_starts_no_coordinator_and_says_what_to_do(nothing_runs, tmp_path, strict, code):
    r = Runner(nothing_runs, tmp_path)
    impatient = [sys.executable, "-c", "from loadcap import cli, run_cmd; run_cmd.RESTART_S = 0.5; cli.main()"]
    assert r.start(impatient + RUN_ARGS[3:] + strict + ["--", sys.executable, "-c", "open('started', 'w').close()"]).wait(60) == code
    r.reader.join(10)
    said = r.said.decode()
    assert "none is started from a GitHub Actions job" in said and "`loadcap init`" in said and "loadcap start" not in said
    assert (tmp_path / "started").exists() is not bool(strict)
    assert not os.path.exists(str(tmp_path / "lc" / "run" / "coordinator.pid"))


def test_a_coordinator_started_on_purpose_is_free_of_the_job(nothing_runs, tmp_path):
    r = Runner(nothing_runs, tmp_path)
    assert r.start([sys.executable, "-m", "loadcap", "start"]).wait(60) == 0
    r.reader.join(10)
    assert not r.reader.is_alive(), "it holds the output of the step open"
    pid = int((tmp_path / "lc" / "run" / "coordinator.pid").read_text())
    env = psutil.Process(pid).environ()
    assert env["LOADCAP_HOME"] and not {MARK, "NPM_TOKEN", "GITHUB_ACTIONS"} & set(env)
    r.clean_up()
    time.sleep(0.5)
    assert not gone(pid)


def test_the_service_of_the_machine_may_be_woken(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(service, "healthy", lambda **_: False)
    monkeypatch.setattr(service, "start", lambda **_: "started")
    monkeypatch.setattr(service, "_service_owns_default", lambda: "systemd")
    assert run_cmd.ensure_up() == "started"
    monkeypatch.setattr(service, "_service_owns_default", lambda: None)
    monkeypatch.setattr(service, "wait_healthy", lambda *_: False)
    assert run_cmd.ensure_up() is False


@pytest.mark.parametrize("busy, why", [(True, "is in use"), (False, "none is started from a GitHub Actions job")])
def test_a_coordinator_that_is_slow_or_restarts_is_waited_for(monkeypatch, busy, why):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(service, "_service_owns_default", lambda: None)
    monkeypatch.setattr(service, "port_busy", lambda: busy)
    monkeypatch.setattr(service, "start", lambda **_: pytest.fail("a job starts none"))
    answers = iter([False, False, True])
    monkeypatch.setattr(service, "healthy", lambda **_: next(answers))
    assert run_cmd.ensure_up() is True
    monkeypatch.setattr(service, "healthy", lambda **_: False)
    monkeypatch.setattr(service, "wait_healthy", lambda *_: False)
    assert run_cmd.ensure_up() is False and why in service.problem


@pytest.mark.parametrize("env, name", [({}, None), ({"CI": "true"}, None), ({"GITHUB_ACTIONS": "false"}, None),
                                       ({"GITHUB_ACTIONS": "true"}, "GitHub Actions"), ({"GITLAB_CI": "true"}, "GitLab CI"),
                                       ({"TF_BUILD": "True"}, "Azure Pipelines"), ({"JENKINS_HOME": "/var/lib/jenkins"}, None),
                                       ({"JENKINS_SERVER_COOKIE": "durable-0123456789abcdef"}, "Jenkins"),
                                       ({"GITHUB_ACTIONS": "true", "FORGEJO_ACTIONS": "true"}, "Forgejo Actions")])
def test_which_ci_it_is(env, name):
    assert run_ci.name(env) == name
