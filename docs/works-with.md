# Works with

How to use loadcap in your coding agent, or in an app that runs several of them. macOS and Linux. On Windows [less works](#windows).

[Install loadcap](../README.md#install) and run `loadcap init` once. Then find your tool, do what its section says, and [check it](#set-up-a-hook-and-check-it):

- **With a hook:** heavy commands such as `cargo build` are queued although the agent didn't ask for it.
  [Antigravity](#antigravity) · [Claude Code](#claude-code) · [Cline](#cline) (CLI) · [Codex](#codex) · [Copilot CLI](#github-copilot-cli) · [Crush](#crush) ·
  [Cursor](#cursor) · [Gemini CLI](#gemini-cli) · [Kilo Code](#kilo-code) · [opencode](#opencode) · [Pi](#pi) · [Qwen Code](#qwen-code)
- **With rules or shims:** [Aider](#aider) · [goose](#goose) · [OpenHands](#openhands) · [Warp](#warp) · [Zed](#zed) · [Zoo Code, Roo Code](#zoo-code-and-roo-code) ·
  and [Amp, Auggie, Continue, Devin, Droid, Grok Build, Junie, Kimi Code, Kiro, Mistral Vibe, Trae](#agents-with-rules-only)
- **Apps that run Claude Code or Codex for you:** [cmux, Conductor, Emdash, Orca, T3 Code and others](#apps-that-run-several-agents)
- [Another tool?](#another-tool)

*Rules* are a text that asks the agent to write `loadcap run` in front of heavy commands. *Shims* are small programs with the names of your
build tools, which queue whoever calls them.

**Tried or read:** checked on 28 and 29 December 2026, and the agents with a hook again on 31 December with loadcap 0.7.0. *Tried* means that the real
program ran on macOS in an empty home folder, with canned answers instead of a model. Those checked on 31 December ran on Linux (Ubuntu) too, unless their section says
otherwise. *Read* means only its source or documentation.

**Every Monday** [a workflow](https://github.com/Ibrahem-al/loadcap/actions/workflows/agents.yml) tries the newest version of each agent with a hook in the same way, on Ubuntu and macOS (of Cursor
only its code for hooks): a heavy command waits, a light one doesn't, your deny rule holds, and without loadcap everything runs. What fails becomes an issue.

## What is true for all of them

- **Where loadcap is missing or switched off,** commands run without the queue.
- **Your permission rules still count.** A hook doesn't queue a command that one of your rules names: behind `loadcap run` a "deny" would no longer match, and
  an "allow" would ask again. It can't see what you allowed only for this session, or an administrator's rules in the Windows registry. **If one of those denies a
  heavy command, don't use the hook.**
- **An agent that writes `loadcap run` itself** can get past a deny rule for `cargo publish`. Add a second deny rule, in Claude Code
  `Bash(*loadcap run *cargo publish*)`.
- **Never "always allow" `loadcap` or `loadcap run`.** That allows everything that is run through it. "Yes" once is safe.
  So is a rule for the exact line, such as `loadcap run -- cargo build`, but [never one with a `*` before the `--`](agent-integration.md#a-rule-that-keeps-a-command-out).
- **Waiting counts** where an agent ends commands after a time. <a id="time-limits"></a>`export LOADCAP_MAX_WAIT=90` before you start the agent makes a command
  [give up in time and keep its place](run.md#giving-up-after-a-while---max-wait) for 10 minutes. The build's own time counts too, so let the agent ask for a longer limit.
- **Silence counts** in some agents. While it waits, `loadcap run` prints a line about every 30 seconds, but nothing behind a pipe such as `| tail`.
- **Containers** don't reach your loadcap by themselves. On Linux they do if you [show them one folder](containers.md); on a Mac they can share a queue among
  themselves. **Other machines and cloud agents** can't: commands there run without the queue.
- **Setup scripts and buttons** of an app don't go through an agent. Write `loadcap run -- npm ci` there, but not for a dev server, which would keep its place.
  If it says `loadcap: command not found`, put `export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"` at the beginning.
- **A second account or settings folder** (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) has no hook yet. Run `loadcap agents install` again with that variable set.
- **A build goes on after you closed its window?** `loadcap status` shows it, `loadcap cancel ID` ends it.

### Set up a hook, and check it

Claude Code, Codex and Gemini CLI have commands of their own, below. For the others `NAME` is `antigravity`, `cline`, `copilot`, `crush`, `cursor`, `kilo`, `opencode`,
`pi` or `qwen`:

```bash
loadcap hook NAME --write
```

It saves one file and says where. To undo it, delete what it names (`loadcap agents uninstall --all` does that too, if the file is unchanged). It never writes over another file: if you have one already, `loadcap hook NAME --file` prints
loadcap's, and you add its entry to yours.

Then start a new session, let the agent run a heavy command *without* `loadcap run`, such as `cargo build`, and look for it in `loadcap status` meanwhile.
(`loadcap doctor` tries only the hooks of Codex, Claude Code and Gemini CLI.)

**After an upgrade of loadcap** run `loadcap doctor`, in your project if you saved a hook there. It names each file that an older loadcap wrote, with the line that
renews it. loadcap doesn't change a file that you changed or that has other hooks too: then `loadcap doctor` says which part to replace.

A `loadcap` that is installed only in the project's `.venv` is not used: [install it](../README.md#install) outside the project.

### Add the rules

Useful with a hook too, for it knows only [well-known commands](agent-integration.md#what-counts-as-heavy). `FILE` is named for each agent below:

```bash
loadcap agents show >> FILE
```

Create its folder first if it is missing. Do this once: a second time adds a second copy. To remove them, delete everything from `<!-- loadcap:begin -->` to `<!-- loadcap:end -->`.

### Add shims

For agents without a hook. Name the build tools that you have ([which ones it knows, and limits](agent-integration.md#shims-for-everything-without-a-hook)):

```bash
loadcap shims add cargo make
env PATH="$HOME/.loadcap/shims:$PATH" goose
```

For an app, put `export PATH="$HOME/.loadcap/shims:$PATH"` at the end of `~/.zshrc` instead.

### Windows

`loadcap hook` is refused there, and there are no shims. Codex and Claude Code have an [experimental hook](agent-integration.md#on-windows).
The others have only the rules: for Cursor `loadcap agents install --cursor .` in each project,
for the rest copy what `loadcap agents show` prints into the agent's file, named below. Nothing on this page was tried on Windows.

## Agents with a hook

### Antigravity

```bash
loadcap hook antigravity --write
loadcap agents install --gemini
```

The second line adds the rules. The app, the CLI (`agy`) and the IDE read the same files, and long commands go on in the background. Tried: the CLI 1.6.7,
and the macOS sandbox of 1.6.5. Read: the app and the IDE.

- **Its sandbox** is on by default for personal accounts, and commands in it run without the queue until you let them read one folder. In
  `~/.gemini/antigravity-cli/settings.json`, with the full path (`~` doesn't work); in the app under Settings > Permissions > File access rules (read):

  ```json
  { "permissions": { "allow": ["read_file(/Users/you/.loadcap/run)"] } }
  ```

  loadcap must be running already. Not tried in the Linux sandbox.

### Claude Code

```bash
loadcap agents install --claude --hooks
```

Tried with 2.1.358, also its sandbox on macOS; not the desktop app. [More about it](agent-integration.md#claude-code)

- **Not queued:** a build after ["Yes, and don't ask again"](agent-integration.md#a-rule-that-keeps-a-command-out), and `claude -p` unless it runs
  [without permission prompts](agent-integration.md#permission-prompts-timeouts).
- **Waiting** is normally no problem: after its time limit a command goes on in the background. With `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` or in bare mode it is
  ended instead, after 2 minutes unless Claude asks for more: [set `LOADCAP_MAX_WAIT=90`](#time-limits) (read).
- **Without anybody present** Claude Code stops background commands after 30 minutes, with `claude -p "..."` after 10 (read).

### Cline

```bash
loadcap hook cline --write
```

[Rules](#add-the-rules): `~/.agents/AGENTS.md`. Tried: the CLI 3.0.77. Read: the extension 4.1.30 for VS Code. There a hook can't change a command, so **only the rules work in VS Code**.

- **The CLI ends every command in the foreground after 30 seconds.** So the hook lets it wait for 20 seconds at most. Then the agent reads that it was not started
  and keeps its place. Your own `LOADCAP_MAX_WAIT` wins.
- **Long builds** belong into the background: `cargo build > build.log 2>&1 &` waits as long as it takes. `a; b &` and `(b &)` are not queued.
- **You have a `PreToolUse.sh` already?** Save what `loadcap hook cline --file` prints under that name in another folder, and start Cline with `--hooks-dir` and that folder.

### Codex

```bash
loadcap agents install --codex --hooks
```

**Then trust the hook,** or Codex skips it without a word: start `codex`, choose "Review hooks", open `PreToolUse` and press `t` on the hook whose command names loadcap, or open `/hooks`; in the desktop app **Settings > Hooks**.
Tried: the CLI 0.180.0, also its sandbox. Read: the desktop app. [Using loadcap with Codex](codex.md)

- **Another hook that changes commands** can undo loadcap's: the one that ends last wins (read).

### Crush

```bash
loadcap hook crush --write
```

[Rules](#add-the-rules): `~/.config/crush/CRUSH.md`. Tried: `crush run` 1.2.1 on macOS and Linux. Not tried: the interactive screen.

- **Your lists count:** the hook leaves a command alone that `permissions safe` or `permissions block` names, in `crushrc`, a plugin or `crush.json`. It doesn't see
  lists in other files that your `crushrc` loads. A `$variable` in such a line switches the queue off.
- **Crush asks as before,** but about the queued command. What Crush itself calls dangerous, such as `cargo install` or `env PATH=... cargo build`, stays as it is and isn't queued, nor is a `go` command with a `$variable`.
- **Waiting** is no problem on the screen: after a minute a command goes on in the background (read). But `crush run` doesn't wait for background commands: the build may never run.
- **After an update of Crush** [check it](#set-up-a-hook-and-check-it) again: Crush calls its hooks preliminary.

### Cursor

```bash
loadcap hook cursor --write
loadcap agents install --cursor .
```

The second line adds the rules, in each project. The app is now called Grok Build. Tried without a model: the hook code of `cursor-agent` 2026.12.29, on macOS and Linux, and
the macOS sandbox of 2026.12.23. Read: the app 3.36. Not tried: a whole session, the sandbox on Linux.

- **"Hook blocked with message: sh: ... syntax error" for every command?** Your `~/.cursor/hooks.json` is from loadcap 0.6.0 to 0.7.0, and Cursor cuts it in the middle.
  Upgrade loadcap and run `loadcap hook cursor --write` again. `loadcap doctor` names it.
- **The terminal program `grok`** doesn't use this hook and shows a "Hook Load Error" for it, which you can ignore. It has [only the rules](#agents-with-rules-only).
- **Its sandbox** on macOS queues too. But with Read Access "Workspace" (the default is "System") a queued command *fails*: add the folders of loadcap, of its
  Python and `~/.loadcap` to the Read Allowlist.
- **The allowlist in the app's settings** is invisible to the hook. Rules in `cli-config.json`, `.cursor/cli.json` and `permissions.json` count.

### Gemini CLI

```bash
gemini extensions install https://github.com/Ibrahem-al/loadcap
```

Run it in a folder that you trust. Tried with 0.74.1. [What isn't queued, its sandbox, and long waits behind a pipe](agent-integration.md#gemini-cli)

### GitHub Copilot CLI

```bash
loadcap hook copilot --write
```

Or as a plugin, with the same hook and a skill (use one of the two):

```bash
copilot plugin marketplace add Ibrahem-al/loadcap
copilot plugin install loadcap@loadcap
```

[Rules](#add-the-rules): `~/.copilot/copilot-instructions.md`. Tried with 1.0.129 (`copilot -p`, on macOS and Linux). Not tried: a real model, the interactive screen, VS Code.

- **`loadcap` must be on the `PATH`** that Copilot was started with, or nothing is queued.
- **Waiting:** after 30 seconds the command goes on in the background. But `copilot -p` ends it 10 minutes after its last answer:
  `export COPILOT_TASK_WAIT_TIMEOUT_SECONDS=7200` gives it two hours.
- **Its sandbox** (off by default) can't read loadcap, and the hook does nothing there. For a `loadcap run` that the agent writes, add the full paths of `~/.loadcap`,
  of loadcap's folder and of its Python's to `sandbox.userPolicy.filesystem.readonlyPaths` in `~/.copilot/settings.json` (macOS).
- **Rules of a program that starts Copilot through its SDK** are invisible to the hook. Those from `--allow-tool`, `--deny-tool` and the settings files count.
- **VS Code:** sessions with the Copilot harness [use the same files](https://code.visualstudio.com/docs/agent-customization/hooks), "Local" ones don't (read).

### Kilo Code

```bash
loadcap hook kilo --write
```

Or the same hook as a [plugin](../packaging/kilo-plugin/README.md) (use one of the two): `kilo plugin "git:github.com/Ibrahem-al/loadcap#packaging/kilo-plugin" --global`

[Rules](#add-the-rules): `~/.config/kilo/AGENTS.md`. Tried: the CLI 7.11.3, also its sandbox on macOS and Linux. The extension for VS Code starts the same program (read). Not for the preview of Kilo 2.

- **Waiting:** it ends a command after 2 minutes (read): [set `LOADCAP_MAX_WAIT=90`](#time-limits).
- **Its sandbox** (off by default) queues on macOS and Linux, [as Codex's does](agent-integration.md#codex-and-its-sandbox), if loadcap runs outside already.
- **`tsc`** is queued only when your settings have a rule for `"*"`: Kilo allows it by name otherwise.

### opencode

```bash
loadcap hook opencode --write
loadcap agents install --claude
```

The second line adds the rules: opencode reads `~/.claude/CLAUDE.md`. If you have a `~/.config/opencode/AGENTS.md`, it reads only that: put them there.
Tried with 1.19.6 and 2.7.0.

- **Waiting:** opencode 1 ends a command after 2 minutes: [set `LOADCAP_MAX_WAIT=90`](#time-limits). opencode 2 moves it to the background, where it
  keeps waiting. But if the agent itself starts a command in the background with a time limit, that limit ends it, even while it waits.
- **Rules** such as `"cargo build*": "deny"` keep a command out of the queue, `"*"` alone doesn't. Your earlier "always" answers are invisible to the hook.
- **opencode 2 shows the old command** on the screen, although the queued one runs.

### Pi

```bash
loadcap hook pi --write
```

[Rules](#add-the-rules): `~/.pi/agent/AGENTS.md`. Tried: `pi -p` 1.12.0 from npm on macOS and Linux, on macOS also the binary from its releases. Not tried: the hook on the interactive screen.

- **Pi has no permission rules.** An extension of yours that blocks commands sees them as the agent wrote them, if it is a file in `~/.pi/agent/extensions`. One from `pi install`
  sees `loadcap run -- cargo build` (read): a pattern that must match the beginning no longer does.
- **Pi's own binary** (not the one from npm) loads the files in that folder in any order. When it loads one after loadcap's, nothing is queued, as that one may block commands.
  To have both, name yours under `extensions` in `~/.pi/agent/settings.json` and keep it in another folder: Pi loads those first.
- **Waiting:** Pi ends a command only when the agent set a time limit. Then the hook waits for half of it at most, and the agent reads that the place is kept.
- **The screen shows the old command** (read). Commands that you type yourself with `!` are not queued.

### Qwen Code

```bash
qwen extensions install Ibrahem-al/loadcap:loadcap
```

The extension has the hook, the rules and the MCP server. If you want only the hook, use `loadcap hook qwen --write` instead and add the
[rules](#add-the-rules) to `~/.qwen/QWEN.md`. Tried with `qwen -p` 0.35.1: the extension, and the hook alone, that one also in the macOS sandbox. Not tried: the
interactive screen.

- **Waiting:** it ends a command after 2 minutes. `"tools": {"shell": {"defaultTimeoutMs": 1800000}}` in `~/.qwen/settings.json` makes it 30.
- **On Linux** `tools.executionSandbox` switches extensions off, and the hook with them (read).

## Agents without a hook

### Aider

Name the test command in `~/.aider.conf.yml` or the project's:

```yaml
test-cmd: loadcap run --max-wait 0 -- pytest      # two steps: loadcap run --max-wait 0 -- sh -c 'make && make test'
auto-test: true                                   # without it, only /test runs the tests
read: ~/loadcap-rules.md                          # made with: loadcap agents show > ~/loadcap-rules.md
```

Tried with 0.86.2.

- **Commands that Aider suggests** need [shims](#add-shims). `/run loadcap shims` shows whether they are used. What you type yourself: `/run loadcap run -- cargo build`.
- **`--max-wait 0`** means no limit, also if you have set `LOADCAP_MAX_WAIT`. Aider would take "not started" for a failed test.
- **A project's own `read:`** replaces the one in your home folder.

### goose

[Rules](#add-the-rules) in `~/.agents/AGENTS.md`, and [shims](#add-shims): `env PATH="$HOME/.loadcap/shims:$PATH" LOADCAP_MAX_WAIT=90 goose`.
Tried with 1.64.0 in the terminal.

- **Waiting:** goose ends a command after 5 minutes (read). Without `LOADCAP_MAX_WAIT` the agent reads only "Command timed out".
- **The desktop app** takes its `PATH` from your login shell (read).

### OpenHands

[Rules](#add-the-rules) in `~/.agents/skills/loadcap.md`, and [shims](#add-shims): `env PATH="$HOME/.loadcap/shims:$PATH" openhands`, or `agent-canvas` for its successor.
Tried: the CLI 1.16.0 and the engine 1.73.1 of Agent Canvas.

- **In Docker** nothing is queued (read): `docker run --cpus 4 --memory 8g ...`.

### Warp

[Rules](#add-the-rules) in `~/.agents/AGENTS.md`, and [shims](#add-shims) only in Warp's terminal:

```bash
echo '[ "$TERM_PROGRAM" = WarpTerminal ] && export PATH="$HOME/.loadcap/shims:$PATH"' >> ~/.zshrc
```

Read. The shims were tried in zsh without Warp.

- **Your deny rules** are regular expressions for the whole command. Add one for the queued form: `loadcap run .*cargo publish.*`.

### Zed

[Rules](#add-the-rules) for Zed's own agent: `~/.config/zed/AGENTS.md`. Tried without the app: the macOS sandbox rules of 1.33.0, and its adapters for Claude Code and Codex.

- **Its sandbox:** on macOS a `loadcap run` is queued when loadcap already runs. On Linux it runs without the queue (read).
- **Claude Code in Zed** uses your hook. With loadcap 0.6.0 or older, or in [auto mode](#apps-that-run-several-agents), add this to Zed's settings:

  ```json
  { "agent_servers": { "claude-acp": { "type": "registry", "env": { "LOADCAP_HOOK": "on" } } } }
  ```

- **Codex in Zed** uses it too, once you trusted it in a terminal.

### Zoo Code and Roo Code

[Rules](#add-the-rules) in `~/.roo/rules/loadcap.md`. Zoo Code continues Roo Code, which shut down in May 2026. Tried outside VS Code: parts of Zoo Code 3.104.1.

- **A project's `.roorules` or `.clinerules`** is ignored as soon as `~/.roo/rules` has a file. Move it into the project's `.roo/rules/`.
- **Its "always allow" buttons** allow more than the one command. If you must, allow a whole one yourself: `loadcap run -- cargo build`.
- **Shims:** quit VS Code and start it with `env PATH="$HOME/.loadcap/shims:$PATH" code .` (not tried).

### Agents with rules only

[Add the rules](#add-the-rules) to the file. Where the agent forgets them, [shims](#add-shims) help; they were not tried with these agents.

| Agent | File for the rules | When it ends a command | Checked |
|---|---|---|---|
| <a id="amp"></a>Amp | `~/.config/amp/AGENTS.md` | only if the agent sets a limit | read |
| <a id="auggie"></a>Auggie | `~/.augment/rules/loadcap.md` | not known | read |
| <a id="continue"></a>Continue (no longer maintained) | `~/.continue/rules/loadcap.md` | CLI: after 3 minutes without output. VS Code: after 2 minutes (read) | CLI 1.5.47 tried |
| <a id="devin-and-windsurf"></a>Devin, Windsurf | `~/.config/devin/AGENTS.md` ¹ | goes on in the background | read |
| <a id="crush-droid-grok-build-junie-and-pi"></a>Droid | `~/.factory/AGENTS.md` | after 60 seconds, unless the agent asks for more: [`LOADCAP_MAX_WAIT=30`](#time-limits) | 1.42.0 tried |
| Grok Build's terminal program (`grok`) | `~/.grok/rules/loadcap.md` ¹ | not known | 1.0.122 tried |
| Junie CLI | `~/.junie/AGENTS.md` | as Droid | 26.12.2 tried |
| <a id="kimi-code"></a>Kimi Code | `~/.kimi-code/AGENTS.md` | goes on in the background | 2.12.0 tried |
| <a id="kiro"></a>Kiro | `~/.kiro/steering/loadcap.md` ² | IDE: after 2 minutes (`kiroAgent.terminalCommandTimeout`). CLI: goes on in the background | read |
| <a id="mistral-vibe"></a>Mistral Vibe | `~/.vibe/AGENTS.md` | after 2 minutes, 5 at most: [`LOADCAP_MAX_WAIT=90`](#time-limits) | 3.2.9 tried |
| <a id="trae"></a>Trae | paste them under Settings > Rules & Memories | not known | read |

¹ Not needed after `loadcap agents install --claude`: it reads `~/.claude/CLAUDE.md` too.

² Agents of your own need `"file://~/.kiro/steering/**/*.md"` in their `resources`.

**Amp, Auggie, Devin, Droid, Grok Build, Junie, Kimi Code, Kiro and Mistral Vibe** have hooks that can change a command too (read). loadcap has none for them: for some it isn't
documented how a changed command meets your permission rules, and others can't be tried without an account or need much code of their own. Do you use one and can try it after its updates?
[Tell us](https://github.com/Ibrahem-al/loadcap/issues), or [connect it yourself](#another-tool).

**A deny rule in Continue** needs a star in front: `--exclude "Bash(cargo*)"` doesn't stop `loadcap run -- cargo build`, `"Bash(*cargo*)"` does.

## Apps that run several agents

They start *your* Claude Code or Codex, so those keep their hook. Once for all of them:

```bash
loadcap agents install --claude --codex --hooks
```

Then [trust the hook in Codex](#codex). **If the app asks you for permission in its own window,** Claude Code's hook must know that you are there, or it
leaves commands alone. In the apps with a ✓ it knows (loadcap 0.6.1 or newer, on macOS and Linux). For the others, set `LOADCAP_HOOK=on` in the environment that the app gives
Claude Code, at the place named below. There the hook says once per project that it left a command alone; not every app shows that. Don't set it for scripts that run `claude -p`.

**In Claude Code's auto mode** you need `LOADCAP_HOOK=on` in the apps with a ✓ too. Claude Code
[can refuse a command that a hook has changed](https://code.claude.com/docs/en/hooks#pretooluse-updatedinput-in-auto-mode) there; whether it does in these apps was not tried.

None of these apps was tried as a whole. *Tried* means here: Claude Code or Codex, started with the options that the app uses.

| App | `LOADCAP_HOOK=on` goes into | Checked |
|---|---|---|
| <a id="agent-of-empires"></a>Agent of Empires ✓ | for its structured view: `environment = ["LOADCAP_HOOK=on"]` at the top of its `config.toml`. [A plugin with the queue](https://github.com/Ibrahem-al/aoe-plugin-loadcap) | 1.31.0 read |
| <a id="claude-squad"></a>Claude Squad | not needed | version of November 2026 tried |
| <a id="cli-agent-orchestrator"></a>CLI Agent Orchestrator (`cao`) | not needed. Its `handoff` ends after 10 minutes unless the agent asks for more | 2.8.0 read |
| <a id="cmux"></a>cmux | not needed; its agent chat panes that ask aren't queued (read) | 0.65.2.2 tried |
| <a id="conductor"></a>Conductor | Settings > Environment, then restart the chat | 0.107 read; whether its own Codex uses your trust is not known |
| <a id="emdash"></a>Emdash ✓ | Environment variables | 1.2.30 tried |
| [Happy, HAPI, Omnara](#happy-hapi-and-omnara) | HAPI: `LOADCAP_HOOK=on hapi runner start` | Happy 1.2.10, HAPI 0.37.5 tried; Omnara read |
| <a id="herdr"></a>herdr | not needed. [A popup with the queue](look.md#one-line-for-a-status-bar-or-prompt-loadcap-status---line) | 0.9.5: its server and a pane tried, no agent |
| <a id="kandev"></a>Kandev | not needed in its "bypass" mode, others not tried. [A plugin with the queue](https://github.com/Ibrahem-al/kandev-plugin-loadcap) | 0.112.0 tried with Claude Code |
| [Orca](#orca) ✓ | Settings → Agents | version of 28 December 2026 tried |
| [Paradev (Superset)](#paradev) ✓ | in front of the command: Settings → Terminal → Agent settings → Claude | 2.2.0 tried |
| [paseo](#paseo) ✓ | `~/.paseo/config.json`, see below | 0.23.0 tried |
| <a id="sculptor"></a>Sculptor | not needed; whether its Pi loads [the hook](#pi) is not known | read |
| [T3 Code](#t3-code) ✓ | Settings → Providers → Claude → Environment variables; not for Full access, the default | 0.1.18 tried |
| <a id="vibe-kanban"></a>Vibe Kanban ✓ | for "Ask" and "Plan": Settings > Agents > Environment Variables | 0.1.48 tried |
| Visual Studio Code, Claude's desktop app | not needed | their settings tried, not the apps |
| <a id="workmux-and-worktrunk"></a>workmux, Worktrunk | not needed; workmux's sandbox is a container: `container.cpus` and `container.memory` limit it | 0.1.290 and 0.85.1, partly tried |

- **Codex wants your trust once more** in three of them, which move or add hooks. Agent of Empires: start Codex in it and trust the hook there. Emdash: `loadcap doctor`
  says when. Paradev: install the hook, quit and open Paradev, then trust it in an ordinary terminal.
- **Codex in cmux** runs the hook without your trust, although `loadcap doctor` says `TO DO`. Not after `cmux hooks setup` (read).
- **Containers:** Agent of Empires' sandbox is one: set `cpu_limit` and `memory_limit` under `[sandbox]` (read). [One queue for several](containers.md)
- **Other `LOADCAP_*` variables** often don't reach the agents from your shell. Claude Squad, cao and herdr keep those of the moment when their server or tmux started.
  Sculptor reads `~/.sculptor/.env`, Emdash its Project Settings (read).
- **Closing a tab or session** ends the builds in cmux, Emdash (not with its tmux setting, read), Orca, workmux and Worktrunk. They go on after `c` in Claude Squad, Cmd-Q in Orca (read), and
  Stop in Vibe Kanban if Codex started them.
- <a id="container-use"></a>**Container Use** (archived) runs commands in containers, so nothing is queued. Don't put `loadcap run` in front of `container-use stdio`: it would keep one place
  for the whole session (read).

### Happy, HAPI and Omnara

- **HAPI in a terminal:** the question about a queued command appears only there, not on the phone. To answer on the phone, start `LOADCAP_HOOK=off hapi claude`: then
  nothing is queued.
- **Omnara** has its own agent: put the rules into `instruction` in its `agent.yaml` (read).

### Orca

- **Install the hook without `CODEX_HOME`.** Accounts that you add in Orca get a copy (read).
- **`orca.yaml`:** `loadcap run --slot setup -- pnpm install` lets one worktree install at a time.
- **The queue at the side:** the panel [loadcap-panel](https://orca.dev/plugins/ibrahem-al/loadcap-panel). It only shows it.

### Paradev

- **`.paradev/config.json`:** `"setup": ["loadcap run -- npm ci"]`. Not in `teardown`, which ends after a minute (read).

### paseo

- **`LOADCAP_HOOK=on`** ([when you need it](#apps-that-run-several-agents)): in `~/.paseo/config.json`, then `paseo reload`:

  ```json
  { "agents": { "providers": { "claude": { "env": { "LOADCAP_HOOK": "on" } } } } }
  ```

- **Managed accounts:** `CLAUDE_CONFIG_DIR=~/.paseo/providers/ID loadcap agents install --claude --hooks`.
- **`paseo.json`:** `"setup": "loadcap run -- npm ci"`. Not in `teardown`, which ends after a minute.
- **The queue in the sidebar:** the plugin "Loadcap build queue" in Paseo's plugin list, or `paseo plugin add github:Ibrahem-al/loadcap-panel:paseo/loadcap`
  ([what it reads](https://github.com/Ibrahem-al/loadcap-panel/blob/main/paseo/loadcap/OVERVIEW.md)). It only shows it.

### T3 Code

- **Start loadcap outside** (`loadcap init`): T3 Code ends everything that a session left running, also a loadcap that was started there.
- **Codex with an account folder** shares the hook but not your trust: run `CODEX_HOME=<folder> codex` once and trust it.

## Another tool?

You make it yourself? [How to offer loadcap in your own tool](for-tool-makers.md).

Ask the agent inside it to run this:

```bash
command -v loadcap; echo "$HOME $CLAUDE_CONFIG_DIR $CODEX_HOME"
loadcap status
```

If `loadcap` is found and the status shows your machine, `loadcap run` works there. Whether a hook works too, [try separately](#set-up-a-hook-and-check-it).

If the tool's own hooks can change a command, give them `loadcap hook opencode`. It reads
`{"command": "cargo build", "cwd": "/path", "rules": ["cargo publish *"]}` and prints `{"command": "..."}` with the queued form, or nothing when the command should
stay as it is. `rules` are the user's permission rules for commands. Find out first whether the tool checks its permission rules before or after the hook. Don't use a hook that can only refuse: some
agents then never try the command again.

Tell us how it went in an [issue](https://github.com/Ibrahem-al/loadcap/issues).
