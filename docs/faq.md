# FAQ

### Does loadcap throttle applications it did not launch?

On macOS, an active CPU cap or fan limit can lower the priority of busy agent child processes by default.
The queue and per-job controls apply to these jobs:

- commands started with `loadcap run`;
- commands the coordinator itself relaunched from a job's `resume_cmd`;
- training processes that use the loadcap training client, which reports its own pid.

Other apps count toward memory use because loadcap checks free RAM. Only you can have it end one of them:
[`loadcap leftovers --stop`](architecture.md#leftovers) ends what agents left running, after a question.

The **Tier 3** setting for agent child processes (`_tier3_sync` in `loadcap/core/throttle.py`)
applies only while a CPU cap or fan limit is slowing jobs.
It looks at descendants of processes named `claude`, `claude-code`, `codex`,
`gemini` or `antigravity`, and skips the agents themselves, shells, `git`, package managers, `ssh`,
`sqlite3`, MCP and language servers.

- `throttle_agent_children` is **on by default**. It moves such a child that used at least 15 % of one
  core in the last 30 s to background priority with macOS `taskpolicy -b`, and undoes that when the cap
  is lifted. It sends no signals. On Linux it does nothing.
- `throttle_agent_duty` is **off by default**. If you turn it on, a child using at least 200 % CPU for at least
  30 s is also paused and continued in 2 s slices (never below 50 % of the time), unless it has an
  interactive terminal or something else has stopped it.

Turn Tier 3 off completely with `PUT /settings {"throttle_agent_children": false}`.

### Does it need root?

No. The service is a launchd user agent on macOS or a systemd user unit on Linux. The macOS helpers read
the power state and the fan sensors without privileges. loadcap only signals processes running as your
user, and only the ones listed above or ended by you with `loadcap leftovers --stop`.

### How do I stop loadcap from starting at login?

Run `loadcap uninstall` on the default instance. It removes the login service and stops the
coordinator. The CLI, history, settings and agent rules stay in place. Use `--purge` only to delete local data.

A later `loadcap run` in a regular terminal can start the coordinator again on demand.
Use `loadcap shutdown` to stop that instance, or `loadcap init` to restore the login service.

### Why is my fan still loud after `loadcap fan quiet`?

loadcap slows jobs when the fastest fan stays above 2,000 RPM for six seconds.
The system controls fan speed. Other programs can still keep the machine busy.

Run `loadcap status` and check again after a few seconds.

- **`Fans: n/a` and `status=no_readings`** mean loadcap has no usable reading. On Linux that is a
  machine whose fans [the kernel does not show](#does-it-run-on-linux). On a Mac with fans, check for `~/.loadcap/bin/fanwatch`. If it is missing, install the
  Xcode Command Line Tools and rerun `loadcap init` to build it. This also installs the login service.
  [Isolated instances](configuration.md#another-port) skip fan monitoring by default.
- **`level=0`** means the fan limit is not slowing jobs. A higher level means it is.
  `loadcap fan full` turns the limit off.

### Does it send telemetry?

No. The coordinator makes no outbound network requests unless you configure a relay that you deploy
yourself (`public_site_url`), and then only to that relay: control documents for cloud jobs, progress
drains, and a snapshot when you press Publish. Running Kaggle jobs also calls the `kaggle` CLI. The
dashboard loads nothing from other sites.

### Does it run on Linux?

Linux supports `loadcap run`, leases and admission against free RAM, the queue,
pause/resume/stop through process groups, CPU-cap slicing with SIGSTOP/SIGCONT, the swap/RAM guard
(psutil for swap, PSI from `/proc/pressure/memory` for memory pressure when the kernel has it), the CLI,
the dashboard, the training client and a systemd user service.

The fan limit works where the kernel shows fan speeds under `/sys/class/hwmon`. Many desktop boards need their driver
loaded first (`sensors-detect` from lm-sensors finds it). The pump of a water cooler doesn't count as a fan if its label
says pump. Without readings a fan limit has no effect. `loadcap fan quiet` warns you when you set it.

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

Yes, but that is new and **experimental**. It is tested on GitHub's Windows Server runners with Python 3.9 and 3.12, with
short commands; nobody has worked with it for long yet. Install it with pipx or uv, then run `loadcap init`.

What works:

- **`loadcap run`**: the queue, CPU and RAM leases, the caps, the exit code, input and output, and Ctrl-C. Programs that are
  `.cmd` or `.bat` files, such as npm, are found and started; their arguments arrive unchanged.
- **The whole process tree belongs to the job** (a Windows Job Object): CPU and memory are read for all of it, and Stop and
  Cancel end all of it.
- **Pause and Resume**: every process of the job is suspended, and continues where it was.
- **The CPU cap** (`loadcap cap 50`): Windows itself holds each job to its share of the machine. The cap applies to the
  commands behind `loadcap run`, and never to other programs.
- `loadcap status`, `start`, `shutdown`, the dashboard, the MCP server and agent rules.
- **Start at login**: `loadcap init` adds an entry under Settings > Apps > Startup, without administrator rights.

What is different from macOS and Linux:

- **A command's processes end with it.** Whatever it leaves running in the background is ended when the command exits, and
  so is everything when `loadcap run` itself is killed.
  - Visual C++ and MSBuild leave helpers running that other builds use too. So each command gets helpers of its own
    (`_MSPDBSRV_ENDPOINT_`, and `MSBUILDDISABLENODEREUSE=1`; what you have set yourself counts). A C# build may start its
    compiler server again and take a few seconds longer.
  - Not tried: a build with `sccache` may fail when the job that started its server ends. Start the server outside loadcap
    first (`sccache --start-server`), or set `SCCACHE_IGNORE_SERVER_IO_ERROR=1`. An idle Gradle daemon that two jobs use could
    end the same way; `--no-daemon` avoids it.
- **Stop ends a job at once**, with exit code 143. Windows has no signal that asks a program to save and quit first. The
  memory guard stops a job the same way.
- **The memory guard looks at free RAM and memory pressure, not at swap**, because Windows always uses its page file a
  little. `guard_mode: strict` is refused. The guard has not been tried under real memory pressure on Windows yet.
- If Windows does not allow a Job Object for a command, the command still runs, and `loadcap run` says that it cannot be
  stopped, paused or limited.
- `loadcap shutdown` lets paused jobs run on, and they are paused again when the coordinator is back, as after a crash.
- The coordinator is not restarted by the system if it crashes; the next `loadcap run` starts it.
- A command that you start as administrator can only be paused or stopped by a coordinator that runs as administrator too.
- If the coordinator is started from a program that ends everything it has started (some agents and CI runners do), it ends
  with that program. Starting at login avoids this.

What does not work yet. Each of these is refused with a message, except where noted:

- the hook that wraps heavy commands for Codex and Claude Code (`loadcap agents install --codex --hooks`),
- the memory limit (`--max-ram`) and `loadcap leftovers`,
- `loadcap awake`, the fan limit, and starting a job again from the coordinator (`LOADCAP_ALLOW_RELAUNCH`),
- the training client (`loadcap.client`),
- `loadcap run` inside an agent's sandbox that blocks `127.0.0.1`: the command runs without the queue, and says so,
- pausing jobs before sleep, slowing agent processes that are not behind `loadcap run`, and GPU utilisation: these do not
  happen, without a message.

`loadcap init` does not ask about agents there. Choose [the install command for your agent](../README.md#how-agents-use-it).

### What happens if the coordinator crashes?

- **Jobs keep running.** Commands it launched run in their own process groups, and the services are set
  up so that stopping or restarting the coordinator does not kill them (`AbandonProcessGroup` for
  launchd, `KillMode=process` for systemd).
- **Nothing stays stopped.** While the coordinator has anything frozen, sliced or at background
  priority, a small `/bin/sh` watchdog holds a pipe to it. If the coordinator dies without retiring the
  watchdog, the watchdog sends SIGCONT to exactly the processes that were stopped at that moment
  (checked by pid and start time) and restores their priority. A paused (frozen) job therefore runs
  again after a crash.
- **Restart.** If you installed the service, launchd or systemd restarts it. Otherwise use `loadcap start`. On startup it
  re-adopts process groups and training-client pids whose pid and start time still match the database,
  gives sessions a fresh heartbeat window, and continues from `state.db`.
- **Finished commands keep their result.** If a command ends during the outage, the history shows how once the
  coordinator is back. From an agent's sandbox it can't, and the history says “Result unknown”: check the output.
  loadcap never runs such a command again.
- **New commands** run directly if `loadcap run` cannot reach or start the coordinator.
  **Queued commands** keep their place if it comes back within about a minute. Otherwise they run
  outside the queue. The same applies in [Codex’s sandbox](agent-integration.md#codex-and-its-sandbox).
  With [`--strict`](agent-integration.md#never-without-the-queue---strict) they don't run at all.

On a normal stop (`loadcap shutdown`, SIGTERM) the coordinator continues everything it stopped and
restores priorities before it exits.

### Why not `make -j4`, `nice`, `systemd-run`, GNU parallel or a semaphore?

Often one of them is enough. Take loadcap when builds of different sizes come from several agents or terminals that don't know
of each other, and you want the next one to wait instead of being slowed or killed.

| Tool | Enough when | What it leaves open |
|---|---|---|
| `make -j4`, `cargo -j4` | one build at a time is too much | Three agents start three of them: 12 workers, and nobody adds up the memory. |
| `nice` | the machine is slow, but has memory to spare | Every build still starts at once. |
| `systemd-run --user --scope --slice=builds.slice make`, with `MemoryMax=` set on the slice (Linux) | the desktop has to survive, whatever a build does. This is a real limit; loadcap's `--cpu` and `--ram` are only estimates | Nothing waits: over the limit the kernel ends processes in the slice. |
| `parallel --memfree 4G`, `--memsuspend 4G` | one command starts all the jobs | It watches the free memory, but starts and holds only the jobs of its own list, not those of another agent. |
| `sem --fg --id build -j 2` | all jobs are about the same size | It counts jobs, not cores or memory. |

They combine well: `loadcap run -- make -j4`, or loadcap for the turns and a slice for the limit. `loadcap run --max-ram 8`
ends one command that takes more than 8 GB. The commands in the table come from the tools' own manuals; we didn't measure them against loadcap.

### How is this different from `nice`, `taskpolicy` or cgroups?

Those set how the kernel schedules processes you point them at. loadcap works one level up:

- **Admission.** Before a command starts, loadcap checks whether it fits (cores, RAM minus a headroom,
  GPU slots, your caps) and queues it if it does not. `nice` lowers priority but still lets five builds
  start at once and push the machine into swap.
- **Memory pressure.** The guard checks free RAM, memory pressure and swap growth. It can stop a
  low-priority job to free memory. [Swap can still grow](benchmark.md#what-this-shows-and-what-it-does-not).
- **Coordination across tools.** Several agents and scripts share one view of the machine and one queue,
  ordered by priority and age.
- **Pause, resume and checkpoints.** Jobs can be frozen, stopped with their memory freed and relaunched,
  and training jobs save and restore their exact state.
- **Live caps.** `loadcap cap 30` holds the CPU use of loadcap jobs near a target; `loadcap fan quiet`
  slows them to keep the fans down (macOS, and Linux where the kernel shows the fans).

loadcap uses `taskpolicy` itself on macOS for background priority. cgroups v2 would be a better backend
on Linux than signal slicing and is on the roadmap.

### `loadcap: command not found`

- **Installed with pipx or uv**: run `pipx ensurepath` or `uv tool update-shell`, then open a new terminal.
- **Installed from a clone**: run `source .venv/bin/activate` in its folder first, in every new terminal.
- **pipx says "requires a different Python"**: loadcap needs 3.9 or newer. Name one with `pipx install --python python3.12 ...`,
  or use `uv tool install --python 3.12 git+https://github.com/Ibrahem-al/loadcap`, which fetches Python if it is missing.
- **Only the agent can't find it**: start the agent from a terminal where `loadcap --version` works.

### It does not start, or `loadcap run` says "coordinator unavailable"

By default the command runs without a lease. With `--strict` it stays unstarted (exit 69).
Run `loadcap start` to see why the coordinator is unavailable.

- **"port 7777 is in use by something that is not a loadcap coordinator"**: stop that program, or move loadcap with
  `export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778` in your shell profile
  ([both, not only the port](configuration.md#another-port)).
- **"LOADCAP_PORT=... needs its own data folder"**: the same line fixes it.
- **"cannot write to loadcap's data folder"**: the disk is full or the folder is not yours.
- **"cannot be started from inside this agent's sandbox"**: start it in a terminal. `loadcap run` then queues inside the
  sandbox of Codex or Claude Code too, and `loadcap status` gives a short view; the other commands work
  in a terminal only ([details](agent-integration.md#codex-and-its-sandbox)).
- **"it stopped right after starting: ..."**: the text after the colon is the coordinator's own last message; the log is in
  `~/.loadcap/logs/coordinator.log`.

In a container, or in WSL without systemd, `loadcap init` installs no service and `loadcap run` starts the coordinator when
it is needed. On a server you reach by SSH, systemd ends your user services when you log out; `loginctl enable-linger` keeps
them.

### My command ended with exit code 122, 75 or 69. Why?

loadcap ended it at its memory limit (122), gave up waiting (75) or did not run it without the queue or the memory limit
you asked for (69). The message on stderr says which. [How a run can end](agent-integration.md#how-a-run-can-end) lists every case.

### My agent's builds don't show up in the queue

Run `loadcap doctor`. It tries the queue and each agent's hook, and says what is missing. The usual reasons: Codex has not
been told to trust the hook (it skips it without a message), the session was open before the rules or the hook were
installed, or the command is not one that the [hook recognizes](agent-integration.md#what-counts-as-heavy).

### Why did my command wait?

`loadcap run` reports your place in the queue, available resources and which jobs hold the rest on
stderr about every 30 seconds. Check `loadcap status` or the dashboard. Press Ctrl-C to leave the queue
without starting the command. Retry with a smaller `--ram` only if the estimate was too high. If no
loadcap job is running and waiting is unlikely to help, close other programs to free memory.

### Why was my command refused?

It can never fit: it asks for more RAM than the machine has after the headroom, more cores than the
machine has, or more than one of your caps (`max_cpu_cores`, `max_ram_gb`, `mac_gpu_slots` 0).
`loadcap run` then exits with status 1 without running the command.

### What happens to my job when the laptop sleeps?

On macOS, with the helpers installed, and on Linux with systemd, loadcap asks running local jobs to pause before sleep (training
jobs save first, about 20 s are allowed) and resumes them on wake. Jobs you paused stay paused.

Linux gives them less time: logind lets the machine sleep after 5 s. If your jobs need longer to save, set
`InhibitDelayMaxSec=25` under `[Login]` in `/etc/systemd/logind.conf.d/loadcap.conf` and restart the machine.

To keep a Mac or Linux machine from going to sleep by itself, use `loadcap awake`: `loadcap awake -- <command>` while the command runs,
`loadcap awake -m 90` for 90 minutes (60 without `-m`). `loadcap awake --status` shows the minutes left, `--off` ends it.

### How do I see the dashboard of a computer I reach by SSH?

Forward the port, with the same number on both sides:

```sh
ssh -N -L 7777:127.0.0.1:7777 you@server
```

Then open `http://127.0.0.1:7777` in the browser on your own computer. The first number is the port on
your computer, the second the one on the server. They must be the same: loadcap only accepts requests
whose `Host` names the coordinator port on `127.0.0.1` or `localhost`, so `ssh -N -L 8080:127.0.0.1:7777 you@server` shows only
"forbidden: the coordinator only accepts local requests".

If 7777 is already in use on your computer, give the loadcap on the server
[another port](configuration.md#another-port) and forward that one.

The command opens the port on your own computer only, not on the network. Do not add `-g` or forward
to `0.0.0.0`: loadcap has no password.

### Can several people use loadcap on one Mac or server?

Several agents of one account: yes, that is what it is for. Several accounts: no. There is one port for the whole computer and no
password, and loadcap doesn't check which account asks. Anybody with an account there can see and cancel the jobs. Everyone can have
a loadcap of their own ([another port and folder](configuration.md#another-port)), but those don't share a queue. For a build machine, let one
account run all the builds.

### Is the API safe to expose on my network?

No, and it does not try to be: it has no authentication and binds `127.0.0.1` only. It refuses requests
with a foreign `Host` or `Origin` header and cross-site browser requests, so web pages cannot drive it,
but any program running on your machine can. Do not put it behind a proxy that forwards outside traffic
to it.
