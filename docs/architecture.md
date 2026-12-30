# Architecture

This document describes how loadcap is put together and how its parts behave. Every statement here is
meant to be checkable in the code; file and function names are given so you can.

## Components

```
                    you, your agents, Makefiles, npm scripts
                                     |
                 loadcap run / status / cap / fan / pause ...       training loops
                         (loadcap/cli.py)                         (loadcap/client.py)
                                     |                                   |
                                     v      HTTP on 127.0.0.1:7777       v
   +--------------------------------------------------------------------------------------+
   | coordinator process  (loadcap/server.py -> loadcap/app.py, FastAPI + uvicorn)         |
   |                                                                                      |
   |   HTTP API + SSE (/stream)      background loops (fast 1-2 s, slow 5 s, relay 0.5 s)  |
   |                \                     /                                               |
   |                 Core  (loadcap/core/: scheduler, guard, throttle, fans, jobs, ...)     |
   |                   |                                                                  |
   |            SQLite WAL  ~/.loadcap/state.db                                           |
   +------|-----------------|-----------------|-------------------------|-----------------+
          |                 |                 |                         |
   process groups     sleepwatch,        run/external_cap.json     optional relay
   it launched        fanwatch (macOS)   (Tier 2, for other tools)  (relay/, off by default)
   (signals)          Swift helpers                                 for cloud jobs and a
                                                                    public snapshot
```

### CLI (`loadcap/cli.py`)

The `loadcap` command. `loadcap run` registers a session, a job and a lease, waits while the lease is
queued, starts the command with `start_new_session=True` (so the command is the leader of its own
process group), reports that pid to the coordinator with `self_pid` and `self_pgid`, forwards SIGTERM,
SIGINT and SIGHUP to the group (not SIGHUP if it is ignored, as with `nohup`), and releases the lease and ends its session when the command exits. It
returns the command's exit code, or 122 when it ended the command [for its memory](#the-memory-limit-of-one-job). If the
coordinator cannot be started, it runs the command directly (not with `--strict`: `loadcap/run_max_wait.py`, which also has
`--max-wait`). Inside a command of
another `loadcap run` it registers nothing and runs the command in the lease of that one (`loadcap/run_nested.py`).
On macOS it also starts `caffeinate -i -w <pid>` so the machine does not idle-sleep while the command
runs.

### Sandbox queue (`loadcap/sandbox_queue.py`)

Used by `loadcap run` only, and only inside an agent's sandbox that blocks `127.0.0.1`. `Client.api` takes the place
of the HTTP calls, so `cmd_run` is the same code in both cases. The coordinator owns an empty file,
`run/sandbox-<port>/box`, which the sandbox can open for reading. The client sends a message by taking one-byte read
locks on it, far beyond its end: the offsets are the bytes of the message. The coordinator lists them with `F_GETLK`,
which also gives the pid of the process that holds each lock, from the kernel. It answers with a small file in the same
folder. A client is there as long as its process is (pid and start time). With no client the coordinator asks the
kernel one question every 0.5 s, which costs about a microsecond; an idle coordinator with and without it uses the same
CPU time within the precision of the measurement (0.15 % of a core).

`loadcap status` in there reads `status.json` in the same folder (`loadcap/sandbox_status.py`). The coordinator writes
it when something in it has changed, at most once a second, and otherwise every 20 s, and removes it when it stops.
The reader first checks the coordinator's lock on `box`, and shows nothing that is older than 60 s. Only when the
request to `127.0.0.1` has failed inside a sandbox is the file read at all.

Other commands: `status`, `cap`, `fan`, `pause`, `resume`, `stop`, `stop-after-save`, `leftovers`, `awake`, `doctor`, `init`,
`install`, `uninstall`, `agents`, `start`, `shutdown`, `serve`. Run `loadcap <command> --help`.

### Leftovers

`loadcap leftovers` (`loadcap/leftovers.py`; the programs it knows are in `loadcap/leftover_kinds.py`) runs in the CLI alone. It
asks a running coordinator only which processes are its jobs.

**Listed** is a process of this user whose parent has ended, so that launchd, process 1 or the user's systemd has it, and that is a
known dev server, build watcher, headless browser, test run, type checker or MCP server, directly or below programs that only
start others (`sh -c`, `npm run`, `npx`, `make`). An unknown program is not listed, whoever started it.

**Never listed**: what launchd, systemd or `brew services` runs; what is in a terminal that is still open, or in tmux, screen or
zellij; anything with an agent, a multiplexer or loadcap in its process tree; loadcap jobs (`LOADCAP_JOB_ID`); and
children of a live agent session, also when their direct parent has ended: `CLAUDE_PID` in their environment still runs, or
another process has the same session open.

**Certain** (what `--stop` without an id takes) needs proof that the agent ended, and no sign against it:

| Proof | |
|---|---|
| `CLAUDE_PID` in its environment | that process is gone, or the pid now belongs to a younger one |
| another agent's variable (`CODEX_THREAD_ID`, `GEMINI_CLI`, ...) | no such agent that is older than the process still runs (for Cursor: neither the app nor its command) |
| an MCP server | the pipe it reads from is closed at the other end (`lsof` on macOS, `/proc` and `ss` on Linux) |

| Sign that makes it a "maybe" | |
|---|---|
| it ignores SIGHUP | started with `nohup` |
| its output goes to a file or `/dev/null` | someone sent it to the background on purpose (Node undoes `nohup`, so this shows it). Not for browsers and MCP servers |
| someone is connected to its port | an open browser tab, for example |
| an agent is open in the same folder, above or below it | it may have taken over |
| a script file runs it, or the browser has a window | |
| it holds a program loadcap doesn't know, beside a known one or as what `npm start` runs (without a port) | it would be ended too, so it is named |
| it is younger than 10 minutes | |
| any of this can't be read | |

Limits: a process whose agent app still runs but has closed the session (Codex keeps MCP servers of closed threads as its own
children) is not listed, because from outside it looks like one in use. `disown` leaves no trace, so a dev server the user
disowned in a terminal that was itself opened by an agent can look certain. What a loadcap job left behind is not listed.

**Stopping.** An id is the pid and a hash of the process's birth. After the question everything is looked up and judged again;
what is not the same any more is left alone. SIGTERM goes to a process group only if every member belongs to the leftover,
otherwise to its processes one by one, each compared by pid and birth right before. After 8 seconds SIGKILL follows the same
way. The report says what ended, what had to be forced and what still runs. Credentials in command lines are replaced with the rules
of `core/scrub.py`; paths are shown, since nothing leaves the machine.

### Doctor (`loadcap/doctor.py`, `loadcap/check.py`)

`loadcap doctor` first looks at what is installed (`doctor.py`): it reads files and asks the coordinator, launchd or systemd.
`check.py` then starts each agent's hook command and reads the agents' settings files, and starts two real `loadcap run`
processes. `loadcap init` ends with that second half. Neither writes to a settings file. See [Check that it works](agent-integration.md#check-that-it-works).

### Service (`loadcap/service.py`, `loadcap/install.py`)

`loadcap install` creates the loadcap home folder (`logs/`, `run/`, `bin/`), compiles the macOS helpers
with `swiftc` if it is available, and installs a background service without root:

- macOS: a launchd user agent, `~/Library/LaunchAgents/dev.loadcap.coordinator.plist`, with
  `KeepAlive`, `RunAtLoad` and `AbandonProcessGroup` (jobs the coordinator launched survive a
  coordinator restart).
- Linux: a systemd user unit, `~/.config/systemd/user/loadcap.service` (or under `$XDG_CONFIG_HOME`),
  with `Restart=always` and `KillMode=process` for the same reason.

- Windows: no service, but an entry in the user's `Run` registry key (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`)
  that runs `bin/login.pyw` at login, which starts the coordinator as a detached process.

The service is only installed for the default instance (port 7777, home `~/.loadcap`), and on Linux only when there
is a systemd user session. Running `loadcap install` (or `init`) again restarts the coordinator, also when nothing in
the service file changed: that is how an upgrade takes effect. Without a service, `loadcap start` (and `loadcap run`) start the coordinator as a detached process and record its
pid in `run/coordinator.pid`. `loadcap shutdown` only signals a process it can identify as a loadcap
coordinator owned by the same user.

### Coordinator (`loadcap/server.py`, `loadcap/app.py`)

One uvicorn process bound to `127.0.0.1` only, on `LOADCAP_PORT` (default 7777). `app.py` holds the
HTTP routes (see [API.md](API.md)), the Server-Sent Events stream for the dashboard, the security
middleware and the background loops:

| Loop | Interval | What it does |
|---|---|---|
| `loop_fast` | 1 s while a CPU cap or the fan limit is active, else 2 s | samples the machine (`sysmon.sample`), runs the guard, the fan limit and CPU cap, the scheduler; every 3rd round checks job processes, every 5th reaps leases, every 30th runs anomaly checks; detects wake by a wall-clock vs monotonic-clock gap |
| `loop_broadcast` | 0.25 s | sends a fresh `state` event to connected dashboards when something changed |
| `loop_slow` | 5 s | hourly housekeeping, relay control pushes and drains (only if a relay is configured), Kaggle re-pushes |
| `loop_relay` | 0.5 s | pushes changed cloud-job control documents to the relay (only if configured) |
| `loop_sleepwatch` | - | runs the sleep watcher, the `sleepwatch` helper (macOS) or `loadcap/sleepwatch.py` (Linux, with systemd-logind) |
| `loop_fanwatch` | - | runs the fan monitor, the `fanwatch` helper (macOS) or `loadcap/hwmon.py` (Linux, if there is a sensor), and feeds its readings to the core |

The fan limit's SIGSTOP/SIGCONT slices run in a separate thread (`_throttle_run`), so a busy event loop
can never leave a job stopped mid-slice.

### Core (`loadcap/core/`)

`Core` is assembled from one mixin per concern (see `loadcap/core/__init__.py`):

| Module | Concern |
|---|---|
| `config.py` | paths, port, instance isolation, default settings, timing constants |
| `scrub.py` | scrubbing of anything that may leave the machine |
| `procs.py` | process identity (pid plus creation time), process groups, priority, memory footprint, peer throttler, agent-child discovery, external cap file |
| `validate.py` | input validation for API records |
| `base.py` | `CoreBase`: database handle, in-memory state, settings, events, outbox |
| `sessions.py` | sessions, heartbeats, inbox |
| `records.py` | tabs, ideas, plans, metrics and other records shown on the dashboard |
| `jobs.py` | jobs, liveness, signal authority, pause / stop / resume, cancel |
| `relaunch.py` | relaunching jobs, Kaggle re-pushes, startup adoption |
| `progress.py` | state and progress reports, resume checks, relay drains, silent jobs |
| `sleep.py` | sleep and wake |
| `scheduler.py` | leases, admission, queue, reaping, housekeeping |
| `learned.py` | sizes learned from a command's earlier runs, and fitting a guessed lease to the machine |
| `waiting.py` | what a queued lease waits for (`GET /leases`) |
| `places.py` | places in the queue kept for `loadcap run --max-wait` |
| `alone.py` | starting a job that fits only without the RAM headroom, when nothing of loadcap's runs |
| `over_use.py` | whom the guard asks to stop first |
| `guard.py` | swap/RAM guard and stop escalation (the SIGTERM/SIGKILL gate) |
| `fans.py` | fan limit and live CPU cap |
| `throttle.py` | freezing, background priority, SIGSTOP/SIGCONT slices (the SIGSTOP/SIGCONT gate), watchdog |
| `anomalies.py` | anomaly flags on metrics |
| `snapshot.py` | dashboard state and the public snapshot |
| `relay.py` | the optional relay |

### System sampling (`loadcap/sysmon.py`)

CPU and RAM come from psutil everywhere. Swap: `sysctlbyname("vm.swapusage")` on macOS, psutil on Linux.
Memory pressure: `kern.memorystatus_vm_pressure_level` on macOS, PSI (`/proc/pressure/memory`) on Linux
when the kernel provides it. GPU utilisation: Apple GPUs via `ioreg` on macOS; `None` on other systems.
On macOS the sample also says how memory is divided up (`host_statistics64`: free, file cache, programs), for admission.

### Dashboard (`web/`)

A React app built with Vite into `loadcap/dashboard/` (it ships inside the wheel) and served by the
coordinator at `/`. It loads `GET /state` and then follows `GET /stream` (SSE): a full `state` event on
connect and after changes, and a `sys` event with machine, guard, fan and CPU-cap numbers every loop.
A second build (`npm run build:public`) produces the read-only page for the optional relay; a check
script (`npm run check:public`) fails if any control endpoint or local-only setting leaks into it.

### macOS helpers (`loadcap/helpers/*.swift`)

Compiled by `loadcap install` into `~/.loadcap/bin`. Both exit when the coordinator exits. Without them
(no `swiftc`) the coordinator runs without sleep notifications and fan readings.

- `sleepwatch` registers for system power notifications. On "will sleep" it calls `POST /system/sleep`
  (which pauses Mac jobs and waits up to about 20 s for them to checkpoint), then allows sleep. On wake
  it calls `POST /system/wake`.
- `fanwatch` reads fan speeds from the SMC (read-only, no root) and the thermal state, and prints one
  JSON line per interval (the coordinator starts it with `--interval 2`).

On Linux nothing is compiled. `loadcap/sleepwatch.py` does what `sleepwatch` does, through systemd-logind: `gdbus monitor` tells it
of `PrepareForSleep`, and `systemd-inhibit` holds a `delay` lock until `POST /system/sleep` has answered. `loadcap/hwmon.py` prints the lines of `fanwatch` from `/sys/class/hwmon`, read only and
without root; [the FAQ](faq.md) has its table of thermal states. It skips a device that sleeps, such as a graphics card:
its fan stands still, and a read could wake it.

### Training client (`loadcap/client.py`)

A standard-library module (it uses `requests` if installed) that training loops call once per step. It
checkpoints by compute time, restores exact state, and honours pause, stop and cancel. It works on the
local machine and, through the optional relay, in Google Colab and Kaggle. See
[training-client.md](training-client.md).

### Agent rules (`loadcap/agents.py`, `loadcap/agents/`)

`loadcap agents install` adds a short rules block (and, for Claude Code, a skill folder) to agent
instruction files, so coding agents wrap heavy commands in `loadcap run` on their own. Opt-in. See
[agent-integration.md](agent-integration.md).

### Relay (`relay/`)

Optional, self-hosted, off by default: serverless functions plus a Redis store. Cloud jobs read their
control state from it and buffer their progress there; the coordinator pushes control documents and
drains progress. It can also hold a read-only public snapshot that you publish by hand. See
[relay.md](relay.md).

## Sessions, jobs and leases

- A **session** is one agent or tool that uses the coordinator (`POST /sessions`). It has a priority
  (1 = someone is waiting, 2 = normal, 3 = background) and must send heartbeats; after 120 s without one
  it is marked `stale`. Commands, notes and changes for it wait in an outbox and are delivered with its
  next heartbeat.
- A **job** is one unit of work (`POST /jobs`) on a backend: `mac` (any local job, also on Linux),
  `colab` or `kaggle`.
- A **lease** is a reservation of CPU cores, RAM, a GPU slot and an estimated duration
  (`POST /leases`). It is `granted`, `queued` or `refused`, and later `released`.

`loadcap run` creates all three for you.

## The job state machine

Each job has one state (`JOB_STATES` in `core/config.py`) and a `desired` state (`running` or `paused`)
that clients read from their control document.

| State | Meaning |
|---|---|
| `running` | working |
| `pausing` | asked to pause; waiting for the job to confirm (the training client saves first) |
| `paused` | not running; `reason` says why; `exited` says whether its process is gone |
| `resuming` | asked to resume; waiting for the job to confirm, or (Mac relaunch) waiting for admission with reason `waiting for resources` |
| `needs_relaunch` | its process or runtime is gone and Resume must start it again |
| `finished` | done for good; `end_reason` is `done`, `failed`, `cancelled`, `stopped`, `refused`, `not_started` or `unknown` |

Main transitions (`core/jobs.py`, `core/progress.py`, `core/guard.py`):

| From | Event | To |
|---|---|---|
| `running` | Pause, and the job has a process that can confirm | `pausing`, then `paused` when it reports |
| `running` | Pause of a process group the coordinator launched (reason `user` or `heat`) | `paused` at once: the group is frozen with SIGSTOP (no work lost; RAM stays held) |
| `running` | Pause of a job with no process on record that never reported | `paused` at once; its session is told through the outbox |
| `running` | Stop while its lease is still queued (its command has not started) | `paused` (reason `user`, `exited`): it gives up its place in the queue |
| `pausing` | no confirmation after 90 s, and the coordinator may signal the process | `paused`, frozen in place |
| `running` | Stop (`POST /jobs/{id}/stop`) | `pausing` with `exit_after_save`; if the coordinator may signal the job: SIGTERM at once, SIGKILL 30 s later if needed, then `paused` (reason `user`, `exited`, RAM and leases freed). Otherwise its session gets a `stop_job` command |
| `running` | the process dies without saying so | `needs_relaunch` |
| `running` | the command of a plain `loadcap run` ends and its `loadcap run` cannot say how | `finished` (`unknown`): it may have done its work, so nothing starts it again |
| `paused` | Resume of a frozen job | `running` (SIGCONT) |
| `paused` | Resume of a job whose process is still there | `resuming`, then `running` when it reports |
| `paused` or `needs_relaunch` | Resume of an exited Mac job with a `resume_cmd` | `resuming` until admitted, then the coordinator launches `resume_cmd` as a new process group |
| `paused` or `needs_relaunch` | Resume of a Colab job, or a job without `resume_cmd` | `needs_relaunch`, and a `relaunch` command to its session |
| any but `finished` | the job reports `finished`, or Cancel completes | `finished` |

**Ends while the coordinator is away.** `loadcap run` reports the end of its command. If nobody answers, it writes the
result to `run/endings-<port>/<job_id>.json` (`run_endings.py`). The coordinator reads and removes these files at its start
and before each look at the jobs. In a sandbox that cannot write to the loadcap home there is no such file, and the job
ends as `unknown`.

Pause reasons (`PAUSE_REASONS`):

| Reason | Set by | Resumed by |
|---|---|---|
| `user` | you (dashboard, CLI, API) | only you |
| `sleep` | the machine going to sleep | the coordinator, on wake |
| `guard` | the swap/RAM guard | you; a Resume pressed during a guard trip is kept and carried out when memory is free |
| `quota` | a cloud job that ran out of quota | you |
| `heat` | the fan limit, after slowing was not enough | the coordinator, when the fans are quiet again |

A user pause always wins: a user pause on a job paused for sleep or the guard changes its reason to
`user`, so nothing resumes it automatically.

## Leases and admission

`request_lease` and `_admit_` in `core/scheduler.py`, `_never_fits` in `core/relaunch.py`.

A Mac lease is **refused** at once when the Mac backend is switched off, when `ram_gb` plus the RAM
headroom is more than the machine's total RAM, when it asks for more cores than the machine has, or
when it can never fit one of your caps (`max_cpu_cores`, `max_ram_gb`, `mac_gpu_slots` 0). A lease
that is already queued is refused when a cap is lowered, or the headroom raised, so that it can never fit.

Otherwise it is **queued** and granted when all of these hold:

- the guard is not tripped;
- the fans are not over your limit;
- fewer than `max_mac_jobs` Mac leases are granted (0 = no limit);
- granted cores plus this lease stay within `max_cpu_cores` (0 = no limit) and within the machine's core count;
- leased RAM plus this lease stays within `max_ram_gb` (0 = no limit);
- `free RAM - RAM still promised to granted leases - ram_gb >= ram_headroom_gb` (15 % of the machine's RAM, 1.5 to 8 GB, by
  default), or it [starts alone](#a-job-that-fits-only-without-the-headroom);
- for a GPU lease, fewer than `mac_gpu_slots` granted Mac leases use the GPU.

**Free RAM** (`_ram_free`). On Linux it is `MemAvailable`. macOS has no such number. What is called "available" there is
free plus inactive memory, and macOS keeps about half of all memory inactive, also memory that a running job uses. On a
7 GB Mac, two jobs that held 3 GB lowered it by only 1.8 GB, and a third job was let in. So while jobs of ours run, free
RAM is worked out from what the memory is used for:

```
free pages + file cache + half of (memory of programs - footprint of our jobs)
```

The file cache can always be given back, however big it is. What our jobs hold cannot. Of what other programs hold,
about half is idle and gets compressed when memory is needed, which is also what "available" assumes. The result is never
above "available" and never below "available" minus the footprint of our jobs. With no job of ours running it is
"available" itself, so an idle Mac is judged as before. Measured on GitHub's `macos-26` runners (3 cores, 7 GB; GB):

| Our jobs hold | "available" | free RAM as used here | "available" before the jobs, minus what they hold |
|---|---|---|---|
| 1.5 | 3.0 | 3.0 | 3.2 |
| 3.1 | 3.0 | 1.8 | 1.7 |
| 4.6 | 2.6 | 0.8 | 0.2 |
| 1.5, with 3 GB of file cache | 2.8 | 2.8 | 2.7 |
| 3.1, with 3 GB of file cache | 2.8 | 1.9 | 1.2 |
| 3.0 (one job) | 2.8 | 1.7 | 1.8 |
| 3.7 (one job) | 2.6 | 1.2 | 1.1 |

The guard and the dashboard still use "available": with the lower number the guard would stop jobs it leaves alone now.

**RAM still promised:** free memory does not show RAM that a granted job has not allocated yet. So a
granted lease keeps counting `ram_gb` minus what its processes already use, never below 0. What is
measured is each process's private memory footprint (`proc_pid_rusage` on macOS, what Activity Monitor
shows) or, where that cannot be read, its unique set size (USS); RSS is not used because shared pages
would be counted once per worker. A lease whose job has nothing to measure (no pid, or no `job_id`)
counts its full `ram_gb` until it is released.

**Guessed sizes** (`guessed` in the request; `fit_guess` in `core/learned.py`). `loadcap run` marks sizes it chose
itself from earlier runs. They are cut to the machine and the caps instead of being refused. While such a lease waits,
its `ram_gb` counts as no more than the memory there would be if all loadcap jobs ended (at least 2 GB), worked out
again in every round and stored when the lease is granted. After 30 minutes at the front of the queue it asks for
what is free then. Declared sizes are never changed.

### A job that fits only without the headroom

`core/alone.py`. The headroom is there for what the machine and other jobs may need. But when no job of loadcap's is
running, nothing will end and make room, and a job that needs nearly all free memory would wait forever. So the first
Mac lease in the queue is granted below the headroom when all of this has been so for 30 s without a break:

- everything else in the list above holds: the caps, the cores, the fans, the guard;
- no Mac lease is granted and no job of loadcap's has a process here (those that wait in the queue do not count);
- free RAM covers `ram_gb`, and a reserve stays free next to it: a fifth of the headroom, and all of what you set it above
  the default (a raised headroom is a wish, not a precaution);
- memory pressure is normal, and the guard has not stopped a job within the last 10 minutes.

The 30 s count again for every such job, and are measured with nothing of loadcap's running. So jobs do not start this
way one after another while other programs use up the memory. `leases.alone` keeps how much is expected to stay free. While
the job runs:

- nothing else is let in until there is room for it next to the headroom (the ordinary rule);
- the guard's limit for free RAM is half of `alone` instead of the headroom, so that the job is not stopped for being
  there. Swap growth and critical pressure trip the guard as always;
- `loadcap run` says so in one line.

When free RAM does not cover the job either, the queue's reason says that waiting is unlikely to help, and what to change.
A guessed size that was cut to fit next to the headroom is granted at once, with `alone` set when free RAM covers the size
before the cut: the command will probably use that much again. A size that can never fit (more than the machine's RAM
minus the headroom) is still refused.

### Sizes nobody declared, the queue, and release

**Learned sizes.** The fast loop reads the footprint of each `loadcap run` job at most every 5 s, and less often when
reading is slow (at most 0.5 % of the time per job). Samples stay in memory; the table `command_sizes` is written once,
when the job finishes. A coordinator restart during a run loses that run's measurement.

The queue is ordered by session priority, then age, per backend, with no overtaking: a queued lease that
does not fit holds up the leases behind it on the same backend.

#### Places that are kept

`core/places.py`. A `loadcap run --max-wait` that gives up calls `POST /leases/{id}/leave`. If the lease was granted just
then, the command runs. Otherwise its lease and its job end, and a note stays behind for 10 minutes (`PLACE_KEEP_S`):
which command it was, and since when it had waited. When the same command asks for a lease again, the note is used up and
the new lease gets the old `created_at`, which is what the queue is sorted by. A note is not a lease: it holds up nobody.
Notes are in the database (`kv`), at most 100, so they survive a restart.

Two agents may run the same command in the same folder. `loadcap run` sends a hash of the command, the folder and the
agent's session id. Where the environment has no such id, and for every client of the sandbox queue, the hash is not
enough: the nearest ancestor of the process that gave up that still lives must also be an ancestor of the one that comes
back.

Colab and Kaggle leases without a GPU are granted. GPU leases respect a reported `gpu_count` (0 = no GPU,
not reported = no limit) and, on Kaggle, the reported weekly quota minus what granted GPU leases still
expect to use.

**Release.** A lease is released by `DELETE /leases/{id}`, when its job finishes, exits, is stopped or
cancelled, or by the reaper: a session that sent no heartbeat for 120 s loses its leases, except a
granted lease whose job is still alive (it reported within 120 s, or its process verifiably exists). The
reaper does nothing for `wake_grace_s` (default 180 s) after a wake. A `loadcap run` that was killed before it had
started its command loses its lease within about 15 s, also in a session that lives on: `POST /jobs` says which process
waits (`loadcap/process_id.py`), and `_reap_waiters` in `core/jobs.py` looks whether it has verifiably ended. One that
is stopped (Ctrl-Z) or slept through the night has not, and a clock change makes no difference.

## The swap/RAM guard

`guard_tick` in `core/guard.py`, called on every fast-loop sample.

**Trip conditions** (any of):

- available RAM below `ram_headroom_gb` (below half of `alone` while a job [runs alone](#a-job-that-fits-only-without-the-headroom));
- `guard_mode: growth` (default): swap grew more than `swap_growth_mb` (default 64 MB) above a
  baseline (the lowest swap use seen; it is kept in the database);
- `guard_mode: strict`: any swap in use;
- memory pressure `critical`.

On Windows, swap use doesn't trip it (`SWAP_GROWS_WHEN_SHORT` in `windows.py`): Windows always has something in its page
file, and moves more there with plenty of RAM free. Free RAM and critical pressure decide.

It trips after 2 bad samples in a row. A trip that involved free RAM ends only after 3 samples in a row
with free RAM at least headroom + 1 GB; a swap or pressure trip ends with its cause.

When free RAM is the only trouble and no job of loadcap's has been there for 60 s, other programs hold the memory and
there is nothing to stop. The guard then only watches (`watch`) instead of keeping the queue closed for as long as they
run; admission looks at the free RAM itself. Not within 10 minutes after the guard last stopped a job.

**While tripped:** no Mac lease is granted. On each bad sample, if no job is currently being waited on,
the guard picks one job among Mac jobs with a live process, and Mac jobs that may be running without a
verified process, that has not been asked yet in this trip ([whom it asks first](#whom-the-guard-asks-first)).
It asks that job to save and stop (`request_pause(reason="guard", exit_after_save=True)`) and waits for it
before choosing another.

**Escalation**, one stop request per job, bound to a generation number and to the exact process
(pid and creation time) the coordinator may signal at that moment:

1. 45 s (`GUARD_GRACE_S`) for the job to save and exit (the training client saves at its next step);
2. then SIGTERM, but only through the signal gate described below;
3. 60 s (`GUARD_TERM_GRACE_S`) later, SIGKILL through the same gate;
4. a process still there 10 s after SIGKILL is given up on.

A job the coordinator has no authority to signal is never signalled: its session gets a `stop_job`
command through the outbox instead (at once if the job has no process on record). If that session has
gone quiet for 10 minutes, the job is flagged `unconfirmed` and the guard stops waiting for it.

In growth mode, the swap baseline is moved up to the current value only once the job it acted on is
really gone, or when there is no Mac job left that could be stopped (otherwise the guard would stay
tripped until reboot, because swap rarely shrinks).

### Whom the guard asks first

`guard_choice` in `core/over_use.py`:

1. Jobs that use far more memory than they asked for: half as much again, and at least a sixteenth of the machine's memory
   more (4 GB of 64 GB, never under 1 GB). The biggest excess first, whatever the priority. The guard's event names the reason:
   `it asked for 4 GB, uses 65 GB`.
2. Then the lowest priority, newest first.

What a job uses is measured at that moment. On macOS that is the footprint, which has GPU memory in it (`ps` doesn't show that)
but counts memory that processes share once in each of them. So there a job is in 1 only when one of its processes alone uses
that much. What it asked for is its lease, also when loadcap guessed or learned the size; without one, the leases of its session
that name no job, then what it said when it was registered, else nothing. A job that can't be measured is never in 1, and memory
that a daemon uses for a job (`docker build`) isn't seen.

## The memory limit of one job

`loadcap run --max-ram` ([what it does for the user](agent-integration.md#a-hard-memory-limit)). The coordinator has no part in it: it samples every
few seconds, and may be down, slow or restarting just when memory runs out. It is only told the result (`memory_limit_gb`).

**The watcher** (`loadcap/job_memory.py`, started by `Watch` in `loadcap/run_memory.py`) is a small process in a session of its own, so
Ctrl-Z, Ctrl-C or a kill of `loadcap run` do not reach it. It must say that it can measure before the command starts. If somebody kills
it, `loadcap run` starts another one. About 11 MB, 0.1 s at the start, and 2 to 7 % of one core beside a job with nine processes.

- *When it looks.* After the time a job that grows by 40 GB/s would need to the limit, between 5 and 250 ms, and at least 8 times as
  long as the last look took.
- *Who is in the job.* A process whose parent is in it, or that is in a process group or session a process of the job began. Once
  in, always in, whoever its parent is later. A group or session whose last process has ended is forgotten: its number may
  come back as somebody else's. It works without the process table of `sysctl`, which Codex's sandbox on macOS does not allow.
- *What they use.* On macOS the footprint the rest of loadcap uses. It counts a page that several processes share once in each of them, so
  when the sum is over the limit and no process is by itself, the shared objects are looked up (`PROC_PIDREGIONPATHINFO`) and
  counted once. On Linux `RssAnon + RssShmem + VmSwap`, and when that is over the limit, the proportional share (`smaps_rollup`). The unique set
  size loadcap shows on Linux would miss what a job's own processes share, and swap.
- *When a count is trusted.* Processes come and go while they are counted, and a worker that ends at the wrong moment has its full
  footprint but no shared objects any more. So what has ended, has become another program or has another start time at the end
  of a count is left out, and a job is ended only when a second count, made at once, finds it over the limit too. (One process
  that is over the limit by itself needs no such count: its own number is read twice.)
- *How it ends the job.* SIGSTOP to every process until no new one turns up, then SIGKILL, each only to the same process (pid and start
  time) that was seen in the job. A coordinator that was started from inside the job is left out.

**The kernel** (`Scope` in `loadcap/run_memory.py`) does it on Linux when there is cgroup v2 and a systemd user session. The command's
process waits at a gate, before it becomes the command, until systemd has put it into a transient scope (`StartTransientUnit` with
`Delegate`, over `busctl`) and `memory.max`, `memory.swap.max` = 0 and `memory.oom.group` = 1 are set and read back on a cgroup in it. The gate is
the same process, so pid, terminal, environment and error messages stay as they are. A second cgroup in the scope holds a process that
does nothing, so that `memory.events` can still be read when the job is gone. If anything of this does not work, the watcher is used.
Inside another job with such a scope it always is: a new scope would leave the outer limit. A cgroup that was delegated without
systemd is not used. Like everything in a systemd user session, the scope ends when you log out, unless lingering is on (`loginctl enable-linger`).

## Signal authority and the two signal gates

The coordinator sends signals from exactly two functions. (`loadcap leftovers --stop` is not part of it: see [Leftovers](#leftovers).)

**Authority** (`_authority` in `core/jobs.py`) exists in two cases only:

- `("group", pgid, start time)`: a process group this coordinator created for the job (a relaunch via
  `launch_mac_job`, or a `loadcap run` child that reported itself with `self_pid` and `self_pgid` and is
  verifiably the leader of its own group), and has tracked since. From inside a sandbox only a child of the
  reporting process counts, by the kernel's word (see [SECURITY_REVIEW.md](SECURITY_REVIEW.md#the-sandbox-queue)).
  Once the group was frozen or had its SIGTERM this also holds without the leader, for as long as a process that was in the
  group at that moment (same pid and creation time) is still in it: the SIGKILL then reaches a worker that ignored
  the SIGTERM;
- `("pid", pid, start time)`: a pid the training client reported as its own (`self_pid: true`), still
  matching the pid and creation time on record.

Any other pid (registered by hand, reported by a session) is cooperative only.

After a coordinator restart, `_adopt_running_jobs` re-adopts such groups and client pids from the
database, but only when the pid still exists with exactly the recorded creation time, so a reused pid is
never adopted. Stop requests go on after a restart too (`_stops_restore`): a Stop you pressed is carried
out from its SIGTERM, one the guard had made is withdrawn if memory is fine, and is asked for again if not.

**`_signal_job` (core/guard.py): SIGTERM and SIGKILL.** It re-reads the job and sends nothing unless the
job is still asked to save and stop by this very request (same generation), the coordinator still has
authority, and that authority is the same process the request was made for (same pid, same creation
time). A group is signalled as a group; a client pid is signalled alone, never its group. It never
signals pid 1 or lower, the coordinator itself, its parent or its own process group, and it refuses when
no creation time was recorded. A process that was frozen gets SIGCONT right after SIGTERM so it can run
its TERM handler.

**`_throttle_signal` (core/throttle.py): SIGSTOP and SIGCONT only.** SIGSTOP goes out only if the pid
is still the same process (creation time within 1 ms) or, for a group, if its leader is still the same
process and members are left. SIGCONT is not checked that way: it goes to exactly what was stopped, so
nothing stays stopped, unless another process has that pid by now. Only a paused job keeps processes frozen: whatever
else happens to it, they are ended or continued. The same pid, parent and process-group exclusions apply. In addition:

- a client-reported process, or a descendant of one, that has a controlling terminal (started by hand
  in a shell) is never stopped: stopping it would hand the terminal back to the shell. It stays at
  background priority instead. (A `loadcap run` command has no controlling terminal: it runs in a new
  session.)
- a process, or a group with a member, that somebody else has stopped is never sliced or continued;
- processes in groups listed by a peer throttler (`LOADCAP_PEER_PIDS_CMD`) are left alone, and slicing
  is suspended while that list is older than 60 s or could not be read;
- the coordinator only continues processes it stopped itself, and only undoes background priority it
  applied itself, or that a process inherited from one it applied it to (next section).

## Throttling tiers

### Tier 1: jobs started through loadcap

Jobs the coordinator has authority over (process groups it launched, `loadcap run` commands, training
client processes plus their descendants) can be:

- **frozen** on Pause (SIGSTOP; coordinator-launched groups only, and the 90 s fallback for a job stuck
  in `pausing`);
- **moved to background priority** (level 1): `taskpolicy -b` on macOS, undone with `-B`. On Linux
  `taskpolicy` does not exist, so level 1 does nothing there and slowing is done by the slices alone
  ([why there is no replacement](#background-priority-on-linux));
- **sliced** (levels 2 to 5): stopped and continued in 2 s slices so they run a share of the time.

On macOS a process started by one at background priority is there too, and stays there when its parent is
put back. So the coordinator keeps a list of what is in the background because of it (`_bg_mine` in
`core/throttle.py`, by pid and start time), adds what those processes start, and on release looks again until
nothing new turns up. A process that was in the background before, and what it starts, is left alone. Missed:
a process whose parent has exited *and* that has moved to a process group of its own.

Two controllers set the level, and the stricter one wins (`_effective_throttle` in `core/fans.py`):

- **Fan limit** (`fan_limit` setting; needs fan readings). It does not control the fans; it
  slows jobs so the fans stay under the limit. When the fastest fan has been over the limit for 6 s,
  jobs go straight to level 3 (50 % duty), then one level up every 12 s to level 5 (75/50/35/20 % duty
  for levels 2-5). After 60 s at level 5 still over the limit, the newest Mac job of the lowest-priority
  session is paused with reason `heat`, then another every 60 s. Recovery is slower: one level down per
  30 s below the release threshold (300 RPM under the limit, but at least 150 RPM above the fans'
  minimum speed), or per 60 s at or under the limit; jobs paused for heat resume one per 120 s of quiet
  fans. While the fans are over the limit, new Mac leases queue. Without readings for 30 minutes the
  limit is suspended and heat pauses are resumed.
- **Live CPU cap** (`cpu_cap_pct`, 10-95, `loadcap cap`). Every second it compares total CPU use with the
  cap and sets the duty of the jobs it controls so that their CPU plus everything else fits: it cuts at
  once (at least 10 % per step while over), never below a 20 % duty floor, and recovers by 10 % every 5 s
  once CPU has been under the cap for 3 s. Background priority starts already at 85 % of the cap. When
  the CPU over the cap comes from processes loadcap does not control, the state says the cap is not
  reachable.

### Background priority on Linux

Level 1 has no Linux backend, because a job must never be left in the background after the cap is lifted, and
loadcap does not run as root. What was measured as an ordinary user on GitHub's Ubuntu 22.04 and 24.04 runners
(kernels 6.8 and 7.0, `RLIMIT_NICE` 0):

| Mechanism | Can it be undone? | Why not |
|---|---|---|
| nice 19 | no (EACCES) | the job would stay slow |
| `SCHED_IDLE` | no (EPERM), unless `RLIMIT_NICE` allows it | the job would stay slow |
| I/O class idle (`ionice -c 3`) | yes | it does not slow CPU work, and children that leave the job keep it |
| CPU affinity | yes | children that leave the job keep it |
| nice value of the session's [autogroup](https://man7.org/linux/man-pages/man7/sched.7.html) | yes | no effect in a systemd login session: the kernel looks at autogroups only in the root CPU cgroup |
| cgroup `cpu.weight` | not available | the user scopes on these runners had no `cpu` controller |

The autogroup was the closest: with the processes moved to the root CPU cgroup, a job's share of a contended core
fell from 50 % to 2 % and came back. A backend built on it worked and was tested, but would do nothing on the systems
most people use, so it was left out (commit 36fe0de in [#37](https://github.com/Ibrahem-al/loadcap/pull/37) has the
code). A cgroup backend is the more promising way, see [#3](https://github.com/Ibrahem-al/loadcap/issues/3).

### Tier 2: the external cap file

While anything is throttled, the coordinator writes `~/.loadcap/run/external_cap.json` (refreshed with
every loop round, expiring after 15 s, removed when nothing is throttled):

```json
{"duty": 0.35, "bg": true, "expires": 1797138628.9, "source": "loadcap"}
```

Tools that run their own workers can read it and slow down cooperatively. `loadcap/external_cap.py` is a
dependency-free reference reader that can be copied into such a tool. Test instances do not write it.

### Tier 3: children of coding-agent CLIs

`_tier3_sync` in `core/throttle.py`, `discover_agent_children` in `core/procs.py`. It acts only while
Tier 1 is active (a CPU cap or the fan limit is throttling) and only in the real coordinator. It looks
for descendants of processes named `claude`, `claude-code`, `codex`, `gemini` or `antigravity`, and
skips the agent binaries themselves, shells and lock-sensitive tools (`git`, `npm`, `pnpm`, `yarn`,
`pip`, `uv`, `brew`, `ssh`, `sqlite3`, ...), MCP and language servers, processes Tier 1 already handles
and groups a peer throttler controls.

- `throttle_agent_children` (default **true**): such a child that used at least 15 % of one core within
  the last 30 s is moved to background priority with `taskpolicy -b` (macOS only; nothing happens on
  Linux). No signals are sent.
- `throttle_agent_duty` (default **false**, opt-in): additionally, a child above 200 % CPU for at least
  30 s is sliced with SIGSTOP/SIGCONT, never below 50 % duty, never if it has an interactive terminal
  or somebody else has stopped it.

## The watchdog

Signal authority lives in the coordinator's memory. If the coordinator died (kill -9, a crash) while it
had processes stopped, nobody would continue them. So while anything is frozen, sliced or at background
priority, the coordinator keeps a small `/bin/sh` watchdog (`_watchdog_spawn` in `core/throttle.py`)
reading a pipe. Before every SIGSTOP the coordinator writes `s <kind> <pid>`, and `c <kind> <pid>` once it
has continued the process. When the pipe closes without the word `x` (the coordinator is gone), the
watchdog sends SIGCONT to what is stopped at that moment and undoes the background priority it applied,
checking every process by pid and start time (`ps -o lstart=`) so a reused pid is not touched. Children those
processes started since the watchdog's list was made are found by their parent and brought back as well.

Slicing is only enabled once a watchdog that knows exactly those processes is running; if one cannot be
started, nothing is sliced. On a normal shutdown (SIGTERM, SIGINT, `loadcap shutdown`) the coordinator
continues everything it stopped, frozen jobs included, and restores priorities before it exits. A job that is still
paused (by you or for the fan limit) is frozen again within seconds of the next start, if it can be re-adopted.

## Windows

Support is experimental ([what works](faq.md#does-it-run-on-windows)). What differs is in two modules: `system.py` holds the
functions that need another implementation there (on macOS and Linux: plain calls), `windows.py` that implementation, with
ctypes and no dependency. The coordinator's code still speaks of process groups and signals and imports `os` and `signal`
from `system.py`; on Windows these have the missing names added.

- **A group is a named Job Object**, `Global\loadcap-<pid of its first process>`. `loadcap run` creates the command suspended,
  puts it into the job and lets it run, so that nothing it starts can be outside. Only `loadcap run` holds the job open, and
  it is set to end its processes when it is closed; the coordinator opens it by name for each call.
- **Stop** is `TerminateJobObject`. There is no first step that asks: `STOPS_AT_ONCE`.
- **Pause** suspends every process in the job with `NtSuspendProcess`, and looks again until all have come to a halt and no
  new one has appeared. Windows counts suspensions, so each process is resumed exactly once.
- **The CPU cap** uses no slices. Each second `_cap_by_rate` divides what other programs leave of the cap among the jobs, and
  sets it as their hard limit (`JOBOBJECT_CPU_RATE_CONTROL_INFORMATION`).
- **The watchdog** is a small Python process with the same pipe protocol. When the coordinator is gone it resumes what was
  suspended and lifts the CPU limits. `loadcap shutdown` relies on it too: it ends the coordinator with
  `TerminateProcess`, which leaves no time to clean up.
- **What is missing** is in `windows.UNSUPPORTED`, with the message that whoever offers the feature refuses with.

## Sleep and wake

The sleep watcher calls `POST /system/sleep` before sleep. The coordinator releases all throttling,
asks running Mac jobs to pause with reason `sleep` (and cloud jobs too if `pause_cloud_on_sleep` is set),
and waits up to about 20 s for jobs with a process to confirm. A plain `loadcap run` command has nothing to save: it is stopped
in place (SIGSTOP) at once. On wake (`POST /system/wake`, or a gap of
more than 20 s between the wall clock and the monotonic clock seen by the fast loop, or 60 s after a
missed wake notification) it resumes what sleep paused. Jobs you paused stay paused. The fan limit's
timers and the guard's deadlines start again after a wake.

On Linux, logind waits no longer than its `InhibitDelayMaxSec`, 5 s by default. A job that has not saved by then
sleeps with the machine and goes on after the wake. Without a sleep watcher jobs are not paused before sleep, but a wake is
still detected from the clock gap.

## Data storage

Everything lives in the loadcap home folder (`~/.loadcap`, or `LOADCAP_HOME`):

- `state.db`: SQLite in WAL mode with `synchronous=NORMAL` (`loadcap/db.py`). One writer connection
  behind a lock, plus a read-only connection for building the dashboard state in a worker thread.
  Tables: sessions, tabs, recaps, decisions, jobs, leases, events, metrics, versions, baselines, panels,
  flags, outbox, settings, capacity, kv, command_sizes and quarantine. Schema changes are additive migrations.
  `synchronous=NORMAL` means an operating system crash can lose the last moments of commits.
- Housekeeping runs at startup and then hourly: learned sizes not used for 60 days, delivered outbox rows older than 14 days, released or
  refused leases older than 30 days, resolved flags older than 90 days and quarantined relay items
  older than 30 days are deleted. Events and metrics are kept.
- `logs/`, `run/` and `bin/` are described in [configuration.md](configuration.md#files-and-folders).

Signal authority and throttle state are never read from the database alone; they are re-established
only for processes whose pid and creation time still match.

## Security model in one paragraph

The API has no authentication because it accepts only local requests: it binds `127.0.0.1`, refuses
requests whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding), refuses a
foreign `Origin` and requests browsers mark `Sec-Fetch-Site: cross-site` (except a plain top-level page
load), and sends `X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'` and
`X-Content-Type-Options: nosniff`. Any process running as a user on the machine can still call it. The
only data that can leave the machine goes to a relay you deployed yourself, and only cloud-job control
documents plus a snapshot you publish by hand. See [SECURITY_REVIEW.md](SECURITY_REVIEW.md) and
[../SECURITY.md](../SECURITY.md).
