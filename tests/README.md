# Tests

```bash
make test                          # pytest unit tests + every regression suite
python -m pytest -q                # unit tests only (tests/unit)
python tests/run_all.py            # regression suites, each against its own isolated coordinator
python tests/run_all.py smoke e2e  # some of them
python tests/instance.py           # start an isolated coordinator by hand (prints its URL)
```

Nothing here talks to a coordinator on port 7777 or touches `~/.loadcap`: every suite gets a coordinator
on a free port with a temporary `LOADCAP_HOME` and database (`tests/instance.py`), and such a test
instance never reads the relay token, never calls the kaggle CLI, never runs the sleep watcher or the
fan monitor and never asks a peer throttler. The runner also clears the job variables a parent
`loadcap run` sets (`LOADCAP_JOB_ID`, ...), so the suites can themselves be run under `loadcap run`.

| Suite | What it covers |
|---|---|
| `test_review_fixes.py` | one or more checks per numbered coordinator issue (a fixed bug or a deliberate behaviour) (in-process `Core` on temp databases, plus HTTP checks on its own instance) |
| `test_fast_throttle.py` | fast fan limit, CPU cap, freeze-pause, stop, boot re-adoption, descendant walk, external cap file, signal-gate invariants |
| `smoke_api.py` | API contract against a running instance |
| `e2e_local.py` | real training processes: pause/resume, session pause, kill, simulated sleep/wake, guard, pause-all, privacy |
| `loadcap/selftest.py` | kill -9 mid-run, resume, compare weights bit for bit with an uninterrupted run |
| `harness/test_client_items*.py` | the training client against stub relay and coordinator servers (also with `requests` disabled) |
| `harness/harness_relaunch_stale.py` | a relaunch right after Resume, with the real client and a stub relay |
| `harness/test_relay_compat.py` | the real client against the relay code in `relay/`, served locally (needs node) |
| `harness/harness_smoke_leak.py` | the smoke test never prints a token when a check fails |
| `unit/` | CLI, agent rules installer, service files, start/stop safety, the sandbox queue and attacks on it, and `test_liveness.py`: the queue, the guard, pauses and stops on a simulated machine |
| `order_sim.py` | by hand: the order of the queue, by age against agents that take turns, on many made-up mixes of jobs (`unit/test_order.py` runs a few) |
| `claude_code.py` | by hand, and on Windows in `windows-agent.yml`: the hook in the real Claude Code, with a stand-in for the model (needs `claude` and `npm`; no login) |
| `unit/test_for_tool_makers.py` | what other people's tools build on, and the code of `docs/for-tool-makers.md`. TypeScript, Go and Rust only where `node`, `go` and `cargo` are; Rust fetches a crate, so only on CI or with `LOADCAP_TEST_CARGO=1` |
| `other_agents_trial.py` | by hand, and every week in `agents.yml`: the hook in each other agent, newest version, with a stand-in for the model (`stand_in_model.py`; needs `node`; no login). `scripts/agent_watch.py` makes one issue of what fails |
| `chaos.py` | by hand: real processes and real trouble, see below |
| `soak.py` | by hand: hours of normal use, and whether the coordinator's memory, handles, threads, lists or database grow (`--hours 3`) |
| `codex_sandbox.py` | by hand only: `loadcap run` in the real sandbox of Codex CLI (needs `codex`; no login, no model) |

## On Windows

After [development setup](../CONTRIBUTING.md#development-setup), run these from the repository root in PowerShell:

```powershell
.venv\Scripts\python.exe -m pytest -q -rs tests/unit/test_cli.py
.venv\Scripts\python.exe tests/run_all.py
```

The CLI tests run `sh.exe` and `echo.exe`. If they aren't on `PATH`, the tests take those of Git for Windows (`usr\bin`).
Many tests skip on Windows. `-rs` shows why, and `WINDOWS_SKIPS` in `tests/unit/conftest.py` lists the reasons.
`tests/run_all.py` runs only `smoke` and prints `skip ... (POSIX only)` for the other suites.
Run the Windows-only `tests/unit/test_windows.py` alone on an idle machine because it measures CPU shares.
Some tests change the login startup entry and expect no existing loadcap entry.

## Liveness simulation

`unit/liveness_sim.py` simulates a whole machine (processes, memory, clock) around the real coordinator and
does random things to it. A few fixed seeds run with the unit tests; to search for new problems, and to shrink
one to its smallest case:

```bash
python tests/unit/liveness_sim.py --seeds 0:200 --ticks 250
python tests/unit/liveness_sim.py --seeds 17 --ticks 250 --shrink --log
python tests/unit/liveness_sim.py --queue --seeds 0:200 --ticks 150      # who is next: slots, priorities, turns, rules
```

Every suite runs on macOS and Linux. Checks of macOS-only mechanisms (background priority through
`taskpolicy`, the private memory footprint) record the same decisions on Linux with the platform probe
faked, and nothing is run for real.

## Real trouble

`chaos.py` does it with real processes: a coordinator of its own and real `loadcap run` commands whose jobs sleep. The coordinator is
killed, frozen, restarted, upgraded, or dies between two writes to its database. The disk is full and the clock is set (both are stand-ins, in
`chaos_site/`). `loadcap run` is killed, and jobs are paused, stopped and cancelled. In the end every command must have run once, with its own exit
code, no more at once than allowed, and with the right entry in the history. It needs about a tenth of a core.

```bash
python tests/chaos.py --minutes 20
python tests/chaos.py --seed 17                       # that trial again: the same choices, but real processes are never quite the same
python tests/chaos.py --points                        # each signal at each step of `loadcap run` (40 seconds)
python tests/chaos.py --minutes 20 --disk /mnt/small   # the loadcap home on a small disk of its own, which is really filled
git archive --prefix=old/ v0.6.0 loadcap | tar x      # and with an upgrade in the middle
python tests/chaos.py --minutes 20 --before old
```
