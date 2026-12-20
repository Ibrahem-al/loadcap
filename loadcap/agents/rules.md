## Heavy commands go through loadcap

This machine runs loadcap, a local compute governor (`http://127.0.0.1:7777`). Several agents and long
jobs share the machine; loadcap hands out CPU/RAM so they don't push it into swap.

- Run any command likely to use more than 2 CPU cores, more than 2 GB of RAM, a GPU, or more than a
  minute through it: builds (`next build`, `vite build`, `cargo build`, `xcodebuild`, `gradle`), test
  suites, Playwright or browser loops, renders, `ffmpeg`, data processing, training.
  ```bash
  loadcap run --cpu <cores> --ram <gb> --label "<what this is>" -- <command...>
  ```
  `loadcap run -- <command>` with no flags leases per-command sizes for well-known commands
  (builds and test suites; see `COMMAND_DEFAULTS` in `loadcap/cli.py`), and 2 cores and 2 GB for
  anything else. A parallelism flag in the command itself (`pytest -n 4`, `make -j4`) sets the
  CPU size. Estimate high rather than low.
  It waits while the machine is full, runs the command in its own process group, keeps its exit code,
  and releases the lease when the command ends.
- If the user asks to slow things down ("keep CPU under 30%", "quiet fans"), use
  `loadcap cap 30` / `loadcap cap off` or `loadcap fan quiet|balanced|full`. Do not write your own
  throttling script.
- `loadcap status` shows the machine and every job; `loadcap pause|resume|stop|cancel <job_id>` controls one.
- When you start subagents that may run builds, tests, browsers or training, pass these rules on.
- If the coordinator cannot start, `loadcap run` runs the command directly; carry on. If the `loadcap`
  command itself is missing (command not found), run the command without it.
