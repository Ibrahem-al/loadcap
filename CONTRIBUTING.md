# Contributing to loadcap

Bug reports, tests on other hardware, better documentation and small pull requests are welcome. You don't need to have used loadcap before.

## Your first pull request

1. Pick an [open good first issue](https://github.com/Ibrahem-al/loadcap/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).
   Each names the place in the code, what should happen and how to check it. Some need a system or an editor rather than code.
2. Comment that you are taking it. You don't have to wait for an answer: the first comment has the task. If somebody has written before you
   or a pull request is linked in the issue, take another one. Load the page again before you start: new tasks are often taken within minutes.
   One task at a time, please. If it doesn't work out, say so.
3. [Set up the project](#development-setup). Write the test first and see it fail, then make the change.
   To change only a text, use the pencil button of the file on GitHub: no setup, no test.
4. Run the tests named in the issue and `.venv/bin/python -m ruff check .`. If it names no test file, look in `tests/unit/` for one about
   the same part, or add one. Other tests may expect what you have changed: `git grep -n "job_id" -- tests`, with your name in place of `job_id`,
   finds them. GitHub runs all the others on your pull request. The first time they wait until a maintainer has started them.
   If a test fails that has nothing to do with your change, leave it as it is and name it in the pull request, with your system.
5. If users will notice the change, add a line under `Unreleased` in `CHANGELOG.md` that ends with `Thanks to @your-username (#123).`,
   with the number of your pull request. Or leave it to us.
6. [Commit, push and open the pull request](#commits-and-pull-requests).

You can use a coding agent. Say so in the pull request, and check yourself that the change does what the issue asks.
For a problem or an idea that isn't listed, [open an issue](#filing-issues) first. Larger projects are in the [roadmap](docs/ROADMAP.md).

### After it is merged

Your change is in `main` at once and reaches users with the next release. Releases have no fixed dates. The changelog and the release notes name you.
[How a release is made](docs/releasing.md)

- **Another one?** Take the next open task. If you want something larger, say so in your pull request, with what you like to work on: we look for
  a part that fits and write down what we know about it. Tasks marked "help wanted" without "good first issue" are the larger ones.
- **Do you use Claude Code or Codex?** loadcap is in the folder that you have set up. This says whether your agents' builds and tests ran at the same
  time in the last 7 days. It [reads their logs](docs/look.md#before-you-use-it-loadcap-overlaps) on your computer, writes nothing and sends nothing:

  ```bash
  .venv/bin/python -m loadcap overlaps
  ```

  It also says when you don't need loadcap.
- **Do they get in each other's way, or do builds in several terminals?** Then [try loadcap](README.md#quickstart) with your own project.
  What got in your way is worth as much as code: tell us in the [discussion](https://github.com/Ibrahem-al/loadcap/discussions/103),
  one sentence is enough. If you want to repair it yourself, that is your next task.

## Development setup

You need Git, Python 3.9 or newer and about 100 MB. It takes a minute or two, and nothing is installed outside the folder.
On Debian or Ubuntu first run `sudo apt install git python3-venv`. Then, on macOS or Linux:

```bash
git clone https://github.com/Ibrahem-al/loadcap
cd loadcap
git switch -c my-change
python3 -m venv .venv && .venv/bin/pip install --upgrade pip
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -q tests/unit/test_cli.py::test_version_flag
```

The last line should end with `1 passed`. While you work, run the test file of the part you change, and the linter:

```bash
.venv/bin/python -m pytest -q tests/unit/test_cli.py
.venv/bin/python -m ruff check .
```

A Mac without Apple's command line tools offers to install them at the first `git` or `python3`. Their Python is new enough.

On Windows (experimental), in PowerShell. If `py` is not found, write `python`:

```powershell
git clone https://github.com/Ibrahem-al/loadcap
cd loadcap
git switch -c my-change
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e '.[dev]'
.venv\Scripts\python.exe -m pytest -q tests/unit/test_cli.py::test_version_flag
```

For the other commands on this page, write `.venv\Scripts\python.exe` in place of `.venv/bin/python` and of `python3`. Some tests don't run on Windows. If pytest says `skipped`, it has checked nothing: `-rs` shows why. Say so in the pull request, or pick another task.

## Ground rules

- **Never test against port 7777 or `~/.loadcap`.** They belong to the loadcap that runs real jobs on your computer. The tests start
  coordinators of their own, with a temporary home and another port (`tests/instance.py`). If you start one by hand, set `LOADCAP_HOME` to a
  temporary folder.
- **Only signal processes your test started**, and leave nothing stopped. The test helpers do this for you.
- **No new runtime dependencies** (today: `fastapi`, `uvicorn`, `psutil`). The training client `loadcap/client.py` needs only the standard library.
- **Python 3.9** is the oldest supported version.
- **An agent, a tool or a CI system gets code of its own only when somebody who uses it asks for it** and can try it again after its updates, or when
  `tests/other_agents_trial.py` can try the real program without an account, as it does every week. When a foreign
  format changes, a command could otherwise get past a person's own rule without a word. For everything else there are the
  [rules block](docs/agent-integration.md#the-rules-block), the [shims](docs/agent-integration.md#shims-for-everything-without-a-hook)
  and [`.loadcap.json`](docs/run.md#the-project-file-loadcapjson).

## Try the CLI by hand (optional)

Start a temporary coordinator in one terminal:

```console
$ .venv/bin/python tests/instance.py --port 7801
test instance up: http://127.0.0.1:7801 (home /tmp/loadcap-test-abc123)
```

In a second terminal, use the path behind `home`, without the bracket:

```bash
export LOADCAP_PORT=7801 LOADCAP_HOME=/tmp/loadcap-test-abc123
unset LOADCAP_URL
.venv/bin/loadcap limits --jobs 1
.venv/bin/loadcap run -- sleep 10 &
sleep 1
.venv/bin/loadcap run -- echo "it works"
```

The last command says what it waits for, and starts when the `sleep` has ended. That is what loadcap does for the builds of several agents.

In Windows PowerShell 5.1 or PowerShell 7, open two terminals in the repository root:

```powershell
# First terminal
.venv\Scripts\python.exe tests\instance.py --port 7801

# Second terminal: replace the example path with the one printed after "home".
$env:LOADCAP_PORT = '7801'
$env:LOADCAP_HOME = 'C:\Users\you\AppData\Local\Temp\loadcap-test-abc123'
Remove-Item Env:LOADCAP_URL -ErrorAction SilentlyContinue
.venv\Scripts\loadcap.exe status
.venv\Scripts\loadcap.exe run -- .venv\Scripts\python.exe -c "print('it works')"
```

Ctrl-C in the first terminal stops the coordinator and removes the temporary folder.
Close the second terminal to discard the temporary settings.

## Tests and lint

`make test` runs everything: the unit tests and the regression suites. That takes several minutes, and you rarely need it. A new
Debian or Ubuntu has no `make`: `sudo apt install make`. For all suites
have Node.js on your PATH (CI uses version 24); without it `relay-compat` is skipped. `make lint` runs ruff.

`tests/run_all.py` runs the suites, each against a coordinator of its own on a free port:

| Command | What it does |
|---|---|
| `.venv/bin/python tests/run_all.py --list` | lists the suites |
| `.venv/bin/python tests/run_all.py smoke e2e` | runs those with smoke or e2e in the name |
| `.venv/bin/python tests/run_all.py -j 5` | runs five at a time |
| `LOADCAP_TEST_LOGS=build/loadcap-logs .venv/bin/python tests/run_all.py` | keeps each suite's full output |

After a change to `loadcap/core/throttle.py`, `guard.py` or `fans.py`, run `tests/test_fast_throttle.py` and `tests/test_review_fixes.py`
on macOS (`run_all.py fast-throttle review-fixes`). New behaviour that keeps people safe needs a check in `tests/test_review_fixes.py`.

After a change to a heading or a link in the docs, `python3 scripts/check_docs_links.py` names every link that leads nowhere. A heading
that is renamed or moved leaves an `<a id="its-old-anchor"></a>` behind, because other sites link to it.

## Dashboard

You need Node.js and npm. The built files in `loadcap/dashboard/` belong into your pull request, and CI compares them:

```bash
(cd web && npm ci && npm run build)
```

On Windows, run the commands of this section in Git Bash, which comes with Git, and write `.venv/Scripts/python.exe`
for the Python there. They don't work in PowerShell.

To see changes live, start a temporary coordinator that lets the development page in:

```bash
.venv/bin/python tests/instance.py --port 7801 --dev
```

Then run this in a second terminal, and open `http://localhost:5173`. Ctrl-C stops each of the two.

```bash
(cd web && LOADCAP_PORT=7801 npm run dev -- --port 5173 --strictPort)
```

Two more checks:

- `(cd web && npm run check:keyboard)` opens the built page in Chrome, without a window, and fails if the keyboard's focus gets lost or a
  screen reader isn't told. Set `CHROME` if yours is in an unusual place.
- `(cd web && npm run build:public && npm run check:public)` is for changes to the read-only public page. It fails if something that only the
  local page may have ends up in it.

## The table "Can I run two at once?"

To [add a developer tool](bench/together/README.md#add-a-tool) to the [table](https://ibrahem-al.github.io/loadcap/run-two-at-once/), measure it twice at once
at least 10 times, put the result into a JSON file in `bench/together/` and run `python3 scripts/together.py`. To correct an entry, from Linux or Windows
too, change its JSON file in the same way.

## macOS helpers

To check the Swift helpers, compile them without installing anything:

```bash
mkdir -p build
swiftc -O -o build/sleepwatch loadcap/helpers/sleepwatch.swift
swiftc -O -o build/fanwatch loadcap/helpers/fanwatch.swift
```

`fanwatch` only reads the fans' sensors; keep it read-only.

## Code style

- `ruff check .` must pass (line length 130). Match the code around yours; comments say why.
- **Signals** from the coordinator go through `_signal_job` (`loadcap/core/guard.py`) or `_throttle_signal` (`loadcap/core/throttle.py`). Don't
  add a third place. Commands that are processes of their own have theirs: `loadcap/leftovers.py`, `loadcap/job_memory.py` and `loadcap/run_guard.py`.
- **What may leave the computer** goes through the public snapshot's allowlist and the scrubber (`loadcap/core/snapshot.py`, `loadcap/core/scrub.py`, `loadcap/credentials.py`).

## Commits and pull requests

1. Everybody can see the name and email address in a commit. Set them once in your clone. If Git has none, it stops at the commit or, on
   a Mac, may use your full name. [GitHub's email settings](https://github.com/settings/emails) show an address for you that keeps yours private.

   ```bash
   git config user.name "YOUR-USERNAME"
   git config user.email "12345678+YOUR-USERNAME@users.noreply.github.com"
   ```

2. Look at what you changed, and commit it. The message says what the commit does, and why if that isn't obvious.

   ```bash
   git status
   git add --all
   git commit -m "Let agents ask about a GPU job"
   ```

   `git show` shows the commit. Some editors and agents change more than you asked for:

   - `old mode 100755`, `new mode 100644`: the file can't be started as a program any more. `chmod +x FILE` repairs it, on Windows
     `git update-index --chmod=+x FILE`.
   - The first line of a file has changed, but looks the same: there is an invisible mark in front of it. Save the file as "UTF-8", not as
     "UTF-8 with BOM".

   After a repair: `git commit -a --amend --no-edit`.

3. [Fork loadcap](https://github.com/Ibrahem-al/loadcap/fork) on GitHub, and send your branch there:

   ```bash
   git remote add fork https://github.com/YOUR-USERNAME/loadcap.git
   git push -u fork HEAD
   ```

   If Git asks for a password, the one of your GitHub account doesn't work. Install the [GitHub CLI](https://cli.github.com), run
   `gh auth login` once, choose HTTPS and say yes to Git, then push again. Or paste a
   [token](https://github.com/settings/tokens/new?scopes=public_repo&description=loadcap) as the password.
4. Open the link that `git push` prints. The pull request goes to `main` of `Ibrahem-al/loadcap`. Fill in the template: what you ran, on which
   system, and `Fixes #83` with the number of your issue.

To change something afterwards, commit again and run `git push`: the pull request follows.

One change per pull request, with its tests and documentation. [What a reviewer looks at](docs/reviewing.md). Reviews of other people's pull
requests are welcome too. Your contribution is licensed under the Apache License 2.0, like the project.

## Filing issues

- **Bugs:** use the form. It asks for your system, `loadcap --version`, `loadcap status` and the end of `~/.loadcap/logs/coordinator.log`.
  Remove anything private first.
- **Ideas:** describe the problem before the solution.
- **Security problems:** not in a public issue, but [in private](SECURITY.md).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).
