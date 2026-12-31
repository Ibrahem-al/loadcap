# Several CI runners on one machine

Two or more self-hosted runners on one Mac or Linux server each take a job, and the builds together fill the memory. With
`loadcap run` in front of the heavy step, it starts when it fits; checkout, lint and upload run side by side as before.

**Tried with GitHub's own runner (2.339.1) on macOS only**, December 2026: two of them on one Mac, with a
[local stand-in](https://github.com/ChristopherHX/runner.server) for GitHub's server. For Linux and the other runners our tests do to real processes
what the runners' source code does. [Tell us](https://github.com/Ibrahem-al/loadcap/issues) how it goes.

**Try this first:** if every job is heavy, use one runner, or give one runner a label of its own and send the heavy jobs there
(`runs-on: [self-hosted, heavy]`). They then wait before `timeout-minutes` begins to count. loadcap helps when jobs of different
sizes, or from several repositories, should share the machine. On GitHub's hosted runners there is nothing to queue for.

## Set-up

**With GitHub's runner on macOS or Linux**, [an action](https://github.com/Ibrahem-al/loadcap-action) does this from the workflow: it uses
the loadcap that is there or installs one, and starts the queue so that it outlives the job. By hand:

Install loadcap [as usual](../README.md#install), then once, as the user that the runners run as:

- **macOS:** `loadcap init`. That user has to be logged in, as for GitHub's own runner service.
- **Linux:** `sudo loginctl enable-linger runner`, then
  `sudo -iu runner XDG_RUNTIME_DIR=/run/user/$(id -u runner) loadcap init` (with your user's name for `runner`; this line has not been tried).

`loadcap status` shows whether it runs. `loadcap run` in a job doesn't start it. Then give the heavy step a `shell:` line. What the step
runs stays as it is:

```yaml
build:
  runs-on: self-hosted
  timeout-minutes: 60
  steps:
    - uses: actions/checkout@v4
    - shell: loadcap run --strict --max-wait 1800 --cpu 6 --ram 12 --label build -- bash -eo pipefail {0}
      run: |
        make -j6
        make test
```

If a step says `loadcap: not found`: a GitHub runner that runs as a service keeps the `PATH` it was configured with, in the file `.path`
in its folder. Add loadcap's folder there (`dirname "$(command -v loadcap)"` in a terminal shows it) and restart the runner's service.

- **`shell:`** makes `loadcap run` the step's own process, the only one that GitHub's cancel signals reach. `{0}` is the file with the step's
  lines. GitHub allows no `${{ }}` here. For a single command `run: exec loadcap run ... -- make -j6` does the same.
- **`--strict`** fails the step (exit code 69) when loadcap isn't running. Without it the build runs without the queue.
- **`--max-wait 1800`** gives up after 30 minutes in the queue: exit code 75, and the log says what it waited for. Waiting counts for
  `timeout-minutes`, so choose less than that. If the timeout comes first, GitHub cancels the step, and it leaves the queue.

## When a job is cancelled

- **GitHub, with `shell:` or `exec`:** the build ends at once, and a waiting command leaves the queue.
- **GitHub, with a plain `run: loadcap run ...`,** or when make, npm or a script starts `loadcap run`: the build can go on, and a waiting
  command can still start, until the runner cleans up at the end of the job.
- **Forgejo, GitLab and Buildkite** signal everything in the step, so the build ends with it, with or without `exec`.

A build that ignores the request to stop is killed 5 seconds after `loadcap run` has gone. `loadcap run ... &` goes on until the end of the job.

## What doesn't work

- **Different users for the runners.** Their jobs should wait for each other, but loadcap can't stop, pause or slow down
  a job of another user, and every user sees all jobs. Use one user for all runners. (Read in the code, not tried.)
- **Jobs in containers or virtual machines.** They don't reach loadcap on the host by themselves. On Linux a container can be [shown one folder](containers.md)
  (not tried with a runner). [`act`](https://github.com/nektos/act) uses containers too, unless you
  start it with `-P ubuntu-latest=-self-hosted`: then its steps queue (tried on macOS).
- **Runners that don't trust each other.** loadcap has no password.
- **`--ram 12` as a limit.** It only reserves memory. [`--max-ram 12`](run.md#a-hard-memory-limit) holds the build to it.
- **Ending what a build leaves running**, such as a Gradle daemon. That is up to the runner's own clean-up.

GitLab (shell executor), Buildkite, Forgejo (`host`), Jenkins and Azure Pipelines agents need the same set-up. How Jenkins and Azure
Pipelines cancel a build was not looked at, and Windows runners were not tried.
