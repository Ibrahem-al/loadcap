# Using loadcap with Codex CLI

Two Codex sessions build in separate worktrees while a subagent starts a test suite. Each fits on its own, together they fill the memory. With loadcap they share one
queue: what fits runs side by side, the rest waits.

loadcap doesn't make the Codex app itself smaller ([what fills a Mac's memory with Codex subagents](https://ibrahem-al.github.io/loadcap/codex-subagents-memory-mac/)),
and one build that is too large stays too large. For that, [use fewer workers](https://ibrahem-al.github.io/loadcap/limit-test-and-build-workers/):
`loadcap run --cpu 4` [sets that for some tools](run.md#workers-inside-a-command).

## Try it without changing Codex settings

[Install loadcap](../README.md#install). Then, in a normal terminal:

```bash
loadcap start
loadcap doctor
```

`loadcap doctor` lets two tiny jobs wait for each other. Look for `ok     queue        works`. Now ask Codex to run this, and type `loadcap status` in your terminal meanwhile:

```bash
loadcap run --cpu 1 --ram 0.1 --label "Codex trial" -- sleep 20
```

The list shows `Codex trial`. `loadcap shutdown` ends the trial.

<a id="choose-how-codex-uses-the-queue"></a>

## Set it up

```bash
loadcap init
loadcap agents install --codex --hooks
```

The first line starts loadcap now and at every login. If it offers to set up Codex, `y` does the same as the second line. Without `loadcap init`, only the hook can
start loadcap after a restart of the computer: a `loadcap run` in Codex's sandbox finds no queue then, and runs the command directly.

The second adds rules to `~/.codex/AGENTS.md` and a hook to `~/.codex/hooks.json` ([what is there stays](agent-integration.md#what-loadcap-agents-changes)). The rules ask Codex
to write `loadcap run` in front of heavy commands. The hook does it for [common builds and tests](agent-integration.md#what-counts-as-heavy) when Codex forgets.

Leave out `--hooks` for the rules alone. If you prefer Codex plugins, there is [one with the same hook](agent-integration.md#install-it). Use one of the two, not both.

## Trust the hook

**Codex skips the hook until you trust it,** and `codex exec` doesn't say so. Start `codex`, choose "Review hooks", open `PreToolUse` and press `t` on the hook whose command names loadcap
(Codex calls it "Unnamed hook"; `t` one screen earlier trusts all hooks that wait), or open `/hooks`. In the desktop app it is under
**Settings > Hooks**. Codex asks again after an update that changes the hook, and for the plugin after each one.

<a id="check-the-setup"></a>`loadcap doctor`, in a terminal, shows `TO DO  Codex` until that is done.

Sessions that are already open don't have the rules and the hook: start a new one.

## What works in the default sandbox?

Queuing does, on macOS and Linux, while loadcap runs outside. Leave the sandbox as it is. In it, `loadcap status` and `loadcap limits` give a short view. To pause, stop or limit
jobs, use a terminal. [The whole table](agent-integration.md#codex-and-its-sandbox). On [Windows](agent-integration.md#codexs-sandbox-on-windows) it depends on Codex's settings.

## While a command waits

```text
loadcap run: queued, number 1 in the queue (waiting for CPU cores (18 of 18 asked for))...
loadcap run: starting now, after 4 min in the queue
```

Until the second line the command hasn't started. Codex waits. To let it do something else after 90 seconds:

```bash
loadcap run --max-wait 90 -- make -j4 test
```

Exit code **75** then means: never started, no failure. The same command from the same folder [gets its place back](run.md#giving-up-after-a-while---max-wait) for ten minutes.
On Windows Codex sees 1 instead, as for every failure in PowerShell; the message is the same.

**Where an administrator's policy forbids [unified exec](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/spec_plan.rs),** Codex
stops a command after [10 seconds](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/exec.rs), waiting included, unless it asks for a longer
timeout. No `--max-wait` fits into 10 seconds: let Codex ask for a longer one, and give `--max-wait` about 30 seconds less than that.

## Why did a command skip the queue?

- **The hook isn't trusted,** or the session is older than the hook. See above.
- **loadcap wasn't running.** `loadcap run` then says `coordinator unavailable`. Run `loadcap init` in a terminal.
- **You chose "always allow".** The hook leaves commands alone that a [Codex rule](https://learn.chatgpt.com/docs/agent-configuration/rules) names.
  `loadcap doctor` names the rule and [says what to do](agent-integration.md#a-rule-that-keeps-a-command-out).
- **Codex reads another file.** An `AGENTS.override.md` with text in your Codex home counts instead of `AGENTS.md`. Copy the output of `loadcap agents show` into it.
- **The hook doesn't know the command,** or [leaves it alone](agent-integration.md#what-it-leaves-alone). Ask Codex to write `loadcap run --` in front of it.

## Remove it

```bash
loadcap agents uninstall --codex
```

This removes rules and hook. For the plugin: `codex plugin remove loadcap@loadcap`, then `codex plugin marketplace remove loadcap`. After that start a new session. [Uninstall loadcap itself](../README.md#uninstall).
