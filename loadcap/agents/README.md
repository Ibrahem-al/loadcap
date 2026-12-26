# loadcap plugin for Codex and Claude Code

Several coding agents on one machine start builds and test suites at the same moment and push it into
swap. With this plugin, heavy shell commands (`next build`, `cargo test`, `pytest -n 8`, `docker build`,
`ffmpeg`, ...) run through `loadcap run`, which leases CPU and RAM from a coordinator on `127.0.0.1` and
waits its turn while the machine is full.

Install loadcap first; without it, or while its coordinator is stopped, the plugin does nothing:

```bash
pipx install git+https://github.com/Ibrahem-al/loadcap
loadcap init
```

The plugin contains one `PreToolUse` hook (`hooks/pre_tool_use.py`, Python standard library only) and the
loadcap skill. The hook runs on your machine, sends nothing anywhere except a settings request to the local
coordinator, and never blocks a command. Codex asks you to review the hook at its next start; trust it there or in `/hooks`.

What it recognises, what it leaves alone and how sandboxes affect it:
[docs/agent-integration.md](https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md).
