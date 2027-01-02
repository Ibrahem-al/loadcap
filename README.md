# loadcap

**Your coding agents all build at once. loadcap makes them take turns.**

When Claude Code, Codex and others build and test at the same time, your Mac or Linux computer can slow to a crawl or run out of memory.

<sub>In short: [简体中文](https://ibrahem-al.github.io/loadcap/zh/) · [日本語](https://ibrahem-al.github.io/loadcap/ja/) · [한국어](https://ibrahem-al.github.io/loadcap/ko/) · [Español](https://ibrahem-al.github.io/loadcap/es/) · [Português (Brasil)](https://ibrahem-al.github.io/loadcap/pt-br/) · [Deutsch](https://ibrahem-al.github.io/loadcap/de/) · [Français](https://ibrahem-al.github.io/loadcap/fr/)</sub>

<picture>
  <source media="(prefers-reduced-motion: reduce) and (prefers-color-scheme: dark)" srcset="site/assets/clip-dark.png">
  <source media="(prefers-reduced-motion: reduce)" srcset="site/assets/clip-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="site/assets/clip-dark.gif">
  <img src="site/assets/clip-light.gif" width="390" alt="Two Codex and two Claude Code on one Linux computer with 16 GB, each asked to check the types of VS Code. Without loadcap all four checks run at once and the memory fills up: one is killed after 57 seconds and another after 137, the others are done after 198. With loadcap, in its second round, they take turns: at most 8.9 GB are in use, and all are done after 124 seconds. All rounds: 18 of 36 checks killed without loadcap, 0 of 36 with it. Four builds of Excalidraw on a Mac with 7 GB: 7 minutes or more without loadcap, in 3 of 5 rounds over 10; with it under 5. Jobs that fit side by side don’t need it.">
</picture>

Four agents type-check VS Code at once on Linux with 16 GB: two of the four checks were killed in each of nine rounds; with loadcap all finished. A script played the model. [What the film shows, and all rounds](docs/worktrees.md#the-short-film)

**Install it on macOS or Linux, with [Homebrew](https://brew.sh).** `loadcap init` asks before it sets up your agents:

```bash
brew install ibrahem-al/tap/loadcap &&
  loadcap init
```

No account, no telemetry, no root. [Without Homebrew, also on a Linux server](#install) · [Windows (experimental)](docs/faq.md#does-it-run-on-windows) · [See a job wait first](#quickstart) · [Remove it](#uninstall)

**How it works:** `loadcap run --` in front of a build or test starts it when [its cores and memory](docs/run.md#sizes) fit beside what
already runs, and lets it wait otherwise, across terminals, agents and Git worktrees. Agents can [do this by themselves](#how-agents-use-it).
With [`loadcap limits 50%`](docs/control.md), it shares out only half of your cores and memory.

**Not sure that you need it?** Look before you install anything, on macOS or Linux with [uv](https://docs.astral.sh/uv/getting-started/installation/). This says
[how often your agents' builds and tests ran at the same time](docs/look.md#before-you-use-it-loadcap-overlaps) last week, and also if you don't need loadcap:

```bash
uvx --from git+https://github.com/Ibrahem-al/loadcap \
  loadcap overlaps
```

It reads the logs that Claude Code and Codex keep on your computer. Your prompts are in them too: it takes only the commands, their folders
and times, changes none of your files and sends nothing. [What it can't tell](docs/look.md#before-you-use-it-loadcap-overlaps) · [A loop or a lock file instead?](#compared-with)

**Only one agent?** With `leftovers` instead of `overlaps`, the same line lists the dev servers, test watchers and headless browsers that agents
[left running](docs/look.md#when-they-stay), with their ports and memory. It ends nothing. Most entries say "maybe", because you may still want that server.

**What you will notice:** builds that fit start at once, as before; one that doesn't waits and says for what. (Claude Code shows that only
when the build has ended, [its status line](docs/look.md#claude-code) at once; `loadcap init` adds that line if you have none.) On a big computer that may never happen: `loadcap init` says
how many builds fit on yours. **No agents, but one build slows everything down?** `loadcap run --max-cpu 4 -- make -j8` [holds it to about 4 cores](docs/run.md#a-cpu-limit).

[![CI](https://github.com/Ibrahem-al/loadcap/actions/workflows/ci.yml/badge.svg)](https://github.com/Ibrahem-al/loadcap/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

**Status:** young. First released in December 2026, one maintainer, [experimental on Windows](docs/faq.md#does-it-run-on-windows).
[Who makes it, who uses it so far, and what AI wrote](docs/faq.md#who-makes-it-and-is-it-written-by-ai).
The original is [Ibrahem-al/loadcap](https://github.com/Ibrahem-al/loadcap); a fork can be older.

## Install

**With [Homebrew](https://brew.sh), on macOS or Linux.** This takes a minute or two. It asks whether to trust the formula, and maybe also whether to install it:

```bash
brew install ibrahem-al/tap/loadcap
```

Then type `loadcap init`. It starts loadcap, now and at every login, shows you one job waiting for another, and asks before it sets up your agents.
To look at it first without all that: [Quickstart](#quickstart).

**With nothing but `curl`, on macOS or Linux.** This one line gets [uv](https://docs.astral.sh/uv/) from its makers, loadcap with uv, and Python if there is none.
Then `loadcap init` starts loadcap, now and at every login, and asks before it sets up your agents. No root; the commands go into `~/.local/bin`. (NixOS: [with Nix](docs/faq.md#nixos-and-nix).)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh && ~/.local/bin/uv tool install https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz && ~/.local/bin/loadcap init
```

Open a new terminal afterwards: the old one doesn't find `loadcap` yet.

**With [pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html), Git and Python 3.9 or newer:** `pipx install git+https://github.com/Ibrahem-al/loadcap`, then `loadcap init`

This page describes 0.8.1 (`loadcap --version` shows yours).
[Windows, also in one line (experimental)](docs/faq.md#does-it-run-on-windows) · [uv and upgrades](#other-installs-and-upgrades) · [Linux servers, WSL](docs/faq.md#does-it-run-on-linux) · [containers](docs/containers.md) · [`loadcap: command not found`](docs/faq.md#loadcap-command-not-found) · [Uninstall](#uninstall)

## Quickstart

In a regular terminal. This installs no service and changes no agent's files.

```bash
loadcap start
loadcap doctor
```

`doctor` starts two tiny jobs, so you see one wait for the other:

```text
    loadcap run: queued, number 1 in the queue (waiting for CPU cores (18 of 18 asked for)); ... held by 'test job 1' (running 0 s)
    the second job runs
ok     queue        works: the second job waited 2 s, until the first had ended
```

With uv, this shows the same before you install anything. It stops loadcap again; a small folder, `~/.loadcap`, stays:

```bash
uvx --from git+https://github.com/Ibrahem-al/loadcap \
  sh -c 'loadcap start && loadcap doctor; loadcap shutdown'
```

<a id="watch-a-build-wait-for-just-enough-room"></a>Now a command of your own, in several projects or Git worktrees at once:

```bash
loadcap run -- npm run build
```

It says how much room it wants: `asks the queue for 4 cores and 4 GB (usual for npm run build)`. Builds that fit run side by side, so on a
big computer none may have to wait. To see your own take turns: `loadcap limits --jobs 1` first, and `loadcap limits --jobs off` afterwards.
Take a build of more than 10 seconds: a command that took less the last time starts at once, and loadcap says nothing about it.
One that waits [says for what](docs/worktrees.md#the-build-in-the-demo). You get its output and [exit code](docs/run.md#how-a-run-can-end).
`loadcap status` shows what runs and waits. `loadcap shutdown` ends the trial.
[If it does not start](docs/faq.md#it-does-not-start-or-loadcap-run-says-coordinator-unavailable)

<a id="keep-it-running"></a>**To keep it, run `loadcap init`.** loadcap then starts at every login. It also offers to
[set up your agents](#how-agents-use-it). An agent in a sandbox, such as Codex, needs this most: a `loadcap run` in there can't start loadcap.

**If loadcap can't be reached, your command still runs**, without the queue, and says so. With
[`loadcap run --strict`](docs/run.md#never-without-the-queue---strict) it doesn't start.

Tried loadcap on a real project? [What did you run, and would you use it again?](https://github.com/Ibrahem-al/loadcap/discussions/103)

## How agents use it

<a id="a-hook-that-wraps-commands-for-the-agent"></a>For Codex and Claude Code, this adds a short block of rules, a skill for Claude Code, and a hook that puts
`loadcap run` in front of heavy commands such as `next build`, `cargo test` and `pytest`:

```bash
loadcap agents install --codex --claude --hooks
```

If you said yes in `loadcap init`, that is done. Open a new session. Codex asks about the hook first: choose "Review hooks", open `PreToolUse` and press `t` on the hook whose command names loadcap. [Files it changes](docs/agent-integration.md#what-loadcap-agents-changes).
Undo: `loadcap agents uninstall --codex --claude`.

- **A command you always allow is not queued.** With `Bash(npm run build:*)` in Claude Code's permissions, the hook leaves that build
  alone. `loadcap doctor` names such rules and [what to write instead](docs/agent-integration.md#a-rule-that-keeps-a-command-out).
- **Claude Code asks about `loadcap run -- npm run build`?** Its "don't ask again" would allow `loadcap run *`, so every command. Answer
  "Yes", and [allow only that build](docs/agent-integration.md#a-rule-that-keeps-a-command-out).
- **The hook skips what it can't read with certainty**, such as loops and scripts.
  [What it queues](docs/agent-integration.md#what-counts-as-heavy)
- **A long wait** is normally no problem for Codex and Claude Code. For an agent that ends slow commands, `export LOADCAP_MAX_WAIT=90`
  before you start it: the command then [gives up in time and keeps its place](docs/run.md#giving-up-after-a-while---max-wait).

| Agent | Set it up |
|---|---|
| Codex, Claude Code | the line above, or [a plugin](docs/agent-integration.md#install-it). [More on Codex](docs/codex.md) |
| <a id="gemini-cli"></a>Gemini CLI | `gemini extensions install https://github.com/Ibrahem-al/loadcap` ([details](docs/agent-integration.md#gemini-clis-extension)) |
| <a id="cursor-copilot-opencode-and-other-agents"></a>Cursor, Copilot CLI, opencode, Cline, Antigravity, Crush, Kilo Code, Pi ([as a Pi extension](docs/works-with.md#pi)), Qwen Code | `loadcap hook cursor --write`, with [the name of your agent](docs/works-with.md#set-up-a-hook-and-check-it), on macOS and Linux. On Windows [only the rules](docs/works-with.md#windows) |
| Others, and apps that run several | [Works with](docs/works-with.md) |
| <a id="an-mcp-server"></a>Any agent with MCP | [`loadcap mcp`](docs/agent-integration.md#mcp-server) lets it ask how busy the machine is |

<a id="size-a-job-and-set-limits"></a>

## Keep the computer usable

| To | Type | What happens |
|---|---|---|
| keep half of it for yourself | `loadcap limits 50%` | All jobs together may ask for half of the cores and memory; more jobs wait. Running ones are slowed to half of the CPU. |
| the same, only [while you use it](docs/configuration.md#limits-by-situation) | `loadcap limits when active 50%` | When you are away, jobs get all of it. |
| only slow the jobs | `loadcap cap 40 --jobs-only` | Together they use at most about 40% of the CPU. |
| quiet fans | `loadcap fan quiet` | While the fans are loud, jobs are slowed, and paused if that isn't enough. Only where loadcap [can read the fans](docs/faq.md#why-is-my-fan-still-loud-after-loadcap-fan-quiet). |
| reserve room for a job | `loadcap run --cpu 4 --ram 6 -- npm test` | It waits for 4 cores and 6 GB, and [some tools](docs/run.md#workers-inside-a-command) are asked to use 4 workers. It can still use more. |
| limit a job | `loadcap run --max-cpu 4 --max-ram 8 -- npm test` | Above 4 cores it is [slowed](docs/run.md#a-cpu-limit), above 8 GB it is [ended](docs/run.md#a-hard-memory-limit), with all its children. |
| share one simulator or port | `loadcap run --slot simulator -- npm test` | [One job at a time](docs/run.md#things-only-one-job-may-use---slot) has it. |

`loadcap limits`, `cap` and `fan` print how to undo the change. Without `--cpu` and `--ram`, loadcap [chooses the sizes](docs/run.md#sizes),
from earlier runs if it can. Give `--ram` for anything big.
[More examples, by problem](docs/control.md)

<a id="control-jobs"></a><a id="features"></a>

## See and control jobs

| Command | What it does |
|---|---|
| `loadcap status`, `loadcap top` | shows the jobs, once or [live with keys](docs/look.md#watch-the-queue-loadcap-top) |
| `loadcap pause ID`, `resume ID` | freezes a job, and lets it go on; `--all` [for every job](docs/control.md#a-paused-job-holds-up-the-others) |
| `loadcap stop ID`, `cancel ID` | ends a job; `cancel` also takes it off the list |
| `loadcap priority ID 1` | puts a waiting job in front (3 is last) |
| `loadcap overlaps` | says from your agents' own logs [how often their builds ran at the same time](docs/look.md#before-you-use-it-loadcap-overlaps), also before you use loadcap |
| `loadcap report` | [looks back](docs/look.md#look-back-loadcap-report): did the queue help, long waits, wrong sizes, bad ends |
| `loadcap disk` | shows [what takes the space](docs/look.md#what-takes-the-space-loadcap-disk); deletes nothing |
| <a id="what-agents-left-running"></a>`loadcap leftovers` | lists dev servers, browsers and tests that [agents left running](docs/look.md#what-agents-left-running-loadcap-leftovers); `--stop` ends those that certainly are, after a question |
| `/loadcap-queue` in Claude Code | shows the jobs and the leftovers [beside the chat](docs/look.md#beside-the-chat-in-claude-code-loadcap-queue). Needs loadcap's plugin |

The dashboard can pause, stop and cancel jobs too, and set limits. `loadcap start` prints its address.

![The loadcap dashboard: two jobs run, and one waits, with the reason why it waits](docs/assets/dashboard.png)
<sub>Three demo jobs under a limit of 8 cores: two run, one waits.</sub>

<a id="how-it-works-and-the-safety-model"></a>

## What it does to your computer

The coordinator, a Python program (about 70 MB in memory), keeps the queue. It listens on `127.0.0.1:7777`. Its data is in `~/.loadcap`.

- **No telemetry, no account, no root.** It sends something out only if you set up a [relay](docs/relay.md) of your own or run jobs on Kaggle.
- **It leaves other programs alone**, with two exceptions. `loadcap leftovers --stop` ends what agents left running, after a question. On macOS, while
  `loadcap cap 40` or a fan limit slows jobs, agents' busy commands get a [lower priority](docs/faq.md#does-loadcap-throttle-applications-it-did-not-launch).
  You can turn that off. [`throttle_agent_duty`](docs/configuration.md#settings), off by default, also pauses them for moments.
- **It can end one of its own jobs** when memory runs short, first one that
  [uses far more than it asked for](docs/architecture.md#whom-the-guard-asks-first). You then have to start it again.
- **It can't promise enough memory.** The machine [can still swap](docs/benchmark.md#what-this-shows-and-what-it-does-not).
- **It has no password.** Web pages and other computers are refused, but any program on your computer can use it, also to change your
  limits unless you [lock them](docs/configuration.md#lock-your-limits-limits_locked). [Security](SECURITY.md)
- **If it crashes**, [your jobs go on](docs/faq.md#what-happens-if-the-coordinator-crashes).

## Benchmark

It can help when jobs need more memory than there is. On Linux (4 cores, 16 GB of RAM, 3 GB of swap), the kernel killed 20 of 88 jobs
started all at once, none of the 88 through loadcap (0.6.1; four runs each). 40 of the 88 are real builds and type-checks, and 12 of
those were killed. The other 48 are synthetic (8 killed): they took about as long either way, and in three of
their eight runs all at once was done sooner. The real ones:

| Median time until every job had succeeded, restarts included | All at once | Through `loadcap run`, sizes declared |
|---|---|---|
| 4 VS Code type-checks | 221 s (8 of 16 jobs killed) | 144 s (0 killed) |
| 6 Grafana builds | 226 s (4 of 24 killed) | 220 s (0 killed) |

Through loadcap these ran one at a time, so a plain loop should take about as long.
[On a Mac with 7 GB](docs/benchmark.md#on-a-mac), four Excalidraw builds took 141-191 s through loadcap; all at once, over 300 s.
Where jobs [fit anyway](docs/benchmark.md#when-the-jobs-would-have-fit-anyway), a limit costs time: 42 s instead of 23 s.
[All results and the method](docs/benchmark.md)

<a id="compared-with"></a>**Do you need it?** For a known list of jobs a loop is enough, and for one job at a time a lock file.
[`make -j4`, `nice`, `systemd-run` and others](docs/faq.md#why-not-make--j4-nice-systemd-run-gnu-parallel-or-a-semaphore) ·
[Other queues for agents, tried](docs/comparison.md) · [You already have a script for this?](docs/own-queue.md)

## Other installs and upgrades

[uv](https://docs.astral.sh/uv/getting-started/installation/) works on macOS, Linux and Windows, and can fetch Python too
([from a clone](CONTRIBUTING.md#development-setup)):

```bash
uv tool install git+https://github.com/Ibrahem-al/loadcap
```

With [mise](https://mise.jdx.dev), and uv or pipx: `mise use -g pypi:Ibrahem-al/loadcap`
(it skips releases of the last 24 hours, so you may get an older one; `--minimum-release-age 0s` in front of `pypi:` takes the newest).
[With Nix, also on NixOS](docs/faq.md#nixos-and-nix)

**Upgrade** with `brew update` and `brew upgrade loadcap`, `pipx upgrade loadcap`, `uv tool upgrade loadcap`,
`mise upgrade pypi:Ibrahem-al/loadcap` (for a security repair of today with `--minimum-release-age 0s`, as above), or `scoop update` and
`scoop update loadcap`. On macOS and Linux, jobs that run or wait go on.
On Windows, first wait until `loadcap status` shows no job, then run `loadcap shutdown`. After the upgrade check `loadcap --version`
([still the old one?](docs/faq.md#the-version-did-not-change-after-an-upgrade)), and run `loadcap doctor`: it says how to restart the coordinator.

### Uninstall

1. `loadcap agents uninstall --all` removes the rules and hooks of Codex, Claude Code and Gemini CLI, and the files that `loadcap hook` saved.
   It names what it leaves: files that you have changed, and copies of yours (`*.loadcap-backup-*`) that differ from the file now. If you used them:
   - Cursor rule: `loadcap agents uninstall --cursor .` in that project
   - plugin: [two commands](docs/agent-integration.md#install-it) for Codex or Claude Code, `gemini extensions uninstall loadcap` for Gemini CLI,
     `qwen extensions uninstall loadcap` for Qwen Code
   - MCP server: `codex mcp remove loadcap`, `claude mcp remove --scope user loadcap` or `gemini mcp remove --scope user loadcap`
   - `loadcap hook NAME --file`: take loadcap's entry out of [your file](docs/works-with.md#set-up-a-hook-and-check-it) again
   - shims: `loadcap shims remove`, and take their folder out of `PATH` where you added it
2. End the agents' open sessions: a `loadcap run` there would start loadcap again.
3. `loadcap uninstall` removes the service, with `--purge` also history and settings, for good.
4. `brew uninstall loadcap`, `pipx uninstall loadcap`, `uv tool uninstall loadcap`, `mise unuse -g pypi:Ibrahem-al/loadcap` or `scoop uninstall loadcap`.

<a id="faq"></a>

## Read on

- **Use it:** [`loadcap run`](docs/run.md) · [see what goes on](docs/look.md) · [FAQ](docs/faq.md) · [all pages, and who needs which](docs/README.md)
- **Set it up:** [agents](docs/agent-integration.md) · [configuration](docs/configuration.md) · [training runs](docs/training-client.md) · [CI runners on one machine](docs/ci-runners.md) ·
  [in a tool of your own](docs/for-tool-makers.md)
- **Look inside:** [architecture](docs/architecture.md) · [HTTP API](docs/API.md) · <a id="roadmap"></a>[roadmap](docs/ROADMAP.md)

### Guides, also for people who don’t use loadcap

- [How many coding agents can my computer run at once?](https://ibrahem-al.github.io/loadcap/how-many-coding-agents-at-once/)
- [My Mac gets slow when several coding agents work](https://ibrahem-al.github.io/loadcap/mac-slow-parallel-coding-agents/) ·
  [What happens when four agents build at once, measured](https://ibrahem-al.github.io/loadcap/four-agents-build-at-once/)
- [Can I run two of these at the same time?](https://ibrahem-al.github.io/loadcap/run-two-at-once/) npm, cargo, pytest, Gradle, git and more, measured ([all numbers](https://ibrahem-al.github.io/loadcap/run-two-at-once/numbers/))
- [Claude Code subagents and memory](https://ibrahem-al.github.io/loadcap/claude-code-subagents-memory/) ·
  [Codex subagents and memory](https://ibrahem-al.github.io/loadcap/codex-subagents-memory-mac/) ·
  [/tmp is in RAM on Ubuntu 26.04](https://ibrahem-al.github.io/loadcap/tmp-in-ram-ubuntu-coding-agents/)
- [Exit code 137, “Killed”](https://ibrahem-al.github.io/loadcap/exit-code-137-killed/) ·
  [Exit code 137 in Codex](https://ibrahem-al.github.io/loadcap/codex-exit-code-137/) ·
  [“Your system has run out of application memory”](https://ibrahem-al.github.io/loadcap/mac-out-of-application-memory/)
- [Cargo: “Blocking waiting for file lock on build directory”](https://ibrahem-al.github.io/loadcap/cargo-build-directory-lock/) ·
  [Cargo in Codex worktrees](https://ibrahem-al.github.io/loadcap/codex-worktrees-cargo-target/) ·
  [xcodebuild: “database is locked”](https://ibrahem-al.github.io/loadcap/xcodebuild-parallel-agents/)
- [What to write in AGENTS.md about builds and tests](https://ibrahem-al.github.io/loadcap/agents-md-builds-and-tests/) ·
  [One limit for Turborepo, Nx and pnpm in all terminals](https://ibrahem-al.github.io/loadcap/monorepo-concurrency-turbo-nx-pnpm/) ·
  [Eight ways to queue builds](https://ibrahem-al.github.io/loadcap/build-queue-for-coding-agents/)
- [Limit CPU on macOS](https://ibrahem-al.github.io/loadcap/limit-cpu-of-a-build-macos/) ·
  [Limit memory on macOS](https://ibrahem-al.github.io/loadcap/limit-memory-of-a-process-macos/) ·
  [Limit both on Linux](https://ibrahem-al.github.io/loadcap/limit-memory-cpu-linux-command/)
- [All guides](https://ibrahem-al.github.io/loadcap/#guides)

## Contributing

[Tell us what gets in your way](https://github.com/Ibrahem-al/loadcap/issues/new/choose), or make
[your first pull request](CONTRIBUTING.md#your-first-pull-request). Thanks to
[everyone who has](https://github.com/Ibrahem-al/loadcap/graphs/contributors).

How it is looked after: [how a release is made](docs/releasing.md) · [changelog](CHANGELOG.md) ·
[security advisories](https://github.com/Ibrahem-al/loadcap/security/advisories) · [what the security checks cover](docs/SECURITY_REVIEW.md)

[Code of Conduct](CODE_OF_CONDUCT.md) · [Report a vulnerability in private](SECURITY.md)

## License

Apache-2.0: free, without a warranty, at your own risk. [What that means here](packaging/claude-directory/TERMS.md). Copyright the loadcap authors.
