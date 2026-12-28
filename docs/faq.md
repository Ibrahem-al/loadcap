# FAQ

### Does loadcap throttle applications it did not launch?

No, with one opt-in-by-setting exception described below. loadcap leases resources to, queues, slows,
freezes and stops only:

- commands started with `loadcap run`;
- commands the coordinator itself relaunched from a job's `resume_cmd`;
- training processes that use the loadcap training client, which reports its own pid.

It does not touch your browser, your editor, a build you started in another terminal, or any other
process. Admission counts their memory use (it looks at free RAM), but it never signals them. Only you can ask for
that: [`loadcap leftovers --stop`](architecture.md#leftovers) ends what agents left running, after a question.

The one exception is **Tier 3, children of coding-agent CLIs** (`_tier3_sync` in
`loadcap/core/throttle.py`). It only does anything while a CPU cap (`loadcap cap`) or the fan limit is
actively throttling. It looks at descendants of processes named `claude`, `claude-code`, `codex`,
`gemini` or `antigravity`, and skips the agents themselves, shells, `git`, package managers, `ssh`,
`sqlite3`, MCP and language servers.

- `throttle_agent_children` is **on by default**. It moves such a child that used at least 15 % of one
  core in the last 30 s to background priority with macOS `taskpolicy -b`, and undoes that when the cap
  is lifted. It sends no signals. On Linux it does nothing.
- `throttle_agent_duty` is **off by default**. If you turn it on, a child above 200 % CPU for at least
  30 s is also paused and continued in 2 s slices (never below 50 % of the time), unless it has an
  interactive terminal or something else has stopped it.

Turn Tier 3 off completely with `PUT /settings {"throttle_agent_children": false}`.

### Does it need root?

No. The service is a launchd user agent on macOS or a systemd user unit on Linux. The macOS helpers read
the power state and the fan sensors without privileges. loadcap only signals processes running as your
user, and only the ones listed above or ended by you with `loadcap leftovers --stop`.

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

The fan limit works where the kernel shows fan speeds under `/sys/class/hwmon`. Many desktop boards need their driver
loaded first (`sensors-detect` from lm-sensors finds it). The pump of a water cooler doesn't count as a fan if its label
says pump. Without readings a fan limit has no effect, and `loadcap fan` says so.

The thermal state comes from the CPU's own sensors, by how close one of them is to the critical temperature that it
reports. Many AMD chips report none; there the thermal state is unknown.

| Degrees below critical | Thermal state |
|---|---|
| more than 20 | `nominal` |
| 20 or less | `fair` |
| 10 or less | `serious` |
| 0, or above it | `critical` |

Jobs are paused [before the machine sleeps](#what-happens-to-my-job-when-the-laptop-sleeps) where systemd-logind runs and `gdbus`
(part of GLib) and `systemd-inhibit` are installed. `loadcap awake` uses `systemd-inhibit` instead of `caffeinate`.

macOS-only parts are disabled on Linux:

- **Background priority.** `taskpolicy` does not exist, so throttle level 1 does nothing and Tier 3
  background priority does nothing. Slowing is done by the slices alone
  ([why](architecture.md#background-priority-on-linux)).
- **GPU utilisation** is not reported (`gpu_pct` is null). GPU leases still count against
  `mac_gpu_slots`.
- **Memory footprint** of a job is measured with USS instead of the macOS footprint.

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
  blocked by loadcap being down. If the coordinator goes away while the command waits for its turn, `loadcap run`
  keeps trying for about a minute: after a restart it goes on waiting in the same place, otherwise it runs the
  command directly. The exit code is the command's own in every case. (Codex's default sandbox is no such case: `loadcap run` queues
  there too.)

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

loadcap uses `taskpolicy` itself on macOS for background priority. cgroups v2 would be a better backend
on Linux than signal slicing and is on the roadmap.

### It does not start, or `loadcap run` says "coordinator unavailable"

`loadcap run` runs the command anyway, without a lease. `loadcap start` says what is wrong:

- **"port 7777 is in use by something that is not a loadcap coordinator"**: stop that program, or move loadcap with
  `export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778` in your shell profile
  ([both, not only the port](configuration.md#another-port)).
- **"LOADCAP_PORT=... needs its own data folder"**: the same line fixes it.
- **"cannot write to loadcap's data folder"**: the disk is full or the folder is not yours.
- **"cannot be started from inside this agent's sandbox"**: start it in a terminal. `loadcap run` then queues inside the
  sandbox of Codex or Claude Code too; the other commands work in a terminal only
  ([details](agent-integration.md#codex-and-its-sandbox)).
- **"it stopped right after starting: ..."**: the line after it is the coordinator's own last message; the log is in
  `~/.loadcap/logs/coordinator.log`.

In a container, or in WSL without systemd, `loadcap init` installs no service and `loadcap run` starts the coordinator when
it is needed. On a server you reach by SSH, systemd ends your user services when you log out; `loginctl enable-linger` keeps
them.

### My command ended with exit code 122. Why?

It went over its [memory limit](agent-integration.md#a-hard-memory-limit): `--max-ram`, or `job_max_ram_gb` in `~/.loadcap/config.json`.
The message on stderr names the processes that used the most. Without either of the two there is no limit.

### Why did my command wait?

`loadcap run` waits while its lease is queued and says why on stderr, about every 30 seconds: its place in the queue,
what it needs, what is free and which job holds the rest. `loadcap status` shows active jobs and the
number of queued leases; the dashboard shows the queue with reasons. Give a lower `--ram` if the
estimate (yours, or the learned one) is too high, lower `ram_headroom_gb`, or wait for other jobs to finish. When no loadcap job is running and the reason says that waiting is unlikely
to help, other programs use the memory: close some of them.

### Why was my command refused?

It can never fit: it asks for more RAM than the machine has after the headroom, more cores than the
machine has, or more than one of your caps (`max_cpu_cores`, `max_ram_gb`, `mac_gpu_slots` 0).
`loadcap run` then exits with status 1 without running the command.

### What happens to my job when the laptop sleeps?

On macOS, with the helpers installed, and on Linux with systemd, loadcap asks running local jobs to pause before sleep (training
jobs save first, about 20 s are allowed) and resumes them on wake. Jobs you paused stay paused.

Linux gives them less time: logind lets the machine sleep after 5 s. If your jobs need longer to save, set
`InhibitDelayMaxSec=25` under `[Login]` in `/etc/systemd/logind.conf.d/loadcap.conf` and restart the machine.

### How do I see the dashboard of a computer I reach by SSH?

Forward the port, with the same number on both sides:

```sh
ssh -N -L 7777:127.0.0.1:7777 you@server
```

Then open `http://127.0.0.1:7777` in the browser on your own computer. The first number is the port on
your computer, the second the one on the server. They must be the same: loadcap only accepts requests
whose `Host` is `127.0.0.1:7777`, so `ssh -N -L 8080:127.0.0.1:7777 you@server` shows only
"forbidden: the coordinator only accepts local requests".

If 7777 is already in use on your computer, give the loadcap on the server
[another port](configuration.md#another-port) and forward that one.

The command opens the port on your own computer only, not on the network. Do not add `-g` or forward
to `0.0.0.0`: loadcap has no password.

### Is the API safe to expose on my network?

No, and it does not try to be: it has no authentication and binds `127.0.0.1` only. It refuses requests
with a foreign `Host` or `Origin` header and cross-site browser requests, so web pages cannot drive it,
but any program running on your machine can. Do not put it behind a proxy that forwards outside traffic
to it.
