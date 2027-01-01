# Use loadcap with Codex, Claude Code, Gemini CLI, Cursor and other agents

<a id="agent-integration"></a>The builds and tests of all your agents share one queue. What fits starts at once, the rest waits until there is room.
Everything else that they run stays as it is. [Install loadcap](../README.md#install) first, then:

```bash
loadcap init
loadcap agents install --codex --claude --hooks
```

The first line starts loadcap, now and at every login. If it offers to set up your agents, `y` does the same as the second line. Only trying it out? `loadcap start`
instead of `loadcap init` lasts until the next restart. **Until loadcap has been started once, the hook does nothing.**

The second line adds two things for each agent: a short block of **rules** that asks it to write `loadcap run` in front of heavy commands, and a
**hook** that does it when the agent forgets. Nothing is written for an agent that you don't name.

Then open a new session. **Codex skips the hook until you trust it:** start `codex`, choose "Review hooks", open `PreToolUse` and press `t` on the hook whose command names loadcap
(`t` one screen earlier trusts all hooks that wait, not only loadcap's), or open `/hooks`. In the desktop app it is under **Settings > Hooks**.

| Agent | What to do |
|---|---|
| [Codex](codex.md) | the two lines above, then trust the hook |
| [Claude Code](#claude-code) | the two lines above |
| [Gemini CLI](#gemini-cli) | `loadcap init`, then `gemini extensions install https://github.com/Ibrahem-al/loadcap` |
| [Cursor](works-with.md#cursor) | `loadcap hook cursor --write`, and `loadcap agents install --cursor .` in each project |
| Antigravity, Cline, Copilot CLI, Crush, Kilo Code, opencode, Pi, Qwen Code | one command each: [Works with](works-with.md) |
| Others, and apps that run several agents | [Works with](works-with.md): rules, or [shims](#shims-for-everything-without-a-hook) |

On Windows the hook is [experimental](#on-windows).

## Check that it works

```console
$ loadcap doctor
ok     coordinator  loadcap runs in the background (version 0.8.0, http://127.0.0.1:7777)
TO DO  Codex        the hook works, but Codex skips it until you trust it: start codex, choose "Review hooks", open PreToolUse and press t on the hook whose command names loadcap (in the desktop app: Settings > Hooks), then run `loadcap doctor` again
ok     Claude Code  ready: its instructions have loadcap's rules, and the hook that queues heavy commands works
ok     queue        works: the second job waited 2 s, until the first had ended
1 thing left to do: see TO DO above.
```

(Some lines are left out.) It starts each hook with a heavy command that isn't run, and lets two tiny jobs wait for each other. It changes no settings.
The exit code is 1 while there is a `TO DO`. Run it again after an upgrade of loadcap or Python: it says what to renew.

Then let an agent build something and look at `loadcap status` meanwhile. That is also the test for what `loadcap doctor` can't see: hooks from a
plugin or the Gemini extension, hooks in a project's own settings, sessions that were open before, and other agents.

<a id="the-hook-wrapping-heavy-commands-automatically"></a>

## What the hook does

It looks at each shell command before it runs, and changes only the heavy part:

```
cd web && next build 2>&1 | tail -20
cd web && /Users/you/.local/bin/loadcap run -q -- next build 2>&1 | tail -20
```

The new part is always `loadcap run -- `, or `loadcap run -q -- ` where the line has a pipe or a `>`: then loadcap doesn't say what it does.
`loadcap run` finds the sizes itself: a first guess, and after some runs [what it has measured](run.md#sizes-learned-from-earlier-runs).
The line still has sizes and a label in it until you restart loadcap after an upgrade from 0.5.1 or older, and where a rule of yours for `loadcap run` fits only that.

The hook never blocks and never approves a command. If something goes wrong in it, the command runs as the agent wrote it.
To switch it off, for one command or in the agent's environment: `LOADCAP_HOOK=off`. ([In Codex](codex.md#variables) a variable from your terminal often doesn't arrive.)

### What counts as heavy

| Queued | Left alone |
|---|---|
| `next build`, `npm run build`, `turbo run build` | `npm run dev`, `turbo run build dev`, `npm ci` |
| `cargo build`, `cargo test login`, `go test ./...` | `cargo run`, `go test ./pkg` |
| `xcodebuild test`, `gradle build`, `docker build .` | `gradlew build bootRun`, `docker compose up` |
| `make -j8`, `cmake --build out` | `make` one step at a time, `make -j8 run` |
| `make test`, `just ci`, when the recipe starts something heavy | the same when it starts a server or can't be read |
| `pytest`, `npm test`, `vitest`, `playwright test` | `pytest tests/test_a.py`, `npm test -- src/a.test.ts`, `vitest watch` |
| `tsc`, `phpstan analyse` | `tsc a.ts`, `tsc -w`, `eslint .` |
| `mix test`, `mix precommit`, `mix dialyzer` | `mix test test/a_test.exs`, `mix phx.server` |
| `ffmpeg -i a.mov b.mp4`, `blender -b scene.blend` | `ffmpeg -i a.mov b.mp3` |

All programs and their rules are in [`heavy_programs.py`](../loadcap/agents/hooks/heavy_programs.py). Good to know:

- **One test file or one test name doesn't wait,** except where the whole project is built first, as `cargo test login` does.
  With pnpm write `pnpm test src/a.test.ts`: with a `--` in between, Vitest runs everything.
- **What may never end isn't queued,** since it would keep its place for ever: servers, watchers, `docker compose up`. So a package script
  with another name than `build`, `test` or `build:web` is queued only if nothing after its build could run for ever.
  **Vitest before 3.2** is a watcher too, unless you write `vitest run` or `--run`: your agent's `npm test` then doesn't end by itself, with or without loadcap.
- **A script called `build` or `test` is queued by its name** when it starts something that isn't in the list, such as `node scripts/build.js` or `mocha`.
  With words behind it, as in `npm test -- test/a.js`, it isn't.
- **Quick tests don't wait.** When the last successful runs (up to three) of a test command, type check, linter or such a script took under 10 seconds each, the
  next one starts at once. That is also so when you type `loadcap run -- pytest`, which then says so, but not with `--cpu`, `--ram` or `--gpu`.
- **It looks through** `npx`, `uv run`, `python -m`, `poetry run`, `bash -c "..."` and the like, and into `package.json` (also behind `run-p`, `run-s` and
  `npm-run-all`), `deno.json` and `composer.json`.
- **It reads `Makefile` and `justfile`** in the same way, with the targets that a target depends on and simple variables such as `GO ?= go`. It runs and includes nothing.
  So a target stays out when what matters stands in an included file, in an `if` or in `$(eval ...)`, or when an unknown program comes after the build and the
  target isn't called `build`, `test`, `check`, `ci`, `lint` or `verify`.

**Is a command of yours missing,** such as `tox` or `./build.sh`? List it in the project's [`.loadcap.json`](run.md#the-project-file-loadcapjson), or write
`loadcap run -- tox`.

### What it leaves alone

- What a script, a Taskfile, a mise task or a git hook starts: `./build.sh`, `task test`, `git commit`. [Put `loadcap run` in front of the heavy
  line](run.md#shell-scripts-makefiles-and-npm-scripts) in the recipe, or [in the hook](run.md#git-hooks).
- Lines that it can't read with certainty: loops, `if`, heredocs, subshells, background jobs (`&`), two heavy commands in one pipe.
- `timeout 60 npm test`, because the waiting would use up the time. `loadcap run -- timeout 60 npm test` waits first.
- Programs that aren't on the `PATH`. **An alias or shell function with the name of a program** is a trap: behind `loadcap run` the program itself
  runs. Keep such a command out with `"never"` in [`.loadcap.json`](run.md#the-project-file-loadcapjson), and agree to that with `loadcap project trust`.
- In Claude Code: what its Monitor tool starts, and what a skill runs while it loads.
- Everything while loadcap isn't installed or doesn't answer.

### A rule that keeps a command out

A command that one of your permission rules names is not queued: behind `loadcap run` a deny rule would no longer match it, and an allow rule
no longer apply. **"Yes, and don't ask again" in Claude Code writes such a rule** when the hook isn't there yet, and that build then doesn't wait. The hook
tells you once per project. `loadcap doctor`, run in the project, says what to write instead:

```
note   Claude Code  your rule Bash(npm run build:*) (~/proj/.claude/settings.json) keeps that command out of the queue. To queue it, replace the rule with Bash(/opt/homebrew/bin/loadcap run -- npm run build *), and with Bash(/opt/homebrew/bin/loadcap run -q -- npm run build *) where the line has a pipe or a `>`
```

Leave an "ask" rule as it is. One for the line with `loadcap run` wouldn't ask when the agent adds an option such as `--ram`, nor while loadcap is off.

A rule for Codex is possible too: `loadcap doctor` prints its pattern.

**With the hook, Claude Code asks about `/path/to/loadcap run -- npm run build`, and "don't ask again" there is for `/path/to/loadcap run *`: every
command** (seen with 2.1.358). Choose "Yes", and to be asked no more, add the narrow rule yourself, with the path from the question, in the project's
`.claude/settings.local.json`:

```json
{"permissions": {"allow": ["Bash(/path/to/loadcap run -- npm run build *)"]}}
```

**In doubt a deny or ask rule counts.** The hook leaves a command alone when all words of such a rule are in it, in any order, or when a variable in it could have the words
that are missing: `Bash(cargo build --release:*)` also keeps `cargo --release build` and `cargo build $MODE` out, whatever the value is. A rule for another command of the same
program costs nothing: with `Bash(npm publish:*)` and `Bash(make install:*)`, `npm run build` and `make -j$(nproc)` wait in the queue as before.

In a Git worktree, the rules in `.claude/settings.local.json` of the main checkout count too, where Claude Code saves them. A command that one of your
allow rules would fit only behind `loadcap run`, such as `Bash(/opt/homebrew/bin/*)` or `Bash(* run *)`, isn't queued either: Claude Code goes on asking
about it. To have it queued, make that rule narrower.

Rules of an administrator count too when they are in a file or, on a Mac, in a device management profile (read, not tried). The hook doesn't see those in the Windows registry. When a
program gives Claude Code the administrator's rules (`policyHelper`), no command is queued. A rule for Codex whose
pattern only running the file would tell, such as one made in a loop, counts for every command.

**Never allow a rule with a `*` before the `--`, nor `Bash(loadcap run *)`, nor `["loadcap", "run"]` in Codex: any other command can stand in its
place.** If you have such a rule, replace it: `loadcap doctor` names it.
On Windows the hook and `loadcap doctor` name only Claude Code's rules for `Bash(...)`, not yet those for `PowerShell(...)` and Codex's.

### After a restart of the computer

With `loadcap init`, loadcap is there again after you log in. Without it the hook starts it at the first heavy command. If that takes longer than
2 seconds, this one command runs without the queue, and a line tells you. The hook starts nothing after `loadcap shutdown` (until
`loadcap start`), where loadcap has never run, and inside a sandbox.

### What a command waits for

While the queue is busy, you see a line like this when a command is queued. The model doesn't get it. Claude Code (2.1.358) shows it only
when the command has ended: to see the queue while it waits, [put it into the status line](look.md#claude-code). The first such line there says
that too, once. Codex (0.180.0) shows it at once in its terminal, `codex exec` not at all.

```
loadcap: this command may wait for its turn: 'next build' has run for 3 min, and 1 job is ahead in the queue.
```

It is missing when two agents start a command within the same second or so: the hook asks before the other command has its place. The model reads
in the command's output what it waited for and how long, except where the line has a pipe or a `>`.

`LOADCAP_HOOK=quiet` in the agent's environment turns off all messages of the hook ([in Codex](codex.md#variables)).

### Permission prompts, timeouts

- **Prompts** show the changed command. Approvals and the sandbox count for it as for any other.
- **`claude -p` and `dontAsk` mode:** nobody can answer a prompt, so the hook queues only with `bypassPermissions`.
- **An app that shows you Claude Code's prompts in its own window:** the hook knows [several of them](works-with.md#apps-that-run-several-agents). In another one it leaves
  commands alone and tells you so once per project: set `LOADCAP_HOOK=on` in the environment that the app gives Claude Code (no help in `dontAsk` mode).
- **Rules given as options** (`--allowedTools`, `--disallowedTools`, `--settings`, `--managed-settings`) count like those in the settings files. **Where an app
  hands them over in another way, the hook can't see them: a command that you forbid only there can run in its changed form.** Put the rule into the settings, or don't use the hook.
- **What a skill forbids** while it runs (`disallowed-tools`) counts too, but the hook can't see it when the skill has `context: fork`. For that, too, the rule belongs into the settings.
- **Time limits:** waiting counts towards the agent's own limit for a command. `export LOADCAP_MAX_WAIT=90` before you start the agent makes a
  command [give up in time and keep its place](run.md#giving-up-after-a-while---max-wait). Codex and Claude Code normally don't need it. In Codex it [goes into `config.toml`](codex.md#variables).

## The rules block

`loadcap agents show` prints it. It asks the agent to put `loadcap run --` in front of whatever probably needs more than 2 cores, 2 GB, a GPU or a minute, but not
in front of servers and deploys, to wait while a command is queued, to leave the jobs of others alone, and to tell its subagents.
Where `loadcap` is missing, the agent runs the command without it, so you can also give the rules to everybody who works on one repository:

```bash
loadcap agents show >> AGENTS.md
```

Do that once: a second time adds a second copy. To update or remove the text there, edit everything from `<!-- loadcap:begin -->` to
`<!-- loadcap:end -->` by hand.

For a project of several people, three lines and a Makefile target may be enough, and nobody has to know loadcap:
[what to write in AGENTS.md about builds and tests](https://ibrahem-al.github.io/loadcap/agents-md-builds-and-tests/). There is a badge for the README too.

## What `loadcap agents` changes

| Option | Writes to |
|---|---|
| `--codex` | `~/.codex/AGENTS.md` |
| `--claude` | `~/.claude/CLAUDE.md` and the skill `~/.claude/skills/loadcap` (not with `--no-skill`) |
| `--gemini` | `~/.gemini/GEMINI.md` |
| `--cursor DIR` | `DIR/.cursor/rules/loadcap.mdc` |
| `--all` | the first three |
| `--hooks` | also `~/.codex/hooks.json` and `~/.claude/settings.json`, for the agents named |
| `--status-line` | with `--claude`: `~/.claude/settings.json`, only if it has no [status line](look.md#claude-code) yet. Not on Windows |

- **Your own text stays.** A file that is there is copied first, to `<file>.loadcap-backup-<time>` next to it, and every change is printed.
- **Links:** a Cursor rule that is a link, or a `.cursor` folder that links to a place outside the project, is left as it is.
- **Undo:** `loadcap agents uninstall --codex --claude` removes rules, skill, hook and status line, and the copies that are the same as your file again. With `--hooks` it removes only the hook, with `--status-line` only that line.
- **Other folders:** `CODEX_HOME`, `CLAUDE_CONFIG_DIR` and `GEMINI_CLI_HOME` count. For a second account run the command again with its variable set.
- **`loadcap init`** offers the same, with hook and status line, in a terminal for the agents it finds. Enter means no. With an unknown name behind `--agents` it exits with
  status 2 before it installs the service or changes agent files.

<a id="install-it"></a>

### As a plugin instead

The plugin for Codex or Claude Code has the hook and a skill, and leaves your instruction files alone. In Claude Code it also brings
[`/loadcap-queue`](look.md#beside-the-chat-in-claude-code-loadcap-queue), the queue beside the chat. loadcap itself must be installed too. **Use the plugin or
`--hooks`, not both.** Codex asks you to trust the plugin's hook again after each update.

```bash
# Codex
codex plugin marketplace add Ibrahem-al/loadcap
codex plugin add loadcap@loadcap
# Claude Code
claude plugin install loadcap --marketplace Ibrahem-al/loadcap
```

If your Claude Code doesn't know `--marketplace`: `claude plugin marketplace add Ibrahem-al/loadcap`, then `claude plugin install loadcap@loadcap`.

To remove it: `codex plugin remove loadcap@loadcap` or `claude plugin uninstall loadcap@loadcap`, then `codex` or `claude` with
`plugin marketplace remove loadcap`.

For the skill alone in one project, without the hook: `npx skills add Ibrahem-al/loadcap --skill loadcap -a codex`
(`npx skills remove loadcap -a codex` removes it), or with GitHub's command-line tool
`gh skill install Ibrahem-al/loadcap skills/loadcap/SKILL.md --agent codex`.

<a id="codex-cli"></a>

## Codex and its sandbox

Set-up, trust and removal: [Using loadcap with Codex](codex.md). Codex's default sandbox (`workspace-write`) and `read-only` close the network, also
to loadcap. Leave them that way: builds queue all the same, through file locks, **if loadcap was started outside**, by `loadcap init`,
`loadcap start` or the hook.

| In the sandbox | |
|---|---|
| `loadcap run`, by the hook or by Codex | works, also with `--slot`, `--max-cpu`, `--max-ram` and `--max-wait` |
| `loadcap run --disk` | refused: the command isn't started |
| `loadcap status`, `loadcap limits` | a short view: labels, states and places, but no job ids. Exit code 1 when loadcap isn't running |
| `loadcap start`, `pause`, `stop`, `cap`, `top`, `limits --cpu 4` and the rest | don't work: use a terminal. There you can pause and stop sandboxed jobs too |
| the [training client](training-client.md) behind `loadcap run` | trains without loadcap, as with `LOADCAP_OFFLINE=1`: it saves and restores, but the dashboard shows no steps |
| loadcap isn't running | `loadcap run` says `coordinator unavailable` and runs the command without the queue, unless you use [`--strict`](run.md#never-without-the-queue---strict) |

- **A server left in the background** by a queued command keeps that command's place until it has ended too, and `loadcap status` says so.
  (Not if the command itself ended within a moment.)
- **Sizes:** a sandboxed run uses what your runs outside have taught. What it teaches itself counts only for sandboxed runs.
- **"Result unknown"** in the history: loadcap was away when the command ended. Check the output.
- **Off:** [`"sandbox_queue": false`](configuration.md#commands-in-an-agents-sandbox-sandbox_queue). What a sandboxed command can do through this way:
  [security review](SECURITY_REVIEW.md#the-sandbox-queue).

Checked with Codex CLI 0.180.0 on macOS, Ubuntu 22.04 and 24.04. Windows is [different](#codexs-sandbox-on-windows). Claude Code's own sandbox works the same way
(2.1.358 on macOS; not tested on Linux). For the sandboxes of other agents see [Works with](works-with.md).

## Claude Code

`loadcap agents install --claude --hooks`, or the [plugin](#install-it). The skill tells Claude what each exit code asks for and which command does what you want ("keep my
builds under half of the CPU"). Claude Code reads it only when it needs it.

- **Its sandbox:** commands named in `sandbox.excludedCommands`, such as `docker *`, aren't queued. If the command works inside the sandbox, remove its entry to queue it.
- **Auto mode** can refuse a command that a hook has changed. Claude then sends the changed one again (read in its documentation, not tried).

<a id="gemini-clis-extension"></a>

## Gemini CLI

```bash
gemini extensions install https://github.com/Ibrahem-al/loadcap
```

The extension has the rules, the hook and the [MCP server](#mcp-server). It needs `python3`, and macOS or Linux. Run the line in a folder that you trust, and
restart Gemini CLI. `loadcap agents install --gemini` adds only the rules: use one or the other. `gemini extensions update loadcap` updates it,
`gemini extensions uninstall loadcap` removes it.

- **Never choose "Allow for this session" for a queued command.** Gemini CLI goes by the first word, so that allows everything behind `loadcap`.
- **Not queued:** anything while Gemini CLI runs with `--allowed-tools` or `--policy`, or with `policyPaths` in its settings. And after the agent has changed a build
  file such as `package.json`, the builds until one has succeeded, because Gemini CLI wants to ask you about those.
- **Long waits behind a pipe:** Gemini CLI ends a command that prints nothing for 5 minutes, and `npm run build | tail` prints nothing while it is queued.
  Raise `tools.shell.inactivityTimeout` in its settings if your queue is that long.
- **`gemini -s` on macOS** skipped all extensions in our test (without a keychain). If you always use it, install the rules instead, and
  start loadcap before. In its container there is no queue.
- **`security.toolSandboxing`** (off by default): on Linux commands queue in there, [as in Codex's sandbox](#codex-and-its-sandbox), if loadcap runs outside
  already (tried with 0.74.1).
- **Don't edit the installed copy:** Gemini CLI switches off an extension whose files have changed.

Checked with Gemini CLI 0.74.1 on macOS, with canned answers instead of a model.

<a id="cursor"></a><a id="other-agents"></a>

## Cursor and other agents

[Works with](works-with.md) has the commands and limits for each. An agent without a hook queues only what it writes with `loadcap run` itself, unless you add
shims.

## Shims: for everything without a hook

A shim is a small program called `cargo` that comes before the real one in `PATH`. Then heavy calls wait for their turn, whoever starts
them: an agent, a script or you. macOS and Linux.

```console
$ loadcap shims add cargo make
cargo: added, runs /Users/you/.cargo/bin/cargo
make: added, runs /usr/bin/make

They are used where this folder comes first in PATH. Choose one:
  one agent:    env PATH=/Users/you/.loadcap/shims:"$PATH" gemini
  one project:  PATH_add /Users/you/.loadcap/shims        (in its .envrc, with direnv)
  everywhere:   export PATH=/Users/you/.loadcap/shims:"$PATH"        (at the end of ~/.zshrc, then open a new terminal)
```

Start with one agent or project: with "everywhere", the `cargo check` of your editor may wait too. `loadcap shims` shows which are used in this
terminal, and all names it knows when there are none. `LOADCAP_SHIMS=off` in front of a command goes past them.

**To undo it:** `loadcap shims remove cargo` deletes one, `loadcap shims remove` all of them. The real programs were never touched. loadcap doesn't edit your
shell's files, so take the line for `PATH` out yourself. If Bash then says `No such file or directory`, type `hash -r`.

They queue [what the hook would queue](#what-counts-as-heavy). A call starts at once inside a loadcap job, when it reads from a pipe, when a
parallel `make` starts it, and when loadcap doesn't answer. That is always so in Codex's sandbox: use the hook there.

What they can't do, or change:

- **Programs started by their path** (`./gradlew`) or found earlier in `PATH` (`node_modules/.bin`, an active virtual environment) pass them by.
- **Login shells on macOS** put the system's folders first again, so `make`, `swift` and `xcodebuild` pass them by. Put the `export` line at the end of
  `~/.zprofile` (Bash: `~/.bash_profile`).
- **Agents don't see that a shim waits:** the lines about it appear only in a terminal. `loadcap status` shows it.
- **Terminals that are open** may go on using the program they found before: type `hash -r` after `loadcap shims add`.
- **A queued command has no terminal of its own:** Ctrl+C works, but `sudo` can't ask for a password.
- **CMake** remembers the path of `make` or `ninja`. After you remove the shim, configure such a build folder again.
- **Variables:** macOS drops `DYLD_*` on the way through a shim, Debian's and Ubuntu's `sh` names such as `npm_config_@my:registry` (put those into `.npmrc`).
- **A script with hundreds of heavy calls:** run the script itself with `loadcap run`, then none of them queues.

## What agents see while they wait

`loadcap run` prints a line at once, then about every 30 seconds, and sooner when it becomes the first in the queue or waits for something else. The command hasn't started yet.

```
loadcap run: queued for 1 min, number 1 in the queue (would leave 3.6 GB free, under the 8 GB headroom); needs 2 cores and 25 GB, free for jobs: 16 cores and 20.6 GB; held by 'next build' (running 3 min; before, it took up to 5 min)
loadcap run: starting now, after 1 min in the queue
```

"Free for jobs" is what is left after the memory kept free and the memory promised to running jobs.

| It says | Meaning |
|---|---|
| `starting now, after 4 min in the queue` | the command runs now (said after every wait) |
| `runs below the RAM headroom` | nothing else runs, so it [may use some of the memory kept free](architecture.md#a-job-that-fits-only-without-the-headroom) |
| `waiting is unlikely to help` | other programs hold the memory: close some, or ask for less with `--ram`. The line says how much more has to become free; the command then starts by itself |
| `lease refused: needs 60.0 GB + 8 GB headroom but the Mac has 64 GB; ask for at most 56 GB` | it can never fit. The command wasn't started, exit code 1 |
| `before, it took up to 5 min` | the longest of the last three runs of that command that loadcap has seen. No promise: it may take longer now, and other jobs may be in front of yours |
| `held by 'next build' (paused by hand 42 min ago, ...)` | a paused job keeps its place. The line has the two commands that change it, `loadcap resume ID` and `loadcap stop ID` |
| ``paused; `loadcap resume ID` lets it go on`` | you paused this one while it waited. The ones behind it move on, and it keeps its place |
| `the coordinator does not answer; trying again for up to a minute` | loadcap restarts, or has stopped. After a minute the command runs without the queue |

`-q` hides the waiting, not a refusal. Behind `| tail` you see none of this: look at `loadcap status`.

## MCP server

With `loadcap mcp` an agent can ask loadcap directly. Heavy commands still go through `loadcap run`.
<a id="codex-cli-1"></a><a id="claude-code-1"></a><a id="gemini-cli-1"></a>If you use the Gemini extension, it already includes the MCP server. Otherwise, choose the line for your agent:

```bash
codex mcp add loadcap -- "$(command -v loadcap)" mcp
claude mcp add --scope user loadcap -- "$(command -v loadcap)" mcp
gemini mcp add --scope user loadcap "$(command -v loadcap)" mcp
```

Keep the full path: a name alone is looked up in `PATH`, which may begin with a folder of the project.

| Tool | What it does |
|---|---|
| `status` | how busy the machine is, your limits in force, how many jobs run and wait. Codex can also [show the queue in its footer](look.md#codex-cli) |
| `would_fit` | would a job of this size, with or without the GPU, start now, wait or be refused? Reserves nothing |
| `list_jobs` | the unfinished jobs, why one waits, and for how many seconds a running or waiting job has been in that state |
| `pause_job`, `resume_job` | pause a job, let it go on |
| `stop_job` | **ends a job; unsaved work is lost** |
| `set_cpu_cap` | slow all jobs, as [`loadcap cap`](control.md#only-slow-the-jobs-without-a-limit-on-what-they-ask-for) does; 0 lifts it |

Your agent's own settings decide whether it asks you before a call. The server doesn't start loadcap, and says so when it isn't running. If loadcap
uses [another port](configuration.md#another-port), give the server the variable `LOADCAP_PORT`.

<a id="desktop-apps-and-the-mcp-bundle"></a>**Desktop apps:** use the full path that `command -v loadcap` prints as the command, and `mcp` as its argument. For apps that take MCP
bundles, such as Claude Desktop, [each release](https://github.com/Ibrahem-al/loadcap/releases) has a file `loadcap-mcp-<version>.mcpb`. It holds only the server: loadcap must
be installed too, and `python3`. macOS and Linux.

## On Windows

`loadcap agents install --codex --claude --hooks` works there too. The hook is new and experimental, and queues less than on macOS and Linux. The plugins have no hook there.

- **Claude Code:** commands of both its tools, `PowerShell` and `Bash` (Git Bash). Up to 0.6.1 the hook left `Bash` alone, and
  [some sessions have only that one](https://code.claude.com/docs/en/tools-reference#powershell-tool). After an upgrade run
  `loadcap agents install --claude --hooks` once more; `loadcap doctor` says if it is needed.
- **Codex:** only where its sandbox lets commands reach loadcap (see below), and `loadcap` must be on the `PATH`. Trust the hook under `/hooks`.
- **In Git Bash** the hook reads a line [as on macOS and Linux](#what-it-leaves-alone), with a few more exceptions. It leaves alone what isn't surely the
  same program behind `loadcap run`: a script for `sh` without a `.cmd`, `.bat` or `.exe` of the same name beside it (`./build.sh`), and programs that are only on Git Bash's own `PATH`.
  And for `make` from MSYS2 and for `.cmd` programs such as npm, words that would arrive changed, such as `PREFIX=/usr/local` or `'a&b'`.
- **In PowerShell the lines that agents write around a build:** programs with plain words, joined by `;`, `|`, and in PowerShell 7 `&&`. Also `$env:CI = '1'; ...`, `& .\x.exe`, `...; if ($?) { ... }`,
  `...; exit $LASTEXITCODE`, `2>&1 | Select-Object -Last 20`, and what follows `.venv\Scripts\Activate.ps1`.
  In Windows PowerShell 5.1 the first error line behind `2>&1` then names `loadcap.exe` instead of the program.
- **It leaves alone** `$(...)`, loops, other conditions, functions, `$env:PATH = ...` and `$env:PYTHONPATH = ...`, `| Select-Object -First 5` (that ends the build early), and `--` behind npm before 10.9.
- **From Codex fewer,** since the hook can't tell which shell will run the line: `cd web; npm run build` and, with PowerShell 7, `npm ci && npm run build` are queued,
  `npm ci; npm run build` is not. With something in it that only PowerShell reads, such as `if ($?) { ... }`, it is.

The rules ask both agents to write `loadcap run` themselves, and that has none of these limits except the sandbox. In Windows PowerShell 5.1, a line with `2>&1` then needs
`loadcap run -q --`: without `-q`, Codex sees exit code 1 after a good build.

### Codex's sandbox on Windows

Codex asks at its first start which sandbox to set up. The one that it calls the default is `elevated`, and there nothing queues.

| In Codex's `config.toml` | Can a command reach the queue? |
|---|---|
| `sandbox = "elevated"` or `"mxc"` under `[windows]`, no network access | No. The hook leaves commands alone. `loadcap run` runs them without the queue, and says so |
| the same, with `network_access = true` under `[sandbox_workspace_write]` | Yes |
| `sandbox = "unelevated"` | Yes |
| `sandbox_mode = "danger-full-access"` | Yes |

**The settings with "Yes" give commands more access to your computer or the internet.** Choose them for that, not for loadcap. The hook reads only your own `config.toml`, not a project's
settings or options on the command line. Tried in Codex on Windows (0.180.0, with a stand-in for the model): all but `mxc`, which is read from its source.

## Moved

- <a id="sizes-learned-from-earlier-runs"></a>[Sizes learned from earlier runs](run.md#sizes-learned-from-earlier-runs)
- <a id="usual-sizes"></a>[Usual sizes](run.md#usual-sizes)
- <a id="the-project-file-loadcapjson"></a>[The project file: `.loadcap.json`](run.md#the-project-file-loadcapjson)
- <a id="a-cpu-limit"></a>[A CPU limit](run.md#a-cpu-limit)
- <a id="a-hard-memory-limit"></a>[A hard memory limit](run.md#a-hard-memory-limit)
- <a id="workers-inside-a-command"></a>[Workers inside a command](run.md#workers-inside-a-command)
- <a id="options-of-other-tools"></a>[Options of other tools](run.md#options-of-other-tools)
- <a id="things-only-one-job-may-use---slot"></a>[Things only one job may use: `--slot`](run.md#things-only-one-job-may-use---slot)
- <a id="free-disk-space"></a>[Free disk space](run.md#free-disk-space)
- <a id="giving-up-after-a-while---max-wait"></a>[Giving up after a while: `--max-wait`](run.md#giving-up-after-a-while---max-wait)
- <a id="never-without-the-queue---strict"></a>[Never without the queue: `--strict`](run.md#never-without-the-queue---strict)
- <a id="how-a-run-can-end"></a>[How a run can end](run.md#how-a-run-can-end)
- <a id="choosing-the-numbers"></a>[Choosing the numbers](run.md#sizes)
- <a id="just-mise-task-and-npm-with-a-fallback"></a>[just, mise, Task and npm](run.md#just-mise-and-task)
- <a id="shell-scripts-makefiles-and-npm-scripts"></a>[Shell scripts, Makefiles and npm scripts](run.md#shell-scripts-makefiles-and-npm-scripts)
- <a id="watch-the-queue-loadcap-top"></a>[Watch the queue: `loadcap top`](look.md#watch-the-queue-loadcap-top)
- <a id="look-back-loadcap-report"></a>[Look back: `loadcap report`](look.md#look-back-loadcap-report)
- <a id="one-line-for-a-status-bar-or-prompt-loadcap-status---line"></a>[One line for a status bar: `loadcap status --line`](look.md#one-line-for-a-status-bar-or-prompt-loadcap-status---line)
- <a id="the-queue-for-other-tools-loadcap-status---json"></a>[The queue for other tools: `loadcap status --json`](look.md#the-queue-for-other-tools-loadcap-status---json)
