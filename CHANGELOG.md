# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The agent hook looks into `run-p`, `run-s` and `npm-run-all` for the `package.json` scripts they run, also with patterns such as `build:*`. Thanks to @Alexander683 (#91).

## [0.5.0] - 2026-12-30

**After upgrading, restart the coordinator**: run `loadcap init` again if it starts at login, or else `loadcap shutdown` and then `loadcap start`. Until then the old version keeps running; `loadcap start` alone doesn't replace it.

- Running and waiting jobs survive the restart. A paused job runs on until the coordinator is back, so don't leave it stopped for long: after about a minute, waiting commands start without the queue.
- If you added loadcap's rules or hooks to your agents, run `loadcap doctor`. It names the line that updates them.
- The rule for Cursor is renewed separately: `loadcap agents install --cursor .` in each project that has it.
- The plugin is updated separately: `claude plugin marketplace update loadcap` and then `claude plugin update loadcap@loadcap` (alone, the second line says that you have the latest version), or `codex plugin marketplace upgrade loadcap` and then `codex plugin add loadcap@loadcap`. Its hook has changed, so Codex asks you once to review it again.

### Added

- The agent hook queues `ctest` with `-j` or `--parallel` (more than 2 workers) and `meson compile`. Thanks to @Alexander683 (#117).
- `loadcap leftovers` recognizes Rspack, Rsbuild, Docusaurus and Gunicorn dev servers. Thanks to @polatoglucem (#74).
- `--ram`, `--vram` and `--max-ram` accept a unit: `4GB`, `4G`, `512MB` or `512M`, in capital or small letters. A number alone still means GB. Thanks to @Leonidas328 (#115).
- `loadcap doctor` shows whether everything works and what is left to do: the coordinator, the start at login, the macOS helpers, the relay, and each agent. It tries the hooks of Codex and Claude Code, says when Codex skips the hook because you haven't trusted it yet, and lets two tiny jobs take turns. `--quick` leaves those two out ([details](docs/agent-integration.md#check-that-it-works)). Thanks to @flaviomartil (#22).
- `loadcap run --max-ram 8` ends a command and everything it started when they use more than 8 GB, with exit code 122 and a message that says what used the memory. It also works when the coordinator is down and in Codex’s sandbox. Off by default; set `job_max_ram_gb` in `config.json` to limit every run ([details](docs/agent-integration.md#a-hard-memory-limit)) (#55).
- `loadcap run --max-wait 90` gives up when the command hasn't started after 90 seconds, with exit code 75. Run the same command again from the same folder within 10 minutes and it gets its old place in the queue back. Set a default with `LOADCAP_MAX_WAIT` ([details](docs/agent-integration.md#giving-up-after-a-while---max-wait)) (#56).
- `loadcap run --strict` stops with exit code 69 when the coordinator can't be reached, instead of running the command without a lease (#56).
- On Linux with systemd, loadcap pauses jobs before the machine sleeps and resumes them on wake, as on macOS. logind waits 5 s for them unless you allow more ([details](docs/faq.md#what-happens-to-my-job-when-the-laptop-sleeps)). Thanks to @Nitjsefnie (#98).
- On Linux, loadcap reads fan speeds and the CPU temperature from `hwmon`, so `loadcap fan` works there too, on machines whose fans the kernel can read ([thermal states](docs/faq.md)). Thanks to @Nitjsefnie (#86).
- `loadcap status` now shows each waiting job's place in the queue and what it is waiting for, for example `build 2 [number 1 in the queue, waiting for CPU cores (16 of 18 in use)]`. Thanks to @gravion-ux (#62).
- `loadcap status --json` gives other tools the jobs, their places in the queue and what they wait for ([fields](docs/agent-integration.md#the-queue-for-other-tools-loadcap-status---json)). When the coordinator doesn't answer, it says so instead of showing an empty queue. The idea and the fields come from @joinwell52-AI (#88).
- `loadcap status` works in Codex's default sandbox: a short view of the running and waiting jobs with their place and reason. When the coordinator isn't running or the view is old, it says so instead of showing an empty queue. `"sandbox_queue": false` turns it off ([details](docs/agent-integration.md#codex-and-its-sandbox)) (#61).
- The MCP `list_jobs` tool now includes `queue_position` for waiting jobs when the coordinator provides it. Thanks to @YousufJumani (#67).
- The plugin for Claude Code and Codex helps when loadcap isn't installed yet: `/loadcap:setup` (`$loadcap:setup` in Codex) shows the line to run, starts loadcap after your yes, and proves that the queue works. When a heavy command runs without loadcap, one line tells you about it, at most once per session and three times in all.
- `loadcap leftovers` lists dev servers, headless browsers, test runs, type checkers and MCP servers that coding agents left running, and shows why it thinks so. `--stop` asks first, then ends the ones that are certainly left over; a "maybe" is ended only by its id. Works without the coordinator, on macOS and Linux ([how it decides](docs/architecture.md#leftovers)) (#54).
- A second Claude plugin with instructions only, no hook and no script, in `packaging/claude-directory`: Claude's plugin directory takes hooks only from verified organizations. The full plugin is still the one in this repository's own marketplace (#79).
- An extension for Gemini CLI: `gemini extensions install https://github.com/Ibrahem-al/loadcap` adds the rules, the hook that wraps heavy commands and the MCP server. macOS and Linux ([details](docs/agent-integration.md#gemini-clis-extension)).
- **Windows, experimental** (#5): `loadcap run` with the queue, caps and exit code, `.cmd` programs such as npm, status, stop, cancel, pause and resume, the CPU cap, and start at login without administrator rights. The hook for agents, `--max-ram`, `leftovers`, `loadcap awake`, the fan limit, relaunching and the training client are not there yet and say so ([what works and what does not](docs/faq.md#does-it-run-on-windows)).

### Changed

- When `loadcap run` or `would_fit` refuses a size that can never fit, the message now names the machine's core count or the largest memory request that is possible. Thanks to @Alexander683 (#114).
- `loadcap sizes` and `loadcap run` show durations of at least 24 hours in days and hours. Thanks to @Aditya27-02 (#85).
- `loadcap init` in a terminal asks whether to set up the agents it finds too (rules and hook), and names the files first. Enter means no. Scripts without a terminal, pipes, CI, coding agents and `--agents` see no question. At the end it tries the queue and your agents' hooks and says what is left to do.
- `loadcap start` names the dashboard and what to do next, `loadcap agents install` says how to undo it, and `loadcap uninstall` says that it stopped the coordinator and how to remove the package. Before anything is set up, `loadcap doctor` suggests `loadcap start` instead of the login service.
- The rules for agents say what "queued" and exit code 75 mean, so an agent waits instead of starting the command again.
- The rules tell agents to give the memory as a guess, `--approx-ram 6`, instead of a fixed `--ram 6`. A fixed size that doesn't fit beside your open programs waited until somebody closed them; a guess is cut to what fits, and later runs use what the command really needed. The option is now in `loadcap run --help`.
- After an upgrade, `loadcap start` says that the old version is still running and what to type. `loadcap doctor` names `loadcap init` only if loadcap starts at login; it used to suggest it to everybody.
- `loadcap doctor` says that nothing is queued after a restart of the computer until loadcap runs again, when the start at login isn't set up.
- The first run of a well-known command such as `cargo build`, `next build` or `pytest` no longer starts from 2 cores and 2 GB: without `--cpu` or `--ram`, `loadcap run` asks for its [usual size](docs/agent-integration.md#usual-sizes), cut to the machine and your caps. `-j N` or `-n N` in the command sets the cores. Thanks to @flaviomartil (#20).
- The agents' hook uses the same usual sizes. For some commands it now asks for more memory than before: 8 GB for `cargo build` and `xcodebuild`, 6 GB for `next build` and Gradle.
- `loadcap stop-after-save` on a plain `loadcap run` command now says that it reports no saves, and exits with status 1 (409 in the API). Before, it promised a stop that never came.

### Fixed

- **Security:** if you use the Cursor app and have loadcap's hook in Claude Code's settings (`loadcap agents install --hooks`), run `loadcap agents install --claude --hooks` once after upgrading; `loadcap doctor` reminds you. Cursor runs Claude Code's hooks too. Its app can hand over the event as text behind the hook's line, and the shell then ran part of that text, so a command could run before Cursor asked you about it. The new line ends before that text. The plugin's hook was not affected.
- **Security:** the agent hook leaves more commands alone because of your own permission rules. It passed over some of them, so a command that a rule denies could run behind `loadcap run`: with `timeout`, `nice`, `nohup`, `env` or a variable in front (`Bash(npx:*)` and `timeout 300 npx next build`), after a `cd` into another repository or to `~`, for a program given by its path (`Bash(gradlew:*)` and `./gradlew build`), and for rules with quotes or backslashes, a pattern such as `Bash(car*)` or a whole line such as `Bash(cd web && cargo build)`. For Codex also `prefix_rule([...])` without `pattern=`, patterns in a variable and rules made in a loop. The files in an administrator's `managed-settings.d` and `requirements.toml` count now.
- **Security:** the guide for agents no longer suggests the Claude Code rule `Bash(*loadcap run * -- cargo build *)`. The `*` before the `--` stands for any text, so the rule let an agent run any command that is put there without asking you. If you added such a rule, replace it with `Bash(loadcap run -- cargo build *)` ([details](docs/agent-integration.md#what-it-leaves-alone)).
- **Security:** the public page no longer shows the command line of a job without a `--label`, because a password can be in it. It shows what loadcap knows the command as, such as "cargo build", or "a job without a label". In labels and messages it hides passwords and keys in more places: in a database address (`postgres://name:password@host`), after options such as `--password` and `--db-token`, in `curl -u name:password`, in `AWS_SECRET_ACCESS_KEY=` and `DB_PASS=`, and tokens of GitLab, npm and PyPI. If you have published before, press Publish once after upgrading, since the page keeps the old text until then, and change a password that was on it.
- `loadcap awake` on Linux no longer says the machine is kept awake when `systemd-inhibit` is refused, as it is over SSH by default: it now says the machine is not kept awake, shows the refusal, and exits with status 1. Thanks to @zhuzihao0912-ui (#118).
- A build under `loadcap cap` or `loadcap fan`, or resumed after a pause, could hang for good on macOS and Linux with tools that give each command a process group of its own, such as Ninja and Turborepo. A command that was stopped at the moment it got its group was never continued.
- When memory runs short, the guard first asks the job to stop that uses far more memory than it asked for, and says so (`it asked for 4 GB, uses 65 GB`). Before, it took the newest job of the lowest priority, however small, one after another ([details](docs/architecture.md#whom-the-guard-asks-first)).
- The plugins for Claude Code and Codex and the Gemini CLI extension start their hook with the system's `python3`. Before, they took the first one in `PATH`, which can be in a project's own `.venv/bin`, where a command inside the agent's sandbox can write, while the hook runs outside of it. Hooks from `loadcap agents install --hooks` were not affected.
- `loadcap agents install` and `uninstall` now only replace or remove a complete marker block, so your own notes stay when a marker is missing. Thanks to @Alexander683 (#105).
- `loadcap run` says when `config.json` has a setting it doesn't know, such as `job_max_ram` instead of `job_max_ram_gb`. A misspelled memory limit used to be no limit at all. If the JSON is broken and has `job_max_ram_gb` in it, it says where and doesn't start the command. Thanks to @lechu776 (#112).
- `loadcap agents install --cursor` with a folder that doesn't exist now says so and changes nothing. It used to create the misspelled folder. `uninstall --cursor` says when there is nothing to remove. Thanks to @Leonidas328 (#113).
- A command that ends while the coordinator is away keeps its result: `loadcap run` leaves it in a small file, and the coordinator reads it when it is back. Before, the dashboard said the command had to be started again, even when it had succeeded. If nobody can know the result (in an agent's sandbox, or when `loadcap run` was killed), the job says "Result unknown" and asks you to check the output. Resume and Relaunch never run such a job again.
- `loadcap uninstall --purge` deletes nothing when `LOADCAP_HOME` names a folder that also has other files in it, and says so. Before, it deleted everything in that folder.
- A command that is over almost at once is now always shown as finished. Before, it could stay at "Needs relaunch" although it had succeeded, and Resume would have run it a second time.
- `nohup loadcap run ... &` goes on when its terminal is closed, also while it still waits in the queue. Before, the command was ended although `nohup` stood in front of it.
- macOS: a Ctrl-C or SIGTERM to `loadcap run` always reaches the command at once. Now and then it was passed on only when the command had already ended.
- Training client: a training started again from the beginning in the same folder keeps its new checkpoints, and `restore()` goes on from them. Before, they were deleted as long as the earlier training's had higher steps. Those stay too until the new training has come as far.
- Training client: a first validation value that is NaN no longer keeps `best.pt` from ever being replaced.
- The history says how a job really ended ([every case](docs/agent-integration.md#how-a-run-can-end)): "Refused" and "Failed to start" with the reason instead of "Cancelled", and no longer "User" for a running job you cancelled. In the API, a refused `loadcap run` ends as `refused`, also when that happens while it waits. Thanks to @flaviomartil (#21).
- A waiting command that you cancelled or stopped no longer starts when its `loadcap run` then loses touch with the queue for a minute, unless loadcap doesn't answer at all. A command that runs without the queue is shown as running until it has really ended, also when its `loadcap run` was killed. Before, it was shown as cancelled from the start.
- A command you cancel while it waits stays cancelled when the answer to its first request got lost, or when its `loadcap run` was asleep in between: it says so and exits with status 1. A `--max-wait` that ran out during sleep counts too. Before, such a command could still start.
- Stop on a job that is still waiting leaves it paused. Before, its `loadcap run` turned that into a cancelled job a moment later.
- `loadcap run` no longer leaves a second entry in the history when the answer to its first request got lost, and time spent telling a slow coordinator no longer counts as run time.
- `loadcap agents install`, `uninstall` and `loadcap init` write through a linked `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` to your dotfiles. They used to replace the link with a separate file. The file keeps its permissions, and a private one no longer becomes readable for others.
- `loadcap agents install` and `uninstall` leave a Claude skill named `loadcap` alone when it is your own, has your changes or is a link, and the files next to it too. A linked Cursor rule stays as it is as well.
- `loadcap agents install --gemini` and `loadcap doctor` follow `GEMINI_CLI_HOME`, as Gemini CLI does.
- The agent hook now waits up to 3 seconds for the coordinator instead of 1, so heavy commands still queue when the machine is overloaded and slow to answer (#53).
- The agent hook now looks through `cross-env` (also with `npx` and in `package.json` scripts), `caffeinate`, `env` options such as `-u` and `-i`, and `nice -10`. Thanks to @Alexander683 (#99).
- The agent hook leaves `nx run-many -t serve` alone, and package scripts that also start a server, such as `next build && next start`. They kept their place in the queue for as long as the server ran. The build in such a script isn't queued either. The same goes for a watcher (`--watch`), and for a server in a script that it calls or in its `pre` or `post` script.
- The agent hook no longer queues one end of a pipeline when the other end is already behind `loadcap run`, or when the pipeline goes on in the next line: the two could wait for each other. It also leaves commands with `PYTHONPATH=… NAME+=…` in front alone.
- One Codex permission rule with a variable in it, such as `pattern = ["git", BRANCH]`, no longer keeps the agent hook from queueing every command.
- A plain `loadcap run` command is paused at once before the machine sleeps. Before, it ran on, and closing the lid of a Mac had to wait up to 20 seconds for it.
- `loadcap doctor` and `loadcap init` recognize the plugin when it comes from another marketplace than loadcap's own. They used to offer a second hook.
- The package now contains the license of React, which the dashboard uses.
- The dashboard's header no longer covers itself in windows between 721 and 1399 px wide: the counts and the guard get a row of their own.
- `loadcap awake --` now reports a missing command instead of silently starting a timed keep-awake session. Thanks to @YousufJumani (#66).
- `loadcap awake 30` starts nothing and shows the right command, `loadcap awake -m 30`. Thanks to @Leonidas328 (#116).
- `loadcap awake -m` now rejects 0, negative, NaN and infinite minutes. `-m 0` kept a Mac awake until the process was ended by hand, and so did times under a second, which are now rounded up to one second. Thanks to @imanhaikal (#97).
- `loadcap run` now rejects negative, NaN and infinite values for `--cpu`, `--ram`, `--vram` and `--est` before starting a coordinator or command. Thanks to @jql039103-glitch (#75).
- `loadcap uninstall --purge` now reports incomplete data folder removal and exits with status 1 if files remain. Thanks to @YousufJumani (#76).
- A build or a test run that takes longer than 15 minutes is no longer flagged with "has not saved a checkpoint". Only jobs that can save one are.
- `loadcap status` keeps each job on one line even when its label or reason contains line breaks or tabs. Thanks to @diosmentiras (#87).
- `tests/run_all.py` reports unknown suite names and exits with code 2 instead of silently skipping them. Thanks to @k48561276-a11y (#78).
- The public page also hides file paths when your account or computer is named like the folder they start with, such as `root` or `data`. Before, only the name was replaced and the rest of the path stayed visible. File paths right after Chinese or other non-Latin text are hidden too.
- `private=True` in a training script also counts under `loadcap run`: the job is then left out of the public page. Before, its name and metrics were on it.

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
