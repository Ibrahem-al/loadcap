---
name: loadcap
description: "Read this before running a build or a test suite in the shell (npm run build, npm test, vite build, cargo build, pytest, go test, docker build, xcodebuild), or a render, an encode or another heavy job. On this computer they are started through the queue of the command-line tool loadcap, so that they don't overload it together with other agents' jobs. Also for questions about what is running or waiting, and to pause, stop or slow down such jobs. Needs loadcap installed."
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
