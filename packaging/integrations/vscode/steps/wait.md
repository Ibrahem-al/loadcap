This is how it looks when one job waits for another:

```text
    loadcap run: queued, number 1 in the queue (waiting for CPU cores ...)
    the second job runs
ok  queue   works: the second job waited 2 s, until the first had ended
```

If Homebrew installs it, it first asks whether you trust the formula. Answer with `y`.

After that the status bar at the bottom says `loadcap idle`.

loadcap is a free program of its own, under the Apache license. It runs only on this computer. `loadcap shutdown` stops it again.
