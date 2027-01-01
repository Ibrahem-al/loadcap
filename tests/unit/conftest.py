"""Unit tests run with HOME and LOADCAP_HOME in temp folders: nothing here touches the real home folder,
the real agent instruction files, launchd/systemd or a coordinator on port 7777."""
import gc
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="loadcap-unit-")
os.environ["LOADCAP_HOME"] = os.path.join(_TMP, "loadcap-home")
for k in ("LOADCAP_DB", "LOADCAP_URL", "LOADCAP_JOB_ID", "LOADCAP_RUN", "LOADCAP_SESSION_ID",
          "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "FORGEJO_ACTIONS", "GITEA_ACTIONS", "TF_BUILD",
          "JENKINS_SERVER_COOKIE"):      # (run_ci.py: only its tests set them)
    os.environ.pop(k, None)
# A script's shell starts what stands before a `&` with these two ignored, and every program started from there inherits that:
# the tests that send Ctrl-C or Ctrl-\ would then wait for nothing. And nohup ignores the hangup: `loadcap run` starts no guard then.
for _s, _usual in (("SIGINT", signal.default_int_handler), ("SIGQUIT", signal.SIG_DFL), ("SIGHUP", signal.SIG_DFL)):
    if getattr(signal, _s, None) and signal.getsignal(getattr(signal, _s)) == signal.SIG_IGN:
        signal.signal(getattr(signal, _s), _usual)
if "PYTEST_XDIST_WORKER" in os.environ:
    os.environ.pop("LOADCAP_TEST_PORT", None)  # a pinned port would be shared by all workers' instances

# A port where the tests expect no coordinator, for each pytest-xdist worker (gw0, gw1, ...) its own. Not just any free one: the
# system could give that to a real instance of another worker a moment later. It gives nobody one of these by itself.
os.environ["LOADCAP_PORT"] = str(7809 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:]))
_TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(_TESTS), _TESTS]       # (loadcap itself; instance.py)

import pytest  # noqa: E402

import parts  # noqa: E402

# Some tests run `echo` or `sh`. On Windows these are programs of Git, and its installer leaves their folder out of the PATH.
if os.name == "nt" and not (shutil.which("echo") and shutil.which("sh")) and shutil.which("git"):
    os.environ["PATH"] += os.pathsep + os.path.join(os.path.dirname(os.path.dirname(shutil.which("git"))), "usr", "bin")

# What does not apply on Windows (experimental, docs/faq.md), by file or test, and why. test_windows.py has the
# counterparts with real commands.
_HOOK = "about the hook in its form for sh; test_windows*.py and test_powershell_*.py have the Windows one"
_SIGNALS = "about POSIX signals"
_SH = "its commands are written for sh"
_SERVICE = "launchd and systemd"
_RELAUNCH = "starting a job again from the coordinator is refused on Windows"
_REFUSED = "refused on Windows: test_unsupported.py"
_AWAKE = "no caffeinate or systemd-inhibit there; test_windows.py has the Windows one"
_BOXES = "the sandbox queue is made of POSIX read locks"
_TRAINING = "the training client is not there yet on Windows"
WINDOWS_SKIPS = {
    "test_agent_hook.py": _HOOK,
    "test_agent_hooks_install.py": _HOOK,
    "test_gemini_extension.py": _HOOK,
    "test_other_agents.py": _HOOK,
    "test_slots.py": "the simulation of test_liveness.py, sh and the sandbox queue",
    "test_liveness.py": "a simulation of process groups, signals and macOS priorities",
    "test_cli.py::test_a_command_killed_by_a_signal_exits_128_plus_the_signal": _SIGNALS,
    "test_cli.py::test_a_signal_that_arrives_while_the_command_is_started_ends_the_command": _SIGNALS,
    "test_cli.py::test_awake_separator_still_runs_numeric_command": _AWAKE,
    "test_cli.py::test_awake_says_so_when_the_inhibitor_refuses": _AWAKE,
    "test_cli.py::test_awake_hold_goes_on_after_loadcap_ends": _AWAKE,
    "test_install.py::test_service_file_survives_a_homebrew_upgrade": _SERVICE,
    "test_install.py::test_install_without_loading_writes_the_service_file": _SERVICE,
    "test_install.py::test_init_after_an_upgrade_restarts_the_running_agent": _SERVICE,
    "test_install.py::test_no_unit_is_written_without_a_user_session": _SERVICE,
    "test_service.py::test_unloading_waits_until_the_old_coordinator_is_gone": _SERVICE,
    "test_service.py::test_without_launchd_it_starts_all_the_same": _SERVICE,
    "test_service.py::test_a_service_whose_python_is_gone_is_not_waited_for": _SERVICE,
    "test_service.py::test_a_service_whose_python_has_no_loadcap_any_more_is_done_without": _SERVICE,
    "test_service.py::test_a_login_service_that_cannot_be_asked_in_time_counts_as_slow": _SERVICE,
    "test_service.py::test_the_python_of_a_unit_file_is_found": _SERVICE,
    "test_procs.py": "finds what agents start, to slow it: not done on Windows",
    "test_training_client.py": _TRAINING,
    "test_client_run.py::test_finish_ends_the_training_and_not_the_command": _TRAINING,
    "test_relaunch_gate.py::test_only_config_json_or_the_environment_turn_it_on": _RELAUNCH,
    "test_relaunch_gate.py::test_a_fresh_coordinator_refuses_it_over_http_and_never_runs_resume_cmd": _RELAUNCH,
    "test_relaunch_gate.py::test_a_resumed_job_does_not_get_loadcaps_own_packages": _RELAUNCH,
    "test_run_guard.py": "there the command ends with its `loadcap run` anyway (test_windows.py)",
    "test_run_nested.py::test_a_nested_run_uses_the_lease_around_it": _SH,
    "test_run_nested.py::test_a_nested_run_keeps_the_exit_code": _SH,
    "test_run_nested.py::test_a_nested_run_starts_a_script_without_a_first_line": _SH,
    "test_run_nested.py::test_the_variable_alone_does_not_switch_queueing_off_and_a_killed_wait_ends": _SIGNALS,
    "test_run_nested.py::test_ctrl_c_ends_the_script_around_it": _SH,
    "test_run_nested.py::test_ctrl_c_ends_what_a_script_left_waiting_in_the_background": _SH,
    "test_run_nested.py::test_the_command_of_a_nested_run_gets_a_signal_once": _SIGNALS,
    "test_run_nested.py::test_what_the_terminal_sends_reaches_the_command": _SIGNALS,
    "test_run_nested.py::test_a_run_left_in_the_background_keeps_the_place": "what a command leaves running ends with it there (docs/faq.md)",
    "test_run_nested.py::test_a_sandboxed_run_inside_one_that_was_left_finds_the_lease_too": _BOXES,
    "test_run_nested.py::test_a_nested_run_in_a_container_uses_the_lease_around_it": _SH,
    "test_run_nested.py::test_what_a_job_in_a_container_left_behind_queues": _SH,
    "test_run_nested.py::test_ctrl_backslash_leaves_the_queue": _SIGNALS,
    "test_run_nested.py::test_ctrl_c_leaves_a_command_alone_that_the_shell_protects_from_it": _SIGNALS,
    "test_run_nested.py::test_ctrl_c_in_a_script_reaches_a_command_that_listens_for_it_itself": _SIGNALS,
    "test_run_nested.py::test_open_files_and_the_language_are_as_without_loadcap": _SH,
    "test_run_retry.py::test_a_command_run_directly_gets_our_signals_and_keeps_its_exit_code": _SIGNALS,
    "test_run_retry.py::test_a_command_in_the_background_does_not_take_what_is_typed": "no terminals of this kind on Windows",
    "test_run_retry.py::test_a_paused_command_gets_the_signal_that_ends_it": _SIGNALS,
    "test_run_retry.py::test_a_real_coordinator_killed_and_started_again": _SH,
    "test_run_retry.py::test_a_signal_during_a_request_leaves_nothing_behind": "os.kill there ends the process at once, here pytest itself",
    "test_run_retry.py::test_a_signal_does_not_wait_for_a_coordinator_that_is_away": "os.kill there ends the process at once, here pytest itself",
    "test_leftovers.py": "its paths and commands are those of macOS and Linux; test_leftovers_windows.py has the Windows ones",
    "test_run_endings.py": _SH,
    "test_max_wait.py::test_the_key_is_the_command_the_folder_and_the_agent": _BOXES,
    "test_max_wait.py::test_without_a_session_id_the_processes_decide": _SH,
    "test_max_wait.py::test_each_of_two_equal_commands_has_its_own_place": _SH,
    "test_max_wait.py::test_sandboxed_processes_cannot_push_out_the_places_of_others": _BOXES,
    "test_max_wait.py::test_asked_twice_it_answers_the_same": _SH,
    "test_max_wait.py::test_in_a_sandbox": _BOXES,
    "test_max_wait.py::test_in_a_sandbox_with_an_older_coordinator": _BOXES,
    "test_max_wait.py::test_with_a_running_coordinator": _SH,
    "test_check.py::test_codex_is_not_ready_until_its_hook_is_trusted": _HOOK,
    "test_check.py::test_what_keeps_the_hook_from_working": _HOOK,
    "test_check.py::test_without_the_coordinator_the_hook_is_not_blamed": _HOOK,
    "test_check.py::test_a_hook_beside_ours_and_a_new_setting_do_not_confuse_it": _HOOK,
    "test_check.py::test_rules_without_the_hook": _HOOK,
    "test_check.py::test_the_plugin_is_not_called_missing": _HOOK,
    "test_check.py::test_the_hook_is_really_started": _HOOK,
    "test_check.py::test_the_whole_command": _HOOK,
    "test_check.py::test_a_hook_that_is_not_called_for_shell_commands_is_not_ready": _HOOK,
    "test_check.py::test_a_plugin_that_is_switched_off_is_not_called_ready": _HOOK,
    "test_check.py::test_of_two_copies_of_the_plugin_one_that_is_on_counts": _HOOK,
    "test_check.py::test_only_files_are_read": "no named pipes in the file system there",
    "test_check.py::test_rules_that_keep_commands_out_of_the_queue_are_named_with_what_to_write_instead":
        "doctor doesn't look at these rules there (check.rule_lines)",
    "test_guard_order.py::test_memory_that_workers_share_counts_once": "nothing forks there, and only private memory is measured",
    "test_job_limits.py::test_the_kernels_limits_are_written_and_taken_away": "cgroups are Linux's; test_windows.py has the limits of a Job Object",
    "test_doctor.py::test_missing_helpers_are_optional_and_old_ones_are_not": "the helpers are for macOS",
    "test_doctor.py::test_the_token_counts_as_the_coordinator_counts_it": "a file's mode says nothing about its readers there",
    "test_doctor.py::test_the_start_at_login": _SERVICE + "; test_unsupported.py has the Windows one",
}
# What fails in a macOS sandbox (sandbox-exec, the one of a coding agent): there no program with a setuid bit starts, and /bin/ps is one.
# The watchdog needs it, and without a watchdog the coordinator stops nothing (docs/architecture.md): a Pause stays "pausing".
NEEDS_PS = {
    "test_background_priority.py::test_the_watchdog_also_brings_back_what_inherited_it",
    "test_job_limits.py::test_it_is_held_with_a_real_watchdog_too",
    "test_job_limits.py::test_a_real_job_is_held_and_its_memory_limit_can_be_changed",
    "test_max_ram.py::test_a_paused_job_keeps_its_limit_and_stop_ends_it",
    "test_mcp.py::test_pause_resume_and_stop_a_real_job",
    "test_run_guard.py::test_only_the_end_of_loadcap_run_counts",
    "test_run_nested.py::test_the_command_of_a_nested_run_gets_a_signal_once[limit1]",
    "test_sandbox_queue.py::test_with_a_running_coordinator",
    "test_training_client.py::test_a_process_is_the_same_one_in_every_language_and_time_zone",
    "test_training_client.py::test_a_training_that_an_older_client_started_is_still_alive",
    "test_watchdog.py::test_commands_that_end_just_now_do_not_leave_the_others_without",
}
# (these can't even be imported on Windows: pty, os.getuid)
collect_ignore = ["test_init_asks.py", "test_max_ram.py"] if os.name == "nt" else []


if os.name == "nt":
    from loadcap import windows
    windows.LOGIN_NAME = "loadcap-unit-tests"       # (never the user's own entry under Startup apps)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call():
    """A Windows user may make symbolic links only as administrator or in Developer Mode: a test that fails for that is skipped.
    (loadcap makes none itself.)"""
    outcome = yield
    if outcome.excinfo and getattr(outcome.excinfo[1], "winerror", None) == 1314:       # ERROR_PRIVILEGE_NOT_HELD
        outcome.force_exception(pytest.skip.Exception("Windows: this user may not make symbolic links"))


def pytest_addoption(parser):
    parser.addoption("--part", metavar="K/N", help="run only part K of the tests, divided into N parts that take equally long")


def pytest_configure(config):
    part = config.getoption("--part")
    try:
        parts.which("1/1" if part is None else part)        # (an empty one is a mistake too)
    except ValueError:
        raise pytest.UsageError("--part: 1/3, 2/3 or 3/3, for example, not %r" % part)


def _no_ps():
    """Does this sandbox refuse to start it? (Not: is there one. A Mac always has it.)"""
    try:
        subprocess.run(["/bin/ps", "-p", str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except PermissionError:
        return True
    return False


def pytest_ignore_collect(collection_path, config):
    """The files of the other parts aren't read at all. (One that is named on the command line is, and its tests are then left out below.)"""
    if config.getoption("--part") and collection_path.suffix == ".py" and str(collection_path.parent) == parts.HERE:
        k, n = parts.which(config.getoption("--part"))
        if parts.files(n).get(collection_path.name, k) != k:
            return True


def _names(items):
    return [(os.path.basename(str(item.fspath)), item.name) for item in items]


def pytest_collection_modifyitems(config, items):
    if config.getoption("--part"):
        k, n = parts.which(config.getoption("--part"))
        mine = [part == k for part in parts.divide(_names(items), n)]
        config.hook.pytest_deselected(items=[item for item, yes in zip(items, mine) if not yes])
        items[:] = [item for item, yes in zip(items, mine) if yes]
    if os.environ.get("PYTEST_XDIST_WORKER_COUNT"):         # (each worker puts them in the same order: pytest-xdist wants that)
        items[:] = [items[i] for i in parts.longest_first(_names(items), int(os.environ["PYTEST_XDIST_WORKER_COUNT"]))]
    for item in items if os.name == "nt" else ():
        file = os.path.basename(str(item.fspath))
        why = WINDOWS_SKIPS.get(file) or WINDOWS_SKIPS.get("%s::%s" % (file, getattr(item, "originalname", None) or item.name))
        if why:
            item.add_marker(pytest.mark.skip(reason="Windows: " + why))
    if sys.platform == "darwin" and _no_ps():
        for item in items:
            if "%s::%s" % (os.path.basename(str(item.fspath)), item.name) in NEEDS_PS:
                item.add_marker(pytest.mark.skip(reason="this sandbox does not start /bin/ps, which the watchdog needs"))


def pytest_collection_finish():
    """Python looks through all objects again and again for what can go, and most of them are the tests themselves and the modules, which stay."""
    gc.collect()
    gc.freeze()


_ended = [0]


def pytest_runtest_logfinish():
    """A coordinator's core that a test made keeps its database open (5 files) until Python looks for objects that refer to each other.
    With Python 3.14 that came too late: all tests in one process went over the 1024 open files that Linux allows."""
    _ended[0] += 1
    if _ended[0] % 50 == 0:
        gc.collect()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home folder: ~ resolves to it for the duration of one test."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))       # (what ~ is on Windows)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h / ".config"))
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME"):
        monkeypatch.delenv(k, raising=False)
    return h


@pytest.fixture(autouse=True)
def a_hook_of_its_own(monkeypatch):
    """Each call of an agent's hook is a process of its own. Tests call it in here, where it would still know the folders of
    the last session, and with them the permission rules of another test."""
    if "heavy_programs" in sys.modules:
        sys.modules["permission_rules"]._session.clear()
        sys.modules["permission_rules"]._more.clear()
        monkeypatch.setattr(sys.modules["heavy_programs"], "TERMINAL", False)       # (gemini.py, qwen() and shim.py set it)
    if "started_by" in sys.modules:
        sys.modules["started_by"]._known.clear()
        monkeypatch.setattr(sys.modules["started_by"], "processes", list)           # (an agent may run these tests)


@pytest.fixture(autouse=True)
def stay_alive(monkeypatch):
    """A `loadcap run` inside a job becomes its command: called in here, that would replace pytest."""
    from loadcap import run_cmd
    monkeypatch.setattr(run_cmd, "_become", lambda cmd: subprocess.call(cmd))


@pytest.fixture(autouse=os.name == "nt")
def no_job_left_open(monkeypatch):
    """Windows: a test that starts a command with system.start calls system.ended too. Otherwise this process keeps the job object, named
    after the command's process id, until all tests are over. Windows soon gives that id to another command, and `loadcap run` then finds
    the name taken: test_git_bash_real.py failed for that."""
    started, new_job = [], windows._new_job
    monkeypatch.setattr(windows, "_new_job", lambda proc, *a: (started.append(proc), new_job(proc, *a))[1])
    yield
    still = [p for p in started if getattr(p, "job", None)]
    for p in still:
        windows.ended(p)            # (so that only this test fails, and none after it)
    assert not [p.args for p in still], "still open: call system.ended(p) when the command is over"


@pytest.fixture(autouse=True, scope="session")
def new_databases_are_copies(tmp_path_factory):
    """Making a new database takes 70 steps, and these tests open over 3000. So here only the first one is made, and every other new one begins
    as a copy of its file, which is the same; then DB() goes on as usual. (Each coordinator that a test starts still makes its own.)"""
    from loadcap import db
    new, steps, opened = str(tmp_path_factory.mktemp("database") / "new.db"), (db.SCHEMA, db.MIGRATIONS), db.DB.__init__
    db.DB(new).conn.close()

    def init(self, path, _reader=False):
        if not _reader and db.SCHEMA is steps[0] and db.MIGRATIONS is steps[1] and os.path.isdir(os.path.dirname(path)) \
                and not any(os.path.lexists(path + end) for end in ("", "-wal", "-shm", "-journal")):
            shutil.copyfile(new, path)
        opened(self, path, _reader)
    db.DB.__init__ = init
    yield
    db.DB.__init__ = opened


@pytest.fixture(autouse=True)
def plain_ram(monkeypatch):
    """A test that says how much RAM is free means exactly that: how this Mac's memory is divided up plays no part."""
    from loadcap import sysmon
    monkeypatch.setattr(sysmon, "_ram_kinds", lambda: {})


@pytest.fixture(autouse=True)
def no_real_gpu(monkeypatch):
    """How busy this Mac's GPU is plays no part either: only `ioreg` is left to ask, which a test can answer for."""
    from loadcap import sysmon

    def closed():
        raise OSError("not in the tests")
    monkeypatch.setattr(sysmon, "_gpu_registry", closed)


@pytest.fixture(autouse=True)
def no_name_lookup(monkeypatch):
    """http.server.HTTPServer asks for the name of 127.0.0.1 when it starts, which takes 35 s on a Mac CI runner."""
    monkeypatch.setattr(socket, "getfqdn", lambda name="": name)
