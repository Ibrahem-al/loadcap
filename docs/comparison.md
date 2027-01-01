# Choosing a queue for local builds

For a fixed list of jobs, a loop may be enough, and for jobs that should never overlap, one shared lock.
[`make -j4`, `nice`, `systemd-run` and others](faq.md#why-not-make--j4-nice-systemd-run-gnu-parallel-or-a-semaphore) ·
[You already have a script for this](own-queue.md)

A coding agent tried the tools below for the loadcap project on an Apple silicon Mac with 64 GB of RAM and macOS 27.2.1: ahenobarbus, Ramroom and
Takt on 30 December 2026, pitchfork on 1 January 2027, the others on 26 December. These were small tests of when commands start and end, not of speed or memory. Newer versions may differ. For a lock file, GNU `sem`, Task Spooler and
Pueue, see [the guide to build queues](https://ibrahem-al.github.io/loadcap/build-queue-for-coding-agents/). For training runs on one or two graphics
cards, Task Spooler or Pueue often fit better than loadcap: [which one for whom](https://ibrahem-al.github.io/loadcap/queue-training-runs-gpu/).

## Which queue fits your workflow?

| If you need | Try | What happened here |
|---|---|---|
| A fixed number of jobs across terminals | [heavy 0.1.2](https://github.com/mokevnin/heavy/tree/v0.1.2) | One binary. When both slots were full, it listed both holders. With a one-second wait limit it exited 75 without starting the command. |
| Named queues under a common limit | [Agent Task Queue 0.4.1](https://github.com/block/agent-task-queue/tree/v0.4.1) | With a total of two, `build/a` and `build/b` ran while `build/c` waited. Its command `tq` also wrote queue messages to stdout. |
| Project tasks with weights, and short agent timeouts | [loadmaster 0.18.1](https://github.com/ktanaka101/loadmaster/tree/v0.18.1) | A TOML file defines the tasks. After `--max-wait 1` ran out, the same task from the same folder got its old place back. |
| A memory queue without a service | [Robosled 1.2.0](https://github.com/robosled/robosled/tree/v1.2.0) | It showed free memory, position and holders. With `--no-wait` it exited 75 when full. With `--strict` it refused to run without its queue. |
| Room for short checks while large jobs wait | [Menisk 0.12.0](https://github.com/MaximeCornaton/menisk/tree/v0.12.0) | With the lane for large jobs full, a 1 GB request ran ahead of a waiting 2 GB request. `menisk explain` showed the lane and estimate. |
| A Mac that gets hot, or heavy commands that agents start without the queue | [ahenobarbus 0.4.5](https://github.com/farilyaz/ahenobarbus/tree/v0.4.5) (`aheno`) | `aheno run --slots 2` needed no service. Its hook held `npm run build` back for 22 seconds and named a running `vitest` that had not been started with it. Its guard moves jobs to slower cores or pauses them when the Mac is hot or short of memory: not tried. Windows is an early version. |
| Memory only, and a waiting agent that hears when its turn may come | [Ramroom 0.3.0](https://github.com/mcpware/ramroom/tree/v0.3.0) | Refused to run until `ramroom setup`. In the second round it named the minute in which the job should start, and the smaller `--mem` that would start now. It can also close browsers that agents left open and idle Claude Code sessions: not tried. |
| Builds spread over several computers, or in containers and VMs | [Takt 0.4.4](https://github.com/crmne/takt/tree/v0.4.4) | One coordinator and one worker on this Mac, with `--here` (the job runs in your folder). Without it, jobs need a container, a VM or its sandbox. More computers, GPUs and VMs: not tried. |
| One budget for dev servers and builds, above all if [pitchfork](https://pitchfork.jdx.dev) already starts your servers | [pitchfork 2.42.0](https://github.com/jdx/pitchfork/tree/v2.42.0) | One binary. With a budget of 2 cores, `pitchfork exec --cpu 2` from a second folder waited for the first. Until you set a budget, nothing waits. [More below](#pitchfork-or-loadcap). |
| CPU and memory together, or a shared queue from a read-only Codex session | [loadcap 0.4.0](https://github.com/Ibrahem-al/loadcap/tree/v0.4.0) | A request in the sandbox waited behind terminal jobs; the coordinator has to run already. A request above the CPU limit was refused. |

### pitchfork or loadcap?

Both add up the cores and memory that commands ask for, and in both a small job waits behind a large one. Tried with pitchfork 2.42.0 and loadcap 0.8.0, unless it says "read":

- **pitchfork is the better choice** if it runs your dev servers anyway, or if you can write `pitchfork exec --cpu 8 --memory 8GB --` into your scripts. It adds
  less time (below), and when a waiting command was killed, the next one started after about 1 second (loadcap: 3 to 7). Its daemons can take part in the budget, and
  one budget can cover all accounts of a computer (both read).
- **loadcap does more by itself.** Its Claude Code hook, given a `cargo build`, put `loadcap run` in front; pitchfork's docs describe no such hook (read), and its
  MCP server has tools for daemons only. A command without a size waited in loadcap and started at once in pitchfork. When one agent had queued four jobs, another
  agent's job came third in loadcap and last in pitchfork.
- **A command that uses more than it said** counted in both with what it said: the next one fitted into the budget and started. loadcap also looks at how much memory
  the computer really has free, pitchfork doesn't (read). `loadcap run --max-ram` ended such a command, and so did `memory_limit` for a pitchfork daemon.
  `pitchfork exec` has no limit (read).

## What happened in a terminal

Two shells each ran `sleep 8`, a third command did not fit beside them, and a fourth was interrupted while it waited. All ten tools ran the two together,
held the third until there was room, and never started the interrupted one. Another command that exited 37 returned 37 through each tool.
They differ when a request is too large even for an idle queue:

| Tool | Example command | Too large a request |
|---|---|---|
| heavy | `heavy --slots 2 -- sleep 8` | Doesn't exist: each command takes one slot. |
| Agent Task Queue | `tq --queue-capacity=global=2 run sleep 8` | Doesn't exist: each command takes one place. |
| loadmaster | `loadmaster run check -- -c 'sleep 8'` | A weight of 3 ran at a capacity of 2. |
| Robosled | `robosled run --restart=no --mem 1G -- sleep 8` | 99G ran alone, with a warning. |
| Menisk | `menisk run --cost 2 -- sleep 8` | A cost of 99 ran. |
| ahenobarbus | `aheno run --slots 2 sleep 8` | Doesn't exist: each command takes one slot. |
| Ramroom | `ramroom run --mem 7G -- sleep 8` | 99G waited, and it said that 14.9G or less would fit. With `--max-wait 8` it exited 75. |
| Takt | `takt run --here --mem 25G -- sleep 8` | 99G exited 1 without starting, and it named the largest size. |
| pitchfork | `pitchfork exec --cpu 1 -- sleep 8` | 3 cores at a budget of 2, or 99 GB, ran without a word: a request is cut to the budget. |
| loadcap | `loadcap run --cpu 1 --ram 0.1 -- sleep 8` | 3 cores at a limit of 2, or 99 GB, exited 1 without starting. |

How much time each adds to a command that doesn't wait, on 30 December (`true`, five times, on a busy Mac): `aheno run` 7 to 13 ms, `ramroom run` 37 to 54 ms,
`loadcap run` 0.6.0 130 to 159 ms, `takt run --here` 180 to 225 ms. For a build that is nothing; for hundreds of quick commands, choose the first.
A day later the Mac was less busy, and `loadcap run` added 57 ms with 0.6.0 and 53 ms with 0.8.0 (median of 20). The others weren't measured again.
On 1 January `pitchfork exec` 2.42.0 added 7 ms and `loadcap run` 0.8.0 51 ms (`true`, median of 20).

### If a wrapper dies

The first of two running wrappers was killed with SIGKILL while a third job waited.

| Tool | Did the killed wrapper's command go on? | The waiting job |
|---|---|---|
| heavy | Yes | Started while both commands were still running. |
| `tq` | No | Reported killing the orphan, and started before the second command had finished. |
| loadmaster | Yes | Started when the second command ended. |
| Robosled | Yes | Started after both had ended. |
| Menisk | No | Started after the second had ended. |
| ahenobarbus | Yes | Started at once, while both commands were still running. |
| Ramroom | Yes | Started when the killed wrapper's command had ended. |
| pitchfork | Yes | Started 0.7 seconds later, while both commands were still running. |
| loadcap 0.4.0 | Yes | Started when the killed wrapper's command had ended. |
| loadcap 0.6.0 | [No](architecture.md#when-loadcap-run-is-killed) | Started once that command was gone. |

Takt is missing here: it asks `ps` for the processes of a job, and the environment of this test did not allow `ps`.
The loadcap rows are from 29 December; 0.6.0 did the same again on the 30th, shortly before its release, and 0.8.0 on 1 January. On the 26th its **coordinator** was killed, and started again two seconds later: the two commands
finished, and the waiting job ran after the shorter one. 0.8.0 did the same. With pitchfork's supervisor killed that way, the two commands finished too, but the
waiting one gave up with exit code 1 and never started. [What happens after a crash](faq.md#what-happens-if-the-coordinator-crashes)

## Codex sandbox

Codex CLI 0.180.0 with a clean home. `codex sandbox -- …` blocked writes to the project and the temporary folder. `codex sandbox -P :workspace -- …` allowed them
there, not in the home folder. The tools other than loadcap and Menisk were pointed to a shared folder with `HEAVY_DIR`,
`TASK_QUEUE_DATA_DIR`, `LOADMASTER_STATE_DIR` or `ROBOSLED_STATE_DIR`. ahenobarbus, Ramroom, Takt and pitchfork were not tried here.

| Tool | Its folder can only be read | Its folder is in `$TMPDIR`, with the workspace profile |
|---|---|---|
| heavy | Exit 1, operation not permitted. | Queued and ran, also with its default folder there. |
| `tq` | Exit 1, SQLite error. | In two trials it reported clearing stale locks, and ran before the two terminal jobs had finished. |
| loadmaster | Exit 125. `loadmaster doctor` named the folder and the danger of splitting the queue. | Queued and ran. |
| Robosled | Warned and ran outside the queue. With `--strict`, exit 75. | Queued and ran. |
| Menisk | In both profiles it kept trying to read the memory pressure, and was stopped after 14 seconds. | Not tried with a folder of its own. |
| loadcap | Queued and ran, with the coordinator already running. | No other folder needed. |
