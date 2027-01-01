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

**Codex skips the hook until you trust it,** and `codex exec` doesn't say so. Start `codex`. If it says "1 hook is new or changed", that is the one you have just added: choose
"Trust all and continue". If more are waiting, choose "Review hooks", open `PreToolUse` and press `t` on `loadcap: queue for heavy commands` (up to 0.7.1 it is an
"Unnamed hook" whose command names loadcap; `t` one screen earlier trusts all that wait). Later you find it under `/hooks`. In the desktop app: "Review hooks" where you type, or
**Settings > Hooks** (read in [Codex's documentation](https://learn.chatgpt.com/docs/hooks), not tried). Codex asks again after an update that changes the hook, and for the plugin after each one.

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

Until the second line the command hasn't started. Codex waits. In its terminal you see a line at once, `codex exec` shows only the two above when the command has ended:

```text
↳ Hook · loadcap: this command may wait for its turn: 'npm run build' in shop has run for 3 min.
```

**Esc doesn't end a command that waits, nor does closing Codex:** it stays in the queue, and runs when its turn comes. Type `/stop` in Codex, or `loadcap cancel ID` in a
terminal (`loadcap status` shows the ID). Only `codex --no-daemon` takes its commands along when you quit.

To let Codex do something else after 90 seconds:

```bash
loadcap run --max-wait 90 -- make -j4 test
```

Exit code **75** then means: never started, no failure. The same command from the same folder [gets its place back](run.md#giving-up-after-a-while---max-wait) for ten minutes.
On Windows Codex sees 1 instead, as for every failure in PowerShell; the message is the same.

**Where an administrator's policy forbids [unified exec](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/spec_plan.rs),** Codex
stops a command after [10 seconds](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/exec.rs), waiting included, unless it asks for a longer
timeout. No `--max-wait` fits into 10 seconds: let Codex ask for a longer one, and give `--max-wait` about 30 seconds less than that.

<a id="variables"></a>

## Variables such as `LOADCAP_HOOK`

Codex in a terminal now has a background server (seen in 0.180.0). All windows use the variables of the shell **in which that server was started**, and it goes on after you
close them. While it runs, `LOADCAP_HOOK=off codex` changes nothing. If that line is what starts it, the hook is off in all later windows too, and `loadcap doctor` doesn't notice.

- **One session without the hook:** `LOADCAP_HOOK=off codex --no-daemon`. If you have the rules in `AGENTS.md`, Codex can still write `loadcap run` itself: tell it not to.
- **One command without the queue:** ask Codex to write `LOADCAP_HOOK=off` in front of it, and no `loadcap run`.
- **`LOADCAP_MAX_WAIT` for all sessions,** in `~/.codex/config.toml`:

  ```toml
  [shell_environment_policy.set]
  LOADCAP_MAX_WAIT = "90"
  ```

  That reaches the commands, but not the hook, so it doesn't work for `LOADCAP_HOOK`.
- **After a change in your shell profile, or when the hook is off by mistake:** `codex app-server daemon restart`, in a new terminal and when no Codex session is working.

`codex exec` has no such server: it takes the variables of its own shell.

## In a script: `codex exec`

`codex exec` uses the same hook, rules and queue, also several at once and in different worktrees. Three things to know:

- **Trust the hook once in `codex` before.** Untrusted, it is skipped without a word. `loadcap doctor` ends with exit code 1 until then.
- **Write `</dev/null` behind it** where the script's input stays open. Codex otherwise says "Close stdin to start the turn" and waits for ever.
- **A time limit around it,** such as `timeout 600 codex exec ...`, counts the waiting too.

```bash
codex exec "Build the web app and run its tests" </dev/null
```

## Why did a command skip the queue?

- **The hook isn't trusted,** or the session is older than the hook. See above.
- **Codex's background server was started with `LOADCAP_HOOK=off`.** That counts for every window: [restart it](#variables).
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
