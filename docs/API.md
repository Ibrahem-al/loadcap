# loadcap coordinator API

Base URL: `http://127.0.0.1:7777` (the coordinator binds `127.0.0.1` only; another port with
`LOADCAP_PORT`). JSON in, JSON out, unless stated otherwise. There is no authentication: the API accepts
only local requests (see [Local-only rules](#local-only-rules)). The routes are defined in
`loadcap/app.py`; the behaviour behind them is in `loadcap/core/`.

Many records include `source` (`agent` | `research` | `user`; anything else is
stored as `agent`, and baselines default to `research`), optional `private` (bool, default false; private
records are excluded from public snapshots) and `created_at` (Unix seconds, float). Sessions, tabs,
jobs and leases have IDs with a prefix and 12 hex characters, for example `s_0123456789ab` (session), `t_` (tab), `j_` (job), `l_` (lease).

Most errors return `{"error": "..."}` with a 4xx or 5xx status. An invalid query parameter type
can return 422 with a `detail` array. Requests blocked by the [local-only rules](#local-only-rules)
return 403 in plain text.

## Health and state

- `GET /health` -> plain text `ok`.
- `GET /state` -> the full local state (see [State shape](#state-shape)).
- `GET /prometheus` -> machine, guard, cap and queue gauges in the Prometheus text exposition format
  (`text/plain; version=0.0.4`), for an existing Prometheus or Grafana:

  ```
  loadcap_cpu_percent               CPU used, percent of the whole machine
  loadcap_ram_available_bytes       RAM available now
  loadcap_ram_total_bytes           RAM on the machine
  loadcap_swap_used_bytes          swap in use
  loadcap_swap_total_bytes         swap configured
  loadcap_memory_pressure          0 normal, 1 warn, 2 critical
  loadcap_guard_status             0 ok, 1 watch, 2 tripped
  loadcap_guard_active             1 while the guard is tripped or has paused a job
  loadcap_guard_ram_headroom_bytes  free RAM the guard wants kept
  loadcap_guard_ram_free_bytes     free RAM at the last sample
  loadcap_cpu_cap_limit_percent    the CPU cap (0: none)
  loadcap_cpu_cap_duty            how much of the time capped processes run (1: always)
  loadcap_cpu_cap_active          1 while the CPU cap holds anything back
  loadcap_fan_limit_rpm           the fan limit (0: none)
  loadcap_fan_limit_level         how far the fan limit slows jobs, 0-5
  loadcap_jobs{state="..."}       jobs per state (only the state is a label; finished counts all past jobs)
  loadcap_leases{status="granted|queued"}
  ```

  Every metric has its `# HELP` and `# TYPE` line. Labels are low-cardinality and fixed: no job,
  session or backend labels, no free text in a label value. It is a local endpoint like every other
  one: Prometheus must scrape it with `Host: 127.0.0.1:<port>` (a scrape config such as
  `targets: ["127.0.0.1:7777"]` sends exactly that). `GET /metrics` is something else: the stored
  training metrics.
- `GET /stream` -> Server-Sent Events. On connect: `event: state` with the full state. Then
  `event: state` (full state, at most every 250 ms) after any change, and `event: sys` with
  `{mac, guard, heat, cpu_cap, ts}` every round of the fast loop (2 s, or 1 s while a CPU cap or the fan
  limit is active). A `: keepalive` comment is sent after 15 s without events.

## Sessions

- `POST /sessions {name, task, priority: 1|2|3, cwd, source?, private?}` -> `{session_id}`.
  Priority 1 = someone is waiting, 2 = normal (default), 3 = background. `cwd` is local only.
- `GET /sessions` -> active and stale sessions, plus sessions ended in the last 24 hours.
- `POST /sessions/{id}/heartbeat {holding?: str, capacity?: Capacity | [Capacity], keepalive?: bool}` ->
  `{ok, server_time, commands: [Command], notes: [Note], job_changes: [JobChange], flags: [Flag],
  lease_changes: [LeaseChange], settings, guard: {status, reason}, heat: {status, level},
  cpu_cap: {limit_pct, active, duty}}`.
  Send one at least every 30 s; after 120 s without one the session is `stale` and its leases are
  released unless their jobs are still alive. A normal heartbeat consumes the outbox.
  With `"keepalive": true` (the training client and `loadcap run`), nothing is consumed. The reply
  includes `unread_notes` and `unread_commands` counts and repeats pending job and lease changes.
  Notes, commands and flags wait for a normal heartbeat or a consuming inbox read.
- `GET /sessions/{id}/inbox?peek=1` -> undelivered items without consuming them (`peek=0` consumes).
- `DELETE /sessions/{id}` -> the session is `ended`; its leases are released, except leases whose jobs
  are still alive (those go when the job stops). Tabs are kept.
- `POST /sessions/{id}/priority {priority}` -> `{ok, priority}`.
- `POST /sessions/{id}/notes {text}` -> a note to the session, delivered with its next heartbeat
  (local only).
- `POST /sessions/{id}/commands {kind, job_id?, value?}`. Kinds: `pause`, `resume`, `stop_after_save`
  (alias `stop_after_epoch`), `cancel`, `set_priority`. `set_priority` changes the session priority to
  `value`. With a `job_id` the other commands act on that job,
  which must belong to the session (400 otherwise); without one, `pause` and `resume` act on all of the
  session's jobs.
- `POST /sessions/{id}/pause`, `POST /sessions/{id}/resume` -> pause (reason `user`) or resume all of the
  session's jobs. Pause also puts the user hold on jobs already paused for sleep or the guard and on jobs
  waiting to be relaunched, so nothing resumes them automatically.
- `POST /capacity {session_id, backend: colab|kaggle, gpu, gpu_count, vram_total_gb, vram_used_gb,
  runtime_left_min, weekly_quota_left_h, weekly_quota_total_h, private?}` -> cloud capacity as a session
  reports it. A heartbeat can carry the same entries in `capacity`.

Heartbeat commands a session should act on (kind): `stop_job` (stop now and report `paused`; carries
`stop_gen` and `reason`: `guard`, `heat` or `user`), `stop_after_epoch` (stop right after the next
checkpoint), `cancel`, `relaunch` (carries `launch_gen`), `set_priority`. Commands that were overtaken
before delivery (the job was resumed, paused, cancelled or relaunched again) are not delivered.

## Tabs and research records (optional, for the dashboard)

- `POST /tabs {session_id, title, source?, private?}` -> `{tab_id}`. `GET /tabs` -> list.
  `GET /tabs/{id}`. `DELETE /tabs/{id}` deletes the tab with its recaps, decisions, baselines and panels.
- `PUT /tabs/{id}/idea {idea, why, success, source?, private?}`
- `PUT /tabs/{id}/plan [{step, state: done|running|next|skipped, note, private?}]` (a bare array, or
  `{private?, plan: [...]}` or `{private?, steps: [...]}`; an item may also be a plain string)
- `PUT /tabs/{id}/health [{metric, now, expected, verdict: normal|watch|unusual|not_comparable, why,
  private?}]` (a bare array, or `{private?, health: [...]}` or `{private?, rows: [...]}`; stored with
  `checked_at`)
- `PUT /tabs/{id}/facts [{label, value, source, private?}]` (a bare array, or `{private?, facts: [...]}`)
- `POST /tabs/{id}/recap [{msg, source}]` (a bare array, one object, or `{private?, items: [...]}`; at
  most 4 items are kept per call, appended with a timestamp)
- `POST /decisions {tab_id, what, why, source}`

A `private: true` on a wrapper object applies to every item in it.

## Jobs

States: `running`, `pausing`, `paused`, `resuming`, `needs_relaunch`, `finished`. Pause reasons: `user`,
`sleep`, `guard`, `quota`, `heat`. `finished` carries `end_reason`: `done`, `failed`, `cancelled`,
`stopped`, `refused` (its lease was, `reason` says why), `not_started` (the command could not be started, `reason` says
why) or `unknown` (the command of a `loadcap run` ended and nobody could say how: check its output).
See [architecture.md](architecture.md#the-job-state-machine) for the transitions.

- `POST /jobs {session_id, tab_id?, backend: mac|colab|kaggle, label, resume_cmd?, checkpoint_dir?,
  cwd?, needs_mac?, pid?, self_pid?, self_pgid?, total_steps?, source?, private?, size_keys?, size_name?, waiter?}` ->
  `{job_id, state, job_token?, learned?}`. Use `backend: mac` for any local job, also on Linux. Cloud jobs get a
  random `job_token` for the optional relay. `resume_cmd`, `checkpoint_dir`, `cwd`, `pid` and
  `job_token` are local only. `cwd` must be an absolute path; a relaunch runs `resume_cmd` there.
  `self_pid: true` means "this pid is the reporting process itself" (the training client and
  `loadcap run` send it; `loadcap run` also sends `self_pgid: true` for the command's process group);
  only then may the coordinator signal it. The coordinator cannot verify who sends this: it binds the pid
  to its creation time so a stale or reused pid is never signalled, but it is not authentication.
  `size_keys` (one or two hex hashes: the exact command, then its test family) and `size_name` (a program name)
  let the coordinator measure the job; `learned: {ram_gb, cpu_cores, runs, similar}` is what earlier runs with
  these keys used, left out when there are none. `similar`: from the second key.
  `waiter: {pid, birth}` is the `loadcap run` process that waits to start the command (`birth`: `loadcap/process_id.py`);
  when it has ended before the job has a pid, the job is finished and its lease released. When the command has ended and
  the waiter is gone without a word, the job is `finished` with `end_reason: unknown`.
- `GET /jobs` -> the jobs in the state (active ones, and finished ones from the last 7 days).
  `GET /jobs?state=finished&limit=10` returns the ten most recent finished jobs. Omit `state` for all
  states. With any of these parameters, `limit` defaults to 50 (range 1-200) and older jobs are included.
  For the next page, add `before` with the last row's `ended_at` (Unix seconds), or `updated_at` if
  `ended_at` is null. Only rows strictly before that time are returned.
- `GET /jobs/{id}` -> one job.
- `POST /jobs/{id}/pause {reason?}` (default `user`) -> the control object. A process group the
  coordinator launched is frozen in place (SIGSTOP); other jobs are asked to pause and confirm.
- `POST /jobs/{id}/resume` -> the control object.
- `POST /jobs/{id}/stop {reason?}` -> stop a Mac job and free its memory: SIGTERM (and SIGKILL 30 s later
  if it is still running) if the coordinator may signal it, otherwise a `stop_job` command to its
  session. It lands `paused` with reason `user` and `exited`; Resume relaunches it when relaunch is
  enabled (below), otherwise asks its session to. For a cloud job, Stop
  is a pause with save-and-exit.
- `POST /jobs/{id}/stop-after-save` -> "Stop after next save": right after the job's next checkpoint it
  stops, frees its CPU and RAM and lands `paused` (reason `user`, exited). `POST /jobs/{id}/stop-after-epoch`
  is the older name for the same. 409 for a job that cannot report a save: a plain `loadcap run` command
  (`can_stop_after_save: false` in the job).
- `POST /jobs/{id}/cancel` -> cancel. A job with no process that could confirm (no pid that ever
  reported, a process that is gone, or silent for 10 minutes) finishes at once.
- `POST /pause-all`, `POST /resume-all` -> `{ok, jobs}`: pause (reason `user`) or resume every job that
  can be. `direct` in the answer to `pause-all`: so many commands run without the queue and go on.
- `POST /jobs/{id}/state {state, reason?, exited?, released?, end_reason?, pid?, self_pid?, cwd?,
  process_alive?, run_s?, cpu_s?, ended_s_ago?, memory_limit_gb?, private?}` (or the bare string body `"running"`) -> the control object. Reports the job's actual
  state. A `finished` job is never reopened by a late report; one that ended `unknown` takes over `done` or `failed` from
  its `loadcap run`. `reason` with `finished` says [why it ended that way](agent-integration.md#how-a-run-can-end). `run_s` and
  `cpu_s` (seconds the command ran, and its CPU time) are used for learned sizes, and `run_s` is kept with the job.
  `ended_s_ago`: the command ended this many seconds before the report.
  `direct: true` with `running`: `loadcap run` got no answer and runs its command without the queue. The job stays `running`
  with a `reason` until the command has ended, holds no lease, and answers 409 to pause, resume, stop and cancel. Without
  `child` the command has not been started yet: a job that the user has cancelled, stopped or paused stays so, and `loadcap run`
  reads that in the answer and doesn't start it. With `child: {pid, birth}` it runs, so such a job is `running` again.
  `memory_limit_gb`: `loadcap run` ended the command at this limit (`--max-ram`), so nothing is learned from the run.
  `private: true` makes the job private, also when it was created as a public one; nothing makes it public again.
- `POST /jobs/{id}/progress {step, total_steps?, epoch?, last_checkpoint_at?, compute_s?, vram_pct?,
  pid?, self_pid?, self_pgid?, resumed_from_step?, metrics?: {name: value}, run?, private?, state?}` ->
  the control object. The training client calls this about every 3 s from a background thread.
- `GET /jobs/{id}/control` -> the control object.

The **control object**: `{job_id, state, desired: running|paused, reason, exit_after_save,
stop_after_epoch, stop_after_save, cancel, expected_step, fresh_start, accept_older, throttle,
min_restore_step}`. `throttle` (0-5) says how far the fan limit or CPU cap slows the job right now.
`expected_step` is the last step the coordinator knows of; a relaunched run that finds no checkpoint
although it is above 0, or that restores a step below `min_restore_step` (more than 15 minutes of work
behind), is held until you press Resume again (which sets `fresh_start` or `accept_older`).

## Leases

- `POST /leases {session_id, job_id?, backend, cpu_cores, ram_gb, gpu: bool, vram_gb, est_minutes,
  private?, guessed?}` -> `{lease_id, status: granted|queued|refused, reason, cpu_cores, ram_gb, alone, position?}`. Sizes must be finite
  numbers >= 0. An ended session gives 409. A `job_id` must belong to the session, must
  not be finished and must run on the same backend (400 otherwise). `guessed` lists the sizes (`cpu_cores`,
  `ram_gb`) that nobody declared: they are cut to fit instead of being refused
  ([Leases and admission](architecture.md#leases-and-admission)); the reply has the sizes after that.
  `alone` (also in `GET /leases`): null, or the GB expected to stay free next to a job that was
  [started below the headroom](architecture.md#a-job-that-fits-only-without-the-headroom).
  `place: {key, agent}` (optional, `loadcap run` sends it): if a [place is kept](architecture.md#places-that-are-kept)
  for this command, the lease gets it, and the reply has `asked_at`, when it was first asked for.
- `GET /leases` -> granted and queued leases. Queued ones also have `waiting_since` and `position`, and local
  ones `free: {ram_gb, cpu_cores}` (what a new lease could get now) and `held_by: [{job_id, label, since,
  cpu_cores, ram_gb}]` (the granted local leases, largest first).
- `GET /sizes` -> `{on, sizes: [{name, ram_gb, cpu_cores, runs, updated_at}]}`: what was learned from earlier
  runs. `DELETE /sizes` -> `{ok, forgotten}`.
- `GET /leases/check?cpu_cores=2&ram_gb=3&gpu=false` -> `{status: granted|queued|refused, reason}`: what a local
  (`mac`) lease of that size would get if it were asked for now at normal priority. A dry run: nothing is
  stored, queued or logged, and the answer is not a reservation.
- `DELETE /leases/{id}` -> release.
- `POST /leases/{id}/leave {place?: {key, agent}}` -> give up waiting: `{status: "left", position, reason, kept_s}`. The lease
  and its job have ended; `kept_s` is how long the place in the queue is kept (0: it is not). If the lease is not queued any
  more, nothing changes and the answer is `{status: granted|released|refused, reason, cpu_cores, ram_gb, alone}`.

Granted leases are announced in the session's `lease_changes`. Admission rules (RAM headroom, caps, the
guard, the fan limit, cloud GPU quota) are described in
[architecture.md](architecture.md#leases-and-admission).

## Records

- `POST /events {session_id?, tab_id?, job_id?, msg, level: info|warn|error, source, private?}`.
  `GET /events?limit=100` returns the newest first. Filter by `tab_id` if needed.
- `POST /metrics` with a single object, a list, or `{private?, session_id?, tab_id?, job_id?, metrics:
  [...]}`: each metric is `{session_id?, tab_id?, job_id?, run, version?, step, name, value, source}`.
  A wrapper with `private: true` makes all its metrics private. Its owner IDs fill in any missing IDs on each metric.
  `GET /metrics?limit=5000`
  returns stored rows ordered by step. Optional filters are `run`, `name` and `tab_id`.
- `POST /versions {artifact, version, kind?: model|dataset|script|config, session_id, tab_id?, where,
  metric, change, source}` (`where` is local only).
- `POST /baselines {session_id?, tab_id?, metric, value, source, source_url?, title?, authors?, year?,
  comparable?: bool, setup?, note?, run?}`: published numbers (`source: research`) or your own results
  (`source: agent`).
- `POST /panels {session_id?, tab_id?|null, panel_id, title, kind, spec, source, zone?:
  curves|research|tiles}` (upsert by `panel_id`; `tab_id` null = Overview). `DELETE /panels/{panel_id}`.
  Kinds and spec:
  - `line`: `{x_label?, y_label?, series: [{name, source, run?, metric?, points?: [[x, y], ...]}]}`
    (series with `run` and `metric` are filled from stored metrics)
  - `bar`: `{y_label?, bars: [{label, value, source}]}`
  - `table`: `{columns: [str], rows: [[...]]}`
  - `stat`: `{value, label, sub?}`
  - `text`: `{text}`
  - `comparison`: `{metric, higher_is_better?, rows: [{label, value, source, source_url?, note?}]}`

Text fields are stored as strings (an object becomes its JSON text, with credential-like keys redacted
first) and cut to a length limit.

## Settings

- `GET /settings` -> all settings, and `approx_command`: the real path of the `loadcap` command of the coordinator's
  own installation when it takes `--approx-cpu`/`--approx-ram`, else null. The [hook](agent-integration.md#the-hook-wrapping-heavy-commands-automatically)
  uses it. It is not a setting: `PUT` ignores it and it is never stored or published.
- `PUT /settings {partial}` -> all settings after the change. All or nothing: the whole patch is
  validated first (400 with a message on any invalid value), then written in one transaction. Unknown
  keys are ignored. `publish_auto_minutes` was removed and gives 400 (publishing is manual).
  `allow_relaunch` gives 403: only the user can change it, outside the API.

Every setting, its default and its validation are listed in
[configuration.md](configuration.md#settings).

## Publishing to the optional relay (manual only)

- `POST /publish` -> builds the public snapshot and sends it to the relay configured in
  `public_site_url`, authenticated with the relay token. Success: `{ok: true, bytes, rev}`. Failure is
  not 200: 400 (not configured), 413 (snapshot over 4 MB, nothing sent) or 502 (relay error), body
  `{ok: false, error}`.
- `GET /publish/preview` -> the current public snapshot, without the `rev` assigned at publish time.

There is no automatic publishing: a snapshot is sent only by `POST /publish`. Snapshots are sent one at a
time and carry an increasing `rev`; the relay stores a snapshot only if its `rev` is higher than the one
it holds (409 otherwise, after which the coordinator continues above the relay's `rev` and retries
once). See [relay.md](relay.md).

## Sleep and wake

- `POST /system/sleep` -> pauses Mac jobs for sleep and waits up to about 20 s for jobs with a process to
  confirm. `{ok, jobs: {job_id: state}}`.
- `POST /system/wake` -> resumes jobs paused for sleep. `{ok, resumed}`.

The sleep watcher calls these; they can also be called to simulate sleep and wake.

## State shape

Main fields of `GET /state` and the SSE `state` event (local records can have additional fields):

```
{
  server: {version, started_at, pid, rss_mb, uptime_s, relay_quarantined, mac_awake, last_wake_at,
           public: false, relaunch: {allowed, source},
           publish: {last_at, last_ok, last_error, site_url, configured}},
  mac: {cpu_pct, cores, ram_total_gb, ram_available_gb, ram_free_gb?, ram_file_gb?, ram_app_gb? (macOS), ram_used_pct, pressure: normal|warn|critical,
        swap_used_mb, swap_total_mb, gpu_pct, ts, fans: [{rpm, max}] | null,
        thermal: nominal|fair|serious|critical | null},
  guard: {mode, status: ok|watch|tripped, reason, swap_baseline_mb, headroom_gb, free_gb,
          last_action, last_action_at},
  heat: {limit_rpm, status: ok|over|cooling|no_readings, level: 0-5, since, action},
  cpu_cap: {limit_pct, active, duty, total_pct, controlled_pct, uncontrolled_pct, unreachable, action,
            tier3_bg, tier3_sliced},
  cloud: {colab: Capacity | null, kaggle: Capacity | null},
  settings: Settings,
  sessions: [{id, name, task, priority, status: active|stale|ended, last_heartbeat, created_at,
              holding, ended_at, source, private, leases: [granted lease_id], jobs: [job_id], tab_ids: [tab_id], cwd (local)}],
  tabs: [{id, session_id, title, source, private, created_at, updated_at, idea | null, plan: [...], health: [...],
          health_checked_at, recap: [...], decisions: [...], facts: [...], baselines: [...]}],
  jobs: [{id, session_id, tab_id, backend, label, source, private, state, desired, reason, end_reason, needs_mac, step,
          total_steps, epoch, progress (0-1 | null), last_checkpoint_at, last_progress_at, compute_s,
          vram_pct, throttle (0-5), frozen, stop_after_save, can_stop_after_save, cancel_requested, relaunches, ended_at,
          started_at, wait_s, run_s (of a `loadcap run`: the command's start, its wait before and its run time, or null),
          waiting_since, created_at, updated_at, resume_cmd/checkpoint_dir/cwd/pid/job_token (local)}],
  leases: [{id, session_id, job_id, backend, cpu_cores, ram_gb, gpu, vram_gb, est_minutes,
            status: granted|queued|released|refused, reason, private, alone, created_at, granted_at, released_at, waiting_since}],
  queue: [queued leases in scheduling order, with position, priority, session_name, waiting_since],
  places: [places kept for commands that gave up waiting: {id, label, asked_at, until, position, private} (local)],
  events: [last 200 events, newest first: {id, session_id, tab_id, job_id, msg, level, source, private,
           created_at}],
  flags: [open anomaly flags: {id, session_id, job_id, tab_id, rule, msg, private, created_at}],
  versions: [latest 500], baselines: [...], panels: [...],
  metrics: {"<run>|<name>": {run, name, tab_id, source, private, points: [[step, value], ...] (downsampled to at most
            401 points, including the last step), last, best}}
}
```

The **public snapshot** (`GET /publish/preview`, and what `POST /publish` sends) has the same general
shape but is built by allowlist: `server.public` is true; there are no `settings`, `heat`, `cpu_cap`,
local-only fields (`cwd`, `resume_cmd`, `checkpoint_dir`, `pid`, `job_token`, `where`, notes), no record
marked `private` and nothing owned by a private or deleted session, tab or job. Text is scrubbed (best
effort) of paths, host and user names, e-mail addresses, private IP addresses, tokens and
credential-bearing URL parameters, which are replaced by placeholders such as `[path]`, `[email]`,
`[ip]`, `[secret]`, `[host]` and `[user]`. A job whose label is only its command line is published as what loadcap knows it as
("cargo build"), or as "a job without a label". A pause for the fan limit is published without its reason.
Records written by older versions before the visibility boundary are withheld unless the
`publish_pre_2026_11_30` setting is on.

## Local-only rules

- The coordinator binds `127.0.0.1`. Requests need `Host: 127.0.0.1:<port>` or `localhost:<port>`
  (against DNS rebinding) and, if an `Origin` header is sent, an origin on the same host and port. The
  Vite dev server origins on port 5173 are accepted only when the coordinator runs with `LOADCAP_DEV=1`.
- A request a browser marks `Sec-Fetch-Site: cross-site` is refused (403), except a plain top-level page
  load (`GET`, `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Dest: document`). curl and Python clients send no
  such header.
- Every response carries `X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'` and
  `X-Content-Type-Options: nosniff`.
- Request bodies over 2 MB get 413. JSON nested deeper than 64 levels gets 400. The body parser treats
  non-JSON text as a string and reads `NaN` and `Infinity` in JSON as null.

## Guard, signals and relaunch (behaviour clients can rely on)

- The guard trips after 2 consecutive bad samples; a RAM trip normally clears after 3 samples at headroom
  + 1 GB. [A job admitted below the headroom](architecture.md#a-job-that-fits-only-without-the-headroom)
  has lower thresholds. The guard asks one job at a time to save and stop (first
  [one that uses far more memory than it asked for](architecture.md#whom-the-guard-asks-first), then the newest job of the
  lowest-priority session; each job once per trip). After 45 s a job still running is force-stopped only if
  the coordinator can prove it is the job: a process group it started (SIGTERM to the group, SIGKILL 60 s later) or a pid the training
  client reported as itself (SIGTERM, then SIGKILL, to that pid only). Each signal is bound to the exact
  pid and creation time of that stop request and is cancelled by Resume or re-attachment. Any other job
  gets a `stop_job` command instead. Process-inspection errors count as unknown, never as exit.
- A Resume pressed while the guard needs a job stopped is kept and carried out when memory is free.
- The coordinator relaunches a local job from its `resume_cmd` (with `/bin/sh`) only when the user enabled
  relaunch outside the API: `LOADCAP_ALLOW_RELAUNCH=1` or `"allow_relaunch": true` in
  `LOADCAP_HOME/config.json` (see configuration.md). `PUT /settings {"allow_relaunch": ...}` answers 403.
  `GET /state` shows it as `server.relaunch: {allowed, source}`. While it is off, Resume of an exited job
  sets `needs_relaunch` with a reason that says so and sends the job's session a `relaunch` command.
- A Mac relaunch waits in `resuming` with reason `waiting for resources` until the old process has
  exited, the guard is not tripped, the Mac backend is on and, if the job had a lease, a lease of the same
  size is granted. Under an active cap, a relaunch of a job whose resources were never declared waits with
  reason `declare its resources: POST /leases for this job first`.
- A job that resumes more than 15 minutes of work behind its last known step, or finds no checkpoint at
  all, is held with an explanatory reason until you press Resume again.
- A Kaggle `resume_cmd` is a notebook folder, a `user/notebook` slug, or `kaggle kernels push -p <folder>`
  (a missing folder is an error). Each Resume is its own launch generation; a cancelled or superseded
  launch is never pushed. Kaggle re-pushes need the `kaggle` CLI.

## Cloud jobs and the relay

Cloud jobs (Colab, Kaggle) never talk to the coordinator directly. They read their control document from
the optional relay and buffer progress there; the coordinator pushes control documents and drains
progress. These `/api/` routes are on the relay, not the coordinator. The training client routes take the job token in an `Authorization: Bearer`
header: `GET /api/job/control` and `POST /api/job/progress` (410 for a finished job, 429 with the refused
items when the job's buffer is full). The coordinator uses `POST /api/snapshot` (control documents and
snapshots) and `POST /api/progress-drain` with the relay token. A cloud job silent for 10 minutes while
the machine is awake (and two complete drains covered it) becomes `needs_relaunch` with the flag
`silent`. Details: [relay.md](relay.md).
