# loadcap for Kilo

Two Kilo sessions in two worktrees both start a build. Each fits on the computer, together they don't. With this plugin the second
one waits for the first, and then starts by itself.

It looks at each shell command before it runs and puts a build, a test suite or another
[known heavy command](https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md#what-counts-as-heavy) behind
[loadcap](https://github.com/Ibrahem-al/loadcap), a free queue on your own computer: `cargo build` becomes `loadcap run -- cargo build`.
The queue is shared with Claude Code, Codex and your own terminals.

## Install

macOS or Linux. The plugin does nothing without the command `loadcap`, 0.6.0 or newer, which you install yourself:

```bash
brew install ibrahem-al/tap/loadcap                          # macOS
pipx install git+https://github.com/Ibrahem-al/loadcap       # Linux, Python 3.9 or newer
loadcap init                                                 # starts the queue, now and at every login
kilo plugin "git:github.com/Ibrahem-al/loadcap#packaging/kilo-plugin" --global
```

Then start a new session. Tried with the Kilo CLI 7.11.3 on macOS and Linux. Not for the preview of Kilo 2, and on Windows it does nothing.

- **Kilo ends a command after 2 minutes,** waiting included. `export LOADCAP_MAX_WAIT=90` before you start Kilo makes a command give up
  in time and keep its place in the queue.
- A command that one of your permission rules names stays as it is.
- CPU and RAM are estimates, learned from earlier runs. It doesn't make a single build faster.
- If loadcap is missing or stopped, commands run as if the plugin weren't there.

Kilo fetches a new version by itself: at its first start an hour or more after it last looked.

To remove it, delete its line from `plugin` in `~/.config/kilo/opencode.json`. If you used `loadcap hook kilo --write`, you don't need
this plugin: it is the same hook. It has no dependencies, no account and no telemetry; it runs only the `loadcap` command.
