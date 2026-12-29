# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- When `loadcap run` or `would_fit` refuses a size that can never fit, the message now names the machine's core count or the largest memory request that is possible, so that the next try works. Thanks to @Alexander683 (#114).
- `loadcap sizes` and `loadcap run` show durations of at least 24 hours in days and hours.

### Added

- The agent hook now looks into `run-p`, `run-s` and `npm-run-all` to check the `package.json` scripts they run (including glob patterns like `build:*`).
- The agent hook now queues `ctest -j` / `--parallel` (more than 2 workers) and `meson compile`.
- `loadcap leftovers` recognizes Rspack, Rsbuild, Docusaurus and Gunicorn dev servers. Thanks to @polatoglucem (#74).
- `--ram`, `--vram` and `--max-ram` accept a unit: `4GB`, `4G`, `512MB` or `512M`, in capital or small letters. A number alone still means GB. Thanks to @Leonidas328 (#115).
- `loadcap status --json` prints the jobs, their places in the queue and what they wait for, for other tools ([fields](docs/agent-integration.md#the-queue-for-other-tools-loadcap-status---json)). When the coordinator doesn't answer, it says so instead of showing an empty queue. The idea and the fields come from @joinwell52-AI (#88).
- On Linux with systemd, loadcap pauses jobs before the machine sleeps and resumes them on wake, as on macOS. logind waits 5 s for them unless you allow more ([details](docs/faq.md#what-happens-to-my-job-when-the-laptop-sleeps)).
- On Linux, loadcap reads fan speeds and the CPU temperature from `hwmon`, so `loadcap fan` works there too, on machines whose fans the kernel can read ([thermal states](docs/faq.md)).
- A second Claude plugin with instructions only, no hook and no script, in `packaging/claude-directory`: Claude's plugin directory takes hooks only from verified organizations. The full plugin is still the one in this repository's own marketplace.
- The MCP `list_jobs` tool now includes `queue_position` for waiting jobs when the coordinator provides it.
- `loadcap status` now shows each waiting job's place in the queue and what it is waiting for, for example `build 2 [number 1 in the queue, waiting for CPU cores (16 of 18 in use)]`. Thanks to @gravion-ux (#62).
- `loadcap leftovers` lists dev servers, headless browsers, test runs, type checkers and MCP servers that coding agents left running, and shows why it thinks so. `--stop` asks first, then ends the ones that are certainly left over; a "maybe" is ended only by its id. Works without the coordinator, on macOS and Linux ([how it decides](docs/architecture.md#leftovers)).
- `loadcap run --max-wait 90` gives up when the command hasn't started after 90 seconds, with exit code 75. Run the same command again from the same folder within 10 minutes and it gets its old place in the queue back. Set a default with `LOADCAP_MAX_WAIT` ([details](docs/agent-integration.md#giving-up-after-a-while---max-wait)).
- `loadcap run --strict` stops with exit code 69 when the coordinator can't be reached, instead of running the command without a lease.
- `loadcap run --max-ram 8` ends a command and everything it started when they use more than 8 GB, with exit code 122 and a message that says what used the memory. It also works when the coordinator is down and in Codex’s sandbox. Off by default; set `job_max_ram_gb` in `config.json` to limit every run ([details](docs/agent-integration.md#a-hard-memory-limit)).

### Fixed

- `loadcap awake` on Linux no longer says the machine is kept awake when `systemd-inhibit` is refused, as it is over SSH by default: it now says the machine is not kept awake, shows the refusal, and exits with status 1. Thanks to @zhuzihao0912-ui (#118).
- `loadcap run` says when `config.json` has a setting it doesn't know, such as `job_max_ram` instead of `job_max_ram_gb`, and where the JSON is broken. A misspelled memory limit used to be no limit at all. Thanks to @lechu776 (#112).
- `loadcap agents install` and `uninstall` now only replace or remove a complete marker block, leaving user notes intact when a marker is missing.
- `loadcap agents install --cursor` with a folder that doesn't exist now says so and changes nothing. It used to create the misspelled folder. `uninstall --cursor` says when there is nothing to remove. Thanks to @Leonidas328 (#113).
- The agent hook now looks through `cross-env` (including via `npx` and `package.json` scripts), `caffeinate`, `env` options such as `-u`/`-i`, and `nice -N` shorthand.
- `loadcap status` keeps each job on one line even when its label or reason contains line breaks or tabs.
- `loadcap run` now rejects negative, NaN and infinite values for `--cpu`, `--ram`, `--vram` and `--est` before starting a coordinator or command.
- `loadcap uninstall --purge` now reports incomplete data folder removal and exits with status 1 if files remain.
- `loadcap awake -m` now rejects 0, negative, NaN and infinite minutes. `-m 0` kept a Mac awake until the process was ended by hand, and so did times under a second, which are now rounded up to one second.
- `loadcap awake --` now reports a missing command instead of silently starting a timed keep-awake session.
- `tests/run_all.py` reports unknown suite names and exits with code 2 instead of silently skipping them.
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
  loadcap 0.2.1 they took 2.4 to 3.2 minutes ([numbers and limits](docs/benchmark.md#on-a-mac)) (#44).

### Changed

- Startup errors explain what went wrong and how to fix it. `loadcap init` suggests a first job to try on the dashboard (#42).
- `loadcap agents install` follows `CODEX_HOME` and `CLAUDE_CONFIG_DIR`, uses the configured port and reminds you to open a new session (#42).
- The website adds a benchmark figure and guides to exit code 137, JavaScript heap errors and running agents in parallel Git worktrees (#38).
- The [Linux documentation](docs/architecture.md#background-priority-on-linux) explains why background priority has no effect there. An ordinary user can lower CPU priority but may lack permission to restore it (#37).

### Fixed

- Waiting commands survive a coordinator restart. If it stays down for about a minute, they run directly and return their own exit code (#39).
- Rerunning `loadcap init` after a macOS upgrade restarts the coordinator even when the service file hasn’t changed (#42).
- Setup works without a systemd user session. In that case, `loadcap run` starts the coordinator on demand (#42).
- Commands still run when loadcap can’t write its data folder. Missing commands exit with code 127 (#42).
- Abandoned requests no longer block the queue. Raising the memory reserved for the system drops requests that can no longer fit (#41).
- Loadcap checks free memory and current job usage together to avoid promising the same memory twice (#41).
- Pauses and stops survive restarts, and workers no longer stay frozen or slow after loadcap releases them (#41).
- CPU and fan limits stay active when a worker exits. Fan limits pause running jobs instead of queued commands (#41).
- On macOS, changing the system clock no longer makes running jobs appear to have exited (#41).
- Stop and Cancel reach workers even after their parent exits. Termination signals also reach commands during startup (#41).
- Force-killing a waiting `loadcap run` normally frees its queue position within about 15 seconds, even in a shared session (#43).
- Nested commands share the outer job’s reservation so they can’t get stuck waiting for resources it holds (#43).

## [0.2.1] - 2026-12-26

### Added

- A benchmark of jobs that together need more memory than the machine has, with every raw result:
  [docs/benchmark.md](docs/benchmark.md).

### Fixed

- The memory guard could ask a job that was still waiting for its lease to stop. After some swap growth this kept
  the guard active on an idle machine, and the queue never moved again. It now leaves waiting jobs alone.

## [0.2.0] - 2026-12-26

### Added

- A hook for Codex CLI and Claude Code that puts `loadcap run` in front of heavy commands before they run
  (#7): `loadcap agents install --codex --claude --hooks`. It leaves alone what it cannot parse with
  certainty, commands named in your permission rules, and everything when the coordinator does not answer.
- The hook and the loadcap skill as a plugin for Codex and Claude Code, with this repository as the
  marketplace (`Ibrahem-al/loadcap`, plugin `loadcap@loadcap`).
- `loadcap mcp`: a stdio MCP server (standard library only) with the tools `status`, `would_fit`, `list_jobs`,
  `pause_job`, `resume_job`, `stop_job` and `set_cpu_cap`. Releases attach it as `loadcap-mcp-<version>.mcpb`
  and list it in the MCP Registry as `io.github.Ibrahem-al/loadcap`.
- `GET /leases/check`: whether a job of a given size would start now, queue or be refused, without reserving
  anything.
- A website with guides for slow Macs, CPU and memory limits: https://ibrahem-al.github.io/loadcap/, checked
  by `scripts/check_site.py`.
- The Homebrew formula is built and tested in CI, and each release attaches it with its checksum filled in.
- `tests/run_all.py -j N` runs the regression suites side by side.
- `GET /prometheus`: machine, guard, cap and queue gauges in the Prometheus text exposition format, for
  existing Prometheus or Grafana setups (local-only, like the rest of the API).

### Changed

- Inside an agent's sandbox, `loadcap run` no longer tries to start a coordinator there: it says that it cannot
  reach one and runs the command directly.

### Fixed

- `client.py`: a process forked from a training job (a DataLoader worker, `multiprocessing`) could ignore a
  SIGTERM sent right after it started, leaving whoever sent it waiting. It now dies on the first one.
- Installed with Homebrew on macOS, the background service pointed at the folder of one version and would have
  stopped working after `brew upgrade`. It now uses the path that stays.
- With a proxy configured (`http_proxy`, or in the macOS network settings), loadcap asked the proxy for the
  coordinator on this machine, did not reach it, and ran commands without a lease. Requests to this machine
  now never go through a proxy.
- macOS: with a CPU cap or fan limit active, a process that ended while loadcap was looking at it could make
  loadcap let go of everything it was slowing for a moment, with an error in the log.

## [0.1.0] - 2026-12-13

First public release, extracted from a private tool. Early and macOS-first; the core also runs on
Linux with the macOS-only parts disabled.

### Added

- Coordinator (`loadcap serve`, `loadcap-coordinator`): a FastAPI service bound to `127.0.0.1:7777` with
  state in SQLite (WAL) under `~/.loadcap`.
- `loadcap run [--cpu N] [--ram GB] [--gpu] [--vram GB] [--est MIN] [--priority 1|2|3] [--label TEXT] --
  <cmd>`: leases resources, waits while the machine is full, runs the command in its own process group,
  forwards signals, keeps the command's exit code (128 + the signal number when the command is killed by a
  signal, as in a shell) and releases the lease at the end. Runs the command directly if the coordinator
  cannot be started.
- Leases and admission: CPU cores, RAM against free memory minus a headroom (by default 15 % of the
  machine's RAM, between 1.5 and 8 GB) and RAM still
  promised to granted leases (measured as private footprint or USS), GPU slots, and caps on cores, RAM
  and concurrent jobs (`max_cpu_cores`, `max_ram_gb`, `max_mac_jobs`, `mac_gpu_slots`). A queue ordered
  by session priority and age.
- Swap/RAM guard: trips on swap growth (or any swap in strict mode), critical memory pressure, or free RAM
  under the headroom; refuses new leases and asks the lowest-priority, newest job to save and stop, with
  SIGTERM and SIGKILL escalation only for processes the coordinator can prove it owns.
- Job control: pause (freezing coordinator-launched process groups in place), resume, stop with memory
  freed, "stop after next save", cancel, pause-all and resume-all. Relaunch of exited jobs from their
  `resume_cmd` through admission is opt-in (`LOADCAP_ALLOW_RELAUNCH=1` or `allow_relaunch` in
  `config.json`, never through the API); otherwise Resume asks the job's agent session to relaunch it.
- Live CPU cap (`loadcap cap <10-95|off>`) and, on macOS, a fan limit (`loadcap fan
  quiet|balanced|full|<rpm>`) that slow jobs with background priority and SIGSTOP/SIGCONT slices, and
  pause jobs for heat as a last resort.
- A watchdog that continues every process the coordinator stopped if the coordinator dies.
- External cap file (`~/.loadcap/run/external_cap.json`) and a dependency-free reader
  (`loadcap/external_cap.py`) so other tools can slow down cooperatively.
- Tier 3 handling of busy children of coding-agent CLIs while a cap is active: background priority on
  macOS (`throttle_agent_children`, on by default) and opt-in duty slicing (`throttle_agent_duty`).
- Peer throttler support (`LOADCAP_PEER_PIDS_CMD`): process groups another throttler controls are never
  sliced.
- Sleep and wake handling on macOS through a Swift helper (`sleepwatch`), and fan and thermal readings
  through another (`fanwatch`), compiled by `loadcap install` when `swiftc` is available.
- `loadcap awake` to keep the machine from idle-sleeping (`caffeinate` on macOS, `systemd-inhibit` on
  Linux).
- `loadcap install`, `uninstall [--purge]`, `init`, `start`, `shutdown`: a launchd user agent on macOS or
  a systemd user unit on Linux, no root needed.
- `loadcap status`, `pause`, `resume`, `stop`, `cancel`, `stop-after-save` (one line each, `--json` for
  the coordinator's answer).
- Opt-in agent rules: `loadcap agents install|uninstall|show` for Codex CLI, Claude Code (with a skill),
  Gemini CLI and Cursor, written between markers with timestamped backups.
- Training client (`loadcap/client.py`, standard library only): checkpoints by compute time with at most
  15 minutes of work at risk for steps of normal length, exact restore (RNG and data-loader position via
  `ResumableSampler`), pause/stop/cancel at every step, run ownership of checkpoint folders, and support
  for Google Colab and Kaggle through the optional relay. `python -m loadcap.selftest` checks resume bit
  for bit after a SIGKILL.
- React dashboard served by the coordinator, live over Server-Sent Events.
- HTTP API for sessions, heartbeats, jobs, leases, settings and dashboard records (`docs/API.md`).
- Optional self-hosted relay (`relay/`, off by default) for cloud jobs' control and progress, and for a
  read-only public snapshot published by hand.
- Local-only API protections: Host and Origin checks, refusal of cross-site browser requests, framing and
  content-type headers, request size and nesting limits.
- Regression suites that run against isolated coordinators, never the default instance. Before the
  extraction, the suites were run against the original single-file layout as a baseline; every step of the
  extraction and of the split of `core.py` into the `loadcap.core` package was checked against it (the
  same checks pass, and none that passed fails).

### Fixed

- The leader of a process group loadcap launched was reaped while other members of the group were still
  running, after which the guard could no longer SIGKILL a worker that ignores SIGTERM and the group id
  could be reused. (This bug was in the code loadcap was extracted from.)
- `loadcap run` interrupted or refused while its lease was queued no longer leaves a job stuck in
  `running`.
- A test run under a parent `loadcap run` inherited its job id variables, so the training client tried to
  attach to a job that does not exist on the test instance; the test runner clears them.
