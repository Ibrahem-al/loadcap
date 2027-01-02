# Training client: pause, resume and checkpoint a training run

With a few lines in your training script, a run can be paused, stopped and continued exactly where it was, and a crash costs at most about
15 minutes of work. The client saves the model, optimizer, random numbers and the position in the data.

You need it only for that: `loadcap run` queues, slows and freezes any command without it.

It works on macOS and Linux, and through a [relay](relay.md) in Colab and Kaggle notebooks. Not on Windows yet. It needs nothing but Python, and uses
PyTorch, NumPy and `requests` if they are there. For a notebook, copy the single file `loadcap/client.py` as `loadcap_client.py`.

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

Whatever in `state` has a `state_dict()` is saved through it, everything else as it is. The client counts `step`, `epoch` and `batch` itself.

Start it through the queue:

```bash
loadcap run --cpu 8 --ram 16 --gpu --label "resnet18-cifar" -- python train.py
```

`--gpu` lets one such job run at a time. [With two cards](run.md#graphics-cards) use a slot. To log out meanwhile, put `nohup` in front and `> run.log 2>&1 &` behind, or use tmux.

**After a crash or a stop, enter the same command again:** it prints `[loadcap] resumed from ckpt-160.pt (step 160)` and goes on. After a training that reached
`ctl.finish()`, the same `loadcap run` begins a new one from step 0. Without `loadcap run` it differs: after a pause or stop, `python train.py` waits until
you press Resume, and a finished training is loaded again (use another `checkpoint_dir` for a new one).

**Pause, resume and stop** it on the dashboard or with `loadcap pause`, `resume` and `stop`. `loadcap stop-after-save <job_id>` ends it right after its next checkpoint.
Resume of a run that has ended starts `resume_cmd` only if you have [allowed that](configuration.md#relaunch-allow_relaunch); otherwise enter the command again.

**To see that it works on your computer,** without PyTorch: [`python -m loadcap.selftest`](#self-test).

## What is guaranteed, and what isn't

<a id="checkpoint-guarantees"></a>

- **At most 15 minutes of work lost.** A checkpoint is due after 12 minutes of computing (`interval_min`), and earlier if the next step and save would otherwise pass 15.
- **Not with very long steps.** The client can save only when you call it. One step much longer than those before can pass 15 minutes; it warns
  once when a step takes over 3. In long phases such as a validation, call `ctl.checkpoint_if_due(state)` every few minutes.
- **No half-written checkpoint.** Files are written beside the old one, then renamed. `best.pt` too.
- **One run per folder.** A second run in the same `checkpoint_dir` is refused while the first is live, and a checkpoint of another label or run isn't loaded.
  `allow_foreign=True` in `init()` allows the first, in `restore()` the second.
- **SIGTERM** saves at the next step and exits, if `init()` was called in the main thread and your script doesn't handle SIGTERM itself. A second one ends it at once.
- **Only restore checkpoints you trust.** They are loaded with `pickle` or `torch.load`, which can run code in them.

Training again in the same folder without `restore()` leaves the old checkpoints with higher steps beside the new ones until the new run has come as far.
`restore()` loads the one saved last.

## When it waits before training

- **The job is paused.** It waits for Resume.
- **A checkpoint is missing or old.** If loadcap knows that the job was further, by more than 15 minutes of work or with no checkpoint left, it waits until you press Resume again.
- **loadcap isn't running.** A new training starts at once. One that was interrupted may have been paused, so it asks for 2 minutes. If the last answer
  is more than 10 minutes old or said paused, it waits until loadcap answers. `loadcap start` ends the wait, `LOADCAP_OFFLINE=1` trains without loadcap.

## API

### `init(**kw) -> Controller`

Makes the controller of this process; calling it again replaces the previous one. `step`, `log`, `epoch_end`, `checkpoint_if_due` and `finish` also exist as functions
of the module and act on that one.

| Argument | Default | Meaning |
|---|---|---|
| `label` | `"job"` | Name on the dashboard, and part of the checkpoint's identity |
| `checkpoint_dir` | `./checkpoints/<label>` | Where checkpoints go |
| `resume_cmd` | none | The command that starts this training again |
| `total_steps` | none | For the progress bar |
| `interval_min` | `$LOADCAP_CKPT_MIN` or 12 | Minutes of computing between checkpoints, at most 15 |
| `keep` | 2 | How many checkpoints of this run to keep |
| `extras` | `()` | Keys of `state` that are left out when saving takes over 5% of the interval |
| `private` | `False` | Never on a [public page](relay.md#publish-the-page) |
| `run` | the label | Name of the run for metrics. In the cloud, the job's id is added to a name that is another job's label or that another session or tab uses. To go on with that curve, give the job the same label |
| `offline` | `$LOADCAP_OFFLINE` | Save and restore, but talk to nobody |
| `allow_foreign` | `False` | Write into a folder that another live run owns |
| `session_id`, `tab_id`, `job_id` | `$LOADCAP_SESSION_ID`, none, `$LOADCAP_JOB_ID` | Session, tab and job to join. `loadcap run` sets the first and last |
| `url` | `$LOADCAP_URL` or `http://127.0.0.1:7777` | Address of loadcap |
| `backend` | detected | `mac` (any local computer, also Linux), `colab` or `kaggle` |
| `relay_url`, `job_token` | `$LOADCAP_RELAY_URL`, `$LOADCAP_JOB_TOKEN` | Cloud: your relay and the job's token |
| `needs_mac` | `False` | Cloud: pause while your computer sleeps or hasn't been seen for 3 minutes |
| `kaggle_slug` | `$LOADCAP_KAGGLE_SLUG` | Kaggle: `user/notebook`, to restore from its own earlier output |

### `ctl.restore(state, allow_foreign=False) -> bool`

Loads the newest readable checkpoint of this run into `state`, with the random numbers of Python, NumPy and PyTorch. True if it resumed.

### `ctl.step(state)`

Call it once per training step. It counts, saves when a checkpoint is due, and carries out pause, stop and cancel.

### `ctl.log(step=None, **metrics)`

Records numbers and ignores everything else. If they can't be sent, the newest 5000 are kept, in a notebook more, in a file.

### `ctl.epoch_end(state, metric=None, mode="min")`

Counts the epoch, sets `batch` to 0 and always saves. With `metric` the best checkpoint so far is also kept as `best.pt` (`mode` is `"min"` or `"max"`).

### `ctl.checkpoint_if_due(state) -> bool`

Like `step()` without counting a step, for long phases. A run resumed from such a save starts the phase again.

### `ctl.finish(state=None)`

Saves (if you give `state`), sends what is left and reports the job as finished. Under `loadcap run` the job keeps its cores, memory and slots until the
command has ended.

### `ResumableSampler(n, seed=0, state=None, batch_size=1, shuffle=True)`

The same shuffle of `range(n)` for each epoch, going on in the middle of it after a restore. Give it the `batch_size` of the loader.

<a id="local-colab-and-kaggle"></a>

## Colab and Kaggle

A notebook can't reach your computer, so you need a [relay](relay.md) of your own. Without one, `offline=True` still saves and restores, but nothing controls the job.

1. Register the job on your computer. `s_...` is the `session_id` that [`POST /sessions`](relay.md#publish-the-page) prints:

   ```bash
   curl -s -X POST http://127.0.0.1:7777/jobs -H 'Content-Type: application/json' \
     -d '{"session_id": "s_...", "backend": "kaggle", "label": "resnet18", "resume_cmd": "<user>/<notebook>"}'
   ```

   It prints a `job_token`.
2. Give the notebook `LOADCAP_RELAY_URL` (it must begin with `https://`) and `LOADCAP_JOB_TOKEN`, for example as secrets that you put into its environment.
3. In the notebook: `ctl = lc.init(label="resnet18", backend="kaggle", checkpoint_dir="/kaggle/working/ckpt")`.
   **On Colab put `checkpoint_dir` under `/content/drive/MyDrive/`,** or the checkpoints are lost with the runtime.

It asks the relay every 60 seconds, so a pause takes up to a minute longer than on your own computer (3 seconds).

- **A paused Colab job** gives its runtime back after 20 minutes ([`keep_warm_minutes`](configuration.md#settings)), only if its checkpoint is on Google Drive and can be read back.
  To go on, start the notebook again.
- **A paused Kaggle job** keeps its runtime. When it has ended, Resume pushes the notebook again with the `kaggle` command, with its earlier output attached.
- **When the relay is full,** metrics and events wait in files in `checkpoint_dir` (metrics up to 200 MB) and are sent later.

## Self-test

```console
$ python -m loadcap.selftest
[selftest] 1/3 uninterrupted reference run
[selftest] 2/3 run, then SIGKILL after a checkpoint
[selftest]    killed with SIGKILL; newest checkpoint is at step 160
[selftest] 3/3 relaunch the same command (resumes from the checkpoint)
[loadcap] resumed from ckpt-160.pt (step 160)
[selftest] resumed at step 160 (expected 160); final step 400 vs 400; weights identical: True
[selftest] PASS
```

It trains a tiny model twice, once undisturbed and once killed and continued, and compares the weights bit for bit. The step varies. Exit code 0 is PASS, 1 is FAIL.
It doesn't talk to loadcap. To test that too, name the address: `LOADCAP_URL=http://127.0.0.1:7777 python -m loadcap.selftest`.
