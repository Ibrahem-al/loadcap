# You already have a script for this

Many people whose agents build at the same time wrote a small script against it: a lock file, two slots, a wait for free memory. If all your
builds are about the same size and one or two at a time is fine, keep it. loadcap adds up cores and memory, so two small test
runs go side by side and a large build waits, and it remembers how much each command used.

## Keep the name, change the inside

Your agents, their rules and your Makefiles already call your script. Leave its name and let it hand the command to loadcap, here as `heavy`
(macOS and Linux):

```sh
#!/bin/sh
# heavy <command>: one queue for everything heavy on this computer, through loadcap.
# On a CI runner, and where loadcap isn't installed, the command runs directly.
[ $# -gt 0 ] || { echo "usage: heavy <command>" >&2; exit 2; }
if [ -n "$CI" ] || ! command -v loadcap >/dev/null; then exec "$@"; fi
exec loadcap run -- "$@"
```

It returns the command's exit code. `heavy` inside `heavy` runs in the place that the outer one has, so it can't wait for itself.
People who share the project need no loadcap.

Have you got a hook of your own that refuses builds outside the script? Remove it before you
[connect your agents](agent-integration.md): loadcap's hook doesn't refuse, it puts `loadcap run` in front.

## What such scripts do, and how loadcap does it

| Your script | With loadcap |
|---|---|
| one at a time, or two | not needed: it counts cores and memory. If you want it: `loadcap limits --jobs 2` |
| one lock for a simulator, a port or a test database | [`--slot simulator`](run.md#things-only-one-job-may-use---slot) |
| gives up waiting after a while | [`--max-wait 90`](run.md#giving-up-after-a-while---max-wait): exit code 75, never started |
| ends a command that hangs | [`--max-time 40m`](run.md#a-time-limit), or `"job_max_minutes": 40` for every job, also those of your agents. The 40 minutes begin when the command starts, not while it waits. Exit code 124, and the place is free again |
| ends a command that takes too much memory | [`--max-ram 8`](run.md#a-hard-memory-limit): exit code 122 |
| waits while the load average is high | [`loadcap limits --start-below 70`](run.md#while-other-programs-keep-the-computer-busy): counts what other programs use, without loadcap's own jobs |
| `nice` | [`"job_nice": 10`](configuration.md#low-priority-for-every-run-job_nice), for every job |
| a benchmark alone on the machine | [`--cpu all`](run.md#alone) |
| says who holds the lock | the message while waiting, `loadcap status` and `loadcap top` |
| clears a lock left by a killed process | not needed: [the place goes back by itself](architecture.md#when-loadcap-run-is-killed) |
| refuses to run without the lock | [`--strict`](run.md#never-without-the-queue---strict): exit code 69 |

## What your script may do better

- **It says no.** Some hooks refuse the whole test suite and tell the agent to run one file. loadcap only makes it wait.
- **It lets a quick check pass a large build that waits.** In loadcap only a test or check whose last runs [took under 10 seconds](agent-integration.md#what-counts-as-heavy)
  starts at once. Any other small job behind a large waiting one waits too, unless it has a [higher priority](run.md#who-goes-first).
- **It needs nothing in the background.** loadcap keeps a Python program running, about 70 MB.

If one of these keeps you with your script, [tell us](https://github.com/Ibrahem-al/loadcap/issues/new/choose).
