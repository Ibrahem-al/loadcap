# loadcap

**A local compute governor that keeps parallel AI coding agents and heavy dev builds from melting your laptop.**

[![CI](https://github.com/Ibrahem-al/loadcap/actions/workflows/ci.yml/badge.svg)](https://github.com/Ibrahem-al/loadcap/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

**Website and guides:** https://ibrahem-al.github.io/loadcap/, with short answers on
[slow Macs with parallel agents](https://ibrahem-al.github.io/loadcap/mac-slow-parallel-coding-agents/),
[limiting the CPU of a build](https://ibrahem-al.github.io/loadcap/limit-cpu-of-a-build-macos/) and
[limiting the memory of a process](https://ibrahem-al.github.io/loadcap/limit-memory-of-a-process-macos/) on macOS.

Five agents each decide to run `next build`, `cargo test` or a Playwright loop at the same moment. Each one
is reasonable on its own; together they push the machine into swap, the fans hit full speed, and every
build takes longer than if they had waited their turn. Nothing on a laptop decides whose turn it is.

loadcap is that referee. It is a small coordinator on `127.0.0.1` plus a CLI. Wrap a heavy command in
`loadcap run` and it leases CPU and RAM first, waits in a queue while the machine is full, and runs the
command in its own process group, where loadcap can slow it down, freeze it or stop it without touching
anything else. A guard watches swap and memory pressure and stops the lowest-priority job before the
machine starts swapping. A one-time setup adds a short rules block to your agents' instruction files so
Codex, Claude Code, Gemini CLI or Cursor wrap their own heavy commands. For Codex and Claude Code, an
optional hook does it even when the agent forgets.

> **Status: early (v0.4.0), macOS-first.** The core (leases, queue, `loadcap run`, signal-based throttling,
> the RAM/swap guard, the CLI and the dashboard) also runs on Linux. Sleep/wake handling and fan readings are
> macOS-only for now, and background-priority throttling has no effect on Linux. Windows is not supported.
> See [docs/faq.md](docs/faq.md) and the [roadmap](docs/ROADMAP.md).

![A terminal session: a capped job queues until the first one ends](docs/assets/demo.svg)
<sub>Recorded with `scripts/terminal_demo.sh` against a throwaway instance; nothing in it is staged.</sub>

## Install

No root needed. With Homebrew:

```bash
brew install ibrahem-al/tap/loadcap
loadcap init
```

Or with pipx or uv (Python 3.9 or newer):

```bash
pipx install git+https://github.com/Ibrahem-al/loadcap     # or: uv tool install git+https://github.com/Ibrahem-al/loadcap
loadcap init
```

Neither pipx nor uv? [Installing uv](https://docs.astral.sh/uv/getting-started/installation/) is one command;
`sudo apt install pipx` works on Debian and Ubuntu. If the shell then says `loadcap: command not found`, run `pipx ensurepath` (or `uv tool update-shell`) and open a new terminal. With a Python
older than 3.9, use uv: it fetches a newer one itself. loadcap is not on PyPI yet.

`loadcap init` creates `~/.loadcap`, compiles the two small macOS helpers if the Xcode Command Line Tools are there
(skipped otherwise), installs a launchd user agent (macOS) or a systemd user unit (Linux) that keeps the coordinator
running, and says how to set up your agents. It takes a few seconds. Without a systemd user session (a container, WSL
without systemd) there is no service: `loadcap run` starts the coordinator when it is needed.

If something is in the way (the port is taken, a sandbox, no service), the message says what to do; more in the
[FAQ](docs/faq.md#it-does-not-start-or-loadcap-run-says-coordinator-unavailable).

**Upgrade:** `brew upgrade loadcap`, `pipx upgrade loadcap` or `uv tool upgrade loadcap`, then `loadcap init` again: it
restarts the coordinator on the new version.

**Uninstall:** `loadcap agents uninstall --all` (rules and hooks), `loadcap uninstall --purge` (the service and
`~/.loadcap`), then `brew uninstall loadcap`, `pipx uninstall loadcap` or `uv tool uninstall loadcap`.

From a clone:

```bash
git clone https://github.com/Ibrahem-al/loadcap && cd loadcap
python3 -m venv .venv && .venv/bin/pip install --upgrade pip   # macOS system Python ships an old pip
.venv/bin/pip install -e .
.venv/bin/loadcap init
```

The built dashboard is committed in `loadcap/dashboard`; Node.js is only needed to change it
(`cd web && npm ci && npm run build`).

## Quickstart

See it work: start a job, and look at the dashboard while it runs.

```bash
loadcap run --cpu 1 --ram 0.1 --label "my first job" -- sleep 30 &
open http://127.0.0.1:7777                 # the dashboard (Linux: xdg-open)
```

Then put `loadcap run` in front of the real thing:

```bash
loadcap run --cpu 4 --ram 6 --label "next build" -- npm run build
loadcap run -- pytest -n 4                 # no flags: what earlier runs needed, else 2 cores, 2 GB
loadcap status                             # the machine, the caps, every job
loadcap cap 50                             # live CPU cap for loadcap jobs: 50 % of the machine
loadcap fan quiet                          # macOS: slow jobs down when the fans pass ~2000 RPM
loadcap pause <job_id>   /   loadcap resume <job_id>   /   loadcap stop <job_id>
loadcap cancel <job_id>                    # end a job and drop it from the list
loadcap leftovers                          # dev servers, browsers, tests that ended agents left running
```

If it says `queued`, there is not enough free RAM or CPU for what it asks: it starts by itself when there is, or now if you
ask for less (`--ram`). `loadcap run` keeps the command's exit code (128 + the signal if it was killed, as in a shell),
forwards Ctrl-C to it, and releases the lease when it ends. If the coordinator cannot be reached it says why and runs
the command directly, so wrapping is safe in scripts and Makefiles. If it restarts, waiting commands keep their place; if
it stays away, they run without it after about a minute (`--strict`: not at all). `--max-wait 90` gives up after 90 seconds
and keeps the command's place in the queue for 10 minutes ([details](docs/agent-integration.md#giving-up-after-a-while---max-wait)).

With `--cpu N`, loadcap also tells Cargo, Go, CMake (Ninja, Xcode) and `pytest -n auto` to start about N workers instead of
one per core. Variables you set yourself stay as they are; `--no-worker-limits` switches it off
([details](docs/agent-integration.md#workers-inside-a-command)).

`--ram` reserves memory; it doesn't stop a command that takes more. `--max-ram` does: `loadcap run --max-ram 8 -- npm test` ends the
command and everything it started when they use more than 8 GB, with exit code 122
([details](docs/agent-integration.md#a-hard-memory-limit)).

![The loadcap dashboard with demo jobs](docs/assets/dashboard.png)
<sub>The dashboard, with five clearly labelled demo jobs (each one a real `loadcap run` wrapping `sleep`)
and a cap of 8 cores, so two run and three wait. Made with `scripts/demo_instance.py`.</sub>

## How agents use it

```bash
loadcap agents install --codex          # ~/.codex/AGENTS.md
loadcap agents install --claude         # ~/.claude/CLAUDE.md and the skill in ~/.claude/skills/loadcap
loadcap agents install --gemini         # ~/.gemini/GEMINI.md
loadcap agents install --cursor .       # .cursor/rules/loadcap.mdc in this project
loadcap agents uninstall --all          # remove the blocks again
```

With `CODEX_HOME` or `CLAUDE_CONFIG_DIR` set, the files go to that folder instead. Agents read them when a session
starts, so open a new one. Each install writes a timestamped backup first, puts the rules between `<!-- loadcap:begin -->` and
`<!-- loadcap:end -->` markers (so they can be updated or removed without touching anything else), and
prints what it changed. The rules are short: wrap anything over 2 cores, 2 GB or a minute in
`loadcap run`, use `loadcap cap` / `loadcap fan` when asked to slow down, pass the rule to subagents.
Read them in [`loadcap/agents/rules.md`](loadcap/agents/rules.md). Plain shell works too:

```make
build:
	loadcap run --cpu 6 --ram 8 --label "make build" -- $(MAKE) real-build
```

### A hook that wraps commands for the agent

Rules are easy to forget in a long session. For Codex CLI and Claude Code, `--hooks` also adds a hook that puts
`loadcap run` in front of heavy commands (`next build`, `cargo test`, `pytest -n 8`, ...) before they run:

```bash
loadcap agents install --codex --claude --hooks
```

If loadcap isn't running, commands run as they were. Three things to know:

- **Codex's default sandbox works without any setting.** `loadcap run` queues there too, if the coordinator is already
  running; the other `loadcap` commands need a terminal ([details](docs/agent-integration.md#codex-and-its-sandbox)).
- Codex asks you to trust the hook once, when you next start it.
- Time spent in the queue counts toward the agent's own command timeout.

The hook and the loadcap skill also come as a plugin (use one way or the other, and install loadcap first):

```bash
codex plugin marketplace add Ibrahem-al/loadcap && codex plugin add loadcap@loadcap
claude plugin marketplace add Ibrahem-al/loadcap && claude plugin install loadcap@loadcap
```

What it wraps and what it leaves alone:
[docs/agent-integration.md](docs/agent-integration.md#the-hook-wrapping-heavy-commands-automatically).

### An MCP server

`loadcap mcp` is a stdio MCP server with tools to read the machine's load, ask whether a job would fit, list,
pause, resume or stop jobs, and set the CPU cap:

```bash
codex mcp add loadcap -- loadcap mcp
claude mcp add --scope user loadcap -- loadcap mcp
```

Gemini CLI, desktop apps and the details: [docs/agent-integration.md](docs/agent-integration.md#mcp-server).
The HTTP API for long-running jobs is described there too.

### What agents left running

`loadcap leftovers` lists dev servers, headless browsers, test runs, type checkers and MCP servers whose agent has ended,
with age, CPU, memory, ports, folder and the evidence. It changes nothing. `loadcap leftovers --stop` asks, then ends those
that are certainly left over; a "maybe" is ended only by its id. It needs no coordinator
([how it decides](docs/architecture.md#leftovers)).

## Features

- **Leases and a queue.** Jobs ask for cores, RAM and GPU. A lease is granted only if the job fits in
  free RAM minus a headroom (15 % of the machine's RAM, between 1.5 and 8 GB, unless you set one) and under your caps (cores, RAM, jobs at once, GPU jobs);
  otherwise it waits. A job that fits only without the headroom starts alone after 30 seconds if no loadcap job is running. Priority 1 (someone is waiting) goes before 3 (background).
- **Its own process group per job.** `loadcap run` starts the command with `setsid`, so loadcap can act on
  exactly that group: freeze it (SIGSTOP), continue it, slow it in time slices, or stop it.
- **RAM and swap guard.** Every 2 s it reads swap and memory pressure (`sysctl` on macOS, psutil and PSI
  on Linux). On new swap growth, critical pressure, or free RAM below the headroom, it refuses new leases
  and asks the newest low-priority job to save and stop, escalating to SIGTERM and then SIGKILL only for
  a process it can prove it owns.
- **A hard memory limit per job.** `--max-ram 8` ends a runaway job before it takes the machine down, on macOS and Linux, also
  when the coordinator isn't running.
- **Live CPU cap and fan limit.** `loadcap cap 40` keeps loadcap jobs near 40 % of the machine by running
  them in shorter slices; `loadcap fan quiet|balanced|<rpm>` (macOS) slows jobs, then pauses the
  lowest-priority one, while the fans are over your limit, and resumes when it is quiet.
- **Sleep and wake (macOS).** A 70-line Swift helper hears "will sleep", lets training jobs checkpoint
  and pause, then lets the Mac sleep; jobs paused for sleep resume on wake.
- **Training client.** `loadcap/client.py` (standard library only) checkpoints by compute time (at most
  15 minutes of work at risk), restores exact state including RNG and data order, and honours pause, stop
  and cancel. Works on the Mac, and on Colab and Kaggle through an optional self-hosted relay.
  [docs/training-client.md](docs/training-client.md)
- **Dashboard.** A React page served by the coordinator, live over Server-Sent Events: running and queued
  jobs, the guard, caps, history and per-job controls.

## How it works and the safety model

```
agent / shell ──loadcap run──▶ coordinator (127.0.0.1:7777, SQLite in ~/.loadcap)
                                  │  leases, queue, guard, throttle, sleep/wake
                                  ▼
                         your command, in its own process group
```

- **Local only.** The coordinator binds `127.0.0.1`. Requests whose `Host` or `Origin` is not local are
  refused, so a web page in your browser cannot drive it (DNS rebinding, cross-site requests).
- **No root.** It runs as you, from a launchd user agent or a systemd user unit, and only ever signals
  your own processes.
- **It signals only what it started.** The coordinator's signals go out from two functions only (`_signal_job` and
  `_throttle_signal`, enforced by a test that walks the source). A target must be a process group the
  coordinator launched, or a pid or process group a job reported as its own (`self_pid` / `self_pgid`:
  the training client and `loadcap run` do this), and is bound to its exact start time, so a reused pid
  is never hit. If the coordinator dies while something is frozen, a tiny watchdog process continues it.
  The one exception is yours to ask for: `loadcap leftovers --stop` ends processes loadcap did not start, after a question.
- **What that does and does not protect against.** The API has no authentication: any program running as
  you can call it, and the pid binding is a safety invariant against mistakes (a stale pid, a reused pid,
  a job that ended), not proof of who is calling. A local process that lies in a report can get loadcap to
  signal a process of yours, which it could also signal itself.
- **Relaunching is off by default.** Pressing Resume on a job whose process has exited could have the
  coordinator run the job's `resume_cmd`, a shell command that arrived over the API, outside any sandbox
  your agent runs in. That is off unless you turn it on outside the API (`LOADCAP_ALLOW_RELAUNCH=1` in the
  service's environment, or `"allow_relaunch": true` in `~/.loadcap/config.json`, then restart);
  `PUT /settings` cannot change it. While it is off, Resume of such a job asks the agent session that owns
  it to start it again. If you run agents in a sandbox, also see [SECURITY.md](SECURITY.md).
- **No telemetry, no account, no cloud.** Nothing leaves the machine unless you deploy the optional relay
  ([docs/relay.md](docs/relay.md)) and press Publish.
- **The honest boundary.** loadcap governs jobs launched through it (`loadcap run`, or the HTTP API) or
  cooperating through its client. It does not throttle arbitrary apps (the one narrow exception, background
  priority for busy agent child processes while a cap is active, is in the FAQ). An agent that ignores its rules
  is not stopped (the hook catches many such commands, not all); the guard can still refuse it new leases
  and the dashboard shows the pressure.

Details: [docs/architecture.md](docs/architecture.md). The invariants above are pinned by regression
checks that run against isolated instances in CI; the classes of issue they cover are listed in
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).

## Compared with

| | Doing nothing | `nice` / `renice` | `taskpolicy -b` (macOS) | loadcap |
|---|---|---|---|---|
| Stops five builds starting at once | no | no, they all start | no, they all start | yes, they queue for leases |
| Protects against swap | no | no | no | yes, RAM admission plus a guard that stops jobs |
| Caps total CPU use | no | no (only relative priority) | partly (background QoS) | yes, live CPU cap |
| Pause / resume a running build | by hand (`kill -STOP`) | no | no | yes, per job, dashboard or CLI |
| Agents do it on their own | no | only if told | only if told | yes, with the rules block or the hook |
| Needs | nothing | nothing | macOS | Python 3.9+, a background service |

cgroups and systemd slices can enforce hard limits on Linux and are more precise for a single process
tree; loadcap is about deciding *which* job runs *when* across many independent agents, and it works the
same way on macOS, which has no cgroups. (`--max-ram` uses a cgroup where systemd offers one.) A cgroup v2 backend for the rest is on the
roadmap.

## Benchmark

**When the jobs need more memory than the machine has.** On a 4-core Linux machine with 16 GB of RAM and 3 GB of
swap, four runs each, starting everything at once got 21 of 88 jobs killed for memory. Through `loadcap run`, none
were.

| Median time until every job had succeeded | All at once | Through `loadcap run`, sizes declared |
|---|---|---|
| 4 VS Code type-checks | 219 s (8 of 16 jobs killed) | 120 s (0 killed) |
| 6 Grafana builds | 191 s (5 of 24 killed) | 175 s (0 killed) |
| 6 synthetic jobs, 24 GB together | 62 s (8 of 24 killed) | 71 s (0 killed) |
| 6 synthetic jobs, 16.5 GB together | 47 s (0 killed) | 66 s (0 killed) |

The times include starting the killed jobs again. The real builds finished sooner through loadcap, the synthetic
jobs usually later. With sizes declared, one real build ran at a time, so a plain loop over them should take about as
long: what loadcap adds is that separate agents don't have to arrange that. Without sizes, two type-checks together
came within 0.2 GB of running out, so give `--ram` for anything big.
[Method, every run and limits](docs/benchmark.md).

**On a small Mac** (a cloud M1 with 3 cores and 7 GB) it is slowness, not kills: four Excalidraw builds started at once
were not done after 5 minutes in any of four runs. Through loadcap 0.2.1 they took 2.4 to 3.2 minutes; a plain loop would do
about as well. See the [benchmark results and limits](docs/benchmark.md#on-a-mac), including two memory problems fixed in 0.4.0 (#45, #46).

**When the jobs would have fit anyway**, waiting only costs time. `bench/bench.py` starts N synthetic jobs (each holds some RAM and keeps some cores busy) all at once, then
the same jobs through `loadcap run` against an isolated instance, and records wall time, peak RAM in use,
peak swap growth, the highest 1-minute load average and the most jobs running at once.

Measured on an Apple M5 Pro (18 cores, 64 GB, macOS), Python 3.9, on 2026-12-13, with 6 jobs of
1.5 GB and 2 busy cores each for 20 s, and a loadcap cap of 6 cores
([raw result](bench/results/20261213-012039.json)). The machine was not idle: other work was running in
both runs, which is why system CPU and total RAM in use are high in both.

| | All at once | Through `loadcap run` (cap 6 cores) |
|---|---|---|
| Wall time until all 6 finished | 22.8 s | 42.4 s |
| Most jobs running at once | 6 | 3 |
| Peak RAM growth over the start | 6.68 GB | 3.11 GB |
| Peak / mean system CPU (sampled every 0.5 s) | 93.4 % / 78.4 % | 62.5 % / 50.8 % |
| Highest 1-minute load average | 9.85 | 11.38 |
| Peak swap growth | 0 MB | 0 MB |
| Exit codes | all 0 | all 0 |

What this shows: loadcap trades wall time for headroom. Under the cap, half as many jobs ran at once,
the peak extra memory roughly halved, and the machine kept about a third of its CPU free, at the cost
of the batch taking about twice as long. The 1-minute load average is a slow-moving number that this
20-second test doesn't capture well (it is also affected by the other work on the machine). Neither run
swapped, because the test was deliberately kept far below the machine's RAM.

To reproduce: `python bench/bench.py --jobs 6 --ram-gb 1.5 --cpus 2 --seconds 20 --cap-cores 6`.
The script refuses to start if the jobs would need more than half of the RAM available at that moment.

## FAQ

**Does it slow down apps I didn't start through it?** It never signals them by itself (`loadcap leftovers --stop` ends what
you confirm). One exception is narrow and
documented: while a CPU cap or fan limit is active on macOS, busy child processes of known agent CLIs
(Codex, Claude Code, Gemini CLI, ...) are moved to background priority with `taskpolicy -b` and moved back
afterwards (`throttle_agent_children`, on by default; turn it off with
`PUT /settings {"throttle_agent_children": false}`). Pausing them in slices is a separate opt-in setting.
Details in [docs/faq.md](docs/faq.md).

**What happens if the coordinator crashes?** Jobs keep running. Anything it had frozen or slowed is
continued by its watchdog. launchd/systemd restart it, and it re-adopts the jobs that still run.

**Does it need the Swift helpers?** No. Without them there is no sleep/wake handling and no fan limit;
everything else works.

**Which port and folder?** `127.0.0.1:7777` and `~/.loadcap`. If 7777 is taken, change both together, in your shell
profile so that your agents see it too: `export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778`. Every setting: [docs/configuration.md](docs/configuration.md). API: [docs/API.md](docs/API.md).

More: [docs/faq.md](docs/faq.md).

## Roadmap

Linux fan and thermal backends, cgroup v2 limits on Linux, GPU monitoring off macOS,
editor status-bar integrations, Windows. The list, with the issues that track it:
[docs/ROADMAP.md](docs/ROADMAP.md).

## Contributing

Issues and pull requests are welcome. `make test` runs the unit tests and every regression suite against
isolated instances (never your running coordinator); `make lint` runs ruff. See
[CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and, for vulnerabilities,
[SECURITY.md](SECURITY.md).

## License

Apache-2.0. Copyright the loadcap authors.
