# When several coding agents slow down your computer

These limits are for the builds and tests that [share your queue](../README.md#how-agents-use-it), here called jobs. Each job asks for cores
and memory, with `--cpu` and `--ram` or by its [usual size](run.md#usual-sizes), and starts when that much is free.

Type the commands in your own terminal. If one says `cannot reach the coordinator`, run `loadcap start` first. Every change prints the
command that undoes it. `loadcap limits` shows what is in force, `loadcap limits reset` takes them off, but not the fan limit,
the limit of a single job or what is in `config.json`.

**Two kinds of limits.** Some count what jobs *ask for*: new jobs wait, but one that runs can use more than it asked for. Others hold what jobs *use*:

| | All jobs together | One job |
|---|---|---|
| Cores, asked for | `loadcap limits --cpu 9` | |
| Cores, used | `loadcap cap 50 --jobs-only`: they are slowed | `loadcap run --max-cpu 4`: it is slowed |
| Memory, asked for | `loadcap limits --ram 32GB` | |
| Memory, used | [not possible](#what-loadcap-cant-limit) | `loadcap run --max-ram 8`: it is ended |

`loadcap limits 50%` sets the three for all jobs. [What differs on macOS, Linux and Windows](run.md#limits)

## Everything slows down while I type

Let the jobs ask for at most half of the cores and memory together, and use at most half of the CPU. New jobs wait when their half is full,
and jobs that run already are slowed. Any part from 10% to 95% works.

```console
$ loadcap limits 50%
From now on loadcap's jobs together may ask for 9 of 18 cores and 32 of 64 GB, and are slowed when they use more than 50% of the CPU.
Undo: loadcap limits --cpu off --ram off --cap off
```

Or only while you use the computer, and all of it when you are away:

```console
$ loadcap limits when active 50%
when active: loadcap's jobs together may ask for 9 of 18 cores and 32 of 64 GB, and are slowed when they use more than 50% of the CPU
In force: keyboard or mouse used in the last 5 minutes
Undo: loadcap limits when active --cpu off --ram off --cap off
```

For exact numbers: `loadcap limits --cpu 9 --ram 32GB`. Or half of everything, but 40 GB: `loadcap limits 50% --ram 40GB`.

**Without slowing anything down:** [`"job_nice": 10`](configuration.md#low-priority-for-every-run-job_nice) in `~/.loadcap/config.json` gives all jobs a lower
priority. They use every core that nobody else wants, and your editor goes first.

**Slowed jobs stand still for up to half a second at a time**, so a test with a tight timeout may fail ([what else can go wrong](run.md#a-cpu-limit)).

## Only slow the jobs, without a limit on what they ask for

With `--jobs-only` the jobs together get at most 30% of the computer, whatever your other programs do:

```console
$ loadcap cap 30 --jobs-only
Live CPU target, jobs only: 30% now in force (set by you), was no limit
The jobs together get at most 30% of the computer, whatever your other programs use. Jobs that run already are slowed too.
Now: the jobs use 0% of the computer: they aren't slowed.
No job runs or waits now; this counts for the next one.
Undo: loadcap cap off
```

`loadcap cap 40` aims for 40% for everything together, so the jobs get only what your other programs leave of it. That suits a quiet
computer. On a busy one the jobs crawl, at about a fifth of their speed. On macOS it also moves
[busy commands of your agents outside the queue](faq.md#does-loadcap-throttle-applications-it-did-not-launch) to background priority.

Setting one kind replaces the other. Only a [rule by situation](configuration.md#limits-by-situation) can add the other kind, and then the stricter one counts.
`loadcap cap` shows both and how to remove them.

## The fans get loud

Slow jobs whenever the fans go above a speed, and let them speed up again once the computer cools down:

```bash
loadcap fan quiet      # 2000 RPM (balanced: 3500 RPM)
loadcap fan 3000rpm    # or 3000: any speed from 1500 to 7000 RPM
loadcap fan full       # off
```

It [needs fan readings](faq.md#why-is-my-fan-still-loud-after-loadcap-fan-quiet). Without them, `loadcap cap 30 --jobs-only` keeps the jobs quieter instead.

## Start nothing while my other programs need the CPU

New jobs wait while other programs use more than 70% of the CPU. Those that run go on.

```console
$ loadcap limits --start-below 70
New jobs start below: 70% now in force (set by you), was off
note: new jobs wait while other programs use more than 70% of the CPU, on average over half a minute. If that lasts, one job starts every 5 min
No job runs or waits now; this counts for the next one.
Undo: loadcap limits --start-below off
```

[What counts, and how long a job waits at most](run.md#while-other-programs-keep-the-computer-busy)

## Keep some of the computer for me

Leave 4 cores and 16 GB of memory. New jobs wait while the others ask for the rest. **When less than the 16 GB is really free,
[the guard](architecture.md#the-swapram-guard) stops running jobs**, one at a time, also if another program took the memory.

```console
$ loadcap limits --keep-cpu 4 --keep-ram 16
4 cores for you: of the 18 there are, all jobs together may ask for 14 (--cpu 14)
Memory kept free: 16 GB now in force (set by you), was 8 GB
CPU cores: 14 now in force (set by you), was 18
No job runs or waits now; this counts for the next one.
Undo: loadcap limits --keep-ram auto --cpu off
```

## A command that hangs keeps its place

`loadcap run --max-time 40m -- npm test` ends it 40 minutes [after its start](run.md#a-time-limit). For every run, also those of your agents:
[`"job_max_minutes": 40`](configuration.md#a-time-limit-for-every-run-job_max_minutes) in `~/.loadcap/config.json`.

## One job eats all the memory

Give it a hard limit. If the command and what it started use more than 8 GB together, they are [ended](run.md#a-hard-memory-limit):

```bash
loadcap run --max-ram 8 -- pytest -q
```

Is it running already? `loadcap status` shows its id, and marks a job that uses far more than it asked for. `loadcap stop ID` ends it now,
`loadcap limits --job ID --max-ram 8` only if it goes over 8 GB (not on Windows).

For every run: [`"job_max_ram_gb": 8`](configuration.md#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb) in `~/.loadcap/config.json`
(on Windows `C:\Users\YOU\.loadcap\config.json`).

## One test suite takes all the cores

Hold the whole suite to two cores [on average](run.md#a-cpu-limit), however many workers it starts:

```bash
loadcap run --max-cpu 2 -- pytest -q
```

For a job that runs already: `loadcap limits --job ID --max-cpu 2`.

## Two agents need the same simulator, port or database

Put the same slot name on both commands. The second waits until the first has ended:

```console
$ loadcap run --slot simulator --label login -- sleep 1
loadcap run: queued, number 1 in the queue (waiting for the slot simulator, held by 'ui'); 'ui' has held it for 3 s
```

Your agents use it without being told when the project's [`.loadcap.json`](run.md#the-project-file-loadcapjson) says
`{"commands": {"xcodebuild test": {"slot": "simulator"}}}`. [More about slots](run.md#things-only-one-job-may-use---slot)

**An older loadcap rejects `--slot`.** If `loadcap slots` says `invalid choice: 'slots'` in an agent's environment, let its tests finish and
[upgrade that copy](../README.md#other-installs-and-upgrades). Until then run the tests one at a time: one without the `--slot` doesn't wait for the slot.

## On battery

One job at a time. Those that run already go on.

```console
$ loadcap limits when battery --jobs 1
when battery: 1 job at once  [not now: the computer doesn't run on battery]
Jobs at once: no limit now in force (not set)
No job runs or waits now; this counts for the next one.
Undo: loadcap limits when battery --jobs off
```

[Rules by situation: what loadcap can see, and how rules add up](configuration.md#limits-by-situation)

## Everything at night, little by day

Limit the day. A rule can only lower a limit, so one for the night can't give it more.

```console
$ loadcap limits when 08:00-23:00 25%
when 08:00-23:00: loadcap's jobs together may ask for 4 of 18 cores and 16 of 64 GB, and are slowed when they use more than 25% of the CPU
In force: it is 09:50
Undo: loadcap limits when 08:00-23:00 --cpu off --ram off --cap off
```

By day a job that asks for more than 4 cores or 16 GB waits until 23:00. One that still runs at 08:00 goes on, slowed.
In the morning, [`loadcap report --days 1`](look.md#look-back-loadcap-report) lists the longest waits and what ended badly.

## A paused job holds up the others

`loadcap pause ID` freezes a job without losing its work, but the job keeps its cores, memory and slots.
`loadcap status` says how many wait for it, and has both ways out:

```console
$ loadcap status
  j_c8fd7d217e10  paused          pid=61320   next build [paused by hand 1 s ago, keeps 8 cores and 12 GB; 1 job waits for it: `loadcap resume j_c8fd7d217e10` or `loadcap stop j_c8fd7d217e10`]
```

`resume` lets it go on where it was. `stop` ends it and frees what it kept. Each takes several ids.

`loadcap pause --all` pauses every job that runs or waits now, those of other agents and terminals too. **A job that is started later isn't
paused:** it runs if there is room. `loadcap resume --all` lets every paused job go on, also one that was paused on its own before.

## The disk fills up

Make new jobs wait while less than 10 GB is free. **Running jobs can still fill the disk.**

```console
$ loadcap limits --keep-disk 10
Disk kept free: 10 GB now in force (set by you), was off
note: checked before a job starts, on its volume and on the one of your home folder; running jobs go on when the disk fills up
No job runs or waits now; this counts for the next one.
Undo: loadcap limits --keep-disk off
```

[`loadcap disk`](look.md#what-takes-the-space-loadcap-disk) shows which build folders and worktrees take the space.

## My tests wait behind an agent's build

Put them in front. `loadcap status` shows the id:

```console
$ loadcap priority j_fec04a2bec92 1
priority 1 (first) for 'npm test'
```

They are next, but the job that runs goes on. To make room at once, `loadcap stop ID` ends that one, and its work is lost.
Start a job that can wait for all others with `--priority 3`: `loadcap run --priority 3 -- npm run build`.
[Priority, slot or time limit: which one when](run.md#who-goes-first)

## My agent has ten builds and the other one waits

The other one waits for the running build and at most one more, not for ten: within a priority, [agents take turns](architecture.md#held-back-taking-turns).
To serve the oldest job first, whoever it belongs to:

```console
$ loadcap limits --turns off
--turns off (oldest first): now in force, was on
No job runs or waits now; this counts for the next one.
Undo: loadcap limits --turns on
```

## I want to see who uses what

`loadcap top` shows it live: which agent started a job, what it asked for and what it uses.
[An example, and its keys](look.md#watch-the-queue-loadcap-top)

## What loadcap can't limit

- **The memory that all jobs use together.** `loadcap limits --ram` counts what they ask for. The nearest is a limit for each job and a number of jobs:
  with `"job_max_ram_gb": 8` in [`config.json`](configuration.md#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb) and `loadcap limits --jobs 3`
  they use about 24 GB at most, unless a run has a larger `--ram` or `--max-ram`, or `--max-ram 0`. When less memory is free than
  [you keep](#keep-some-of-the-computer-for-me), the guard stops jobs.
- **Programs outside the queue:** your browser, an app, a build that nobody started with `loadcap run`, a daemon such as Docker's.
- **The memory of a graphics card.** `--vram` only says what a job needs.
- **Disk space and network.** `--disk` and `--keep-disk` check the space before a job starts.
- **One agent.** A limit is for all jobs or for one. Between agents there are [turns](#my-agent-has-ten-builds-and-the-other-one-waits) and priorities.
