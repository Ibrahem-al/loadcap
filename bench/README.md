# Benchmark

`bench.py` runs N synthetic jobs (`workload.py`: hold some RAM, keep some cores busy for a while) twice:
all started at once, then started through `loadcap run` against its own isolated coordinator (temp home,
port 7880 by default; never 7777). It records wall time, the most jobs running at once, peak RAM growth,
peak and mean system CPU, the highest 1-minute load average and peak swap growth, and writes a JSON file
with the machine's specs to `results/`.

```bash
python bench/bench.py --jobs 6 --ram-gb 1.5 --cpus 2 --seconds 20 --cap-cores 6
```

It refuses to start when the jobs would need more than half of the RAM that is free at that moment
(`--max-share` changes that, at your own risk: the "all at once" run can then push the machine into swap).
Only results that were actually measured are committed; each file says when and on what machine.

## What it costs, and what taking turns changes

`everyday.py` measures the time that `loadcap run` adds to a command, what an idle coordinator uses, and how long a short test waits
behind another agent's builds. At most four cores are busy. [Results](../docs/benchmark.md#what-it-costs-and-what-taking-turns-changes).

## A long history and a long queue

`scale.py` measures how long each command, the agents' hook and the coordinator's answers take with 50,000 finished jobs and 200 waiting ones:

```bash
python bench/scale.py --jobs 50000 --days 10 --waiting 200
```

It starts a coordinator of its own in a temporary folder. The history consists of copies of one real job, and one process plays the waiting ones, so it needs about 0.5 GB and one core.
In a real history the commands vary more, so `loadcap report` can take longer than here.

## More jobs than the memory can hold

`oversubscribed.py` measures the case loadcap is made for, on a throwaway Linux machine or a GitHub macOS runner only: it
runs the machine out of memory on purpose. `machine_macos.py` is what it reads on macOS. `oversubscribed_report.py` turns its result files into the tables and the chart. Results, method
and limits: [docs/benchmark.md](../docs/benchmark.md).

## A short test behind three builds

`short_test.py` measures how long a 2-second command waits when it arrives behind three 10-second ones and one may run at a time:
all at once, behind a lock file, through loadcap, and through loadcap with `--priority 1`. The jobs only sleep.

In [the result of 29 December 2026](results/short-test-20261229-214520.json) the Mac was overloaded by other work (load average 42 to 160).
Round 3 of `loadcap-priority` did not queue: `loadcap run` printed "coordinator unavailable [...] running the command directly" for all four
commands. It is kept in the file; without it the median for the test is 13.4 s instead of 12.5 s.

## What 150 projects tell coding agents

`agent_files.py` prints how many of 150 popular repositories mention single tests, full runs, workers, time limits and so on in `AGENTS.md`
or `CLAUDE.md`: [What 150 projects tell coding agents about tests](https://ibrahem-al.github.io/loadcap/what-150-projects-tell-coding-agents/). `--check` fetches the files again and compares every quote.
The sorting was done by one reader, an AI model; method and gaps are on the page and in [the data](results/agent-files-20261230.json).

## How much memory a coding agent takes

`agent_memory.py` gives eight coding agents the same 300 commands, with a script in place of the model, and notes their memory on the way:
[How much memory does a coding agent take?](https://ibrahem-al.github.io/loadcap/memory-of-coding-agents/). [Results](results/agent-memory-20270101.json).
The [earlier trials](results/agent-memory-20270101-trials.json) ran on 4 GB, with a model that answered at once, without the highest moments, and now and then the machine ran out of memory.
In the results, a peak can appear a second time in the step after it; the script no longer does that. [Qwen Code with other versions of Node](results/qwen-node-20270101.json) is the same
script with another `node` in `/opt/agents/qwen/bin`; `parser_alone` is the peak of a process that only lets Qwen Code's shell parser read `ls -la /tmp` 100 times.
`codex_daemon.sh` shows what Codex leaves in memory when it is closed ([output](results/codex-daemon-20270101.txt)). Both make and delete users, so they belong on a
throwaway Linux machine.

## Ten wrong results to try yourself

`silent_ten.py` runs the ten examples of [We ran 657 pairs of dev commands at once](https://ibrahem-al.github.io/loadcap/657-pairs-of-commands-at-once/)
exactly as they stand on the page, in bash and zsh. With `--control` it leaves the second command out, and nothing may go wrong.
The measurements behind the page are in [`together/`](together/). [Output of 31 December 2026](results/silent-ten-20261231.txt).

## Six messages of busy computers

`messages/` holds the trials behind six pages of the website. They don't test loadcap. Read the first lines of each before you start it: three of them
use up something of the whole computer, and those belong on a throwaway machine such as a GitHub runner. [Their output of 31 December 2026](results/messages-20261231).

| Program | Page |
|---|---|
| `docker-networks.sh` | [All predefined address pools have been fully subnetted](https://ibrahem-al.github.io/loadcap/docker-address-pools-fully-subnetted/) |
| `pg-clients.mjs` | [Sorry, too many clients already](https://ibrahem-al.github.io/loadcap/too-many-clients-already-parallel-tests/) |
| `browser-profile.mjs` | [Browser is already in use](https://ibrahem-al.github.io/loadcap/browser-already-in-use-mcp/) |
| `busy-binary.py` with `.rs` and `.go` | [Text file busy](https://ibrahem-al.github.io/loadcap/text-file-busy-tests/) |
| `local-ports.mjs` | [EADDRNOTAVAIL](https://ibrahem-al.github.io/loadcap/eaddrnotavail-tests-mac/) |
| `page-commands.sh` | five of the pages: runs commands as they stand there |
| `vitest-start.py` | [Failed to start forks worker](https://ibrahem-al.github.io/loadcap/vitest-failed-to-start-forks-worker/) |

## Several accounts on one server

`shared-server/trial.sh` is behind [Several people's coding agents and builds on one Linux server](https://ibrahem-al.github.io/loadcap/shared-build-server-coding-agents/):
who is killed when the memory runs out, limits for each account, `earlyoom`, `systemd-oomd`, `flock`, Slurm, and loadcap 0.7.1. It changes the whole
machine, so it belongs on a throwaway one. [Its output of 31 December 2026](results/shared-server-20261231/trial.txt). After it, on the same machine,
`shared-server/limits.sh`: a limit set while a build runs, `tmux` when a worker is killed, and what holds a lock ([output](results/shared-server-20261231/limits.txt)).

## Exit codes, lost signals, lost job slots

Three small programs that have nothing to do with loadcap's own speed. They belong to two pages of the website.

- `exit_codes.py` asks each test runner and build tool on the `PATH` for a test that doesn't exist, kills its worker, stops it, and notes the
  exit code: [“All tests pass”, and no test ran](https://ibrahem-al.github.io/loadcap/tests-pass-but-none-ran/).
  [Results](results/exit-codes-20261230.json).
- `lost_signals.c` counts how often one signal to a process group misses a member, and how often a SIGSTOP is lost during `exec`:
  [You stop a build, and one process runs on](https://ibrahem-al.github.io/loadcap/stop-a-build-lost-signals-macos/).
  [Results](results/lost-signals-20261230.txt). It signals only what it has started.
- `lost_tokens.py` counts the jobserver tokens that make, Cargo and Ninja give back when they are stopped.
  [Results](results/lost-tokens-20261230.json).

All three only sleep, need little memory and run on macOS and Linux. On Linux we have not run them yet.

## The same tool twice at once

[`together/`](together/README.md) holds the measurements and scripts behind [Can I run two of these at the same time?](https://ibrahem-al.github.io/loadcap/run-two-at-once/),
and says how to correct or add a tool.

## Tools in worktrees, and the memory of type checks

For two more pages of the website, again not about loadcap's own speed:

- `nested_worktrees.py` counts which JavaScript tools also check the git worktrees inside a repository:
  [ESLint, Jest and Vitest also check your agents' worktrees](https://ibrahem-al.github.io/loadcap/eslint-jest-git-worktrees/).
  [Results](results/nested-worktrees-20261230.txt). It needs npm and the network, and deletes its folder at the end.
- [Memory of `tsc` and ESLint](results/typescript-memory-20261230.txt) on two open-source projects, one line for each run under `/usr/bin/time -l`:
  [How much memory tsc and ESLint need in several worktrees](https://ibrahem-al.github.io/loadcap/typescript-eslint-memory-worktrees/).

## Agents beside each other: watchers, repeated tests, /tmp

Three more pages of the website, measured on one Mac:

- `fsmonitor_daemons.py` counts the processes that `core.fsmonitor` starts and how their memory grows:
  [Dozens of `git fsmonitor--daemon` processes](https://ibrahem-al.github.io/loadcap/git-fsmonitor-daemon-many-processes/).
  [Results](results/fsmonitor-daemons-20261231.json). macOS only.
- `same_files.py` checks `unless-passed.sh`, a script that skips a command if these files have already passed:
  [Must the agent run the tests again?](https://ibrahem-al.github.io/loadcap/skip-tests-that-already-passed/). [Results](results/same-files-20261231.json).
- `shared_tmp.py` lets two shells use one log file, and asks which programs follow `TMPDIR`:
  [Two agents write to the same file in `/tmp`](https://ibrahem-al.github.io/loadcap/agents-overwrite-files-in-tmp/). [Results](results/shared-tmp-20261231.json).

## Queues for training runs

[`gpu-queues/`](gpu-queues/) gives a stand-in training to Task Spooler, Pueue, GPU Task Spooler, simple_gpu_scheduler, Slurm and loadcap, with two stand-in cards:
[Queue training runs on one or two GPUs](https://ibrahem-al.github.io/loadcap/queue-training-runs-gpu/). [Results](results/gpu-queues-20261231.txt).
`run.sh` adds users and installs packages, so only run it on a computer that you throw away afterwards. Nothing here was tried with a real card: if you have one,
[tell us what differs](https://github.com/Ibrahem-al/loadcap/issues/new/choose).
