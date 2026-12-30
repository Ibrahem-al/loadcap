# Configuration

Most users can keep the defaults. Environment variables and `config.json` control how loadcap starts
and runs commands. [Settings](#settings) live in the database and can change while it runs.

## Environment variables

### Coordinator and CLI

| Variable | Default | Read in | Meaning |
|---|---|---|---|
| `LOADCAP_HOME` | `~/.loadcap` | `core/config.py`, `service.py`, `external_cap.py` | The folder this instance writes to: `state.db`, `logs/`, `run/`, `bin/`, `relay.token`. |
| `LOADCAP_PORT` | `7777` | `core/config.py`, `service.py` | Port the coordinator listens on (always on `127.0.0.1`), and the port the CLI talks to. Another port needs another `LOADCAP_HOME` too: see [Another port](#another-port). |
| `LOADCAP_DB` | `$LOADCAP_HOME/state.db` | `core/config.py` | Path of the SQLite database. |
| `LOADCAP_URL` | `http://127.0.0.1:$LOADCAP_PORT` | `service.py`, `cli.py` | CLI address. `loadcap run` can start a coordinator only at the default URL or its `localhost` equivalent. It passes the URL to the command. |
| `LOADCAP_NO_START` | unset | `cli.py` | Any non-empty value stops `loadcap run` from starting a coordinator. Use `--strict` too if the command must queue. |
| `LOADCAP_HOOK` | unset (on) | `agents/hooks/pre_tool_use.py`, `check.py` | `off`, `0`, `no` or `false` disables automatic wrapping. |
| `LOADCAP_WORKER_LIMITS` | unset (on) | `run_workers.py` | `0`: `loadcap run --cpu N` does not tell the command's tools how many workers to start. The same for one run: `--no-worker-limits`. |
| `LOADCAP_MAX_WAIT` | unset (no limit) | `run_max_wait.py` | Seconds after which `loadcap run` gives up waiting for its turn (exit code 75); `0`: no limit. The same for one run: `--max-wait`. See [Giving up after a while](agent-integration.md#giving-up-after-a-while---max-wait). |
| `LOADCAP_ISOLATED` | unset | `core/config.py` | `1` forces test-instance behaviour; `0` turns it off (a real second instance). Unset: an instance is isolated when the port is not 7777, `LOADCAP_DB` is set, or the home is not `~/.loadcap`. |
| `LOADCAP_ALLOW_RELAY_TOKEN` | unset | `core/config.py` | `1` lets an isolated instance read the relay token. |
| `LOADCAP_ALLOW_KAGGLE` | unset | `core/config.py` | `1` lets an isolated instance run the real `kaggle` CLI. |
| `LOADCAP_ALLOW_FANWATCH` | unset | `core/config.py` | `1` lets an isolated instance start the fan monitor. |
| `LOADCAP_ALLOW_PEER` | unset | `core/config.py` | `1` lets an isolated instance ask the peer throttler (`LOADCAP_PEER_PIDS_CMD`). |
| `LOADCAP_NO_SLEEPWATCH` | unset | `app.py` | Any non-empty value: never run the sleep watcher. (An isolated instance never runs it anyway.) |
| `LOADCAP_PEER_PIDS_CMD` | unset | `core/config.py` | A command that prints the process group ids another throttler on this machine controls (a battery guard, a job queue), one per line. loadcap never slices those groups, so two throttlers never fight over a process. It is run only while a CPU cap or the fan limit is active: at most every 30 s, or every 5 s while a newly seen job waits for an answer. Until an answer newer than the job has come, that job is not sliced. |
| `LOADCAP_RELAY_TOKEN` | unset | `app.py` | The token shared with your relay (the relay's `PUBLISH_TOKEN`). Takes precedence over the file `$LOADCAP_HOME/relay.token`. See [relay.md](relay.md). |
| `LOADCAP_DASHBOARD_DIR` | `loadcap/dashboard` in the installed package | `app.py` | Serve the dashboard from another folder. |
| `LOADCAP_DEV` | unset | `app.py` | `1` also accepts requests from the Vite dev server (`http://localhost:5173`, `http://127.0.0.1:5173`). For dashboard development only. |
| `LOADCAP_ALLOW_RELAUNCH` | unset (off) | `core/config.py`, `install.py` | `1` lets the coordinator relaunch an exited job from its `resume_cmd` (a shell command) when Resume is pressed; `0` forces it off. Overrides `allow_relaunch` in `config.json`. Read at startup; `loadcap install` copies it into the service file when it is set. See [Relaunch](#relaunch-allow_relaunch). |
| `XDG_CONFIG_HOME` | `~/.config` | `service.py` | Linux: where the systemd user unit is written (`$XDG_CONFIG_HOME/systemd/user/loadcap.service`). |

An isolated (test) instance never reads the relay token, never runs the `kaggle` CLI, never runs the
sleep watcher or the fan monitor, never asks the peer throttler and does not write the external cap file,
unless the matching `LOADCAP_ALLOW_*` variable says otherwise. A non-default instance also refuses to
start if its database would be the default `~/.loadcap/state.db`.

`loadcap install` writes a service only for the default instance (port 7777 and no `LOADCAP_HOME`).
[Stop it from starting at login](faq.md#how-do-i-stop-loadcap-from-starting-at-login) with `loadcap uninstall` on that instance.

### Another port

Change the port and the data folder together, for example when another program has port 7777:

```bash
export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778
```

With `LOADCAP_PORT` alone nothing starts, and the message says so: `~/.loadcap` belongs to the coordinator on port 7777,
and two coordinators must not share a database. Put the line in your shell profile (`~/.zshrc`, `~/.bashrc`), so that your
agents and their hooks get it too. Reinstall any rules with the same agent flags as before (for example,
`loadcap agents install --codex`) so they name the new port. There is no background
service for such an instance; `loadcap run` starts it when it is needed. It also counts as a test instance (see above: no
sleep handling, no fan limit) unless you also export `LOADCAP_ISOLATED=0`.

The standalone training client ignores `LOADCAP_PORT`. For the example above, set
`export LOADCAP_URL=http://127.0.0.1:7778` in its shell. `loadcap run` sets this for its children.

### Relaunch (`allow_relaunch`)

A job registered with a `resume_cmd` (every `loadcap run` job, and training jobs that pass one) can be
relaunched by the coordinator when you press Resume after its process has exited: the coordinator runs
`resume_cmd` with `/bin/sh` in the job's working directory. That command arrived over the local HTTP API,
which has no authentication, and the coordinator runs outside any sandbox your agents run in. So this is
**off by default**, and only you can turn it on, outside the API:

```bash
echo '{"allow_relaunch": true}' > ~/.loadcap/config.json
loadcap shutdown
loadcap start
```

or set `LOADCAP_ALLOW_RELAUNCH=1` in the service's environment (it wins over the file). `PUT /settings`
refuses `allow_relaunch` with 403, and `GET /state` shows the current value as
`server.relaunch: {allowed, source}`. While it is off, Resume of an exited job moves it to
`needs_relaunch`, sends its agent session a `relaunch` command (see [API.md](API.md)) and says why in the
job's reason; `loadcap status` and the dashboard show that reason.

### Commands in an agent's sandbox (`sandbox_queue`)

`loadcap run` also queues from inside a sandbox that blocks `127.0.0.1`, such as Codex CLI's default one
([how](agent-integration.md#codex-and-its-sandbox)). It is on by default. To turn it off:

```bash
echo '{"sandbox_queue": false}' > ~/.loadcap/config.json
loadcap shutdown
loadcap start
```

Sandboxed commands then run directly, without a lease, and `loadcap status` has no answer in there.
(`config.json` is one JSON object: if you also use
`allow_relaunch`, put both in it.) Like `allow_relaunch`, it cannot be changed over the API.

### A memory limit for every run (`job_max_ram_gb`)

`loadcap run --max-ram 8` ends a command that uses more than 8 GB ([how](agent-integration.md#a-hard-memory-limit)). To give every `loadcap run` such
a limit, also those your agents and the hook start:

```bash
echo '{"job_max_ram_gb": 8}' > ~/.loadcap/config.json
```

It works at once, without a restart. `--max-ram` wins over it, and `--max-ram 0` runs without a limit. A command with an explicit `--ram` above it may use that much. `loadcap run`
reads the file itself, so the limit also holds while the coordinator is down. Use a positive number of GB. `0`, `false` and `null` turn the limit off.
Other values prevent the command from starting. A misspelled name is reported and ignored.
(`max_ram_gb` below is something else: how much all leases together may reserve.)

### Set by loadcap for the commands it runs

| Variable | Set by | Meaning |
|---|---|---|
| `LOADCAP_SESSION_ID` | `loadcap run`, relaunches | The session the job belongs to. `loadcap run` also reads it: a `loadcap run` with it set joins that session instead of creating one. |
| `LOADCAP_JOB_ID` | `loadcap run`, relaunches | The job. The training client attaches to it, and a `loadcap run` inside the job runs in its lease. |
| `LOADCAP_URL` | `loadcap run`, relaunches | The coordinator URL. |
| `CARGO_BUILD_JOBS`, `GOMAXPROCS`, `CMAKE_BUILD_PARALLEL_LEVEL`, `PYTEST_XDIST_AUTO_NUM_WORKERS` | `loadcap run --cpu N` | N, rounded down, at least 1. Only those you have not set, and not in every case: see [Workers inside a command](agent-integration.md#workers-inside-a-command). |
| `LOADCAP_WORKERS_SET` | `loadcap run --cpu N` | Which of these loadcap set, so that a later job does not take them for yours. |

### Training client (`loadcap/client.py`)

| Variable | Default | Meaning |
|---|---|---|
| `LOADCAP_URL` | `http://127.0.0.1:7777` | Coordinator URL (local jobs). |
| `LOADCAP_RELAY_URL` | unset | Relay URL for cloud jobs (`https://` only; `http://` only for `127.0.0.1`/`localhost`). |
| `LOADCAP_JOB_TOKEN` | unset | The cloud job's token (from `POST /jobs`). |
| `LOADCAP_SESSION_ID` | unset | Session to register the job under. |
| `LOADCAP_JOB_ID` | unset | Existing job to attach to. |
| `LOADCAP_CKPT_MIN` | `12` | Checkpoint interval in minutes of compute time, capped at 15. |
| `LOADCAP_CKPT_SECONDS` | unset | Checkpoint interval in seconds (overrides the minutes; capped at 15 minutes). Meant for tests. |
| `LOADCAP_POLL_SECONDS` | `3` (local), `60` (cloud) | How often the background thread reports progress and reads the control state. |
| `LOADCAP_OFFLINE` | unset | Any non-empty value: do not talk to a coordinator or relay. |
| `LOADCAP_KAGGLE_SLUG` | unset | `user/notebook` of a Kaggle notebook, used to find its own previous output for restoring. |

The client also reads `KAGGLE_KERNEL_RUN_TYPE` and `COLAB_RELEASE_TAG` (set by those platforms) to
detect where it runs.

### Tests and tools

| Variable | Read in | Meaning |
|---|---|---|
| `LOADCAP_TEST_PORT` | `tests/instance.py` | Port for the isolated test instance (never 7777). |
| `LOADCAP_TEST_LOGS` | `tests/run_all.py` | Folder to write each suite's full output to. |
| `LOADCAP_SELFTEST_SESSION` | `loadcap/selftest.py` | Register the self-test's killed run under this session. |
| `LOADCAP_PORT` | `web/vite.config.js` | Port the Vite dev server proxies API calls to. |

## Settings

Stored in the `settings` table, read with `GET /settings` and changed with `PUT /settings`. A patch is
validated as a whole and written in one transaction; an invalid value gives 400 and changes nothing.
Unknown keys are ignored; `allow_relaunch` is refused with 403 (see [Relaunch](#relaunch-allow_relaunch)). Changes are logged as events; changes to local settings (fan limit, caps,
Tier 3, learned sizes and the publish toggle) are logged in private events. Defaults are `DEFAULT_SETTINGS` in
`loadcap/core/config.py`.

| Setting | Default | Accepted values | Meaning |
|---|---|---|---|
| `backends` | `{"mac": true, "colab": true, "kaggle": true}` | object of booleans (merged) | Which backends accept leases. `mac` means local jobs, also on Linux. |
| `ram_headroom_gb` | 15 % of the machine's RAM, at least 1.5 and at most 8 (8 GB machine: 1.5, 16 GB: 2.4, 32 GB: 4.8, 64 GB and up: 8) | number >= 0 | Free RAM to keep: a local lease is admitted only if it leaves at least this much free, and the guard trips below it. One exception: a job may use part of it after waiting 30 seconds with no other local job running ([how](architecture.md#a-job-that-fits-only-without-the-headroom)). What you set above the default is always kept. A value you save replaces the scaled default. |
| `guard_mode` | `"growth"` | `growth`, `strict` | `growth`: the guard trips when swap grows more than `swap_growth_mb` above its baseline. `strict`: any swap in use trips it. On Windows, `strict` is refused and swap growth is ignored: the page file is always in use, so only free RAM and memory pressure count. |
| `swap_growth_mb` | `64` | number >= 0 | Swap growth that trips the guard in growth mode. |
| `pause_cloud_on_sleep` | `false` | boolean | Also pause cloud jobs when the machine sleeps. |
| `keep_warm_minutes` | `20` | number >= 0 | How long a paused Colab job keeps its runtime before it saves and releases it (0 = release at once). Kaggle jobs are never released for keep-warm. |
| `stall_steps` | `500` | number >= 0 | A metric with no new best for this many steps is flagged as stalled (0 = off). |
| `public_site_url` | `""` | `https://...` or empty | URL of your relay. Empty: no relay, nothing leaves the machine. |
| `wake_grace_s` | `180` | number >= 0 | After a wake, how long lease reaping waits (sessions need time to send heartbeats again). |
| `mac_gpu_slots` | `1` | whole number >= 0 | Local GPU leases at once (0 = no local GPU jobs). |
| `fan_limit` | `"full"` | `quiet` (2000 RPM), `balanced` (3500 RPM), `full` (no limit), `custom` | Slows jobs to keep the fans under it. Needs fan readings: the `fanwatch` helper on macOS, `hwmon` on Linux. [Fan still loud or no readings?](faq.md#why-is-my-fan-still-loud-after-loadcap-fan-quiet) |
| `fan_max_rpm` | `3000` | whole number 1500-7000 | The limit when `fan_limit` is `custom`. With `custom` selected, refused if it is less than 300 RPM above the fans' own minimum speed (when that is known). |
| `max_cpu_cores` | `0` | whole number >= 0 | Cap on the cores granted Mac leases may add up to (0 = no cap). |
| `max_ram_gb` | `0` | number >= 0 | Cap on the RAM granted Mac leases may add up to (0 = no cap). |
| `max_mac_jobs` | `0` | whole number >= 0 | Granted Mac leases at once (0 = no cap; 1 = one local job at a time). |
| `cpu_cap_pct` | `0` | `0` or a whole number 10-95 | Live CPU cap in percent of the whole machine (0 = off). Same as `loadcap cap`. |
| `throttle_agent_children` | `true` | boolean | Tier 3: while a CPU cap or the fan limit is throttling, move busy children of coding-agent CLIs to background priority (macOS `taskpolicy -b`; no effect on Linux). No signals. |
| `throttle_agent_duty` | `false` | boolean | Tier 3, opt-in: also slice such children with SIGSTOP/SIGCONT when they use at least 200 % CPU for 30 s, never below 50 % duty. |
| `learn_sizes` | `true` | boolean | Remember what each command used and size its next `loadcap run` without `--cpu`/`--ram` by it. Same as `loadcap sizes on` / `off`. |
| `publish_pre_2026_11_30` | `false` | `true` or `false` only | Include in the public snapshot records written by older versions before the visibility boundary (they were stored without per-item privacy). Leave off unless you have reviewed them. |

`publish_auto_minutes` was removed: `PUT /settings` refuses it with 400, and a stored value is deleted at
startup. Publishing is manual (`POST /publish`).

Examples. `loadcap cap 50` sets `cpu_cap_pct` to 50, `loadcap cap off` sets it to 0, and `loadcap fan 2800` sets `fan_limit` to
`custom` and `fan_max_rpm` to 2800:

```bash
loadcap cap 50
loadcap cap off
loadcap fan quiet
loadcap fan 2800

curl -s -X PUT http://127.0.0.1:7777/settings \
  -H 'Content-Type: application/json' \
  -d '{"max_mac_jobs": 2, "ram_headroom_gb": 6}'
```

An invalid value is refused with a message, for example (output from an isolated instance):

```
$ curl -s -X PUT -H 'Content-Type: application/json' -d '{"cpu_cap_pct": 5}' http://127.0.0.1:7801/settings
{"error":"cpu_cap_pct must be 0 (off) or a whole number from 10 to 95"}
```

## Files and folders

In the loadcap home (`~/.loadcap`, or `LOADCAP_HOME`):

| Path | What |
|---|---|
| `config.json` | Optional local options for relaunch, sandbox queuing and the per-command memory limit. |
| `state.db` (with `state.db-wal`, `state.db-shm`) | SQLite database in WAL mode: sessions, jobs, leases, events, metrics, settings and the rest. |
| `logs/coordinator.log` | Coordinator log, under the launchd agent, the systemd user unit (`StandardOutput=append:`) or when started detached by `loadcap start` / `loadcap run`. `journalctl --user -u loadcap` shows only the unit's start and stop. |
| `logs/sleepwatch.log` | Output of the sleep watcher. |
| `logs/job_<job_id>.log` | Output of a job the coordinator relaunched from its `resume_cmd`. |
| `run/coordinator.pid` | Pid of a coordinator started without a service. |
| `run/start.lock/` | Short-lived lock while a coordinator is being started without a service. |
| `run/sandbox-<port>/` | The way in for `loadcap run` inside an agent's sandbox: `box`, an empty file whose locks carry the messages, a short-lived answer file per client, and `status.json`, the short view that `loadcap status` shows in there. |
| `run/endings-<port>/` | How commands ended while the coordinator was away: one short-lived file per job, written by `loadcap run`. |
| `run/awake.json` | State of `loadcap awake` (the process that keeps the machine awake, and until when). |
| `run/external_cap.json` | Tier 2 external cap (see below). Present only while something is throttled. |
| `bin/sleepwatch`, `bin/fanwatch` | macOS helpers compiled by `loadcap install` (needs `swiftc`). |
| `relay.token` | Optional relay token (create it yourself, mode 600). |

Outside the home folder:

| Path | What |
|---|---|
| `~/Library/LaunchAgents/dev.loadcap.coordinator.plist` | macOS launchd user agent (`loadcap install`). |
| `~/.config/systemd/user/loadcap.service` | Linux systemd user unit (`loadcap install`). |
| `~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`, `~/.claude/skills/loadcap/`, `~/.gemini/GEMINI.md`, `<project>/.cursor/rules/loadcap.mdc` | Agent rules, only if you run `loadcap agents install` (`$CODEX_HOME`, `$CLAUDE_CONFIG_DIR` and `$GEMINI_CLI_HOME/.gemini` instead of `~/.codex`, `~/.claude` and `~/.gemini` when they are set). Backups are written next to each changed file. |

`loadcap uninstall` removes the service and keeps the home folder; `loadcap uninstall --purge` also
deletes the home folder, unless `LOADCAP_HOME` names a folder with other files in it: then nothing in it is
deleted. If removal is incomplete or cannot be verified, the command reports the folder and exits with status 1. To remove agent rules, see [Uninstall](../README.md#uninstall).

### `run/external_cap.json`

While a CPU cap or the fan limit is slowing jobs, the coordinator rewrites this file on every round of
its fast loop (every 1-2 s):

```json
{"duty": 0.35, "bg": true, "expires": 1797138628.9, "source": "loadcap"}
```

| Field | Meaning |
|---|---|
| `duty` | Share of each time slice throttled work may run, 0.2 to 1.0. |
| `bg` | Whether work should drop to background priority. |
| `expires` | Unix time 15 s after the write. Ignore the file once this has passed (the coordinator may have died). |
| `source` | Always `"loadcap"`. |

The file is written atomically (write to a temporary file, then rename) and removed when nothing is
throttled. `loadcap/external_cap.py` is a dependency-free reader that returns `(duty, background)`, or
`(1.0, False)` when there is no current cap; it can be copied into another tool.
