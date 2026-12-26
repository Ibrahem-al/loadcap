# FAQ

### Does loadcap throttle applications it did not launch?

No, with one opt-in-by-setting exception described below. loadcap leases resources to, queues, slows,
freezes and stops only:

- commands started with `loadcap run`;
- commands the coordinator itself relaunched from a job's `resume_cmd`;
- training processes that use the loadcap training client, which reports its own pid.

It does not touch your browser, your editor, a build you started in another terminal, or any other
process. Admission counts their memory use (it looks at free RAM), but it never signals them.

The one exception is **Tier 3, children of coding-agent CLIs** (`_tier3_sync` in
`loadcap/core/throttle.py`). It only does anything while a CPU cap (`loadcap cap`) or the fan limit is
actively throttling. It looks at descendants of processes named `claude`, `claude-code`, `codex`,
`gemini` or `antigravity`, and skips the agents themselves, shells, `git`, package managers, `ssh`,
`sqlite3`, MCP and language servers.

- `throttle_agent_children` is **on by default**. It moves such a child that used at least 15 % of one
  core in the last 30 s to background priority with macOS `taskpolicy -b`, and undoes that when the cap
  is lifted. It sends no signals. On Linux it usually does nothing (see
  [Does it run on Linux?](#does-it-run-on-linux)).
- `throttle_agent_duty` is **off by default**. If you turn it on, a child above 200 % CPU for at least
  30 s is also paused and continued in 2 s slices (never below 50 % of the time), unless it has an
  interactive terminal or something else has stopped it.

Turn Tier 3 off completely with `PUT /settings {"throttle_agent_children": false}`.

### Does it need root?

No. The service is a launchd user agent on macOS or a systemd user unit on Linux. The macOS helpers read
the power state and the fan sensors without privileges. loadcap only signals processes running as your
user, and only the ones listed above.

### Does it send telemetry?

No. The coordinator makes no outbound network requests unless you configure a relay that you deploy
yourself (`public_site_url`), and then only to that relay: control documents for cloud jobs, progress
drains, and a snapshot when you press Publish. Running Kaggle jobs also calls the `kaggle` CLI. The
dashboard loads nothing from other sites.

### Does it run on Linux?

The core is meant to work on Linux: `loadcap run`, leases and admission against free RAM, the queue,
pause/resume/stop through process groups, CPU-cap slicing with SIGSTOP/SIGCONT, the swap/RAM guard
(psutil for swap, PSI from `/proc/pressure/memory` for memory pressure when the kernel has it), the CLI,
the dashboard, the training client and a systemd user service. It has been developed and tested mostly
on macOS, so expect rough edges on Linux.

macOS-only parts are disabled on Linux:

- **Sleep handling.** There is no sleep watcher, so jobs are not paused before suspend. A wake is still
  detected from the gap between the wall clock and the monotonic clock. `loadcap awake` uses
  `systemd-inhibit` instead of `caffeinate`.
- **Fan limit.** There are no fan readings. Setting a fan limit has no effect (the CLI says so), and the
  dashboard shows the limit as having no readings.
- **GPU utilisation** is not reported (`gpu_pct` is null). GPU leases still count against
  `mac_gpu_slots`.
- **Memory footprint** of a job is measured with USS instead of the macOS footprint.

**Background priority** (throttle level 1) usually has no Linux equivalent, and the CPU cap then works by
the slices alone. An unprivileged user cannot undo `nice` or `SCHED_IDLE`, so loadcap does not use them.
It uses the session's autogroup, which the kernel ignores wherever systemd (or a container) has put
processes in a CPU cgroup, as in a login session on Ubuntu 22.04 and 24.04 (tested on GitHub's runners). It
works where processes are in the root CPU cgroup. Details: [architecture.md](architecture.md#background-priority-on-linux).

**WSL2** has not been tested. It runs a Linux kernel, so the Linux notes above apply, but we have not run
loadcap or its tests there, and do not know whether background priority has an effect (it depends on
`kernel.sched_autogroup_enabled` and on whether systemd or anything else has enabled the `cpu` cgroup
controller).

Linux support is early; see [ROADMAP.md](ROADMAP.md) for the planned Linux backends.

### Does it run on Windows?

No. It relies on POSIX process groups and signals. Windows support (for example with Job Objects) is on
the roadmap but not started.

### What happens if the coordinator crashes?

- **Jobs keep running.** Commands it launched run in their own process groups, and the services are set
  up so that stopping or restarting the coordinator does not kill them (`AbandonProcessGroup` for
  launchd, `KillMode=process` for systemd).
- **Nothing stays stopped.** While the coordinator has anything frozen, sliced or at background
  priority, a small `/bin/sh` watchdog holds a pipe to it. If the coordinator dies without retiring the
  watchdog, the watchdog sends SIGCONT to exactly the processes that were stopped at that moment
  (checked by pid and start time) and restores their priority. A paused (frozen) job therefore runs
  again after a crash.
- **It comes back.** launchd (`KeepAlive`) or systemd (`Restart=always`) restarts it. On startup it
  re-adopts process groups and training-client pids whose pid and start time still match the database,
  gives sessions a fresh heartbeat window, and continues from `state.db`.
- **A `loadcap run` that cannot reach the coordinator** runs the command directly, so a build is never
  blocked by loadcap being down.

On a normal stop (`loadcap shutdown`, SIGTERM) the coordinator continues everything it stopped and
restores priorities before it exits.

### How is this different from `nice`, `taskpolicy` or cgroups?

Those set how the kernel schedules processes you point them at. loadcap works one level up:

- **Admission.** Before a command starts, loadcap checks whether it fits (cores, RAM minus a headroom,
  GPU slots, your caps) and queues it if it does not. `nice` lowers priority but still lets five builds
  start at once and push the machine into swap.
- **Memory protection.** The guard watches swap growth, free RAM and memory pressure and stops the
  least important job before the machine starts swapping. Priority tools do not free memory.
- **Coordination across tools.** Several agents and scripts share one view of the machine and one queue,
  ordered by priority and age.
- **Pause, resume and checkpoints.** Jobs can be frozen, stopped with their memory freed and relaunched,
  and training jobs save and restore their exact state.
- **Live caps.** `loadcap cap 30` holds the CPU use of loadcap jobs near a target; `loadcap fan quiet`
  slows them to keep the fans down (macOS).

loadcap uses `taskpolicy` itself on macOS for background priority (on Linux, where possible, the session
autogroup). cgroups v2 would be a better backend on Linux than signal slicing and is on the roadmap.

### Why did my command wait?

`loadcap run` waits while its lease is queued and says why on stderr, for example
`queued (would leave 2.9 GB free, under the 8 GB headroom)`. `loadcap status` shows active jobs and the
number of queued leases; the dashboard shows the queue with reasons. Lower your `--ram` estimate if it was
too high, lower `ram_headroom_gb`, or wait for other jobs to finish.

### Why was my command refused?

It can never fit: it asks for more RAM than the machine has after the headroom, more cores than the
machine has, or more than one of your caps (`max_cpu_cores`, `max_ram_gb`, `mac_gpu_slots` 0).
`loadcap run` then exits with status 1 without running the command.

### What happens to my job when the laptop sleeps?

On macOS, with the helpers installed, loadcap asks running local jobs to pause before sleep (training
jobs save first, about 20 s are allowed) and resumes them on wake. Jobs you paused stay paused.

### Is the API safe to expose on my network?

No, and it does not try to be: it has no authentication and binds `127.0.0.1` only. It refuses requests
with a foreign `Host` or `Origin` header and cross-site browser requests, so web pages cannot drive it,
but any program running on your machine can. Do not put it behind a proxy that forwards outside traffic
to it.
