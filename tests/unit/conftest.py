"""Unit tests run with HOME and LOADCAP_HOME in temp folders: nothing here touches the real home folder,
the real agent instruction files, launchd/systemd or a coordinator on port 7777."""
import os
import socket
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="loadcap-unit-")
os.environ["LOADCAP_HOME"] = os.path.join(_TMP, "loadcap-home")
for k in ("LOADCAP_DB", "LOADCAP_URL", "LOADCAP_JOB_ID", "LOADCAP_SESSION_ID"):
    os.environ.pop(k, None)
if "PYTEST_XDIST_WORKER" in os.environ:
    os.environ.pop("LOADCAP_TEST_PORT", None)  # a pinned port would be shared by all workers' instances

# A port where the tests expect no coordinator, for each pytest-xdist worker (gw0, gw1, ...) its own. Not just any free one: the
# system could give that to a real instance of another worker a moment later. It gives nobody one of these by itself.
os.environ["LOADCAP_PORT"] = str(7809 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:]))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

import parts  # noqa: E402

# What does not apply on Windows (experimental, docs/faq.md), by file or test, and why. test_windows.py has the
# counterparts with real commands.
_HOOK = "the agents' hook is refused on Windows"
_SIGNALS = "about POSIX signals"
_SH = "its commands are written for sh"
_SERVICE = "launchd and systemd"
_RELAUNCH = "starting a job again from the coordinator is refused on Windows"
_REFUSED = "refused on Windows: test_unsupported.py"
_BOXES = "the sandbox queue is made of POSIX read locks"
WINDOWS_SKIPS = {
    "test_agent_hook.py": _HOOK,
    "test_agent_hooks_install.py": _HOOK,
    "test_gemini_extension.py": _HOOK,
    "test_liveness.py": "a simulation of process groups, signals and macOS priorities",
    "test_cli.py::test_a_command_killed_by_a_signal_exits_128_plus_the_signal": _SIGNALS,
    "test_cli.py::test_a_signal_that_arrives_while_the_command_is_started_ends_the_command": _SIGNALS,
    "test_cli.py::test_awake_rejects_a_missing_command_after_separator": _REFUSED,
    "test_cli.py::test_awake_without_a_command_keeps_the_requested_hold": _REFUSED,
    "test_cli.py::test_awake_rejects_minutes_that_are_not_a_positive_number": _REFUSED,
    "test_cli.py::test_awake_holds_for_at_least_one_second": _REFUSED,
    "test_cli.py::test_awake_number_points_to_minutes_flag": _REFUSED,
    "test_cli.py::test_awake_separator_still_runs_numeric_command": _REFUSED,
    "test_cli.py::test_awake_says_so_when_the_inhibitor_refuses": _REFUSED,
    "test_cli.py::test_a_refused_awake_leaves_an_older_hold_alone": _REFUSED,
    "test_cli.py::test_awake_hold_goes_on_after_loadcap_ends": _REFUSED,
    "test_install.py::test_service_file_survives_a_homebrew_upgrade": _SERVICE,
    "test_install.py::test_install_without_loading_writes_the_service_file": _SERVICE,
    "test_install.py::test_init_after_an_upgrade_restarts_the_running_agent": _SERVICE,
    "test_install.py::test_no_unit_is_written_without_a_user_session": _SERVICE,
    "test_service.py::test_unloading_waits_until_the_old_coordinator_is_gone": _SERVICE,
    "test_procs.py": "finds what agents start, to slow it: not done on Windows",
    "test_training_client.py": "the training client is not there yet on Windows",
    "test_relaunch_gate.py::test_only_config_json_or_the_environment_turn_it_on": _RELAUNCH,
    "test_relaunch_gate.py::test_a_fresh_coordinator_refuses_it_over_http_and_never_runs_resume_cmd": _RELAUNCH,
    "test_run_nested.py::test_a_nested_run_uses_the_lease_around_it": _SH,
    "test_run_nested.py::test_a_nested_run_keeps_the_exit_code": _SH,
    "test_run_nested.py::test_the_variable_alone_does_not_switch_queueing_off_and_a_killed_wait_ends": _SIGNALS,
    "test_run_retry.py::test_a_command_run_directly_gets_our_signals_and_keeps_its_exit_code": _SIGNALS,
    "test_run_retry.py::test_a_real_coordinator_killed_and_started_again": _SH,
    "test_run_retry.py::test_a_signal_during_the_request_for_the_lease_leaves_nothing_behind":
        "os.kill there ends the process at once, here pytest itself",
    "test_leftovers.py": _REFUSED,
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
    "test_doctor.py::test_missing_helpers_are_optional_and_old_ones_are_not": "the helpers are for macOS",
    "test_doctor.py::test_the_token_counts_as_the_coordinator_counts_it": "a file's mode says nothing about its readers there",
    "test_doctor.py::test_the_start_at_login": _SERVICE + "; test_unsupported.py has the Windows one",
    "test_unsupported.py::test_a_memory_limit_is_refused_and_the_default_is_left_out": _SH,
}
# (these can't even be imported there: pty, os.getuid)
collect_ignore = ["test_init_asks.py", "test_max_ram.py"] if os.name == "nt" else []


if os.name == "nt":
    from loadcap import windows
    windows.LOGIN_NAME = "loadcap-unit-tests"       # (never the user's own entry under Startup apps)


def pytest_addoption(parser):
    parser.addoption("--part", metavar="K/N", help="run only part K of the tests, divided into N parts that take equally long")


def pytest_configure(config):
    part = config.getoption("--part")
    try:
        parts.which("1/1" if part is None else part)        # (an empty one is a mistake too)
    except ValueError:
        raise pytest.UsageError("--part: 1/3, 2/3 or 3/3, for example, not %r" % part)


def pytest_collection_modifyitems(config, items):
    if config.getoption("--part"):
        k, n = parts.which(config.getoption("--part"))
        mine = [part == k for part in parts.divide([item.name for item in items], n)]
        config.hook.pytest_deselected(items=[item for item, yes in zip(items, mine) if not yes])
        items[:] = [item for item, yes in zip(items, mine) if yes]
    for item in items if os.name == "nt" else ():
        file = os.path.basename(str(item.fspath))
        why = WINDOWS_SKIPS.get(file) or WINDOWS_SKIPS.get("%s::%s" % (file, getattr(item, "originalname", None) or item.name))
        if why:
            item.add_marker(pytest.mark.skip(reason="Windows: " + why))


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
def plain_ram(monkeypatch):
    """A test that says how much RAM is free means exactly that: how this Mac's memory is divided up plays no part."""
    from loadcap import sysmon
    monkeypatch.setattr(sysmon, "_ram_kinds", lambda: {})


@pytest.fixture(autouse=True)
def no_name_lookup(monkeypatch):
    """http.server.HTTPServer asks for the name of 127.0.0.1 when it starts, which takes 35 s on a Mac CI runner."""
    monkeypatch.setattr(socket, "getfqdn", lambda name="": name)
