# loadcap for Claude

When several coding agents start builds and test suites at the same moment, the computer can run out of memory even if each
build fits on its own. With this plugin, Claude starts heavy shell commands through [loadcap](https://github.com/Ibrahem-al/loadcap),
a free command-line tool that gives every job its turn. A build that fits starts at once. One that doesn't waits, and says
what it is waiting for.

The plugin holds instructions for Claude and nothing else: no hook, no script, no server.

## Install

The queue itself is the tool `loadcap`, which you install yourself. It runs on macOS and Linux. Pick one line:

```bash
brew install ibrahem-al/tap/loadcap                        # macOS
pipx install git+https://github.com/Ibrahem-al/loadcap
uv tool install git+https://github.com/Ibrahem-al/loadcap
```

Then start it, now and at every login, with `loadcap init`. Or type `/loadcap:setup` in Claude Code: Claude looks at what is
there, shows you the line that fits, and asks before it starts anything.

In a cloud session there is no other agent to share the computer with, so the plugin is of no use there.

## Three things to try

1. **"Build the web app and run the tests."** Claude runs the build as `loadcap run ... -- npm run build`. If a second agent is
   building at the same time, one of them waits.
2. **"What is running on this machine, and what is waiting?"** Claude answers from `loadcap status`.
3. **"Keep my builds under half of the CPU while I'm on a call."** Claude sets `loadcap cap 50`. `loadcap cap off` lifts it.

## What is in it

- **The skill `loadcap`**: when to put `loadcap run` in front of a command, and how to show, pause, stop and limit jobs. Claude
  uses it by itself when a command is likely to be heavy.
- **The skill `setup`**: runs only when you type `/loadcap:setup`.

Claude decides for each command, so it can miss one. loadcap can also be set up to look at every command; its
[guide for agents](https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md) describes that.

## Privacy

The plugin collects and sends nothing. `loadcap` runs on your own computer: no account and no telemetry. It keeps its list of
jobs in `~/.loadcap`, and you can delete it with `loadcap uninstall --purge`.

## If something doesn't work

- **`loadcap: command not found`**: it isn't installed, or your shell doesn't look in `~/.local/bin`. Until it is found, Claude
  runs commands as usual.
- **A build doesn't wait**: it may simply fit. `loadcap status` shows what runs and what waits. `loadcap start` starts the
  queue if it is stopped.
- **For one task without the queue**: tell Claude so.
- [Questions and bugs](https://github.com/Ibrahem-al/loadcap/issues) ·
  [Report a security problem in private](https://github.com/Ibrahem-al/loadcap/security/advisories/new)
