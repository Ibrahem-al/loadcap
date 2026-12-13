# Refactor baseline

Before the code was moved into the `loadcap` package and `core.py` was split into modules, the
existing regression suites were run against the original single-file layout so the refactor could be
checked against them. All runs used an isolated coordinator on a non-default port with a temporary
home directory and database. None of them touched a live instance.

Machine: Apple Silicon Mac, 18 cores, 64 GB RAM, macOS, system Python 3.9.6.

| Suite | Result before the refactor |
|---|---|
| `tests/test_review_fixes.py` (in-process `Core` checks plus HTTP checks on its own instance) | 194 of 212 passed |
| `tests/test_fast_throttle.py` | 16 of 16 passed |
| `tests/smoke_api.py` (API contract against an isolated instance) | pass |
| `tests/e2e_local.py` (real training processes: pause, resume, sleep/wake, guard, kill) | 27 of 27 passed |
| `client selftest` (kill -9 mid-run, resume, compare weights bit for bit) | pass |

The 18 `test_review_fixes.py` checks that failed already failed before any change was made. They were
written for an older version of the fan-limit and throttling code, and later commits deliberately
changed that behaviour. For example, the test expects the fan limit to wait 30 s before acting, while
the code now waits `HEAT_OVER_S = 6` s; the newer `test_fast_throttle.py` covers the current behaviour.
The same 18 failed in two separate runs:

```
test_30_a_group_the_coordinator_started_is_stopped_as_a_group_until_no_member_is_left
test_30_signal_authority_is_never_read_from_the_database
test_80_over_the_limit_slows_jobs_level_by_level
test_80_only_processes_the_coordinator_may_signal_are_slowed
test_80_nothing_is_left_stopped
test_80_jobs_are_paused_for_heat_and_resumed_when_it_is_cool
test_97_a_process_that_attaches_to_another_job_takes_its_authority_along
test_111_the_control_docs_carry_the_throttle_level
test_102_only_what_this_coordinator_stopped_or_backgrounded_is_undone
test_102_processes_..._guard_covers_are_left_alone
test_104_the_plan_is_enabled_only_with_a_watchdog_that_knows_each_process
test_108_a_sensor_that_cannot_be_read_is_not_a_quiet_fan
test_109_the_release_threshold_follows_the_fans_minimum
test_110_on_the_way_out_dashboards_are_let_go_and_nothing_stays_slowed
test_133_a_process_someone_else_stopped_is_never_sliced_or_continued
test_133_a_group_with_a_stopped_member_is_never_sliced
test_133_slicing_waits_while_the_battery_guards_answer_is_old_or_failed
test_135_the_guard_stops_a_launched_group_whose_leader_has_exited
```

Each later refactoring step is checked against this baseline: the same checks must pass, and no
check that passed before may fail.

## After the extraction and the split

| Step | `test_review_fixes.py` | Other suites |
|---|---|---|
| Original layout (above) | 194 / 212 | all pass |
| Renamed and de-personalized package (5 checks of removed shell scripts and 1 of a removed private integration dropped) | 190 / 207, the same 17 stale checks failing | all pass |
| `core.py` split into the `loadcap.core` package | 190 / 207, identical failing set | all pass |
| 15 stale checks updated to the current behaviour, 1 bug fixed (see below) | 207 / 207 | all pass |

The bug: `_group_state` reaped the leader of a launched process group while other members were still
running, after which the guard could no longer signal that group. Two of the stale checks
(`test_30_..._until_no_member_is_left`, `test_135_..._whose_leader_has_exited`) were failing because of it.

One thing the baseline turned up: a test run under a parent `loadcap run` / `mlp run` wrapper inherits
that wrapper's job id environment variable, and the training client then tries to attach to a job that
does not exist on the test instance. The test runner now clears those variables before it starts.
