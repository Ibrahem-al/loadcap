# Benchmark: more jobs than the memory can hold

loadcap exists for one case: several heavy jobs that together need more memory than the machine has. This page
measures that case. The same jobs are started all at once, and then through `loadcap run`.

**In short**, on a 4-core machine with 16 GB of RAM:

- **All at once, 21 of 88 jobs were killed** by the kernel because memory ran out. Through loadcap, none of 88
  were, with or without declared sizes.
- **VS Code type-checks finished much sooner through loadcap:** a median of 120 s instead of 219 s until all four
  had succeeded, counting the restarts of the killed ones.
- **Grafana builds finished slightly sooner:** 175 s instead of 191 s. With no sizes given it was 155 s. If you
  only count until the first batch is over, with one or two builds dead, all at once was faster than loadcap with
  declared sizes (156 s against 175 s).
- **The synthetic jobs usually finished later through loadcap** (66 s against 47 s, and 71 s against 62 s).
- **On a Mac with 7 GB** it is slowness, not kills: macOS killed no job, but started all at once, four Excalidraw
  builds were not done after 5 minutes in any of four runs. Through loadcap they took 141-191 s.
  [Details and limits](#on-a-mac).
- The benchmark also **found a loadcap bug** that could leave a queue waiting forever. It is fixed, and the results
  from before the fix are [below](#before-the-fix).

![Seconds until every job of the batch had succeeded, one mark per run](assets/benchmark-oversubscribed.svg)

## Results

Four runs of everything, each on its own fresh machine, measured on 2026-12-26 at commit `7269cdf`
([workflow run](https://github.com/Ibrahem-al/loadcap/actions/runs/51871855708), [raw results](../bench/results/oversubscribed-20261226)). Times are the median,
with the fastest and slowest run in brackets. That commit is 0.1.0 plus later changes and the guard fix
[below](#before-the-fix); 0.2.0 itself was not measured.

| Workload | How | Runs | Jobs that failed the first time | Killed by the OOM killer | First batch over after | Every job had succeeded after | Peak swap (GB) | Major page faults | Memory stall, full (s) |
|---|---|---|---|---|---|---|---|---|---|
| Grafana production build | All at once | 4 | 5 of 24 | 5 | 156 (140-192) s | 191 (170-228) s | 3.0 | 79509 (65680-114773) | 6 (4-7) |
| Grafana production build | loadcap, sizes declared | 4 | 0 of 24 | 0 | 175 (155-221) s | 175 (155-221) s | 0.0 | 3624 (3439-3995) | 0 |
| Grafana production build | loadcap, no sizes given | 4 | 0 of 24 | 0 | 155 (131-194) s | 155 (131-194) s | 0.0 | 3811 (3626-4287) | 0 |
| VS Code type-check | All at once | 4 | 8 of 16 | 8 | 154 (139-194) s | 219 (193-254) s | 3.0 | 951925 (721191-1066668) | 14 (10-38) |
| VS Code type-check | loadcap, sizes declared | 4 | 0 of 16 | 0 | 120 (114-161) s | 120 (114-161) s | 0.0 | 1638 (1496-1806) | 0 |
| VS Code type-check | loadcap, no sizes given | 4 | 0 of 16 | 0 | 124 (122-161) s | 124 (122-161) s | 0.6 (0.3-1.3) | 18382 (9731-98037) | 1 (0-2) |
| Synthetic, just over the RAM | All at once | 4 | 0 of 24 | 0 | 47 (37-111) s | 47 (37-111) s | 2.9 (2.3-3.0) | 1060498 (432171-3371347) | 10 (7-73) |
| Synthetic, just over the RAM | loadcap, sizes declared | 4 | 0 of 24 | 0 | 66 (65-66) s | 66 (65-66) s | 0.0 | 442 (382-450) | 0 |
| Synthetic, just over the RAM | loadcap, no sizes given | 4 | 0 of 24 | 0 | 66 (66-67) s | 66 (66-67) s | 0.0 | 294 (108-546) | 0 |
| Synthetic, far over the RAM | All at once | 4 | 8 of 24 | 8 | 39 (33-52) s | 62 (56-74) s | 3.0 (2.8-3.0) | 587434 (204383-1440883) | 12 (6-12) |
| Synthetic, far over the RAM | loadcap, sizes declared | 4 | 0 of 24 | 0 | 71 s | 71 s | 0.0 | 88 (52-173) | 0 |
| Synthetic, far over the RAM | loadcap, no sizes given | 4 | 0 of 24 | 0 | 71 (70-71) s | 71 (70-71) s | 0.0 | 192 (101-497) | 0 |

- **Failed the first time**: the job's exit code was not 0. Every one of these was an out-of-memory kill.
- **Every job had succeeded after**: the failed jobs were started again, together and in the same way, until all
  had succeeded.
- **Memory stall, full**: how long every task that wanted to run was waiting for memory (Linux PSI).

## What this shows, and what it does not

- With declared sizes, loadcap ran **one real build at a time**, because two did not fit: two VS Code type-checks
  need more memory than there is, and two Grafana builds that declare 3 cores each need more than 4 cores. A plain
  "one after another" loop should therefore take about as long. What loadcap adds is that nobody has to
  know that, or coordinate it between separate agents.
- Declaring sizes was **not always faster**. For Grafana the default of 2 cores and 2 GB let two builds run at once,
  and that was the fastest way in all four runs.
- **Without sizes, loadcap can still run out of memory.** Two VS Code type-checks were let in together
  as "2 GB" jobs, used 7 GB each, and the machine came down to 0.1-0.2 GB free and swapped up to 1.3 GB. In the
  four runs above every job still survived. In the runs before the fix, jobs were killed that way, on a machine whose
  swap was off. Give `--ram` for anything big.
- In those VS Code runs the memory guard also asked one job to stop. The job finished within the 45 s it is given.
  A longer job would have been **stopped by loadcap** (SIGTERM), so it would have had to be started again.
- The synthetic jobs are a bad case for loadcap by design. Each runs for 20 s by the clock, however little CPU
  it gets, so sharing the CPU costs "all at once" nothing. They also never read their memory again, so swapping it
  out is cheap. Real builds do neither.
- It is one kind of machine, a cloud VM with little swap (3 GB). macOS behaves differently: [see below](#on-a-mac).
- Nobody was using the machine. How it feels to work on it meanwhile was not measured here.
- Four runs are few, and the CPU model differed between machines. Compare the modes within one repetition, which
  always ran on the same machine.

## Method

**Machine.** GitHub-hosted `ubuntu-26.04` runner: 4 virtual cores, 15.3 to 15.6 GB usable RAM, a 3 GB swap file,
`vm.swappiness` 60. Each repetition of each workload gets its own runner, and all modes of that repetition run on it.

**Workloads.**

| Workload | Command | Jobs | One job alone | Together | Declared to loadcap |
|---|---|---|---|---|---|
| Grafana 13.4.1 production build | `pnpm run build` | 6 | 3.7-3.9 GB, 2.1-3.0 cores, 28-49 s | about 23 GB | `--cpu 3 --ram 4.5` |
| VS Code 1.151.1 type-check | `pnpm run typecheck-client` | 4 | 7.4-7.5 GB, 3.4-3.5 cores, 27-39 s | about 30 GB | `--cpu 3 --ram 7.5` |
| Synthetic, just over the RAM | `bench/workload.py --ram-gb 2.75 --cpus 2 --seconds 20` | 6 | 2.75 GB, 2 cores, 22 s | 16.5 GB | `--cpu 2 --ram 2.75` |
| Synthetic, far over the RAM | `bench/workload.py --ram-gb 4 --cpus 2 --seconds 20` | 6 | 4 GB, 2 cores, 22 s | 24 GB | `--cpu 2 --ram 4` |

Every build has its own checkout with its own `pnpm install`, as parallel agents in separate worktrees would.
The declared size of a real build is what one build alone used: mean cores rounded to a whole core, peak RAM
rounded up to the next 0.5 GB. It was set from trial runs before the runs on this page. Grafana's build cache is off
(`NX_SKIP_NX_CACHE=true`, `NX_DAEMON=false`), so that every build really builds.

**Modes.** `solo` is one job alone, for reference. `at-once` starts all jobs together. `loadcap` starts all together
through `loadcap run --cpu C --ram R -- <command>`. `loadcap-default` does the same with plain
`loadcap run -- <command>`, which stood for 2 cores and 2 GB when this was measured (sizes are now learned from
earlier runs).

**Order.** The order changes with every repetition, after `solo`: at-once, loadcap, default / default, loadcap,
at-once / loadcap, at-once, default / default, at-once, loadcap.

**loadcap.** A fresh isolated coordinator for each run (temporary home, port 7880) with every setting at its default:
RAM headroom 15 % of the machine (2.3 GB), guard mode `growth` with 64 MB, no CPU, RAM or job caps. The full
settings and the coordinator's own event log are in each result file.

**Between runs.** The page cache is dropped, swap is emptied, and 5 s pass.

**Measured** from the kernel's counters: `/proc/meminfo` (RAM in use is total minus available) and
`/proc/pressure/memory` every 0.25 s; `/proc/vmstat` for major page faults, swapped pages and out-of-memory kills.

**Given up** after 360 s for one batch, and 480 s for one mode with its restarts (at most 3).

**Two things that differ from a normal machine**, the same in every mode:

- The jobs get the highest out-of-memory score, so that the kernel kills a job and not the CI runner's agent. On your
  machine it might pick your editor or browser instead.
- The benchmark leaves the CI agent's systemd service for a control group of its own, without limits. In
  [the first attempt](https://github.com/Ibrahem-al/loadcap/actions/runs/51866286616) it had not: six of the eight machines with real builds shut down during "all at
  once", most likely because systemd stops a whole service when one process in it is killed for memory. Those runs
  say nothing about the jobs, and are not used. (Of the other two, one reached the time limit and one left no log.)

## On a Mac

macOS does not kill a job quickly when memory runs out. It compresses memory first, then swaps. So the question is how
slow the machine gets, and whether it can still be used. Four runs of everything on GitHub's standard `macos-26` runners
(Apple M1, virtual, 3 cores, 7 GB of RAM), measured on 2026-12-26 at commit `5bbc21a`, which has the loadcap of 0.2.1
([workflow run](https://github.com/Ibrahem-al/loadcap/actions/runs/51881415515),
[raw results](../bench/results/oversubscribed-macos-20261226)).
Medians, with the lowest and highest run in brackets.

| Workload | How | Runs | Jobs not finished after the first batch | Every job had succeeded after | A tiny command took, median | ...slowest 5 % | ...worst | Memory pressure raised for | Peak compressed memory (GB held) | Decompressed (GB) | Swap growth (GB) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Excalidraw production build | One job alone | 4 | 0 of 4 | 34 (30-53) s | 34 (34-46) ms | 99 (50-130) ms | 105 (52-144) ms | 0 s | 0.9 (0.7-1.0) | 0.0 (0.0-0.1) | 0.0 |
| Excalidraw production build | All at once | 4 | 16 of 16 | not within 300 s in 4 of 4 runs | 61 (59-68) ms | 518 (408-751) ms | 1050 (836-1590) ms | 191 (171-215) s | 8.7 (8.6-8.9) | 57.8 (35.9-59.4) | 0.5 (0.4-0.6) |
| Excalidraw production build | loadcap, sizes declared | 4 | 0 of 16 | 163 (144-191) s | 39 (32-42) ms | 90 (78-95) ms | 174 (129-243) ms | 0 s | 1.5 (1.0-2.1) | 0.4 (0.1-0.8) | 0.0 |
| Excalidraw production build | loadcap, no sizes given | 4 | 0 of 16 | 161 (141-171) s | 37 (32-39) ms | 95 (79-97) ms | 142 (115-375) ms | 0 s | 1.4 (1.1-1.9) | 0.3 (0.1-0.5) | 0.0 |
| Synthetic | One job alone | 4 | 0 of 4 | 21 (19-23) s | 31 (25-34) ms | 50 (36-67) ms | 55 (36-87) ms | 0 s | 0.6 (0.4-0.8) | 0.0 | 0.0 |
| Synthetic | All at once | 4 | 10 of 20 | 263 (228-299) s; not within 300 s in 2 of 4 runs | 222 (200-239) ms | 576 (470-747) ms | 1209 (1079-1980) ms | 269 (206-277) s | 8.8 (8.6-9.4) | 167.4 (96.9-174.4) | 0.7 (0.6-0.8) |
| Synthetic | loadcap, sizes declared | 4 | 0 of 20 | 77 (50-104) s | 46 (39-68) ms | 122 (105-153) ms | 217 (108-301) ms | 0 s | 1.9 (1.2-3.2) | 0.3 (0.2-5.5) | 0.0 |
| Synthetic | loadcap, no sizes given | 4 | 0 of 20 | 103 (100-165) s | 24 (23-44) ms | 65 (43-71) ms | 163 (86-279) ms | 0 s | 1.1 (0.5-2.0) | 0.2 (0.0-0.7) | 0.0 |

- **Jobs not finished after the first batch**: every one of them was still running when the benchmark gave up on it after
  300 s. macOS killed no job, and none failed by itself.
- **A tiny command**: once a second, a shell lists a folder and reads a 1 MB file. This is how long that took.
- **Memory pressure raised**: how long macOS itself reported "warn" or "critical". It was "critical" for at most 6 s in a run.
- **Decompressed**: how much memory had to be unpacked again because a job needed it.

**What this shows**

- **All at once, the builds hardly got anywhere.** One build alone takes 30-53 s. Four at once were not done after 300 s
  in any run, although they had used more CPU time by then (888-894 core-seconds) than all four need one after
  another (382-534). The synthetic jobs were done after 228 and 299 s in two runs, and not after 300 s in the
  other two. Through loadcap they took 50-165 s.
- **In all 16 comparisons on the same machine, the jobs were done sooner through loadcap**, with and without
  declared sizes. By how much is not known where "all at once" was given up on.
- **The machine got sluggish, not unusable.** While everything ran at once, a tiny command took 1.5 to 10 times as long as
  through loadcap in the median, and 0.8 to 2 s at worst. Through loadcap the worst was 0.4 s.
- **It was the compressor, not the swap.** Swap grew by less than 1 GB, but 36-174 GB were unpacked again.

**Where loadcap does badly on a small Mac**

- **It may never start a job that would fit.** An idle runner has 3.8-5 GB of its 7 GB free, and loadcap
  keeps 1.5 GB free. Grafana's build needs 3.7 GB and runs well alone here (68 s, no memory pressure). Declared as
  `--ram 4`, it was still waiting after 75 s on an idle machine when the check ended ("would leave 0.4 GB free,
  under the 1.5 GB headroom"), and nothing was running that could have made room. The only way around it is a
  much lower `ram_headroom_gb` in the settings (0.4 here), or declaring less than the job needs. For the same reason Excalidraw's build, which needs 2.52 GB, was declared as 2.5 GB
  and not rounded up to 3 GB as on Linux: 3 GB was not let in on an idle runner either.
  With the fix in 0.4.0 ([#45](https://github.com/Ibrahem-al/loadcap/issues/45)), a job using 3.7 GB with
  `--ram 4` started after 34 seconds in both runs and finished without swap growth or intervention from the memory guard.
- **It can let in one job too many.** In three of the four runs with declared sizes, a third synthetic job of 1.5 GB was
  started after 6-8 s, although only two fit next to the headroom. loadcap reads the free memory as macOS's "free" plus
  "inactive" pages, and inactive pages can belong to a running job, which is the most likely cause: with two jobs holding 3.0 GB, the
  free memory had gone down by only 1.5-2.2 GB. In run 3 the first three jobs then took 47-52 s instead of 19 s, with more
  unpacking of memory than in the other runs, and in run 4 62-68 s instead of 23 s. All finished.
  loadcap 0.4.0 fixes the memory estimate that let a third job start
  ([#46](https://github.com/Ibrahem-al/loadcap/issues/46)). In a separate comparison that happened in 3 of 15 runs before the
  fix and 0 of 15 after.
- loadcap ran **one build at a time**. A plain "one after another" loop should take as long or slightly less: loadcap needs
  up to 3 s to start the next job.

**What it does not show**

- **Nothing about later versions.** `main` has since changed how a job without declared sizes is sized and how free memory is
  checked before a job starts.
- **Nothing about larger Macs.** 7 GB and 3 cores is less than any Mac sold today, and the jobs were chosen to need
  far more than it has. With enough memory for all jobs, loadcap has nothing to gain here.
- **"No sizes given" looks safer than it is.** The default is 2 cores, so on 3 cores only one job runs at a time,
  whatever memory it needs. A Mac with 8 or more cores would let in several, as on [Linux](#what-this-shows-and-what-it-does-not).
- **How apps feel.** There was no screen and no open browser or editor. A small command needs little memory; an app whose
  memory was compressed or swapped out would be slower to come back. That was not measured.
- The synthetic jobs read all of their memory all the time, which is the worst case for a compressor. Real programs
  leave part of theirs alone.
- Whether macOS killed any *other* process is not fully known: it stopped idle background services, and only the first 60 lines
  of that log were kept.

**How it was measured, where it differs from Linux**

| Workload | Command | Jobs | One job alone | Together | Declared to loadcap |
|---|---|---|---|---|---|
| Excalidraw 0.18.1 production build | `yarn build` | 4 | 2.5 GB, 2.6 cores, 30-53 s | about 10 GB | `--cpu 3 --ram 2.5` |
| Synthetic | `bench/workload.py --ram-gb 1.5 --fill half-random --passes 20` | 5 | 1.5 GB, 1 core, 19-23 s | 7.5 GB | `--cpu 1 --ram 1.5` |

- Sizes come from [trial runs of one job alone](../bench/results/oversubscribed-macos-20261226/trial), and were fixed before the first
  comparison. The two Linux builds were not used: VS Code's type-check needs more memory than the machine has, and Grafana's
  is not let in (above). A debug build of swift-format was tried and dropped, at 173 s and 4.2 GB for one.
- The synthetic job does a fixed amount of work here, and its memory can be compressed to about half. The Linux one is
  almost all zeros, which macOS would compress to nothing.
- One install of the project, then copied for each job (`cp -c`, separate files).
- Before each run the file cache is emptied (`purge`). Swap cannot be emptied by hand: runs after "all at once" started with
  0.2-0.5 GB of it still in use. The table below has it for each run.
- The benchmark gives up on a batch after 300 s, and on a mode after 400 s. Jobs it had given up on were started again for the
  100 s left, all at once again, and did not finish then either.
- There is no memory stall counter (PSI) and no counter of kills on macOS. A job counts as killed if it ended by itself with an error;
  none did.

## When the jobs would have fit anyway

Then waiting only costs time. `bench/bench.py` starts N synthetic jobs (each holds some RAM and keeps some cores busy) all at once, then
the same jobs through `loadcap run` against an isolated instance, and records wall time, peak RAM in use,
peak swap growth, the highest 1-minute load average and the most jobs running at once.

Measured on an Apple M5 Pro (18 cores, 64 GB, macOS), Python 3.9, on 2026-12-13, with 6 jobs of
1.5 GB and 2 busy cores each for 20 s, and a loadcap cap of 6 cores
([raw result](../bench/results/20261213-012039.json)). The machine was not idle: other work was running in
both runs, which is why system CPU and total RAM in use are high in both.

| | All at once | Through `loadcap run` (cap 6 cores) |
|---|---|---|
| Wall time until all 6 finished | 22.8 s | 42.4 s |
| Most jobs running at once | 6 | 3 |
| Peak RAM growth over the start | 6.68 GB | 3.11 GB |
| Peak / mean system CPU (sampled every 0.5 s) | 93.4 % / 78.4 % | 62.5 % / 50.8 % |
| Highest 1-minute load average | 9.85 | 11.38 |
| Peak swap growth | 0 MB | 0 MB |
| Exit codes | all 0 | all 0 |

What this shows: loadcap trades wall time for headroom. Under the cap, half as many jobs ran at once,
the peak extra memory roughly halved, and the machine kept about a third of its CPU free, at the cost
of the batch taking about twice as long. The 1-minute load average is a slow-moving number that this
20-second test doesn't capture well (it is also affected by the other work on the machine). Neither run
swapped, because the test was deliberately kept far below the machine's RAM.

To reproduce: `python bench/bench.py --jobs 6 --ram-gb 1.5 --cpus 2 --seconds 20 --cap-cores 6`.
The script refuses to start if the jobs would need more than half of the RAM available at that moment.

## Before the fix

The [first complete run](https://github.com/Ibrahem-al/loadcap/actions/runs/51869885270) used loadcap without the fix, as on `main` at `8be61c7`
([raw results](../bench/results/oversubscribed-20261226-before-guard-fix)). It found two problems:

- **A bug in loadcap.** When memory got tight, the guard could ask a job to stop that was still *waiting* for its turn.
  Such a job has no process, so it holds no memory and can never confirm. If swap had grown by more than 64 MB
  as well, the guard then stayed active on an idle machine and the queue never moved again. That is the one "never"
  below: two type-checks waited until they were given up on. The guard now leaves waiting jobs alone.
- **A mistake in the benchmark.** On the machines with an Intel Xeon 6975P-C, resetting the swap left it off.
  This affects Grafana 2, VS Code 2 and synthetic-24gb 3 in this table only, all modes alike.

| Workload | How | Runs | Jobs that failed the first time | Killed by the OOM killer | First batch over after | Every job had succeeded after | Peak swap (GB) | Major page faults | Memory stall, full (s) |
|---|---|---|---|---|---|---|---|---|---|
| Grafana production build | All at once | 4 | 5 of 24 | 5 | 188 (125-227) s | 228 (173-264) s | 3.0 (0.0-3.0) | 79361 (43001-94157) | 4 (3-6) |
| Grafana production build | loadcap, sizes declared | 4 | 0 of 24 | 0 | 223 (168-234) s | 223 (168-234) s | 0.0 | 3640 (3148-3708) | 0 |
| Grafana production build | loadcap, no sizes given | 4 | 0 of 24 | 0 | 195 (139-199) s | 195 (139-199) s | 0.0 | 3830 (3300-4138) | 0 |
| VS Code type-check | All at once | 4 | 9 of 16 | 9 | 146 (60-181) s | 198 (185-262) s | 3.0 (0.0-3.0) | 893484 (53639-1144704) | 12 (2-17) |
| VS Code type-check | loadcap, sizes declared | 4 | 0 of 16 | 0 | 105 (91-167) s | 105 (91-167) s | 0.0 | 1503 (1431-1671) | 0 |
| VS Code type-check | loadcap, no sizes given | 4 | 4 of 16 | 2 | 147 (101-360) s | 172 (122-177) s; never in 1 of 4 runs | 0.1 (0.0-1.4) | 42444 (1876-134442) | 1 (0-3) |
| Synthetic, just over the RAM | All at once | 4 | 0 of 24 | 0 | 48 (41-64) s | 48 (41-64) s | 2.3 (2.3-3.0) | 425145 (345397-1008351) | 12 (7-21) |
| Synthetic, just over the RAM | loadcap, sizes declared | 4 | 0 of 24 | 0 | 66 s | 66 s | 0.0 | 128 (103-276) | 0 |
| Synthetic, just over the RAM | loadcap, no sizes given | 4 | 0 of 24 | 0 | 66 s | 66 s | 0.0 | 112 (103-453) | 0 |
| Synthetic, far over the RAM | All at once | 4 | 9 of 24 | 9 | 39 (25-78) s | 61 (49-100) s | 2.9 (0.0-3.0) | 198800 (1786-1848743) | 13 (0-42) |
| Synthetic, far over the RAM | loadcap, sizes declared | 4 | 0 of 24 | 0 | 68 (66-71) s | 68 (66-71) s | 0.0 | 162 (108-274) | 0 |
| Synthetic, far over the RAM | loadcap, no sizes given | 4 | 0 of 24 | 0 | 69 (66-71) s | 69 (66-71) s | 0.0 | 146 (99-245) | 0 |

## Every run

`Place` is the position in the order. `PSI some / full` are seconds in which some or all tasks waited for memory.

### The results on top of this page

| Workload | Rep. | Place | Mode | Batch (s) | OK | Failed | OOM kills | Timed out | All succeeded (s) | Restarts | Peak RAM (GB) | Peak swap (GB) | Swapped out / in (GB) | Major faults | PSI some / full (s) | At once | CPU (core-s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| grafana | 1 | 1 | solo | 28.0 | 1 | 0 | 0 | 0 | 28.0 | 0 | 5.1 | 0.00 | 0.0 / 0.0 | 2874 | 0.0 / 0.0 | 1 | 82 |
| grafana | 2 | 1 | solo | 34.4 | 1 | 0 | 0 | 0 | 34.4 | 0 | 5.1 | 0.00 | 0.0 / 0.0 | 3233 | 0.0 / 0.0 | 1 | 99 |
| grafana | 3 | 1 | solo | 27.7 | 1 | 0 | 0 | 0 | 27.7 | 0 | 5.2 | 0.00 | 0.0 / 0.0 | 2877 | 0.0 / 0.0 | 1 | 79 |
| grafana | 4 | 1 | solo | 49.0 | 1 | 0 | 0 | 0 | 49.0 | 0 | 4.9 | 0.00 | 0.0 / 0.0 | 3237 | 0.0 / 0.0 | 1 | 104 |
| grafana | 1 | 2 | at-once | 139.6 | 4 | 2 | 2 | 0 | 183.3 | 1 | 15.2 | 3.00 | 3.8 / 0.3 | 114773 | 6.5 / 4.4 | 6 | 553 |
| grafana | 2 | 4 | at-once | 168.8 | 5 | 1 | 1 | 0 | 199.0 | 1 | 15.5 | 3.00 | 3.7 / 0.6 | 85000 | 11.9 / 5.8 | 6 | 640 |
| grafana | 3 | 3 | at-once | 144.1 | 5 | 1 | 1 | 0 | 169.8 | 1 | 15.5 | 3.00 | 3.3 / 0.5 | 74018 | 11.1 / 5.2 | 6 | 556 |
| grafana | 4 | 3 | at-once | 191.5 | 5 | 1 | 1 | 0 | 227.6 | 1 | 15.5 | 3.00 | 3.5 / 0.4 | 65680 | 14.1 / 6.8 | 6 | 727 |
| grafana | 1 | 3 | loadcap | 155.1 | 6 | 0 | 0 | 0 | 155.1 | 0 | 5.1 | 0.00 | 0.0 / 0.0 | 3995 | 0.0 / 0.0 | 1 | 432 |
| grafana | 2 | 3 | loadcap | 185.2 | 6 | 0 | 0 | 0 | 185.2 | 0 | 4.9 | 0.00 | 0.0 / 0.0 | 3577 | 0.0 / 0.0 | 1 | 535 |
| grafana | 3 | 2 | loadcap | 165.4 | 6 | 0 | 0 | 0 | 165.4 | 0 | 5.4 | 0.00 | 0.0 / 0.0 | 3439 | 0.0 / 0.0 | 1 | 458 |
| grafana | 4 | 4 | loadcap | 221.4 | 6 | 0 | 0 | 0 | 221.4 | 0 | 4.7 | 0.00 | 0.0 / 0.0 | 3670 | 0.0 / 0.0 | 1 | 618 |
| grafana | 1 | 4 | loadcap-default | 131.1 | 6 | 0 | 0 | 0 | 131.1 | 0 | 8.4 | 0.00 | 0.0 / 0.0 | 3823 | 0.0 / 0.0 | 2 | 472 |
| grafana | 2 | 2 | loadcap-default | 170.9 | 6 | 0 | 0 | 0 | 170.9 | 0 | 8.6 | 0.00 | 0.0 / 0.0 | 3799 | 0.0 / 0.0 | 2 | 621 |
| grafana | 3 | 4 | loadcap-default | 138.5 | 6 | 0 | 0 | 0 | 138.5 | 0 | 8.4 | 0.00 | 0.0 / 0.0 | 4287 | 0.0 / 0.0 | 2 | 504 |
| grafana | 4 | 2 | loadcap-default | 194.1 | 6 | 0 | 0 | 0 | 194.1 | 0 | 8.3 | 0.00 | 0.0 / 0.0 | 3626 | 0.0 / 0.0 | 2 | 672 |
| vscode | 1 | 1 | solo | 29.9 | 1 | 0 | 0 | 0 | 29.9 | 0 | 8.8 | 0.00 | 0.0 / 0.0 | 1241 | 0.0 / 0.0 | 1 | 104 |
| vscode | 2 | 1 | solo | 27.2 | 1 | 0 | 0 | 0 | 27.2 | 0 | 8.8 | 0.00 | 0.0 / 0.0 | 1243 | 0.0 / 0.0 | 1 | 93 |
| vscode | 3 | 1 | solo | 38.5 | 1 | 0 | 0 | 0 | 38.5 | 0 | 8.9 | 0.00 | 0.0 / 0.0 | 1347 | 0.0 / 0.0 | 1 | 133 |
| vscode | 4 | 1 | solo | 28.7 | 1 | 0 | 0 | 0 | 28.7 | 0 | 8.8 | 0.00 | 0.0 / 0.0 | 1333 | 0.0 / 0.0 | 1 | 101 |
| vscode | 1 | 2 | at-once | 193.7 | 2 | 2 | 2 | 0 | 253.5 | 1 | 15.6 | 3.00 | 7.7 / 5.4 | 1066668 | 47.3 / 38.1 | 4 | 486 |
| vscode | 2 | 4 | at-once | 138.9 | 2 | 2 | 2 | 0 | 193.2 | 1 | 15.6 | 3.00 | 7.1 / 5.3 | 999337 | 15.1 / 10.9 | 4 | 411 |
| vscode | 3 | 3 | at-once | 168.0 | 2 | 2 | 2 | 0 | 244.4 | 1 | 15.6 | 3.00 | 7.4 / 5.8 | 721191 | 21.0 / 16.6 | 4 | 580 |
| vscode | 4 | 3 | at-once | 139.1 | 2 | 2 | 2 | 0 | 194.1 | 1 | 15.6 | 3.00 | 7.5 / 5.2 | 904513 | 13.6 / 10.3 | 4 | 416 |
| vscode | 1 | 3 | loadcap | 124.9 | 4 | 0 | 0 | 0 | 124.9 | 0 | 8.6 | 0.00 | 0.0 / 0.0 | 1596 | 0.0 / 0.0 | 1 | 434 |
| vscode | 2 | 3 | loadcap | 113.6 | 4 | 0 | 0 | 0 | 113.6 | 0 | 8.5 | 0.00 | 0.0 / 0.0 | 1496 | 0.0 / 0.0 | 1 | 390 |
| vscode | 3 | 2 | loadcap | 161.0 | 4 | 0 | 0 | 0 | 161.0 | 0 | 8.9 | 0.00 | 0.0 / 0.0 | 1806 | 0.0 / 0.0 | 1 | 554 |
| vscode | 4 | 4 | loadcap | 115.4 | 4 | 0 | 0 | 0 | 115.4 | 0 | 8.5 | 0.00 | 0.0 / 0.0 | 1680 | 0.0 / 0.0 | 1 | 383 |
| vscode | 1 | 4 | loadcap-default | 123.0 | 4 | 0 | 0 | 0 | 123.0 | 0 | 15.5 | 0.40 | 0.6 / 0.1 | 12810 | 0.9 / 0.6 | 2 | 442 |
| vscode | 2 | 2 | loadcap-default | 121.6 | 4 | 0 | 0 | 0 | 121.6 | 0 | 15.4 | 1.30 | 1.3 / 0.6 | 98037 | 2.1 / 1.9 | 2 | 420 |
| vscode | 3 | 4 | loadcap-default | 161.2 | 4 | 0 | 0 | 0 | 161.2 | 0 | 15.5 | 0.34 | 0.3 / 0.0 | 9731 | 0.6 / 0.5 | 2 | 597 |
| vscode | 4 | 2 | loadcap-default | 125.6 | 4 | 0 | 0 | 0 | 125.6 | 0 | 15.5 | 0.87 | 1.5 / 0.1 | 23953 | 3.2 / 2.2 | 2 | 427 |
| synthetic-17gb | 1 | 1 | solo | 21.9 | 1 | 0 | 0 | 0 | 21.9 | 0 | 4.0 | 0.00 | 0.0 / 0.0 | 122 | 0.0 / 0.0 | 1 | 46 |
| synthetic-17gb | 2 | 1 | solo | 21.7 | 1 | 0 | 0 | 0 | 21.7 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 77 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 3 | 1 | solo | 22.1 | 1 | 0 | 0 | 0 | 22.1 | 0 | 4.0 | 0.00 | 0.0 / 0.0 | 78 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 4 | 1 | solo | 21.3 | 1 | 0 | 0 | 0 | 21.3 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 76 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 1 | 2 | at-once | 111.1 | 6 | 0 | 0 | 0 | 111.1 | 0 | 15.6 | 3.00 | 3.1 / 1.9 | 1279010 | 77.8 / 73.4 | 6 | 191 |
| synthetic-17gb | 2 | 4 | at-once | 50.4 | 6 | 0 | 0 | 0 | 50.4 | 0 | 15.6 | 3.00 | 1.1 / 0.8 | 841986 | 14.0 / 12.4 | 6 | 167 |
| synthetic-17gb | 3 | 3 | at-once | 37.0 | 6 | 0 | 0 | 0 | 37.0 | 0 | 15.3 | 2.87 | 2.9 / 0.1 | 3371347 | 7.0 / 6.8 | 6 | 147 |
| synthetic-17gb | 4 | 3 | at-once | 44.4 | 6 | 0 | 0 | 0 | 44.4 | 0 | 15.6 | 2.32 | 2.3 / 0.1 | 432171 | 15.8 / 7.6 | 6 | 172 |
| synthetic-17gb | 1 | 3 | loadcap | 66.1 | 6 | 0 | 0 | 0 | 66.1 | 0 | 6.8 | 0.00 | 0.0 / 0.0 | 434 | 0.0 / 0.0 | 2 | 252 |
| synthetic-17gb | 2 | 3 | loadcap | 66.1 | 6 | 0 | 0 | 0 | 66.1 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 450 | 0.0 / 0.0 | 2 | 253 |
| synthetic-17gb | 3 | 2 | loadcap | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 450 | 0.0 / 0.0 | 2 | 252 |
| synthetic-17gb | 4 | 4 | loadcap | 65.4 | 6 | 0 | 0 | 0 | 65.4 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 382 | 0.0 / 0.0 | 2 | 248 |
| synthetic-17gb | 1 | 4 | loadcap-default | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 6.8 | 0.00 | 0.0 / 0.0 | 450 | 0.0 / 0.0 | 2 | 252 |
| synthetic-17gb | 2 | 2 | loadcap-default | 66.0 | 6 | 0 | 0 | 0 | 66.0 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 137 | 0.0 / 0.0 | 2 | 251 |
| synthetic-17gb | 3 | 4 | loadcap-default | 66.6 | 6 | 0 | 0 | 0 | 66.6 | 0 | 6.8 | 0.00 | 0.0 / 0.0 | 546 | 0.0 / 0.0 | 2 | 252 |
| synthetic-17gb | 4 | 2 | loadcap-default | 65.5 | 6 | 0 | 0 | 0 | 65.5 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 108 | 0.0 / 0.0 | 2 | 248 |
| synthetic-24gb | 1 | 1 | solo | 22.4 | 1 | 0 | 0 | 0 | 22.4 | 0 | 5.4 | 0.00 | 0.0 / 0.0 | 150 | 0.0 / 0.0 | 1 | 45 |
| synthetic-24gb | 2 | 1 | solo | 22.7 | 1 | 0 | 0 | 0 | 22.7 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 84 | 0.0 / 0.0 | 1 | 44 |
| synthetic-24gb | 3 | 1 | solo | 22.2 | 1 | 0 | 0 | 0 | 22.2 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 129 | 0.0 / 0.0 | 1 | 45 |
| synthetic-24gb | 4 | 1 | solo | 22.8 | 1 | 0 | 0 | 0 | 22.8 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 77 | 0.0 / 0.0 | 1 | 44 |
| synthetic-24gb | 1 | 2 | at-once | 51.5 | 4 | 2 | 2 | 0 | 74.0 | 1 | 15.6 | 3.00 | 2.2 / 0.6 | 945398 | 18.2 / 11.8 | 6 | 177 |
| synthetic-24gb | 2 | 4 | at-once | 39.7 | 4 | 2 | 2 | 0 | 62.4 | 1 | 15.6 | 2.79 | 1.8 / 0.1 | 229471 | 12.6 / 12.1 | 6 | 127 |
| synthetic-24gb | 3 | 3 | at-once | 39.2 | 4 | 2 | 2 | 0 | 61.5 | 1 | 15.6 | 2.97 | 1.7 / 0.1 | 204383 | 12.9 / 12.5 | 6 | 131 |
| synthetic-24gb | 4 | 3 | at-once | 32.7 | 4 | 2 | 2 | 0 | 55.5 | 1 | 15.3 | 2.97 | 2.3 / 0.1 | 1440883 | 5.7 / 5.5 | 6 | 129 |
| synthetic-24gb | 1 | 3 | loadcap | 70.8 | 6 | 0 | 0 | 0 | 70.8 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 69 | 0.0 / 0.0 | 2 | 257 |
| synthetic-24gb | 2 | 3 | loadcap | 70.8 | 6 | 0 | 0 | 0 | 70.8 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 52 | 0.0 / 0.0 | 2 | 256 |
| synthetic-24gb | 3 | 2 | loadcap | 70.6 | 6 | 0 | 0 | 0 | 70.6 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 107 | 0.0 / 0.0 | 2 | 254 |
| synthetic-24gb | 4 | 4 | loadcap | 71.0 | 6 | 0 | 0 | 0 | 71.0 | 0 | 9.3 | 0.00 | 0.0 / 0.0 | 173 | 0.0 / 0.0 | 2 | 257 |
| synthetic-24gb | 1 | 4 | loadcap-default | 70.7 | 6 | 0 | 0 | 0 | 70.7 | 0 | 9.3 | 0.00 | 0.0 / 0.0 | 131 | 0.0 / 0.0 | 2 | 256 |
| synthetic-24gb | 2 | 2 | loadcap-default | 70.9 | 6 | 0 | 0 | 0 | 70.9 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 101 | 0.0 / 0.0 | 2 | 256 |
| synthetic-24gb | 3 | 4 | loadcap-default | 70.4 | 6 | 0 | 0 | 0 | 70.4 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 254 | 0.0 / 0.0 | 2 | 254 |
| synthetic-24gb | 4 | 2 | loadcap-default | 71.0 | 6 | 0 | 0 | 0 | 71.0 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 497 | 0.0 / 0.0 | 2 | 257 |

### On a Mac

"Swap before" is what an earlier run had left. Tiny command: before the jobs started, then median, slowest 5 % and worst
while they ran.

| Workload | Rep. | Place | Mode | Batch (s) | OK | Failed | Given up | Failed by themselves or killed | All succeeded (s) | Restarts | At once | Free before (GB) | Swap before / peak (GB) | Swapped out / in (GB) | Decompressed (GB) | Pressure warn / critical (s) | Tiny command idle / median / p95 / worst (ms) | Over 1 s | CPU (core-s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| excalidraw | 1 | 1 | solo | 53.0 | 1 | 0 | 0 | 0 | 53.0 | 0 | 1 | 4.5 | 0.00 / 0.00 | 0.0 / 0.0 | 0.1 | 0 / 0 | 29 / 46 / 130 / 144 | 0 of 51 | 144 |
| excalidraw | 2 | 1 | solo | 29.5 | 1 | 0 | 0 | 0 | 29.5 | 0 | 1 | 4.7 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 18 / 34 / 98 / 105 | 0 of 29 | 79 |
| excalidraw | 3 | 1 | solo | 34.4 | 1 | 0 | 0 | 0 | 34.4 | 0 | 1 | 4.6 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 22 / 34 / 50 / 52 | 0 of 34 | 91 |
| excalidraw | 4 | 1 | solo | 34.3 | 1 | 0 | 0 | 0 | 34.3 | 0 | 1 | 4.5 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 21 / 34 / 99 / 105 | 0 of 34 | 91 |
| excalidraw | 1 | 2 | at-once | 302.5 | 0 | 4 | 4 | 0 | no | 1 | 4 | 4.6 | 0.00 / 0.62 | 0.9 / 0.4 | 35.9 | 215 / 0 | 34 / 68 / 751 / 1590 | 8 of 277 | 894 |
| excalidraw | 2 | 4 | at-once | 301.6 | 0 | 4 | 4 | 0 | no | 1 | 4 | 4.8 | 0.00 / 0.36 | 0.4 / 0.1 | 56.9 | 171 / 0 | 18 / 59 / 408 / 836 | 0 of 275 | 888 |
| excalidraw | 3 | 3 | at-once | 301.5 | 0 | 4 | 4 | 0 | no | 1 | 4 | 4.8 | 0.00 / 0.40 | 0.5 / 0.2 | 58.8 | 184 / 0 | 42 / 61 / 530 / 1012 | 1 of 272 | 890 |
| excalidraw | 4 | 3 | at-once | 301.8 | 0 | 4 | 4 | 0 | no | 1 | 4 | 4.8 | 0.00 / 0.58 | 0.7 / 0.2 | 59.4 | 199 / 0 | 20 / 61 / 505 / 1088 | 1 of 274 | 894 |
| excalidraw | 1 | 3 | loadcap | 190.9 | 4 | 0 | 0 | 0 | 190.9 | 0 | 1 | 5.2 | 0.25 / 0.25 | 0.0 / 0.1 | 0.6 | 0 / 0 | 34 / 40 / 87 / 243 | 0 of 175 | 534 |
| excalidraw | 2 | 3 | loadcap | 155.0 | 4 | 0 | 0 | 0 | 155.0 | 0 | 1 | 4.8 | 0.00 / 0.00 | 0.0 / 0.0 | 0.1 | 0 / 0 | 25 / 38 / 92 / 133 | 0 of 142 | 436 |
| excalidraw | 3 | 2 | loadcap | 143.6 | 4 | 0 | 0 | 0 | 143.6 | 0 | 1 | 4.5 | 0.00 / 0.00 | 0.0 / 0.0 | 0.2 | 0 / 0 | 31 / 32 / 78 / 129 | 0 of 134 | 382 |
| excalidraw | 4 | 4 | loadcap | 170.3 | 4 | 0 | 0 | 0 | 170.3 | 0 | 1 | 5.2 | 0.28 / 0.27 | 0.0 / 0.1 | 0.8 | 0 / 0 | 30 / 42 / 95 / 216 | 0 of 157 | 489 |
| excalidraw | 1 | 4 | loadcap-default | 171.4 | 4 | 0 | 0 | 0 | 171.4 | 0 | 1 | 5.1 | 0.20 / 0.20 | 0.0 / 0.0 | 0.4 | 0 / 0 | 23 / 39 / 94 / 154 | 0 of 158 | 489 |
| excalidraw | 2 | 2 | loadcap-default | 166.5 | 4 | 0 | 0 | 0 | 166.5 | 0 | 1 | 4.7 | 0.00 / 0.00 | 0.0 / 0.0 | 0.3 | 0 / 0 | 30 / 38 / 97 / 375 | 0 of 153 | 458 |
| excalidraw | 3 | 4 | loadcap-default | 141.4 | 4 | 0 | 0 | 0 | 141.4 | 0 | 1 | 5.3 | 0.28 / 0.28 | 0.0 / 0.1 | 0.5 | 0 / 0 | 29 / 32 / 79 / 115 | 0 of 131 | 402 |
| excalidraw | 4 | 2 | loadcap-default | 154.6 | 4 | 0 | 0 | 0 | 154.6 | 0 | 1 | 4.6 | 0.00 / 0.00 | 0.0 / 0.0 | 0.1 | 0 / 0 | 15 / 37 / 96 / 130 | 0 of 143 | 424 |
| synthetic | 1 | 1 | solo | 21.4 | 1 | 0 | 0 | 0 | 21.4 | 0 | 1 | 5.0 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 26 / 34 / 48 / 52 | 0 of 21 | 52 |
| synthetic | 2 | 1 | solo | 20.8 | 1 | 0 | 0 | 0 | 20.8 | 0 | 1 | 5.0 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 28 / 30 / 52 / 58 | 0 of 20 | 49 |
| synthetic | 3 | 1 | solo | 19.3 | 1 | 0 | 0 | 0 | 19.3 | 0 | 1 | 5.1 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 28 / 25 / 36 / 36 | 0 of 19 | 43 |
| synthetic | 4 | 1 | solo | 23.0 | 1 | 0 | 0 | 0 | 23.0 | 0 | 1 | 4.6 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 30 / 32 / 67 / 87 | 0 of 23 | 54 |
| synthetic | 1 | 2 | at-once | 300.6 | 0 | 5 | 5 | 0 | no | 1 | 5 | 4.8 | 0.00 / 0.64 | 1.9 / 1.3 | 161.0 | 274 / 3 | 23 / 239 / 474 / 1270 | 1 of 280 | 822 |
| synthetic | 2 | 4 | at-once | 298.6 | 5 | 0 | 0 | 0 | 298.6 | 0 | 5 | 5.3 | 0.00 / 0.65 | 2.4 / 1.9 | 173.9 | 267 / 3 | 28 / 234 / 677 / 1079 | 3 of 271 | 847 |
| synthetic | 3 | 3 | at-once | 228.2 | 5 | 0 | 0 | 0 | 228.2 | 0 | 5 | 5.0 | 0.00 / 0.66 | 2.3 / 1.6 | 174.4 | 202 / 4 | 16 / 209 / 470 / 1148 | 2 of 212 | 628 |
| synthetic | 4 | 3 | at-once | 301.2 | 0 | 5 | 5 | 0 | no | 1 | 5 | 4.6 | 0.00 / 0.76 | 2.6 / 1.9 | 96.9 | 263 / 6 | 42 / 200 / 747 / 1980 | 8 of 274 | 873 |
| synthetic | 1 | 3 | loadcap | 50.4 | 5 | 0 | 0 | 0 | 50.4 | 0 | 3 | 5.5 | 0.45 / 0.44 | 0.0 / 0.0 | 0.2 | 0 / 0 | 34 / 39 / 105 / 108 | 0 of 47 | 148 |
| synthetic | 2 | 3 | loadcap | 74.3 | 5 | 0 | 0 | 0 | 74.3 | 0 | 2 | 4.7 | 0.00 / 0.00 | 0.0 / 0.0 | 0.3 | 0 / 0 | 14 / 39 / 114 / 301 | 0 of 72 | 201 |
| synthetic | 3 | 2 | loadcap | 80.0 | 5 | 0 | 0 | 0 | 80.0 | 0 | 3 | 4.8 | 0.00 / 0.00 | 0.0 / 0.0 | 5.5 | 0 / 0 | 15 / 53 / 153 / 290 | 0 of 77 | 227 |
| synthetic | 4 | 4 | loadcap | 104.2 | 5 | 0 | 0 | 0 | 104.2 | 0 | 3 | 5.5 | 0.43 / 0.43 | 0.0 / 0.1 | 0.3 | 0 / 0 | 55 / 68 / 129 / 145 | 0 of 97 | 311 |
| synthetic | 1 | 4 | loadcap-default | 104.2 | 5 | 0 | 0 | 0 | 104.2 | 0 | 1 | 5.4 | 0.39 / 0.39 | 0.0 / 0.1 | 0.4 | 0 / 0 | 19 / 26 / 62 / 279 | 0 of 96 | 234 |
| synthetic | 2 | 2 | loadcap-default | 101.8 | 5 | 0 | 0 | 0 | 101.8 | 0 | 1 | 4.8 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 16 / 23 / 68 / 88 | 0 of 99 | 245 |
| synthetic | 3 | 4 | loadcap-default | 99.8 | 5 | 0 | 0 | 0 | 99.8 | 0 | 1 | 5.3 | 0.51 / 0.51 | 0.0 / 0.2 | 0.7 | 0 / 0 | 23 / 23 / 43 / 86 | 0 of 92 | 289 |
| synthetic | 4 | 2 | loadcap-default | 164.9 | 5 | 0 | 0 | 0 | 164.9 | 0 | 1 | 4.6 | 0.00 / 0.00 | 0.0 / 0.0 | 0.0 | 0 / 0 | 21 / 44 / 71 / 238 | 0 of 158 | 429 |

### Before the fix

| Workload | Rep. | Place | Mode | Batch (s) | OK | Failed | OOM kills | Timed out | All succeeded (s) | Restarts | Peak RAM (GB) | Peak swap (GB) | Swapped out / in (GB) | Major faults | PSI some / full (s) | At once | CPU (core-s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| grafana | 1 | 1 | solo | 42.2 | 1 | 0 | 0 | 0 | 42.2 | 0 | 5.2 | 0.00 | 0.0 / 0.0 | 2878 | 0.0 / 0.0 | 1 | 124 |
| grafana | 2 | 1 | solo | 27.7 | 1 | 0 | 0 | 0 | 27.7 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 2884 | 0.0 / 0.0 | 1 | 82 |
| grafana | 3 | 1 | solo | 39.3 | 1 | 0 | 0 | 0 | 39.3 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 2867 | 0.0 / 0.0 | 1 | 118 |
| grafana | 4 | 1 | solo | 60.2 | 1 | 0 | 0 | 0 | 60.2 | 0 | 5.0 | 0.00 | 0.0 / 0.0 | 2838 | 0.0 / 0.0 | 1 | 102 |
| grafana | 1 | 2 | at-once | 226.7 | 5 | 1 | 1 | 0 | 264.4 | 1 | 15.4 | 3.00 | 4.1 / 0.5 | 94157 | 5.3 / 4.2 | 6 | 893 |
| grafana | 2 | 4 | at-once | 125.3 | 4 | 2 | 2 | 0 | 172.7 | 1 | 15.2 | 0.00 | 0.0 / 0.0 | 43001 | 3.2 / 2.6 | 6 | 495 |
| grafana | 3 | 3 | at-once | 195.3 | 5 | 1 | 1 | 0 | 232.5 | 1 | 15.5 | 3.00 | 3.2 / 0.3 | 78610 | 6.0 / 4.4 | 6 | 768 |
| grafana | 4 | 3 | at-once | 181.2 | 5 | 1 | 1 | 0 | 223.2 | 1 | 15.5 | 3.00 | 3.0 / 0.4 | 80112 | 15.3 / 6.3 | 6 | 676 |
| grafana | 1 | 3 | loadcap | 230.2 | 6 | 0 | 0 | 0 | 230.2 | 0 | 4.7 | 0.00 | 0.0 / 0.0 | 3708 | 0.0 / 0.0 | 1 | 678 |
| grafana | 2 | 3 | loadcap | 168.0 | 6 | 0 | 0 | 0 | 168.0 | 0 | 4.9 | 0.00 | 0.0 / 0.0 | 3621 | 0.0 / 0.0 | 1 | 483 |
| grafana | 3 | 2 | loadcap | 233.8 | 6 | 0 | 0 | 0 | 233.8 | 0 | 5.4 | 0.00 | 0.0 / 0.0 | 3148 | 0.0 / 0.0 | 1 | 686 |
| grafana | 4 | 4 | loadcap | 214.9 | 6 | 0 | 0 | 0 | 214.9 | 0 | 4.8 | 0.00 | 0.0 / 0.0 | 3658 | 0.0 / 0.0 | 1 | 556 |
| grafana | 1 | 4 | loadcap-default | 199.2 | 6 | 0 | 0 | 0 | 199.2 | 0 | 8.2 | 0.00 | 0.0 / 0.0 | 4046 | 0.0 / 0.0 | 2 | 734 |
| grafana | 2 | 2 | loadcap-default | 139.2 | 6 | 0 | 0 | 0 | 139.2 | 0 | 8.7 | 0.00 | 0.0 / 0.0 | 3300 | 0.0 / 0.0 | 2 | 507 |
| grafana | 3 | 4 | loadcap-default | 195.5 | 6 | 0 | 0 | 0 | 195.5 | 0 | 8.3 | 0.00 | 0.0 / 0.0 | 4138 | 0.0 / 0.0 | 2 | 716 |
| grafana | 4 | 2 | loadcap-default | 194.5 | 6 | 0 | 0 | 0 | 194.5 | 0 | 8.2 | 0.00 | 0.0 / 0.0 | 3614 | 0.0 / 0.0 | 2 | 641 |
| vscode | 1 | 1 | solo | 29.1 | 1 | 0 | 0 | 0 | 29.1 | 0 | 8.8 | 0.00 | 0.0 / 0.0 | 1255 | 0.0 / 0.0 | 1 | 102 |
| vscode | 2 | 1 | solo | 22.8 | 1 | 0 | 0 | 0 | 22.8 | 0 | 8.8 | 0.00 | 0.0 / 0.0 | 1338 | 0.0 / 0.0 | 1 | 81 |
| vscode | 3 | 1 | solo | 23.4 | 1 | 0 | 0 | 0 | 23.4 | 0 | 8.9 | 0.00 | 0.0 / 0.0 | 1249 | 0.0 / 0.0 | 1 | 80 |
| vscode | 4 | 1 | solo | 39.9 | 1 | 0 | 0 | 0 | 39.9 | 0 | 8.9 | 0.00 | 0.0 / 0.0 | 1344 | 0.0 / 0.0 | 1 | 139 |
| vscode | 1 | 2 | at-once | 151.2 | 2 | 2 | 2 | 0 | 208.4 | 1 | 15.6 | 3.00 | 7.3 / 5.1 | 866384 | 14.3 / 11.9 | 4 | 408 |
| vscode | 2 | 4 | at-once | 60.4 | 1 | 3 | 3 | 0 | 184.9 | 3 | 15.3 | 0.00 | 0.0 / 0.0 | 53639 | 2.5 / 2.0 | 4 | 223 |
| vscode | 3 | 3 | at-once | 141.4 | 2 | 2 | 2 | 0 | 188.4 | 1 | 15.6 | 3.00 | 8.3 / 6.1 | 1144704 | 21.6 / 16.7 | 4 | 381 |
| vscode | 4 | 3 | at-once | 180.7 | 2 | 2 | 2 | 0 | 261.7 | 1 | 15.6 | 3.00 | 7.5 / 6.2 | 920585 | 17.2 / 12.5 | 4 | 647 |
| vscode | 1 | 3 | loadcap | 115.5 | 4 | 0 | 0 | 0 | 115.5 | 0 | 8.5 | 0.00 | 0.0 / 0.0 | 1431 | 0.0 / 0.0 | 1 | 371 |
| vscode | 2 | 3 | loadcap | 94.6 | 4 | 0 | 0 | 0 | 94.6 | 0 | 8.4 | 0.00 | 0.0 / 0.0 | 1671 | 0.0 / 0.0 | 1 | 320 |
| vscode | 3 | 2 | loadcap | 91.3 | 4 | 0 | 0 | 0 | 91.3 | 0 | 8.9 | 0.00 | 0.0 / 0.0 | 1449 | 0.0 / 0.0 | 1 | 300 |
| vscode | 4 | 4 | loadcap | 166.8 | 4 | 0 | 0 | 0 | 166.8 | 0 | 8.6 | 0.00 | 0.0 / 0.0 | 1557 | 0.0 / 0.0 | 1 | 576 |
| vscode | 1 | 4 | loadcap-default | 122.3 | 4 | 0 | 0 | 0 | 122.3 | 0 | 15.3 | 0.00 | 0.0 / 0.0 | 1876 | 0.2 / 0.2 | 2 | 445 |
| vscode | 2 | 2 | loadcap-default | 101.1 | 2 | 2 | 2 | 0 | 177.1 | 2 | 15.3 | 0.00 | 0.0 / 0.0 | 80121 | 3.0 / 2.8 | 2 | 352 |
| vscode | 3 | 4 | loadcap-default | 360.1 | 2 | 2 | 0 | 2 | never | 1 | 15.3 | 0.12 | 0.1 / 0.0 | 4766 | 0.2 / 0.2 | 2 | 182 |
| vscode | 4 | 2 | loadcap-default | 172.3 | 4 | 0 | 0 | 0 | 172.3 | 0 | 15.4 | 1.40 | 1.6 / 0.7 | 134442 | 1.7 / 1.6 | 2 | 641 |
| synthetic-17gb | 1 | 1 | solo | 22.2 | 1 | 0 | 0 | 0 | 22.2 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 78 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 2 | 1 | solo | 21.3 | 1 | 0 | 0 | 0 | 21.3 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 128 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 3 | 1 | solo | 21.3 | 1 | 0 | 0 | 0 | 21.3 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 77 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 4 | 1 | solo | 21.7 | 1 | 0 | 0 | 0 | 21.7 | 0 | 4.1 | 0.00 | 0.0 / 0.0 | 131 | 0.0 / 0.0 | 1 | 43 |
| synthetic-17gb | 1 | 2 | at-once | 52.1 | 6 | 0 | 0 | 0 | 52.1 | 0 | 15.6 | 2.33 | 1.8 / 0.1 | 460905 | 19.1 / 15.4 | 6 | 171 |
| synthetic-17gb | 2 | 4 | at-once | 41.0 | 6 | 0 | 0 | 0 | 41.0 | 0 | 15.6 | 2.28 | 2.2 / 0.0 | 345397 | 10.6 / 7.6 | 6 | 154 |
| synthetic-17gb | 3 | 3 | at-once | 44.6 | 6 | 0 | 0 | 0 | 44.6 | 0 | 15.6 | 2.28 | 2.0 / 0.1 | 389385 | 13.8 / 7.0 | 6 | 174 |
| synthetic-17gb | 4 | 3 | at-once | 63.8 | 6 | 0 | 0 | 0 | 63.8 | 0 | 15.6 | 3.00 | 1.4 / 1.4 | 1008351 | 25.8 / 20.7 | 6 | 191 |
| synthetic-17gb | 1 | 3 | loadcap | 65.6 | 6 | 0 | 0 | 0 | 65.6 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 152 | 0.0 / 0.0 | 2 | 249 |
| synthetic-17gb | 2 | 3 | loadcap | 65.5 | 6 | 0 | 0 | 0 | 65.5 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 103 | 0.0 / 0.0 | 2 | 248 |
| synthetic-17gb | 3 | 2 | loadcap | 65.5 | 6 | 0 | 0 | 0 | 65.5 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 103 | 0.0 / 0.0 | 2 | 248 |
| synthetic-17gb | 4 | 4 | loadcap | 66.1 | 6 | 0 | 0 | 0 | 66.1 | 0 | 6.8 | 0.00 | 0.0 / 0.0 | 276 | 0.0 / 0.0 | 2 | 251 |
| synthetic-17gb | 1 | 4 | loadcap-default | 65.6 | 6 | 0 | 0 | 0 | 65.6 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 122 | 0.0 / 0.0 | 2 | 249 |
| synthetic-17gb | 2 | 2 | loadcap-default | 65.5 | 6 | 0 | 0 | 0 | 65.5 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 103 | 0.0 / 0.0 | 2 | 248 |
| synthetic-17gb | 3 | 4 | loadcap-default | 65.5 | 6 | 0 | 0 | 0 | 65.5 | 0 | 6.8 | 0.00 | 0.0 / 0.0 | 453 | 0.0 / 0.0 | 2 | 248 |
| synthetic-17gb | 4 | 2 | loadcap-default | 66.1 | 6 | 0 | 0 | 0 | 66.1 | 0 | 6.9 | 0.00 | 0.0 / 0.0 | 103 | 0.0 / 0.0 | 2 | 253 |
| synthetic-24gb | 1 | 1 | solo | 22.4 | 1 | 0 | 0 | 0 | 22.4 | 0 | 5.4 | 0.00 | 0.0 / 0.0 | 174 | 0.0 / 0.0 | 1 | 46 |
| synthetic-24gb | 2 | 1 | solo | 22.0 | 1 | 0 | 0 | 0 | 22.0 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 79 | 0.0 / 0.0 | 1 | 44 |
| synthetic-24gb | 3 | 1 | solo | 23.1 | 1 | 0 | 0 | 0 | 23.1 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 94 | 0.0 / 0.0 | 1 | 45 |
| synthetic-24gb | 4 | 1 | solo | 22.1 | 1 | 0 | 0 | 0 | 22.1 | 0 | 5.3 | 0.00 | 0.0 / 0.0 | 152 | 0.0 / 0.0 | 1 | 44 |
| synthetic-24gb | 1 | 2 | at-once | 77.6 | 4 | 2 | 2 | 0 | 100.2 | 1 | 15.6 | 3.00 | 2.5 / 1.1 | 1848743 | 44.0 / 42.4 | 6 | 184 |
| synthetic-24gb | 2 | 4 | at-once | 39.3 | 4 | 2 | 2 | 0 | 61.4 | 1 | 15.6 | 3.00 | 1.7 / 0.0 | 204044 | 13.6 / 13.1 | 6 | 125 |
| synthetic-24gb | 3 | 3 | at-once | 25.0 | 3 | 3 | 3 | 0 | 48.6 | 1 | 15.3 | 0.00 | 0.0 / 0.0 | 1786 | 0.1 / 0.1 | 6 | 99 |
| synthetic-24gb | 4 | 3 | at-once | 38.9 | 4 | 2 | 2 | 0 | 60.9 | 1 | 15.6 | 2.86 | 1.9 / 0.0 | 193555 | 12.9 / 12.4 | 6 | 124 |
| synthetic-24gb | 1 | 3 | loadcap | 70.8 | 6 | 0 | 0 | 0 | 70.8 | 0 | 9.3 | 0.00 | 0.0 / 0.0 | 139 | 0.0 / 0.0 | 2 | 258 |
| synthetic-24gb | 2 | 3 | loadcap | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 185 | 0.0 / 0.0 | 2 | 252 |
| synthetic-24gb | 3 | 2 | loadcap | 71.2 | 6 | 0 | 0 | 0 | 71.2 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 108 | 0.0 / 0.0 | 2 | 258 |
| synthetic-24gb | 4 | 4 | loadcap | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 274 | 0.0 / 0.0 | 2 | 252 |
| synthetic-24gb | 1 | 4 | loadcap-default | 71.4 | 6 | 0 | 0 | 0 | 71.4 | 0 | 9.3 | 0.00 | 0.0 / 0.0 | 245 | 0.0 / 0.0 | 3 | 260 |
| synthetic-24gb | 2 | 2 | loadcap-default | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 99 | 0.0 / 0.0 | 2 | 252 |
| synthetic-24gb | 3 | 4 | loadcap-default | 71.2 | 6 | 0 | 0 | 0 | 71.2 | 0 | 9.3 | 0.00 | 0.0 / 0.0 | 183 | 0.0 / 0.0 | 2 | 258 |
| synthetic-24gb | 4 | 2 | loadcap-default | 66.2 | 6 | 0 | 0 | 0 | 66.2 | 0 | 9.4 | 0.00 | 0.0 / 0.0 | 108 | 0.0 / 0.0 | 2 | 252 |

## Reproduce it

**Do not run this on a machine you are using.** It makes the machine run out of memory on purpose.

On GitHub: fork the repository and start "Benchmark (oversubscribed)" from the Actions tab
([workflow](../.github/workflows/bench-oversubscribed.yml)). Choose the machine, `linux` (about 15 minutes) or `macos` (about 75, two at a time). Each job uploads its result file. On
macOS the script refuses to overload anything but a GitHub runner.

On a throwaway Linux machine with passwordless `sudo`:

```bash
pip install .
python bench/oversubscribed.py --scenario synthetic-24gb --order solo,at-once,loadcap,loadcap-default \
  --work /tmp/bench-work --yes-overload-this-machine
```

`grafana` and `vscode` need one installed checkout per job in the `--work` folder (`job0`, `job1`, ...); the workflow
shows how. The tables and the chart are made from the result files:

```bash
python bench/oversubscribed_report.py bench/results/oversubscribed-20261226 --svg docs/assets/benchmark-oversubscribed.svg
```
