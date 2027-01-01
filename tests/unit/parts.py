"""Tests divided among several computers: `pytest --part 2/3 ...` runs the second of three parts (conftest.py; ci.yml uses it)."""

# How long the longest tests take on GitHub's computers, in seconds. It only makes the parts equally long: a test that isn't here,
# or takes longer than it says here, runs all the same.
SECONDS = {
    "test_a_paused_command_runs_on_when_the_coordinator_goes_and_is_held_again_when_it_is_back": 12,
    "test_the_cpu_cap_holds_the_jobs_back_shares_it_out_and_lets_them_go": 14,
    "test_after_shutdown_the_port_is_free_also_in_a_virtual_environment": 13,
    "test_a_second_command_waits_for_the_cores_of_the_first": 8,
    "test_the_cpu_cap_is_lifted_when_the_coordinator_is_killed": 8,
    "test_what_starts_processes_all_the_time_is_held_completely": 8,
    "test_a_timeout_in_these_tests_ends_what_holds_the_pipes": 8,
    "test_run_starts_the_coordinator_and_shutdown_stops_it": 7,
    "test_a_job_is_followed_after_the_coordinator_was_restarted": 4,
    "test_pause_holds_the_whole_tree_and_resume_continues_it": 5,
    "test_install_starts_the_coordinator_at_login_and_uninstall_undoes_it": 5,
    "test_a_killed_loadcap_run_takes_its_command_with_it": 3,
    "test_cpu_time_and_memory_of_a_whole_tree_are_read": 4,
    "test_a_startup_entry_of_that_name_that_is_not_ours_is_left_alone": 4,
    "test_npm_works": 5,
    "test_awake_ends_by_itself_and_when_its_process_is_killed": 7,
    "test_a_pause_that_did_not_work_is_not_called_one": 2,
    "test_the_exit_code_is_kept": 2,
    "test_ctrl_c_and_ctrl_break_reach_the_command_once_and_its_exit_code_is_kept": 2,
}
OTHERS = 0.5


def which(text):
    """"2/3" -> (2, 3)"""
    part, of = (int(n) for n in text.split("/"))
    if not 1 <= part <= of:
        raise ValueError(text)
    return part, of


def divide(names, of):
    """The number of the part (1 to `of`) for each of these tests. The longest first, each to the part that has least so far: with the same
    names every computer comes to the same answer, so together they run every test, and none twice."""
    seconds = [SECONDS.get(name.split("[")[0], OTHERS) for name in names]
    total, part = [0.0] * of, [0] * len(names)
    for i in sorted(range(len(names)), key=lambda i: (-seconds[i], i)):
        least = total.index(min(total))
        total[least] += seconds[i]
        part[i] = least + 1
    return part
