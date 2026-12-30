## Heavy commands go through loadcap

This machine runs loadcap, a local compute governor (`http://127.0.0.1:7777`). Several agents and long
jobs share the machine; loadcap hands out CPU/RAM so they don't push it into swap.

- Run any command likely to use more than 2 CPU cores, more than 2 GB of RAM, a GPU, or more than a
  minute through it: builds (`next build`, `vite build`, `cargo build`, `xcodebuild`, `gradle`), test
  suites (`vitest`, `jest` and `pytest` too), `tsc`, Playwright or browser loops, renders, `ffmpeg`, data processing, training.
  ```bash
  loadcap run --cpu <cores> --approx-ram <gb> --label "<what this is>" -- <command...>
  ```
  `--approx-ram` is your guess for the first run: later runs use what the command needed before, and loadcap cuts a guess to
  what can fit. Use `--ram` only for a number the user gave you: it is fixed, and a command that asks for more memory than
  other programs leave free waits until somebody closes them. Without both options loadcap chooses the size itself.
  It waits while the machine is full, runs the command in its own process group, keeps its exit code,
  and releases the lease when the command ends.
- If the user asks to slow things down ("keep CPU under 30%", "quiet fans"), use
  `loadcap cap 30` / `loadcap cap off` or `loadcap fan quiet|balanced|full`. Do not write your own
  throttling script.
- While `loadcap run` says "queued", your command hasn't started. Leave it running and wait. If it exits with code 75, it gave
  up waiting and never ran: run the same command from the same folder again to keep its place in the queue.
- `loadcap status` shows the machine and the jobs that run or wait; `loadcap pause|resume|stop|cancel <job_id>` controls one.
- When you start subagents that may run builds, tests, browsers or training, pass these rules on.
- If the coordinator cannot start, `loadcap run` runs the command directly; carry on. If the `loadcap`
  command itself is missing (command not found), run the command without it.
