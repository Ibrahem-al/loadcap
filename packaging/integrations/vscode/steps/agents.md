`loadcap init` starts loadcap at every login. Then it asks whether to set up the coding agents that it finds.

If you say yes, Codex and Claude Code put `loadcap run` in front of heavy commands such as `cargo test`, `next build` and
`pytest`. It names every file that it changes, and `loadcap agents uninstall --all` takes it back.

[Cursor, Copilot CLI, opencode, Cline and others](https://github.com/Ibrahem-al/loadcap#how-agents-use-it) take one more line.
