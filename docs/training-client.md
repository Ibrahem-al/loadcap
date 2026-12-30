# Training client

`loadcap/client.py` makes a training loop pausable, resumable and safe to stop. It checkpoints by compute
time, restores the exact state (model, optimizer, RNG, data-loader position), and honours pause, stop and
cancel requests from the coordinator at every step. It works locally (macOS or Linux) and, through the
optional relay, in Google Colab and Kaggle notebooks.

It needs only the Python standard library; it uses `requests` if it is installed (`pip install
requests`), and it uses PyTorch and NumPy if they are already imported. It is a single file with
no package-internal imports, so it can be copied into a notebook as `loadcap_client.py`.

You do not need the client to use loadcap: `loadcap run` governs any command. The client adds
checkpoint-based pause and resume, so a paused or stopped training run loses at most a bounded amount of
work and frees its memory instead of being frozen in place.

## Quick start

```python
from loadcap import client as lc

ctl = lc.init(label="resnet18-cifar", checkpoint_dir="./ckpt", total_steps=10000,
              resume_cmd="python train.py")
state = {"model": model, "optimizer": opt, "scheduler": sched, "scaler": scaler,
         "step": 0, "epoch": 0, "batch": 0}
ctl.restore(state)                       # loads the newest checkpoint into the live objects, if any
sampler = lc.ResumableSampler(len(dataset), seed=0, state=state, batch_size=64)
loader = DataLoader(dataset, batch_size=64, sampler=sampler)

while state["epoch"] < EPOCHS:
    for batch in loader:
        loss = train_step(batch)
        ctl.log(loss=loss.item())        # metrics, batched and sent to the dashboard
        ctl.step(state)                  # once per step: may save, pause, stop or exit
    ctl.epoch_end(state, metric=val_acc, mode="max")
ctl.finish(state)
```

Anything in `state` with a `state_dict()` method (model, optimizer, scheduler, gradient scaler) is saved
through it and restored with `load_state_dict()`; other values are saved as they are. `state["step"]`,
`state["epoch"]` and `state["batch"]` are maintained by the client.

Run the script under `loadcap run` if you want it admitted against a lease and slowed or frozen like any
other job; the client then attaches to the job `loadcap run` created (through `LOADCAP_JOB_ID`):

```bash
loadcap run --cpu 8 --ram 16 --gpu --label "resnet18-cifar" -- python train.py
```

## API

Module-level functions act on the controller made by the last `init()`; the same methods exist on the
returned `Controller`.

### `init(**kw) -> Controller`

Creates the controller for this process (calling it again, for example by re-running a notebook cell,
stops and replaces the previous one). Keyword arguments:

| Argument | Default | Meaning |
|---|---|---|
| `label` | `"job"` | Name shown on the dashboard; also part of the checkpoint identity. |
| `checkpoint_dir` | `./checkpoints/<label>` | Where checkpoints go. One run owns a folder (see below). |
| `session_id`, `tab_id` | `$LOADCAP_SESSION_ID`, none | Session (and dashboard tab) to register the job under. |
| `job_id` | `$LOADCAP_JOB_ID` | Attach to an existing job instead of registering a new one. |
| `backend` | detected | `mac` (local, also on Linux), `colab` or `kaggle`. |
| `resume_cmd` | none | Command that restarts this training run. With it, the coordinator can relaunch the job after a stop, a crash or a guard stop. |
| `total_steps` | none | For the progress bar. |
| `relay_url`, `job_token` | `$LOADCAP_RELAY_URL`, `$LOADCAP_JOB_TOKEN` | Cloud jobs: your relay and the job's token. |
| `url` | `$LOADCAP_URL` or `http://127.0.0.1:7777` | Coordinator URL. |
| `interval_min` | `$LOADCAP_CKPT_MIN` or 12 | Checkpoint interval in minutes of compute time, capped at 15. |
| `keep` | 2 | How many of this run's checkpoints to keep. |
| `extras` | `()` | Keys of `state` that may be left out of checkpoints if saving takes more than 5 % of the interval. |
| `needs_mac` | `False` | Cloud jobs: pause while the local machine is asleep or has not been seen for 3 minutes. |
| `offline` | `$LOADCAP_OFFLINE` | Do not talk to a coordinator or relay (checkpointing and restore still work). |
| `run` | the label | Run name for metrics. |
| `private` | `False` | Register the job as private (it never appears in a public snapshot). Under `loadcap run`, its job is made private. |
| `allow_foreign` | `False` | Allow writing into a checkpoint folder another live run owns. |
| `kaggle_slug` | `$LOADCAP_KAGGLE_SLUG` | `user/notebook`, used to restore from the notebook's own previous output. |

### `ctl.restore(state, allow_foreign=False) -> bool`

Loads the newest (last saved) readable checkpoint of this run into `state`, in place, including the Python, NumPy
and PyTorch (CPU, CUDA, MPS) random number generator states. Returns True if it resumed. A checkpoint
saved under another label or by another run is refused with a warning unless `allow_foreign=True`.
If the coordinator knows the job had reached a later step but no checkpoint is found, or the checkpoint
found is more than 15 minutes of work behind (`min_restore_step`), the run holds here, before training,
until you press Resume again. A job that is known to be paused is also held here.

### `ctl.step(state)`

Call once per training step. It increments `state["step"]` and `state["batch"]`, saves when a checkpoint
is due, and acts on the control state: pause (save, report `paused`, block until resumed), save and exit
(when the coordinator wants the memory back), cancel, and "Stop after next save"
(`loadcap stop-after-save <job_id>`, or the button on the dashboard).

### `ctl.log(step=None, **metrics)`

Records numeric metrics (non-numeric values are ignored). They are batched and sent by the background
thread. Locally, at most 5000 metrics are buffered between sends (beyond that the oldest are dropped);
cloud jobs spill the excess to a spool file instead of dropping it.

### `ctl.epoch_end(state, metric=None, mode="min")`

Increments `state["epoch"]`, resets `state["batch"]`, and always saves. With `metric`, the checkpoint
is also copied to `best.pt` when it is the best so far (`mode="min"` or `"max"`). A NaN never is.

### `ctl.checkpoint_if_due(state) -> bool`

For long phases between steps (a validation pass, building a dataset, a long evaluation): call it every
few minutes inside them. It saves when a save is due and honours pause, stop and cancel like `step()`,
without counting a step. A run resumed from such a save starts the phase again.

### `ctl.finish(state=None)`

Saves a final checkpoint (if `state` is given), delivers outstanding metrics (cloud jobs retry for up to
2 minutes), and reports the job as finished.

### `ResumableSampler(n, seed=0, state=None, batch_size=1, shuffle=True)`

A deterministic per-epoch shuffle of `range(n)` that resumes mid-epoch from `state["batch"] *
batch_size`. Use it as `sampler=` in a PyTorch `DataLoader`, or iterate it yourself. Pass the same
`batch_size` as the loader.

## Checkpoint guarantees

- **Interval.** A checkpoint is due after `interval_min` minutes of compute time (default 12, never more
  than 15). Time spent paused does not count.
- **The 15-minute bound.** The client also saves early when the time since the last save, plus the
  longest of the last 20 steps, plus the time the last save took, would pass 15 minutes. So with steps of
  normal length, at most 15 minutes of work are at risk from a crash, a SIGKILL or a forced stop.
- **Known limit.** A single step much longer than all recent ones can still push past 15 minutes before
  the next hook runs. The client warns once (a dashboard event) when a step takes longer than 3 minutes.
  Keep steps short, and call `checkpoint_if_due()` inside long phases.
- **Writes are atomic and durable.** Checkpoints are written to a temporary file, fsynced, then renamed;
  `best.pt` is replaced the same way. Checkpoints are named `ckpt-<step>.pt` (or
  `ckpt-<step>-<run id>.pt` when another run's file already has that name), and each has a sidecar
  `<file>.json` with the label, run id, step, SHA-256 and time of the save.
- **Training again from the start.** In the same folder without `restore()`, the old checkpoints with
  higher steps stay beside the new ones until the new training has come as far. `restore()` loads the one saved last.
- **One run per folder.** `<checkpoint_dir>/.loadcap_owner.json` records the owning run (with its
  process and host). A second run with another run id is refused while the owner is live (it saved within
  two checkpoint intervals), unless `allow_foreign=True`. Pruning and `best.pt` touch only this run's
  files.
- **SIGTERM.** If SIGTERM still has its default handler, the client installs one (from the main thread):
  the next `step()` or `epoch_end()` saves and exits cleanly. A second SIGTERM ends the process at once.
  The guard relies on this when it force-stops a training job.
- **Pickle.** Checkpoints are saved with `torch.save` when PyTorch is imported, otherwise with `pickle`,
  and loading them unpickles them. Only restore checkpoints you trust. On Kaggle the client restores from
  the notebook's own previous output only after the sidecar's label, run id and SHA-256 match.

## Local, Colab and Kaggle

| | Local (`backend: mac`) | Colab | Kaggle |
|---|---|---|---|
| Talks to | the coordinator on `127.0.0.1` | your relay | your relay |
| Needs the relay | no | yes, for control and progress | yes, for control and progress |
| Polls every | 3 s | 60 s | 60 s |
| Pause | saves and blocks; or saves and exits when the coordinator wants the memory | saves and blocks; releases the runtime after `keep_warm_minutes` only if the checkpoint is on a mounted Google Drive and reads back correctly | saves and blocks; never released for keep-warm |
| Resume after the process is gone | the coordinator relaunches `resume_cmd` in its recorded working folder, after admission | your session gets a `relaunch` command | the coordinator re-pushes the notebook with the `kaggle` CLI (`resume_cmd` names the notebook folder or slug), attaching the previous output so the client can restore from it |

**Cloud jobs need the optional relay**, which you deploy yourself (see [relay.md](relay.md)). The flow:

1. On your machine, register the job: `POST /jobs {"session_id": ..., "backend": "kaggle", "label": ...,
   "resume_cmd": "<notebook folder or user/notebook>"}`. The reply carries a `job_token`.
2. Give the notebook the relay URL and that token (for example as notebook secrets or environment
   variables `LOADCAP_RELAY_URL` and `LOADCAP_JOB_TOKEN`).
3. In the notebook: `ctl = lc.init(label=..., backend="kaggle", checkpoint_dir="/kaggle/working/ckpt")`
   (on Colab, put `checkpoint_dir` under `/content/drive/MyDrive/...` so checkpoints survive the runtime).

The relay URL must be `https://` (plain `http://` is accepted only for `127.0.0.1` and `localhost`). The
token is sent in an `Authorization: Bearer` header, never in a URL, and redirects are never followed.
When the relay's buffer for the job is full, metrics wait in
`<checkpoint_dir>/.loadcap_spool-<run id>.jsonl` (at most 200 MB) and events in
`<checkpoint_dir>/.loadcap_events-<run id>.jsonl`, and are sent later.

Without a relay, a notebook can still use the client with `offline=True`: it checkpoints and restores,
but nothing controls it.

## Self-test

`python -m loadcap.selftest` proves that resume is exact on your machine, without PyTorch. It trains a
small linear regression three ways: an uninterrupted reference run (offline), a run killed with SIGKILL
after a checkpoint, and the same command relaunched, which must resume from that checkpoint and end with
weights identical to the reference, bit for bit.

The killed and relaunched runs register with the coordinator at `LOADCAP_URL` (default
`http://127.0.0.1:7777`), so start loadcap first, or point `LOADCAP_URL` at another instance. Output of a
run against an isolated test instance:

```
$ LOADCAP_URL=http://127.0.0.1:7801 python -m loadcap.selftest
[selftest] 1/3 uninterrupted reference run
[selftest] 2/3 run, then SIGKILL after a checkpoint
[selftest]    killed with SIGKILL; newest checkpoint is at step 160
[selftest] 3/3 relaunch the same command (resumes from the checkpoint)
[loadcap] resumed from ckpt-160.pt (step 160)
[selftest] resumed at step 160 (expected 160); final step 400 vs 400; weights identical: True
[selftest] PASS
```

The step it is killed at varies between runs. The exit status is 0 on PASS and 1 on FAIL.
