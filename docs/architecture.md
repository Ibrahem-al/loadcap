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
SIGINT and SIGHUP to the group, and releases the lease and ends its session when the command exits. It
returns the command's exit code. If the coordinator cannot be started, it runs the command directly.
On macOS it also starts `caffeinate -i -w <pid>` so the machine does not idle-sleep while the command
runs.

Other commands: `status`, `cap`, `fan`, `pause`, `resume`, `stop`, `stop-after-save`, `awake`, `init`,
`install`, `uninstall`, `agents`, `start`, `shutdown`, `serve`. Run `loadcap <command> --help`.

### Service (`loadcap/service.py`, `loadcap/install.py`)

`loadcap install` creates the loadcap home folder (`logs/`, `run/`, `bin/`), compiles the macOS helpers
with `swiftc` if it is available, and installs a background service without root:

- macOS: a launchd user agent, `~/Library/LaunchAgents/dev.loadcap.coordinator.plist`, with
  `KeepAlive`, `RunAtLoad` and `AbandonProcessGroup` (jobs the coordinator launched survive a
  coordinator restart).
- Linux: a systemd user unit, `~/.config/systemd/user/loadcap.service` (or under `$XDG_CONFIG_HOME`),
  with `Restart=always` and `KillMode=process` for the same reason.

The service is only installed for the default instance (port 7777, home `~/.loadcap`). Without a
service, `loadcap start` (and `loadcap run`) start the coordinator as a detached process and record its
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
| `loop_sleepwatch` | - | runs the `sleepwatch` helper if it exists (macOS) |
| `loop_fanwatch` | - | runs the `fanwatch` helper if it exists (macOS) and feeds its readings to the core |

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
| `guard.py` | swap/RAM guard and stop escalation (the SIGTERM/SIGKILL gate) |
| `fans.py` | fan limit and live CPU cap |
| `autogroup.py` | Linux background priority |
| `throttle.py` | freezing, background priority, SIGSTOP/SIGCONT slices (the SIGSTOP/SIGCONT gate), watchdog |
| `anomalies.py` | anomaly flags on metrics |
| `snapshot.py` | dashboard state and the public snapshot |
| `relay.py` | the optional relay |

### System sampling (`loadcap/sysmon.py`)

CPU and RAM come from psutil everywhere. Swap: `sysctlbyname("vm.swapusage")` on macOS, psutil on Linux.
Memory pressure: `kern.memorystatus_vm_pressure_level` on macOS, PSI (`/proc/pressure/memory`) on Linux
when the kernel provides it. GPU utilisation: Apple GPUs via `ioreg` on macOS; `None` on other systems.

### Dashboard (`web/`)

A React app built with Vite into `loadcap/dashboard/` (it ships inside the wheel) and served by the
coordinator at `/`. It loads `GET /state` and then follows `GET /stream` (SSE): a full `state` event on
connect and after changes, and a `sys` event with machine, guard, fan and CPU-cap numbers every loop.
A second build (`npm run build:public`) produces the read-only page for the optional relay; a check
script (`npm run check:public`) fails if any control endpoint or local-only setting leaks into it.

### macOS helpers (`loadcap/helpers/*.swift`)

Compiled by `loadcap install` into `~/.loadcap/bin`. Both exit when the coordinator exits. Without them
(no `swiftc`, or Linux) the coordinator runs without sleep notifications and fan readings.

- `sleepwatch` registers for system power notifications. On "will sleep" it calls `POST /system/sleep`
  (which pauses Mac jobs and waits up to about 20 s for them to checkpoint), then allows sleep. On wake
  it calls `POST /system/wake`.
- `fanwatch` reads fan speeds from the SMC (read-only, no root) and the thermal state, and prints one
  JSON line per interval (the coordinator starts it with `--interval 2`).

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
| `finished` | done for good; `end_reason` is `done`, `failed`, `cancelled` or `stopped` |

Main transitions (`core/jobs.py`, `core/progress.py`, `core/guard.py`):

| From | Event | To |
|---|---|---|
| `running` | Pause, and the job has a process that can confirm | `pausing`, then `paused` when it reports |
| `running` | Pause of a process group the coordinator launched (reason `user` or `heat`) | `paused` at once: the group is frozen with SIGSTOP (no work lost; RAM stays held) |
| `running` | Pause of a job with no process on record that never reported | `paused` at once; its session is told through the outbox |
| `pausing` | no confirmation after 90 s, and the coordinator may signal the process | `paused`, frozen in place |
| `running` | Stop (`POST /jobs/{id}/stop`) | `pausing` with `exit_after_save`; if the coordinator may signal the job: SIGTERM at once, SIGKILL 30 s later if needed, then `paused` (reason `user`, `exited`, RAM and leases freed). Otherwise its session gets a `stop_job` command |
| `running` | the process dies without saying so | `needs_relaunch` |
| `paused` | Resume of a frozen job | `running` (SIGCONT) |
| `paused` | Resume of a job whose process is still there | `resuming`, then `running` when it reports |
| `paused` or `needs_relaunch` | Resume of an exited Mac job with a `resume_cmd` | `resuming` until admitted, then the coordinator launches `resume_cmd` as a new process group |
| `paused` or `needs_relaunch` | Resume of a Colab job, or a job without `resume_cmd` | `needs_relaunch`, and a `relaunch` command to its session |
| any but `finished` | the job reports `finished`, or Cancel completes | `finished` |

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
that is already queued is refused when a cap is lowered so that it can never fit.

Otherwise it is **queued** and granted when all of these hold:

- the guard is not tripped;
- the fans are not over your limit;
- fewer than `max_mac_jobs` Mac leases are granted (0 = no limit);
- granted cores plus this lease stay within `max_cpu_cores` (0 = no limit) and within the machine's core count;
- leased RAM plus this lease stays within `max_ram_gb` (0 = no limit);
- `available RAM - RAM still promised to granted leases - ram_gb >= ram_headroom_gb` (default 8 GB);
- for a GPU lease, fewer than `mac_gpu_slots` granted Mac leases use the GPU.

**RAM still promised:** free memory does not show RAM that a granted job has not allocated yet. So a
granted lease keeps counting `ram_gb` minus what its processes already use, never below 0. What is
measured is each process's private memory footprint (`proc_pid_rusage` on macOS, what Activity Monitor
shows) or, where that cannot be read, its unique set size (USS); RSS is not used because shared pages
would be counted once per worker. A lease whose job has nothing to measure (no pid, or no `job_id`)
counts its full `ram_gb` until it is released.

The queue is ordered by session priority, then age, per backend, with no overtaking: a queued lease that
does not fit holds up the leases behind it on the same backend.

Colab and Kaggle leases without a GPU are granted. GPU leases respect a reported `gpu_count` (0 = no GPU,
not reported = no limit) and, on Kaggle, the reported weekly quota minus what granted GPU leases still
expect to use.

**Release.** A lease is released by `DELETE /leases/{id}`, when its job finishes, exits, is stopped or
cancelled, or by the reaper: a session that sent no heartbeat for 120 s loses its leases, except a
granted lease whose job is still alive (it reported within 120 s, or its process verifiably exists). The
reaper does nothing for `wake_grace_s` (default 180 s) after a wake.

## The swap/RAM guard

`guard_tick` in `core/guard.py`, called on every fast-loop sample.

**Trip conditions** (any of):

- available RAM below `ram_headroom_gb`;
- `guard_mode: growth` (default): swap grew more than `swap_growth_mb` (default 64 MB) above a
  baseline (the lowest swap use seen; it is kept in the database);
- `guard_mode: strict`: any swap in use;
- memory pressure `critical`.

It trips after 2 bad samples in a row. A trip that involved free RAM ends only after 3 samples in a row
with free RAM at least headroom + 1 GB; a swap or pressure trip ends with its cause.

**While tripped:** no Mac lease is granted. On each bad sample, if no job is currently being waited on,
the guard picks one job: among Mac jobs with a live process, and Mac jobs that may be running without a
verified process, it takes the one with the lowest priority, newest first, that has not been asked yet in
this trip. It asks that job to save and stop (`request_pause(reason="guard", exit_after_save=True)`) and
waits for it before choosing another.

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

## Signal authority and the two signal gates

The coordinator sends signals from exactly two functions.

**Authority** (`_authority` in `core/jobs.py`) exists in two cases only:

- `("group", pgid, start time)`: a process group this coordinator created for the job (a relaunch via
  `launch_mac_job`, or a `loadcap run` child that reported itself with `self_pid` and `self_pgid` and is
  verifiably the leader of its own group), and has tracked since;
- `("pid", pid, start time)`: a pid the training client reported as its own (`self_pid: true`), still
  matching the pid and creation time on record.

Any other pid (registered by hand, reported by a session) is cooperative only.

After a coordinator restart, `_adopt_running_jobs` re-adopts such groups and client pids from the
database, but only when the pid still exists with exactly the recorded creation time, so a reused pid is
never adopted.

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
nothing stays stopped. The same pid, parent and process-group exclusions apply. In addition:

- a client-reported process, or a descendant of one, that has a controlling terminal (started by hand
  in a shell) is never stopped: stopping it would hand the terminal back to the shell. It stays at
  background priority instead. (A `loadcap run` command has no controlling terminal: it runs in a new
  session.)
- a process, or a group with a member, that somebody else has stopped is never sliced or continued;
- processes in groups listed by a peer throttler (`LOADCAP_PEER_PIDS_CMD`) are left alone, and slicing
  is suspended while that list is older than 60 s or could not be read;
- the coordinator only continues processes it stopped itself, and only undoes background priority it
  applied itself.

## Throttling tiers

### Tier 1: jobs started through loadcap

Jobs the coordinator has authority over (process groups it launched, `loadcap run` commands, training
client processes plus their descendants) can be:

- **frozen** on Pause (SIGSTOP; coordinator-launched groups only, and the 90 s fallback for a job stuck
  in `pausing`);
- **moved to background priority** (level 1): `taskpolicy -b` on macOS, undone with `-B`. On Linux it
  has an effect only outside systemd's CPU cgroups (see [below](#background-priority-on-linux));
- **sliced** (levels 2 to 5): stopped and continued in 2 s slices so they run a share of the time.

Two controllers set the level, and the stricter one wins (`_effective_throttle` in `core/fans.py`):

- **Fan limit** (`fan_limit` setting; needs `fanwatch`, so macOS only). It does not control the fans; it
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

The rule is that a job is never left in the background after the cap is lifted, without root. Measured as an
unprivileged user on GitHub's Ubuntu 22.04 and 24.04 runners (kernels 6.8 and 7.0, `RLIMIT_NICE` 0):

| Mechanism | Can it be undone? | Left behind | Used |
|---|---|---|---|
| nice 19 | no (EACCES) | | no |
| `SCHED_IDLE` | no (EPERM), unless `RLIMIT_NICE` allows it | | no |
| I/O class idle (`ionice -c 3`) | yes | children keep it, also ones that leave the job | no; it also does not slow CPU work |
| CPU affinity | yes | children keep it, also ones that leave the job | no |
| session autogroup nice 19 | yes | nothing: a child that calls `setsid()` starts at 0 | **yes** |
| cgroup `cpu.weight` | the user's own scopes had no `cpu` controller | | no ([roadmap](ROADMAP.md)) |

So level 1 on Linux sets the nice value of the job's
[autogroup](https://man7.org/linux/man-pages/man7/sched.7.html) to 19 and back to 0
(`core/autogroup.py`). One write covers the whole session, later children included.

**On the systemd machines tested it does nothing.** The kernel looks at autogroups only for
processes in the root CPU cgroup. Where systemd has enabled the `cpu` controller around user processes, as
on both runners, loadcap changes nothing and slows with the slices alone. It works where processes are in
the root CPU cgroup (measured on a runner, on one contended core: the job's share fell from 50 % to 2 %),
which can be the case without systemd or with no `cpu` controller enabled. It needs
`kernel.sched_autogroup_enabled=1`. A container usually hides the cgroups around it (not tested): there the
value may be set, and restored, with no effect.

It is only done to a session the job owns (`loadcap run` and coordinator relaunches start one). A job
inside a shell's or an agent's session is left alone, because the autogroup is shared by the whole session.
A value that is not 0 was set by somebody else and is not touched. The autogroup is restored by its name,
which the kernel does not reuse, through any process still in it, so a leader that has exited does not
matter. An unprivileged write is refused more than once per 100 ms machine-wide; a restore that fails is
tried again with every tick, and the watchdog retries too. One case cannot be restored: every process left
in the session belongs to another user by then (`sudo`); the value goes when they exit.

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
  the last 30 s is moved to background priority with `taskpolicy -b` (on Linux: only a child that leads
  a session of its own, and only where level 1 works at all). No signals are sent.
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
checking every process by pid and start time (`ps -o lstart=`; on Linux an autogroup by its name) so a
reused pid is not touched.

Slicing is only enabled once a watchdog that knows exactly those processes is running; if one cannot be
started, nothing is sliced. On a normal shutdown (SIGTERM, SIGINT, `loadcap shutdown`) the coordinator
continues everything it stopped, frozen jobs included, and restores priorities before it exits.

## Sleep and wake

On macOS, `sleepwatch` calls `POST /system/sleep` before sleep. The coordinator releases all throttling,
asks running Mac jobs to pause with reason `sleep` (and cloud jobs too if `pause_cloud_on_sleep` is set),
and waits up to about 20 s for jobs with a process to confirm. On wake (`POST /system/wake`, or a gap of
more than 20 s between the wall clock and the monotonic clock seen by the fast loop, or 60 s after a
missed wake notification) it resumes what sleep paused. Jobs you paused stay paused. The fan limit's
timers and the guard's deadlines start again after a wake.

On Linux there is no sleep watcher: jobs are not paused before suspend, but a wake is still detected
from the clock gap.

## Data storage

Everything lives in the loadcap home folder (`~/.loadcap`, or `LOADCAP_HOME`):

- `state.db`: SQLite in WAL mode with `synchronous=NORMAL` (`loadcap/db.py`). One writer connection
  behind a lock, plus a read-only connection for building the dashboard state in a worker thread.
  Tables: sessions, tabs, recaps, decisions, jobs, leases, events, metrics, versions, baselines, panels,
  flags, outbox, settings, capacity, kv and quarantine. Schema changes are additive migrations.
  `synchronous=NORMAL` means an operating system crash can lose the last moments of commits.
- Housekeeping runs at startup and then hourly: delivered outbox rows older than 14 days, released or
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
