# Using loadcap with Codex CLI

Two Codex sessions build in separate worktrees while a subagent starts a test suite. Each job fits on its own.
Together they can use up the machine's memory. Put the heavy commands through `loadcap run` and they share one
local queue. Jobs that fit together run together. The others wait for cores or RAM.

The queue doesn't reduce the Codex app's own memory use, manage MCP servers or make a single oversized build fit.
For that last case, [use fewer workers](agent-integration.md#workers-inside-a-command).

## Try it without changing Codex settings

After [installing loadcap](../README.md#install), run this in a regular terminal on macOS or Linux.
It starts a coordinator without installing a login service or editing agent files.

```bash
loadcap start
loadcap doctor
```

With an idle queue, the first test job reserves every core and sleeps for two seconds. Look for
`the second job runs` and an `ok` line for the queue. Now ask Codex to run this once, with no changes to its instructions:

```bash
loadcap run --cpu 1 --ram 0.1 --label "Codex trial" -- sleep 5
```

Run `loadcap status` in your terminal during those five seconds. Look for `Codex trial`.
To end the trial, run `loadcap shutdown`.

**To keep it, run `loadcap init` once.** It starts loadcap at every login. Codex's sandbox and the hook can't start it, so without this
your builds stop queueing after the next restart, and nothing in Codex tells you.

## Choose how Codex uses the queue

**Rules and hook** are a good starting point. The rules ask Codex to wrap heavy commands and pass the
instructions to subagents. The hook catches [common builds and tests](agent-integration.md#what-counts-as-heavy)
when Codex forgets. Run this in your terminal:

```bash
loadcap agents install --codex --hooks
```

This updates `AGENTS.md` and `hooks.json` under `~/.codex` (or `CODEX_HOME`).
[Existing files are backed up](agent-integration.md#what-loadcap-agents-changes).

**Rules only** suit you if you want Codex to decide what to queue. It can miss commands.
This is also the option on [Windows](faq.md#does-it-run-on-windows), where the hook and sandbox queue are unavailable.

```bash
loadcap agents install --codex
```

**Plugin** is an alternative if you manage tools through [Codex plugins](https://learn.chatgpt.com/docs/plugins).
It provides the hook and a skill without adding global instructions. Keep loadcap installed separately.
Use only one copy of the hook.

```bash
codex plugin marketplace add Ibrahem-al/loadcap
codex plugin add loadcap@loadcap
```

## What works in the default sandbox?

Codex's [default workspace-write sandbox](https://learn.chatgpt.com/docs/agent-approvals-security) blocks network
access, including localhost. Leave it that way. On macOS and Linux, `loadcap run` uses file locks to queue
with an **already running** coordinator. `loadcap status` shows a short snapshot.

Start the coordinator and control jobs from a regular terminal. Sandboxed runs can use sizes learned outside
the sandbox but don't teach loadcap new ones. [Sandbox details](agent-integration.md#codex-and-its-sandbox)

## Trust the hook

Open a new Codex session after setup. If you chose a hook, review its command under **Hooks need review**
or open `/hooks`. Trust it if you recognize it. Codex skips untrusted hooks and can ask again after updates.
[OpenAI's hook guide](https://learn.chatgpt.com/docs/hooks) explains the review.

## While a command waits

A line like this means the command hasn't started. It updates about every 30 seconds or when the wait changes.

```text
loadcap run: queued, number 1 in the queue (waiting for CPU cores (18 of 18 in use))...
```

By default loadcap keeps waiting. To let Codex work on something else after 90 seconds, ask it to use
`--max-wait` before the separator. For example, in a project with a Makefile and a test target:

```bash
loadcap run --max-wait 90 -- make -j4 test
```

If loadcap gives up, it reports exit **75**. The test target never started. If it kept the place, retry the same
command from the same folder in the same session within ten minutes.
[Timeouts and retries](agent-integration.md#giving-up-after-a-while---max-wait)

## Why did a command skip the queue?

**You chose “always allow”.** If a [Codex permission rule](https://learn.chatgpt.com/docs/agent-configuration/rules)
names a command prefix such as `make -j4 test`, the hook leaves matching commands alone. Adding a prefix would
change which permission rules apply. Ask Codex to use the wrapped command above and review any new prompt.

**Codex ignored the instructions.** A nonempty `AGENTS.override.md` in your Codex home takes precedence over
`AGENTS.md` there. Copy the [rules block](agent-integration.md#the-rules-block) from `loadcap agents show` into the active file by hand.
[OpenAI's instruction order](https://learn.chatgpt.com/docs/agent-configuration/agents-md) applies separately in each directory.

## Check the setup

```bash
loadcap doctor
loadcap status
```

Run both in a regular terminal. Follow any `TO DO` for Codex. [Doctor](agent-integration.md#check-that-it-works)
tests a directly installed hook. It can't test the plugin hook or see what an open session loaded.
Check `status` during a build.

- **Coordinator unavailable?** Run `loadcap start` outside Codex, and `loadcap init` to have it start at every login.
  Without the coordinator, commands normally run directly.
- **Still missing a build?** Start a fresh session. Check [what the hook skips](agent-integration.md#what-it-leaves-alone)
  and ask Codex to wrap that command explicitly.

## Remove it

For either direct installation, remove the rules and hook together:

```bash
loadcap agents uninstall --codex
```

For the plugin instead:

```bash
codex plugin remove loadcap@loadcap
codex plugin marketplace remove loadcap
```

Remove any block you copied by hand and start a new session. [Uninstall loadcap itself](../README.md#uninstall)
if you no longer need it.
