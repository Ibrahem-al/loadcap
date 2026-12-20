# Agent integration

loadcap only governs work that goes through it. Coding agents use it when their instructions tell them
to run heavy commands with `loadcap run`. `loadcap agents` adds a short rules block to the instruction
files of the agents you choose. It is opt-in: nothing is written unless you run it.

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
  `loadcap run -- <command>` with no flags leases per-command sizes for well-known commands
  (builds and test suites; see `COMMAND_DEFAULTS` in `loadcap/cli.py`), and 2 cores and 2 GB for
  anything else. A parallelism flag in the command itself (`pytest -n 4`, `make -j4`) sets the
  CPU size. Estimate high rather than low.
  It waits while the machine is full, runs the command in its own process group, keeps its exit code,
  and releases the lease when the command ends.
- If the user asks to slow things down ("keep CPU under 30%", "quiet fans"), use
  `loadcap cap 30` / `loadcap cap off` or `loadcap fan quiet|balanced|full`. Do not write your own
  throttling script.
- `loadcap status` shows the machine and every job; `loadcap pause|resume|stop|cancel <job_id>` controls one.
- When you start subagents that may run builds, tests, browsers or training, pass these rules on.
- If the coordinator cannot start, `loadcap run` runs the command directly; carry on. If the `loadcap`
  command itself is missing (command not found), run the command without it.
<!-- loadcap:end -->
```

## What `loadcap agents` changes

```
loadcap agents install   [--codex] [--claude] [--gemini] [--cursor DIR] [--all] [--no-skill]
loadcap agents uninstall [--codex] [--claude] [--gemini] [--cursor DIR] [--all]
loadcap agents show
```

| Flag | File |
|---|---|
| `--codex` | `~/.codex/AGENTS.md` (Codex CLI global instructions) |
| `--claude` | `~/.claude/CLAUDE.md` (Claude Code user memory) and the skill folder `~/.claude/skills/loadcap` (skip it with `--no-skill`) |
| `--gemini` | `~/.gemini/GEMINI.md` (Gemini CLI global context) |
| `--cursor DIR` | `DIR/.cursor/rules/loadcap.mdc` (a Cursor project rule) |
| `--all` | `--codex`, `--claude` and `--gemini` |

How it edits files (`loadcap/agents.py`):

- The block goes between `<!-- loadcap:begin -->` and `<!-- loadcap:end -->`. If the markers are already
  there, only the text between them is replaced; everything else in the file is left as it is. If they
  are not, the block is appended at the end. Running `install` again with the current rules changes
  nothing.
- Before any file is changed, a timestamped copy is written next to it:
  `<file>.loadcap-backup-YYYYMMDD-HHMMSS` (a `-2`, `-3` ... suffix if that name is taken). Replacing the
  Claude Code skill folder backs up the old folder the same way.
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
$ loadcap agents install --codex
codex: ~/.codex/AGENTS.md already has the current loadcap rules (unchanged)
$ loadcap agents install
pick at least one: --codex --claude --gemini --cursor DIR, or --all
detected on this machine: codex, claude
```

`loadcap init` installs the service and then either installs the rules for the agents you name
(`loadcap init --agents codex,claude`, or `--agents all`) or prints the block and the command to add it.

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

This adds the block to `~/.gemini/GEMINI.md`.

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
`loadcap agents show` into it.

## Shell scripts, Makefiles and npm scripts

You do not need an agent to use loadcap. Wrap the heavy step itself, and every caller (you, an agent, a
script) goes through the governor.

Shell:

```bash
loadcap run --cpu 6 --ram 8 --label "cargo build --release" -- cargo build --release
```

`loadcap run` keeps the command's exit code, so `set -e` scripts and CI-style chains behave as before.
Nested calls join the session of the outer one through `LOADCAP_SESSION_ID`.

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
in GB. When a flag is left out, `loadcap run` fills it in per command from the small table
`COMMAND_DEFAULTS` in `loadcap/cli.py` (matched on the program basename plus its subcommand):
`cargo build` 6 cores / 8 GB, `xcodebuild` 6 / 8, `next build` 4 / 6, `gradle`/`gradlew` 4 / 6,
and `cargo test`, `cargo check`, `vite build`, `npm run build`, `yarn build`, `pnpm run build`,
`make`/`gmake`, `ninja`, `cmake`, `pytest`, `playwright test`, `go build`, `go test` and `ffmpeg` 4 / 4.
Commands not in the table lease the plain defaults, 2 cores and 2 GB. Precedence is per flag:
an explicit `--cpu`/`--ram` always wins, and for CPU only a parallelism flag inside the command
itself (`pytest -n 4`, `--numprocesses=4`, `make -j4`, `cargo build -j 2`) wins over the table.
When the chosen sizes differ from the plain defaults, `loadcap run` prints them to stderr
(`loadcap run: leasing 6 cores and 8 GB RAM`); `-q`/`--quiet` turns that off. Estimate high
rather than low, because admission compares the request with free RAM minus the headroom
(15 % of total RAM, 1.5 to 8 GB, by default). A lease that can never fit (more RAM than
the machine has after the headroom, more cores than it has, or more than one of your caps) is refused
and `loadcap run` exits with status 1.

## What agents see while they wait

When the machine is full, `loadcap run` prints one line to stderr and waits (real output from an
isolated instance on a 64 GB Mac, where the default headroom is 8 GB):

```
loadcap run: queued (would leave 2.9 GB free, under the 8 GB headroom); waiting for resources...
```

A request that can never be granted:

```
loadcap run: lease refused: needs 60.0 GB + 8 GB headroom but the Mac has 64 GB
```

`-q` / `--quiet` suppresses the queued message.
