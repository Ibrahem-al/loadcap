# loadcap architecture

For you if you want to change loadcap, or know what it does to your processes. Names of files and functions are given, so that you can check each statement in
the code. How to use loadcap is in [run.md](run.md) and [control.md](control.md).

**What it does to your processes, in short:**

- `loadcap run` starts your command in a process group of its own, when there is room for it.
- [Pause](#the-job-state-machine) stops that group where it is (SIGSTOP). Stop and Cancel end it: SIGTERM, 30 seconds later SIGKILL.
- When memory runs short, the [guard](#the-swapram-guard) ends jobs, one after the other.
- Under a CPU target or a fan limit (`loadcap cap`, `loadcap fan`), jobs [run in slices](#throttling-tiers): they stand still for up to half a second at a
  time.
- When `loadcap run` is killed, its command [is ended too](#when-loadcap-run-is-killed).
- Programs that weren't started through loadcap get no signal from it. Two exceptions, both off until you use them: `loadcap leftovers --stop` and the setting
  [`throttle_agent_duty`](#tier-3-children-of-coding-agent-clis). On macOS, busy commands of your agents move to background priority while jobs are slowed.

## Components

```
   you, your agents, Makefiles                        training loops
   loadcap run / status / limits / pause ...          loadcap/client.py
                 |                                          |
                 +---------- HTTP, 127.0.0.1:7777 ----------+
                                    |
   coordinator   server.py -> app.py (API, dashboard, loops) -> core/ (all decisions)
                                    |
        +---------------+-----------+-----------+-------------------+
     signals to      state.db              sleepwatch, fanwatch   relay (optional,
     its jobs        (SQLite)              (macOS helpers)        off by default)
```

There is one coordinator per port. It decides; `loadcap run` starts the command and stays its parent. Both are Python, the coordinator with FastAPI, uvicorn
and psutil.

| <a id="cli-loadcapclipy"></a>Part | Files in `loadcap/` | What it does |
|---|---|---|
| Commands | `__main__.py`, `cli.py` | Larger ones have a file each: `limits_cmd.py`, `top.py`, `report.py`, `disk_cmd.py`, `slots_cmd.py`, `project_file.py`, `mcp_server.py` ... `loadcap status --line` is `status_line.py`, which loads nothing else, because shell prompts run it all the time. |
| `loadcap run` | `run_cmd.py`, `run_*.py`, `job_memory.py`, `job_cgroup.py` | [The life of a job](#sessions-jobs-and-leases). |
| <a id="coordinator-loadcapserverpy-loadcapapppy"></a>Coordinator | `server.py`, `app.py` | `server.py` takes the port first, so a second coordinator changes nothing. `app.py` has the [HTTP API](API.md), the live stream for the dashboard, and the loops. |
| <a id="core-loadcapcore"></a>Decisions | `core/` | One class, `Core`, put together from one file per subject ([list](#where-to-change-what)). |
| <a id="system-sampling-loadcapsysmonpy"></a>Measuring | `sysmon.py`, `hwmon.py` | [What is measured](#what-is-measured). |
| Database | `db.py` | [Data storage](#data-storage). |
| <a id="dashboard-web"></a>Dashboard | `web/`, built into `loadcap/dashboard/` | React. It uses the same API as everybody and gets the state over `/stream`. |
| <a id="macos-helpers-loadcaphelpersswift"></a>macOS helpers | `helpers/*.swift` | `sleepwatch` tells the coordinator before sleep and after waking, `fanwatch` reads the fans. `loadcap install` builds them with `swiftc`; without it there is no warning before sleep and no fan limit. On Linux `sleepwatch.py` and `hwmon.py` do this. |
| <a id="service-loadcapservicepy-loadcapinstallpy"></a>Service | `service.py`, `install.py` | Starts the coordinator at login and again after a crash: launchd on macOS, a systemd user unit on Linux. On Windows it only starts at login. Without a service, `loadcap start`, the first `loadcap run` or the agents' hook starts it; after `loadcap shutdown` the hook doesn't. |
| <a id="doctor-loadcapdoctorpy-loadcapcheckpy"></a>Doctor | `doctor.py`, `check.py` | Checks the installation and shows two small jobs waiting for each other. |
| <a id="training-client-loadcapclientpy"></a>Training client | `client.py` | One file for training loops: saves, pauses and resumes at a step ([guide](training-client.md)). |
| <a id="agent-rules-loadcapagentspy-loadcapagents"></a>Agents | `agents.py`, `agent_hooks.py`, `agents/` | Rules and [hooks](#the-agents-hook) for coding agents ([guide](agent-integration.md)). |
| <a id="relay-relay"></a>Relay | `relay/`, `core/relay.py` | A server that you may deploy to steer cloud jobs and publish a page ([guide](relay.md)). |

### Where to change what

| Subject | In `loadcap/core/` |
|---|---|
| Who starts, and when | `scheduler.py`, `waiting.py` (the reasons shown), `order.py`, `places.py`, `slots.py`, `disk.py`, `alone.py`, `calm.py` (`--start-below`), `when.py` (limits by situation) |
| Jobs and their states | `jobs.py`, `records.py`, `sessions.py`, `paused.py`, `held.py` (paused before it started), `relaunch.py`, `progress.py`, `sleep.py`, `nested.py`, `unwaited.py` |
| Memory | `guard.py`, `over_use.py` (which job to stop), `real_use.py`, `learned.py` (sizes from earlier runs) |
| Slowing | `throttle.py`, `fans.py`, `job_limits.py` (the CPU limit of one job) |
| Settings | `settings_table.py` (every setting), `config.py` (paths and times), `limits_lock.py` |
| What is shown | `snapshot.py`, `anomalies.py`, `scrub.py` (takes secrets out; the rules that `loadcap run` needs too are in `loadcap/credentials.py`) |
| Processes and input | `procs.py`, `validate.py` |

`run_*.py` beside it, by name: sizes, memory, limits, waiting, `--max-wait` and `--strict`, nested runs, CI, a coordinator that goes away, ends that couldn't
be told, and the guard process.

**The loops** (`app.py`). The fast loop goes round every 2 seconds, every second while a CPU target, the fan limit or a job's own CPU limit has work: it
measures, runs the guard, sets the slices and starts what fits. Every third round it looks whether the jobs' processes still live. While commands run,
another loop looks twice a second whether a `loadcap run` was killed and all of its command has ended too: its place goes to the next one then. Others send
the state to an open dashboard (at most four times a second), do housekeeping, follow the helpers, and answer the [sandbox queue](#sandbox-queue).

### The agents' hook

An agent runs the hook before each shell command. The hook puts `loadcap run -- ` in front of heavy ones, with the full path, and leaves the rest alone
([examples and exceptions](agent-integration.md#what-the-hook-does)). A variable moves behind it: `PYTHONPATH=src pytest` becomes
`loadcap run -- env PYTHONPATH=src pytest`.

There are no sizes in the line, so a permission rule can name it exactly. `loadcap run` finds sizes and label itself, with the hook's own code (`heavy()` in
`project_file.py`). Two cases still get the line with `--cpu`, `--ram` and `--label` in it: a coordinator from 0.5.1 or older that hasn't been restarted since
the upgrade, and an ask or deny rule of yours that fits only that line.

In `loadcap/agents/hooks/`: `run.sh` finds a Python for `pre_tool_use.py` (Codex, Claude Code); `gemini.py` is for Gemini CLI, `other_agents.py` for the
others. They share `shell_line.py` and `powershell_line.py` (reading a line), `git_bash.py` (which program a word starts there),
`heavy_programs.py` and `heavy_commands.py` (what is heavy), `recipes.py` (what `make test` starts),
`permission_rules.py` (your rules) and `project_commands.py` (`.loadcap.json`). The hooks can't import loadcap: the agent may run them with any Python.

<a id="shims-loadcapshimspy-loadcapshimsh-loadcapagentshooksshimpy"></a>
**Shims** (`shims.py`, `shim.sh`) do the same for a program by its name in `PATH` ([guide](agent-integration.md#shims-for-everything-without-a-hook)). The
shell script decides light calls itself and asks `agents/hooks/shim.py` about the rest. Then it becomes the real program or `loadcap run`.

### Sandbox queue
<a id="sandbox-queue-loadcapsandbox_queuepy-sandbox_serverpy"></a>

Codex's sandbox blocks `127.0.0.1`; that of Kilo on Linux, and every [container](containers.md), has a `127.0.0.1` of its own. There `loadcap run` talks to the coordinator through files (`sandbox_queue.py`, `sandbox_server.py`; not on Windows):

1. The coordinator owns an empty file, `run/sandbox-<port>/box`, that the sandbox may open for reading.
2. `loadcap run` takes one-byte read locks far beyond its end. The places of the locks are the message.
3. The coordinator looks twice a second, and for a moment after each of a client's first ten messages up to a hundred times a second. The kernel tells it the locks and which process holds them, so no client can speak for another process.
4. The answer is a small file in the same folder.

Only what `loadcap run` needs can be asked this way (`FIELDS`), by at most 64 clients at once. `loadcap status` and `loadcap limits` read `status.json` there,
and show nothing older than 60 seconds. `"sandbox_queue": false` in `config.json` turns it off. [What a sandboxed command can and can't do with
it](SECURITY_REVIEW.md#the-sandbox-queue).

## Sessions, jobs and leases

- A **session** is somebody who asks: one `loadcap run`, an agent, a training loop. It sends a heartbeat.
- A **job** is one command or training.
- A **lease** is the cores, memory, GPU and slots that the job has, or waits for.

**The life of `loadcap run -- npm run build`** (class `Run` in `run_cmd.py`):

1. It registers a session and a job.
2. It asks for a lease. The sizes come from the command line, `.loadcap.json`, [earlier runs](#sizes-nobody-declared-the-queue-and-release), or a first
   guess. The lease is granted, queued or refused.
3. While it is queued, `loadcap run` asks again and again, and prints the reason.
4. Granted: it claims the job and starts the command as the leader of its own process group. On macOS `caffeinate` keeps the computer from going to sleep by
   itself meanwhile, on Windows a power request of `loadcap run` (`awake.py`).
5. It tells the coordinator the process, and sends a heartbeat every 20 seconds. SIGTERM, SIGINT, SIGQUIT, SIGHUP and the size of the terminal go on to the
   command.
6. The command ends. `loadcap run` reports that, gives the lease back and returns the command's exit code, or 122 if it ended the command [for its
   memory](#the-memory-limit-of-one-job).

What differs:

- **Without a coordinator** `loadcap run` starts one. If that fails, the command runs without the queue; with `--strict` it doesn't run (exit code 69).
- **Inside another job** the command runs in the lease of the outer one and is no job of its own (`run_nested.py`).
- **Tests and linters whose last runs all took less than 10 seconds** start at once without a lease. Not with `--cpu`, `--ram`, `--gpu`, a slot, a wish for
  disk space or a limit of their own.
- **`client.py` in a training loop** does the same steps from inside the process. Pause and Stop then save a checkpoint first.

### The job state machine

A job is `running` (also while it waits in the queue), `pausing`, `paused`, `resuming`, `needs_relaunch` or `finished`.

| What happens | Then |
|---|---|
| Pause, sleep or the fan limit, on a `loadcap run` command | Its processes are frozen at once and stay in memory: `paused`. |
| The same, on a job with `client.py` | `pausing`: it saves at its next step, then `paused`. If it doesn't confirm in 90 seconds, it is frozen, provided that loadcap [may signal it](#signal-authority-and-the-two-signal-gates). |
| Pause while it waits | It is passed over until Resume, and then has its old place. |
| Resume | Frozen processes go on. A job that has exited is [started again](#relaunch) or its session is told to do it. |
| Stop | SIGTERM, SIGKILL 30 seconds later. A `loadcap run` command is then `finished` (`paused` if [relaunch](#relaunch) is on). A training is `paused`, to go on later from its last save. While it waits: it gives up its place. |
| Cancel | The same, and `finished` in every case. |
| `loadcap run` says how the command ended | `finished`: `done`, `failed`, `stopped`, `cancelled` ... |
| The process has gone and nobody says how it ended | A `loadcap run` command: `finished`, "Result unknown". A training: `needs_relaunch`. |

A paused job says who paused it, and that decides who lets it go on:

| Reason | Goes on |
|---|---|
| `user` | only when you resume it |
| `sleep` | after waking |
| `heat` (fan limit) | when the fans have been quiet for 2 minutes, one job after the other |
| `guard` | when you resume it. Pressed while memory is still short, Resume counts as soon as there is room. But a plain command that [the guard](#the-swapram-guard) has ended by then is over, unless [relaunch](#relaunch) is on: run it again |
| `quota` (cloud) | when you resume it |

Your Pause goes before all others: a job that you paused stays paused after the computer wakes.

**A paused job keeps its cores, memory and slots.** `loadcap status` says who waits for it. Pause doesn't free memory; Stop does. Neither reaches [work in a
daemon](faq.md#what-do-pause-stop-and-cancel-reach) such as Docker's.

<a id="relaunch"></a>
**Relaunch.** The coordinator starts a job on this computer again (`resume_cmd`) only if you have set
[`allow_relaunch`](configuration.md#relaunch-allow_relaunch), which is off by default. The job then waits in the queue like any other, with its old sizes and
memory limit. For a Kaggle job, Resume pushes the notebook to your Kaggle account; that needs no setting.

### When `loadcap run` is killed

An agent's time limit, `kill -9` or a closed app ends `loadcap run`, but not the command: that is in another process group. So a small `/bin/sh` waits beside
each command, in a session of its own, on a pipe from `loadcap run` (`run_guard.py`). When the pipe closes without a word, the command's group gets SIGTERM,
and SIGKILL 5 seconds later. The lease is given back, and the history says "its loadcap run was killed". On Windows the system does this.

| Case | The command |
|---|---|
| `loadcap run` was killed, also while the job was paused or the coordinator away | ends |
| `loadcap run ... &`, and the shell has ended | goes on: its `loadcap run` is still there |
| After `nohup`, and a training with `client.py` | goes on, except in [a CI step](#in-a-step-of-a-ci-runner) |
| A job that the coordinator has started again | goes on: it has no such process beside it |
| No coordinator, or inside another job | is in the group of its `loadcap run`. It ends when the whole group is killed, not when only `loadcap run` is |

### Jobs that nobody waits for

After `nohup`, or when only the agent has ended, a command goes on and keeps its cores. Nothing ends it by itself, but `loadcap status`, `top` and
`leftovers`, the dashboard and whoever waits behind it say so (`core/unwaited.py`):

| Case | What is said |
|---|---|
| `loadcap run` was killed after `nohup`, the command goes on | its loadcap run is gone, so nobody gets its result |
| The agent has ended, its `loadcap run` goes on | the agent that started it has ended |
| It was sent to the background on purpose (`&`, `nohup`, `setsid`), runs in a terminal, or no agent started it | nothing, while its `loadcap run` is there |

`loadcap cancel ID` ends it. An agent that ended by itself and left the command running looks the same as one that was killed: ask before you cancel. On
Windows nothing is said.

### In a step of a CI runner

`run_ci.py` acts when a variable names the CI system, such as `GITHUB_ACTIONS` or `GITLAB_CI`. `CI` alone doesn't count.

- A killed `loadcap run` ends its command also after `nohup`, and also a training.
- `loadcap run` starts no coordinator, unless a service owns it: one started from a step would have the secrets of the step, and the runner would end it with
  the step. `loadcap start` in a step does start one, with a cleaned environment.

[How to set up several runners](ci-runners.md).

## Leases and admission

`request_lease` and `schedule` in `core/scheduler.py` decide.

The **headroom** is memory that loadcap keeps free (`ram_headroom_gb`; 15% of the memory by default, from 1.5 to 8 GB, and less on a machine with less than 4 GB).

**Refused** is what can never start here: more cores than the machine has or `max_cpu_cores` allows, more memory than the machine has without the headroom or
than `max_ram_gb` allows, a GPU when `mac_gpu_slots` is 0. The command isn't started, and `loadcap run` ends with exit code 1. This also happens to a job that
waits already, when you lower a limit or raise the headroom so far that it can never start.

**Granted** when all of this holds, otherwise queued:

- the [guard](#the-swapram-guard) isn't stopping jobs, and the fans aren't over their limit;
- fewer than `max_mac_jobs` jobs run;
- the cores of all granted leases stay within the machine and `max_cpu_cores`, their memory within `max_ram_gb`;
- **free memory − memory promised to running jobs − what this one asks ≥ headroom**;
- a GPU, the [slots](#named-slots) and the disk space it asked for are free;
- no [limit by situation](configuration.md#limits-by-situation) in force is stricter;
- nobody with a better place [waits for the same](#held-back-taking-turns).

Memory is measured again at the moment of the grant. *Promised* is what a running job asked for and doesn't use yet. *Free* is `MemAvailable` on Linux. macOS
calls memory "available" that running programs still need, so while jobs run loadcap counts less there: free pages, file cache, and half of what programs
other than its jobs hold.

A lease reserves; it doesn't hold a command to its size. For that there are [limits of one job](#the-cpu-limit-of-one-job).

Colab and Kaggle leases without a GPU are granted. Those with a GPU wait for the reported number of GPUs and, on Kaggle, the reported weekly quota.

### Held back, taking turns

The order of the queue (`core/order.py`):

1. **Priority** of the session: 1 is for what somebody waits for, 2 is normal, 3 is background.
2. Within a priority, **agents take turns**. First comes the agent that has waited longest since its last start, with its oldest job. So a newcomer waits for
   what runs and at most one more of another agent's ten builds, not for all ten. `take_turns: false` turns this off.
3. **Age.**

**Nobody overtakes.** If the first one waits for 8 cores, a small job behind it waits too, even if it would fit. Otherwise a big job might never start.

Passed over, until what they wait for is there, are only jobs that wait for something other than cores and memory: their own Resume, a slot, the GPU, disk
space, [a less busy computer](run.md#while-other-programs-keep-the-computer-busy), or the end of a limit by situation. For the last, the others may go first for 10 minutes; after that, room is kept for it, unless it is by itself bigger than that
limit allows. While no job of loadcap's runs, also one whose size is too much next to your other programs: the end of no job makes room for it.

An agent is known by its conversation, by `--session`, or by its process. A job whose agent isn't known goes by age. `python tests/order_sim.py` plays mixes
of jobs through the real scheduler.

### Places that are kept

A `loadcap run --max-wait` that gives up leaves the queue, but its place is kept for 10 minutes (`core/places.py`). When the same agent runs the same command
in the same folder again, the request keeps its original arrival time. If another command from that agent started in the meantime,
that start still counts as a turn within the same priority and backend. A kept place holds up nobody and survives a coordinator restart.

### Named slots

A slot is a name for something that only one job may use, or as many as you say: `--slot simulator`, `--slot db:2`
([guide](run.md#slots-things-only-one-job-may-use)). A job gets all its slots together with its lease or none, so two jobs can't each hold half of what the
other needs. A job waiting for a simulator can let a build that needs no simulator go first. The queue shows who is ahead for
each slot right now. Another start can change whose turn it is. Slots are only names. Loadcap doesn't check whether a port is free.

### A job that fits only without the headroom

With 8 GB kept free, a job of 12 GB doesn't start on a computer that has 18 GB free. It would wait for ever if nothing else ran. So the first in the queue may
use part of the headroom (`core/alone.py`), when

- no job of loadcap's runs, and that for 30 seconds;
- a fifth of the headroom stays free, plus what you have set above the default;
- the system reports normal memory pressure, and the guard hasn't stopped a job in the last 10 minutes.

`loadcap status` says `runs below the RAM headroom`. Nothing else starts beside it, and the guard acts for it at half of what stays free.

A command with a [guessed size](#sizes-nobody-declared-the-queue-and-release) that is cut to what is free starts without these conditions. If it
then needs more than it got, it may use the headroom in the same way, unless earlier runs used more than there is.

### Sizes nobody declared, the queue, and release

**Learned sizes** (`core/learned.py`). When a job ends, loadcap stores how much memory it used at most and how many cores on average, under a hash of the
project and the command. [Which runs count, and what the next one asks for](run.md#sizes-learned-from-earlier-runs).

A size that loadcap guessed or learned gives way: it is cut to what the machine and your limits allow, and after 30 minutes at the head of the queue to what
is free. **A size that you declared is never changed.**

**A lease ends** when

- its job ends, is stopped or cancelled;
- its session has sent no heartbeat for 120 seconds and the process has gone. This waits for 3 minutes after the computer woke;
- its `loadcap run` was killed before it started the command: after about 15 seconds.

It stays while a `loadcap run` inside the job goes on in the background. A job in a container whose processes the coordinator can't see is over after 10
minutes without a word.

## What is measured

`sysmon.py` for the machine, `core/real_use.py`, `core/over_use.py` and `core/procs.py` for the jobs.

| What | From |
|---|---|
| CPU and memory | psutil. In a Linux container its own memory limit counts. |
| Memory pressure | the kernel's level on macOS, PSI on Linux, the low-memory notice on Windows |
| Swap | the system's count |
| Fans | `fanwatch` on macOS, hwmon on Linux |
| GPU | the I/O registry for Apple GPUs. On Linux the busiest AMD (sysfs) or NVIDIA card (`nvidia-smi`), asked in a thread of its own because that can take seconds. Cards that sleep are left asleep. |
| Battery, and whether somebody is there | only when a limit by situation asks for it |

### What running jobs really use

Memory is measured per job, at most every 5 seconds: the footprint on macOS, which has GPU memory in it, and the memory a process has for itself (USS)
elsewhere. CPU is the average of the last 30 seconds, with the time of short processes that have ended.

A job is its process group and what that started in other groups. **Not seen** is work that a daemon does for it: `docker build`, Gradle, Bazel. The queue
then goes by what the job asked for.

A job that uses more than twice what it asked for, and at least 4 GB more, is flagged once. `loadcap run` and its agent get the message; nothing is stopped
for that.

## The swap/RAM guard

The scheduler can be wrong: a job may take more than it asked for, or another program may grow. `guard_tick` in `core/guard.py` looks at each measurement. The
guard acts after 2 bad ones in a row:

- free memory is below the headroom, or
- the system reports critical memory pressure, or
- swap has grown by more than 64 MB (`swap_growth_mb`) **and** memory is short: raised pressure, or free memory hardly above the headroom.

With `guard_mode: strict` any swap in use is enough. On Windows swap doesn't count. On a Linux without PSI, heavy swapping isn't noticed while `MemAvailable`
stays high.

**Then nothing new starts, and jobs are stopped one at a time:**

1. The job is asked to save and stop. A training does that. A plain command doesn't notice.
2. After 45 seconds, if memory is still short: SIGTERM.
3. 60 seconds later: SIGKILL.
4. The next job is asked only when this one has gone, or is still there 10 seconds after SIGKILL.

A plain command is over then: [run it again later](run.md#how-a-run-can-end). A job that loadcap
[may not signal](#signal-authority-and-the-two-signal-gates) gets no signal: its session is told to stop it.

The queue opens again when three measurements in a row show free memory a little above the headroom (a quarter of it more, at most 1 GB), or when the pressure
or swap that caused it is over. If other programs use the memory and no job of loadcap's has run for a minute, there is nothing to stop. The guard then only
watches, and a job starts if it fits.

**When memory runs out faster than that,** Linux itself kills a process, without swap often within seconds. `loadcap run` gives its command an `oom_score_adj` of
500, so that it is mostly one of the job's and not your editor or the coordinator, and says so when it was the command. macOS and Windows have no such setting.

### Whom the guard asks first

`guard_choice` in `core/over_use.py`:

1. **Whoever uses far more than it asked for:** half as much again, and at least a sixteenth of the computer's memory more (4 GB of 64). The biggest excess
   first, whatever its priority.
2. **Then the lowest priority, the newest first.** Jobs that hold next to nothing are passed over while one holds much.

`loadcap status` gives the reason: `it asked for 4 GB, uses 65 GB`. So a true `--ram` protects your job, and one that is too low makes it the first to go.

- A job whose work a daemon does, or that can't be measured, is never in 1 and never passed over in 2.
- A paused job holds its memory, so it can be asked and ended too, also one that you paused. Only a frozen job without a command to start it again isn't
  stopped, but flagged. (A `loadcap run` job always has one, also with [relaunch](#relaunch) off.)

## The CPU limit of one job

`--max-cpu` ([guide](run.md#a-cpu-limit)). Who holds it:

| Where | How |
|---|---|
| Linux with a systemd scope of the job's own and the cgroup controller `cpu` | the kernel (`cpu.max`), also without the coordinator |
| Windows | the kernel, from the first moment (`loadcap run` sets it) and as long as the coordinator runs |
| macOS, and Linux without those | the coordinator stops and continues the job (`core/job_limits.py`) |

With stops, the job runs for up to 0.1 seconds and then stands still until its average is back at the limit, never for more than half a second. What it used
too much is made up for, up to one second's worth. A job below its limit is never stopped. When a limit can't be held, `loadcap status` says why.

## The memory limit of one job

`--max-ram` ([guide](run.md#a-hard-memory-limit)) works without the coordinator, because that may be slow just when memory runs out. Above the limit the job
is ended with all its processes, at once and with SIGKILL.

| Where | How |
|---|---|
| Linux with cgroup v2 and a systemd scope of the job's own | the kernel, without swap (`run_memory.py`) |
| Windows | the kernel, through the job object |
| macOS, and Linux without those | a small watcher process (`job_memory.py`) looks every 5 to 250 milliseconds, more often near the limit. A job may be above it for that long. |

Processes that moved to another group or session count too. If the watcher is killed, `loadcap run` starts another one.

On Linux, `loadcap run` asks the user's systemd for a scope only if moving the command there would keep the CPU and memory limits
around it (`job_cgroup.py`). Otherwise the watcher holds the memory limit and the coordinator holds the CPU limit.

**After you log out**, systemd ends what it runs for you: loadcap's service, and the scopes. But it waits until nothing of your login runs any more, and a
`loadcap run` in tmux or behind `nohup` counts (read in the source of systemd 249, 255 and 257). Where `KillUserProcesses=yes` is set for logind, tmux and its commands
end too. `loginctl enable-linger` keeps the service.

`loadcap limits --job ID` changes both limits while the job runs. `loadcap run` gets a new memory limit through `run/limits-<port>/` (not on Windows).

## Throttling tiers

What slows running jobs. Three controllers (`core/fans.py`); the strictest counts:

| Controller | Aims at | Speed |
|---|---|---|
| `loadcap cap 40` | 40% for the whole computer: jobs get what other programs leave | down at once, up by 10% a second |
| `loadcap cap 40 --jobs-only` | 40% for the jobs together | down at once, up by 10% a second |
| `loadcap fan quiet` | fans below a speed | half speed after 6 seconds over it, then a step slower every 12 seconds. A step faster after 30 seconds well below it, or a minute just under it |

**No job goes below a fifth of its time**, so a target may not be reached; `loadcap cap` says so. If the fans are still too fast after a minute at a fifth,
the newest job of the lowest priority is paused, then one more every minute. No job starts while they are too fast. The fan limit doesn't control the fans,
and is suspended after 30 minutes without readings.

### Tier 1: jobs started through loadcap

- **Slices:** in each 0.6 seconds the job runs for a part (75, 50, 35 or 20% under the fan limit) and is stopped for the rest.
- **Background priority** (macOS, `taskpolicy -b`): the first step of the fan limit, before slices. `cap 40` uses it only for what is never stopped. The coordinator
  remembers what it moved, and moves it back.
- **On Windows** there are no slices: the system limits the CPU rate of each job.

It reaches what the job started in other groups, but not a daemon that has detached itself.

### Background priority on Linux

There is none. An ordinary user may lower a process with `nice` or `SCHED_IDLE`, but not raise it again, so the job would stay slow after the target is
lifted. `ionice` and CPU affinity can be undone, but children that leave the job keep them. The nice value of autogroups has no effect in a systemd login
session. The way that is left is a cgroup backend ([#3](https://github.com/Ibrahem-al/loadcap/issues/3); what was tried:
[#37](https://github.com/Ibrahem-al/loadcap/pull/37)).

### Tier 2: the external cap file

While jobs are slowed for the whole computer, the coordinator writes [`run/external_cap.json`](configuration.md#runexternal_capjson), so that other tools can
slow down with them. `loadcap/external_cap.py` reads it and may be copied.

### Tier 3: children of coding-agent CLIs

Commands that Claude Code, Codex, Gemini CLI or Antigravity started outside the queue. Only while the fan limit or `loadcap cap 40` slows
jobs, with `cap 40` also for the 30 seconds after, not with `--jobs-only`:

- `throttle_agent_children` (on): those that used at least 15% of a core in the last 30 seconds move to background priority. macOS only, no signals.
- `throttle_agent_duty` (off; needs the first one): those that use more than two cores for 30 seconds are also sliced, never below half of the time.

Left alone: the agents themselves, shells, `git`, package managers, `ssh`, MCP and language servers, and for slices whatever has a terminal.

## Signal authority and the two signal gates

**Who sends signals:**

| Who | Which | To what |
|---|---|---|
| Coordinator, `_signal_job` (`core/guard.py`) | SIGTERM, SIGKILL | a job that you or the guard stop |
| Coordinator, `_throttle_signal` (`core/throttle.py`) | SIGSTOP, SIGCONT | jobs that are paused or slowed |
| `loadcap run` | those it gets | its command |
| `loadcap run` (`run_max_time.py`) | SIGTERM, SIGKILL | its command, at the end of its `--max-time` |
| The process beside it (`run_guard.py`) | SIGTERM, SIGKILL | the command of a killed `loadcap run` |
| The memory watcher (`job_memory.py`) | SIGSTOP, SIGKILL | a job above its `--max-ram` |
| [The watchdog](#the-watchdog) | SIGCONT | what a dead coordinator had stopped |
| `loadcap leftovers --stop` | SIGTERM, SIGKILL | what you agreed to end |
| `loadcap shutdown`, `uninstall` | SIGTERM, SIGKILL | the coordinator |

**The coordinator sends signals only from those two functions**, and only with authority (`_authority` in `core/jobs.py`). It has that over

- a process group that it started, or that `loadcap run` started and reported, and whose leader it has seen;
- a single process in which `client.py` runs, which reported itself.

A process number that somebody typed in or reported for another gives none. Then loadcap can only ask the session.

**Before each SIGTERM, SIGKILL and SIGSTOP** the pid and the birth (start time) of the process are compared, so a number that the system gave to another
process is never hit. Never signalled are pid 1, the coordinator, its parent and its own group. A job that is frozen gets SIGCONT after SIGTERM, so that it can clean up.

**Never stopped** (SIGSTOP), only slowed by priority or not at all:

- a training that you started by hand in a terminal: the shell would take the terminal back;
- what somebody else has stopped; loadcap doesn't continue it either;
- groups that another throttler lists (`LOADCAP_PEER_PIDS_CMD`).

## What survives a crash

| What ends | What happens |
|---|---|
| The coordinator, normally (`loadcap shutdown`) | Everything it had stopped goes on. Commands run on. A job that you paused is frozen again within seconds of the next start. |
| The coordinator, by a crash or `kill -9` | The same, through [the watchdog](#the-watchdog). A service starts it again. |
| `loadcap run` while the coordinator is away | The command runs on or ends as [above](#when-loadcap-run-is-killed). |
| The computer | Jobs are gone. A training is `needs_relaunch`, with its last checkpoint. History and settings are in the database; the last moments may be missing. |

While the coordinator is away, `loadcap run` tries to reach it again for about a minute. A waiting command keeps its place that long; then it runs without the
queue, or not at all with `--strict`. An end that couldn't be told is left in `run/endings-<port>/`, and the coordinator reads it at the next start.

After a restart, a job is taken up again only if its process still has exactly the birth on record. A Stop that you pressed is carried out; one that the guard
had begun is dropped if there is memory again. The memory limits go on without the coordinator. CPU limits do too on Linux where the kernel holds them;
elsewhere they pause until it is back.

### The watchdog

If the coordinator died while a job is stopped, nobody would continue it. So before it stops anything it starts a small `/bin/sh` that knows these processes
and waits on a pipe (`_watchdog_spawn` in `core/throttle.py`). When the pipe closes without a word, the watchdog continues what is stopped and takes back
background priority. **Without a running watchdog, nothing is stopped.** On Windows it is a small Python process.

## Sleep and wake

Before sleep the coordinator lifts all slowing and pauses the jobs. Plain commands are frozen; trainings get up to 20 seconds to save. On Linux the system
waits only 5 seconds unless `InhibitDelayMaxSec` says more. After waking, what sleep had paused goes on; what you had paused stays paused.
A Mac with its lid closed gets up by itself for some seconds many times a night. The jobs stay paused then, unless it stays up for a minute.

It needs the sleep helper on macOS, and `gdbus` and `systemd-inhibit` on Linux. Without them, and on Windows, jobs aren't paused before sleep, but the
coordinator notices the wake from the clock. After waking the timers start again, so nobody loses a lease because the computer slept.

## Leftovers

`loadcap leftovers` looks for what agents left running outside the queue; the coordinator only says which processes are its jobs.

**Listed** is a process of yours whose parent has ended, and that is a dev server, build watcher, headless browser, test run, type checker, MCP server, build
helper or language server that loadcap knows (`leftover_kinds.py`). **Not listed** are services, what is in an open terminal, tmux or screen, children of an
agent that still runs, loadcap's jobs, and unknown programs.

**`--stop` takes only the certain ones.** For that there must be proof that the agent has ended (`CLAUDE_PID`, another agent's variable and no such agent
running, or the closed pipe of an MCP server), and no doubt. Each of these is a doubt:

- it was started with `nohup`, or its output goes to a file or `/dev/null`;
- somebody is connected to its port, or it has a window;
- an agent is open in the same folder, above or below it;
- a script file runs it, or a program loadcap doesn't know would end with it;
- it is younger than 10 minutes, or any of this can't be read.

What is in doubt you end with its id. `--stop` asks first, then looks at everything again, sends SIGTERM and 8 seconds later SIGKILL. The exit code is 1 if
something still runs or has started again. What a loop, `nodemon` or a service starts again is listed apart, with whoever starts it: end that instead.

**It can be wrong:** a dev server that you started and `disown`ed in a terminal opened by an agent can look certain. And it misses the MCP servers that Codex
keeps for closed conversations, and what a loadcap job left behind.

**On Windows** (`leftovers_windows.py`) the same rules go by other signs:

- **Whose parent has ended.** Windows keeps the number of the parent after its end and gives numbers out again. A parent counts as ended if nothing has its
  number, or something younger than the child. If that can't be told, the process isn't listed.
- **Certain** are the end of Claude Code (`CLAUDE_PID`), a closed pipe, and for another agent that none of its kind runs, not even a newer one: the clock may have been set
  back. Where a program's output goes is read from its own open files; for a 32-bit program that can't be read, so it stays a "maybe".
- **Two doubts more:** a program that would end with it has an open window, such as an editor that a dev server opened. And it prints to a console of its own, as after `Start-Process`, which may be an open window. Windows has nothing like `nohup` that one could see afterward.
- **Not listed:** what prints to a console in which a shell still waits for you, and what runs as another user or was started as administrator, unless your terminal was too. An agent that runs in this way is a doubt for all the others.
- **`--stop` ends at once.** A program can't be asked first there. loadcap holds each process while it compares its start time, so that its number can't
  go to another program before it is ended. What the program has started in the meantime ends too.

## Windows

Experimental ([what works](faq.md#does-it-run-on-windows)). `system.py` has the functions that differ, `windows.py` their Windows form. The rest of the code
speaks of groups and signals there too.

- A job is a **Job Object** named after its first process. Nothing that the command starts can leave it, and it ends when `loadcap run` does.
- **Stop ends the job at once.** There is no SIGTERM, so nothing is cleaned up.
- **Pause** suspends each process of the job. While it is paused, a thread of the coordinator keeps looking (`_keep_paused`): Windows adds threads to a
  suspended program when work waits in its thread pool, and they would do it.
- **Keeping awake** (`awake.py`) is a power request of the process that needs it: of `loadcap run`, of `loadcap awake -- command`, or of a small Python process
  for `loadcap awake -m`. Windows takes it back when that process ends, however it ends. The coordinator has no part in it.
- What is missing is in `windows.UNSUPPORTED`: the fan limit, relaunch, shims and more. Each says so when you use it.

## Data storage

Everything is in `~/.loadcap`, which only you can open, or in `LOADCAP_HOME`, which keeps its rights if it was there before.
[The list of files](configuration.md#files-and-folders).

**`state.db`** is SQLite in WAL mode (`db.py`): sessions, jobs, leases, events, metrics, settings, learned sizes. New versions only add tables and columns.

- **Damaged:** it is renamed to `state.db.damaged-<date>`, and loadcap starts with an empty one.
- **Disk full:** loadcap goes on in a copy in memory (up to 256 MB) and writes it back within about 6 seconds once there is room. If the coordinator ends
  before that, the changes are lost.
- **Locked by another program** for more than 5 seconds: the same, until it lets go. `loadcap status` and `loadcap doctor` name that program.
- **Deleted by itself:** released leases after 30 days, learned sizes after 60 days without a run, resolved flags after 90 days. Jobs, sessions, events and
  metrics stay.

**`run/`** has what counts only while something runs:

| Path | What |
|---|---|
| `coordinator.pid` | the coordinator's process |
| `stopped` | you used `loadcap shutdown`, so the agents' hook doesn't start the coordinator |
| `sandbox-<port>/` | the [sandbox queue](#sandbox-queue) |
| `network` | Linux: which network the coordinator is in, locked while it runs. A command in another network knows by it that it is in a sandbox or container |
| `endings-<port>/` | how commands ended while the coordinator was away |
| `limits-<port>/` | changed memory limits of running jobs |
| `external_cap.json` | the [slowing, for other tools](#tier-2-the-external-cap-file) |

The database alone never gives the right to signal a process: pid and birth must match a process that runs.

## Security model in one paragraph

The API has no password. It listens on `127.0.0.1` only and refuses requests from web pages of others. **Every program and every user on the computer can use
it**; what only you may decide is in [`config.json`](configuration.md#the-file-configjson).
[What loadcap protects against, and what it doesn't](SECURITY_REVIEW.md) · [Report a problem](../SECURITY.md)
