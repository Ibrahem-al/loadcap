# Several CI runners on one machine

Two or more self-hosted runners on one Mac or Linux server each take a job, and the builds together fill the memory. With
`loadcap run` in front of the heavy step, it starts when it fits; checkout, lint and upload run side by side as before.

**Tried with GitHub's own runner (2.339.1)**, December 2026: two of them on one Mac, and two as systemd services on one Ubuntu 24.04 machine. Their
jobs came from a [local stand-in](https://github.com/ChristopherHX/runner.server) for GitHub's server, not from GitHub. For the other runners our tests do
to real processes what the runners' source code does. [Tell us](https://github.com/Ibrahem-al/loadcap/issues) how it goes.

On that Ubuntu machine with 16 GB and no swap, two builds of 10 GB each at the same moment: without loadcap the kernel killed one of them (in one of
three tries both), and its runner went offline with it. With loadcap the second waited 29 s, and both ended well.

**Try this first:** if every job is heavy, use one runner, or give one runner a label of its own and send the heavy jobs there
(`runs-on: [self-hosted, heavy]`). They then wait before `timeout-minutes` begins to count. [All ways compared, also those without
loadcap](https://ibrahem-al.github.io/loadcap/several-github-runners-one-machine/). loadcap helps when jobs of different
sizes, or from several repositories, should share the machine. On GitHub's hosted runners there is nothing to queue for.

## Set-up

**With GitHub's runner on macOS, Linux or Windows**, [an action](https://github.com/Ibrahem-al/loadcap-action) does this from the workflow: it uses
the loadcap that is there or installs one, and starts the queue so that it outlives the job. By hand:

Install loadcap [as usual](../README.md#install), then once, as the user that the runners run as:

- **macOS:** `loadcap init`. That user has to be logged in, as for GitHub's own runner service.
- **Linux:** `sudo loginctl enable-linger runner`, then `sudo -iu runner loadcap init`, with your user's name for `runner`. The first line keeps
  loadcap running while nobody is logged in, also after a restart of the machine.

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

- **GitHub, with `shell:` or `exec`:** the build ends at once, and a waiting command leaves the queue. The same happens when the runner's service is
  stopped.
- **GitHub, with a plain `run: loadcap run ...`,** or when make, npm or a script starts `loadcap run`: the build can go on, and a waiting
  command can still start, until the runner cleans up at the end of the job.
- **Forgejo, GitLab and Buildkite** signal everything in the step, so the build ends with it, with or without `exec`.

A build that ignores the request to stop is killed: GitHub ends `loadcap run` after 10 seconds, and 5 seconds later the build ends too. It keeps its place in
the queue until then. `loadcap run ... &` goes on until the end of the job.

## What doesn't work

- **Different users for the runners.** Their jobs do wait for each other, and `--max-ram` and `--max-cpu` hold. But Pause and Stop don't reach a job of
  another user: it goes on and is shown as `pausing` or `stopping` until it ends. loadcap doesn't see its memory, and every user sees all jobs. Use one
  user for all runners. If you can't, run `loadcap init` as one of them only. If people work on that
  server too, [give each account a memory limit](https://ibrahem-al.github.io/loadcap/shared-build-server-coding-agents/#limits).
- **Jobs in containers or virtual machines.** They don't reach loadcap on the host by themselves. On Linux a container can be [shown one folder](containers.md)
  (not tried with a runner). [`act`](https://github.com/nektos/act) uses containers too, unless you
  start it with `-P ubuntu-latest=-self-hosted`: then its steps queue (tried on macOS).
- **Runners that don't trust each other.** loadcap has no password.
- **`--ram 12` as a limit.** It only reserves memory. [`--max-ram 12`](run.md#a-hard-memory-limit) holds the build to it. For a runner that is
  a systemd service the kernel does that, if you ran `enable-linger` as above. If the runner's service has a memory or CPU limit itself, or is in a slice
  that has one, loadcap measures the build and ends it: a build that grows very fast can then get past its limit for a moment.
- **A runner that goes offline after "out of memory".** loadcap prevents it only for the steps that go through it. For all others,
  [set `OOMPolicy=continue`](https://ibrahem-al.github.io/loadcap/several-github-runners-one-machine/#oompolicy).
- **Ending what a build leaves running**, such as a Gradle daemon. That is up to the runner's own clean-up.

GitLab (shell executor), Buildkite, Forgejo (`host`), Jenkins and Azure Pipelines agents need the same set-up. How Jenkins and Azure
Pipelines cancel a build was not looked at. On Windows, only GitHub's runner was tried, with [the action](https://github.com/Ibrahem-al/loadcap-action) (version 1.1.0 or newer).
