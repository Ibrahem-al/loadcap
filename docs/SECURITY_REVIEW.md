# Safety invariants and regression checks

This page lists the classes of security and correctness issue that loadcap's regression checks pin down,
and the limits that are documented instead of changed. It is not an external audit: no third party has
certified the code, and passing checks do not prove there are no bugs. Please report anything you find
(see [../SECURITY.md](../SECURITY.md)).

## Invariants

- The coordinator answers only local requests (`Host`, `Origin`, `Sec-Fetch-Site` checks) and refuses
  framing; a web page cannot drive it.
- Signals go out from two gate functions only, `_signal_job` and `_throttle_signal` (a check walks the
  source to keep it that way). A target is a process group the coordinator launched, or a pid / group a
  job reported as its own, bound to its exact creation time. This guards against stale and reused pids and
  ended jobs; it is not authentication of the caller (the API has none, see SECURITY.md).
- `loadcap leftovers --stop` signals from the CLI, never from the coordinator or the API, and only from `leftovers.Stopping`: a
  process that was listed, judged again after the question, and compared by pid and birth right before each signal.
- Nothing the coordinator stopped stays stopped: a watchdog continues it if the coordinator dies.
- The plugins' hook runs outside the agent's sandbox. `agents/hooks/run.sh` therefore takes `python3` from the system's folders first,
  and never from the project (the current folder, or the Git repository around it) or a temporary folder: a sandboxed command can write
  there. The MCP server of the Gemini CLI extension starts the same way. When the agent starts in the home folder, its folders count,
  except `.venv`, `venv` and `node_modules`.
- The coordinator runs a job's `resume_cmd` only when the user enabled relaunch outside the API
  (`LOADCAP_ALLOW_RELAUNCH=1` or `allow_relaunch` in `config.json`); `PUT /settings` cannot enable it.
- Nothing leaves the machine unless the optional relay is deployed and Publish is pressed; the public
  snapshot is built by allowlist.
- A test instance (any port but 7777, or another home) never opens the default database, never reads the
  relay token and never runs the `kaggle` CLI.

- A sandboxed process that uses the sandbox queue gets nothing from the coordinator but a place in the line for a job
  of its own (see [below](#the-sandbox-queue)).

## The sandbox queue

`loadcap run` inside a sandbox that blocks `127.0.0.1` reaches the coordinator through `loadcap/sandbox_queue.py`. The
coordinator runs outside the sandbox, as the user, so everything it takes from there is hostile until checked. The
tests are in `tests/unit/test_sandbox_queue.py`.

**How it works.** The coordinator owns `LOADCAP_HOME/run/sandbox-<port>/` (mode 700) and an empty file `box` in it. A
sandboxed client opens `box` read-only and takes read locks on it; their offsets spell a message of at most 640 bytes.
The coordinator lists the locks with `F_GETLK` and answers with one small file per client in that folder. It holds a
write lock on byte 0 while it runs, and that lock is how a client knows it. The kernel gives such a lock (`fcntl`) only on
a file that is open for writing, which the sandbox does not allow. `flock()` is different: on macOS it works on a file
that is open for reading only, and `F_GETLK` then lists it as a write lock too, but without a process id (-1). Such a lock
is not taken for a coordinator, neither by clients nor by a coordinator that starts; that one makes a new file, and
waiting clients move to it. So a process id under a write lock proves that its owner could write the file. A client in the
sandbox cannot check more than that about it: the sandbox may not let it look at processes outside.

**Results left in the home.** Outside a sandbox, `loadcap run` leaves a result that it could not report in
`run/endings-<port>/` (mode 700), where a sandbox cannot write. The coordinator reads only small regular files there, never
through a link, and takes nothing but how a job ended, a time and a short text. That is less than the same user can do
through the API or in `state.db`, so a sandbox that can write to the home gains nothing by it.

**Why not a shared folder in `/tmp`.** That was the first idea. The coordinator would then open files that hostile code
made, and have to get links, FIFOs, huge files, swapped folders and other users right every time. One case cannot be
told from the file alone: a sandboxed process can move a file from the project into the folder while a program outside
the sandbox (a dev server with an SQLite database, say) holds a lock on it, and the lock's holder would then pass for the
caller. Here the coordinator opens nothing that a sandbox can write, and only a process that takes exactly these locks
itself is a caller.

| Threat | What prevents it |
|---|---|
| A false pid, or speaking for another client | The sender is the lock's holder, as the kernel says, bound to its start time and read again after that (on Linux it must also have `box` open: a lock can outlive the process it names there). A message from any other process under a client's number is ignored. |
| Repeating a client's first message to be taken for it | Whoever can open `box` can read what is said there. An answer names the process that the coordinator heard (pid, birth, on Linux the pid namespace), and a client believes only one that names itself; otherwise it takes another number, and after 10 s runs without the queue. So nobody else can get a command refused. |
| Making loadcap signal a foreign process | The process to signal must be a direct child of the caller (the kernel's parent pid) that leads a session of its own; only its own descendants can be in its group. It is checked again after it is recorded. From there the usual rules hold (`_authority`, `_signal_job`). On Linux the pid of the sandbox's own namespace is looked up among the caller's children only. |
| Posing as the coordinator | Only a write lock with a process id counts (macOS: see above), and answers come from a folder the sandbox cannot write. |
| Keeping a command from running | A failure before the command has started, whatever it is (all numbers look taken, messages are hidden, a refusal, no answer for 10 s to the first message or 30 s to a later one, a coordinator gone for a minute), ends in running it directly. What it had asked for is withdrawn. |
| Reading about other jobs | Through its answers a client learns about its own job only; what `loadcap status` shows of the others is [below](#the-short-status). Whether it runs inside another loadcap job, and in which lease, the coordinator works out from the process tree (`Server._outer`); the client cannot name one. |
| Teaching wrong sizes | Learned sizes are read only: a client names keys (hashes that anyone can work out for any project's commands) and gets a size; its run is not measured. A size that the client says is a guess is only ever cut. |
| Getting data out through a published snapshot | The session, job and lease of a sandboxed client are private: name and label are text of its choice, and the snapshot that Publish sends leaves them out. |
| Another command's place in the queue | A place that is kept for `--max-wait` goes back to a sandboxed client only if the kernel's process tree says that it descends from the same agent or shell as the one that gave it up (`core/places.py`); the hash it sends is not enough. At most 20 places of sandboxed clients are kept, so they cannot push out others. |
| More than queueing | A few messages with fixed fields, types and limits (`FIELDS`); one job per process. No settings, no other jobs, no `resume_cmd`, folder, URL or path. The coordinator never opens or runs anything a message names. |
| Writing outside the sandbox through a planted link | Answers go to a folder the sandbox cannot write. In case it can (a sandbox whose workspace is the home folder), files are made new (`O_EXCL`, `O_NOFOLLOW`, relative to the open folder) and renamed into place; the folder and `run` above it are opened without following a link, and refused if they are one or somebody else's; a replaced one is noticed. |
| FIFOs, devices | Only `box` and answer files are opened, without waiting, and only if they are regular files of the user. |
| Endless input, thousands of requests | A look at the locks ends after 4000 questions or 25 ms, runs outside the event loop, and is made every 3 s instead of every 0.5 s while there is more. 64 clients at once; 60 new ones, then one every two seconds. Each message counts once per client (only a lease that was taken back can be asked for again, and left again), and a client is heard ten times, then once a second. One round handles messages for 50 ms; the rest waits, and who was heard last comes last. |
| Control characters in a label | Removed: `loadcap status` prints labels in the user's terminal. |
| Pid reuse, a client killed at any point | A client is its pid and start time. When it is gone, or says that its command has ended, its job and lease end; if the command, or something it started in its process group, still runs, when that has ended. No such job stays listed as crashed, since nothing could start it again; only one that the user stopped stays until they cancel it. |
| Two coordinators, a restart | The write lock on byte 0 admits one. A new file has no permissions until it is locked, so nobody can lock it first. Clients are kept in the database and checked again by pid and start time. |
| Another instance's data | The folder belongs to one home and one port. |

**What remains.** A sandboxed process can ask for the whole machine and hold it, or fill the 64 places: other work then
waits, or runs without a lease, until the user cancels the job. It can hide other clients' messages by locking the whole
file; they then run without a lease. Each job leaves a few rows in the database. Its label, which other agents may read
through `loadcap status` or the MCP server, is text of its choice. The answers tell it whether the machine is busy, what a
command it can name needed before, and while it waits the label of the job that holds the most memory.
None of this was possible from a sandbox before; `"sandbox_queue": false` in `config.json` takes it all away.

### The short status

`loadcap status` inside such a sandbox reads `status.json`, a file in the same folder (`loadcap/sandbox_status.py`,
tests in `tests/unit/test_sandbox_status.py`). The coordinator writes it for everyone who can read the folder; nobody
asks for it, so it takes no message and gives a sandboxed process no new way to make the coordinator do something.

**What a sandboxed command may learn.** These are the kinds of things that `loadcap run` tells it while it waits, now
for all current jobs:

- for each job that has not finished: its label, its state, its place in the queue, and why it waits or is paused
- how many private jobs there are, and how many jobs did not fit in the list of 50
- when the file was written

Nothing else is in the file: no command, folder, path, process id, environment, token, or id of a job, session or lease.

| Threat | What prevents it |
|---|---|
| A private job shows | A job is only counted if it, its lease, its session or its tab is private. The gap that it leaves in the places can be seen, as in `loadcap run`'s own place. Jobs of the sandbox queue are the exception: loadcap marks them all private to keep them out of a published snapshot, and here they are shown. |
| A command line shows | Without `--label`, `loadcap run` uses the command line as the label. The coordinator compares the two, and a client of the sandbox queue says whether its label was given. Such a job gets a name from loadcap's own table (`cargo build`), or "a job without a label". |
| A path or token in a label or reason | Labels go through the scrubber of the public snapshot (best effort). Of a job's reason only loadcap's own fixed words are used, since a job can report text of its own. What a lease waits for is given for this machine only, not for cloud accounts. |
| Other users | The folder has mode 700, the file 600. |
| Old data taken for current | The reader needs the coordinator's write lock on `box` (see above) and a time of writing in the last 60 s. The coordinator removes the file when it stops. |
| A false file | The sandbox cannot write to the folder. In case it can, the reader opens the file without following a link or waiting, only if it is a regular file of the user, reads at most 128 KB, checks every field, and prints no control characters. |
| Writing through a planted link | The file is made new and renamed into place, like the answers. |

**What remains.** A label is the choice of whoever started the job, and other sandboxed commands can now read it at
any time, not only while they wait behind that job. The file is not what keeps the rest secret: Codex's default
sandbox can read the user's files, so also `state.db` in the loadcap home, which has everything. The limits above
count where a sandbox may read only this folder, and for what an agent gets to see without looking for it.
`"sandbox_queue": false` turns the file off too, and removes it.

## Regression checks

`tests/test_review_fixes.py` holds one or more checks per coordinator issue, named after its number (for
example `test_30_...` for the signal-authority rules). The training client and the relay are covered by
the suites in `tests/harness/` (client suites with and without `requests`, relay compatibility, a
public-bundle leak check). `make test` runs every suite against isolated coordinators on a free port with a
temporary home, never against port 7777, and CI runs them on macOS and Linux.

While the code was moved into the `loadcap` package, 15 checks written for an earlier version of the
fan-limit and throttling code (whose timings were later changed on purpose) were updated to check the same
properties against the current behaviour. Two of them exposed a real bug that is fixed: the leader of a
process group the coordinator launched could be reaped while workers of that group were still running,
which took away the guard's ability to SIGKILL a worker that ignores SIGTERM and let the group id be reused.

## Classes of issues found and fixed

### Local-only API hardening (DNS rebinding, CSRF, clickjacking)

The API has no authentication and relies on accepting only local requests. Fixes: requests are refused
unless the `Host` header is `127.0.0.1:<port>` or `localhost:<port>` (against DNS rebinding), a foreign
`Origin` is refused, and requests a browser marks `Sec-Fetch-Site: cross-site` are refused except a plain
top-level page load (against cross-site request forgery). Every response carries
`X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'` and
`X-Content-Type-Options: nosniff`. The dev-server origin is accepted only with `LOADCAP_DEV=1`.

### Signal safety and pid reuse

The most serious class. Early versions could signal a pid that had been registered by hand or reused by
an unrelated process. Fixes: the coordinator may signal a job only in two cases (a process group it
created itself, or a pid or group a job reported as its own), and every SIGTERM, SIGKILL and
SIGSTOP is bound to the exact pid and creation time recorded for that request, plus a per-job stop
generation, and re-checked right before it is sent. All signals go through two gate functions. Pid 1,
the coordinator, its parent and its own process group are never signalled. A process that cannot be
inspected counts as "unknown", never as "exited". When a process attaches to a different job, the old
job loses its authority over it. Every other job is cooperative only: its session is asked to stop it.

### Nothing left stopped

Throttling with SIGSTOP/SIGCONT must never leave a process stopped. Fixes: a watchdog that continues
exactly the stopped processes (checked by pid and start time) if the coordinator dies; slicing is enabled
only once that watchdog is armed; the slicing thread re-checks under a lock before every SIGSTOP; a
failed SIGCONT is retried until the process is continued or has exited; the coordinator only continues
processes it stopped and only undoes priority changes it made, so it does not fight another throttler or
a debugger; processes another tool has stopped are never sliced. A shutdown with a dashboard connected
used to hang while still slowing jobs; the event streams now end and everything is released on exit.

### Privacy of the public snapshot

The optional public snapshot must never contain private data. Fixes: the snapshot is built by allowlist;
privacy is resolved when the snapshot is built, from the stored owners (a record of a private or deleted
session, tab or job is withheld, including derived records such as guard events, anomaly flags and queue
reasons); `private` is honoured per item and on wrapper objects; records written by older versions
without that information are withheld unless the user opts in. The scrubber was extended several times:
paths under many roots (with spaces, Windows drives, app bundles), host, computer and user names, e-mail
addresses (in linear time), private IP ranges, tokens in many formats, credential-like keys in
structured values (redacted before they become text), webhook URLs and credential-bearing query
parameters in signed URLs. The scrubber is documented as best effort. A build check fails if any control
endpoint or local-only setting leaks into the public page.

### Relay token handling

Fixes: the relay URL must be `https://`, so the token never travels in clear; requests carrying it never
follow redirects; a cached token is dropped as soon as the relay answers 401 (rotation); test instances
never read the real token. Cloud jobs send their job token in an `Authorization` header instead of the
URL path, and the old path-based routes answer 410 without touching storage. The relay compares token
digests in constant time, answers unknown or malformed tokens after at most one storage read, and stores
only token hashes.

### Relay and publishing integrity

Fixes: snapshots carry an increasing revision and the relay stores one only if its revision is higher,
with the check and the write in one atomic Redis script, so an older publish can never replace a newer
one. Control pushes are serialized so an older control document cannot land after a newer one. Cloud
progress is drained, applied, and only then acknowledged, so nothing is deleted before the coordinator
has stored it; items are applied once by sequence number. Buffers apply backpressure (429) instead of
evicting events or metrics, and the client spools what was refused. Storage errors inside batched Redis
replies are detected instead of being reported as success. A failure for one job does not lose another
job's buffer. Timed automatic publishing was removed; publishing is manual.

### Crash, restart and sleep recovery

Fixes: on restart the coordinator re-adopts its process groups and client pids only when pid and creation
time still match, marks cloud jobs for a fresh control push, and re-queues pending Kaggle pushes. A Resume
pressed during a stop is no longer lost. Relaunches wait for admission and for the old process to exit,
run in the job's recorded working folder (or fail visibly), and a job that was only presumed gone asks
for confirmation before a second copy is started. A relaunch that finds no checkpoint, or one far behind
the last known step, holds instead of silently starting over. Silent cloud jobs are detected from
per-job relay evidence instead of hanging in `pausing` or holding leases for good. Kaggle launches carry
a generation so a cancelled or superseded launch is never pushed. A missed wake notification heals
itself. The training client keeps the last control state on disk, so a restarted run honours a pause
even when it cannot reach the coordinator.

### Resource accounting

Fixes: a granted lease keeps counting RAM its job has not allocated yet, measured as private footprint or
USS rather than RSS (shared pages were counted once per worker), and in full when nothing can be
measured. Leases follow their jobs: they are released when a job exits, is stopped, cancelled or needs a
relaunch, and kept while a job is still alive after its session ended. Lease sizes must be finite and
non-negative; leases need a live session, and a `job_id` must belong to that session and backend. The
guard got hysteresis, asks one job at a time and each job once per trip, no longer spins on the same job,
also covers jobs without a known pid, and no longer stays tripped forever because of a job whose session
disappeared. Cloud GPU counts and reserved Kaggle quota are respected. A notebook kernel that stays
alive after its training loop exited keeps its lease until it has really gone.

### Input validation and robustness

Fixes: malformed input returns 400 instead of 500; request bodies over 2 MB return 413; JSON nested
deeper than 64 levels returns 400; text fields are always stored as strings with length limits; ids
have 48 random bits; settings changes are validated as a whole and applied atomically; heartbeats are
recorded before any optional payload is processed, and a bad capacity entry is skipped (logged by field
names only, never values). Building the dashboard state and the snapshot moved off the event loop, and
metric series are cached incrementally, so a large history does not stall heartbeats or the guard.

### Training client integrity

Fixes: checkpoints record their label and run id and get a sidecar with a SHA-256; one run owns a
checkpoint folder, so two runs cannot prune or overwrite each other's files; on Kaggle, a checkpoint from
the notebook's previous output is restored only after its sidecar and hash match, and nothing is
unpickled before that; metrics are never silently dropped for cloud jobs; `finish()` delivers what is
left before reporting the end.

### Test isolation

Fixes: a non-default instance never opens the live database, never reads the relay token, never runs the
`kaggle` CLI, the sleep watcher or the fan monitor, and never asks a peer throttler, unless explicitly
allowed. Test scripts refuse to run against port 7777 and do not print token values on failure.

## Known limits, documented instead of changed

- The API is unauthenticated: any process running as the user can call it, including an agent whose
  sandbox allows loopback connections (one that does not has only the sandbox queue). Such a process can make loadcap signal processes of the user's
  (which it could usually signal itself) and, if the user enabled relaunch, run commands. Relaunch is off
  by default for this reason.

- A single training step much longer than all recent ones can lose more than 15 minutes of work before
  the next checkpoint hook runs. The client saves early based on the longest recent step and warns when a
  step takes over 3 minutes.
- The relay has no rate limiting; abuse of the public snapshot route costs only the deployer's quota,
  and responses are cached for 60 s.
- SQLite runs with `synchronous=NORMAL`: an operating system crash can lose the last moments of commits.
- In growth mode, a 64 MB swap growth threshold can trip on noise on a machine that already uses swap;
  the RAM headroom and conservative admission are the main protection.
- Paused Kaggle jobs are never released for keep-warm, because Kaggle resume has not been proven in a
  real run.
