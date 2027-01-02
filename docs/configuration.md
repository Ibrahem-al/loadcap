# Configure loadcap: environment variables, settings and files

You rarely need this page: `loadcap limits`, `loadcap cap` and `loadcap fan` set most of it. For examples by problem, see
[When several coding agents slow down your computer](control.md).

- [Settings](#settings): limits and behaviour, changed while loadcap runs
- [Limits by situation](#limits-by-situation): while you use the computer, on battery, by the clock
- [`config.json`](#the-file-configjson): what only you may decide, such as a lock on your limits
- [Environment variables](#environment-variables): port, folder, switches
- [Files and folders](#files-and-folders)

## Settings

Where a command sets it, the last column has an example. The others you set with

```bash
curl -X PUT http://127.0.0.1:7777/settings -H 'Content-Type: application/json' -d '{"throttle_agent_children": false}'
```

`loadcap limits --all` shows the limits in force, [`GET /settings`](API.md#settings) every setting.

| Setting | Default | Type and range | Meaning |
|---|---|---|---|
| `backends` | `{"mac": true, "colab": true, "kaggle": true}` | an object with `true` or `false` for `mac`, `colab` or `kaggle` | Where new jobs may start. `mac` means this computer, also on Linux and Windows. |
| `ram_headroom_gb` | 15% of the memory, from 1.5 to 8 (8 GB machine: 1.5, 16 GB: 2.4, 32 GB: 4.8, 64 GB and up: 8); 40% of it below 4 GB | a number from 0 to 100000 | Memory that stays free: a job starts only if it leaves this much ([one exception](architecture.md#a-job-that-fits-only-without-the-headroom)), and below it the memory guard stops jobs. `loadcap limits --keep-ram 16`, `auto` for the default. |
| `guard_mode` | `"growth"` | `growth` or `strict` | When the [memory guard](architecture.md#the-swapram-guard) stops running jobs, one after the other, and starts no new ones, because of swap. `growth`: swap grows by more than `swap_growth_mb` while memory is short. `strict`: any swap in use, also with plenty of memory free (refused on Windows). |
| `swap_growth_mb` | `64` | a number from 0 to 100000000 | See `guard_mode`. Not used on Windows. |
| `pause_cloud_on_sleep` | `false` | `true` or `false` | Also pause cloud jobs when this computer sleeps. |
| `keep_warm_minutes` | `20` | a number from 0 to 525600 (0 = release at once) | How long a paused Colab job keeps its runtime before it saves and releases it. |
| `stall_steps` | `500` | a number from 0 to 1000000000 (0 = off) | A training metric with no new best for this many steps is marked as stalled. |
| `public_site_url` | `""` | an `https://` address (or empty) | The address of your [relay](relay.md). Empty: no relay, and nothing can be published. |
| `wake_grace_s` | `180` | a number from 0 to 86400 | Seconds after a wake in which no job loses its place because its session is silent. |
| `mac_gpu_slots` | `1` | a whole number from 0 to 1000 (0 = none) | Local jobs with `--gpu` at once. It doesn't tell a job which card is free: for that, [use a slot](run.md#graphics-cards). |
| `fan_limit` | `"full"` | `quiet`, `balanced`, `full` or `custom` | Slows jobs to keep the fans under 2000 RPM (`quiet`), 3500 (`balanced`) or `fan_max_rpm` (`custom`); `full` is no limit. `loadcap fan quiet`. It [needs fan readings](faq.md#why-is-my-fan-still-loud-after-loadcap-fan-quiet). |
| `fan_max_rpm` | `3000` | a whole number from 1500 to 7000 | The limit for `custom`, at least 300 RPM above the fans' slowest speed. `loadcap fan 2800` or `loadcap fan 2800rpm` sets both. |
| `max_cpu_cores` | `0` | a whole number from 0 to 10000 (0 = no cap) | Cores that all jobs together may ask for. `loadcap limits --cpu 12`, or `--keep-cpu 4` for all but 4. It also tells some tools [how many workers to start](run.md#workers-inside-a-command). |
| `max_ram_gb` | `0` | a number from 0 to 100000 (0 = no cap) | Memory that all jobs together may ask for. `loadcap limits --ram 40GB` |
| `max_mac_jobs` | `0` | a whole number from 0 to 10000 (0 = no cap) | Local jobs at once. `loadcap limits --jobs 3` |
| `keep_disk_gb` | `0` | a number from 0 to 100000 (0 = off) | New jobs wait while [less disk space](run.md#free-disk-space) is free. `loadcap limits --keep-disk 10` |
| `start_below_pct` | `0` | `0` (off) or a whole number from 10 to 95 | New jobs wait while other programs use more than this percentage of the CPU, but [not for ever](run.md#while-other-programs-keep-the-computer-busy). `loadcap limits --start-below 70` |
| `limit_rules` | `{}` | an object, see [Limits by situation](#limits-by-situation) | Lower limits while a situation lasts. `loadcap limits when active 50%` |
| `cpu_cap_pct` | `0` | `0` (off) or a whole number from 10 to 95 | Slows jobs while the whole computer uses more than this percentage of its CPU. `loadcap cap 50` |
| `jobs_cap_pct` | `0` | `0` (off) or a whole number from 10 to 95 | Slows jobs when they together use more than this percentage, whatever other programs use. `loadcap cap 50 --jobs-only`. Setting this or `cpu_cap_pct` switches the other off. |
| `throttle_agent_children` | `true` | `true` or `false` | While `cpu_cap_pct` or the fan limit slows jobs, busy commands of coding agents outside the queue [go to background priority](faq.md#does-loadcap-throttle-applications-it-did-not-launch). macOS only. |
| `throttle_agent_duty` | `false` | `true` or `false` | Also stops such commands for moments, up to half of the time, when one uses more than 2 cores for 30 seconds. |
| `learn_sizes` | `true` | `true` or `false` | Size a `loadcap run` without `--cpu` or `--ram` by [what the command used before](run.md#sizes-learned-from-earlier-runs). `loadcap sizes off` |
| `take_turns` | `true` | `true` or `false` | <a id="who-is-next"></a>Within a priority, [agents take turns](architecture.md#held-back-taking-turns). `false`: the oldest job is next. `loadcap limits --turns off` |
| `slots` | `{}` | an object, merged by name | How many jobs may hold a [slot](run.md#things-only-one-job-may-use---slot) at once, such as `{"simulator": {"places": 2}}`; `null` removes a name. `loadcap slots set simulator 2` |
| `publish_pre_2026_11_30` | `false` | `true` or `false` | Include records from versions before 30 November 2026 in the public snapshot. They were stored without a mark for what is private: look at them first. |

`loadcap limits 50%` sets `max_cpu_cores`, `max_ram_gb` and `jobs_cap_pct` to half of what this computer has.

A stored value that isn't allowed counts as the default, and `loadcap doctor` shows it. One that is too large counts as the largest allowed.

### Limits by situation

```bash
loadcap limits when active 50%
loadcap limits when active --cpu 6 --ram 16GB
loadcap limits when battery --jobs 1
loadcap limits when 09:00-18:00 --cpu 8
loadcap limits when active off
```

On the command line you can omit `:00` at either end. For example, `9-18` means `09:00-18:00` and `9:30-18` means `09:30-18:00`.
Hours can also use `am`/`pm`: `9am-5pm` and `"9 am-5 pm"` mean `09:00-17:00` (`12am` is midnight and `12pm` is noon), and the other end may be an unambiguous 24-hour time such as `17:30`, while a bare hour from `1` to `12` without `am`/`pm` (as in `5-9pm` or `9am-5`) is refused rather than guessed.
Use `loadcap limits when 9-18 off` to remove the same rule.

| Situation | In force while | Where loadcap can't tell |
|---|---|---|
| `active` | the keyboard or mouse was used in the last 5 minutes | Linux desktops that don't report idle time to logind |
| `battery` | the computer runs on battery | |
| `22:00-07:00` | local time, also over midnight | |

- **A rule can only lower a limit:** the smallest one in force counts. For more at night than by day, limit the day.
- **`--cpu`, `--ram` and `--jobs`** make new jobs wait; running ones go on. **`--cap`** (also part of `50%`) slows the jobs that run.
- **A job too big for a rule waits** until the situation is over, and smaller ones may pass it. A job too big for a limit without `when`
  is refused, also when it waits already.
- Two commands for the same situation add up. At most 12 rules.
- Keyboard and power changes count after 20 to 30 seconds.
- A rule whose situation can't be known is skipped, and `loadcap limits` says so.

`loadcap limits reset` takes off all rules and every other limit for all jobs together, but not the fan limit (`loadcap fan full`) or the limit of a single job.

In `PUT /settings` rules are merged; `null` removes a rule: `{"limit_rules": {"active": {"max_cpu_cores": 6}, "battery": null}}`.

## The file `config.json`

`~/.loadcap/config.json` (on Windows `C:\Users\YOU\.loadcap\config.json`) has what only you may decide; the API can't change it. It is one JSON object. Create it if you don't have one.
If you do, **add the key to it**: replacing the file drops what was in there, also a lock.

```json
{
  "limits_locked": true,
  "job_max_ram_gb": 8
}
```

| Key | Default | What it does | A change counts |
|---|---|---|---|
| [`limits_locked`](#lock-your-limits-limits_locked) | `false` | limits can only be made stricter | after a restart |
| [`job_max_cpu_cores`](#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb) | none | holds every `loadcap run` to this many cores | at once, for new runs |
| [`job_max_ram_gb`](#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb) | none | ends a `loadcap run` that uses more | at once, for new runs |
| [`job_max_minutes`](#a-time-limit-for-every-run-job_max_minutes) | none | ends a `loadcap run` that still runs after this time | at once, for new runs |
| [`job_nice`](#low-priority-for-every-run-job_nice) | `0` | runs every `loadcap run` at a lower priority, `1` to `19` | at once, for new runs |
| [`sandbox_queue`](#commands-in-an-agents-sandbox-sandbox_queue) | `true` | `false`: no queue from inside an agent's sandbox | after a restart |
| [`allow_relaunch`](#relaunch-allow_relaunch) | `false` | Resume may start an ended job again | after a restart |
| [`relay_url`](relay.md#configuring-loadcap) | unset | The new address of your relay, when it moves | after a restart |

To restart: `loadcap shutdown`, then `loadcap start`. `loadcap doctor` says when something in the file can't be used.

### Lock your limits (`limits_locked`)

Without it any program on this computer can take your limits off, also a coding agent. With it, only stricter limits are accepted:

```console
$ loadcap limits --cpu off
loadcap: max_cpu_cores: not changed. Your limits are locked, so they can only be made stricter. Only the user may unlock them: set "limits_locked" to false in /home/me/.loadcap/config.json, then run loadcap shutdown and loadcap start
```

- It covers the limits for all jobs, the rules, the fan limit, what stays free, the slots, the limit of a running job, and the settings
  `guard_mode`, `swap_growth_mb`, `mac_gpu_slots`, `backends` and `throttle_agent_...`. Priorities, pause, stop and `--turns` work as before.
- For a single run, `--max-cpu` and `--max-ram` can't be `0` or more than your `job_max_cpu_cores` and `job_max_ram_gb`, but a larger `--cpu` or `--ram`
  still raises them. Nor can `--max-time` be more than your `job_max_minutes`.
- What anybody makes stricter, you can only take back after you have removed the lock.
- If the file is broken but names `limits_locked`, or can't be read, the limits are locked. `loadcap limits` says why.

**It is no protection against a program with all of your rights:** that can edit the file, or start heavy work without loadcap. It holds
against mistakes, and against an agent in a sandbox that can't write to `~/.loadcap`. The totals count what jobs ask for: a job that
asks for 1 core and uses 8 is only held back by [a limit for every run](#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb) or a live CPU target.

<a id="a-cpu-limit-for-every-run-job_max_cpu_cores"></a><a id="a-memory-limit-for-every-run-job_max_ram_gb"></a>

### A limit for every run (`job_max_cpu_cores`, `job_max_ram_gb`)

They count for every `loadcap run`, also those your agents and the hook start. A command that uses more cores [is slowed](run.md#a-cpu-limit), one that uses
more memory [is ended](run.md#a-hard-memory-limit) with exit code 122.

- `--max-cpu 6` and `--max-ram 12` set another limit for one run, `0` none.
- A command with a `--cpu` or `--ram` above the limit may use that much.
- Where nobody can hold the limit, the command runs without it, and a line says so.
- `0`, `false` or `null` is no limit. With any other value that isn't a positive number **no command starts**.

### A time limit for every run (`job_max_minutes`)

With `"job_max_minutes": 40`, a command that still runs 40 minutes after its start [is ended](run.md#a-time-limit) with exit code 124, and its place is free
again. The time in the queue doesn't count. So a test that hangs doesn't hold up the other agents until somebody looks.

- Take clearly more than your longest build needs, also on a busy computer. It counts for all you start with `loadcap run`, a training or a server too.
- `--max-time 2h` sets another limit for one run, `0` none.
- `0`, `false` or `null` is no limit. With any other value that isn't a positive number **no command starts**.

### Low priority for every run (`job_nice`)

With `"job_nice": 10`, everything that a `loadcap run` starts gets the priority that `nice -n 10` gives. When the cores are all busy, the system then serves
other programs first: your editor, your browser and the agents. A job that has the computer to itself is as fast as before.

- For one command, without the setting: `loadcap run -- nice -n 10 npm run build`.
- It counts for a command's whole life: an ordinary user can lower a priority, but not raise it again.
- It saves no memory. A computer that swaps stays slow: [keep some of it for yourself](control.md#keep-some-of-the-computer-for-me) too.
- **On Linux** it counts mostly among the programs of one terminal or app: a desktop with systemd shares the cores between apps by itself.
- **On Windows** any number from 1 on means "below normal", the only step that fits.
- With another value no priority is changed, and a line says so.

### Commands in an agent's sandbox (`sandbox_queue`)

`loadcap run` also queues from inside a sandbox that blocks `127.0.0.1`, such as Codex's ([how](agent-integration.md#codex-and-its-sandbox)).
With `"sandbox_queue": false` commands there run at once, without the queue, and `loadcap status` and `loadcap limits` have no answer.

### Relaunch (`allow_relaunch`)

With `"allow_relaunch": true`, Resume starts a job again whose process has ended, with the command it was registered with (`resume_cmd`). Not on Windows.

**Leave it off unless you need it.** That command came over the local API, which has no password, and runs outside any sandbox. While it is off,
Resume asks the job's agent session to start it again, and `loadcap status` says so. `LOADCAP_ALLOW_RELAUNCH` in the service's environment wins over the file.

## Environment variables

<a id="coordinator-and-cli"></a>

| Variable | Default | Meaning |
|---|---|---|
| `LOADCAP_HOME` | `~/.loadcap` | The folder for [everything loadcap writes](#files-and-folders). |
| `LOADCAP_PORT` | `7777` | The port, always on `127.0.0.1`. Needs another `LOADCAP_HOME` too: [Another port](#another-port). |
| `LOADCAP_URL` | `http://127.0.0.1:$LOADCAP_PORT` | Where commands look for loadcap. At another address than the default, `loadcap run` doesn't start it. |
| `LOADCAP_HOOK` | on | `off`: the hook puts nothing in the queue. `quiet`: it works without its [messages](agent-integration.md#what-a-command-waits-for). `on`: for apps that [answer Claude Code's prompts](works-with.md#what-is-true-for-all-of-them) in a window of their own. |
| `LOADCAP_SHIMS` | on | `off`: the [shims](agent-integration.md#shims-for-everything-without-a-hook) start the real program without the queue. Not on Windows. |
| `LOADCAP_MAX_WAIT` | no limit | The time, in seconds or as `90s`, `5m`, `1.5h` or `1h30m`, after which `loadcap run` [gives up waiting](run.md#giving-up-after-a-while---max-wait), exit code 75. `--max-wait` for one run. |
| `LOADCAP_WORKER_LIMITS` | on | `0`: don't tell tools [how many workers to start](run.md#workers-inside-a-command). `--no-worker-limits` for one run. |
| `LOADCAP_NO_START` | off | `1`: `loadcap run` doesn't start loadcap when it isn't running. The command then runs without the queue, or with `--strict` not at all. |
| `LOADCAP_ALLOW_RELAUNCH` | off | `1` or `0`: wins over [`allow_relaunch`](#relaunch-allow_relaunch). `loadcap install` copies it into the service. |
| `LOADCAP_RELAY_TOKEN` | unset | The token of your [relay](relay.md). Wins over the file `relay.token`. |
| `LOADCAP_DB` | `$LOADCAP_HOME/state.db` | Another place for the database. |
| `LOADCAP_PEER_PIDS_CMD` | unset | A command that prints the process groups which another throttling tool controls, one id per line. loadcap leaves those alone, and stops no job for moments while the command gives no answer. |
| `LOADCAP_NO_SLEEPWATCH` | off | `1`: don't prepare jobs for sleep. |

Codex often doesn't see a variable that you set in one terminal: [what to do](codex.md#variables).

### Another port

Change the port and the folder together, for example when another program has port 7777:

```bash
export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778
```

On Windows, in PowerShell. It counts in every terminal you open afterwards:

```powershell
setx LOADCAP_PORT 7778
setx LOADCAP_HOME "$HOME\.loadcap-7778"
```

`~/.loadcap` belongs to the coordinator on port 7777. Any other data folder is kept for one coordinator at a time too.
On macOS and Linux put the line in your shell profile (`~/.zshrc`, `~/.bashrc`), so that your agents and their hooks get it too
(Codex only after [a restart of its server](codex.md#variables)). Then run `loadcap agents install` again with the
same options as before: the rules name the port. Nothing starts at login; `loadcap run` starts loadcap when it is needed.

Such a loadcap **counts as a test instance**, as does any with `LOADCAP_HOME` or `LOADCAP_DB`: no preparing for sleep, no fan readings, no relay token, no Kaggle, no
`LOADCAP_PEER_PIDS_CMD` and no `external_cap.json`. `export LOADCAP_ISOLATED=0` switches all of that on.

### Set by loadcap for the commands it runs

| Variable | Meaning |
|---|---|
| `LOADCAP_JOB_ID`, `LOADCAP_SESSION_ID` | The job and its session. A `loadcap run` inside the job runs in its place in the queue. |
| `LOADCAP_URL` | Where loadcap listens. |
| `LOADCAP_SLOT_<NAME>` | The value the job got of a [slot with values](run.md#things-only-one-job-may-use---slot). |
| `CARGO_BUILD_JOBS`, `GOMAXPROCS` and [eight more](run.md#workers-inside-a-command) | How many workers to start. What you have set yourself stays. |
| `MSBUILDDISABLENODEREUSE` | `1`: a .NET build does its work in its own job, not in the MSBuild server that all builds share. What you have set yourself stays. |
| `LOADCAP_RUN`, `LOADCAP_WORKERS_SET` | For loadcap itself: which `loadcap run` it is, and which of the variables above it set. |

<a id="training-client-loadcapclientpy"></a>

### Training client

For scripts that use the [training client](training-client.md). It doesn't read `LOADCAP_PORT`: with another port, set `LOADCAP_URL`, or start the script with `loadcap run`.

| Variable | Default | Meaning |
|---|---|---|
| `LOADCAP_URL` | `http://127.0.0.1:7777` | Where loadcap listens. |
| `LOADCAP_RELAY_URL`, `LOADCAP_JOB_TOKEN` | unset | Cloud jobs: your relay (`https://`) and the job's token. |
| `LOADCAP_SESSION_ID`, `LOADCAP_JOB_ID` | unset | The session to register under, or the job to attach to. |
| `LOADCAP_CKPT_MIN` | `12` | Minutes of compute time between checkpoints, at most 15. |
| `LOADCAP_CKPT_SECONDS` | unset | The same in seconds, for tests. |
| `LOADCAP_POLL_SECONDS` | `3`, cloud `60` | How often it reports and asks whether to pause. |
| `LOADCAP_OFFLINE` | off | `1`: train without loadcap. |
| `LOADCAP_KAGGLE_SLUG` | unset | `user/notebook`, to restore from the notebook's own earlier output. |

<a id="tests-and-tools"></a>

### For work on loadcap itself

| Variable | Meaning |
|---|---|
| `LOADCAP_ISOLATED` | `1`: a [test instance](#another-port), `0`: not one. |
| `LOADCAP_ALLOW_RELAY_TOKEN`, `LOADCAP_ALLOW_KAGGLE`, `LOADCAP_ALLOW_FANWATCH`, `LOADCAP_ALLOW_PEER` | `1`: a test instance may use the relay token, the `kaggle` command, the fan readings or `LOADCAP_PEER_PIDS_CMD`. |
| `LOADCAP_DASHBOARD_DIR` | Serve the dashboard from another folder. |
| `LOADCAP_DEV` | `1`: accept requests from the Vite dev server on port 5173. That one finds loadcap by `LOADCAP_PORT`. |
| `LOADCAP_TEST_PORT`, `LOADCAP_TEST_LOGS` | The port of the test instance, and a folder for the full output of `tests/run_all.py`. |
| `LOADCAP_SELFTEST_SESSION` | The session under which `loadcap/selftest.py` registers its killed run. |

## Files and folders

In `~/.loadcap`, or `LOADCAP_HOME`:

| Path | What |
|---|---|
| `config.json` | [What only you may decide](#the-file-configjson). Yours to write. |
| `relay.token` | The token of your [relay](relay.md), if you have one. Yours to write, mode 600. |
| `state.db`, `state.db-wal`, `state.db-shm` | The database: jobs, settings, history. |
| `state.db.in-use`, `state.db.in-use-journal` | Empty. A coordinator holds a lock on it as long as it runs, so that a second one on another port doesn't use the same database. |
| `state.db.damaged-<date>` | A database that couldn't be read any more. loadcap started a new one; delete it when you like. |
| `logs/coordinator.log`, `.log.1` | The log and its older part, at most about 5 MB each. |
| `logs/job_<id>.log` | Output of a job that Resume [started again](#relaunch-allow_relaunch). |
| `logs/sleepwatch.log` | Output of the sleep helper. |
| `bin/` | The macOS helpers for sleep and fans, built by `loadcap install` (needs `swiftc`). |
| `shims/` | The [shims](agent-integration.md#shims-for-everything-without-a-hook), if you set them up (not on Windows). |
| `trusted-projects/` | Which [`.loadcap.json`](run.md#the-project-file-loadcapjson) files you agreed to. |
| `run/` | Short-lived files of running jobs, of the sandbox queue and of `loadcap awake`. An empty `link-shown`: `loadcap report` has shown its [link](look.md#look-back-loadcap-report). |

Outside it:

| Path | Made by |
|---|---|
| `~/Library/LaunchAgents/dev.loadcap.coordinator.plist` (macOS), `~/.config/systemd/user/loadcap.service` (Linux; `XDG_CONFIG_HOME` counts), an entry `loadcap` under Startup apps (Windows) | `loadcap install`, `loadcap init` |
| hooks and rules in the settings of your agents | [`loadcap agents install`](agent-integration.md#what-loadcap-agents-changes) |

`loadcap uninstall` removes the service and keeps the folder. **`loadcap uninstall --purge` also deletes the folder**, unless `LOADCAP_HOME` names one that
has other files in it, or the folder is a link. [All steps to uninstall](../README.md#uninstall)

### `run/external_cap.json`

For tools that run their own workers and want to slow down together with loadcap. The file is there only while `loadcap cap 40` (without `--jobs-only`)
or the fan limit slows jobs, and is written again every 1 to 2 seconds:

```json
{"duty": 0.35, "bg": true, "expires": 1797138628.9, "source": "loadcap"}
```

`duty` is the share of the time that work may run, from 0.2 to 1. `bg` asks for background priority (fan limit). Ignore the file after `expires` (Unix time, 15 seconds after
it was written). [`loadcap/external_cap.py`](../loadcap/external_cap.py) reads it, needs nothing else and may be copied.
