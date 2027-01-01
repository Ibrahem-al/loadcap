# loadcap plugin for Claude Code and Codex

When several coding agents start builds and test suites at the same moment, the computer can run out of memory even if
each build fits on its own. With this plugin, heavy shell commands wait for their turn. A build that fits starts at
once. One that doesn't is queued and says what it is waiting for.

## Install

The plugin needs the free command-line tool [loadcap](https://github.com/Ibrahem-al/loadcap) on macOS or Linux. If you have
the plugin already, type `/loadcap:setup` in Claude Code or `$loadcap:setup` in Codex: the agent looks what is there, tells you which
line to run, starts loadcap if you say yes, and shows that the queue works. Or do it without the agent, with one of the first three
lines (`brew` is for macOS) and then the last, which starts the coordinator, now and at login:

```bash
brew install ibrahem-al/tap/loadcap
pipx install git+https://github.com/Ibrahem-al/loadcap
uv tool install git+https://github.com/Ibrahem-al/loadcap
loadcap init
```

If `brew`, `pipx` and `uv` are all missing: [one line that gets uv too](https://github.com/Ibrahem-al/loadcap#install).

To add the plugin in Claude Code, in a shell:

```bash
claude plugin install loadcap --marketplace Ibrahem-al/loadcap
```

For Codex:

```bash
codex plugin marketplace add Ibrahem-al/loadcap
codex plugin add loadcap@loadcap
```

Codex asks you to review the hook at its next start. Trust it there or in `/hooks`. Without loadcap, or while its
coordinator can't be reached or started, your commands run as usual.

## Three things to try

1. **"Build the web app and run the tests."** If `npm run build` starts a real build, Claude runs it as
   `loadcap run ... -- npm run build`. With a second agent building at the same time, one of them waits.
2. **"What is running on this machine, and what is waiting?"** Claude uses the skill and answers from `loadcap status`.
3. **"Keep my builds under half of the CPU while I'm on a call."** Claude sets `loadcap cap 50 --jobs-only`. `loadcap cap off` lifts it.

## What it runs on your computer

- **One hook** before shell commands, `hooks/pre_tool_use.py`. It uses only Python's standard library. It looks at the
  command, and at `package.json`, `deno.json` or `composer.json` when the command is a script such as `npm run build`. It puts
  `loadcap run` in front of commands it knows to be heavy, such as `cargo build`, `next build`, `npm test`, `pytest` or `docker build`. Everything else stays as it is.
- **One hint** from the same hook while loadcap is not installed: when a heavy command runs, it tells you how to install it.
  You see it once per session and three times in all, and it isn't sent to the model. For each hint the hook puts an empty file in the
  plugin's own data folder.
- **Five more lines**: while the queue is busy, what a command waits for; once, how to see that in the status line while it waits; once per project, that a permission rule of yours keeps a build out of the queue, or that the hook
  can't tell whether you answer Claude Code's questions in this app; once per session, that loadcap
  wasn't running. `LOADCAP_HOOK=quiet` turns all of these off.
- **One command for you** in Claude Code 2.1.287 or newer, `/loadcap-queue` (`hooks/pane`): a pane beside the chat with what builds, what waits and why, and
  what agents left running. While it is open, it runs `loadcap status --json` every 3 seconds, or every 15 when there are no jobs, and `loadcap leftovers --json` about once a
  minute. It changes nothing, and Claude doesn't see it.
- **It starts loadcap** when it isn't running and a heavy command comes, unless you stopped it with `loadcap shutdown`.
- **Two skills.** `loadcap` explains to the agent when and how to use `loadcap run`. `setup` runs only when you type it. It
  shows you one of the install lines above, which gets loadcap from GitHub and the Python packages it needs from PyPI, and
  leaves running it to you. After your yes it runs `loadcap init`, then `loadcap doctor`.

Gemini CLI has its own package of the same hook: `gemini-extension.json` and `hooks/` in the root of the repository. Qwen Code
reads `qwen-extension.json` there: it skips Gemini CLI's hook, whose event it doesn't know.

The hook never blocks a command and never approves one. Claude Code shows you the changed command in its permission
prompt. If one of your own permission rules names a command, the hook leaves that command alone. It reads those rules from the
settings files, and from Claude Code's options.

## Privacy

The plugin talks only to the loadcap coordinator on your own computer, at `127.0.0.1`. There is no account and no
telemetry. loadcap keeps its list of jobs, with their command lines and folders, in `~/.loadcap` on your computer.

## Turn it off, get help

- For one command: `LOADCAP_HOOK=off cargo build`. For a session, hint included: start the agent with `LOADCAP_HOOK=off`, Codex
  with `LOADCAP_HOOK=off codex --no-daemon`. For good: `codex plugin remove loadcap@loadcap` or `claude plugin uninstall loadcap@loadcap` in a shell. loadcap itself stays installed.
- A build doesn't wait? Run `loadcap status`. After `loadcap shutdown` the hook does nothing, until
  `loadcap start`.
- [What the hook recognises and what it leaves alone](https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md)
- [Questions and bugs](https://github.com/Ibrahem-al/loadcap/issues) ·
  [Report a security problem in private](https://github.com/Ibrahem-al/loadcap/security/advisories/new)
