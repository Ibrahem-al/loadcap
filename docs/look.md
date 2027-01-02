# See what goes on

| To see | Type |
|---|---|
| the jobs, their ids and what they wait for | [`loadcap status`](#the-queue-now-loadcap-status) |
| the same live, with keys to pause and stop them | [`loadcap top`](#watch-the-queue-loadcap-top) |
| the last days: did the queue help, long waits, wrong sizes, bad endings | [`loadcap report`](#look-back-loadcap-report) |
| whether your agents' builds ran at the same time, before you use loadcap | [`loadcap overlaps`](#before-you-use-it-loadcap-overlaps) |
| the limits in force | [`loadcap limits`](#what-limits-the-jobs-loadcap-limits) |
| what takes the disk space | [`loadcap disk`](#what-takes-the-space-loadcap-disk) |
| who holds a slot, such as a simulator | [`loadcap slots`](run.md#things-only-one-job-may-use---slot) |
| the queue beside the chat in Claude Code | [`/loadcap-queue`](#beside-the-chat-in-claude-code-loadcap-queue) |
| what agents left running | [`loadcap leftovers`](#what-agents-left-running-loadcap-leftovers) |
| one line for a prompt or status bar | [`loadcap status --line`](#one-line-for-a-status-bar-or-prompt-loadcap-status---line) |
| the queue as JSON | [`loadcap status --json`](#the-queue-for-other-tools-loadcap-status---json) |

The queue has only jobs started through loadcap, not your editor or the agents themselves. The examples below are shortened.

## The queue now: `loadcap status`

```console
$ loadcap status
Machine: CPU 27.8% (18 cores) | RAM 39.72/64.0 GB free | Swap 198.9 MB | Fans: n/a | Free for jobs: 2 cores, 11.5 GB
Active jobs (3):
  j_27bff4edf59e  running         pid=60452   ui tests [asked for 6 cores and 8 GB, uses 1 core and 1.21 GB, holds the slot simulator]
  j_1c15fe7220c2  running         pid=60442   next build [asked for 10 cores and 16 GB, uses 1 core and 2.61 GB]
  j_9364e09a759b  queued          pid=-       cargo build [number 1 in the queue, waiting for CPU cores (16 of 18 asked for), needs 8 cores and 12 GB]
Jobs: 2 running, 1 waiting
Last 7 days: 6 jobs, none waited 3 s or more except the 1 still waiting
```

- **The id** in front is what `loadcap pause`, `resume`, `stop` and `cancel` need: one, or several at once.
- **Jobs with the same name** in several folders, such as builds in Git worktrees, have the folder behind it: `go build in fix-login`.
- **The order:** what runs, then the queue as it will be served.
- **Jobs wait for what others asked for**, not for what those use. Here 16 of 18 cores are taken, and `cargo build` wants 8.
- **Free for jobs** is what a new job could get now.
- **Last 7 days** adds up the waits of all jobs. A wait under 3 seconds counts as none.

## Watch the queue: `loadcap top`

The same queue, live, in a terminal, over SSH or in tmux. `loadcap top --once` prints it once, with the ids:

```console
$ loadcap top --once
Running, paused or stopped
  ID             AGENT    FOLDER                   ASKED     USED       TIME   JOB
  j_27bff4edf59e claude   app                      6c 8G     1.0c 1.2G  33s    ui tests
      holds simulator
  j_1c15fe7220c2 claude   shop                     10c 16G   1.0c 2.6G  34s    next build

In the queue
  ID             NO AGENT    FOLDER                   ASKED     PRIO WAITED JOB
  j_9364e09a759b 1  claude   app                      8c 12G    2    32s    cargo build
      waiting for CPU cores (16 of 18 asked for), held by 'next build' and 1 more
```

`c` is cores, `G` is GB, `-` means not known (yet). AGENT is the coding agent that started the command. A column LIMIT appears when a job
has one of its own (`--max-cpu`, `--max-ram`).

| Key | |
|---|---|
| Up, down | choose a job |
| Home or `g` | choose the first job |
| End or `G` | choose the last job |
| Page Up, Page Down | move up or down ten jobs, stopping at the first or last job |
| `p` | pause or resume. A waiting job keeps its place and doesn't start until you resume it |
| `s` | end it, after a question. A [training](training-client.md) stays in the list and can go on later from its last save |
| `c` | end it for good, after a question |
| `+`, `-` | raise or lower its priority (1 first, 3 background). Jobs started with the same `--session` go with it. From a script: `loadcap priority ID 1` |
| `q` | quit |

On Windows, and where the output isn't a terminal, there is only the single look. In an agent's sandbox that blocks 127.0.0.1, use `loadcap status`.

## Beside the chat in Claude Code: `/loadcap-queue`

With [loadcap's plugin](agent-integration.md#install-it) and Claude Code 2.1.287 or newer, on macOS and Linux. It works while Claude is busy, and on a narrow
terminal the pane sits above the prompt. This is Claude Code 2.1.358 on a small Linux computer, with made-up jobs; the chat is shortened:

```
❯ Build it.                                       │r: look again  q: close  04:41:28
                                                  │Runs (1)
● Building · 13s                                  │cargo build
  ⎿  $ npm run build (14s · 2 lines)              │  3 cores, 1 GB · ~/w/shop
     (ctrl+b to run in background)                │Waits (1)
                                                  │1. npm run build
· Razzmatazzing… (14s · ↓ 5 tokens)               │  waiting for CPU cores (3 of 4 asked for)
                                                  │  ~/w/app
                                                  │Maybe left running (1)
                                                  │dev server · port 5173 · 1 min · 45 MB · claude
                                                  │  node node_modules/vite/bin/vite.js
                                                  │  3343-c1fc · ~/w/app
❯                                                 │Look first, then end one: loadcap leftovers --stop ID
```

Close it with a click, or press ctrl+x and Tab, then `q` (`r` looks again).

- **It only shows.** It runs `loadcap status --json` and `loadcap leftovers --json`, and nothing once it is closed. No model is asked, and Claude doesn't see the pane.
- **Older Claude Code** doesn't know the command. The plugin's hook works there as before.
- **Set up by `loadcap init`, without the plugin?** Then there is no `/loadcap-queue`. To change over: `loadcap agents uninstall --claude --hooks`, then install the plugin.
  With both, each build is still queued once and you are asked once, but what the hook says can appear twice.
- **Why not `/loadcap`?** That is the name of the skill that explains loadcap to Claude.

## Look back: `loadcap report`

The last 7 days, or `--days 30` (at most 60). `--json` is for scripts. The numbers in this example are made up.

```console
$ loadcap report
2026-12-22 09:54 to 2026-12-29 09:54 (7 days): 13 jobs asked for through loadcap, 13 started

Did the queue help?
  1 of 13 jobs waited, 37s altogether, the longest 37s:
  - 1 (37s): without the wait, the jobs would have wanted more at once than this computer has: up to 24.3 cores of 18
  Nobody measured whether the queue made anything faster.

Longest waits:
  37s     cargo build (asked 2026-12-29 09:52, waited for CPU cores)

Ended badly:
  2026-12-29 09:53  npm test: ended at its memory limit of 0.3 GB (--max-ram)
  2026-12-29 09:53  cargo test: exit code 101

Commands that used far more or less than they asked for:
- `python build.py` asks for 8 GB and never used more than 0.4 GB in its last 3 runs: leave out `--ram` or write `--ram 2`
```

Below that come the sums, and a table of what each command asked for and used.

- **Did the queue help?** It compares what the commands used in earlier measured runs with what the computer has.
  A wait was needed if, at some moment of it, the jobs would have wanted more cores or memory at once than there are.
  It was for nothing if all of them would have fitted: then look at the sizes further down. If a command was never measured,
  its folder is gone, or the wait was for free memory, which other programs may have held, the report says that it doesn't know. It counts what commands used through loadcap, where a
  [worker limit](run.md#workers-inside-a-command) may have held them back.
  If nothing waited 3 seconds or more, it says that the queue made no difference. It never claims saved time.
- **Longest waits:** from the request to the start, also while the computer slept. The reason is what the job waited for most of the time.
- **Ended badly:** the newest ten, first what loadcap ended or never started, then the commands that failed by themselves. A command that
  ended the same way several times has one line, with the last time.
- Both lists name the folder where jobs with the same name ran in several: `npm test in shop-fix-login`. If two folders have the same name,
  those above that tell them apart are there too: `npm test in 1a2b/shop`.
- **Used far more or less:** only for a size that you or your agent gave, and only after 3 measured runs. These
  [measurements](run.md#sizes-learned-from-earlier-runs) can miss a memory peak of a few seconds. Runs under 10 seconds, or in an agent's
  sandbox, aren't measured.

**To show others**, in a team chat for example, `loadcap report --share` prints only these sums, without names, commands,
folders and dates. For a made-up week:

```console
$ loadcap report --share
loadcap, a queue for builds and tests: the last 7 days on a computer with 10 cores and 32 GB, 60 jobs
  26 of 60 jobs waited, 1h33m altogether, the longest 7m26s:
  - 25 (1h30m): without the wait, the jobs would have wanted more at once than this computer has: up to 22.1 cores of 10
  - 1 (2m58s): not known if that was needed: too little was measured, it was near the limits, or other programs may have held the memory
  Nobody measured whether the queue made anything faster.
```

After some days of use, the report ends once with a link to [tell us what you run through loadcap](https://github.com/Ibrahem-al/loadcap/discussions/103).
It is only a line of text at a terminal: nothing is sent, and agents, pipes and `--json` don't get it.

## Before you use it: `loadcap overlaps`

Do your agents get in each other's way at all? Claude Code and Codex keep logs of their sessions. This reads those of the last 7 days
(`--days 30`: at most 60, as far as the agent has kept them) and needs neither a running loadcap nor any setup. An example with made-up logs, for a computer with 8 cores and 6 GB:

```console
$ loadcap overlaps
Read on this computer: 1 log of Claude Code and 1 log of Codex, written in the last 7 days. Nothing was changed or sent.

In short: 4 heavy commands wanted more at the same time than this computer has free, for 1m05s. Not all calls could be judged.

5 calls of 10 s or more ran heavy commands (builds, tests and the like), 3m41s in all.
4 of them ran while another one did, for 1m05s in all; at most 2 at once.

The fullest moment, Wed 30 Dec, 14:36:
  npm run build in shop (Claude Code)
  npm run build in shop-login (Codex)
  Usual for these: 8 cores and 8 GB together. This computer has 8 cores and 6 GB,
  of which loadcap keeps 1.5 GB free.

For 1m05s, 4 calls together wanted more than that leaves, by these sizes. Whether anything was slowed or
killed is not in the logs, and the sizes are only the usual ones.
loadcap's hook would have queued 4 of them and left 1 alone, so without a wait: it doesn't change lines
with a heredoc, a loop, a script or a time limit, for example, and it keeps to your permission rules.
Of those in the queue alone, some wanted too much together for 28s. There loadcap lets some wait for their turn.

1 call of 10 s or more can't be judged. A build or test may have run there, but perhaps a command before it failed,
or a program that loadcap doesn't know stood in front of it, or its folder is gone. Not in these numbers.
1 more call ran a script, such as `bash ci.sh`. The log doesn't say what that started, and loadcap's hook doesn't look into
scripts either.
```

If nothing ran at the same time, or all of it had room, it says that loadcap would have changed little or nothing. If it could not judge some of the calls, it says
how many, and doesn't call that a no.

- **What it reads:** `~/.claude/projects` and `~/.codex/sessions` (or below `CLAUDE_CONFIG_DIR` and `CODEX_HOME`), with your prompts in them. It takes only
  the shell commands and their times, and prints kinds of commands and folder names, never a command line. For each heavy command it also looks at the project's files, such as
  `package.json`, and at your agents' permission rules, as the hook does. It writes nothing and uses no network.
- **What it counts:** the commands that [the hook calls heavy](agent-integration.md#what-counts-as-heavy), from 10 seconds on, one for each call. Also those in lines with a
  heredoc, a loop, a function or `bash -c`, and those of subagents and in the background. The time is that of the whole call.
- **What it doesn't count, and tells you:** a build that may not have run (`[ -d dist ] || npm run build`, or `npm ci && npm run build` when the call failed), one behind a program that loadcap
  doesn't know, one whose end isn't in the log (`npm run build &`), and calls of scripts such as `./ci.sh`. A program that isn't on the hook's list isn't noticed at all.
- **What loadcap would have done with them:** the hook changes only [lines that it can read with certainty](agent-integration.md#what-it-leaves-alone). This command reads more, as it changes
  nothing. So it says how many the hook would have queued, with your permission rules of today. The others would not have waited, unless `loadcap run --` stands in front of them.
- **What it can't know:** how much they really used, whether anything got slow, and what other agents and programs did.
- **Older logs of Claude Code** (2.1.325, for example), and those of its subagents (2.1.358 too), don't say when a command began. If you were asked for permission first, that time counts too, and it says for how many.
- **If loadcap queues your agents' commands already**, a wait looks like a running command here. [`loadcap report`](#look-back-loadcap-report) knows better.
- Tried with Claude Code 2.1.358 and 2.1.325 and Codex 0.180.0, on macOS. On Windows, commands in PowerShell are missing.

## What limits the jobs: `loadcap limits`

After `loadcap limits 50%`, with one job running and one waiting:

```console
$ loadcap limits
What limits loadcap's jobs now (this machine: 18 CPU cores, 64 GB of memory)

                            ASKED  USED  LIMIT     WHERE THE LIMIT COMES FROM
Queue totals
  CPU cores                 8      -     9         set by you
  Memory                    12 GB  0 GB  32 GB     set by you
  Jobs at once              1      -     no limit  not set
Live CPU target, jobs only  -      0%    50%       set by you
```

New jobs wait when ASKED would go over LIMIT. A live CPU target slows the jobs that run. `loadcap limits --all` also lists what isn't set, `--json` is for
scripts. [Change a limit](control.md)

## What takes the space: `loadcap disk`

**It deletes nothing**, and shows how you can. It looks at projects where jobs ran in the last 30 days: all their Git worktrees, copies in temporary
folders, and build folders. On a Mac also at Xcode's `DerivedData`, where Xcode puts what it builds for all your projects.
`loadcap disk --json` prints the same findings as one JSON object (`schema`, `complete`, `folders` with exact byte counts, and `notes`) for scripts.

```console
$ loadcap disk
Disk: 214 GB free of 926.1 GB on /

Worktrees and temporary copies of the projects where loadcap jobs ran in the last 30 days (with their build folders):
    350 MB  ~/work/app-fix-login
            last written 12 s ago, last job here 12 s ago, 350 MB of it in target
  `git worktree remove` deletes ignored files such as .env without asking.

Other build folders where loadcap jobs ran in the last 30 days:
    250 MB  ~/work/app/target
            last written 13 s ago, last job here 0 s ago
            cargo clean

Nothing was deleted.
```

It looks for at most 20 seconds (`--seconds 120` for longer); `>` before a size means "at least".
Less may come free than it says where copies share their data (APFS, btrfs).

**What you delete yourself, loadcap can't bring back:**

- **A build folder** is made again by the next build or install. Run the command shown, such as `cargo clean`, in the folder that has the build folder in it.
  In a `.venv`, packages that you installed by hand and wrote down nowhere are lost.
- **A worktree** may be the only place where some work is. Look first, with ignored files such as `.env`:
  `git -C ~/work/app-fix-login status --short --ignored`. Then, in the project: `git worktree remove ../app-fix-login`.
  Git refuses if there are changed or new files, but not because of ignored ones. The branch and its commits stay. If the worktree is on no branch, give its
  commits one first: `git -C ~/work/app-fix-login branch rescue`.
- **A copy in a temporary folder** that is a clone of its own takes its commits with it. Push those you need first.
- **"a loadcap job is running in this project":** leave it until the job has ended.

## What agents left running: `loadcap leftovers`

Dev servers, headless browsers, test runs, MCP servers and the like whose parent has ended.

```console
$ loadcap leftovers
Maybe left over: look first, then end one with loadcap leftovers --stop ID
  54181-9f35   dev server        up 25 min  CPU 0%  15 MB  port 5173
      node node_modules/.bin/vite --port 5173
      in ~/work/app
      its parent has ended (now under launchd); started by Claude Code (process 4711), which has ended
      only maybe: an agent is open in the same folder
```

| Type | What it ends |
|---|---|
| `loadcap leftovers` | nothing, it only lists |
| `loadcap leftovers --stop 54181-9f35` | this one, with what it has started, also if it is a "maybe" |
| `loadcap leftovers --stop` | all that are certain, never a "maybe" |

`--stop` shows them and asks first; with `--yes` it doesn't ask. loadcap deletes no files, but what a program hadn't saved is lost.
**To undo it**, start the command again in its folder: both are printed when it ends (passwords and keys in it are hidden).
There a long command is cut; `loadcap leftovers --json` shows all of it, but only before you end it.
[How it decides, and where it can be wrong](architecture.md#leftovers)

<a id="when-they-stay"></a>**When they stay.** Tried on 31 December 2026 on a Mac: each agent started dev servers, a Vitest watcher and a headless browser, then it was ended.

| Agent | Left after `/exit` or Ctrl+C | Left after its terminal was closed | Left after `kill -9` |
|---|---|---|---|
| Claude Code 2.1.358 | what it had started with `&`, after "Exit and stop tasks" | the same | everything |
| Codex CLI 0.180.0 (with `--no-daemon`) | nothing | what ran in its background terminals | the same |
| OpenCode 1.19.6 and 2.7.0 | everything, it was all started with `&` | the same | the same |

A stand-in for the model chose the commands, so this says what can stay, not how often. `leftovers` listed every server, watcher and browser of these with the right agent, mostly as "maybe":
a server whose output goes to a file may be meant to stay. The two MCP servers of each agent ended with it, except with OpenCode 2.7.0: its background service
runs on after its window has closed, and they with it. `leftovers` doesn't list MCP servers that an agent or such a service still holds.
Not tried: Ctrl+C with OpenCode 2.7.0.

## One line for a status bar or prompt: `loadcap status --line`

```console
$ loadcap status --line
loadcap 2 running, 1 waiting (this project: 1st) · 16/18 cores · 24/56 GB
```

The cores and GB are what the running jobs asked for, of what all jobs together may have. `this project` is there when a job from the
repository you are in waits, whichever agent or worktree it belongs to.

It never starts loadcap, waits at most half a second and always exits with 0. Without jobs it says `loadcap idle`, otherwise `loadcap off`,
`loadcap doesn't answer` (also in a sandbox that blocks 127.0.0.1) or `loadcap needs a restart`.

<a id="claude-code"></a>**Claude Code** (tried with 2.1.358) shows a command that waits like one that is slow: what `loadcap run` prints is
folded away, and what [the hook says](agent-integration.md#what-a-command-waits-for) comes when the command has ended. The status line shows the queue
while it waits, and `loadcap idle` otherwise. On macOS and Linux a yes in `loadcap init` adds it, if you have no status line yet; so does this, at any time (after a change of the installer, `loadcap init` corrects the path in it):

```bash
loadcap agents install --claude --status-line
```

`loadcap agents uninstall --claude --status-line` removes only that. By hand, in `~/.claude/settings.json`, with the path that `command -v loadcap` prints:

```json
"statusLine": {"type": "command", "command": "/full/path/to/loadcap status --line", "refreshInterval": 5}
```

If you already have a status line, put `; echo; /full/path/to/loadcap status --line` behind its command: loadcap gets a row of its own. On Windows, write
the path with `/` instead of `\`. loadcap never changes a status line of your own.

<a id="codex-cli"></a>**Codex CLI** (tried with 0.180.0) takes its footer from an MCP server, not from a command. Add [loadcap's](agent-integration.md#mcp-server):

```bash
codex mcp add loadcap -- "$(command -v loadcap)" mcp
```

Start a new session, type `/statusline`, choose **Choose a status line provider** and then `loadcap / status`:

```
GPT-6 Sol  ~/shop  loadcap 1 running, 2 waiting (this project: 2nd) · 16/18 cores · 24/56 GB
```

It takes the place of Codex's own footer, so other items you chose there, such as the context used, are no longer shown. **Default status line** in the same menu brings them back.
Codex asks once a second. If its model needs none of loadcap's other tools, put `enabled_tools = ["status"]` under `[mcp_servers.loadcap]` in `config.toml`.

In a **shell prompt** the line is from the moment the prompt was drawn; press Enter for a new one. The lines for starship,
Bash, Powerlevel10k and fish leave it out when loadcap is idle or off. Those for the right side (zsh, Powerlevel10k, fish) show only the
jobs, without cores and GB: a right side that doesn't fit isn't shown at all, and the whole line is too long for 80 columns.

**zsh** (tried with 5.9), in `~/.zshrc`, at the right of the prompt:

```zsh
autoload -Uz add-zsh-hook
loadcap_prompt() { RPROMPT="${$(loadcap status --line)%% · *}" }
add-zsh-hook precmd loadcap_prompt
```

**Bash** (tried with 5.2.21 on Ubuntu, 3.2.57 on macOS and Git Bash 5.2.37 on Windows), in `~/.bashrc` after you set `PS1`:

```bash
loadcap_prompt() {
  local previous=$? line
  if line=$(loadcap status --line); then
    case $line in
      ''|'loadcap idle'|'loadcap off') ;;
      *) printf '%s | ' "${line%% · *}" ;;
    esac
  fi
  return "$previous"
}
PS1='$(loadcap_prompt)'"$PS1"
```

The single quotes make Bash ask again at each prompt. The job counts appear before your usual prompt, and `$?` still
gives the exit status of your last command.

**Powerlevel10k** (tried with its version of 9 December 2026) sets the right side itself, so use this instead, at the end of
`~/.p10k.zsh`:

```zsh
function prompt_loadcap() {
  local line="$(loadcap status --line)"
  [[ $line == *' '(idle|off) ]] || p10k segment -f yellow -t "${line%% · *}"
}
typeset -g POWERLEVEL9K_RIGHT_PROMPT_ELEMENTS=(loadcap $POWERLEVEL9K_RIGHT_PROMPT_ELEMENTS)
```

**starship** (tried with 1.28.1), in `~/.config/starship.toml`. On Windows, where there is no `grep`, leave out the part from `|` on (not tried there):

```toml
[custom.loadcap]
command = "loadcap status --line | grep -vE ' (idle|off)$'"
when = true
ignore_timeout = true
format = "([$output]($style) )"
style = "yellow"
```

**fish** (tried with 4.10.0), in `~/.config/fish/config.fish`, at the right of the prompt. If you have a `fish_right_prompt` already, put
the middle line into it:

```fish
function fish_right_prompt
    loadcap status --line | string replace -r ' · .*' '' | string match -rv ' (idle|off)$'
end
```

**tmux** (tried with 3.8), in `~/.tmux.conf`. It replaces what is at the right now; Ctrl-B, then `Q` opens `loadcap top` over your windows:

```
set -g status-interval 5
set -g status-right-length 90
set -g status-right "#(cd #{q:pane_current_path}; loadcap status --line)"
bind-key Q display-popup -E -w 90% -h 80% "loadcap top"
```

- `this project` is the one of the pane you are in. Keep the `q:`: without it tmux would run commands hidden in a folder's name.
- With 50 instead of 90 the cores and GB are cut off, and a narrow window keeps room for its tabs.
- If nothing appears, write the full path that `command -v loadcap` prints: tmux keeps the `PATH` it was started with.

This one follows its documentation, but has **not been tried** in the program itself.

**SwiftBar**: run this in its plugin folder. It makes a plugin that looks every 5 seconds. For a menu with the jobs, Pause and
limits, in SwiftBar or xbar, take [this plugin](../packaging/integrations/menubar/README.md) instead.

```bash
printf '#!/bin/sh\nexec "%s" status --line\n' "$(command -v loadcap)" > loadcap.5s.sh && chmod +x loadcap.5s.sh
```

If you set `LOADCAP_PORT` or `LOADCAP_URL` in your shell, put it in front of the command for SwiftBar, which doesn't see it.
tmux sees the value from when its server started.

For these there are files to copy or install, each with its own page that says what has been tried:

- **VS Code**: [an extension](../packaging/integrations/vscode/README.md) with the queue in the status bar, and pause and resume.
- **Neovim**: [a small Lua file](../packaging/integrations/zed-nvim/README.md) for the status line, with recipes for tasks in Neovim and Zed.
- **IntelliJ IDEA, Android Studio, VS Code and Cursor**: [your own builds in the same queue](../packaging/integrations/ide/README.md), with one file for Gradle.
- **Orca** (a panel at the side), **Paseo** (an icon and a panel) and **Herdr** (a popup): [loadcap-panel](https://github.com/Ibrahem-al/loadcap-panel), from their own plugin lists.
- **Agent of Empires** and **Kandev**: a plugin each, [aoe-plugin-loadcap](https://github.com/Ibrahem-al/aoe-plugin-loadcap) and [kandev-plugin-loadcap](https://github.com/Ibrahem-al/kandev-plugin-loadcap).
- **Waybar, Polybar and GNOME's top bar** (Executor, Argos): [what to put where](../packaging/integrations/linux-bars/README.md).

## The queue for other tools: `loadcap status --json`

One JSON object, here with one of its three jobs and the last one that ended. You make a tool that starts builds or agents?
[How to offer loadcap in it](for-tool-makers.md), with code to copy.

```json
{
  "schema": 1,
  "snapshot_status": "fresh",
  "observed_at": "2026-12-29T14:53:20Z",
  "age_seconds": 0,
  "counts": {"running": 2, "queued": 1},
  "jobs": [
    {"id": "j_27bff4edf59e", "label": "ui tests", "state": "running", "position": null, "reason": null, "cwd": "/w/app",
     "asked": {"cpu_cores": 6.0, "ram_gb": 8.0}, "used": {"cpu_cores": 1.0, "ram_gb": 1.21},
     "max_cpu": null, "max_ram": null, "unwaited": null, "since": "2026-12-29T14:51:05Z"}
  ],
  "ended": [
    {"id": "j_1c15fe7220c2", "label": "next build", "cwd": "/w/shop", "result": "failed", "started": true, "reason": "exit code 1",
     "ended_at": "2026-12-29T14:52:41Z"}
  ]
}
```

**When `snapshot_status` isn't `"fresh"`, there are no `counts`, `jobs` and `ended`, and the exit code is 1.** Don't show that as an empty queue.
`"unavailable"`: no answer, `error` says why. `"stale"`: see the sandbox below.

| Field | Meaning |
|---|---|
| `counts` | jobs per state. `running` and `queued` are always there, others such as `paused` when a job has them |
| `position`, `reason` | the place in the queue and, when known, why the job waits. A job can have a position and a `null` reason. For a running job, `reason` says when its limit can't be held |
| `since` | when a `running` job started (or went on after a pause), or when a `queued` job got in line, in UTC. `null` for other states or when not known |
| `cwd` | the folder where it was started, with links resolved |
| `asked`, `used` | for running jobs. `used` is now, its cores an average over 30 seconds; `null`: not measured (yet) |
| `max_cpu`, `max_ram` | the limits of this one job, in cores and GB |
| `unwaited` | `"run_gone"` or `"agent_gone"` when [nobody waits for the job any more](architecture.md#jobs-that-nobody-waits-for) |
| `paused` | only for a job paused after its start: since when, by whom, what it keeps, how many wait for it ([fields](API.md#state-shape)) |
| `ended` | the 20 newest that ended. `started`: did the command run at all? `null`: not known. [`result`](for-tool-makers.md#did-it-fail-or-did-it-never-start) |

- A stopped job that can go on later, such as a training, is `paused` here and `stopped` in the text.
- **In an agent's sandbox** that blocks 127.0.0.1 the answer comes from a [small file](agent-integration.md#codex-and-its-sandbox).
  `id` is `null` there, `cwd`, `asked`, `used`, the limits and `ended` are missing, and `not_shown` counts jobs, such as private ones,
  that are left out of `jobs` and `counts`. After a minute without news the answer is `"stale"`.
- `cwd` and `ended` are there since loadcap 0.8.0. New fields can come. `schema` changes only when an old field changes its meaning.
- **A label can contain part of a command.** Think about that before you send it to another machine.

For the whole state there is [`GET /state`](API.md).
