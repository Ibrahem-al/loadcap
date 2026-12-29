# Agent integration

loadcap only governs work that goes through it. Coding agents use it when their instructions tell them
to run heavy commands with `loadcap run`. `loadcap agents` adds a short rules block to the instruction
files of the agents you choose. It is opt-in: nothing is written unless you run it.

For Codex CLI and Claude Code there is also a [hook](#the-hook-wrapping-heavy-commands-automatically) that
wraps heavy commands by itself, whether or not the agent remembered the rules.

| Agent | Rules block | Hook that wraps commands | Plugin |
|---|---|---|---|
| Codex CLI | yes | yes, after you trust it once; works in its default sandbox ([details](#codex-and-its-sandbox)) | yes |
| Claude Code | yes, and a skill | yes | yes |
| Gemini CLI | yes | not yet (it has a `BeforeTool` hook that could do the same) | no |
| Cursor | yes, per project | no | no |

## The rules block

The text lives in `loadcap/agents/rules.md`. `loadcap agents show` prints it between its markers, exactly
as it is written into instruction files:

```markdown
<!-- loadcap:begin -->
## Heavy commands go through loadcap

This machine runs loadcap, a local compute governor (`http://127.0.0.1:7777`). Several agents and long
jobs share the machine; loadcap hands out CPU/RAM so they don't push it into swap.

- Run any command likely to use more than 2 CPU cores, more than 2 GB of RAM, a GPU, or more than a
  minute through it: builds (`next build`, `vite build`, `cargo build`, `xcodebuild`, `gradle`), test
  suites, Playwright or browser loops, renders, `ffmpeg`, data processing, training.
  ```bash
  loadcap run --cpu <cores> --ram <gb> --label "<what this is>" -- <command...>
  ```
  Without `--cpu`/`--ram`, `loadcap run -- <command>` leases what the command used in its earlier runs in
  this project, or 2 cores and 2 GB when it has none. Estimate high rather than low.
  It waits while the machine is full, runs the command in its own process group, keeps its exit code,
  and releases the lease when the command ends.
- If the user asks to slow things down ("keep CPU under 30%", "quiet fans"), use
  `loadcap cap 30` / `loadcap cap off` or `loadcap fan quiet|balanced|full`. Do not write your own
  throttling script.
- `loadcap status` shows the machine and one line per active job. It displays line breaks and tabs in labels and reasons as spaces. Use `loadcap pause|resume|stop|cancel <job_id>` to control a job.
- When you start subagents that may run builds, tests, browsers or training, pass these rules on.
- If the coordinator cannot start, `loadcap run` runs the command directly; carry on. If the `loadcap`
  command itself is missing (command not found), run the command without it.
<!-- loadcap:end -->
```

## What `loadcap agents` changes

```
loadcap agents install   [--codex] [--claude] [--gemini] [--cursor DIR] [--all] [--no-skill] [--hooks]
loadcap agents uninstall [--codex] [--claude] [--gemini] [--cursor DIR] [--all] [--hooks]
loadcap agents show
```

| Flag | File |
|---|---|
| `--codex` | `~/.codex/AGENTS.md` (Codex CLI global instructions) |
| `--claude` | `~/.claude/CLAUDE.md` (Claude Code user memory) and the skill folder `~/.claude/skills/loadcap` (skip it with `--no-skill`) |
| `--gemini` | `~/.gemini/GEMINI.md` (Gemini CLI global context) |
| `--cursor DIR` | `DIR/.cursor/rules/loadcap.mdc` (a Cursor project rule) |
| `--all` | `--codex`, `--claude` and `--gemini` |
| `--hooks` | with `--codex`: `~/.codex/hooks.json`; with `--claude`: `~/.claude/settings.json` |

When `CODEX_HOME` or `CLAUDE_CONFIG_DIR` is set, everything goes to that folder instead of `~/.codex` or `~/.claude`, as
the agents themselves do. (loadcap 0.2.1 and older put only the hook there; the command tells you if rules are left in the
other folder.) The rules and the skill name the coordinator's address as it is in this shell (`LOADCAP_PORT`).

How it edits files (`loadcap/agents.py`):

- The block goes between `<!-- loadcap:begin -->` and `<!-- loadcap:end -->`. If the markers are already
  there, only the text between them is replaced; everything else in the file is left as it is. If they
  are not, the block is appended at the end. Running `install` again with the current rules changes
  nothing.
- Before any file is changed, a timestamped copy is written next to it:
  `<file>.loadcap-backup-YYYYMMDD-HHMMSS` (a `-2`, `-3` ... suffix if that name is taken). When the Claude Code
  skill changes, the old folder is kept as `~/.claude/loadcap-skill.loadcap-backup-...` (inside `skills/` it would
  be a second skill).
- `uninstall` removes the block (and, for `--claude`, the skill folder; for `--cursor`, the rule file)
  after writing a backup.
- Every change is printed. With no flags, `install` and `uninstall` change nothing and list the agents
  whose config folder exists in your home folder.

Example, against a temporary home folder that already had a `~/.codex/AGENTS.md` (real output; the
home path is shortened to `~`):

```
$ loadcap agents install --codex
codex: added the loadcap rules block in ~/.codex/AGENTS.md (23 lines between the markers)
  backup:  ~/.codex/AGENTS.md.loadcap-backup-20261213-004113
Agents read these files when a session starts: open a new session.
$ loadcap agents install --codex
codex: ~/.codex/AGENTS.md already has the current loadcap rules (unchanged)
Agents read these files when a session starts: open a new session.
$ loadcap agents install
pick at least one: --codex --claude --gemini --cursor DIR, or --all
detected on this machine: codex, claude
```

`loadcap init` installs the service and then either installs the rules for the agents you name
(`loadcap init --agents codex,claude`, or `--agents all`; add `--hooks` for the hook) or prints the command to add
them.

## The hook: wrapping heavy commands automatically

Codex CLI and Claude Code can run a program before each shell command (a `PreToolUse` hook) and let it change
the command. The loadcap hook puts `loadcap run` in front of heavy commands:

```
cd web && next build 2>&1 | tail -20
cd web && /Users/you/.local/bin/loadcap run -q --approx-cpu 4 --approx-ram 4 --label 'next build' -- next build 2>&1 | tail -20
```

Only that prefix is inserted; the rest of the text is not re-quoted or moved. (`-q` hides the "queued" line
where the output is redirected or piped.) The numbers are estimates: once the command has run, the size
[learned from its earlier runs](#sizes-learned-from-earlier-runs) is used instead. An older `loadcap` does not know the
`--approx` options, so the hook writes them only for the `loadcap` command that belongs to the running coordinator's own
installation, and plain `--cpu 4 --ram 4` for any other (also when `PYTHONPATH` is set, or the coordinator was started from
a clone with `python -m`). Those are taken as given, like your own. After an upgrade, restart the coordinator to get them.

### Install it

One step with loadcap installed, rules and hook together:

```bash
loadcap agents install --codex --claude --hooks
loadcap agents uninstall --codex --claude --hooks    # only the hook; without --hooks: rules and hook
```

Or as a plugin, which contains the hook and the loadcap skill (loadcap itself must still be installed). In a
shell for Codex:

```bash
codex plugin marketplace add Ibrahem-al/loadcap
codex plugin add loadcap@loadcap
```

For Claude Code (or `/plugin marketplace add ...` and `/plugin install ...` inside it):

```bash
claude plugin marketplace add Ibrahem-al/loadcap
claude plugin install loadcap@loadcap
```

Use one of the two ways, not both. **Codex skips a new hook until you trust it:** at its next start it
says "Hooks need review"; choose to trust it there, or later in `/hooks`. It asks again when an update changes
the hook. Claude Code uses the hook in new sessions.

`--hooks` edits the JSON file as text: everything that was in it keeps its exact bytes, `uninstall` gives back the
file as it was (plus any changes made since), and a backup is written first. The hook's command ends in the marker
`# loadcap:hook:N`. A file that is not valid JSON is left alone, with a message.

### What counts as heavy

| Tools | Commands |
|---|---|
| JavaScript | `next`, `vite`, `nuxt`, `astro`, `gatsby`, `ng` with `build`; `webpack`; `turbo` / `nx` with `build` or `test`, `nx run-many` / `affected`; `playwright test`; `cypress run` |
| Rust, Go, Swift, Apple | `cargo build`, `test`, `bench`, `check`, `clippy`, `doc`, `install`, `nextest run`; `go build` / `test` with `...`; `swift build` / `test`; `xcodebuild` builds and tests |
| JVM, .NET, Flutter | `gradle` / `gradlew` tasks named assemble, build, bundle, check, compile, connected, install, lint, package, test; `mvn` compile to deploy; `dotnet build` / `test` / `publish`; `flutter build` / `test` |
| C, C++ | `make -j` (more than 2 jobs), `ninja`, `cmake --build`, `ctest -j` (more than 2 workers), `meson compile`, `bazel build` / `test` |
| Python | `pytest -n` with more than 1 worker, also as `python -m pytest` |
| Other | `docker` / `podman` `build`, `buildx build` / `bake`, `compose build`; `ffmpeg -i`; `HandBrakeCLI -i`; `blender -b` |

It looks through `npx`, `bunx`, `pnpm exec`, `yarn`, `uv run`, `poetry run`, `env`, `cross-env`, `nice`, `nohup`, `caffeinate` and `timeout`,
and reads `package.json` to see what `npm run build`, `yarn build`, `npm test`, `run-p`, `run-s` or `npm-run-all` start. Forms with `--help`,
`--version`, `--watch`, `--list`, `--dry-run` or `--ui` are not wrapped. The cores and RAM it asks for are rough
estimates, used until loadcap has measured the command itself, and kept within the machine and your caps. For a better estimate, let the agent write `loadcap run --cpu N
--ram G` itself: the hook leaves such commands alone.

### What it leaves alone

- Commands already behind `loadcap run`. (When the agent itself runs inside a loadcap job its commands are wrapped as
  usual, and `loadcap run` starts them in that job's lease without queueing.)
- Commands it cannot parse with certainty: heredocs, subshells, `$(...)` with more than plain words, loops, `if`,
  functions, background jobs (`&`), extra file descriptors. Also two heavy commands in one pipeline, which could
  wait for each other for ever. `&&`, `||`, `;`, `|`, `>` and `2>&1` are handled.
- Programs that are not on the `PATH` (an alias or a shell function).
- Commands named in your own permission rules: `permissions` in Claude Code's settings, `*.rules` files in Codex. In
  the new form a deny rule would no longer match, and an allow rule would no longer apply. To have such a command
  wrapped in Claude Code, write the rule for the wrapped form: `Bash(*loadcap run * -- cargo build *)`.
- Everything when loadcap is not installed, when its coordinator does not answer within 3 seconds, or when
  `LOADCAP_HOOK=off` is set (also for one command: `LOADCAP_HOOK=off cargo build`).

It fails open: an error in the hook, or an uninstalled loadcap, leaves the command as it was. The hook never blocks a
command, and it runs only for commands the agent starts as a shell command.

### Permission prompts, timeouts

- **Claude Code** shows the wrapped command in its permission prompt; the hook approves nothing. In runs where nobody can
  answer a prompt (`claude -p`, `dontAsk` mode) it wraps only with `bypassPermissions`. Rules given with
  `--allowedTools` or `--disallowedTools` are not visible to the hook: in an interactive session an allowed command
  prompts again in its wrapped form, and a disallowed one no longer matches its rule.
- **Codex** applies its approvals and sandbox to the wrapped command. (Its hook format requires the answer `allow` for a
  changed command; that does not skip an approval.)
- Time spent waiting for a lease counts towards the agent's own command timeout (2 minutes by default in Claude
  Code), so on a busy machine a command can reach it before it starts. What happens then, and what `--max-wait` can do
  about it: [Giving up after a while](#giving-up-after-a-while---max-wait). The hook does not set a limit itself;
  `LOADCAP_MAX_WAIT` in the agent's environment applies to the commands it wraps too.

### Codex and its sandbox

In Codex's default sandbox (`workspace-write` without network access) commands cannot open connections, not even to
`127.0.0.1`. `loadcap run` queues there all the same, with nothing to configure: it talks to the coordinator through
locks on a file in the loadcap home that the sandbox can read and not write. The job is one like any other: it waits
its turn, shows in `loadcap status` and on the dashboard, counts for the caps, and can be paused and stopped from
there. It works in Codex's `read-only` mode too. Checked with Codex CLI 0.180.0 on macOS, Ubuntu 22.04 and Ubuntu 24.04
(where Codex's own sandbox starts only once unprivileged user namespaces are allowed).

What is different inside the sandbox:

- Only `loadcap run` works this way. `loadcap status`, `cap`, `pause` and the rest, and the training client, need the
  network connection and do not get through.
- The coordinator must be running already: a sandboxed command cannot start it. `loadcap init` installs it as a service.
  After an upgrade from 0.2.1 or older, restart it once: `loadcap shutdown`, `loadcap start`.
- If the coordinator does not answer, or the sandbox may not read `~/.loadcap`, `loadcap run` prints `coordinator
  unavailable (<why>), running the command directly` and runs the command without a lease, as everywhere. That is also
  how it ends when the coordinator goes away while the command waits, and does not come back within a minute.
- [Learned sizes](#sizes-learned-from-earlier-runs) are used but not changed: a run inside the sandbox gets the size that
  earlier runs outside it have taught, and teaches nothing itself. (It could name any project's commands and make itself
  look as big or as small as it likes.) If all your runs are sandboxed, there is nothing to learn from: give `--cpu` and
  `--ram`, or let the hook estimate them.
- Such a job is private: it is on your own dashboard and never in the snapshot that Publish sends out.
- The coordinator does not get the command line or the folder of such a job, so it never relaunches one.

To turn it off, put `"sandbox_queue": false` in `~/.loadcap/config.json` and restart the coordinator. What a sandboxed
command can and cannot do through it is in [SECURITY_REVIEW.md](SECURITY_REVIEW.md#the-sandbox-queue). If you added a
permission profile or `network_access` to Codex only for loadcap, you can remove it again.

Claude Code's optional sandbox: the same way works in its sandbox package (`sandbox-runtime` 0.0.84) on macOS; it has
not been tested on Linux or in a Claude Code session.

## Codex CLI

Codex CLI reads global instructions from `~/.codex/AGENTS.md` and project instructions from an
`AGENTS.md` in the repository.

Global, for every project on this machine:

```bash
loadcap agents install --codex
```

For one repository only (for example a shared repository where every contributor runs loadcap), append
the block to the repository's `AGENTS.md`. `loadcap agents` does not edit repository files itself;
`loadcap agents show` prints the block with its markers, which makes it easy to find and replace by
hand when the rules change:

```bash
loadcap agents show >> AGENTS.md
```

Keep in mind that a repository `AGENTS.md` is read by everyone's agent; only add it if the project
expects loadcap to be installed. The rules tell the agent to carry on without it otherwise.

## Claude Code

```bash
loadcap agents install --claude
```

This adds the block to `~/.claude/CLAUDE.md` and copies the skill in `loadcap/agents/skill/loadcap/` to
`~/.claude/skills/loadcap/SKILL.md`. The skill is longer than the rules block: besides `loadcap run` it
explains the HTTP API for long-running work an agent manages itself (sessions, heartbeats, leases,
progress reports), the job states and the guard, the training client and the optional dashboard
records. Use `--no-skill` if you only want the rules block.

## Gemini CLI

```bash
loadcap agents install --gemini
```

This adds the block to `~/.gemini/GEMINI.md`. Gemini CLI has a `BeforeTool` hook that can change a command, but loadcap
has no hook for it yet.

## Cursor

Cursor rules are per project:

```bash
loadcap agents install --cursor .
```

This writes `.cursor/rules/loadcap.mdc` with `alwaysApply: true` front matter followed by the rules
text (without the HTML markers; the whole file belongs to loadcap). `loadcap agents uninstall --cursor .`
removes it after writing a backup.

## Other agents

Any agent that reads an instruction file can use the same text: paste the output of
`loadcap agents show` into it. For some agents, this is the file for every project:

| Agent | File for every project |
|---|---|
| [opencode](https://opencode.ai/docs/rules/) | `~/.config/opencode/AGENTS.md` |
| [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions) | `~/.copilot/copilot-instructions.md` |
| [Zed's own agent](https://zed.dev/docs/ai/instructions) | `~/.config/zed/AGENTS.md` |

For example, for GitHub Copilot CLI:

```bash
mkdir -p ~/.copilot
loadcap agents show >> ~/.copilot/copilot-instructions.md
```

- **To update or remove the text,** edit the file by hand: replace or delete everything from `<!-- loadcap:begin -->` to
  `<!-- loadcap:end -->`. `loadcap agents install` and `uninstall` don't know these files. Running the command above again adds
  a second copy.
- **opencode** reads `~/.claude/CLAUDE.md` when it has no global `AGENTS.md`, so after `loadcap agents install --claude` there is
  nothing left to do. If you create an `AGENTS.md` for opencode, it stops reading your `CLAUDE.md`.
- **There is no hook for these agents.** Only commands that the agent itself writes with `loadcap run` go through the queue.

[Aider](https://aider.chat/docs/config/aider_conf.html) reads instruction files only when they are named with `read:`. More useful is
its test command in `.aider.conf.yml`, so that the tests Aider starts wait in the queue:

```yaml
test-cmd: loadcap run -- pytest
```

## Shell scripts, Makefiles and npm scripts

You do not need an agent to use loadcap. Wrap the heavy step itself, and every caller (you, an agent, a
script) goes through the governor.

Shell:

```bash
loadcap run --cpu 6 --ram 8 --label "cargo build --release" -- cargo build --release
```

`loadcap run` keeps the command's exit code, so `set -e` scripts and CI-style chains behave as before.

A `loadcap run` inside a command that `loadcap run` started does not queue: the outer one holds its cores and memory until
it ends, so an inner one that waited for more would wait for ever. It runs in the outer one's lease and says so:

```
loadcap run: already inside a loadcap job, running in its 4 cores and 8 GB (less than the 16 GB asked for)
```

That counts only for processes that really descend from the running job. A `tmux` server that was started inside a job and
outlived it queues as usual, although it still has the job's `LOADCAP_JOB_ID`.

Makefile, with a fallback for machines without loadcap:

```make
# $(call GOVERN,cores,gb,label): "loadcap run ... --" when loadcap is installed, nothing otherwise
GOVERN = $(if $(shell command -v loadcap 2>/dev/null),loadcap run --cpu $(1) --ram $(2) --label "$(3)" --)

build:
	$(call GOVERN,4,6,next build) npm run build

test:
	$(call GOVERN,4,4,pytest) pytest -n 4
```

npm scripts:

```json
{
  "scripts": {
    "build": "next build",
    "build:governed": "loadcap run --cpu 4 --ram 6 --label 'next build' -- next build",
    "test:e2e": "loadcap run --cpu 4 --ram 4 --label 'playwright' -- playwright test"
  }
}
```

Choosing sizes: `--cpu` is the number of cores the command will keep busy and `--ram` its peak memory
in GB. Estimate high rather than low, because admission compares
the request with free RAM minus the headroom (15 % of total RAM, 1.5 to 8 GB, by default). A lease that can never fit (more RAM than
the machine has after the headroom, more cores than it has, or more than one of your caps) is refused
and `loadcap run` exits with status 1.

### Sizes learned from earlier runs

Leave out `--cpu` or `--ram` and loadcap fills it in: from the command's earlier runs in this project if there
are any, else from the hook's estimate, else 2 cores and 2 GB. An explicit flag always wins, each on its own. One line on stderr says what was
chosen (not with `-q`):

```
loadcap run: leasing 4 cores and 7.5 GB (learned from 6 earlier runs)
```

- **What is measured.** Memory: the highest footprint of the command's process group, read about every 5 seconds.
  **A peak shorter than that can be missed**, so 20 % is added, rounded up to half a GB. Cores: the command's CPU
  time divided by its running time, so an average, and at most half of the machine's cores (at least 4). Work done elsewhere is not
  seen: the Docker daemon, a Gradle daemon, processes that move to a process group of their own. Give `--ram` for
  those. A learned size is never below 2 cores and 2 GB.
- **Which runs count.** The largest of the last 8 counts. A run that failed, was cancelled, paused, slowed or
  stopped by the guard, or took under 10 seconds can only raise the size, and only for the next 8 full runs.
- **What is the same command.** The program and its arguments in the same project folder; all worktrees of a Git
  repository count as one project. Commit ids, dates and temporary paths are ignored, and so are wrappers such as
  `npx` or `python -m`. `npm run build` and `npm run dev` are different commands. A test command with a filter
  that is new (`pytest -k login`) starts from what the same test runner needed with other filters.
- **It never blocks a command.** A learned size is cut to the machine, your caps and the memory that programs
  outside loadcap leave, so it is not refused for its size and does not wait for memory that no job will give back. After 30
  minutes at the front of the queue it takes what is free (at least 2 GB).
- **What is stored.** In the local database: a hash of project and command, the program's name (`npm`) and the
  numbers. It is never in the public snapshot or sent to the relay. Entries go after 60 days without a run; at most 1000 are kept.

```bash
loadcap sizes            # what was learned
loadcap sizes forget     # forget all of it
loadcap sizes off        # stop learning and using it (on: start again)
```

`loadcap sizes` shows the last run in days and hours once 24 hours have passed (for example, `21 d 0 h ago`).

The [hook](#the-hook-wrapping-heavy-commands-automatically) estimates sizes from the command. An estimate counts less than a
learned size and more than the plain default (`estimated from the command` in the line above), and it is cut to fit in the
same way. For programs that work through a daemon (`docker`, `podman`, `gradle`, `mvnd`, `bazel`, `buck2`, `dotnet`, `flutter`) the
larger of the two is used.

### A hard memory limit

`--ram` only reserves memory in the queue. Nothing stops a command that then takes more. `--max-ram` does:

```bash
loadcap run --max-ram 8 -- npm test
```

When the command and everything it started use more than 8 GB together, all of it is ended at once, `loadcap run` exits with
code **122**, and it says why (also with `-q`):

```
loadcap run: memory limit: 'npm' used 8.04 GB, more than the 8 GB it may use (--max-ram), so it was ended with all its processes (exit code 122)
  most of it: node 7.3 GB (pid 4711), node 0.41 GB (pid 4709)
  Run again unchanged, it will probably end the same way. Find what needs the memory (a runaway test, too many workers),
  or allow more with --max-ram if the command really needs it.
```

The job is then `finished` / `failed`, with the limit as its reason. Nothing starts it again. Within the limit nothing changes: same
output, terminal, signals and exit code. (A command can return 122 by itself; the message makes the difference.)

| | What it does | When memory runs out |
|---|---|---|
| `--ram 6` | reserves 6 GB: the command waits until there is room | nothing by itself |
| `--max-ram 8` | a limit for this one job, wherever it runs | ends this job, within milliseconds |
| [the guard](architecture.md#the-swapram-guard) | watches the whole machine every 1-2 s | asks the newest job of the lowest priority to stop, which can take more than a minute; it needs the coordinator |
| `max_ram_gb` (a [cap](configuration.md#settings)) | how much all leases together may reserve | nothing by itself |

- **It is off unless you ask for it.** For a limit on every run that doesn't say `--max-ram`, put `"job_max_ram_gb": 8` in
  `~/.loadcap/config.json` ([configuration](configuration.md#a-memory-limit-for-every-run-job_max_ram_gb)). `--max-ram 0` means no limit for that run.
- **With `--ram`:** an explicit `--ram` above `--max-ram` is refused (exit code 2). A size loadcap chose itself is cut to the limit. A run ended
  at its limit teaches the [learned sizes](#sizes-learned-from-earlier-runs) nothing.
- **It doesn't need the coordinator.** It also holds when the command runs directly, in Codex's sandbox (checked on macOS), and when `loadcap run`
  itself is stopped or killed.
- **Pause, stop, Resume, nesting.** A paused job keeps its memory and its limit. A job that Resume starts again gets the same limit. A `loadcap
  run --max-ram` inside another has its own limit, and also counts for the outer one. The default counts only once, for the outer one.
- **There is no polite request first.** A process that adds gigabytes per second would use the time to fill the machine. So the command
  can't clean up: temporary files and lock files stay.
- **If the limit can't be held** (the processes can't be measured), a run with `--max-ram` is refused with exit code 1. With only the
  default from `config.json`, it says so and runs without a limit.

**How exact it is.** On Linux with a systemd user session the kernel holds the limit: the job never gets past it. Everywhere else a small
process looks up to 200 times a second, so a fast job gets a little further. Measured with `bench/max_ram.py`, 10 runs in each series:

| Memory added | Past the limit, median | at most |
|---|---|---|
| Mac with an M5 Pro, busy with other work, one process, 10 GB/s | 10 and 26 MB | 70 MB |
| the same, 4 processes, 31 GB/s together (limit 0.2 GB) | 1040 MB | 1170 MB, close to where the benchmark stops itself |
| GitHub's Ubuntu runners without systemd's help, 4 processes, 4 to 7 GB/s together | 136 to 344 MB (6 series) | 762 MB |
| the same with systemd (249, 255, 259) | never past it | never past it |

That is as fast as these machines can fill memory. The runaway test that led to this added about 0.25 GB/s: a few MB in that time.

When several processes are over the limit only together, what they share has to be counted first, and a job is ended only when a second count
right after the first says the same: processes that start and end during a count can spoil it. That is why several processes get further than
one. Each count takes about 10 ms per GB on a quiet Mac, and 25 to 45 ms for four processes on those runners, so leave some room with a large limit.

**What is counted.** Private memory, also when it is compressed or swapped out, and shared memory once, not once per process. Not counted:

- files that are only read or mapped (the system can drop those at any time). Where the kernel holds the limit, it drops them first;
- work done elsewhere: the Docker daemon and its containers, `systemd-run`, a build daemon that was already running;
- with the measuring process: a daemon that detaches itself completely (its parent ends and it leaves the session) faster than the next look,
  processes of another user (`sudo`), and files in a RAM disk such as `/dev/shm` that no process has mapped;
- processes that are still there when the command itself has ended. The kernel's limit stays on those.

A build daemon that the command starts (Gradle, for example) is part of the job, and is ended with it. So is a loadcap
coordinator that was first started from inside the job, but only where the kernel holds the limit.

### Workers inside a command

A lease does not stop a command from starting one worker per core of the machine. So with `--cpu N`, `loadcap run` also sets
these variables for the command, to N (rounded down, at least 1):

| Variable | What it limits | Not set when |
|---|---|---|
| [`CARGO_BUILD_JOBS`](https://doc.rust-lang.org/cargo/reference/config.html#buildjobs) | compiler processes of `cargo build`, `test`, `check`, ... (each `rustc` runs its own linker) | a Cargo config file for the current folder says `jobs` |
| [`GOMAXPROCS`](https://pkg.go.dev/runtime#hdr-Environment_Variables) | [`go build` and `go test`](https://pkg.go.dev/cmd/go#hdr-Compile_packages_and_dependencies) (the default of `-p`), and the running threads of every Go program | the command has `-bench`: the number is part of a benchmark's name and result |
| [`CMAKE_BUILD_PARALLEL_LEVEL`](https://cmake.org/cmake/help/latest/envvar/CMAKE_BUILD_PARALLEL_LEVEL.html) | `cmake --build DIR` | DIR was not configured for Ninja or Xcode: Make is serial unless told otherwise |
| [`PYTEST_XDIST_AUTO_NUM_WORKERS`](https://pytest-xdist.readthedocs.io/en/stable/distribution.html) | `pytest -n auto` and `-n logical` | `PYTHON_CPU_COUNT` is set, which pytest-xdist reads as well |

- **Yours go first.** A variable that is already set is left alone, and an option such as `cargo build -j 8` wins over it.
- **Only with `--cpu`.** Without it nothing is limited: loadcap measures what the command uses to choose its next lease, and a
  command held to a guess would always confirm the guess. The estimates the hook puts in (`--approx-cpu`) are guesses too.
- **Not** when N is all the cores there are, nor when the command runs without a lease because the coordinator is down. A
  `loadcap run` inside another keeps the limits of the outer one. A job that the coordinator relaunches has none.
- **Switch it off:** `loadcap run --no-worker-limits ...` for one run, `export LOADCAP_WORKER_LIMITS=0` for all.
- **It is a request, not a wall.** One worker can use several cores, `cargo test` still runs its test threads on every core
  (add `-- --test-threads=N`), and other tools need their own option, for example `jest --maxWorkers=4`,
  `vitest --maxWorkers=4` or `make -j4`. `loadcap cap` limits the CPU of any job.
- **Learned sizes** of `cargo`, `go`, `cmake --build` and `pytest -n auto` are kept apart per limit, as for `-j N`. For a script
  that calls them they are not: the first run without `--cpu` after limited ones may need more than was learned.

Left out on purpose:

| Variable | Why |
|---|---|
| `MAKEFLAGS=-jN` | Make is serial by default. This makes it parallel, and a makefile with a missing dependency then fails. `make -j` without a number ignores it. |
| `VITEST_MAX_WORKERS` | It overrides `fileParallelism: false` and even `--maxWorkers=1` (seen in Vitest 5.1.2), so tests that must run one after another would run together. |
| Jest, Playwright | They read no such variable; there is only `--maxWorkers` / `--workers` and the config file. |
| [`RUST_TEST_THREADS`](https://doc.rust-lang.org/rustc/tests/index.html#--test-threads-num_threads) | Deprecated, and it would win over `RUST_TEST_THREADS = "1"` in the `[env]` table of a Cargo config. |
| [`NEXTEST_TEST_THREADS`](https://nexte.st/docs/configuration/env-vars/) | It would win over `test-threads` in the project's nextest profile. |
| [`CTEST_PARALLEL_LEVEL`](https://cmake.org/cmake/help/latest/envvar/CTEST_PARALLEL_LEVEL.html) | CTest is serial by default. |
| `GOFLAGS=-p=N` | It replaces the flags stored with `go env -w`; `GOMAXPROCS` does the same job. |
| [`PYTHON_CPU_COUNT`](https://docs.python.org/3/using/cmdline.html#envvar-PYTHON_CPU_COUNT), `OMP_NUM_THREADS`, `RAYON_NUM_THREADS` | They reach every program or library, not only build tools, and the number of threads can change numeric results. |
| [`TURBO_CONCURRENCY`](https://turborepo.com/docs/reference/system-environment-variables) | It counts tasks, not cores. |

## What agents see while they wait

While the machine is full, `loadcap run` prints one line to stderr at once, about every 30 seconds, and when the
reason, its place in the queue or the job that holds the machine changes:

```
loadcap run: queued for 1 min, number 1 in the queue (would leave 3.6 GB free, under the 8 GB headroom); needs 2 cores and 25 GB, free for jobs: 16 cores and 20.6 GB; held by 'next build' (running 3 min)
```

"Free for jobs" is what is left after the headroom and after the memory promised to running jobs.

When no loadcap job is running and a command fits in the free memory, but not next to the headroom, it starts after about
30 seconds all the same, and nothing else is started next to it:

```
loadcap run: runs below the RAM headroom, as no other loadcap job is running: about 0.4 GB will stay free, and nothing else is started next to it until there is more
```

When it does not fit even then, the reason says that waiting is unlikely to help:

```
loadcap run: queued for 1 min, number 1 in the queue (needs 6.0 GB, and other programs leave 4.1 GB for a job: waiting is unlikely to help, close some of them, ask for less RAM); needs 2 cores and 6 GB, free for jobs: 3 cores and 2.9 GB; no loadcap job is running
```

A request that can never be granted:

```
loadcap run: lease refused: needs 60.0 GB + 8 GB headroom but the Mac has 64 GB; ask for at most 56 GB
```

If the coordinator stops answering during the wait (a restart after an upgrade, for example), the wait goes on when it is
back. After about a minute without an answer the command runs without it:

```
loadcap run: the coordinator does not answer; trying again for up to a minute, then the command runs directly
loadcap run: coordinator unavailable (no answer for a minute), running the command directly
```

`-q` / `--quiet` suppresses these lines and the ones about the size and the workers, except the last one.

### Giving up after a while: `--max-wait`

`loadcap run` waits as long as it takes. With `--max-wait 90` it gives up when the command has not started 90 seconds after
`loadcap run` was called, and exits with **75**:

```
loadcap run: gave up after waiting 90 s (--max-wait); it was number 2 in the queue: waiting for the jobs ahead of it
loadcap run: the command was NOT started; this is not a failure of the command
loadcap run: its place in the queue is kept for 10 min. Do something else meanwhile, then run the same command again from the same folder: loadcap run --max-wait 90 -- npm test
```

- **The place.** The same command, run again from the same folder within 10 minutes, goes back to where it was in the queue
  instead of to the end, with or without `--max-wait`. If it gives up again, the 10 minutes start again. A kept place holds
  nothing: the commands behind it move on, and nobody has to come back. `loadcap status` lists kept places. They survive a
  restart of the coordinator.
- **Whose it is.** Two agents that run the same command in the same folder each have their own place: it belongs to the
  agent's session (`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `ANTIGRAVITY_CONVERSATION_ID` or `LOADCAP_SESSION_ID`).
  Without one of these, and always inside a sandbox, it goes back to a command started by the same agent process or shell.
  Subagents of one session count as one agent. So do several agents that run inside one process and set none of these.
- **When it can't be kept** (the coordinator does not answer at that moment, or is older than this option), the message says
  so. A coordinator that is just restarting gets 5 seconds more.
- **Exit code 75** can also come from the command itself; the lines above are printed only when it was not started, also with
  `-q`. In a pipeline (`loadcap run ... | tail`) the shell reports the last command's exit code, and after `;` it goes on.
- For all commands: `export LOADCAP_MAX_WAIT=90`. `--max-wait 0` lifts the limit for one of them.
- Below about 40 seconds, a command that could only [start below the headroom](architecture.md#a-job-that-fits-only-without-the-headroom)
  never does: it has to be first in the queue for 30 seconds in one go.

Which value fits, by what the agent does with a command that takes long:

| Agent | Its limit | `--max-wait` |
|---|---|---|
| Claude Code | [2 minutes by default](https://code.claude.com/docs/en/tools-reference#timeout-and-output-limits), up to 10 when Claude asks for it (`BASH_DEFAULT_TIMEOUT_MS`, `BASH_MAX_TIMEOUT_MS`). Then the command normally [moves to the background](https://code.claude.com/docs/en/tools-reference#foreground-commands-that-move-to-the-background) and goes on. | Not needed. With `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` or in bare mode the command is stopped instead: **90**, and let Claude ask for a longer timeout, since the command's own time counts too. |
| Codex CLI (0.180.0) | [10 seconds by default, at most 30](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/handlers/shell_spec.rs), until it gets the output so far. The command goes on, and Codex looks at it again. | Not needed. If you want Codex to do something else meanwhile: **90**. |
| Codex CLI where a managed policy forbids [unified exec](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/spec_plan.rs) | The command is stopped after [10 seconds](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/exec.rs), unless Codex asks for more. | No value fits 10 seconds: nearly every heavy command needs a longer timeout anyway. About 30 seconds less than that timeout. |

### Never without the queue: `--strict`

When the coordinator can't be reached, `loadcap run` runs the command without a lease. With `--strict` it does not:

```
loadcap run: coordinator unavailable (no answer for a minute); the command was NOT started (--strict)
loadcap run: start the coordinator with `loadcap start`, or leave out --strict to run the command without a lease
```

The exit code is **69**. It is still started when it is needed, and one that goes away during the wait still has about a
minute to come back.

### The queue for other tools: `loadcap status --json`

For a status bar, a phone or a chat bot. One JSON object with the current jobs, their place in the queue and what they wait for:

```json
{
  "schema": 1,
  "snapshot_status": "fresh",
  "observed_at": "2026-12-28T14:05:00Z",
  "age_seconds": 0,
  "counts": {"running": 2, "queued": 1},
  "jobs": [
    {"id": "j_169f8fa61c49", "label": "next build", "state": "queued", "position": 1,
     "reason": "waiting for CPU cores (16 of 18 in use)"}
  ]
}
```

(Only one of the three jobs is shown here.)

- `counts` has the number of jobs per state. `running` and `queued` are always there. Other states appear when a job has them, such as `paused`.
- `position` and `reason` are `null` when there is none.
- **Without an answer from the coordinator** `snapshot_status` is `"unavailable"`, `error` says why, and the exit code is 1. There
  are no `counts` and no `jobs` then: don't show that as an empty queue.
- New fields can be added. `schema` changes only when an old field changes its meaning.

A label can contain part of a command. Think about that before you send it to another machine. For the whole state there is
[`GET /state`](API.md).

## MCP server

`loadcap mcp` is a stdio [Model Context Protocol](https://modelcontextprotocol.io) server, so an agent can
ask loadcap directly instead of parsing CLI output. It comes with loadcap, needs no extra packages and
talks only to the coordinator's local HTTP API.

| Tool | What it does |
|---|---|
| `status` | machine load, memory guard, CPU cap, fan limit and job counts |
| `would_fit` (`cores`, `ram_gb`) | whether a local job of that size would start now, queue or be refused; reserves nothing |
| `list_jobs` | the unfinished jobs: id, label, state, session, why one waits and its `queue_position` when known |
| `pause_job` (`job_id`) | pause a job |
| `resume_job` (`job_id`) | resume a job |
| `stop_job` (`job_id`) | **destructive**: end the job's process; unsaved work is lost |
| `set_cpu_cap` (`percent`) | cap the CPU of loadcap jobs, machine-wide (10-95, or 0 for no cap) |

The tools carry MCP annotations (`stop_job` is marked destructive, the first three read-only), and your
agent decides from those and its own settings when to ask you before a call. The server does not replace
`loadcap run`: heavy commands still go through that.

The coordinator has to be running (`loadcap init` once, or `loadcap start`); the server never starts one,
and says so when it cannot reach it. After upgrading loadcap, run `loadcap init` again to restart the
coordinator: `would_fit` needs a coordinator at least as new as the MCP server.

### Codex CLI

```bash
codex mcp add loadcap -- loadcap mcp
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.loadcap]
command = "loadcap"
args = ["mcp"]
```

`codex mcp list` or `/mcp` shows it. If the coordinator uses another port, pass it on:
`codex mcp add loadcap --env LOADCAP_PORT=7801 -- loadcap mcp`
([Codex MCP documentation](https://developers.openai.com/codex/mcp)).

### Claude Code

```bash
claude mcp add --scope user loadcap -- loadcap mcp
claude mcp get loadcap
```

`--scope user` makes it available in every project. For another port add
`--env LOADCAP_PORT=7801 --transport stdio` before the name
([Claude Code MCP documentation](https://code.claude.com/docs/en/mcp)).

### Gemini CLI

```bash
gemini mcp add --scope user loadcap loadcap mcp
```

The first `loadcap` is the server's name, `loadcap mcp` is the command. Without `--scope user` it is added
to the current project only. The same in `~/.gemini/settings.json`
([Gemini CLI MCP documentation](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md)):

```json
{
  "mcpServers": {
    "loadcap": { "command": "loadcap", "args": ["mcp"] }
  }
}
```

### Desktop apps and the MCP bundle

A client started from the desktop may not have `loadcap` on its `PATH`: use the full path that
`command -v loadcap` prints as the command.

Releases since 0.2.0 also attach `loadcap-mcp-<version>.mcpb`, an
[MCP bundle](https://github.com/modelcontextprotocol/mcpb) for apps that install those, such as Claude
Desktop, and are listed in the [MCP Registry](https://registry.modelcontextprotocol.io) as
`io.github.Ibrahem-al/loadcap`. The bundle holds only this server: install loadcap itself as well, and have
`python3` 3.9 or newer on the `PATH`. It works on macOS and Linux.
