# loadcap plugin for Claude Code and Codex

When several coding agents start builds and test suites at the same moment, the computer can run out of memory even if
each build fits on its own. With this plugin, heavy shell commands wait for their turn. A build that fits starts at
once. One that doesn't is queued and says what it is waiting for.

## Install

The plugin needs the free command-line tool [loadcap](https://github.com/Ibrahem-al/loadcap) on macOS or Linux. Install
it first, with Homebrew or with pipx:

```bash
brew install ibrahem-al/tap/loadcap        # macOS
pipx install git+https://github.com/Ibrahem-al/loadcap
loadcap init                               # starts the coordinator, now and at login
```

Then add the plugin. In Claude Code:

```bash
/plugin install loadcap --marketplace Ibrahem-al/loadcap
```

For Codex, in a shell:

```bash
codex plugin marketplace add Ibrahem-al/loadcap
codex plugin add loadcap@loadcap
```

Codex asks you to review the hook at its next start. Trust it there or in `/hooks`. Without loadcap, or while its
coordinator is stopped, the plugin does nothing and your commands run as usual.

## Three things to try

1. **"Build the web app and run the tests."** If `npm run build` starts a real build, Claude runs it as
   `loadcap run ... -- npm run build`. With a second agent building at the same time, one of them waits.
2. **"What is running on this machine, and what is waiting?"** Claude uses the skill and answers from `loadcap status`.
3. **"Keep my builds under half of the CPU while I'm on a call."** Claude sets `loadcap cap 50`. `loadcap cap off` lifts it.

## What it runs on your computer

- **One hook** before shell commands, `hooks/pre_tool_use.py`. It uses only Python's standard library. It looks at the
  command, and at `package.json` when the command is a script such as `npm run build`. It puts `loadcap run` in front of
  commands it knows to be heavy, such as `cargo build`, `next build`, `pytest -n 8` or `docker build`. Everything else stays as it is.
- **One skill** that explains to the agent when and how to use `loadcap run`.

The hook never blocks a command and never approves one. Claude Code shows you the changed command in its permission
prompt. If one of your own permission rules names a command, the hook leaves that command alone. It reads those rules from the
settings files only, so it can't see rules given with `--allowedTools` or `--disallowedTools`.

## Privacy

The plugin talks only to the loadcap coordinator on your own computer, at `127.0.0.1`. There is no account and no
telemetry. loadcap keeps its list of jobs in `~/.loadcap` on your computer.

## Turn it off, get help

- For one command: `LOADCAP_HOOK=off cargo build`. For good: `/plugin uninstall loadcap@loadcap`.
- A build doesn't wait? Run `loadcap status`. The hook does nothing while the coordinator is stopped, and
  `loadcap start` starts it.
- [What the hook recognises and what it leaves alone](https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md)
- [Questions and bugs](https://github.com/Ibrahem-al/loadcap/issues) ·
  [Report a security problem in private](https://github.com/Ibrahem-al/loadcap/security/advisories/new)
