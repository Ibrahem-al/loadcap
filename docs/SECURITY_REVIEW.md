<a id="safety-invariants-and-regression-checks"></a><a id="invariants"></a>
# What loadcap protects against, and what it doesn't

| Who | What they can do |
|---|---|
| A web page, another computer | nothing: [the API](#the-local-api) refuses them |
| Any program on this computer, also one of another user | everything that the API can do. It has no password |
| A command in an agent's sandbox | [queue itself](#the-sandbox-queue), and [read a short list of jobs](#the-short-status) |
| The author of a repository | [ask for cores and memory](#the-project-file) for the commands in it, and no more until you agree |
| Anyone on the internet | see what you publish yourself through [your own relay](#the-public-snapshot-and-the-relay). Without one, loadcap sends nothing out, except a [Kaggle notebook](#the-local-api) that is resumed |

Nobody from outside has audited loadcap. This page says what the code does and what the [tests](#regression-checks) check. To report a problem, see
[SECURITY.md](../SECURITY.md).

<a id="local-only-api-hardening-dns-rebinding-csrf-clickjacking"></a><a id="input-validation-and-robustness"></a>
## The local API

| Threat | What prevents it |
|---|---|
| Another computer | The coordinator listens on `127.0.0.1` only. |
| A web page that reaches it by a name of its own (DNS rebinding) | `Host` must be `127.0.0.1:<port>` or `localhost:<port>`. |
| A web page that sends requests | A foreign `Origin` is refused (with `LOADCAP_DEV=1`, port 5173 is let in), and so is what the browser marks as coming from another site, except opening the dashboard itself. |
| A page that puts the dashboard in a frame | Every answer forbids it (`X-Frame-Options: DENY`, `frame-ancestors 'none'`). |
| Broken or huge input | At most 2 MB and 64 levels of JSON. Settings are checked as a whole before anything is stored. |
| A program without your permission runs a command through [Resume](configuration.md#relaunch-allow_relaunch) | Off unless you allow it in `config.json` or the environment. The API can't turn it on. |

**What remains.** Every program on this computer can use the API: those of other users too, and an agent whose sandbox lets it reach `127.0.0.1`. It can

- while loadcap is off, answer in its place on its port. It then sees the folder and label of each `loadcap run`, can keep it waiting, and choose the values of the
  [slots](run.md#things-only-one-job-may-use---slot) that it asked for (plain characters only)
- see your jobs with their folders and commands, and the token of each cloud job, stop them, and change your limits
- make loadcap signal a process of yours by reporting it as its own
- have a notebook folder pushed to your Kaggle account, if the `kaggle` command is signed in. This needs no permission for relaunch
- run commands as you, outside its sandbox, if you have allowed relaunch

On a computer that you share with people you don't trust, don't run loadcap.
[Locked limits](configuration.md#lock-your-limits-limits_locked) can't be loosened over the API, but a program with your rights can edit the file.

**Files.** `~/.loadcap` can be read by you alone (mode 700). A folder that `LOADCAP_HOME` names and that was there before keeps its mode;
on macOS and Linux the database and the folder with the logs in it are still yours alone. On Windows all files have the rights of their folder:
`~\.loadcap` is in your own, but choose another place for `LOADCAP_HOME` with care.

<a id="signal-safety-and-pid-reuse"></a><a id="nothing-left-stopped"></a>
## Signals

| Threat | What prevents it |
|---|---|
| Ending a process that isn't a job | The coordinator signals only a process group that it or `loadcap run` started for a job, with what that group has started, or a process that reported itself. Other jobs are asked through their session. |
| The number of an ended process now belongs to another one | The start time is compared right before the signal. A process that can't be inspected counts as unknown, not as ended. |
| Hitting itself | Process 1, the coordinator, its parent and its own group are never signalled. |
| A process that stays stopped | A small watchdog continues it if the coordinator dies, and nothing is slowed without that watchdog. On a normal end the coordinator continues everything itself. |
| Two tools that work against each other | loadcap continues only what it has stopped itself, and doesn't slow what somebody else has stopped. |

`loadcap leftovers --stop` signals from the command line, not from the coordinator. It takes only what it has listed, looks at it again after your yes, and compares
process and start time before each signal, on Windows before it ends one ([what counts as a leftover](architecture.md#leftovers)).

While a CPU cap or the fan limit slows jobs, busy programs that coding agents have started without loadcap get background priority too (macOS). They are stopped for moments only if you turn on
[`throttle_agent_duty`](architecture.md#tier-3-children-of-coding-agent-clis).

[The two functions that send signals](architecture.md#signal-authority-and-the-two-signal-gates)

## The sandbox queue

A sandbox such as Codex's blocks `127.0.0.1`, so `loadcap run` in there reaches the coordinator another way. The coordinator runs outside the sandbox, as you, and treats all that comes from there as hostile.

**How it works.** The coordinator owns the folder `~/.loadcap/run/sandbox-<port>/` with an empty file `box`. A sandboxed `loadcap run` can read `box`, not write
it. It takes read locks on it, and their positions spell a message of at most 640 bytes. The kernel says which process holds a lock. The answer is a
small file in the same folder. The coordinator never opens a file that a sandbox can write, and never runs anything that a message names.

**What a sandboxed command can do:** queue one job of its own, limit it, report its end, give up its place and come back to it, and ask which size was learned for a command. It can't change
settings, touch other jobs, or name a command, folder or address.

| Threat | What prevents it |
|---|---|
| Speaking for another process | The sender is the process that holds the lock, as the kernel says, bound to its start time. Messages of others under its number are ignored. |
| Posing as the coordinator | That one holds a write lock, which needs a file open for writing. Answers come from a folder that the sandbox can't write. |
| Making loadcap signal a foreign process | Only a direct child of the sender that leads a session of its own, by the kernel's word. |
| Keeping another command from running | If the queue fails before the start (no answer for 10 s to the first message or 30 s to a later one, a coordinator gone for a minute), the command runs without it. |
| A limit as a lever | `--max-cpu` and `--max-ram` count for its own job and can only hold that back. |
| Teaching wrong sizes | What sandboxed runs teach is kept apart, at most 200 sizes, and used only for sandboxed runs, where nothing was learned outside. |
| Taking somebody's kept place | It must descend from the same agent or shell as the command that gave the place up. At most 20 such places are kept. |
| More turns than others | Whose turn it is, its processes say. By posing as other agents it can get more turns, but everybody who waits still gets one after each round. |
| Text that gets out through a published snapshot | Its session, job and lease are private. |
| Control characters in a label | Removed. |
| Thousands of requests | 64 commands at once; after 60 new ones, one every 2 s. Ten messages each, then one per second. Each look at the locks is limited in time, and the next one comes later the longer it took. |
| Links and pipes in the folder | Files are made new, without following links, and moved into place. A replaced folder is noticed. |
| A killed or restarted side | A sandboxed command is known by its process and start time. When it is gone, its job and lease end, as soon as nothing of the command runs any more. |

**What remains.** A sandboxed command can ask for the whole computer and hold it, or fill the 64 places. Others then wait, or run without the queue, until you cancel the job.
It can hide the messages of other sandboxed commands, which then run without the queue. It can give other sandboxed commands a wrong size. It
sees whether the computer is busy, what a command it can name needed before, and the label and id of a job that it waits for. Its own label, which other agents may
read, is text of its choice.

**A container** that you [show `~/.loadcap/run`](containers.md) uses the same way, read-only, and can do the same. The folder also has the number of the coordinator's process,
its network and, in subfolders, notes about running jobs: their ids, processes and exit codes, no command. If you relaunch
Kaggle notebooks by their name, a copy of each is in it too. Don't show a container all of `~/.loadcap`, which has your history and perhaps
a relay token.

Whoever can read `~/.loadcap/state.db` can lock it, a sandboxed command too. The coordinator then goes on in memory, and `loadcap status` names the process.
While the lock is held, loadcap can't start; it names the process then too. A sandbox that blocks only the network, such as `bwrap --unshare-net`, lets a command
end any process of yours, so also the coordinator.

[`"sandbox_queue": false`](configuration.md#commands-in-an-agents-sandbox-sandbox_queue) turns all this off, and the short status too.

### The short status

`loadcap status` and `loadcap limits` in such a sandbox read `status.json` in the same folder. The coordinator writes it; nobody can ask it for anything else. In it are:

- for each open job its label, its state, its place in the queue and why it waits or is paused, for a [slot](run.md#things-only-one-job-may-use---slot) its name (at most 50 jobs)
- how many more there are, and how many private ones
- the computer's cores and memory, what is asked for, the limits in force, the memory kept free, and whether the limits are locked

No command line, folder, process, token or id is in it.

| Threat | What prevents it |
|---|---|
| A private job shows | It is only counted, and is part of the sums. (Jobs of the sandbox queue are shown.) |
| A command line shows as the label | Such a job is called `cargo build`, or "a job without a label". |
| A path or token in a label | Replaced where it has a usual shape. That is no guarantee. |
| Whether you are at the computer | A rule by situation is only called "your limit now". A limit that goes up and down can still be seen. |
| Old or false data | The coordinator must be running and the file at most 60 s old. Every field is checked, and control characters are not printed. |

**What remains.** Every sandboxed command can read the labels at any time. And the file doesn't keep the rest secret: Codex's default sandbox can read your
files, so also `~/.loadcap/state.db`, which has everything.

## The project file

[`.loadcap.json`](run.md#the-project-file-loadcapjson) comes with a repository, so its author may be hostile. `loadcap run` and the agents' hook read it, never the coordinator.

| Threat | What prevents it |
|---|---|
| Running something, opening a path or address, changing a setting | There is no field for it, only numbers, `"never"`, `"heavy"` and names. One unknown field, and the whole file isn't used. `$schema`, an address for editors, is ignored. |
| Loosening your limits | Sizes are cut to the computer and your limits. `max_ram` and `max_cpu` can lower your own limits for every run, not raise them. |
| Ending or slowing commands, or keeping them out of the queue | `max_ram`, `max_cpu` and `"never"` count only after `loadcap project trust`, which needs a yes in a terminal, again after each change of the file. |
| Getting a command refused | A size is cut, not refused. A `slot` that can't be held stops a command of this project, and a `disk` larger than what is free makes it wait. It still runs without `loadcap run`, and with `--disk 0` it doesn't wait. |
| Getting around a permission rule of your agent | The hook leaves a command alone that one of your rules names. `"never"` doesn't count for a command that a rule names behind `loadcap run`. |
| Hiding a command such as `rm -rf` from the agent's own checks | The hook queues only scripts of the project and common build and test tools. `rm`, `git`, `curl`, `sudo`, `docker push`, `cd` and the like are never wrapped because of the file. |
| A file from somebody else | Only from the current folder up to the top of its Git repository, never in the home folder. |
| Keeping `loadcap run` or the hook busy for ever, or filling the memory: a `package.json`, `pnpm-workspace.yaml` or `CMakeCache.txt` that is a link to `/dev/zero`, patterns and scripts that go in circles | To guess how large a command is, they read only regular files (at most 1 MB, `CMakeCache.txt` 16 MB) and do a limited number of steps. After that the command runs without a guess, and the hook leaves it alone. |
| Links, pipes, huge or broken files, control characters in `.loadcap.json` | Only a regular file of at most 64 KB and 200 commands. Names are printed as plain characters. |

**What remains.** A hostile project can ask for the whole computer for its own commands, and take a slot whose name another project uses too, so others wait longer. `--cpu`, `--ram` and `--slot`
count more than the file. Where an app hands Claude Code its rules in another way than as options or files, the hook doesn't see them. A program outside a sandbox can write the yes
itself.

<a id="the-hook-that-starts-the-coordinator"></a>
## The agents' hook

The hook runs outside the agent's sandbox, as you. A sandboxed command can write into the project, so nothing from there may be started.

| Threat | What prevents it |
|---|---|
| A false `python3` in the project | The system's folders come first. A folder from `PATH` counts only outside the project (however its capitals are written) and the temporary folders. In a project that is your home folder, `.venv`, `venv` and `node_modules` don't count. The MCP server of the Gemini CLI extension starts the same way. |
| A false `loadcap` in the project | To start the coordinator, the hook takes only the folder of its own Python, `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin` and `/opt/local/bin` (on Windows the first two, and `Scripts` in the first). The hook files of other agents search as for `python3`; where they are not started in the project, `.venv`, `venv` and `node_modules` never count. |
| Python modules from the project | The coordinator starts in loadcap's own folder, with a fixed `PATH` and without `PYTHONPATH`. |
| The agent's keys live on in the coordinator | Only a fixed list of variables is passed on, and those that begin with `LOADCAP_`, `LC_` or `XDG_`. |
| Starting it against your will | Not after `loadcap shutdown`, not where loadcap was never used, not in a CI step or a sandbox, and after a failure not for 5 minutes. |

<a id="shims-programs-in-path"></a>
## Shims

`loadcap shims add cargo` puts a small `cargo` into `~/.loadcap/shims`.

- It writes only there, replaces no file that isn't its own, and doesn't change your shell's files.
- It runs the next `cargo` in `PATH`, with the arguments as they are, never through a shell. If something in it fails, the real program runs directly.
- It imports nothing from the current folder.

<a id="looking-at-copies-loadcap-disk"></a>
## `loadcap disk`

It looks into folders that a sandboxed agent or a stranger may have made.

- It deletes nothing. It says that `git worktree remove` deletes ignored files without asking.
- It asks Git only for the list of worktrees, which starts no program from the folder's Git settings. Git itself refuses a copy of another user.
- It follows no links, enters no other volumes, stops after a time and prints no control characters.

## CI runners

In a CI step `loadcap run` starts no coordinator. If you call `loadcap start` there, the coordinator gets only a fixed list of variables, not the job's secrets.
Runners that don't trust each other shouldn't share loadcap: [it has no password](ci-runners.md#what-doesnt-work).

<a id="privacy-of-the-public-snapshot"></a><a id="relay-token-handling"></a><a id="relay-and-publishing-integrity"></a>
## The public snapshot and the relay

Only if you have set up [a relay](relay.md).

| Threat | What prevents it |
|---|---|
| Something private is published | A snapshot is sent only when you press Publish. It has [fixed fields](API.md#public-snapshot), no settings, folders or commands, and nothing that is private or belongs to a private or deleted session, tab or job. |
| A path, name or key in a text | Replaced where it has a usual shape. **That is no guarantee:** look at `GET /publish/preview` first, and mark what must stay secret as private. |
| The relay token gets out | It is sent only to an `https://` address and never follows a redirect. It stays with the first address that it was used for: [another one](relay.md#configuring-loadcap) needs your `config.json`. |
| An old snapshot replaces a newer one | Each has a higher number, and the relay takes no lower one. |
| One cloud job reads or writes another's data | Each has a token of its own. The relay stores only its hash. It can't add to a curve that has another job's label, or that is from another session or tab, unless you gave it the same label. What it sent under a name before another job took that as its label stays there. |

**What remains.** Anyone with the address can read the snapshot. The relay doesn't limit how often it is asked; that costs your quota. It sees what cloud jobs report
([all of it](relay.md#what-the-relay-can-see)).

<a id="training-client-integrity"></a>
## Checkpoints of the training client

Loading a checkpoint can run code that is in it (Python's pickle). **Restore only checkpoints you trust.** On Kaggle the client takes one from the notebook's previous output
only if its label, run and SHA-256 fit; that shows damage and mix-ups, not a forger. [More](training-client.md#checkpoint-guarantees)

<a id="known-limits-documented-instead-of-changed"></a><a id="crash-restart-and-sleep-recovery"></a><a id="resource-accounting"></a>
## Limits that aren't about attackers

- **Work lost:** normally at most 15 minutes of a training. One step that takes much longer than those before can cost more.
- **After a crash of the system** the last moments of loadcap's own records can be missing.
- **Memory:** on Linux without PSI, heavy swapping while much memory is reported as available goes unnoticed. The memory that is kept free is the main protection
  ([the guard](architecture.md#the-swapram-guard)).

<a id="classes-of-issues-found-and-fixed"></a><a id="test-isolation"></a>
## Regression checks

`make test` runs all of them, with a coordinator, port and home of their own. An instance on another port or with another home never opens the
normal database. It doesn't read the relay token or call `kaggle` unless you allow it.

| Part | Tests |
|---|---|
| API, signals, snapshot, relay | `tests/test_review_fixes.py`, `tests/test_fast_throttle.py`, `tests/unit/test_watchdog.py`, `tests/harness/` |
| Sandbox queue, short status | `tests/unit/test_sandbox_queue.py`, `tests/unit/test_sandbox_status.py` |
| Project file, hook | `tests/unit/test_project_file.py`, `tests/unit/test_hostile_projects.py`, `tests/unit/test_agent_hook.py`, `tests/unit/test_other_agents.py` |
| Shims, `loadcap disk`, CI, leftovers | `tests/unit/test_shims.py`, `test_disk_cmd.py`, `test_run_ci.py`, `test_leftovers.py`, `test_leftovers_windows.py` |
