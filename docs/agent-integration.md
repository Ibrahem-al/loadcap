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
  `loadcap run -- <command>` with no flags leases 2 cores and 2 GB. Estimate high rather than low.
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
in GB. The defaults (2 cores, 2 GB) are small; estimate high rather than low, because admission compares
the request with free RAM minus the headroom (15 % of total RAM, 1.5 to 8 GB, by default). A lease that can never fit (more RAM than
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

## MCP server

`loadcap mcp` is a stdio [Model Context Protocol](https://modelcontextprotocol.io) server, so an agent can
ask loadcap directly instead of parsing CLI output. It comes with loadcap, needs no extra packages and
talks only to the coordinator's local HTTP API.

| Tool | What it does |
|---|---|
| `status` | machine load, memory guard, CPU cap, fan limit and job counts |
| `would_fit` (`cores`, `ram_gb`) | whether a local job of that size would start now, queue or be refused; reserves nothing |
| `list_jobs` | the unfinished jobs: id, label, state, session, why one waits |
| `pause_job` (`job_id`) | pause a job |
| `resume_job` (`job_id`) | resume a job |
| `stop_job` (`job_id`) | **destructive**: end the job's process; unsaved work is lost |
| `set_cpu_cap` (`percent`) | cap the CPU of loadcap jobs, machine-wide (10-95, or 0 for no cap) |

The tools carry MCP annotations (`stop_job` is marked destructive, the first three read-only), and your
agent decides from those and its own settings when to ask you before a call. The server does not replace
`loadcap run`: heavy commands still go through that.

The coordinator has to be running (`loadcap init` once, or `loadcap start`); the server never starts one,
and says so when it cannot reach it. After upgrading loadcap, restart the coordinator (`loadcap shutdown`,
`loadcap start`): `would_fit` needs a coordinator at least as new as the MCP server.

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

Releases after 0.1.0 also attach `loadcap-mcp-<version>.mcpb`, an
[MCP bundle](https://github.com/modelcontextprotocol/mcpb) for apps that install those, such as Claude
Desktop, and are listed in the [MCP Registry](https://registry.modelcontextprotocol.io) as
`io.github.Ibrahem-al/loadcap`. The bundle holds only this server: install loadcap itself as well, and have
`python3` 3.9 or newer on the `PATH`. It works on macOS and Linux.
