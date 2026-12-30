# Choosing a queue for local builds

A coding agent ran these tests on behalf of the loadcap project on 26 December 2026,
using an Apple silicon Mac with 64 GB of RAM and macOS 27.2.1. These are small scheduling
tests. They tell you when commands started and what happened to their output. They don't
measure speed, memory savings or how a laptop feels during a real build.

## Which queue fits your workflow?

| If you need | Try | What happened here |
|---|---|---|
| A fixed number of jobs across terminals | [heavy 0.1.2](https://github.com/mokevnin/heavy/tree/v0.1.2) | One binary. When both slots were full, heavy listed both holders. With a one-second wait limit it exited 75 without starting the command. |
| Named queues under a common limit | [Agent Task Queue 0.4.1](https://github.com/block/agent-task-queue/tree/v0.4.1) | With a parent capacity of two, `build/a` and `build/b` ran while `build/c` waited. Its `tq` CLI also wrote queue messages to stdout. |
| Project tasks with different weights and short agent timeouts | [loadmaster 0.18.1](https://github.com/ktanaka101/loadmaster/tree/v0.18.1) | A TOML file defined the tasks. After `--max-wait 1` expired, retrying the same task from the same directory with a longer wait resumed the same ticket. |
| A memory queue without a service | [Robosled 1.2.0](https://github.com/robosled/robosled/tree/v1.2.0) | It showed available memory, position and holders. With `--no-wait` it exited 75 when full. With `--strict` it refused to run without access to its queue. |
| Room for short checks while large jobs wait | [Menisk 0.12.0](https://github.com/MaximeCornaton/menisk/tree/v0.12.0) | With the large lane full, a 1 GB request ran ahead of a waiting 2 GB request. `menisk explain` showed the lane and estimate without starting a command. |
| CPU and memory requests together, or a shared queue from a read-only Codex session | [loadcap 0.4.0](https://github.com/Ibrahem-al/loadcap/tree/v0.4.0) | With the coordinator already running, a sandboxed request waited behind terminal jobs and appeared on the dashboard. A request above the configured CPU cap was refused. |

For a fixed list, a loop may be enough. A single shared lock suits jobs that should never overlap.

## What happened in a terminal

Two separate shells each ran `sleep 8`. Each printed a start and end
marker. The third command could not fit alongside them. A fourth wrapper received SIGINT while waiting. A separate command exited 37. The memory sizes below are requests only. No sleep allocated
that amount.

All six ran the two sleeps together, held the third command until room opened, never printed
the interrupted command’s start marker and returned 37 for the failing command. The interruption
returned 130 for `tq`, loadmaster, Robosled and loadcap. heavy ended on SIGINT (130 in a shell).
Menisk returned 143.

| Tool | Example command | Request too large even on an idle queue |
|---|---|---|
| heavy | `heavy --slots 2 -- sleep 8` | One slot per invocation. Tested with a full pool. |
| Agent Task Queue | `tq --queue-capacity=global=2 run sleep 8` | One place per invocation. Tested with a full queue. |
| loadmaster | `loadmaster run check -- -c 'sleep 8'` | A weight of 3 ran with `LOADMASTER_WEIGHT=2` at capacity 2. |
| Robosled | `robosled run --restart=no --mem 1G -- sleep 8` | A 99G request warned and ran alone. |
| Menisk | `menisk run --cost 2 -- sleep 8` | A cost of 99 ran on an idle queue. |
| loadcap | `loadcap run --cpu 1 --ram 0.1 -- sleep 8` | A request for 3 cores at a cap of 2 or for 99 GB exited 1 without starting. |

The loadmaster machine config set `capacity = 2` and `adapt_to_outside_cpu = false`.
The project’s `.loadmaster.toml` had a `[tasks.check]` entry with `cmd = ["/bin/sh"]` and
`weight = 1`. The loadcap setting was `max_cpu_cores = 2`. Each waiting job requested 64G in
Robosled and 40 GB in Menisk, enough to wait for both sleepers in this run.

### If a wrapper dies

In another trial, only the first wrapper received SIGKILL, one second after the waiting job
was submitted. The two commands requested eight and six seconds of sleep respectively.
The table shows which markers had appeared after nine seconds.

| Tool | First shell printed its end marker? | Waiting job |
|---|---|---|
| heavy | Yes | Started while both original shells were still running. |
| `tq` | No | Reported killing the orphan and started before the second sleep finished. |
| loadmaster | Yes | Started when the second sleep ended. |
| Robosled | Yes | Started after both sleeps ended. |
| Menisk | No | Started after the second sleep ended. |

In the loadcap trial, the **coordinator** received SIGKILL and was restarted two seconds later.
The two sleeps finished, the same job IDs reappeared and the waiter ran after the shorter sleep.
If a job ends during the outage, [check its output before retrying](faq.md#what-happens-if-the-coordinator-crashes).
This test says nothing about killing an individual loadcap wrapper.

## Codex sandbox

With Codex CLI 0.180.0 and a clean home, `codex sandbox -- …` blocked writes
to the working directory and temporary directory. `codex sandbox -P :workspace -- …`
allowed both but still blocked writes to the home directory. File writes confirmed these permissions.
The installed tools and state were all temporary. Every participant in a trial used the **same**
queue directory. The read-only probe used an idle queue. The workspace probe ran behind
the two sleeps. In a separate check, a read-only loadcap job waited behind two terminal jobs.

| Tool | State readable but outside writable directories | Workspace profile with shared writable state in `$TMPDIR` |
|---|---|---|
| heavy | Exit 1, operation not permitted. | Queued and ran, including with its default `$TMPDIR/heavy`. |
| `tq` | Exit 1, SQLite open or write error. | In two trials, the sandboxed client reported clearing stale locks and ran before the two terminal jobs finished. |
| loadmaster | Exit 125. `loadmaster doctor` identified the directory and explained why switching just one client would split the queue. | Queued and ran. |
| Robosled | Warned and ran outside the budget. With `--strict`, exited 75. | Queued and ran. |
| Menisk | In both profiles it retried reading macOS memory pressure. Each idle check was stopped at 14 seconds before the command started. | No separate directory tested. It used the temporary home. |
| loadcap | Queued and ran with the coordinator already up. | No directory change needed. |

`HEAVY_DIR`, `TASK_QUEUE_DATA_DIR`, `LOADMASTER_STATE_DIR` and `ROBOSLED_STATE_DIR`
selected the shared directories. The second `tq` check started two five-second sleeps in a terminal
and ran `codex sandbox -P :workspace -- tq --queue-capacity=global=2 run echo check` with the same
capacity and data directory. Both terminal wrappers were still running when it returned.

Menisk used `~/.menisk`. loadcap used its own `LOADCAP_HOME` and
`LOADCAP_PORT`. The tests covered the wrappers. They did not measure how often agents chose to use them.
