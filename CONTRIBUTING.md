# Contributing to loadcap

Thanks for your interest. loadcap is early (0.1.x, macOS first, Linux core) and small enough that one
person can read all of it. Bug reports, Linux and hardware testing, documentation fixes and focused pull
requests are all welcome. [docs/ROADMAP.md](docs/ROADMAP.md) lists work that is wanted.

## Ground rules

- **Never test against port 7777 or `~/.loadcap`.** That is the default instance, the one that governs
  real jobs on your machine (and maybe your agents right now). All tests start isolated coordinators
  with a temporary home folder and database on another port (`tests/instance.py`). Do not set
  `LOADCAP_HOME` to `~/.loadcap` in tests, and do not start the app (its lifespan opens the database in
  `LOADCAP_HOME`) without `LOADCAP_HOME` pointing at a temporary folder.
- **Only signal processes your test started**, and leave nothing stopped. The test helpers do this for
  you; new tests should use them.
- Keep the core free of new runtime dependencies (today: `fastapi`, `uvicorn`, `psutil`). The training
  client (`loadcap/client.py`) must keep working with the standard library alone.
- Python 3.9 is the oldest supported version.

## Development setup

```bash
git clone https://github.com/Ibrahem-al/loadcap
cd loadcap
python3 -m venv .venv && .venv/bin/pip install --upgrade pip   # pip >= 21.3 is needed for editable installs
.venv/bin/pip install -e '.[dev]'
```

Run the coordinator you are working on in the foreground, isolated from your real one:

```bash
.venv/bin/python tests/instance.py --port 7801    # temporary home, prints its URL; Ctrl-C stops it
```

Point the CLI at it with `LOADCAP_PORT=7801` and `LOADCAP_HOME=<the temporary home it printed>`.

## Tests and lint

```bash
make test PY=.venv/bin/python    # pytest unit tests + every regression suite (tests/run_all.py)
make lint PY=.venv/bin/python    # ruff
```

(`make` uses `python3` unless you pass `PY`, or activate the virtual environment first.)

`tests/run_all.py` runs each suite against its own isolated coordinator on a free port. Useful options:

```bash
.venv/bin/python tests/run_all.py --list          # the suites
.venv/bin/python tests/run_all.py smoke e2e       # names containing smoke or e2e
.venv/bin/python tests/run_all.py -j 5            # five suites at a time, as in CI on a Mac
LOADCAP_TEST_LOGS=/tmp/loadcap-logs .venv/bin/python tests/run_all.py   # keep each suite's full output
```

Each filter must match at least one suite name, even if that suite is skipped on your platform.
An unknown filter exits with code 2 before any suite starts. Use `--list` to check the names.

The full run takes a while and keeps several cores busy. If loadcap is installed on your machine, you
can run it through loadcap like any other heavy command; the test runner clears the job variables a
parent `loadcap run` sets, so the tests never attach to your real coordinator:

```bash
loadcap run --cpu 4 --ram 4 --label "loadcap tests" -- make test PY=.venv/bin/python
```

Some suites exercise macOS process behaviour (background priority, the fan limit). Changes to
`loadcap/core/throttle.py`, `guard.py` or `fans.py` should keep `tests/test_fast_throttle.py` and
`tests/test_review_fixes.py` passing on macOS. Coordinator fixes from the pre-release reviews have
checks in `tests/test_review_fixes.py` (client and relay fixes in `tests/harness/`); please add one for
new safety-relevant behaviour too.

## Dashboard

```bash
cd web && npm ci && npm run build      # builds into loadcap/dashboard (served by the coordinator)
```

For live development, run the coordinator with `LOADCAP_DEV=1` (it then also accepts the Vite dev
server's origin) and start `npm run dev` in `web/`; it proxies API calls to
`127.0.0.1:$LOADCAP_PORT` (default 7777, so set `LOADCAP_PORT` to your isolated instance's port).

If you touch anything that may appear in the read-only public page, also run:

```bash
cd web && npm run build:public && npm run check:public
```

`check:public` fails if a control endpoint or a local-only setting ends up in the public bundle.

## macOS helpers

The Swift helpers in `loadcap/helpers/` are compiled by `loadcap install`. To compile them by hand:

```bash
swiftc -O -o /tmp/sleepwatch loadcap/helpers/sleepwatch.swift
swiftc -O -o /tmp/fanwatch loadcap/helpers/fanwatch.swift
```

`fanwatch` only reads SMC keys; keep it read-only.

## Code style

- `ruff check .` must pass (line length 130; see `pyproject.toml`).
- Match the surrounding code: comments explain why, and safety rules (who may be signalled, what may be
  published) are stated where they are enforced.
- Any signal the coordinator sends goes through `_signal_job` (`loadcap/core/guard.py`) or
  `_throttle_signal` (`loadcap/core/throttle.py`). Do not add a third place. (Two commands are processes of their own and
  have their own: `loadcap leftovers --stop` in `Stopping`, `loadcap/leftovers.py`, and `loadcap run`, which passes signals on
  to its command and ends a job over its `--max-ram` in `loadcap/job_memory.py`.)
- Anything that may leave the machine goes through the public snapshot allowlist and the scrubber
  (`loadcap/core/snapshot.py`, `loadcap/core/scrub.py`).

## Commits and pull requests

- Write commit messages in the imperative, sentence case, without a type prefix, for example
  `Test the relay-token isolation against the new token sources`. Explain the why in the body when it
  is not obvious.
- Keep pull requests focused: one change, with its tests and documentation. Update `CHANGELOG.md` under
  an `Unreleased` heading for user-visible changes.
- Fill in the pull request template, including how you tested (and on which OS).
- By contributing you agree that your contribution is licensed under the Apache License 2.0, the
  project's license.

## Filing issues

- **Bugs:** use the bug report form. Include your OS and version, Python version, `loadcap --version`,
  the output of `loadcap status`, and the relevant lines of `~/.loadcap/logs/coordinator.log` (also
  under the systemd user unit, which appends to that file). Remove anything private first.
- **Ideas:** use the feature request form and describe the problem before the solution.
- **Security problems:** do not open a public issue. Use GitHub private vulnerability reporting, see
  [SECURITY.md](SECURITY.md).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md) in all project spaces.
