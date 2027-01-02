# Put a command in the queue: `loadcap run`

**1. Start a build when there is room for it.** Write `loadcap run --` in front:

```console
$ loadcap run -- npm run build
loadcap run: asks the queue for 4 cores and 4 GB (usual for npm run build)
```

If the cores or the memory are taken, it waits and says why. You get the command's own output and [exit code](#how-a-run-can-end).

**2. Say what it needs**, when you know better than loadcap. Here it has to wait: another build runs, and `loadcap limits --cpu 6` is set.

```console
$ loadcap run --cpu 4 --ram 6 -- npm run build
loadcap run: queued, number 1 in the queue (waiting for CPU cores (4 of your cap of 6 asked for)); needs 4 cores and 6 GB, free for jobs: 2 cores and 25.8 GB; held by 'npm run build' (running 3 s)
```

Several commands need a shell: `loadcap run --cpu 4 --ram 4 -- sh -c 'npm ci && npm test'`. Without the numbers loadcap takes 2 cores and 2 GB for
such a line until it has measured it. A variable goes in front: `NODE_ENV=test loadcap run -- npm test`.
PowerShell and cmd [write both differently](faq.md#does-it-run-on-windows).

| Also | |
|---|---|
| `--max-cpu 4`, `--max-ram 8` | [a limit](#limits): above 4 cores the command is slowed, above 8 GB it is ended |
| `--max-time 40m` | [end it](#a-time-limit) when it still runs 40 minutes after its start |
| `--slot simulator` | [one at a time](#things-only-one-job-may-use---slot), for a simulator, a port or a test database |
| `--max-wait 90` | [give up waiting](#giving-up-after-a-while---max-wait) after 90 seconds with exit code 75, and keep the place in the queue for 10 minutes |
| `--priority 1` | [go first](#who-goes-first) in the queue. 1: someone is waiting, 2: normal, 3: background |
| `--label "next build"` | the name in `loadcap status` and the dashboard |
| `--disk 10` | [wait for free disk space](#free-disk-space) |
| `--strict` | [never run without the queue](#never-without-the-queue---strict) |
| `--gpu` | the command uses the GPU: one such job at a time. [Two cards, or a training for the night](#graphics-cards) |
| `--vram 8` | how many GB of the card's memory it needs. Only shown: nothing waits for it |
| `-q` | don't say which sizes were chosen or why it waits |

All options: `loadcap run --help`.

On this page: [sizes](#sizes), [limits](#limits), [who goes first](#who-goes-first), [slots](#things-only-one-job-may-use---slot), [waiting and giving up](#waiting-and-giving-up),
[exit codes](#how-a-run-can-end), [the project file](#the-project-file-loadcapjson), [scripts and Makefiles](#shell-scripts-makefiles-and-npm-scripts).
Elsewhere: [see all jobs](look.md), [limits for all jobs together](control.md), [try three builds in Git worktrees](worktrees.md).

## Sizes

`--cpu` is how many cores the command keeps busy, `--ram` its highest memory use in GB. Both only reserve room in the queue: **a
command can use more than it asked for**. For a wall, set a [limit](#limits).

Leave them out and loadcap takes the first of these that it has, for cores and memory separately:

1. the [project file](#the-project-file-loadcapjson)
2. what earlier runs of this command used
3. the [usual size](#usual-sizes) of a well-known command
4. 2 cores and 2 GB

Such a size is cut to what the machine and your limits allow, so it is never the reason that a command is refused. A number
you type is not cut. If it can never fit (more than all cores, than the memory minus
[what stays free](configuration.md#settings), or than your `loadcap limits`), the command isn't started: exit code 1. A
[limit by situation](configuration.md#limits-by-situation) only makes it wait.

<a id="alone"></a>**`--cpu all` runs the command alone**, for a benchmark: `loadcap run --cpu all -- cargo bench`. It takes all cores that jobs may
have now, so it waits until no other job holds one, and later jobs wait for it. What doesn't take cores in the queue still runs beside it: your other programs,
jobs with `--cpu 0`, and commands that an agent's hook starts directly because they are quick.

If a refusal says `your cap of 6561 MB` and the job fits in that much memory, retry with `--ram 6561MB` or `--ram "6561 MB"`.

**Say a number when** the work happens outside the command (Docker, a Gradle or Bazel server that was there before), when the memory peak lasts
only seconds, or when this run is much bigger than the ones before.

### Sizes learned from earlier runs

```console
$ loadcap run -- npm run build
loadcap run: asks the queue for 4 cores and 7.5 GB (learned from 6 earlier runs)
```

- **Memory:** the largest of the last 8 runs plus 20%. It is read about every 5 seconds, so **a shorter peak can be missed**.
- **Cores:** the average over the run, at most half of the machine's (at least 4).
- **The least** is 2 cores and 2 GB, after three full runs 1 core and 1 GB. For tools with a daemon (`docker`, `gradle`, `sbt`, `bazel`, `dotnet`, ...) it stays at 2,
  and the usual size counts when it is larger. When other programs leave less than that and no job of loadcap's runs, a command gets what is free, down to 1 GB,
  unless earlier runs used more than there is.
- **Which runs count:** those that ended well, took at least 10 seconds and were not paused or slowed. Others, and Vitest while it watches in a terminal,
  can only raise the size.
- **Too high after one unusual run?** It drops out after 8 more that count. If the unusual run failed or was stopped, runs that fail or are
  slowed bring that nearer too, if they take 10 seconds. Until then type `--ram`, or give the command a size in the [project file](#the-project-file-loadcapjson).
- **The same command** means the same program and arguments in the same project. All worktrees of a Git repository are one project. A new test filter
  (`pytest -k login`) starts from what other filters needed.
- **A program that comes from stdin** (`python - <<EOF`, `duckdb shop.db < report.sql`) is not remembered: it can be another one each time. Give it
  `--ram`, or put it in a file.
- **After 30 minutes at the front of the queue** a command whose size loadcap chose starts with what is free, at least 2 GB. A line says so if that is far less
  than it used before.

`loadcap sizes` shows what loadcap has learned, `loadcap sizes forget` erases all of it. `loadcap sizes off` stops learning and using these sizes, `loadcap sizes on`
turns both on again.

This stays on your computer: a hash of the command, the program's name and the numbers. Entries go after 60 days without a run.

### Usual sizes

| Command | Cores | GB |
|---|---|---|
| `cargo build`, `tauri build`, `xcodebuild`, `maturin` | half of the machine's | 8 |
| `gradle` | half | 6 |
| `next build` | 4 | 6 |
| `cargo test`, `cargo check`, `go build`, `go test`, `swift build`, `ninja`, `cmake --build`, `bazel build`, `turbo run build`, `jest`, `vitest`, `playwright test`, `ffmpeg`, `blender` | half | 4 |
| `npm run build`, `npm test`, `vite build`, `pytest`, `make`, `mvn`, `dotnet build`, `docker build` | 4 | 4 |
| `tsc`, `bun test`, `deno test` | 2 | 3 |

"Half" is at least 4 cores. `cmake --build DIR` takes 2 if DIR is set up for make (CMake's default on macOS and Linux) and there is no `-j`:
then it compiles one file at a time. `ffmpeg` takes 2 cores and 2 GB if it encodes no video (`-c copy`, only the sound, one picture).
A script in `package.json` gets the size of what it starts, if that is in the list: `npm run build` with `next build` in it 6 GB, `npm test` with Vitest half of the cores.
[The whole list](../loadcap/agents/sizes.json)

A number of workers in the command counts instead: `pytest -n 6` and `xargs -P 6` ask for 6 cores. How many packages or tasks run at once doesn't
(`turbo --concurrency`, `nx --parallel`, `lerna --concurrency`, `yarn workspaces foreach -j`), as each of them may use several cores. Nor does `--test-threads`
alone, as Cargo compiles with every core first. Say `--cpu` there.

## Limits

| | What it does | Above it |
|---|---|---|
| `--cpu 4`, `--ram 6` | reserves room in the queue | nothing |
| `--max-cpu 4` | holds this job to 4 cores on average | the job is slowed |
| `--max-ram 8` | the most this job may use | the job is ended, exit code 122 |
| `--max-time 40m` | [how long this job may run](#a-time-limit) | the job is ended, exit code 124 |

A limit is for the command and everything it starts, not for a daemon that was already running (Docker, Bazel, Gradle, sbt 2): there use the tool's own option,
such as `docker run --cpus 2 -m 4g`. The same goes for MSBuild (`dotnet build`) if you have set `MSBUILDDISABLENODEREUSE=0`: its builds then share processes.

Who holds it depends on the system:

| | macOS | Linux | Windows (experimental) |
|---|---|---|---|
| `--max-cpu` | loadcap, with [short pauses](#a-cpu-limit) | the system, if it lets you; otherwise as on macOS | the system |
| `--max-ram` | loadcap looks many times a second, so a job [can get past it](#a-hard-memory-limit) for a moment | the system with cgroup v2 and systemd; otherwise as on macOS | the system. Counts memory the programs asked for, so set it higher |
| Change it while the job runs | both | both | only `--max-cpu` |

**For every run:** `"job_max_cpu_cores": 4` and `"job_max_ram_gb": 8` in `~/.loadcap/config.json` ([configuration](configuration.md#a-limit-for-every-run-job_max_cpu_cores-job_max_ram_gb)).
`--max-cpu 0` and `--max-ram 0` lift them for one run. A `--cpu` or `--ram` above them raises them for that run.

**For a job that already runs:**

```console
$ loadcap limits --job j_169f8fa61c49 --max-cpu 2 --max-ram off
'next build': at most 2 cores now in force (set for this job), was at most 4 cores and 8 GB
Undo: loadcap limits --job j_169f8fa61c49 --max-cpu 4 --max-ram 8
```

A memory limit below what the job uses now is refused.

**When nobody can hold a limit** that you typed, the command isn't started: exit code 69. One from `config.json` or the project file is left out, and a line says so.
If a limit is lost while the command runs, the command goes on, and `loadcap status` says `NOT held now` with the reason.

**On Linux**, a CPU or memory limit around the command, such as `systemd-run --user --scope -p MemoryMax=2G`, still applies. loadcap then leaves the command
in that scope and holds its own limits as on macOS, with pauses and a watcher.

### A CPU limit

On Windows the system holds the limit exactly, and on Linux where systemd lets you limit the CPU (by default since version 252). Everywhere else loadcap pauses the job for
moments, mostly 0.15 seconds and never more than half a second at a time. A job below its limit is never paused.

What can go wrong while a job is paused for moments (also with `loadcap cap` and the fan limit):

- **Tests with a tight timeout** can fail, and measured times are wrong.
- **zsh scripts can get a wrong exit code**, 19 or 145, from `$(...)` or `wait`, although the command was fine. Run them with bash or sh.
- **Many short processes at once, each in a process group of its own,** can get above the limit.
- **On Linux** a few programs report an error (`EINTR`) after a pause, or wait too long. Better let the system hold the limit: Ubuntu 24.04 does. On
  [openSUSE](faq.md#opensuse) and Ubuntu 22.04 [allow it once](https://rootlesscontaine.rs/getting-started/common/cgroup2/), then `systemctl --user daemon-reexec`.

The smallest limit is 0.5 cores. `--max-cpu 4 --cpu 8` contradict each other: exit code 2. With `loadcap cap` or the fan limit the strictest counts. Inside
another loadcap job `--max-cpu` works only if that job is held to no more itself.

If the coordinator (loadcap's background process) stops, the command runs on without the pauses until it is back.

### A hard memory limit

```console
$ loadcap run --max-ram 8 -- npm test
loadcap run: memory limit: 'npm' used 8.04 GB, more than the 8 GB it may use (--max-ram), so it was ended with all its processes (exit code 122)
  most of it: node 7.3 GB (pid 4711), node 0.41 GB (pid 4709)
```

- **The command gets no time to clean up:** temporary files and lock files stay.
- **It can get past the limit.** Only Linux with a systemd scope of the job's own, and Windows, never allow that. Elsewhere a small process looks up to 200 times a second. On a Mac
  with an M5 Pro one process that took 10 GB/s got at most 70 MB further, four that took 31 GB/s together about 1 GB (`bench/max_ram.py`). Leave some room.
- **What counts:** private memory, also when compressed or swapped out, and shared memory once. Files that are only read don't count.
- **What escapes:** processes of another user (`sudo`), files in a RAM disk, and a daemon that detaches itself at once. A build daemon that the command starts is part of the job.
- **It holds without the coordinator** too.
- `--max-ram 8 --ram 10` contradict each other: exit code 2.

**On Windows** all memory that the programs *asked for* counts, also what they never touched (Task Manager's "Commit size"), so set the
limit higher. The program may print its own error first, such as `MemoryError`, and sometimes ends with its own exit code instead of 122.

Without `--max-ram`, `loadcap run` tells you once when a command uses more than twice what it asked for and at least 4 GB more. When memory runs short,
[the guard stops such jobs first](architecture.md#whom-the-guard-asks-first).

<a id="a-command-that-hangs"></a>

### A time limit

A command that hangs keeps its place in the queue until somebody ends it. With a time limit loadcap does that:

```console
$ loadcap run --max-time 40m -- npm test
loadcap run: time limit: 'npm' still ran after 40 min (--max-time), so it was ended with all its processes (exit code 124). The time in the queue doesn't count
  If it hangs, it will do so again. Look what it waits for: a server, a question, changes to files (watch mode).
  If it needs longer, allow more with --max-time
```

- **The clock starts with the command,** not while it waits. While somebody has paused the job, it stands still.
- The command gets SIGTERM and 10 seconds to clean up, then everything it started is killed. On Windows it ends at once.
- `90` and `90s` are seconds. `40m`, `1.5h`, `1h30m` and `2m30s` work too.
- **For every run,** also those that the hook of your agents starts: [`"job_max_minutes": 40`](configuration.md#a-time-limit-for-every-run-job_max_minutes) in
  `~/.loadcap/config.json`. Off unless you set it. `--max-time 2h` gives one run more, `--max-time 0` lifts it.
- **It holds without the coordinator** too. Only a job that [Resume starts again](configuration.md#relaunch-allow_relaunch) has none, and one that goes on
  after `nohup` when its `loadcap run` was killed.
- **What escapes:** a daemon that detaches itself at once, and work in one that was already there, such as a Docker container.

### Workers inside a command

A reservation doesn't stop a tool from starting one worker per core. So with `--cpu N`, a CPU limit of N or `loadcap limits --cpu N`, `loadcap run` sets these variables to N:

| Variable | For | Not set when |
|---|---|---|
| [`CARGO_BUILD_JOBS`](https://doc.rust-lang.org/cargo/reference/config.html#buildjobs) | `cargo` | a Cargo config file says `jobs` |
| [`GOMAXPROCS`](https://pkg.go.dev/runtime#hdr-Environment_Variables) | `go build`, `go test` and every Go program, `bun test --parallel` | the command has `-bench` |
| [`CMAKE_BUILD_PARALLEL_LEVEL`](https://cmake.org/cmake/help/latest/envvar/CMAKE_BUILD_PARALLEL_LEVEL.html) | `cmake --build DIR` | DIR isn't for Ninja or Xcode |
| [`PYTEST_XDIST_AUTO_NUM_WORKERS`](https://pytest-xdist.readthedocs.io/en/stable/distribution.html) | `pytest -n auto` | `PYTHON_CPU_COUNT` is set |
| [`MESON_TESTTHREADS`](https://mesonbuild.com/Unit-tests.html) | `meson test` | `MESON_NUM_PROCESSES` is set |
| [`DENO_JOBS`](https://docs.deno.com/runtime/reference/env_variables/) | `deno test --parallel` | |
| [`DJANGO_TEST_PROCESSES`](https://docs.djangoproject.com/en/stable/ref/django-admin/#envvar-DJANGO_TEST_PROCESSES) | `manage.py test --parallel` | |
| [`PARALLEL_PROCESSOR_COUNT`](https://github.com/grosser/parallel#tips) | `parallel_rspec`, `rake parallel:spec`, `rubocop` | (`PARALLEL_TEST_PROCESSORS` wins, except for `rubocop`) |
| [`DOTNET_PROCESSOR_COUNT`](https://learn.microsoft.com/en-us/dotnet/core/compatibility/core-libraries/6.0/environment-processorcount-on-windows) | `dotnet build`, `test`, `publish`, `pack`, `msbuild` | the command is another one |
| `GRADLE_OPTS` with [`org.gradle.workers.max`](https://docs.gradle.org/current/userguide/build_environment.html#sec:gradle_configuration_properties) | `gradle`, `gradlew` | a `gradle.properties` has that line |

- `--cpu` counts first, then the smaller of the other two. N is for each run: two at once may start N workers each.
- What you have set yourself stays, and an option such as `cargo build -j 8` wins.
- It is a request, not a wall: `cargo test` still runs its test threads on every core.
- A size that loadcap chose sets nothing.
- A command that waits or runs keeps its number when you change your limits.
- Turborepo and tox pass on only the variables you name in `turbo.json` or `pass_env`.
- Switch it off with `--no-worker-limits`, or `export LOADCAP_WORKER_LIMITS=0` for all runs.

Left out on purpose:

- `MAKEFLAGS`, `CTEST_PARALLEL_LEVEL`, `VITEST_MAX_WORKERS`, `PARALLEL_WORKERS`, `TURBO_CONCURRENCY`, `NX_PARALLEL`: things would run together that a project runs one after another.
- `RUST_TEST_THREADS`, `NEXTEST_TEST_THREADS`, `GOFLAGS`: they override the project's or your own settings.
- `PYTHON_CPU_COUNT`, `OMP_NUM_THREADS`, `RAYON_NUM_THREADS`: they reach every program and can change results.

### Options of other tools

These need the number in the command:

| Tools | Option |
|---|---|
| Jest, Vitest, Playwright | `jest --maxWorkers=4`, `vitest --maxWorkers=4`, `playwright test --workers=4` |
| Make, Ninja, SCons, Swift, Xcode | `make -j4`, `ninja -j4`, `scons -j4`, `swift build -j 4`, `xcodebuild -jobs 4` |
| Turborepo, Nx, Lerna, Yarn | `turbo run build --concurrency=2`, `nx run-many -t build --parallel=2`, `lerna run build --concurrency 2`, `yarn workspaces foreach -A -p -j 2 run build` |
| CTest, Meson, Bazel, Buck2, Maven, Dune, Zig | `ctest -j 4`, `meson compile -j 4`, `bazel build --jobs=4`, `buck2 build -j 4`, `mvn -T 2`, `dune build -j 2`, `zig build -j2` |
| Rust tests | `cargo test -- --test-threads=4`, `cargo nextest run -j 4 --build-jobs 4` |
| Dart, Flutter, Expo | `dart test -j 4`, `flutter test -j 4`, `expo export --max-workers 4` |
| Ruby | `parallel_rspec -n 4`, `rake "parallel:spec[4]"`, `PARALLEL_WORKERS=4 bin/rails test` |
| Elixir, PHP | `mix test --max-cases 4`, `paratest --processes=4` (`pest` and `artisan test` with `--parallel` too), `psalm --threads=4` |
| Media, documents, data | `ffmpeg -threads 4`, `remotion render --concurrency=4`, `blender -b file.blend -t 4 -a`, `sphinx-build -j 4`, `zstd -T2`, `SET threads = 4` in DuckDB |

Others take no number, for example `next build` and Vite. [`--max-cpu`](#a-cpu-limit) holds them.

## Who goes first

Without any option, agents take turns, each with its oldest job. Change something only when you have one of these cases:

| You want | Use | What it doesn't do |
|---|---|---|
| this one next | `loadcap run --priority 1 -- npm test`. It waits already: `loadcap priority ID 1` | make room: what runs goes on |
| this one after all others | `loadcap run --priority 3 -- npm test` | promise a start: it waits as long as others with 1 or 2 wait for room |
| never two at once, as they share a port or a simulator | [`--slot port-3000`](#things-only-one-job-may-use---slot) | decide which of them is first |
| an answer before the agent's time limit | [`--max-wait 90`](#giving-up-after-a-while---max-wait) | limit how long the command runs: that is [`--max-time`](#a-time-limit) |
| fewer jobs by day, on battery or while you type | [`loadcap limits when active 50%`](configuration.md#limits-by-situation) | plan one command: it counts for all jobs |

- **Priority only orders the queue.** It gives no more cores. When memory runs short, the guard stops
  [a job that uses far more than it asked for](architecture.md#whom-the-guard-asks-first) first, then the lowest priority.
- **Nobody overtakes.** While the first in the queue waits for cores or memory, smaller jobs behind it wait too. One that waits for a slot holds up only those that want the same slot.
  And if no loadcap job runs, but your other programs hold the memory that the first one asked for, the next that fits starts.
- **Keep 1 for the exception.** If every job has it, the order is the same as without it.
- **They go together:** `loadcap run --priority 1 --slot test-db --max-wait 90 -- pytest`.
- **After `--max-wait` gave up**, a `loadcap priority ID 1` is forgotten. Put `--priority 1` into the next try: the kept place still counts.

<a id="things-only-one-job-may-use---slot"></a>
## Slots: things only one job may use

Two test runs on one simulator break each other. Give every command that uses it the same `--slot`. The name needs no setup.
The same goes for two runs of `next build` in one folder: without a slot, one of them fails.

```bash
loadcap run --slot simulator -- xcodebuild test -scheme App -destination 'platform=iOS Simulator,name=iPhone 17'
loadcap run --slot port-3000 -- npm run test:e2e
loadcap run --slot test-db -- pytest tests/integration
```

If the first was started with `--label "tests A"`, the second one says:

```
loadcap run: queued, number 1 in the queue (waiting for the slot simulator, held by 'tests A'); 'tests A' has held it for 2 s
```

`loadcap slots` shows who holds what and who waits. For scripts, `loadcap slots --json` prints schema version 1 and the slots array, empty when there are no slots. For your agents, put the slot into the [project file](#the-project-file-loadcapjson): then they
use it without being told. The same name in two projects is the same slot.

**More than one place.** With values, each job gets one of them in a variable:

```console
$ loadcap slots set simulator --values UDID1,UDID2
simulator has 2 places: UDID1, UDID2
Undo: loadcap slots remove simulator
$ loadcap run --slot simulator -- sh -c 'xcodebuild test -scheme App -destination "id=$LOADCAP_SLOT_SIMULATOR"'
loadcap run: got simulator=UDID1
```

The `sh -c '...'` is needed, or your own shell fills in the variable too early. `loadcap slots set simulator 2` makes two places without values, `loadcap slots remove simulator` goes back to one.

- **The name is only an agreement.** loadcap doesn't look at the simulator or the port. A command without the `--slot` can still get in the way.
- **Up to 4 slots** for one job.
- **It ends with the command.** A paused job keeps its slot. A server that the command leaves in the background isn't covered.
- **Never without it:** if loadcap can't give the slot, the command isn't started: exit code 69.
- **Inside another loadcap job** give the slot to the outer command. An inner one can only use what the outer one holds.

<a id="graphics-cards"></a>**Graphics cards.** With one card, `--gpu` is enough. With two, `--gpu` can't say which one is free, and most programs then take the first. Use a slot
with the numbers of the cards:

```console
$ loadcap slots set gpu --values 0,1
gpu has 2 places: 0, 1
Undo: loadcap slots remove gpu
$ loadcap run --slot gpu --cpu 4 --ram 16 -- sh -c 'CUDA_VISIBLE_DEVICES=${LOADCAP_SLOT_GPU:?no card number} python train.py'
loadcap run: got gpu=0
```

The `:?` matters: with an empty `CUDA_VISIBLE_DEVICES` a program sees no card, and many then train on the CPU without a word. Runs that wait for the night
also want the slot, or `--gpu --strict`: if loadcap is gone for over a minute, a plain `--gpu` job starts all the same, on a card that is in use.
Use one of the two for all your trainings: a `--gpu` job and one with the slot don't know of each other.
loadcap doesn't look at the card's own memory. [A script for it, and when another queue fits better](https://ibrahem-al.github.io/loadcap/queue-training-runs-gpu/).
Tried with stand-in cards, not with a real NVIDIA card.

## Waiting and giving up

`loadcap run` waits as long as it takes. It says why at once and about every 30 seconds
([what the lines mean](agent-integration.md#what-agents-see-while-they-wait)). Ctrl-C leaves the queue.

If no loadcap job runs and only other programs hold the memory, the first in the queue starts after 30 seconds all the same, if it fits
with a little to spare.

An idle Gradle daemon keeps several GB for up to three hours. On macOS and Linux the next Gradle build, which uses that memory, doesn't wait for it: about 1 GB
free beside the daemon is enough on a small computer. Other commands do wait. If they wait long, `./gradlew --stop` gives the memory back, but ends running builds of that Gradle version too.

### Giving up after a while: `--max-wait`

```console
$ loadcap run --max-wait 90 -- npm test
loadcap run: gave up after waiting 90 s (--max-wait); it was number 2 in the queue: waiting for CPU cores (16 of 18 asked for)
loadcap run: the command was NOT started; this is not a failure of the command
loadcap run: its place in the queue is kept for 10 min. Do something else meanwhile, then run the same command again from the same folder: loadcap run --max-wait 90 -- npm test
```

The exit code is **75**. The next try gets the place back with or without `--max-wait`, but another command that started for the same agent meanwhile still
counts as a [turn](architecture.md#held-back-taking-turns). The kept place holds up nobody.

- Each agent session has its own place. Subagents of one session share it.
- The time also runs while the computer sleeps or the job is paused.
- Take at least 40 seconds. With less it gives up before the 30 seconds above are over.
- A number alone means seconds. `90s`, `5m`, `1.5h`, `1h30m` and `2m30s` work too.
- For all commands: `export LOADCAP_MAX_WAIT=90`, [in Codex](codex.md#variables) in its `config.toml`. `--max-wait 0` lifts it for one.
- It doesn't end a command that runs: that is [`--max-time`](#a-time-limit).

**Which value for an agent?** None for Claude Code and Codex CLI: normally they let a long command go on in the background. For an agent that ends commands after a
time, about 30 seconds less than that: 90 for 2 minutes. The command's own running time counts too, so let the agent ask for a longer timeout.
[What each agent does](works-with.md)

### Never without the queue: `--strict`

When the coordinator can't be reached or started, `loadcap run` runs the command directly and says so: loadcap can't pause or stop it then. With
`--strict` it doesn't run:

```
loadcap run: coordinator unavailable (no answer for a minute); the command was NOT started (--strict)
loadcap run: start the coordinator with `loadcap start`
```

The exit code is **69**. `--slot`, a `slot` in the project file, `--disk` and `--max-cpu` (except where Linux holds it) have the same effect.

### Free disk space

`loadcap run --disk 10 -- cargo build` waits until 10 GB are free on the volume of the current folder. For every new job: `loadcap limits --keep-disk 5`, and
`off` to undo it. Both flags accept MB, GB and TB. A plain number means GB. For example, `--disk 0.5TB` asks for 512 GB.

**It is a check before the start, not a quota.** Running jobs can still fill the disk. What running jobs asked for with `--disk` is added until they end. A job that waits
for space holds up nobody.

The number is the one of `df -h`. The Finder shows more: it counts space that macOS could clear.
[What fills the disk: `loadcap disk`](look.md#what-takes-the-space-loadcap-disk)

### While other programs keep the computer busy

loadcap adds up what its own jobs ask for. A game, a video call or a build that somebody started without it isn't in that sum, so a job starts beside them,
and everything gets slower. With this setting new jobs wait while other programs use more than 70% of the CPU, on average over half a minute:

```console
$ loadcap limits --start-below 70
$ loadcap run -- npm test
loadcap run: queued, number 1 in the queue (waiting for a less busy computer: other programs use 82% of the CPU, your limit is 70%; if it stays so, one job starts every 5 min)
```

It is off unless you set it, and `off` takes it back.

- **loadcap's own jobs don't count**, unlike in the system's load average: there the first build would hold up the second one.
- **It doesn't wait for ever.** If the computer stays busy, a job starts after 5 minutes. The next one starts when that one has ended, or 5 minutes later.
- When all cores are in use, half of your limit is enough to wait: the running jobs take cores from the other programs, which then seem to need less.
- What a job hands to a daemon, such as Docker's or Gradle's, counts as another program's.
- While a [training that reports by itself](training-client.md) runs, loadcap can't tell its use from that of other programs. After 5 minutes of that nothing waits for the load any more.
- It is a check before the start. To slow jobs that run: [`loadcap cap`](control.md#only-slow-the-jobs-without-a-limit-on-what-they-ask-for).
- An agent that ends commands after 2 minutes may give up before the job starts: [`--max-wait`](#giving-up-after-a-while---max-wait).

## How a run can end

You get the command's own exit code. The bold ones come from loadcap, always with a message on stderr: a command can also return 1, 69, 75, 122 or 124 by itself.

| Exit code | What happened | In the history |
|---|---|---|
| its own | the command ended by itself | Done, or Failed when it is not 0 |
| 130, 131, 137, 143 | a signal ended it (128 plus the signal): Ctrl-C, Ctrl-\\, `kill -9` or the system when memory ran out (on Linux `loadcap run` says so), `kill` | Failed |
| 143, 137 or its own (143 if that is 0) | the [guard](architecture.md#the-swapram-guard) stopped it because memory ran short. Run it again later | Failed |
| 143 or its own (143 if that is 0) | somebody used `loadcap stop`, `loadcap cancel` or the dashboard. An agent asks you before it starts the command again | Stopped or Cancelled |
| 137, on Windows usually 1 | its `loadcap run` was killed. The command [is ended too](architecture.md#when-loadcap-run-is-killed), but after `nohup` it goes on | Stopped, or Result unknown |
| 126, 127 | it can't be run, or wasn't found | Failed to start |
| **122** | it went over its [memory limit](#a-hard-memory-limit) | Failed |
| **124** | it still ran at the end of its [time limit](#a-time-limit) | Failed |
| **1** | never started: it asked for more than can ever fit | Refused |
| **1** | never started: cancelled while it waited, its `--session` has ended, or a limit in `config.json` is no number | Cancelled, Failed to start or nothing |
| **2** | never started: a wrong option or two that contradict each other | nothing |
| **69** | never started: no coordinator with [`--strict`](#never-without-the-queue---strict), or a `--slot`, `--disk`, `--max-cpu` or `--max-ram` that can't be held | nothing, Cancelled or Failed to start |
| **75** | never started: [gave up waiting](#giving-up-after-a-while---max-wait) | Cancelled |
| 130, 143 | never started: Ctrl-C, or an agent's time limit, while it waited | Cancelled |

- **Ctrl-Z** stops only `loadcap run`. The command goes on and keeps its place: use `loadcap pause` instead. If it still waits, bring it back with `fg`, or it
  can hold up the jobs behind it.
- **In the background** (`loadcap run ... &`) the command can't read from the terminal.

## The project file: `.loadcap.json`

Many projects need none: loadcap knows the [common tools](#usual-sizes) and [learns](#sizes-learned-from-earlier-runs) what your commands use. Write one if

- two runs would use the same port, simulator or test database: give them a `slot`
- agents should also queue a command that loadcap doesn't know, such as `tox` or `./scripts/check.sh`: `"heavy"`
- a command needs much more than usual from its first run on: `cpu`, `ram`, `disk`.

Put it at the top of your repository and commit it. loadcap 0.5.1 and older don't read it. The names and numbers below are examples.

**JavaScript:** the end-to-end tests start a server on port 3000. The script and the direct call each need an entry.

```json
{
  "commands": {
    "npm run build": {"cpu": 4, "ram": "8GB"},
    "npm run e2e": {"slot": "port-3000"},
    "npx playwright test": {"slot": "port-3000"}
  }
}
```

**Rust:** the release build needs much memory and disk space. Cargo's other commands need no entry.
(Do your worktrees share one target folder? [That needs a slot](worktrees.md#rust-worktrees-that-share-one-target-folder).)

```json
{
  "commands": {
    "cargo build --release": {"ram": "12GB", "disk": 20},
    "cargo xtask ci": "heavy",
    "just ci": "heavy"
  }
}
```

**Python:** the integration tests share a database, so they have a script of their own. Plain `pytest` needs no entry.

```json
{
  "commands": {
    "tox": "heavy",
    "./scripts/integration.sh": {"slot": "test-db"},
    "./scripts/import_data.py": {"cpu": 1, "ram": "8GB"}
  }
}
```

Then look at it with `loadcap project`, and ask about one command. This doesn't run it:

```console
$ loadcap project -- npm run e2e
/path/to/shop/.loadcap.json
  entry: 'npm run e2e'
  cores:    9 (usual for npm run e2e)
  memory:   4 GB (usual for npm run e2e)
  limit:    none
  slot:     port-3000 (from .loadcap.json): one at a time, unless `loadcap slots` gives it more places
  Options on the command line count more. With little free memory at the start, `loadcap run` asks for less and says so.
```

### What an entry can say

| In an entry | Meaning | Counts |
|---|---|---|
| `"cpu": 4` | cores to reserve | at once |
| `"ram": 6` | memory to reserve: GB, or a text such as `"6GB"` or `"512MB"` | at once |
| `"slot": "test-db"` | one at a time, as [`--slot`](#things-only-one-job-may-use---slot). One name: small letters, digits and `-` | at once |
| `"disk": 20` | wait until 20 GB are free, as [`--disk`](#free-disk-space) | at once |
| `"max_cpu": 6` | slow it above 6 cores, as [`--max-cpu`](#limits) | after `loadcap project trust` |
| `"max_ram": "10GB"` | end it above 10 GB, as [`--max-ram`](#limits) | after `loadcap project trust` |
| `"heavy"` instead of `{...}` | nothing special, only: queue it | at once |
| `"never"` instead of `{...}` | the agents' hook leaves it alone. `loadcap run` in front still queues it | after `loadcap project trust` |

- **What you leave out,** loadcap [works out](#sizes) as without the file. What you type counts more than the file: `--ram 4`, `--slot other`, `--disk 0`.
- **Different computers:** a size in the file counts more than what loadcap learned on yours. Leave `cpu` and `ram` out if the need differs much,
  for example because the command starts a worker for each core.
- **`cpu` only reserves.** To also ask Cargo to use one [worker](#workers-inside-a-command), run `loadcap run --cpu 1 -- cargo build`.
- **One mistake, and the whole file isn't used.** `loadcap run` says so and goes on without it. An unknown word is a mistake too, so there is no room for comments.
- **Your editor can check it too** while you type. Put this line before `"commands"`. It is for editors, loadcap doesn't open the address:
  `"$schema": "https://raw.githubusercontent.com/Ibrahem-al/loadcap/main/docs/loadcap.schema.json",`

| Command | What it does |
|---|---|
| `loadcap project` | Checks the file and compares its sizes with what loadcap measured here. |
| `loadcap project -- npm run build` | Shows which entry and sizes the command would get, without running it. |
| `loadcap project init` | Writes a first file from runs of 10 seconds or more on your computer. Never overwrites an existing file. |
| `loadcap project trust` | Accepts `max_ram`, `max_cpu` and `"never"`. It needs a yes in a terminal, so an agent can't give it by accident. Repeat after each change to the file. |

### Which commands an entry is for

- **Every command that begins with the same words.** `cargo build --release` is also for `cargo build --release -p app`, but not for `cargo build -p app --release`.
- **Whole words only.** `pytest tests/integration` is not for `pytest tests/integration/test_a.py`, which would then run without the slot. Hence the script above.
- **The longest one wins, alone.** It takes nothing over from a shorter one: a slot for `pytest` doesn't hold for a second entry `pytest tests/unit`.
  With the same number of words the first in the file wins: put `./web/check.sh` before `check.sh`.
- **Single tests too:** with `pytest` in the file, agents also queue `pytest tests/test_a.py`, which they otherwise start at once.
- **No difference:** launchers (`npx`, `uv run`, `python -m`), `npm`, `pnpm`, `yarn` or `bun` for a script, and `bash scripts/check.sh` for `./scripts/check.sh`.
  `just -q test` doesn't match `just test`. `xcodebuild -scheme App test` does match `xcodebuild test`: its action may stand anywhere.
- **Which file:** the nearest one from the current folder up to the top of the Git repository. Outside a repository and in the home folder there is none.
- **The [hook](agent-integration.md#the-hook-wrapping-heavy-commands-automatically)** queues listed commands if they are scripts of the project or common build and test tools. For
  others, such as `docker push`, write `loadcap run` in front: `loadcap project` says which. In PowerShell the hook only follows `"never"`.

### In somebody else's repository

The file can't start a program, open a path or raise your limits ([what a hostile file can do](SECURITY_REVIEW.md#the-project-file)). It can make its own commands
wait, and others behind them. Read it with `loadcap project`, which runs nothing, and look at:

- **`max_ram`, `max_cpu`, `"never"`:** they do nothing until you type `loadcap project trust`. You don't have to: everything else works without it.
- **Large `cpu` and `ram`:** they are cut to your limits and this computer, but such a command may have to wait until your other jobs have ended. Type your own
  `--cpu` and `--ram`.
- **`slot`:** the same name in two projects is one slot, so this one can hold up yours. Type another `--slot`.
- **`disk`:** more than you can free means waiting without end. `--disk 0` starts it.

To take back every yes, delete the folder `~/.loadcap/trusted-projects`.

## Shell scripts, Makefiles and npm scripts

You have a script of your own that all builds go through? [Keep its name, change the inside](own-queue.md). A Makefile that also works where loadcap isn't installed:

```make
# $(call GOVERN,cores,gb,label): "loadcap run ... --" when loadcap is installed, nothing otherwise
GOVERN = $(if $(shell command -v loadcap 2>/dev/null),loadcap run --cpu $(1) --ram $(2) --label "$(3)" --)

build:
	$(call GOVERN,4,6,next build) npm run build
```

In `package.json` add a second script, so that the plain one still works without loadcap:

```json
{"scripts": {"build": "next build", "build:queued": "loadcap run --cpu 4 --ram 6 -- next build"}}
```

<a id="just-mise-and-task"></a>**In a justfile, a mise task or a Taskfile** (macOS and Linux), this line does the same as `GOVERN`. Without loadcap the command runs directly.
A `--label` in it can't contain spaces, not even in quotes:

```sh
$(command -v loadcap >/dev/null && echo loadcap run --cpu 4 --ram 6 --) npm run build
```

Put it in front of the heavy target, not around the runner: with `loadcap run -- just ci`, targets that run side by side (`make -j`,
just's `[parallel]`, `deps` in Task, `depends` in mise) share one place in the queue and run together. With `--slot heavy` in each line, they run
[one at a time](#things-only-one-job-may-use---slot). just, mise and npm pass on the command's exit code; make ends with 2 for every failure, and Task with 201 (`task -x`
passes the code on).

**In a loop, `xargs -P` or `parallel`,** put it in front of each command. Then each one waits for its own room:

```bash
ls packages | xargs -P 8 -I{} loadcap run --priority 3 --cpu 2 --ram 2 -- npm test --prefix packages/{}
```

With `--priority 3`, a normal job goes before those that still wait. In front of `xargs`, one place is held until the whole list is done.

**A `loadcap run` inside another one doesn't queue.** It runs in the room of the outer one:

```
loadcap run: already inside a loadcap job, running in its 4 cores and 8 GB (less than the 16 GB asked for)
```

Give the outer command enough for all of it. An inner one left in the background keeps the outer one's place until it has ended too; `loadcap status` shows its pid.

On a CI runner: [several runners on one machine](ci-runners.md).

### Git hooks

A hook such as `.husky/pre-commit`, or a script that pre-commit or lefthook starts, which also works where loadcap isn't installed:

```sh
queue=""
if command -v loadcap >/dev/null; then queue="loadcap run --max-wait 90 --"; fi
$queue npm test
```

- **Give up in time.** pre-commit, lefthook and lint-staged show a hook's output only when it has ended, so a long wait looks like a commit that hangs. After
  90 seconds nothing is committed, and you read why. Run the same `git commit` again: [it keeps its place](#giving-up-after-a-while---max-wait).
- **To wait longer, wait before Git starts:** `loadcap run --cpu 4 --ram 4 -- git commit -m "..."`, with enough for the hook's tests: they run in that job's room.
  Otherwise, while a hook waits, `git commit -a` keeps the repository locked (`index.lock`), and pre-commit takes your unstaged changes out of the folder.

## Tab completion

In **Bash** (tried with 5.2.21 on Ubuntu, 3.2.57 on macOS and Git Bash 5.2.37 on Windows), save [loadcap.bash](../packaging/integrations/shell/loadcap.bash) and source it:

```bash
mkdir -p ~/.local/share/loadcap
curl -fsSL https://raw.githubusercontent.com/Ibrahem-al/loadcap/main/packaging/integrations/shell/loadcap.bash \
  -o ~/.local/share/loadcap/loadcap.bash
source ~/.local/share/loadcap/loadcap.bash
```

From a local checkout of loadcap, you can copy `packaging/integrations/shell/loadcap.bash` instead of downloading it.
For new shells, add the `source` line to `~/.bashrc`. Type `loadcap limi` and press Tab to complete `limits`.
After `loadcap run`, type a space and `--max`, then press Tab twice to see the matching options.
Bash reads each help page once per shell. After `loadcap cancel` and a space, Tab asks for the current job IDs.
After `loadcap run --` and a space, Tab completes the command to run.
With bash-completion installed, it can also complete that command's arguments.

For **zsh**, see [zsh-loadcap](https://github.com/Ibrahem-al/zsh-loadcap).
