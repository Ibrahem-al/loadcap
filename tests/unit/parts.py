"""Tests divided among several computers: `pytest --part 2/3 ...` runs the second of three parts (conftest.py; tests.yml uses it). Each part has
whole files, so that a computer need not even read the others; only the tests of the files in BY_TEST are divided one by one.
`python parts.py 2/3` prints the files of a part.
And divided among the workers of pytest-xdist: the longest start first, so that none is left over when the other workers are done."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# How much work a file is on GitHub's computers, compared with the others (on Windows in seconds, elsewhere in seconds of the processor, which has
# no time to spare there). It only makes the parts equally long: a file that isn't here counts as OTHER_FILES, and runs all the same.
FILES = {
    "test_service.py": 44, "test_hook_commands.py": 39, "test_powershell_line.py": 38, "test_learned_sizes.py": 34,
    "test_dashboard_limits.py": 31, "test_limits.py": 31, "test_check.py": 26, "test_limits_lock.py": 21, "test_max_time.py": 18, "test_windows_hook.py": 16,
    "test_calculator.py": 14, "test_mcp.py": 14, "test_disk.py": 13, "test_instance.py": 13, "test_paused_in_queue.py": 13, "test_project_file.py": 13,
    "test_run_retry.py": 13, "test_cli.py": 12, "test_agent_hook.py": 11, "test_run_nested.py": 11, "test_run_ci.py": 10,
} if os.name == "nt" else {
    "test_for_tool_makers.py": 46, "test_sandbox_queue.py": 37, "test_gradle_init.py": 27, "test_run_endings.py": 23, "test_agent_hook.py": 17,
    "test_run_nested.py": 17, "test_service.py": 12, "test_other_agents.py": 10, "test_run_ci.py": 10, "test_sandbox_status.py": 10, "test_shims.py": 10,
    "test_check.py": 9, "test_hook_commands.py": 9, "test_limits.py": 9, "test_dashboard_limits.py": 8, "test_learned_sizes.py": 8,
    "test_powershell_line.py": 8, "test_max_wait.py": 7, "test_slots.py": 7, "test_max_time.py": 6, "test_run_guard.py": 6, "test_calculator.py": 5,
    "test_cli.py": 5, "test_hostile_projects.py": 5, "test_init_asks.py": 5, "test_instance.py": 5, "test_job_limits.py": 5, "test_run_retry.py": 5,
}
OTHER_FILES = 2 if os.name == "nt" else 1
NO_PART = {"test_liveness.py", "test_max_ram.py"}         # (tests.yml runs these two elsewhere)
BY_TEST = {"test_windows.py", "test_powershell_real.py", "test_git_bash_real.py", "test_windows_codex.py"}         # (long tests, on Windows only)

# How long the longest tests take on GitHub's computers, in seconds. It only makes the parts equally long, and says what starts first:
# a test that isn't here, or takes longer than it says here, runs all the same.
SECONDS = {
    "test_the_cpu_cap_holds_the_jobs_back_shares_it_out_and_lets_them_go": 14,
    "test_a_paused_command_runs_on_when_the_coordinator_goes_and_is_held_again_when_it_is_back": 10,
    "test_what_starts_processes_all_the_time_is_held_completely": 8,
    "test_a_timeout_in_these_tests_ends_what_holds_the_pipes": 8,
    "test_awake_ends_by_itself_and_when_its_process_is_killed": 6.5,
    "test_the_cpu_cap_is_lifted_when_the_coordinator_is_killed": 6.5,
    "test_after_shutdown_the_port_is_free_also_in_a_virtual_environment": 5.5,
    "test_work_in_the_thread_pool_of_windows_stands_still_too": 4.5,
    "test_pause_holds_the_whole_tree_and_resume_continues_it": 4,
    "test_npm_works": 4,
    "test_cpu_time_and_memory_of_a_whole_tree_are_read": 4,
    "test_run_starts_the_coordinator_and_shutdown_stops_it": 4,
    "test_awake_inside_a_job_says_that_it_may_end_with_it": 4,
    "test_a_job_is_followed_after_the_coordinator_was_restarted": 2.5,
    "test_after_ctrl_c_what_the_command_has_started_can_clean_up": 2,
    "test_ctrl_c_and_ctrl_break_reach_the_command_once_and_its_exit_code_is_kept": 2,
    "test_a_pause_that_did_not_work_is_not_called_one": 2,
    "test_install_starts_the_coordinator_at_login_and_uninstall_undoes_it": 2,
    "test_shutdown_says_that_running_jobs_lose_their_cpu_limit": 1.5,
    "test_a_job_keeps_it_awake_without_the_coordinator_too": 1.5,
    "test_ctrl_c_while_waiting_gives_up_the_place_in_the_queue": 1.5,
    "test_a_thread_with_one_suspension_too_many_is_kept_for_the_next_try": 1.5,
    "test_the_limit_the_cpu_cap_and_a_pause_go_together": 1.5,
    "test_a_second_command_waits_for_the_cores_of_the_first": 1.5,
}
OTHERS = 0.4
# The same for the other files, where a test takes a fifth of a second on average. (The names are in more than one of them. One with its parameters counts before one without.)
LONG = {
    "test_a_changed_line_does_the_same[pwsh-0]": 45,            # test_powershell_real.py
    "test_a_changed_line_does_the_same[pwsh-1]": 45,
    "test_a_changed_line_does_the_same[powershell-0]": 35,
    "test_a_changed_line_does_the_same[powershell-1]": 35,
    "test_a_changed_line_does_the_same": 23,            # test_git_bash_real.py
    "test_real_npm_does_the_same[pwsh-0]": 32,
    "test_real_npm_does_the_same[pwsh-1]": 32,
    "test_real_npm_does_the_same[powershell-0]": 24,
    "test_real_npm_does_the_same[powershell-1]": 24,
    "test_real_npm_does_the_same": 20,
    "test_codex_a_changed_line_does_the_same_in_every_shell": 2,
    "test_a_build_is_compared_with_what_builds_alone_have_in_common": 15,
    "test_github_a_build_that_ignores_every_request_is_left_to_the_guard": 10,
    "test_a_paused_job_has_time_left_when_it_goes_on": 10,
    "test_github_with_shell_a_build_that_outlives_its_shell_keeps_the_place_and_is_ended": 7,
}
SHORT = 0.2
# Tests that stay together on one worker: the first one builds what the others use, and that takes longer than they do. A file, or what
# one parameter stands for in it. (On Windows neither Gradle's tests run nor those of the code for tool makers.)
TOGETHER = {} if os.name == "nt" else {
    "test_gradle_init.py": 40, "test_for_tool_makers.py[rust]": 40, "test_for_tool_makers.py[go]": 30, "test_for_tool_makers.py[python]": 12,
    "test_for_tool_makers.py[ts]": 12,
}


def which(text):
    """"2/3" -> (2, 3)"""
    part, of = (int(n) for n in text.split("/"))
    if not 1 <= part <= of:
        raise ValueError(text)
    return part, of


def _pieces(tests):
    """tests: (file, name) of each -> (seconds, the numbers of its tests) of each piece that stays in one place, the longest first"""
    pieces, together = [], {}
    for i, (file, name) in enumerate(tests):
        whole, (name, bracket, parameter) = name, name.partition("[")
        key = file if file in TOGETHER else file + bracket + parameter
        if key in TOGETHER:
            together.setdefault(key, []).append(i)
        else:
            pieces.append((SECONDS.get(name, OTHERS) if file == "test_windows.py" else LONG.get(whole, LONG.get(name, SHORT)), [i]))
    pieces += [(TOGETHER[key], numbers) for key, numbers in together.items()]
    return sorted(pieces, key=lambda piece: (-piece[0], piece[1]))


def _share_out(pieces, of):
    """The longest first, each to the one of `of` places that has least so far -> the pieces of each place"""
    total, places = [0.0] * of, [[] for _ in range(of)]
    for seconds, numbers in pieces:
        least = total.index(min(total))
        total[least] += seconds
        places[least].append(numbers)
    return places


def files(of):
    """{file: the number of its part (1 to `of`)} for the files that stay whole"""
    there = sorted(f for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py") and f not in BY_TEST)
    pieces = [(0 if f in NO_PART else FILES.get(f, OTHER_FILES), f) for f in there]
    places = _share_out(sorted(pieces, key=lambda piece: (-piece[0], piece[1])), of)
    return {f: n for n, place in enumerate(places, 1) for f in place}


def divide(tests, of):
    """tests: (file, name) of each -> the number of its part. With the same files and tests every computer comes to the same answer, so
    together they run every test, and none twice."""
    whole = files(of)
    part = [whole.get(file, 0) for file, _ in tests]
    singly = [i for i, n in enumerate(part) if not n]           # (also those of a file that is somewhere else)
    for n, place in enumerate(_share_out(_pieces([tests[i] for i in singly]), of), 1):
        for numbers in place:
            for at in numbers:
                part[singly[at]] = n
    return part


def longest_first(tests, workers):
    """The order for `pytest -n <workers> --dist=worksteal`, which gives each worker an equally long stretch of the list, and lets one that
    is done take from the end of another's: each stretch begins with its share of the long tests. -> the numbers of the tests"""
    long = [piece for piece in _pieces(tests) if piece[0] > SHORT]
    begins = [[i for numbers in place for i in numbers] for place in _share_out(long, workers)]
    moved = {i for numbers in begins for i in numbers}
    others = [i for i in range(len(tests)) if i not in moved]
    order, left = [], len(tests)
    for n, numbers in enumerate(begins):
        more = max(0, left // (workers - n) - len(numbers))       # (as xdist divides them)
        order += numbers + others[:more]
        del others[:more]
        left = len(tests) - len(order)
    return order + others


if __name__ == "__main__":
    k, n = which(sys.argv[1])
    print("\n".join(os.path.relpath(os.path.join(HERE, f)).replace(os.sep, "/") for f in sorted(BY_TEST | {f for f, part in files(n).items() if part == k})))
