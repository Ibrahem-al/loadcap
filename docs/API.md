# loadcap coordinator API (contract)

Base URL: `http://127.0.0.1:7777` (bound to 127.0.0.1 only). JSON in, JSON out.
All mutating requests must come from a local origin: Host must be `127.0.0.1:7777` or
`localhost:7777`, and if an `Origin` header is present it must be one of those (or the Vite dev
server `http://localhost:5173`). That blocks other websites from driving the coordinator.

Common record fields: every stored record has `source` (`agent` | `research` | `user`, default
`agent`), optional `private` (bool, default false; private records never leave the Mac),
`created_at` (unix seconds, float). IDs are short strings like `s_ab12cd`, `t_..`, `j_..`, `l_..`.

## Health and state
- `GET /health` → text `ok` (plain text).
- `GET /state` → full state object (see "State shape").
- `GET /stream` → Server-Sent Events. On connect: `event: state` with the full state. Then
  `event: state` (full state, debounced ~250 ms) after any change, and `event: sys` every 2 s with
  `{mac, guard, ts}` (same shape as `state.mac` / `state.guard`).

## Sessions
- `POST /sessions {name, task, priority: 1|2|3, cwd}` → `{session_id}` (cwd is private).
- `GET /sessions` → list.
- `POST /sessions/{id}/heartbeat {status?, capacity?: [Capacity], holding?: str}` →
  `{ok, server_time, commands: [Command], notes: [Note], job_changes: [JobChange],
    flags: [Flag], lease_changes: [LeaseChange], settings: Settings}`. Each item is delivered once.
- `DELETE /sessions/{id}` → session ended (state `ended`), leases released, tabs kept.
- `POST /sessions/{id}/priority {priority}` (local UI) · `POST /sessions/{id}/notes {text}` (note to the
  session, delivered via heartbeat, private) · `POST /sessions/{id}/commands {kind, job_id?, value?}`
  kinds: `pause`, `resume`, `stop_after_save` (alias `stop_after_epoch`), `cancel`, `set_priority`.
- `POST /sessions/{id}/pause`, `POST /sessions/{id}/resume` → pause/resume all of that session's jobs
  (reason `user`).
- `POST /capacity {session_id, backend: colab|kaggle, gpu, gpu_count, vram_total_gb, vram_used_gb,
  runtime_left_min, weekly_quota_left_h, weekly_quota_total_h}` → cloud capacity as reported by a session.

## Tabs
- `POST /tabs {session_id, title, source?}` → `{tab_id}`. `GET /tabs` → list. `GET /tabs/{id}`.
- `PUT /tabs/{id}/idea {idea, why, success}`
- `PUT /tabs/{id}/plan [{step, state: done|running|next|skipped, note}]` (bare array)
- `PUT /tabs/{id}/health [{metric, now, expected, verdict: normal|watch|unusual|not_comparable, why}]`
  (bare array; stored with `checked_at`)
- `POST /tabs/{id}/recap [{msg, source}]` (bare array, 1-4 items, appended with timestamp)
- `PUT /tabs/{id}/facts [{label, value, source}]` (sidebar facts; optional)
- `POST /decisions {tab_id, what, why, source}`

## Jobs (pause/resume state machine)
States: `running` `pausing` `paused` `resuming` `needs_relaunch` `finished`.
Pause reasons: `user` `sleep` `guard` `quota`. `finished` carries `end_reason`
(`done` | `cancelled` | `failed`).
- `POST /jobs {session_id, tab_id?, backend: mac|colab|kaggle, label, resume_cmd, checkpoint_dir,
  needs_mac?: bool, pid?, total_steps?}` → `{job_id, job_token?}` (cloud jobs get a random
  `job_token` for the relay; resume_cmd, checkpoint_dir, pid, job_token are private).
- `GET /jobs` · `GET /jobs/{id}`
- `POST /jobs/{id}/pause {reason?: user}` · `POST /jobs/{id}/resume`
- `POST /pause-all` · `POST /resume-all` (user pauses/resumes everything; resume-all resumes only
  paused jobs, all reasons)
- `POST /jobs/{id}/state {state, reason?, exited?, end_reason?}` (also accepts the bare string body
  `running` or `{"state":"running"}`): used by client.py and sessions to report the actual state.
- `POST /jobs/{id}/progress {step, total_steps?, epoch?, last_checkpoint_at?, compute_s?, vram_pct?,
  metrics?: {name: value}, state?}` → control: `{desired: running|paused, reason, exit_after_save,
  stop_after_epoch, stop_after_save, cancel}` (stop_after_save = stop_after_epoch). client.py calls this every ~3 s from a background thread.
- `GET /jobs/{id}/control` → the same control object.
- `POST /jobs/{id}/stop-after-save` ("Stop after next save": right after the next checkpoint lands the job stops, frees its CPU/RAM and lands paused, reason user, exited; Resume relaunches it) · `POST /jobs/{id}/stop-after-epoch` (old name, same) · `POST /jobs/{id}/cancel` (local UI)

## Leases
- `POST /leases {session_id, job_id?, backend, cpu_cores, ram_gb, gpu: bool, vram_gb, est_minutes}` →
  `{lease_id, status: granted|queued|refused, reason, position}`
- `GET /leases` · `DELETE /leases/{id}`
Scheduler: priority (1 first), then age. Mac leases need: backend on, guard OK, cores free, and
`available_ram - ram still promised to granted leases - ram_gb >= ram_headroom_gb`.
**RAM promise:** a granted Mac lease keeps counting the RAM its job has not allocated yet (free memory
doesn't show it): for a job with a verified process, `ram_gb` minus the private memory footprint (what
Activity Monitor shows; USS where available) of its process tree, never below 0 (if it cannot be read for any of
its processes, nothing is subtracted); for a job with nothing to measure (no pid, or a lease without `job_id`), the full
`ram_gb` until the lease is released.

## Records
- `POST /events {session_id?, tab_id?, msg, level: info|warn|error, source}` · `GET /events?limit=&tab_id=`
- `POST /metrics` single object or list: `{session_id?, tab_id?, job_id?, run, version?, step, name, value,
  source}` · `GET /metrics?run=&name=&tab_id=`
- `POST /versions {artifact, version, kind?: model|dataset|script|config, session_id, tab_id?, where,
  metric, change, source}` (`where` is private)
- `POST /baselines {session_id?, tab_id?, metric, value, source, source_url?, title?, authors?, year?,
  comparable?: bool, setup?, note?, run?}` research numbers (`source=research`) or our own
  results (`source=agent`)
- `POST /panels {session_id?, tab_id?|null, panel_id, title, kind, spec, source, zone?: curves|research|tiles}`
  (upsert by panel_id; tab_id null = Overview zone) · `DELETE /panels/{panel_id}`
  kinds and spec:
  - `line`: `{x_label?, y_label?, series: [{name, source, run?, metric?, points?: [[x,y],...]}]}`
    (series with run+metric are filled from stored metrics)
  - `bar`: `{y_label?, bars: [{label, value, source}]}`
  - `table`: `{columns: [str], rows: [[...]]}`
  - `stat`: `{value, label, sub?}`
  - `text`: `{text}`
  - `comparison`: `{metric, higher_is_better?, rows: [{label, value, source, source_url?, note?}]}`

## Settings
- `GET /settings` · `PUT /settings {partial}`
  `{backends: {mac, colab, kaggle}: bool, ram_headroom_gb: 8, guard_mode: growth|strict,
    swap_growth_mb: 64, pause_cloud_on_sleep: false, keep_warm_minutes: 20, stall_steps: 500,
    public_site_url: "", wake_grace_s: 180}`
  A patch is all-or-nothing. `public_site_url` must be `https://…` or empty (400 otherwise).

## Publishing (low cost by design)
- `POST /publish` → builds the public snapshot and pushes it to the relay (if one is configured, see docs/relay.md). Failure is not 200: 400 (not
  configured), 413 (snapshot over 4 MB) or 502 (relay error), body `{ok: false, error}`.
- `GET /publish/preview` → the exact public snapshot (what a relay would receive). The UI's
  "Preview as friend" uses this.
There is no automatic publishing: a snapshot is sent only by `POST /publish` (the dashboard's Publish button). `publish_auto_minutes` was removed (PUT gives 400).

## Sleep (also used by the test)
- `POST /system/sleep` · `POST /system/wake` (called by the Swift sleep watcher; also used to simulate)

## State shape (GET /state, SSE `state`)
```
{
  server: {version, started_at, pid, rss_mb, uptime_s, mac_awake: bool, last_wake_at, publish:
           {last_at, last_ok, last_error, site_url, auto_minutes, configured: bool}},
  mac: {cpu_pct, cores, ram_total_gb, ram_available_gb, ram_used_pct, pressure: normal|warn|critical,
        swap_used_mb, swap_total_mb, gpu_pct, ts},
  guard: {mode, status: ok|watch|tripped, reason, swap_baseline_mb, headroom_gb, free_gb,
          last_action, last_action_at},
  cloud: {colab: Capacity|null, kaggle: Capacity|null},
  settings: Settings,
  sessions: [{id, name, task, priority, status: active|stale|ended, last_heartbeat, created_at,
              holding: str, leases: [lease_id], jobs: [job_id], tab_ids: [tab_id], cwd (private)}],
  tabs: [{id, session_id, title, source, created_at, updated_at,
          idea: {idea, why, success, source} | null,
          plan: [{step, state, note}], health: [{metric, now, expected, verdict, why, checked_at}],
          health_checked_at, recap: [{msg, source, created_at}], decisions: [{id, what, why, source,
          created_at}], facts: [{label, value, source}], baselines: [Baseline]}],
  jobs: [{id, session_id, tab_id, backend, label, state, reason, end_reason, needs_mac, step,
          total_steps, epoch, progress (0-1|null), last_checkpoint_at, last_progress_at,
          compute_s, vram_pct, stop_after_epoch, cancel_requested, created_at, updated_at,
          resume_cmd/checkpoint_dir/pid/job_token (private)}],
  leases: [{id, session_id, job_id, backend, cpu_cores, ram_gb, gpu, vram_gb, est_minutes,
            status: granted|queued|released|refused, reason, created_at, granted_at}],
  queue: [lease rows with status queued, in scheduling order, with position],
  events: [last 200 events, newest first: {id, session_id, tab_id, msg, level, source, created_at}],
  flags: [open anomaly flags: {id, session_id, job_id, tab_id, rule, msg, created_at}],
  versions: [{id, artifact, version, kind, session_id, tab_id, metric, change, source, created_at}],
  baselines: [Baseline: {id, tab_id, metric, value, source, source_url, title, authors, year,
              comparable, setup, note, run, created_at}],
  panels: [{panel_id, tab_id, title, kind, spec, source, zone, updated_at}],
  metrics: {"<run>|<name>": {run, name, tab_id, source, points: [[step, value], ...] (≤400, downsampled),
            last, best}}
}
```
Private fields (cwd, resume_cmd, checkpoint_dir, pid, job_token, where, notes) are present only
locally; the public snapshot (same shape, built by allowlist) never contains them, nor any record with
`private: true`, nor `settings`/controls. In the public snapshot `server.public = true`.

## Rules added after the security and functionality review
- **Local only:** requests need Host `127.0.0.1:7777`/`localhost:7777` and, if sent, an Origin on the same
  host and port (the Vite dev origins on :5173 only with `LOADCAP_DEV=1`). `Sec-Fetch-Site: cross-site` gets 403
  (except a top-level page load). Every response carries `X-Frame-Options: DENY`,
  `Content-Security-Policy: frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`.
- **Input:** bodies over 2 MB get 413; malformed input gets 400 `{error: "bad input: …"}`; errors are JSON.
  Text fields are stored as strings (objects become JSON text; idea 4000 chars, labels 300, cells 1000).
- **Ids** are 12 hex characters (`j_0123456789ab`).
- **Privacy:** `private` is honoured on the idea (`PUT /tabs/{id}/idea`), on each plan and health item, and on
  leases. Anything owned by a private or deleted session, tab or job (resolved from the database when the
  snapshot is built, including older rows) is left out of the public snapshot, as are derived events and
  anomaly flags. State `events[]` has `job_id`; `flags[]` has `private`. Scrub placeholders: `[path]`
  `[email]` `[ip]` `[secret]` `[host]` `[user]`.
- **Commands:** `POST /sessions/{id}/commands` with a `job_id` of another session gets 400.
  `POST /sessions/{id}/pause` also holds that session's jobs already paused for sleep or awaiting relaunch.
- **Cancel:** a job with no process that never reported finishes at once.
- **Guard:** trips after 2 consecutive bad samples; a RAM trip clears only after 3 samples at headroom + 1 GB.
  It asks the newest lowest-priority Mac job that has a live process to save and stop (each job once per
  trip). If the process is still alive after 45 s, it is force-stopped **only if the coordinator can prove
  it is the job**: (a) a process group this running coordinator started for the job (Resume/relaunch) gets
  SIGTERM to the group, then SIGKILL 60 s later; (b) a pid that client.py reported as itself (`"self_pid":
  true`) gets SIGTERM, then SIGKILL, on that pid only. Each signal is bound to the exact pid and start time
  of that stop request and is cancelled by Resume, re-attachment or recovery. Any other job is
  cooperative-only: no signal; one event and a heartbeat command `{"kind": "stop_job", "job_id", "label",
  "reason": "guard", "text"}` to its session. Process-inspection errors count as unknown, never as exit.
- **Resume/relaunch:** a Mac relaunch waits in `resuming` with reason `waiting for resources` until the old
  process has exited, the guard is not tripped, the backend is on and (if the job had one) a lease of the
  same size is granted. A Resume pressed after a SIGTERM is kept and fulfilled once the job has exited.
- **Leases (extra):** 400 for a finished job or a backend mismatch; `DELETE /sessions/{id}` keeps leases of
  jobs that are still alive; Colab/Kaggle GPU leases respect a reported `gpu_count` (0 = none, unknown = no
  limit) and reserved Kaggle quota.
- **Privacy inputs:** `private` is accepted on capacity entries and on `/jobs/{id}/progress` inline metrics;
  `POST /events` accepts `job_id`.
- **Publishing:** serialized; each snapshot has an increasing `rev` (returned by `POST /publish`); the relay
  stores only a newer rev (409 otherwise; the coordinator adopts the relay's rev and retries once).
- **Kaggle `resume_cmd`:** a folder, a `user/notebook` slug, or `kaggle kernels push -p <folder>` (a missing folder is an error). Each Resume gets a launch generation; a cancelled or superseded launch is never pushed.
- **Housekeeping** (hourly): delivered outbox rows older than 14 days, ended leases older than 30 days and
  resolved flags older than 90 days are deleted. Events and metrics are kept.
- **Relay (public site):** `GET /api/snapshot` with a query string gets 400; unknown job tokens cost one
  database read; `POST /api/job/progress` for a finished job gets 410 and writes nothing (the old path routes now always answer 410) (client.py then
  saves and exits); the drain is per job, so one failure doesn't lose the others' buffers.
  `POST /api/snapshot` stores a snapshot only if its `rev` (body `rev`, else `snapshot.rev`; an integer >= 0,
  400 otherwise) is greater than the stored one (Redis key `snapshot_rev`; checked and written in one `EVAL`).
  A missing rev counts as 0, so a publish without a rev is accepted only while no rev has ever been stored.
  A stale rev gets 409 `{error, rev: stored rev}` and nothing in that request is written; control-only posts
  carry no rev and are not checked.
- **client.py:** every report that carries its pid also sends `"self_pid": true`. A relay URL must be `https://`
  (plain `http://` only for 127.0.0.1/localhost). A metric too big for one relay item (64 KB) is dropped with a
  warning; items the relay didn't store (its `buffered` count) are sent again later. A 404 on progress means the
  coordinator lost the job: client.py registers it again once, without its session if that session is unknown or ended.
- **Environment:** `LOADCAP_HOME` (data folder), `LOADCAP_TEST_PORT`; a non-default instance never reads the
  relay token (`LOADCAP_ALLOW_RELAY_TOKEN=1` to allow), never runs `kaggle` (`LOADCAP_ALLOW_KAGGLE=1`) and never runs the
  sleep watcher.
- **Round 3 (2026-11-30):** heartbeat replies carry `guard: {status, reason}`. `stop_job` carries `stop_gen` and is
  sent at once for a job with no process on record (the guard stays tripped in growth mode until that job
  reports `paused` or is cancelled); `relaunch` carries `launch_gen`; superseded `relaunch`/`stop_job`
  commands are not delivered. A Resume during a guard trip is kept ("will resume when memory is free").
  A cloud job silent for 10 minutes (Mac awake, two complete drains) becomes `needs_relaunch` with flag
  `silent` and `presumed_gone`; Cancel/Pause of a silent job complete. `/jobs/{id}/progress` accepts
  `resumed_from_step` (flag `resume` when a relaunch restarts far behind) and never changes a finished job.
  `POST /metrics {private: true, metrics: [...]}` makes every child private. Public panels keep only the
  documented fields per kind. Relay: `/api/job/control` and `/api/job/progress` take the job token in
  `Authorization: Bearer`; the drain reads, the coordinator applies, then acknowledges (`ack`), so nothing is
  deleted before the Mac has it. Kaggle re-push adds the notebook's own output to `kernel_sources` and client.py
  restores from it.
- **After the real relay test (2026-11-30):** control docs of changed cloud jobs are pushed to the relay within
  about half a second by a loop of their own (`loop_relay`), not with the slow loop's next round (5 s or a whole
  drain round); after a push that could not be made, the next try is 5 s later. A `paused` report that reaches the
  coordinator through the relay for a job that is `needs_relaunch` with `desired: running`, and that does not say
  `exited` or `released`, changes nothing but the time it was last heard from: it comes from a relaunched runtime
  that read the control doc before the Resume had reached the relay and holds at start; it goes on at its next
  poll and then reports `running`. (It used to turn the Resume back into a held pause.)
- **Round 4 (2026-11-30): fan limit and caps (local only, never public).** Settings: `fan_limit`
  `quiet` (2000 RPM) | `balanced` (3500) | `full` (default) | `custom` with `fan_max_rpm` (1500-7000);
  `max_mac_jobs` (granted Mac leases at once, 0 = no cap), `max_cpu_cores`, `max_ram_gb` (0 = no cap),
  `mac_gpu_slots`. A helper (`fanwatch`, ~0.005 % CPU, ~6 MB) reports fan RPMs and the thermal
  state every 5 s: `state.mac.fans`, `state.mac.thermal`, `state.heat {limit_rpm, status, level, since,
  action}`, `jobs[].throttle`. Over the limit for 30 s: Mac jobs the coordinator may signal are moved to
  background priority, then run in 2 s slices at 75/50/35/20 % (one step a minute, back down after 60 s
  under limit − 300 RPM); after 3 minutes at the floor the lowest-priority job is paused with reason `heat`
  (cooperative jobs get `stop_job` with `reason: "heat"`), and heat pauses resume one by one after 5 quiet
  minutes. While over, new Mac leases queue. Processes listed by the peer throttler are left to the battery guard.
  Nothing is ever left stopped (a watchdog sends SIGCONT if the coordinator dies). Other round-4 rules:
  `cwd` on `POST /jobs` (relaunch needs it); control docs carry `expected_step`, `fresh_start` and, for
  Kaggle, `kaggle_slug`; a relaunch with no checkpoint holds with reason "no checkpoint found; press Resume
  to start fresh"; a pid-less Mac job whose session went stale is given up on after 10 minutes of a guard
  stop (flag `unconfirmed`); bad relay rows are quarantined, not fatal; relay metrics are refused with 429
  at the cap instead of evicting, and client.py spools them; wrapper `private` applies to all children; JSON
  nested deeper than 64 levels gets 400.
- **Round 5 (2026-11-30):** setting `publish_pre_2026_11_30` (bool, default false): records written before
  the privacy fixes (health, plan, facts, recaps, metrics before the recorded boundary) stay off the public
  site until you turn it on. Control docs carry `throttle` (0-5) and `accept_older`; Kaggle relay docs carry
  `keep_warm_minutes: null` (a paused Kaggle job is never released). A job that resumes more than 15 minutes
  of work behind is held ("resumed from an older checkpoint …; press Resume to continue from it").
  `heat.status` can be `no_readings` (fan monitor unavailable; limit suspended after 30 min). A custom fan
  limit below the fans' minimum + 300 RPM is refused. `GET /jobs?state=&before=&limit=` pages history; jobs
  carry `ended_at`, `waiting_since`, `relaunches`. The relay keeps progress (newest 50), events and state
  items (never evicted; 429 when full) and metrics in separate lists. The old token-in-path relay routes
  answer 410 ("this notebook's client.py is outdated"). Fan-limit throttling never touches processes run by
  a peer throttler (LOADCAP_PEER_PIDS_CMD), and only continues processes it stopped.
