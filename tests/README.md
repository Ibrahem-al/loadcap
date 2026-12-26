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
| `codex_sandbox.py` | by hand only: `loadcap run` in the real sandbox of Codex CLI (needs `codex`; no login, no model) |

`unit/liveness_sim.py` simulates a whole machine (processes, memory, clock) around the real coordinator and
does random things to it. A few fixed seeds run with the unit tests; to search for new problems, and to shrink
one to its smallest case:

```bash
python tests/unit/liveness_sim.py --seeds 0:200 --ticks 250
python tests/unit/liveness_sim.py --seeds 17 --ticks 250 --shrink --log
```

Every suite runs on macOS and Linux. Checks of macOS-only mechanisms (background priority through
`taskpolicy`, the private memory footprint) record the same decisions on Linux with the platform probe
faked, and nothing is run for real.