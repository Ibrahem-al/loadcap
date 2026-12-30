---
name: loadcap
description: "Use when running anything heavy or long on this machine (builds, test suites, browser loops, renders, encodes, data processing, ML training) while other agents or jobs may be running: lease CPU/RAM through the local loadcap coordinator with `loadcap run`, keep long jobs pausable, and never push the machine into swap."
---

# loadcap

loadcap is a local compute governor at `http://127.0.0.1:7777` (state in `~/.loadcap`). It hands out
CPU, RAM and GPU leases, queues work when the machine is full, runs jobs in their own process group so
it can slow, freeze or stop exactly them, and stops the lowest-priority job before the machine swaps.
Its dashboard is the same URL in a browser. Full API: `docs/API.md` in the loadcap repository.

## 1. Heavy shell commands: `loadcap run`

Anything likely to use more than 2 cores, more than 2 GB of RAM, a GPU, or more than a minute:

```bash
loadcap run --cpu 4 --ram 6 --label "next build (web)" -- npm run build
loadcap run -- pytest -n 4          # no flags: learned from earlier runs, else the usual size
```

`loadcap run` starts the coordinator if needed, waits while the lease is queued, runs the command in a
new process group, keeps its exit code, and releases the lease when it ends. Estimate peak RAM honestly;
the scheduler admits work against free RAM minus a headroom (by default 15 % of the machine's RAM, between
1.5 and 8 GB). If the coordinator cannot start, `loadcap run` runs the command directly; if the `loadcap`
command itself is missing, run the command without it.

`--ram` only reserves. For a command that might run away (a leaking test), add `--max-ram 8`: it is ended with everything it started
when it uses more than 8 GB. Exit code 122 means exactly that; don't repeat the command unchanged, find what needs the memory.

Controls: `loadcap status`, `loadcap pause|resume|stop|cancel <job_id>`, `loadcap cap <pct|off>` (live CPU cap),
`loadcap fan quiet|balanced|full|<rpm>`. When the user asks to slow things down, use these; never
write a separate throttling script. Pass these rules to subagents that run heavy commands.

## 2. Long-running work you manage yourself (the HTTP API)

1. `POST /sessions {"name", "task", "priority": 1|2|3, "cwd"}` -> `session_id` (1 = someone is waiting,
   3 = background).
2. Heartbeat at least every 30 s: `POST /sessions/{id}/heartbeat {}`. The reply carries `commands`,
   `notes`, `job_changes`, `lease_changes` and `guard`. Background loops must send `{"keepalive": true}`
   so they don't consume notes meant for the agent; `GET /sessions/{id}/inbox?peek=1` reads without
   consuming.
3. `POST /jobs {"session_id", "backend": "mac", "label", "resume_cmd", "cwd", "checkpoint_dir"}` ->
   `job_id`. (`backend` is `mac` for any local job, on Linux too.)
4. `POST /leases {"session_id", "job_id", "backend": "mac", "cpu_cores", "ram_gb", "gpu", "est_minutes"}`.
   `granted`: run it. `queued`: don't; `lease_changes` says when it is granted. `refused`: it can never fit
   (or exceeds a cap); shrink it. `DELETE /leases/{id}` when done.
5. Report the process: `POST /jobs/{id}/progress {"pid", "step", "total_steps"}`. A process group the
   coordinator launched (Resume with a `resume_cmd`, or `loadcap run`) can be frozen, slowed and stopped
   by the coordinator itself; anything else gets a `stop_job` command that your session must act on.
6. `POST /jobs/{id}/state {"state": "finished"}` and `DELETE /sessions/{id}` when the work is done.

## 3. Pause, resume and the guard

Each job has one state: `running`, `pausing`, `paused`, `resuming`, `needs_relaunch`, `finished`. Pause and
resume only through the coordinator (`POST /jobs/{id}/pause|resume|stop`, `POST /pause-all`,
`/resume-all`), never by signalling processes yourself, so the dashboard stays correct.

- Pause reasons: `user` (only the user resumes it), `sleep` (resumed on wake), `guard` (memory),
  `heat` (fans over the user's limit; resumed when it is quiet again).
- The swap/RAM guard trips on new swap growth (or any swap in strict mode), critical memory pressure, or
  free RAM below the headroom. It then refuses new leases and asks one job to save and stop: the one that
  uses far more memory than it asked for, otherwise the newest low-priority one. A job that does not stop
  within 45 s is sent SIGTERM, then SIGKILL, but only if the coordinator can prove it owns that process
  (process group it launched, or a pid the training client reported, bound to its start time).
- Heartbeat commands to act on: `stop_job` (stop now, then report `paused`), `stop_after_epoch` (stop right
  after the next checkpoint), `cancel`, `relaunch`, `set_priority`. Acknowledge with `POST /events`.

## 4. Training loops: the client

`loadcap/client.py` (standard library only; copy it into Colab or Kaggle notebooks as `loadcap_client.py`)
checkpoints by compute time (at most 15 minutes of work at risk), restores exact state including RNG and
dataloader position, and honours pause / stop / cancel at each step:

```python
from loadcap import client as lc
ctl = lc.init(label="resnet18-cifar", checkpoint_dir="./ckpt", total_steps=10000,
              resume_cmd="python train.py")
state = {"model": model, "optimizer": opt, "step": 0, "epoch": 0, "batch": 0}
ctl.restore(state)
for batch in loader:
    ...
    ctl.log(loss=loss.item())
    ctl.step(state)
ctl.finish(state)
```

Prove resume works before a long run: `python -m loadcap.selftest` kills a run with SIGKILL, resumes it,
and compares the weights with an uninterrupted run.

## 5. Records and the dashboard (optional)

`POST /events`, `/metrics`, `/versions`, `/decisions`, `/baselines`, `/panels`, and per-topic tabs
(`POST /tabs`, `PUT /tabs/{id}/idea|plan|health|facts`, `POST /tabs/{id}/recap`) show up on the dashboard.
Every record carries `source`: `agent` (computed here), `research` (from a paper, not re-run) or `user`.
Set `"private": true` on anything that must never leave the machine. Never put secrets, tokens or
personal data in records.
