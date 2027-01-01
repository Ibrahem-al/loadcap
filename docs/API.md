<a id="loadcap-coordinator-api"></a>
# HTTP API

The dashboard, `loadcap run` and the other commands talk to the coordinator over this API. Your scripts can too:

```console
$ curl -s http://127.0.0.1:7777/line
{"running":2,"paused":0,"waiting":[{"position":1,"cwd":"/w/shop"}],"cores":[2.0,18],"ram_gb":[2.0,56.0]}
$ curl -s 'http://127.0.0.1:7777/leases/check?cpu_cores=2&ram_gb=3'
{"status":"granted","reason":"fits with 38.2 GB to spare"}
```

Two jobs run and one waits; they asked for 2 of 18 cores and 2 of 56 GB.

**To queue a command, use [`loadcap run`](run.md)**, also [from a tool of your own](for-tool-makers.md). The API is for work that has no command, for your own display, and for changing
settings from a program.

[Rules for all requests](#rules-for-all-requests) · [Your own job](#a-job-that-you-manage-yourself) · [Look](#health-and-state) ·
[Sessions](#sessions) · [Jobs](#jobs) · [Leases](#leases) · [Settings](#settings) ·
[Research records](#tabs-and-research-records-optional-for-the-dashboard) · [Publishing](#publishing-to-the-optional-relay-manual-only) ·
[What `loadcap run` uses](#what-loadcap-run-uses) · [Fields of the state](#state-shape)

<a id="local-only-rules"></a>
## Rules for all requests

- **Address:** `http://127.0.0.1:7777`, or the port in `LOADCAP_PORT`. JSON in, JSON out. Times are Unix seconds.
- **No password.** Any program on this computer can use it ([what that means](SECURITY_REVIEW.md#the-local-api)).
- **Only local requests:** `Host` must be `127.0.0.1:<port>` or `localhost:<port>`. An `Origin` must be the same address. What a browser
  marks `Sec-Fetch-Site: cross-site` is refused, except opening the page itself. A refusal is 403 in plain text.
- **Errors** are `{"error": "..."}` with 400 (wrong input), 403 (only the user may), 404 (unknown id) or 409 (not possible now). A query
  parameter of the wrong type gives 422 and an unknown path 404, both with `detail` instead.
- **Size:** a body over 2 MB gets 413, JSON nested deeper than 64 levels 400. `NaN` and `Infinity` count as null.
- **`backend`** is `mac` for every job on this computer, on Linux and Windows too. `colab` and `kaggle` are [cloud jobs](#cloud-jobs-and-the-relay).
- **`source`** says who a record is from: `agent`, `research` or `user`. **`private: true`** keeps it out of the public snapshot. Both are optional
  wherever something is created.

Below, `?` marks a field that may be left out.

## A job that you manage yourself

For work without `loadcap run`. Open a session, name the job, ask for a lease:

```console
$ curl -s http://127.0.0.1:7777/sessions -d '{"name": "my-agent", "task": "nightly import"}'
{"session_id":"s_b04021607910","max_cpu_cores":0}
$ curl -s http://127.0.0.1:7777/jobs -d '{"session_id": "s_b04021607910", "label": "import", "cwd": "/w/shop"}'
{"job_id":"j_a45e2de2546d","state":"running"}
$ curl -s http://127.0.0.1:7777/leases -d '{"session_id": "s_b04021607910", "job_id": "j_a45e2de2546d", "cpu_cores": 2, "ram_gb": 4}'
{"lease_id":"l_e103c7a710ab","status":"granted","reason":"fits with 37.2 GB to spare","cpu_cores":2.0,"ram_gb":4.0,...}
```

1. **`granted`: start. `queued`: wait** until a heartbeat has it as `granted` in `lease_changes`. `refused`: it can never fit, ask for less.
2. **Send a heartbeat at least every 30 s:** `POST /sessions/{id}/heartbeat {}`. After 120 s without one the lease is given away, unless its
   job is still alive.
3. **Report the process:** `POST /jobs/{id}/progress {"pid": 4711, "step": 0}`.
4. **Do what the heartbeat asks.** loadcap doesn't signal a process that you started yourself.
   - **Pause, Resume:** `desired` in `job_changes` is `paused` or `running`. Do it, then report `POST /jobs/{id}/state {"state": "paused"}` or
     `{"state": "running"}`.
   - **Stop:** the command `stop_job`. End the process and report `{"state": "paused", "exited": true}`. That gives the lease back.
   - **Resume after a stop:** the command `relaunch`. Ask for a new lease, start when it is granted, and report `{"state": "running"}`.
5. **At the end:** `POST /jobs/{id}/state {"state": "finished"}`, then `DELETE /sessions/{id}`.

To pause, resume or stop the job yourself, use its routes too and not signals. Otherwise the dashboard shows something wrong.

## Health and state

| Route | Answer |
|---|---|
| `GET /health` | `ok` in plain text |
| `GET /line` | the numbers of `loadcap status --line`. `cores` and `ram_gb`: what running jobs asked for, and what all together may have |
| `GET /state` | everything: [the fields](#state-shape). Of the finished jobs the newest 300 and the newest of each tab; `jobs_left_out` counts the others of the last 7 days. Of the sessions that ended in the last 24 hours the newest 300 and those of what is listed (`GET /sessions` has them all) |
| `GET /stream` | the same as Server-Sent Events: `state` at once and after each change (at most every 250 ms), `sys` with `{mac, guard, heat, cpu_cap, limits, use, ts}` every 2 s, or every 1 s while something is slowed. `use` is `jobs[].use` by job id |
| `GET /disk` | `{keep_disk_gb, days, folders: [{path, last_at, running}]}`: where jobs ran lately, for `loadcap disk` |
| `GET /report?days=7` | `{at, days, learning, most, machine, others, jobs, unread, sizes}`: the raw data of `loadcap report`, 1 to 60 days. `most`: what one job may ask for. `machine`: all cores and GB of the computer. `others`: `[from, until]` of each lease that belongs to none of these jobs. `unread`: what was wrong with rows that can't be read. With `&short=true` only `{jobs, waited, wait_s, still}`. For finished numbers use `loadcap report --json` |
| `GET /prometheus` | gauges for Prometheus |

**Prometheus:** set the target to `127.0.0.1:7777`. Each gauge comes with a line that explains it. All begin with `loadcap_`: `cpu_percent`,
`ram_available_bytes`, `ram_total_bytes`, `swap_used_bytes`, `swap_total_bytes`, `memory_pressure`, `guard_status`, `guard_active`,
`guard_ram_headroom_bytes`, `guard_ram_free_bytes`, `cpu_cap_limit_percent`, `cpu_cap_duty`, `cpu_cap_active`, `fan_limit_rpm`,
`fan_limit_level`, `jobs{state}`, `leases{status}`. (`GET /metrics` is something else: stored training metrics.)

## Sessions

- `POST /sessions {name, task?, priority?, cwd?}` -> `{session_id, max_cpu_cores}`. Priority 1: someone is waiting, 2: normal, 3: background.
  `max_cpu_cores` is the limit in force now, 0 for none.
- `GET /sessions` -> the open ones, and those that ended in the last 24 hours.
- `POST /sessions/{id}/heartbeat {holding?, capacity?, keepalive?}` -> `{ok, server_time, commands, notes, job_changes, lease_changes, flags,
  settings, guard, heat, cpu_cap, over_ram?}`. `holding` is a text that the dashboard shows. `over_ram: {job_id: text}` names jobs that use far more
  memory than they asked for. Each item is delivered once:
  - `job_changes: [{job_id, label, backend, state, desired, reason, at}]`, `lease_changes: [{lease_id, status, reason?, at}]`
  - `notes: [{text, source, at}]`, `commands: [{kind, job_id?, reason?, at}]` ([what to do](#commands-in-a-heartbeat))
- **`keepalive: true`** is for loops that nobody reads. It delivers no notes, commands and flags, only counts the first two (`unread_notes`,
  `unread_commands`), and repeats the changes of jobs and leases.
- `GET /sessions/{id}/inbox` -> the same items without marking them as delivered. `?peek=0` marks them.
- `DELETE /sessions/{id}` -> ends it. Its leases go, except those of jobs that still run.
- `POST /sessions/{id}/priority {priority}` -> `{ok, priority}`
- `POST /sessions/{id}/notes {text}` -> a note for the agent, delivered with its next heartbeat.
- `POST /sessions/{id}/pause` and `/resume` -> all jobs of the session. This Pause also holds jobs that sleep or the guard had paused.
- `POST /sessions/{id}/commands {kind, job_id?, value?}` -> `pause`, `resume`, `stop_after_save`, `cancel` or `set_priority` (of the session, to `value`). Without
  a `job_id`, `pause` and `resume` act on all jobs of the session; `stop_after_save` and `cancel` are only passed on to it. `stop_after_epoch` is
  the old name of `stop_after_save`.
- `POST /capacity {session_id, backend, gpu, gpu_count, vram_total_gb, vram_used_gb, runtime_left_min, weekly_quota_left_h,
  weekly_quota_total_h}` -> what a Colab or Kaggle account has left. A heartbeat takes the same in `capacity`, one object or a list.

### Commands in a heartbeat

| `kind` | What to do |
|---|---|
| `stop_job` | stop the job now, then report it as `paused` with `exited`. `reason` is `guard`, `heat` or `user` |
| `stop_after_epoch`, `stop_after_save` | stop after the next save |
| `cancel` | end the job |
| `relaunch` | start the job again: Resume was pressed, and loadcap can't or may not do it |
| `set_priority` | only to know: it is changed already |

## Jobs

A job is `running`, `pausing`, `paused`, `resuming`, `needs_relaunch` or `finished` ([how it gets from one to the
other](architecture.md#the-job-state-machine)). One that waits in the queue is `running` too, with a queued lease.
It was paused by (`reason`) `user`, `sleep`, `guard`, `heat` or `quota`, and ended (`end_reason`) as `done`, `failed`, `cancelled`, `stopped`,
`refused`, `not_started` or `unknown` ([what they mean](run.md#how-a-run-can-end)).

**Look**

- `GET /jobs` -> those of the state, with all that finished in the last 7 days. `GET /jobs/{id}` -> one.
- `GET /jobs?state=finished&limit=10` -> the whole history, newest first. `limit` is 1 to 200, default 50. For the next page, set
  `before` to the last job's `ended_at` (or `updated_at` if null) and `before_id` to its `id`. This includes the remaining jobs
  with the same timestamp, newest insertion first. With `before` alone or an unknown ID, only earlier timestamps are returned.
  `before_id` requires `before`.

**Pause, resume, end.** Each answers with the [control object](#the-control-object), or 409 when the job has finished or
runs without the queue.

- `POST /jobs/{id}/pause` -> a command of `loadcap run` stands still at once and keeps its memory. Other jobs are asked to pause. A waiting one keeps
  its place and doesn't start.
- `POST /jobs/{id}/resume` -> also 409 for a job that was stopped for good.
- `POST /jobs/{id}/stop` -> ends it and frees its memory: SIGTERM, 30 s later SIGKILL. The answer also has `final`. `true`: a plain command, `finished`
  as `stopped` once it has ended. `false`: it has a checkpoint or may be started again, so it becomes `paused` with `exited`, and Resume goes on from there. A
  cloud job saves and pauses.
- `POST /jobs/{id}/stop-after-save` -> stops it after its next checkpoint. 409 for a plain command (`can_stop_after_save: false`).
  `/stop-after-epoch` is the old name.
- `POST /jobs/{id}/cancel` -> ends it for good. A job whose process is gone, or silent for 10 minutes, is finished at once. One that has finished
  stays as it is, without a 409.
- `POST /pause-all`, `POST /resume-all` -> `{ok, jobs}`: how many. `pause-all` also has `direct`: commands that run without the queue and go on.

**Change limits while it runs**

- `PUT /jobs/{id}/limits {max_cpu?, max_ram?}` -> `{job_id, max_cpu, max_ram, locked}`, as [`loadcap limits --job`](run.md#limits). Cores (at least 0.5) and
  GB, or `null` for no limit. `max_cpu_problem` or `max_ram_problem` is there when a limit can't be held now. 409 when the job hasn't started,
  can't be limited, or uses more memory than the new limit; 403 when [your limits are locked](configuration.md#lock-your-limits-limits_locked)
  and this one is looser.

**Report**

- `POST /jobs {session_id, label, backend?, cwd?, tab_id?, resume_cmd?, checkpoint_dir?, total_steps?, needs_mac?, pid?}` -> `{job_id, state,
  job_token?}`. `cwd` must be an absolute path. `resume_cmd` runs there when the job is started again. `job_token` is for a cloud job.
- `POST /jobs/{id}/state {state, reason?, end_reason?, exited?, released?, pid?, cwd?, private?}`, or only the word, `"finished"` -> the control object. `exited`: its process has gone.
  `released`: its cloud runtime has. Only `running` opens a finished job again, and only a local one: it was started again. `private: true` can be added later but not taken back.
- `POST /jobs/{id}/progress {step?, total_steps?, epoch?, last_checkpoint_at?, compute_s?, vram_pct?, resumed_from_step?, pid?, metrics?: {name: value},
  run?, state?, private?}` -> the control object. The training client sends it about every 3 s.
- `GET /jobs/{id}/control` -> the control object.

**`self_pid: true`** next to `pid` means "this is me". Only then may loadcap signal that process. The coordinator can't check who says it, but it never
signals a process that has got the number later.

### The control object

What a job reads to know what is wanted from it:

```
{job_id, state, desired: running|paused, reason, exit_after_save, stop_after_save, stop_after_epoch, cancel,
 end_reason, expected_step, fresh_start, accept_older, min_restore_step, throttle}
```

`throttle` is how far the job is slowed now, 0 to 5. The answer to a `loadcap run` whose command was stopped can also have `again`: loadcap starts it again by itself. `expected_step` is the last step loadcap knows of. A training that starts again without a checkpoint, or more than 15 minutes of
work behind (below `min_restore_step`), is held until you press Resume again. That sets `fresh_start` or `accept_older`.

## Leases

A lease is the reservation of cores and memory that a job has or waits for ([how loadcap decides](architecture.md#leases-and-admission)).

- `POST /leases {session_id, job_id?, backend?, cpu_cores, ram_gb, gpu?, vram_gb?, disk_gb?, est_minutes?, slots?, guessed?, private?}` -> `{lease_id, status, reason, cpu_cores,
  ram_gb, disk_gb, slots, alone, position?, ignored?}`
  - **A size that is left out counts as 0**, and a misspelled one too. `ignored` lists the fields that weren't read: check that it isn't there.
  - `guessed: ["cpu_cores", "ram_gb"]`: these sizes are estimates. They are cut to what fits instead of being refused; the answer has the result.
  - `slots: ["simulator"]`: up to 4 [slots](run.md#things-only-one-job-may-use---slot). The answer has `{simulator: value or null}`.
  - `alone`: null, or the least GB expected to stay free next to a job that
    [may use some of the headroom](architecture.md#a-job-that-fits-only-without-the-headroom).
  - 409 for an ended session. 400 when the job belongs to another session, has finished or has another `backend`.
- `GET /leases` -> those granted and queued. A queued one on this computer has:
  - `position`, `waiting_since`, `reason`, `held_back` ([as in `queue`](#state-shape))
  - `free: {ram_gb, cpu_cores}`: what a new job could get now
  - `held_by: [{job_id, label, state, since, took_s, cpu_cores, ram_gb, paused, unwaited, folder}]`: the jobs whose end lets it start, the most helpful first, but a
    paused one that it waits for before all others. `folder`, in the first of them only: where it runs, if it has the same label as the waiting job
    and another folder, else null. `[]`: nothing runs. `null`: the end of those that run doesn't help.
    `took_s`: the most seconds that the last three runs of the same command took, or `null`.
  - Instead of `free` and `held_by`: `on_hold: true` when its job is paused. Neither, when it waits for [disk space](run.md#free-disk-space) or
    [a less busy computer](run.md#while-other-programs-keep-the-computer-busy).
- `DELETE /leases/{id}` -> gives it back. 409 while the command of a `loadcap run` in it still runs.
- `GET /leases/check?cpu_cores=2&ram_gb=3&gpu=false&slots=a,b` -> `{status, reason, slots?, ignored?}`: what such a request would get now at
  normal priority. Nothing is reserved.
- `GET /leases/ahead?cpu_cores=4&ram_gb=4&guessed=1` -> `{waits: false}`, or `{waits: true, reason, ahead, holder: {label, for_s, cwd} | null}`: how many
  jobs are ahead at most, and one that holds what is missing.
- `GET /slots` -> `{slots: [{name, places, values, set_up, held_by: [{job_id, label, state, value, since}], waiting: [{job_id, label, state,
  position}]}]}`. Slots are set up with `PUT /settings`.
- `GET /sizes` -> `{on, sizes: [{name, ram_gb, cpu_cores, runs, updated_at, label, cwd, similar, sandbox}]}`: what was
  [learned from earlier runs](run.md#sizes-learned-from-earlier-runs). `similar`: the same tests with any filter. `sandbox`: learned in an agent's sandbox and used only there.
  `DELETE /sizes` -> `{ok, forgotten}`.

## Settings

- `GET /settings` -> all [settings](configuration.md#settings). `finds_sizes`, `ram_total_gb` and `approx_command` (for hooks up to 0.5.1) are
  there for the [agents' hook](agent-integration.md#the-hook-wrapping-heavy-commands-automatically) and can't be set.
- `PUT /settings {what to change}` -> all settings after it. One wrong value, and nothing is changed. `ignored` lists names that don't exist.
  403 for a looser limit while [your limits are locked](configuration.md#lock-your-limits-limits_locked), and for `allow_relaunch`, which only
  [`config.json` or the environment](configuration.md#relaunch-allow_relaunch) can turn on.

```console
$ curl -s -X PUT http://127.0.0.1:7777/settings -d '{"cpu_cap_pct": 5}'
{"error":"cpu_cap_pct must be 0 (off) or a whole number from 10 to 95"}
$ curl -s -X PUT http://127.0.0.1:7777/settings -d '{"max_cpu": 4}'
{..., "ignored":["max_cpu"]}
```

Types are strict: `"4"` is not `4`.

## Tabs and research records (optional, for the dashboard)

- `POST /tabs {session_id?, title}` -> `{tab_id}`. `GET /tabs`, `GET /tabs/{id}`. `DELETE /tabs/{id}` also deletes its recaps, decisions, baselines and
  panels.
- `PUT /tabs/{id}/idea {idea, why, success}`
- `PUT /tabs/{id}/plan [{step, state: done|running|next|skipped, note}]`, or a list of texts
- `PUT /tabs/{id}/health [{metric, now, expected, verdict: normal|watch|unusual|not_comparable, why}]`
- `PUT /tabs/{id}/facts [{label, value}]`
- `POST /tabs/{id}/recap [{msg}]` adds at most 4 items per call.
- `POST /decisions {tab_id, what, why}` -> `{ok, id}`

<a id="records"></a>
Plan, health and facts **replace the whole list**; `[]` empties it. To mark a whole list private, send it as
`{"private": true, "plan": [...]}` (`health`, `facts`, and `items` for a recap).

- `POST /events {msg, level?: info|warn|error, session_id?, tab_id?, job_id?}`. `GET /events?limit=100&tab_id=` -> newest first.
- `POST /metrics {run, step, name, value, session_id?, tab_id?, job_id?, version?}`, a list of them, or `{metrics: [...], private?, session_id?, tab_id?, job_id?}` -> `{ok, count}`.
  `GET /metrics?run=&name=&tab_id=&limit=5000` -> rows by step.
- `POST /versions {artifact, version, kind?: model|dataset|script|config, where?, metric?, change?, session_id?, tab_id?}`. `where` is never published.
- `POST /baselines {metric, value, tab_id?, session_id?, source_url?, title?, authors?, year?, comparable?, setup?, note?, run?}` -> `{ok, id}`. `source` is `research` (published
  numbers) if you leave it out; use `agent` for your own.
- `POST /panels {panel_id, title, kind, spec, tab_id?, session_id?, zone?: curves|research|tiles}` -> makes or replaces a panel; without `tab_id` it is on the
  Overview. `DELETE /panels/{panel_id}`.

| `kind` | `spec` |
|---|---|
| `line` | `{x_label?, y_label?, series: [{name, source, run?, metric?, points?: [[x, y], ...]}]}`. With `run` and `metric` it is drawn from stored metrics |
| `bar` | `{y_label?, bars: [{label, value, source}]}` |
| `table` | `{columns: [...], rows: [[...]]}` |
| `stat` | `{value, label, sub?}` |
| `text` | `{text}` |
| `comparison` | `{metric, higher_is_better?, rows: [{label, value, source, source_url?, note?}]}` |

## Publishing to the optional relay (manual only)

- `GET /publish/preview` -> what would be sent. Look at it first.
- `POST /publish` -> sends it to [your relay](relay.md): `{ok: true, bytes, rev}`, or `{ok: false, error}` with 400 (not set up), 413 (over 4 MB, nothing
  was sent) or 502 (the relay didn't take it).

Nothing is published unless this route is called.

<a id="public-snapshot"></a>
**What is in it:** the computer's numbers and the guard, what cloud accounts have left, sessions, tabs, jobs, leases, the queue, events, warnings, versions, baselines, panels
and metrics, each with fixed fields.
**What isn't:** settings, limits, folders, commands, process ids, tokens and notes; records marked `private`; and what belongs to a private or deleted session, tab or job.
A job without a label is shown as "cargo build" or "a job without a label", never with its command line. Paths, names, addresses and credentials
in texts are replaced by `[path]`, `[secret]` and the like. That is a best effort and no guarantee.

## Sleep and wake

The sleep watcher calls these; you can call them to try it.

- `POST /system/sleep` -> `{ok, jobs: {job_id: state}}`: pauses the local jobs and waits up to 20 s for them.
- `POST /system/wake` -> `{ok, resumed}`: resumes what sleep has paused.

## What `loadcap run` uses

Your own program doesn't need these. They can change with `loadcap run`.

| Route | Meaning |
|---|---|
| `POST /jobs/{id}/claim` -> `{claimed, over, state, desired, reason, exited, slots?, alone?, cut?}` | asked right before the command starts. `claimed`: start it. `over`: never. Neither: wait on. `cut`: a sentence when the lease has far less memory than earlier runs used |
| `POST /jobs/{id}/memory-watch {state: ok\|start\|killed\|windows}` | is the memory limit held, and if not, why |
| `POST /leases/{id}/nested {waiter}` -> `{ok}` | a `loadcap run` inside this job is there: the lease stays until that has ended too |
| `POST /leases/{id}/leave {place?}` -> `{status: left, position, reason, kept_s}` | gives up waiting. `kept_s`: how long its [place](architecture.md#places-that-are-kept) is kept. Another `status`: it no longer waited, and nothing was changed |
| `GET /sizes?keys=<key>,<key>` -> `{on, learned}` | what is learned for one command: `{ram_gb, cpu_cores, runs, similar, minimum?}` or null |

More fields it sends:

- **`POST /jobs`:** `waiter: {pid, birth}` (itself; when it has ended without having started the command, the job ends), `claims`, `named: false` (the label is only the command line),
  `size_keys`, `size_name`, `unless_short`, `max_cpu`, `max_ram`, `limits_dir`, `resume_parts`, `self_pid`, `self_pgid`, `held_cpu` (Windows: the CPU limit in cores that the command has already). The answer can have `learned`, `short` (the last runs were
  shorter than 10 s, no lease needed), `max_cpu`, `max_ram`, and `elsewhere: true`: the process is in a container with a process list of its own. loadcap then never signals it, and the
  heartbeat's `job_id` says that it is still there; after 10 minutes of silence the job has ended.
- **`POST /jobs/{id}/state`:** `wrapper`, `run_s`, `cpu_s`, `ended_s_ago`, `memory_limit_gb`, `process_alive`, and `direct` with `child: {pid, birth}` for a command that runs without the queue
  because no answer came.
- **`POST /leases`:** `place: {key, agent}` to get a kept place back (the answer then has `asked_at`), and `agent`, which says
  [whose turn](architecture.md#held-back-taking-turns) it takes.

## State shape

The main fields of `GET /state`. There are more, for loadcap itself. "Local" ones are never published.

```
server: {version, started_at, uptime_s, pid, rss_mb, mac_awake, last_wake_at, relay_quarantined, public: false,
         disk_full: the folder it can't write to, or null,
         database_locked: its database, while another program has locked it, or null,
         unsupported: {feature: why this system can't do it},
         relaunch: {allowed, source}, publish: {last_at, last_ok, last_error, site_url, configured}}
mac:    {cpu_pct, cores, gpu_pct, ram_total_gb, ram_available_gb, ram_used_pct, pressure: normal|warn|critical,
         ram_free_gb, ram_file_gb, ram_app_gb (these three on macOS), swap_used_mb, swap_total_mb,
         fans: [{rpm, max}] | null, thermal: nominal|fair|serious|critical | null,
         disk_free_gb (null while no dashboard is open), ts}
guard:  {mode, status: ok|watch|tripped, reason, headroom_gb, free_gb, swap_baseline_mb, last_action, last_action_at,
         asked: null | {job_id, label, why}}
heat:   {limit_rpm, status: ok|over|cooling|no_readings, level: 0-5, since, action}              the fan limit
cpu_cap: {limit_pct, active, duty: share of the time that slowed jobs run, total_pct, controlled_pct, uncontrolled_pct,
         others_pct: other programs, over half a minute | null, unreachable, action, tier3_bg, tier3_sliced,
         jobs: {limit_pct, active, duty, used_pct, action}}                                      jobs: `loadcap cap --jobs-only`
limits: {now: {max_cpu_cores, max_ram_gb, max_mac_jobs, cpu_cap_pct, jobs_cap_pct}, by: {the same: which rule | null},
         rules: [{when, caps, in_force: true|false|null (not known), why}], locked, lock_problem, default_headroom_gb,
         job_ram: can the memory limit of a running job be changed}
free:   {cpu_cores, ram_gb}: what a new job could get now (not in /stream)
cloud:  {colab, kaggle}: the last reported capacity, or null
settings: as GET /settings, without its three extra fields
sessions: [{id, name, task, priority, cwd, status: active|stale|ended, holding, created_at, last_heartbeat, ended_at,
         source, private, leases: [id], jobs: [id], tab_ids: [id]}]
tabs:   [{id, session_id, title, source, private, created_at, updated_at, idea, plan, health, health_checked_at, facts,
         recap, decisions, baselines}]
jobs:   [{id, session_id, tab_id, backend, label, source, private, state, desired, reason, end_reason, exited, released,
         created_at, updated_at, started_at, ended_at, paused_at, wait_s, run_s (these two only for `loadcap run`),
         waited_for: what it mostly waited for | null, waiting_since: only while a relaunch waits,
         step, total_steps, epoch, progress: 0-1 | null, last_checkpoint_at, last_progress_at, compute_s, vram_pct,
         throttle: 0-5, frozen, stop_after_save, can_stop_after_save, cancel_requested, relaunches, needs_mac,
         runs_directly: without the queue, unwaited: nobody waits for it any more, and how that is known | null,
         cwd, resume_cmd, checkpoint_dir, pid, job_token (local),
         max_cpu, max_ram: its own limits | null, max_cpu_by: kernel|pauses | null,
         max_cpu_problem, max_ram_problem: why the limit isn't held now | null,
         use:    null | {asked_cpu_cores, asked_ram_gb, used_cpu_cores, used_ram_gb, over_cpu_cores, over_ram_gb},
         paused: null | {since, by, cpu_cores, ram_gb, slots: [name], waiting, waiting_since}}]
jobs_left_out: how many finished jobs of the last 7 days aren't in jobs
leases: [{id, session_id, job_id, backend, cpu_cores, ram_gb, gpu, vram_gb, disk_gb, est_minutes, slots, guessed, alone,
         status: granted|queued, or released|refused in the last hour, reason, private,
         created_at, granted_at, released_at, waiting_since}]
queue:  [the queued leases in their order, also with position, priority, session_name, held_back]
places: [{id, label, asked_at, until, position, private, held}]: kept for commands that gave up waiting
events: [the last 200, newest first: {id, session_id, tab_id, job_id, msg, level, source, private, created_at}]
flags:  [open warnings: {id, session_id, job_id, tab_id, rule, msg, private, created_at}]
versions: [the last 500], baselines: [...], panels: [...]
metrics: {"<run>|<name>": {run, name, tab_id, source, job_ids, private, points: [[step, value], ...] (at most about 400),
         last, best}}
```

- **`jobs[].use`** is there for a job with a granted lease on this computer. Cores are the average of the last 30 s. `over_...` is null, or a number when the job uses
  much more than it asked for ([how that is measured](architecture.md#what-running-jobs-really-use)).
- **`jobs[].paused`** is there for a paused job that keeps its cores and memory. `waiting` counts the queued jobs that can't start without its end.
- **`queue[].held_back`**: it waits for something else than room, such as Resume or a slot. Those behind it may start first.

<a id="guard-signals-and-relaunch-behaviour-clients-can-rely-on"></a>
## What loadcap does by itself

- **When memory runs short,** the guard asks one job at a time to save and stop. 45 s later it ends it, if it may signal it: SIGTERM, 60 s later SIGKILL. A
  Resume pressed meanwhile counts as soon as memory is free. But a plain command that has been ended by then is over, unless it may be started again
  (below): run it again. [The guard](architecture.md#the-swapram-guard)
- **It starts a job again** (`resume_cmd`, with `/bin/sh`) only after Resume and only if [you have allowed it](configuration.md#relaunch-allow_relaunch).
  Otherwise the job becomes `needs_relaunch`, and its session gets the command `relaunch`.
- **Such a job waits** as `resuming`, with the reason `waiting for resources`, until its old process has ended and its lease is granted. With `declare its resources` in the
  reason, ask for a lease for it first.
- **A Kaggle job** is started again without that permission, because nothing runs on this computer: its `resume_cmd` is a notebook folder, `user/notebook` or `kaggle kernels push -p
  <folder>`, and needs the `kaggle` command.

## Cloud jobs and the relay

Jobs on Colab and Kaggle never reach this API. They read what is wanted from your [relay](relay.md#routes) and leave their progress there; the coordinator collects it.
A cloud job that says nothing for 10 minutes while this computer is awake becomes `needs_relaunch`; a Kaggle notebook that was just started again has 30.
