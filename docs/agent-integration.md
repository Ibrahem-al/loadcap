# Agent integration

loadcap only governs work that goes through it. Coding agents use it when their instructions tell them
to run heavy commands with `loadcap run`. `loadcap agents` adds a short rules block to the instruction
files of the agents you choose. It is opt-in: nothing is written unless you run it.

For Codex CLI and Claude Code there is also a [hook](#the-hook-wrapping-heavy-commands-automatically) that
wraps heavy commands by itself, whether or not the agent remembered the rules.

| Agent | Rules block | Hook that wraps commands | Plugin |
|---|---|---|---|
| Codex CLI | yes | yes, after you trust it once; by default its sandbox cannot reach loadcap ([details](#codex-and-its-sandbox)) | yes |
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
| `--hooks` | with `--codex`: `~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json`); with `--claude`: `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR/settings.json`) |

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
(`loadcap init --agents codex,claude`, or `--agents all`; add `--hooks` for the hook) or prints the block and
the command to add it.

## The hook: wrapping heavy commands automatically

Codex CLI and Claude Code can run a program before each shell command (a `PreToolUse` hook) and let it change
the command. The loadcap hook puts `loadcap run` in front of heavy commands:

```
cd web && next build 2>&1 | tail -20
cd web && /Users/you/.local/bin/loadcap run -q --cpu 4 --ram 4 --label 'next build' -- next build 2>&1 | tail -20
```

Only that prefix is inserted; the rest of the text is not re-quoted or moved. (`-q` hides the "queued" line
where the output is redirected or piped.)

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

Inside Claude Code:

```
/plugin marketplace add Ibrahem-al/loadcap
/plugin install loadcap@loadcap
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
| C, C++ | `make -j` (more than 2 jobs), `ninja`, `cmake --build`, `bazel build` / `test` |
| Python | `pytest -n` with more than 1 worker, also as `python -m pytest` |
| Other | `docker` / `podman` `build`, `buildx build` / `bake`, `compose build`; `ffmpeg -i`; `HandBrakeCLI -i`; `blender -b` |

It looks through `npx`, `bunx`, `pnpm exec`, `yarn`, `uv run`, `poetry run`, `env`, `nice`, `nohup` and `timeout`,
and reads `package.json` to see what `npm run build`, `yarn build` or `npm test` start. Forms with `--help`,
`--version`, `--watch`, `--list`, `--dry-run` or `--ui` are not wrapped. The cores and RAM it asks for are rough
estimates, kept within the machine and your caps. For a better estimate, let the agent write `loadcap run --cpu N
--ram G` itself: the hook leaves such commands alone.

### What it leaves alone

- Commands already behind `loadcap run`, and everything while the agent itself runs inside a loadcap job.
- Commands it cannot parse with certainty: heredocs, subshells, `$(...)` with more than plain words, loops, `if`,
  functions, background jobs (`&`), extra file descriptors. Also two heavy commands in one pipeline, which could
  wait for each other for ever. `&&`, `||`, `;`, `|`, `>` and `2>&1` are handled.
- Programs that are not on the `PATH` (an alias or a shell function).
- Commands named in your own permission rules: `permissions` in Claude Code's settings, `*.rules` files in Codex. In
  the new form a deny rule would no longer match, and an allow rule would no longer apply. To have such a command
  wrapped in Claude Code, write the rule for the wrapped form: `Bash(*loadcap run * -- cargo build *)`.
- Everything when loadcap is not installed, when its coordinator does not answer within a second, or when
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
  Code), so on a busy machine a command can time out before it starts.

### Codex and its sandbox

In Codex's default sandbox (`workspace-write` without network access) commands cannot open connections, not even to
`127.0.0.1`. `loadcap run` then prints `coordinator unavailable, running the command directly` and runs the command
**without a lease**: nothing breaks, but nothing is queued either. This is the same with and without the hook. Commands
get leases with full access, or when the sandbox allows the connection. The narrow way is a permission profile in
`~/.codex/config.toml` that opens only this machine:

```toml
default_permissions = "loadcap"

[features]
network_proxy = true

[permissions.loadcap]
extends = ":workspace"

[permissions.loadcap.network]
enabled = true

[permissions.loadcap.network.domains]
"127.0.0.1" = "allow"
```

With it, sandboxed commands reach every service on `127.0.0.1`, not only loadcap, and still nothing outside (checked
with Codex CLI 0.180.0 on macOS). Codex ignores the profile while `sandbox_mode` is set anywhere; see its
[permissions documentation](https://learn.chatgpt.com/docs/permissions) before you combine it with settings of your own.
`network_access = true` under `[sandbox_workspace_write]` works too, but opens the whole network. loadcap does not
change these settings for you.

Claude Code's optional sandbox can block the coordinator in the same way, with the same fallback.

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
