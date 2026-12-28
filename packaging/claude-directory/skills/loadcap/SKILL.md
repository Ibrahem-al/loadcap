---
name: loadcap
description: "Use before starting a heavy shell command on this computer (a build, a parallel test run, a render, an encode, data processing, or anything likely to take more than a minute, 2 CPU cores or 2 GB of RAM), and when the person asks what is running or waiting, or wants such jobs paused, stopped or slowed down. Starts the command with the command-line tool loadcap, which queues it while the computer is full. Needs loadcap installed."
---

# loadcap

`loadcap` is a command-line tool on this computer. It hands out CPU and RAM to heavy jobs, and lets a job wait while the
computer is full, also when the other jobs come from other agents or terminals.

## Start a heavy command

Put `loadcap run` in front of it:

```bash
loadcap run -- npm run build
loadcap run --cpu 4 --ram 6 --label "web build" -- npm run build
```

- Without `--cpu` and `--ram`, loadcap takes the size it learned from earlier runs, or a usual size. Give them when you know
  better: cores, and GB of RAM at the peak.
- `--label` is the name that the person sees in the list. Never put a secret in it.
- The command keeps its output and its exit code. While it waits, `loadcap run` says for what. Waiting is not an error: don't
  start the command a second time, and don't go around the queue. If your shell tool has a time limit, run it in the background.
- Leave quick commands alone, and servers that stay up, such as a dev server.

If `loadcap` isn't installed, run the command as usual. You can mention once that `/loadcap:setup` helps to set it up. Don't
install it yourself. If the person wants a command without the queue, do that.

## Show and steer jobs

| The person wants | Run |
|---|---|
| to see what runs and what waits | `loadcap status` |
| to pause a job, and go on with it later | `loadcap pause JOB`, `loadcap resume JOB` |
| to end a job | `loadcap stop JOB` |
| builds to use at most half of the CPU | `loadcap cap 50`, and `loadcap cap off` to lift it |

`JOB` is the id from `loadcap status`. Pause, stop or limit jobs only when the person asks for it: they may belong to another
agent.
