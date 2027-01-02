# loadcap FAQ and troubleshooting

- **Trouble:** [command not found](#loadcap-command-not-found) · [old version after upgrading](#the-version-did-not-change-after-an-upgrade) · [go back](#how-do-i-go-back-to-an-earlier-version) · [it does not start](#it-does-not-start-or-loadcap-run-says-coordinator-unavailable) ·
  [my agent's builds don't show up](#my-agents-builds-dont-show-up-in-the-queue) · [why did it wait](#why-did-my-command-wait) ·
  [refused](#why-was-my-command-refused) · [exit code 122, 75 or 69](#my-command-ended-with-exit-code-122-75-or-69-why)
- **What it does to my computer:** [other programs](#does-loadcap-throttle-applications-it-did-not-launch) · [time it adds](#how-much-time-does-it-add-to-a-command) · [telemetry](#does-it-send-telemetry) ·
  [what it stores](#what-does-it-store-about-my-commands) · [limits and agents](#can-an-agent-change-my-limits) · [a crash](#what-happens-if-the-coordinator-crashes) · [sleep](#what-happens-to-my-job-when-the-laptop-sleeps)
- **Where it runs:** [Linux](#does-it-run-on-linux) · [Windows](#does-it-run-on-windows) · [CI runners](#can-several-ci-runners-on-one-machine-share-it) ·
  [several people](#can-several-people-use-loadcap-on-one-mac-or-server)
- **Is it for me:** [a lock file, `make -j4`, containers and others](#why-not-make--j4-nice-systemd-run-gnu-parallel-or-a-semaphore) ·
  [sharing cores while builds run](#do-running-builds-share-the-cores-among-themselves) ·
  [can I trust the hook](#can-i-trust-the-hook) · [who makes it, and with AI?](#who-makes-it-and-is-it-written-by-ai)

## Trouble

### `loadcap: command not found`

In PowerShell: `The term 'loadcap' is not recognized ...`

- **Installed with pipx or uv:** run `pipx ensurepath` or `uv tool update-shell`, then open a new terminal.
- **Installed from a clone:** run `source .venv/bin/activate` in its folder, in every new terminal. On Windows call `.venv\Scripts\loadcap.exe`.
- **uv or pipx says that Git isn't found:** install Git, or write `https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz` instead of `git+https://github.com/Ibrahem-al/loadcap`.
- **pipx says "requires a different Python":** loadcap needs 3.9 or newer. Name one with `pipx install --python python3.12 ...`, or let
  `uv tool install --python 3.12 git+https://github.com/Ibrahem-al/loadcap` fetch it.
- **Only the agent can't find it:** start the agent from a terminal where `loadcap --version` works.

### The version did not change after an upgrade

Run `loadcap --version` first. If the command and the coordinator are both old, `loadcap doctor` can report that they agree.

- In Bash or zsh, run `type -a loadcap`. If it lists several copies, check the one you upgraded by its full path,
  for example `"$HOME/.local/bin/loadcap" --version`. If that is the right one, put its directory first for this terminal
  with `export PATH="$HOME/.local/bin:$PATH"`, using the directory you checked. Confirm with `command -v loadcap`.
- On Windows, `where.exe loadcap` lists the copies. The first one counts.
- If you installed a Git tag such as `@v0.4.0`, pipx and uv keep that version when you ask them to upgrade.
  To follow the default branch, use the command for your installer.
  To pin a newer release instead, add its tag at the end of the URL, for example `@v0.8.1`.

  - pipx — `pipx install --force git+https://github.com/Ibrahem-al/loadcap`
  - uv — `uv tool install --force git+https://github.com/Ibrahem-al/loadcap`

Check `loadcap --version` again. Then run `loadcap doctor` and follow its instructions.

### How do I go back to an earlier version?

Your history, learned sizes and older settings stay, and running commands go on. An earlier version lacks later security repairs
([changelog](../CHANGELOG.md)). Best do it while no command waits (`loadcap status`): after a minute without loadcap, waiting commands start
without the queue, and one with `--slot` (with Homebrew also `--max-ram`) isn't started (exit code 69).

**From 0.8.1 to 0.8.0:** the same four lines as below, with `@v0.8.0`. It lacks the security repairs of 0.8.1 and names `relay_url` in `config.json` as unknown.

**From 0.8.0 to 0.7.1** on macOS or Linux. With Homebrew, run `brew uninstall loadcap` before the second line:

```bash
loadcap shutdown
pipx install --force git+https://github.com/Ibrahem-al/loadcap@v0.7.1       # or: uv tool install --force ... with the same address
loadcap init
loadcap doctor
```

0.7.1 lacks the security repairs of 0.8.0. It doesn't know these, and 0.8.0 finds them again: `loadcap limits --start-below`, and `job_max_minutes` in `config.json`
(`loadcap run` names it as unknown, and runs without a time limit). A script with `loadcap run --max-time` ends with exit code 2 there. The hooks for Crush and Pi no longer queue anything; the others do.

**From 0.6.0 to 0.5.1** on macOS or Linux:

1. While 0.6.0 is still installed, take out what 0.5.1 can't change, then stop loadcap:

   ```bash
   loadcap agents uninstall --all
   loadcap shims remove
   loadcap shutdown
   ```

2. Install 0.5.1: `pipx install --force git+https://github.com/Ibrahem-al/loadcap@v0.5.1` or
   `uv tool install --force git+https://github.com/Ibrahem-al/loadcap@v0.5.1`. With Homebrew, first `brew uninstall loadcap`.
3. Run `loadcap init`, then `loadcap doctor` and the lines it names. Start new agent sessions.

0.5.1 doesn't know these, and 0.6.0 finds them again: limits by situation, `--jobs-only` (also the live part of `loadcap limits 50%`), `--keep-disk`,
`.loadcap.json`, and in `config.json` `limits_locked` and `job_max_cpu_cores` (`loadcap run` names both as unknown). A script with `loadcap run --slot`, `--disk` or `--max-cpu` ends with exit code 2 there.
A hook from `loadcap hook NAME --write` no longer queues anything.

Already back, without step 1? 0.5.1 doesn't replace 0.6.0's skill for Claude Code, which names commands it doesn't have. Delete the folder
`~/.claude/skills/loadcap`, then run `loadcap agents install --claude --hooks`.

### It does not start, or `loadcap run` says "coordinator unavailable"

The command then ran without the queue. With `--strict` it isn't started (exit code 69). Run `loadcap start` in a terminal to see the reason:

| Message | What to do |
|---|---|
| `port 7777 is in use by something that is not a loadcap coordinator` | Stop that program, or put `export LOADCAP_PORT=7778 LOADCAP_HOME=~/.loadcap-7778` in your shell profile ([both](configuration.md#another-port)). On Windows type the two `setx` lines of the message, then open a new terminal. That loadcap doesn't start at login and has no fan limit. |
| `LOADCAP_PORT=... needs its own data folder` | The same. |
| `cannot write to loadcap's data folder` | Check free disk space and whether you can write to the folder named in the message. If running loadcap with `sudo` left your `~/.loadcap` owned by root, run `sudo chown -R "$USER" ~/.loadcap`. |
| `cannot be started from inside this agent's sandbox` | Start it in a terminal, or once for good with `loadcap init`. Then [the sandbox can queue](agent-integration.md#codex-and-its-sandbox). |
| `none is started from a ... job` | A CI runner would end it with the job. [Set it up once](ci-runners.md#set-up). |
| `it stopped right after starting: ...` | The text behind it is the reason. The log is `~/.loadcap/logs/coordinator.log`. |

### My agent's builds don't show up in the queue

Run `loadcap doctor`. It tries the queue and the hooks of Codex, Claude Code and Gemini CLI, and says what is missing. The usual reasons:

- Codex skips the hook until you trust it, without a message.
- The session was open before you installed the rules or the hook.
- On Windows, the hook is from 0.6.1 or older and [leaves Claude Code's commands in Git Bash alone](agent-integration.md#on-windows), or the line isn't a simple one.
- One of your permission rules [names the command](agent-integration.md#a-rule-that-keeps-a-command-out).
- The hook [doesn't know the command](agent-integration.md#what-counts-as-heavy).

For other agents, see [Works with](works-with.md).

### Why did my command wait?

The command prints its place in the queue, what it needs and which jobs hold it up about every 30 seconds.
`loadcap status` shows its place and why it waits, `loadcap top --once` also the sizes and the jobs holding it up.
If no loadcap job runs and it waits for memory, other programs hold that: close some. Use a smaller `--ram` only if your estimate was too high.
Ctrl-C leaves the queue.

### Why was my command refused?

It asks for more cores or memory than this computer or one of your limits allows, so it could never start. The exit code is 1.
`loadcap limits` shows what may be asked for. Under a rule such as `when active` a job waits instead.

<a id="my-command-ended-with-exit-code-143-137-122-75-or-69-why"></a>

### My command ended with exit code 122, 75 or 69. Why?

- **122:** it went over its memory limit (`--max-ram`).
- **124:** it still ran at the end of its [time limit](run.md#a-time-limit) (`--max-time`). `timeout` returns the same number.
- **75:** it gave up waiting (`--max-wait`) and never started.
- **69:** it was not started, because the queue or a limit you asked for wasn't available.
- **143, 137:** the memory guard or `loadcap stop` ended it. Without a message from loadcap it was something else, often the system, [because memory ran out](https://ibrahem-al.github.io/loadcap/exit-code-137-killed/).

The message on stderr has the details. [All the ways a run can end](run.md#how-a-run-can-end)

### Why is my fan still loud after `loadcap fan quiet`?

loadcap can't set the fans. It slows its jobs once the fastest fan has been above 2,000 RPM for six seconds (or 300 RPM above its slowest speed, if
that is more). After a minute at the slowest speed it also pauses them, one by one. Other programs can still keep the computer busy. The line `Fan limit` in `loadcap status` says what the limit does now.

If it says `no fan readings`, the limit does nothing. On a Mac, install the Xcode Command Line Tools and run
`loadcap init` again. For Linux [see below](#does-it-run-on-linux). `loadcap cap 30 --jobs-only` works without readings.

### Which tools need something special behind `loadcap run`?

- **`php artisan test`** in a terminal fails with "Failed to open stream: Device not configured", because a job has no terminal of its own. Add `--without-tty`.
- **Composer** ends a script's command after 300 seconds, and `timeout` after its own time; waiting would count. Put loadcap outside:
  `loadcap run -- composer test`, `loadcap run -- timeout 300 npm test`. (Not in PowerShell and cmd: Windows' own `timeout` only waits.)
  A pause counts for Composer too: `COMPOSER_PROCESS_TIMEOUT=0 loadcap run -- composer test` runs without that limit.
- **tmux:** put loadcap inside, `tmux new -d 'loadcap run -- npm test'`. The other way round the command runs without a place in the queue.

### What do Pause, Stop and Cancel reach?

The command and everything it has started. They don't reach:

- **Work in a daemon or server**, such as Docker, Podman, Bazel, a Gradle daemon or sbt server that was there before, or a database. It goes on, and
  `loadcap pause` says so. A build with Docker or `mvnd` may fail after a pause, because the daemon misses its client.
- **A container that ignores the signal.** Start it with `docker run --init --rm`, and look with `docker ps` after a cancel.
- **The .NET compile server**, which other builds use. `dotnet build-server shutdown` ends it.

A paused job's time limits run on, so a test may fail afterwards. A paused database migration keeps its locks.

## What it does to my computer

### Does loadcap throttle applications it did not launch?

Only on macOS, and only busy commands of coding agents. While `loadcap cap 40` or a fan limit slows jobs, commands that Claude Code, Codex, Gemini CLI or
Antigravity have started go to background priority, and back afterwards. `loadcap cap 40 --jobs-only` doesn't do that. To turn it off for good:

```bash
curl -X PUT http://127.0.0.1:7777/settings -H 'Content-Type: application/json' -d '{"throttle_agent_children": false}'
```

A second setting, [`throttle_agent_duty`](configuration.md#settings), also pauses such commands for moments, and is off unless you turn it on.
loadcap ends a program outside the queue only with [`loadcap leftovers --stop`](look.md#what-agents-left-running-loadcap-leftovers), after a question
(none with `--yes`).

### How much time does it add to a command?

Measured on one Mac with 18 cores, with 0.8.0 on 31 December 2026 (medians of `true`, which itself takes 2 ms):

| | Adds about |
|---|---|
| `loadcap run -- <command>`, when there is room at once | 53 ms, 10 of them to start Python |
| the same while loadcap isn't running, so that it is started first | 350 ms |
| the hook, before every command of Claude Code or Codex, also a light one such as `ls` | 20 ms |
| the hook, before a command that it puts into the queue | 25 ms, and then `loadcap run` |

On a busy computer it can be two or three times as much. Linux and Windows were not measured. The hook leaves light commands out of the queue,
and for a command that takes a moment you don't need `loadcap run` either.

### Does it need root?

No. It runs as you, and can only signal your own processes.

### Does it send telemetry?

No. The coordinator contacts other computers only if you set up a [relay](relay.md) of your own, or run jobs on Kaggle (through the `kaggle` command).
The dashboard loads nothing from other sites.

So we don't know that you use loadcap, or what for, unless you [tell us](https://github.com/Ibrahem-al/loadcap/discussions/103).

### What does it store about my commands?

For each `loadcap run` the whole command line, its folder, the label, when it ran, how long and how it ended, in `~/.loadcap/state.db`. It stays
there until you delete it. Environment variables are not stored, and output only of a job that [Resume started again](configuration.md#relaunch-allow_relaunch).

- **Who can read it:** the folder is closed to other users of the computer, but the API has no password: while loadcap runs, any program on the
  computer can ask it, also one of another user.
- **Passwords and tokens** belong in an environment variable or a file, not in the command. In the label that loadcap makes of a command
  those in a usual shape are replaced by `[secret]`. That is no guarantee (it doesn't know `mysql -pPASSWORD`), and the stored command line keeps them.
- **To erase the history:** `loadcap shutdown`, then `rm ~/.loadcap/state.db*`, then `loadcap start`. Your limits and learned sizes go too.
  Output of jobs that Resume started is in `~/.loadcap/logs`.

### Can an agent change my limits?

Yes, any program on your computer can run `loadcap limits --cpu off`. Put `"limits_locked": true` in `~/.loadcap/config.json` and
restart loadcap: then limits can only be made stricter. An agent that may write to that file can still undo it.
[Details](configuration.md#lock-your-limits-limits_locked)

### Is the API safe to expose on my network?

No. It has no password, and any program that reaches it can stop your jobs. It listens on `127.0.0.1` only and refuses requests from
web pages. Don't put a proxy in front that lets others in.

### What happens if the coordinator crashes?

- **Running jobs go on.** Paused ones run too, until loadcap is back and pauses them again.
- **Waiting commands** keep their place if the coordinator is back within about a minute. Otherwise they run without the queue, or not at
  all with [`--strict`](run.md#never-without-the-queue---strict).
- **To restart it:** the service of `loadcap init` does it by itself on macOS and Linux. Otherwise run `loadcap start`, or the next `loadcap run` starts it.
- **What ended meanwhile** is in the history once it is back. From an agent's sandbox it may say "Result unknown": check the output.
  loadcap doesn't run such a command again.

A damaged database is kept as `state.db.damaged-<date>` and loadcap begins with a new one, so set your limits again.

### What happens to my job when the laptop sleeps?

On a Mac with the helpers of `loadcap init`, and on Linux with systemd, running jobs are paused before sleep and go on afterwards. Jobs you
paused stay paused. A training gets about 20 seconds to save first. Linux allows only 5; for more, set `InhibitDelayMaxSec=25` under
`[Login]` in `/etc/systemd/logind.conf.d/loadcap.conf` and restart the computer.

To keep the computer awake: `loadcap awake -- <command>` while a command runs, or `loadcap awake -m 90` for 90 minutes. You can also write `-m 90m` or `-m 1.5h`. `loadcap awake --off` ends it.
On macOS and Windows a command of `loadcap run` does that by itself, from its start to its end (not one that runs without the coordinator).

It only stops the sleep that comes when nobody uses the computer. The screen may still go dark. A closed lid, the power button, Sleep in the
menu or an empty battery still send it to sleep. On Windows, many newer laptops (those with Modern Standby) also sleep on battery: [at the latest 5 minutes after the time in your
power settings](https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-powersetrequest#remarks). Plug them in for a long build.
In Windows, `powercfg /requests` in a terminal opened as administrator shows `loadcap run` or `loadcap awake` under SYSTEM while it holds.
There, a `loadcap awake -m 90` that an agent, a CI job or a `loadcap run` starts may end together with it. It says so then.

### How do I stop loadcap from starting at login?

`loadcap uninstall` removes the login service and stops loadcap. History, settings and your agents' rules stay. `loadcap init` brings it
back. Without the service, `loadcap run` starts loadcap when it is needed, and `loadcap shutdown` stops it.

**You removed the package first?** Then the login service and your agents' rules are still there. Install loadcap again and take
[all the steps](../README.md#uninstall) in their order.

## Where it runs

### Does it run on Linux?

Yes: the queue, limits, pause, the memory guard, the dashboard and a systemd user service. Our tests run on GitHub's Ubuntu machines.
On 31 December 2026 we installed loadcap 0.7.1 (some of the pipx trials: the code just after it) on new x86-64 systems as a new user.
There one job waited for another, we paused, limited and stopped jobs, ran Claude Code's hook, and removed it all again:

| | [One line with `curl`](../README.md#install) | pipx | Start at login | `--max-ram` is held by |
|---|---|---|---|---|
| Debian 13, Ubuntu 24.04 and 26.04, Fedora 45, Arch | works | works | yes | the kernel |
| openSUSE Leap 16.1 and Tumbleweed | works | works | yes | loadcap; [the kernel, if you allow it](#opensuse) |
| Alpine 3.25 (musl) | works | works; `pipx ensurepath` needs `apk add bash` | no systemd | loadcap |
| NixOS 26.11 | no: NixOS doesn't start uv's program. [Use Nix](#nixos-and-nix) | not tried | yes | the kernel |

NixOS was a virtual machine, the others were containers, those for pipx without systemd (so loadcap held the limit there). A minimal image may lack `curl`, and Tumbleweed's lacks `awk`, which uv's installer needs too.
The hook ran in the real Claude Code with canned answers instead of a model; on NixOS we called it by hand. Earlier in December our tests also passed on Fedora, Arch Linux ARM and Alpine on an ARM computer, and in a virtual machine with Fedora SELinux blocked nothing.
Not tried: WSL and a Linux desktop. What differs from macOS:

| | On Linux |
|---|---|
| Fan limit | Only where the kernel shows fan speeds under `/sys/class/hwmon`. Many desktop boards need a driver first: `sensors-detect` from lm-sensors finds it. |
| `--max-cpu`, `--max-ram` | With systemd and cgroup v2 the kernel holds the memory limit, and from systemd 252 on (Ubuntu 24.04, Debian 12) the CPU limit too. Otherwise loadcap does it itself, with [pauses](run.md#a-cpu-limit) and [a watcher](run.md#a-hard-memory-limit), which is less exact. |
| Slowing jobs (`loadcap cap`, the fan limit) | They are paused for moments. There is [no background priority](architecture.md#background-priority-on-linux). |
| Pause before sleep | Needs systemd-logind, polkit, `gdbus` and `systemd-inhibit`. |
| Without systemd, as on Alpine | `loadcap init` installs no service. `loadcap run` starts loadcap when it is needed. |
| Memory guard | Notices a shortage earlier if the kernel reports memory pressure (PSI). `loadcap doctor` says when it doesn't. On RHEL and CentOS Stream the kernel option `psi=1` turns it on. |
| GPU | `--gpu` jobs take turns. [Two cards](run.md#graphics-cards) need a slot. Tried only without a real NVIDIA card. The load shown is that of the busiest AMD or NVIDIA card; for NVIDIA, `nvidia-smi` must work. Others, such as Intel's, aren't shown. |
| A server you reach by SSH | A build ends when the connection does, as without loadcap: start it in tmux. The login service stops once you are logged out and nothing of yours runs, and starts at the next login. For cron jobs or CI runners keep it on with `loginctl enable-linger` (`disable-linger` undoes it). [See the dashboard](#how-do-i-see-the-dashboard-of-a-computer-i-reach-by-ssh) |
| A container | It has a queue of its own, unless you [let it share one](containers.md). `loadcap init` installs no service there; `loadcap run` starts loadcap when needed. The container's memory limit is seen (cgroup v2), its CPU limit isn't: say `loadcap limits --cpu 2`. Docker's `-p 7777:7777` doesn't reach the dashboard; use `loadcap top` inside. |
| WSL 2 | loadcap sees only the memory that WSL may use, by default half of the computer's. It shares no queue with a loadcap on Windows. If you use both, give one of them [another port](configuration.md#another-port), because Windows passes `127.0.0.1:7777` on to WSL. Without systemd (`systemctl --user status` fails) there is no service, as in a container. |

#### openSUSE

There systemd lets no user set limits for memory or CPU, so loadcap holds them itself. The kernel does it after

```bash
sudo mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' | sudo tee /etc/systemd/system/user@.service.d/delegate.conf
sudo systemctl daemon-reload && systemctl --user daemon-reexec
```

openSUSE switched it off because it costs a little speed. To undo it, delete that file and restart.

#### NixOS and Nix

```bash
nix --extra-experimental-features 'nix-command flakes' profile add github:Ibrahem-al/loadcap
loadcap init
```

To upgrade, write `profile upgrade loadcap` instead, then `loadcap init` and `loadcap agents install --codex --claude --hooks` (name the agents you use).
Do both each time: the login service and the hooks name a path in `/nix/store` that changes with every version. Once Nix has collected the old one, that hook does nothing. `loadcap doctor` says when it is out of date.
To remove it, first [undo the setup](../README.md#uninstall), then `profile remove loadcap`.

### Does it run on Windows?

Yes, but that is **experimental**. In PowerShell, this one line gets [uv](https://docs.astral.sh/uv/) from its makers, loadcap with uv, and Python if there is none.
Then `loadcap init` starts loadcap, now and at every login. No administrator rights:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"; & $HOME\.local\bin\uv.exe tool install https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz; & $HOME\.local\bin\loadcap.exe init
```

Have uv already? `uv tool install https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz`, then `uv tool update-shell`.

With [Scoop](https://scoop.sh): `scoop bucket add loadcap https://github.com/Ibrahem-al/scoop-bucket`, `scoop install loadcap/loadcap`, then `loadcap init`.

Open a new terminal, so that it finds `loadcap`, and try it in the folder of a project, with your own build command in the last line:

```powershell
loadcap start
loadcap doctor
loadcap run -- npm run build
```

`loadcap init` makes an entry under Settings > Apps > Startup. It also asks whether to set up your
agents. If it doesn't, as in Git Bash's own window, [one line does it for Codex and Claude Code](../README.md#how-agents-use-it).

**Why experimental:** in the sandbox that Codex sets up as its default there, commands [can't reach the queue](agent-integration.md#codexs-sandbox-on-windows).
Builds, the queue, pause, stop and limits were tried on one Windows 11 desktop, and on GitHub's test machines (Windows Server 2025) with .NET, Node, Rust, Python and
Gradle, from PowerShell 5.1 and 7, cmd and Git Bash. The start at login was tried there with a real login. The hook ran in the real Codex CLI and Claude Code, but with a stand-in for the model. Not tried
yet: a real model, a restart of the whole computer, a computer that really runs short of memory or goes to sleep, and weeks of use.

**What you type differently:**

| | On Windows |
|---|---|
| `loadcap` is "not recognized" | Open a new terminal. If that doesn't help, see [command not found](#loadcap-command-not-found). |
| A variable for one command | Not in front, as in `CI=1 loadcap run ...`. In PowerShell first type `$env:CI = '1'`, in cmd `set CI=1`. It holds until you close the terminal. |
| Several commands | `loadcap run -- cmd /c "npm ci && npm test"` |
| A program in the current folder | With its path, also in cmd: `loadcap run -- .\gradlew build` |
| `.ps1` and `.sh` scripts | Need their shell in front: `loadcap run -- powershell -File .\build.ps1`. For `loadcap run -- bash ./build.sh` use Git Bash: elsewhere `bash` can be the one of WSL, whose programs loadcap can't limit. |
| Options with a colon | PowerShell cuts `-tl:off` or `-m:2` in two behind a `--`, and the build fails. Put them in quotes, `loadcap run -- dotnet build '-tl:off'`, or leave out the `--`. |
| `2>&1` in Windows PowerShell 5.1 | `loadcap run -q -- npm test 2>&1 \| Select-Object -Last 20`. Without `-q`, a script or agent can see exit code 1 after a good build, because loadcap wrote a line too. |
| A folder with `&` in its name | npm can't build there, without loadcap either. Spaces, brackets and umlauts are fine. |
| Upgrades | Windows doesn't replace a program in use. Wait until `loadcap status` shows no job, run `loadcap awake --off` if you used that, and `loadcap shutdown`, upgrade, and run `loadcap start`. Scoop finds a new version only after `scoop update`, and skips it while a `loadcap run` goes on. If uv says that `loadcap.exe` is in use, look at `loadcap --version`: it may be upgraded all the same. If loadcap doesn't start any more (`No module named 'loadcap'`), run `uv tool upgrade loadcap`. |

**What works differently:**

| | On Windows |
|---|---|
| The hook | Reads the [PowerShell lines that agents usually write](agent-integration.md#on-windows), not all of PowerShell, and in Claude Code also lines for Git Bash. Commands in [Codex's `elevated` and `mxc` sandboxes](agent-integration.md#codexs-sandbox-on-windows) don't queue. |
| Limits | Windows itself holds `loadcap cap`, `--max-cpu` and `--max-ram`. `--max-ram` counts [committed memory](run.md#a-hard-memory-limit), which can be much more than a program uses. For a running job it can't be changed. |
| Stop, and the memory guard | End a job with exit code 143. It gets no chance to save. Stop does it at once. The guard goes by free memory, not by swap. It first asks, which a plain command doesn't notice, and ends the job 45 seconds later if memory is still short. |
| Ctrl-C with npm and other `.cmd` programs | The program ends, then cmd.exe may ask `Terminate batch job (Y/N)?`. In cmd it does so without loadcap too, in PowerShell only with it. `loadcap run` waits until you answer. |
| When a command ends | Everything it left running in the background ends too, such as a dev server, also when `loadcap run` is killed. |
| If the agent is killed | Its command goes on and keeps its place in the queue. `loadcap status` shows it, `loadcap cancel ID` ends it. |
| Visual C++, MSBuild, C# | Each job gets build helpers of its own, so a C# build may take a few seconds longer. |
| A Gradle daemon, `sccache` | Ends with the job that started it, so each Gradle build starts a new one (a few seconds). A build in a second job that uses the same daemon then fails: "daemon disappeared unexpectedly". `--no-daemon` avoids that. For `sccache`, run `sccache --start-server` first, outside loadcap. |
| A command started as administrator | Can only be paused or stopped if loadcap was started as administrator too. |
| If loadcap was started by an agent or CI runner | It may end with that program. Starting at login avoids this. After a crash the next `loadcap run` starts it. |
| WSL | Is like a second computer: loadcap in Windows doesn't see what runs in there. If you install it in both, give the one in WSL [another port](configuration.md#another-port), since Windows programs can reach WSL's port 7777 too (not tried). |
| `loadcap leftovers --stop` | Ends a program at once. What was started as administrator is listed only in a terminal opened as administrator. [What else differs](architecture.md#leftovers) |
| `loadcap top` | Prints once, no live view. |
| Not there yet | `loadcap fan`, `hook` and `shims`, the training client, starting an ended job again, pausing before sleep, and the GPU's load. |

### Can several CI runners on one machine share it?

Yes, self-hosted ones. GitHub's own runner was tried on macOS and Ubuntu, others only simulated. [Set-up and what doesn't work](ci-runners.md)

### Can several people use loadcap on one Mac or server?

Several agents of one account: yes. Several accounts: no. loadcap doesn't check who asks, so anybody with an account there can see and cancel the
jobs. Everyone can have [a loadcap of their own](configuration.md#another-port), but those don't share a queue. For a build machine, let one
account run all the builds. [What works for several accounts](https://ibrahem-al.github.io/loadcap/shared-build-server-coding-agents/): a memory limit for
each, a lock file, or Slurm.

### How do I see the dashboard of a computer I reach by SSH?

Forward the port, with the same number on both sides, and open `http://127.0.0.1:7777` on your own computer:

```sh
ssh -N -L 7777:127.0.0.1:7777 you@server
```

With two different numbers you see only `forbidden: the coordinator only accepts local requests`. If 7777 is taken on your computer, give the server's
loadcap [another port](configuration.md#another-port). Don't add `-g` or forward to `0.0.0.0`: loadcap has no password.

## Choosing

### Why not `make -j4`, `nice`, `systemd-run`, GNU parallel or a semaphore?

<a id="how-is-this-different-from-nice-taskpolicy-or-cgroups"></a>Often one of them is enough. Take loadcap when builds of different sizes come from several
agents or terminals that don't know of each other, and the next one should wait instead of being slowed or killed.

| Tool | Enough when | What it leaves open |
|---|---|---|
| A lock file: `lockf -k /tmp/heavy.lock make` (macOS 27), `flock /tmp/heavy.lock make` (Linux) | one heavy job at a time is fine | Two small jobs that would fit together wait for each other too. |
| The agent's own limit on [subagents](https://ibrahem-al.github.io/loadcap/mac-slow-parallel-coding-agents/) | one session starts too much | It counts agents, not builds, and each session counts for itself. |
| `docker run --cpus 4 -m 8g` | each job needs a wall of its own, and runs on Linux | Each container has its own limit, and none waits for another. Xcode builds can't run in one. |
| `make -j4`, `cargo -j4` | one build at a time is too much | Three agents start three of them: 12 workers, and nobody adds up the memory. |
| `nice`, `taskpolicy` | the computer is slow, but has memory to spare | Every build still starts at once. |
| `systemd-run --user --scope --slice=builds.slice make`, with `MemoryMax=` set on the slice (Linux) | the desktop has to survive, whatever a build does | Nothing waits: over the limit the kernel ends processes in the slice. |
| `parallel --memfree 4G` | one command starts all the jobs | It holds only the jobs of its own list, not those of another agent. |
| `sem --fg --id build -j 2` | all jobs are about the same size | It counts jobs, not cores or memory. |

They combine: `loadcap run -- make -j4`. The table comes from the tools' own manuals; nothing was measured against loadcap.
[Queues made for agents, tried](comparison.md)

### Do running builds share the cores among themselves?

No. loadcap decides when a build starts and, [if you name a number](run.md#workers-inside-a-command), how many workers it starts. To move cores from
one running build to another, all of them need one [GNU make jobserver](https://www.gnu.org/software/make/manual/html_node/Job-Slots.html). We built that,
measured it and left it out:

- **Few tools take part:** Cargo, make, and [Ninja since 1.13](https://ninja-build.org/manual.html). Go, Xcode, npm tools and
  pytest don't, nor do make and Ninja with a `-j` of their own.
- **It is no wall:** each build starts its first compiler without asking, so three builds on two cores run three.
- **It gains little** over a good number: see [workers](run.md#workers-inside-a-command).

### Can I trust the hook?

It changes the command that your agent wrote, so look at what it does first: [examples and rules](agent-integration.md#what-the-hook-does).

- It never approves or blocks a command. If it fails, or can't read a line with certainty, the line runs as the agent wrote it.
- So it also **misses builds**: those in scripts and loops, in a Makefile or justfile that it can't read, and any command that
  [one of your permission rules names](agent-integration.md#a-rule-that-keeps-a-command-out). "Yes, and don't ask again" in Claude Code writes such a rule.
  `loadcap status` shows whether yours are in the queue.
- It can't see rules that an app hands to Claude Code in another way than in files or options. A command forbidden only there
  [can run in its changed form](agent-integration.md#permission-prompts-timeouts). Put such a rule into the agent's settings.

You can do without it: `loadcap agents install --codex --claude` adds only the rules that ask the agent to write
`loadcap run` itself, and for Claude Code a skill.

### Who makes it, and is it written by AI?

One maintainer, with help from [contributors](https://github.com/Ibrahem-al/loadcap/graphs/contributors). Coding agents wrote most of the code and these pages; most
commits name them. The maintainer's answers and reviews on GitHub are written with Claude Code too, and most say so. It is young: 0.1.0 came out in December 2026.

- **Who uses it:** on 31 December 2026 we knew of nobody outside the project who uses it regularly. One person from outside
  told us that they [tried it](https://github.com/Ibrahem-al/loadcap/pull/150), and what happened. Most contributors came for a task from our issue list, so their number
  doesn't say how many use it. If you do, [one sentence](https://github.com/Ibrahem-al/loadcap/discussions/103) helps.
- **What checks it:** automatic tests on macOS, Linux and Windows. The maintainer reviews what others send. The maintainer's own changes are
  merged without a second person looking at them. [Nobody from outside has audited it](SECURITY_REVIEW.md).
- **Why there are so many releases:** there were 14 on six days (UTC) from 13 December 2026 to 2 January 2027. Some repaired what the one before had missed. 0.5.0, 0.5.1, 0.6.2, 0.8.0 and 0.8.1
  closed [security problems](https://github.com/Ibrahem-al/loadcap/security/advisories). Expect faults, and changes between versions.
- **If it is given up one day:** your projects don't depend on it. Without `loadcap run --` in front, a command is what it was.
  [Uninstalling](../README.md#uninstall) takes a few commands, and the license (Apache-2.0) lets anyone go on with it.

To try it with little risk, use `loadcap start` and `loadcap run` by hand first. That changes no agent's files and installs no service.
