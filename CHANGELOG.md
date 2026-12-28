# Changelog


All notable changes to this project are documented in this file.


The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## [Unreleased]


### Added


- The MCP `list_jobs` tool now includes `queue_position` for waiting jobs when the coordinator provides it.
- `loadcap status` now shows each waiting job's place in the queue and what it is waiting for, for example `build 2 [number 1 in the queue, waiting for CPU cores (16 of 18 in use)]`. Thanks to @gravion-ux (#62).
- `loadcap leftovers` lists dev servers, headless browsers, test runs, type checkers and MCP servers that coding agents left running, and shows why it thinks so. `--stop` asks first, then ends the ones that are certainly left over; a "maybe" is ended only by its id. Works without the coordinator, on macOS and Linux ([how it decides](docs/architecture.md#leftovers)).
- `loadcap run --max-wait 90` gives up when the command hasn't started after 90 seconds, with exit code 75. Run the same command again from the same folder within 10 minutes and it gets its old place in the queue back. Set a default with `LOADCAP_MAX_WAIT` ([details](docs/agent-integration.md#giving-up-after-a-while---max-wait)).
- `loadcap run --strict` stops with exit code 69 when the coordinator can't be reached, instead of running the command without a lease.
- `loadcap run --max-ram 8` ends a command and everything it started when they use more than 8 GB, with exit code 122 and a message that says what used the memory. It also works when the coordinator is down and in Codex’s sandbox. Off by default; set `job_max_ram_gb` in `config.json` to limit every run ([details](docs/agent-integration.md#a-hard-memory-limit)).


### Fixed


- `loadcap run` now rejects negative, NaN and infinite values for `--cpu`, `--ram`, `--vram` and `--est` before starting a coordinator or command.
- `loadcap awake --` now reports a missing command instead of silently starting a timed keep-awake session.
- The agent hook now waits up to 3 seconds for the coordinator instead of 1, so heavy commands still queue when the machine is overloaded and slow to answer.
- `loadcap agents install`, `uninstall` and `loadcap init` write through a linked `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` to your dotfiles. They used to replace the link with a separate file.


## [0.4.0] - 2026-12-26


**After upgrading, run `loadcap init` again.** This restarts the coordinator so the fixes take effect.


### Added


- An explicit `loadcap run --cpu N` now asks Cargo, Go, `cmake --build` with Ninja or Xcode, and `pytest -n auto` or `-n logical` to use N workers. Your own worker settings take precedence. Disable this for one run with `--no-worker-limits` or for all runs with `LOADCAP_WORKER_LIMITS=0` ([details](docs/agent-integration.md#workers-inside-a-command)) (#49).


### Fixed


- A job that fits only by using some reserved RAM can start alone after 30 seconds on an idle machine. If it still won’t fit, the queue explains what to change (#45).
- On macOS, loadcap discounts memory that running jobs still hold when deciding whether another job fits (#46).
- Stop and Cancel now end frozen workers even if the paused job’s main process has died (#51).


## [0.3.0] - 2026-12-26


**After upgrading, run `loadcap init` again.** It restarts the coordinator service. Until then, the new command and agent hook may still be talking to an older coordinator that lacks these features.


### Added


- `loadcap run` learns CPU and memory needs from earlier runs in the same project. Explicit `--cpu` and `--ram` flags still win (#39).
- `loadcap sizes` shows local history. Use `forget` to clear it, `off` to disable learning and `on` to resume it (#39).
- Waiting commands show their queue position, what they need, what’s free and which jobs hold the rest (#39).
- Commands now queue in Codex CLI’s default and read-only sandboxes without network access. Set `"sandbox_queue": false` in `config.json` and restart the coordinator to disable this (#40).
- A benchmark on a Mac with 7 GB: four builds started at once were not done after 5 minutes in any of four runs. Through
