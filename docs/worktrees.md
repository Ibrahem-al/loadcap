# Build in three Git worktrees

Git gives you separate copies of the source. The builds still share the computer's cores and memory.

## In your own worktrees

Use the same queue in all terminals. For a Python app with `src/__main__.py`, run this in each worktree's top folder.
It uses the folder name as the label and writes a separate archive in each copy.

```bash
loadcap run --strict --label "${PWD##*/}" -- python3 -m zipapp src -o case.pyz
```

Watch with [`loadcap status`](look.md#the-queue-now-loadcap-status) in another terminal. All builds can start together if they fit.
[`--cpu` and `--ram`](run.md#sizes) reserve room in the queue.

### Two test suites share one database

Run the database tests in each terminal with the same slot name.

```bash
loadcap run --strict --slot test-db --label "${PWD##*/}" -- npm test
```

`loadcap slots` shows who has it. A build that needs no database can still run beside them. Put fixture setup and cleanup into the test command: the next suite
sees any data the first one committed. Use the same slot for migrations and resets too:
a command started without it doesn't wait. [More about slots](run.md#things-only-one-job-may-use---slot)

### Rust worktrees that share one target folder

Better give each worktree a `target` folder of its own, Cargo's default. With one `CARGO_TARGET_DIR` for all, **tests can pass on the code of
another worktree**: when your change is older than the last build there, Cargo may run the test program it already has. No queue prevents that.

If you share the folder all the same, Cargo compiles for one worktree at a time, and the other prints
`Blocking waiting for file lock on build directory`. For loadcap that job is running: it holds its cores while it does nothing, and other jobs may wait for them.
With a slot it waits in the queue instead. Put this [`.loadcap.json`](run.md#the-project-file-loadcapjson) into the repository:

```json
{
  "commands": {
    "cargo build": {"slot": "cargo-target"},
    "cargo check": {"slot": "cargo-target"},
    "cargo clippy": {"slot": "cargo-target"},
    "cargo test": {"slot": "cargo-target"},
    "cargo nextest run": {"slot": "cargo-target"}
  }
}
```

A test run then keeps the slot until its tests have ended, although Cargo needs the folder only to compile.
Other spellings, such as `cargo t` or `cargo +nightly test`, need entries of their own.

## Try it without a project

Build three versions of a program that changes the case of a line of text. Two can build at once. Watch the third wait for half a core.

On macOS or Linux, you need [loadcap](../README.md#install), Git, Bash and Python 3.9 or newer. Paste the whole block into
a Bash or zsh terminal. It starts a separate queue on port 53726 and removes the temporary repository and queue when it finishes.
The Git name and email apply to one local commit.

```bash
bash -eu <<'BASH'
unset LOADCAP_DB LOADCAP_JOB_ID LOADCAP_SESSION_ID LOADCAP_RUN
unset CDPATH GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
tmp=$(mktemp -d "${TMPDIR:-/tmp}/loadcap.XXXXXXXX")
cd "$tmp"
tmp=$PWD
export LOADCAP_HOME="$PWD/state" LOADCAP_PORT=53726 LOADCAP_ISOLATED=1 LOADCAP_NO_START=1
[ -n "$LOADCAP_PORT" ] && [ "$LOADCAP_PORT" != 7777 ] || exit 1
export LOADCAP_URL="http://127.0.0.1:$LOADCAP_PORT"
cleanup() {
  touch go
  wait
  if [ -s "$LOADCAP_HOME/run/coordinator.pid" ]; then loadcap shutdown || return 1; fi
  cd /
  rm -rf "$tmp"
}
trap cleanup EXIT

git init -q upper
mkdir upper/src
printf 'import sys\nprint(sys.argv[1].upper())\n' > upper/src/__main__.py
git -C upper add src
git -C upper -c user.name=Example -c user.email=example@example.org commit -qm 'Convert text'
for tree in lower title; do
  git -C upper worktree add -q --detach "../$tree" HEAD
  sed "s/upper()/$tree()/" upper/src/__main__.py > "$tree/src/__main__.py"
done
git -C upper worktree list

loadcap start
[ -s "$LOADCAP_HOME/run/coordinator.pid" ] || { echo 'Port already in use'; exit 1; }
loadcap limits --cpu 1

build() (
  cd "$1"
  loadcap run --strict --max-wait 30 --cpu 0.5 --ram 0.1 --label "$1" -- bash -ec '
    for n in {1..20}; do [ -e ../go ] && break; sleep 1; done
    python3 -m zipapp src -o case.pyz
  '
)
build upper & a=$!
build lower & b=$!
build title & c=$!
for n in {1..10}; do
  snapshot=$(loadcap status)
  [[ "$snapshot" == *"2 running, 1 waiting"* ]] && break
  sleep 1
done
printf '%s\n' "$snapshot"
touch go
wait "$a"
wait "$b"
wait "$c"
for tree in upper lower title; do
  printf '%s  ' "$tree"
  python3 "$tree/case.pyz" "oNe tWo"
done
loadcap status
BASH
```

Look for `Jobs: 2 running, 1 waiting`. The first two builds pause briefly so you can see the queue.
Each reserves half of the one core available. When either finishes, the job marked `queued` starts. Any of the three can be last.
The [seven-day summary](look.md#the-queue-now-loadcap-status) counts only waits of three seconds or more.

The script runs each worktree's `case.pyz` on `oNe tWo`. You should see all three results.

```text
upper  ONE TWO
lower  one two
title  One Two
```

`Active jobs: none` and `stopped loadcap` finish the run. The temporary limit goes away with the queue. Skip the printed `Undo` command.
If the port is busy, change `LOADCAP_PORT` in the block to a free port and try again. If the jobs wait for memory, try again when more is free.

## The short film

[MP4, light](../site/assets/clip-light.mp4) · [MP4, dark](../site/assets/clip-dark.mp4)

**What it shows, in words.** Two Codex and two Claude Code run on one Linux computer with 16 GB, each in its own checkout of VS Code. All four are asked
to check the types. *Without loadcap* all four checks run at once and the memory is full after about half a minute. The kernel kills one check after 57 s and
another after 137 s; the other two are done after 198 s. *With loadcap* they run one after another, never more than 8.9 GB are in use, and all four are done after 124 s.
The last picture has the numbers of all rounds.

**All rounds,** on GitHub's computers, 31 December 2026, loadcap 0.7.1 with its default settings. Four agents each time; a round is over when the last command that wasn't killed is done:

| | Rounds | Finished | The round took, median (fastest to slowest) |
|---|---|---|---|
| **Type-check of VS Code 1.151.1**, Linux, 4 cores, 16 GB, 3 GB of swap | | | |
| without loadcap | 9 | 18 of 36, the others were killed | 192 s (151 to 271) |
| with loadcap, first round | 9 | 36 of 36 | 158 s (111 to 185) |
| with loadcap, second round | 5 | 20 of 20 | 124 s (102 to 180) |
| **Production build of Excalidraw 0.18.1**, macOS, 3 cores, 7 GB | | | |
| without loadcap | 5 | 8 of 20, the others still ran after 10 minutes | 452 and 555 s in two rounds, over 600 s in three |
| with loadcap, first round | 5 | 20 of 20 | 178 s (153 to 276) |
| with loadcap, second round | 4 | 16 of 16 | 169 s (159 to 249) |
| **Production build of Grafana 13.4.1**, the same Linux | | | |
| without loadcap | 1 | 4 of 4 | 109 s |
| with loadcap, which [left this build alone](agent-integration.md#what-it-leaves-alone) | 1 | 4 of 4 | 103 s |
| with loadcap and a size in `.loadcap.json` | 1 | 4 of 4 | 103 s, the first after 27 s |

- **The film shows a second round.** In the first one loadcap doesn't know yet what a type-check of VS Code uses. It guesses 3 GB, and two run at once:
  all finished, but up to 15.4 GB were in use, and loadcap asked a job to pause each time. A longer job could have been stopped.
- **In one round** the two checks that survived without loadcap were done sooner (162 s) than all four with it (182 s, and 173 s in the second round).
- **Four builds of Grafana fitted,** so there was nothing to win.
- **Not in the table:** a first trial on the Mac in which only two of the four builds started, because of a mistake in its setup. Two at once took 131 s without loadcap and 117 s with it.

**What is real.** The agents (Codex 0.180.0, Claude Code 2.1.358), the commands, loadcap and its decisions, every time and number. It runs 25 times as fast as it was.

**What is not.** A script takes the model's place, whatever name the agents show. It asks for `pnpm run typecheck-client` in both halves, and loadcap's
[hook](agent-integration.md#what-the-hook-does) puts `loadcap run` in front. It starts nothing again that was killed, as a real model might. Only a part of each
terminal is seen, faint text is drawn stronger, and in the light version Codex's grey bar is lighter.

To make it again: [clip.yml](../.github/workflows/clip.yml) records on GitHub, then `scripts/clip.py film` and `scripts/clip.mjs`. The recording shown is
[clip.json](assets/clip.json), the [numbers of every round](../bench/results/agents-at-once-20261231.json) come from three runs
([1](https://github.com/Ibrahem-al/loadcap/actions/runs/53042871415), [2](https://github.com/Ibrahem-al/loadcap/actions/runs/53044973366), [3](https://github.com/Ibrahem-al/loadcap/actions/runs/53049270633)).

## The build in the demo

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../site/assets/readme-demo-dark.svg">
  <img src="../site/assets/readme-demo-light.svg" width="640" alt="Three agents on one computer with 18 cores. loadcap limits 50% gives the agents 9 of them. Two test runs hold 4 each, so the third agent’s build waits 4 seconds and starts as soon as the first tests finish. The other 9 cores are kept for you.">
</picture>
<br><sub>Real output in real time. A script types the commands on an 18-core Mac.</sub>

The recording uses three worktrees of loadcap itself and a [temporary queue](../CONTRIBUTING.md#try-the-cli-by-hand-optional).
On this 18-core Mac, `loadcap limits 50%` gives the queue 9 cores. The limit applies to every job in that queue.

Agents 1 and 2 run tests in the `tests/unit` folder of their worktrees, with the [development environment](../CONTRIBUTING.md#development-setup) active.

```bash
loadcap run -- pytest -q test_limits.py
```

```bash
loadcap run -- pytest -q test_cli.py test_order.py
```

A second later, agent 3 builds the dashboard in the third worktree’s `web` folder, after `npm ci`.

```bash
loadcap run -- npm run build
```

None of them says how much it needs, so loadcap sets aside [the usual size](run.md#sizes) for each: 4 cores and 4 GB. That is room in the
queue, not what the command really uses. Two jobs fit into 9 cores, and the third finds only 1 free. This is what agent 3 sees before the build
starts. The recording leaves out the middle of the long message. It was made with loadcap 0.8.0.

```text
loadcap run: asks the queue for 4 cores and 4 GB (usual for npm run build)
loadcap run: queued, number 1 in the queue (waiting for CPU cores (8 of your cap of 9 asked for));
needs 4 cores and 4 GB, free for jobs: 1 core and 24 GB;
held by 'pytest -q test_limits.py' (running 2 s) and 1 more
loadcap run: starting now, after 4 s in the queue
```

When agent 1’s tests finish, the build starts automatically. To see a wait without setting up loadcap’s source or changing your usual
limits, [try the three small builds above](#try-it-without-a-project).
