# Contributing to loadcap

Bug reports, hardware testing, documentation fixes and focused pull requests are all welcome.
You don't need to have used loadcap before.

## Your first pull request

1. Pick an [open good first issue](https://github.com/Ibrahem-al/loadcap/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).
   Each one names the place in the code, what should happen and the test to run. If someone in the comments has
   taken it, choose another.
2. Leave a short comment that you are taking it, so nobody does it twice. You don't have to wait for an answer.
   Please take one task at a time. If it doesn't work out, say so and it is free again.
3. [Set up the project](#development-setup), make the change and add a test that fails without it.
   Only a text in `docs/` or the README? Then you need no setup and no test: use the pencil button of the file on GitHub.
4. Run the tests named in the issue and `.venv/bin/python -m ruff check .`. You don't need the full suite: GitHub runs it
   on your pull request. The first time, those checks wait until a maintainer has started them.
5. If users will notice the change, add a line under `Unreleased` in `CHANGELOG.md` and end it with
   `Thanks to @your-username (#123).` The number is that of your pull request: add it once it is open, or leave it to us.
   You are named in the release notes too.
6. [Open the pull request](#commits-and-pull-requests) and link the issue.

You can use a coding agent. Say so in the pull request, and check yourself that the change does what the issue asks.
Have you run into a problem that isn't listed, or do you have an idea? [Open an issue](#filing-issues) first.
Larger projects are in the [roadmap](docs/ROADMAP.md).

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

You need Git and Python 3.9 or newer, and about 100 MB. Nothing is installed outside the folder: no service, no dashboard
build. On Linux or macOS, paste this:

```bash
git clone https://github.com/Ibrahem-al/loadcap
cd loadcap
git switch -c my-change
python3 -m venv .venv && .venv/bin/pip install --upgrade pip
.venv/bin/pip install -e '.[dev]'
```

- Debian or Ubuntu: if `python3 -m venv` fails, `sudo apt install python3-venv` and run the line again.
- A Mac without Apple's command line tools offers to install them at the first `git` or `python3`. Their Python is new enough.

Try one small test first. You should see one passing test. Replace the path after `-q` with
the test file or test from your issue.

```bash
.venv/bin/python -m pytest -q tests/unit/test_cli.py::test_version_flag
```

On Windows (experimental), use PowerShell. If `py` is not found, write `python` instead.

```powershell
git clone https://github.com/Ibrahem-al/loadcap
cd loadcap
git switch -c my-change
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e '.[dev]'
.venv\Scripts\python.exe -m pytest -q tests/unit/test_cli.py::test_version_flag
```

Use `.venv\Scripts\python.exe` in place of `.venv/bin/python` for the other Python commands. Some tests don't run on
Windows, for example all of `test_agent_hook.py`. If pytest says `skipped`, it has checked nothing: add `-rs` to see why, and say
so in the pull request, or pick another task.

## Try the CLI by hand (optional)

In one terminal start a temporary coordinator. Leave it running while you try the CLI.

```bash
.venv/bin/python tests/instance.py --port 7801
```

It has a temporary home and prints its URL. Ctrl-C stops it.

In a second terminal in the repository root, replace the sample path with the path after
`home` in the first terminal's output. If 7801 is busy, choose another free port in both commands.

```bash
env -u LOADCAP_URL LOADCAP_PORT=7801 LOADCAP_HOME="/path/from/first/terminal" .venv/bin/loadcap status
```

You should see a `Machine:` line and the active jobs. Ctrl-C in the first terminal stops the
coordinator and removes its temporary folder. The automated tests start their own instances.

## Tests and lint

`make` picks up `.venv/bin/python` automatically when present, otherwise it uses `python3`.
For the full Linux or macOS run, have Node.js on your PATH (CI uses Node 24). Without it,
the runner skips `relay-compat` and can still report success.

```bash
make test
make lint
```

`make test` runs the pytest unit tests and every regression suite (`tests/run_all.py`), `make lint` runs ruff.

Without Make, run `.venv/bin/python -m pytest -q`, `.venv/bin/python tests/run_all.py` and
`.venv/bin/python -m ruff check .`. Windows runs the applicable unit tests and the smoke suite.

`tests/run_all.py` runs each suite against its own isolated coordinator on a free port. Useful options:

| Command | What it does |
|---|---|
| `.venv/bin/python tests/run_all.py --list` | lists the suites |
| `.venv/bin/python tests/run_all.py smoke e2e` | runs those with smoke or e2e in the name: smoke, smoke-leak and e2e |
| `.venv/bin/python tests/run_all.py -j 5` | five suites at a time, as in CI on a Mac |
| `LOADCAP_TEST_LOGS=build/loadcap-logs .venv/bin/python tests/run_all.py` | keeps each suite's full output |

Each filter must match at least one suite name, even if that suite is skipped on your platform.
An unknown filter exits with code 2 before any suite starts. Use `--list` to check the names.

The full run can take several minutes. To queue it through loadcap itself, keep the temporary
coordinator above running and use the same port and temporary home as for `status`. The test
helpers clear the parent job and session IDs.

```bash
env -u LOADCAP_URL LOADCAP_PORT=7801 LOADCAP_HOME="/path/from/first/terminal" \
  .venv/bin/loadcap run --cpu 3 --ram 4 --label "loadcap tests" -- make test
```

Some suites exercise macOS process behaviour (background priority, the fan limit). Changes to
`loadcap/core/throttle.py`, `guard.py` or `fans.py` should keep `tests/test_fast_throttle.py` and
`tests/test_review_fixes.py` passing on macOS. Coordinator fixes from the pre-release reviews have
checks in `tests/test_review_fixes.py` (client and relay fixes in `tests/harness/`); please add one for
new safety-relevant behaviour too.

## Dashboard

Use Node.js and npm. CI compares the generated dashboard with the committed files, so include
changes under `loadcap/dashboard/` in your pull request.

```bash
(cd web && npm ci && npm run build)
```

For live development, stop the test instance first. `tests/instance.py` clears `LOADCAP_DEV`,
so start the foreground server directly with a temporary home in one terminal.

```bash
(
  unset LOADCAP_DB LOADCAP_URL
  tmp=$(mktemp -d) || exit 1
  trap 'rm -rf "$tmp"' EXIT
  LOADCAP_HOME="$tmp" LOADCAP_PORT=7801 LOADCAP_DEV=1 .venv/bin/loadcap serve
)
```

In a second terminal start Vite with the same coordinator port. Open `http://localhost:5173`.
The coordinator accepts that development origin only when `LOADCAP_DEV=1`. Stop both with Ctrl-C.

```bash
(cd web && LOADCAP_PORT=7801 npm run dev -- --port 5173 --strictPort)
```

For changes to the read-only public page, build and check it too.

```bash
(cd web && npm run build:public && npm run check:public)
```

`check:public` fails if a control endpoint or a local-only setting ends up in the public bundle.

## macOS helpers

To check the Swift helpers on a Mac, compile them without installing a service.

```bash
mkdir -p build
swiftc -O -o build/sleepwatch loadcap/helpers/sleepwatch.swift
swiftc -O -o build/fanwatch loadcap/helpers/fanwatch.swift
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

The clone above points at the main repository. To send your branch from your own fork,
[fork loadcap](https://github.com/Ibrahem-al/loadcap/fork) and add the fork as a second remote.
After committing, replace `YOUR-USERNAME` with your GitHub username in these commands.

```bash
git remote add fork https://github.com/YOUR-USERNAME/loadcap.git
git push -u fork HEAD
```

Open a pull request from that branch to `Ibrahem-al/loadcap` on `main`. Link the issue.

- Write commit messages in the imperative, sentence case, without a type prefix, for example
  `Test the relay-token isolation against the new token sources`. Explain the why in the body when it
  is not obvious.
- Keep pull requests focused: one change, with its tests and documentation.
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
