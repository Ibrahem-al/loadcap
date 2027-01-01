# Offer loadcap in your own tool

For makers of tools that start several coding agents, or builds in several Git worktrees. Your tool finds loadcap when its user has it, puts one command in
front of the heavy work, and can show "waits, number 2". Without loadcap everything runs as before. No library is needed: a command line and one JSON answer.

```console
$ loadcap run --label "setup fix-login #12" -- npm ci
```

On this page: [what to put in the queue](#what-to-put-in-the-queue), [code to copy](#code-to-copy), [the state](#show-that-it-waits),
[cancel](#cancel-and-time-limits), [exit codes](#did-it-fail-or-did-it-never-start), [what stays as it is](#what-stays-as-it-is).

## What to put in the queue

| Your tool starts | |
|---|---|
| a setup, test, build or cleanup command in a worktree | put `loadcap run --label "..." --` in front |
| a script that a user typed into your settings | the same with a shell: `loadcap run --label "..." -- sh -c "$script"`. A `loadcap run` inside the script uses the same place |
| a dev server or a watcher | leave it alone: it would keep its place for ever |
| **the agent itself** | leave it alone: it would hold a place for the whole session. What the agent builds is queued by [the user's own hook](agent-integration.md#what-the-hook-does) |
| something in a container or on another computer | leave it alone: it doesn't reach the user's loadcap |

- **Let the user decide.** A setting "Queue heavy commands with loadcap", on or off, is enough. Don't install loadcap for them, and say nothing when it is missing.
- **No sizes needed.** loadcap knows common tools and [learns the rest](run.md#sizes). For a shell script it takes 2 cores and 2 GB until it has measured it.
- **It needn't run already.** `loadcap run` starts loadcap's background process. If that can't be, the command runs without the queue.
- **Does your tool show Claude Code's permission questions in its own window?** Give Claude Code `LOADCAP_HOOK=on` in its environment, or the hook
  [leaves commands alone](agent-integration.md#permission-prompts-timeouts).

## Code to copy

Each finds loadcap and runs a command through it, or directly. All but the one for the shell also tell the state every 2 seconds, and say at the end whether
a failed command had started.
The tests of this repository run them on macOS and Linux. On Windows loadcap is [experimental](faq.md#does-it-run-on-windows), and this code wasn't tried.

**The label must be one that no other run has,** for example with your task's number: by it your tool finds its job. One line, at most 200 characters, no double spaces.

### Shell

```sh
# queued LABEL COMMAND...: in loadcap's queue where it is installed, otherwise directly
queued() {
    label=$1; shift
    if command -v loadcap >/dev/null; then loadcap run --label "$label" -- "$@"; else "$@"; fi
}
```

### TypeScript

For Node, and so for Electron's main process. Tried in Node 24.

```ts
import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, join } from "node:path";

type Job = { label: string; state: string; position: number | null; reason: string | null };
type Queue = { jobs?: Job[]; ended?: { label: string; started: boolean | null }[] };

// An app from the Dock has a short PATH, so the usual places too
function findLoadcap(): string | undefined {
  const places = [join(homedir(), ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"];
  const name = process.platform === "win32" ? "loadcap.exe" : "loadcap";
  return [...(process.env.PATH ?? "").split(delimiter).filter(Boolean), ...places].map((p) => join(p, name)).find((p) => existsSync(p));
}

// {}: no answer. That is not an empty queue
function status(loadcap: string): Promise<Queue> {
  return new Promise((resolve) =>
    execFile(loadcap, ["status", "--json"], { timeout: 10_000 }, (_error, out) => {
      try { resolve(JSON.parse(out)); } catch { resolve({}); }
    }));
}

export function start(label: string, command: string[], cwd: string, show: (text: string) => void) {
  const loadcap = findLoadcap();
  const [program, ...args] = loadcap ? [loadcap, "run", "--label", label, "--", ...command] : command;
  const child = spawn(program, args, { cwd, stdio: ["ignore", "inherit", "inherit"] });
  const timer = setInterval(async () => {
    const job = loadcap ? (await status(loadcap)).jobs?.find((j) => j.label === label) : undefined;
    if (job && child.exitCode === null) show(job.state === "queued" ? `waits, number ${job.position}${job.reason ? `: ${job.reason}` : ""}` : job.state);
  }, 2000);
  const done = new Promise<{ code: number | null; started?: boolean | null }>((resolve, reject) => {
    child.on("error", (error) => { clearInterval(timer); reject(error); });
    child.on("close", async (code) => {
      clearInterval(timer);
      // Only a failure needs a second look. undefined: not known
      const job = loadcap && code !== 0 ? (await status(loadcap)).ended?.find((j) => j.label === label) : undefined;
      resolve({ code, started: job?.started });
    });
  });
  return { done, cancel: () => child.kill("SIGTERM") };
}
```

### Go

```go
package queue

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"
)

type job struct {
	Label, State, Reason string
	Position             int
	Started              *bool
}

// An app from the Dock has a short PATH, so the usual places too. "": not installed
func findLoadcap() string {
	if path, err := exec.LookPath("loadcap"); err == nil {
		return path
	}
	home, _ := os.UserHomeDir()
	for _, dir := range []string{filepath.Join(home, ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"} {
		if path, err := exec.LookPath(filepath.Join(dir, "loadcap")); err == nil {
			return path
		}
	}
	return ""
}

// find looks for the job in "jobs" or "ended". nil: not there, or no answer, which is not an empty queue
func find(loadcap, list, label string) *job {
	out, _ := exec.Command(loadcap, "status", "--json").Output()
	var answer map[string]json.RawMessage
	var jobs []job
	if json.Unmarshal(out, &answer) != nil || json.Unmarshal(answer[list], &jobs) != nil {
		return nil
	}
	for _, j := range jobs {
		if j.Label == label {
			return &j
		}
	}
	return nil
}

// Run returns the exit code, and whether the command had started (nil: not known). Cancel ctx to end it.
func Run(ctx context.Context, label, dir string, show func(string), command ...string) (int, *bool, error) {
	loadcap := findLoadcap()
	if loadcap != "" {
		command = append([]string{loadcap, "run", "--label", label, "--"}, command...)
	}
	cmd := exec.CommandContext(ctx, command[0], command[1:]...)
	cmd.Dir, cmd.Stdout, cmd.Stderr = dir, os.Stdout, os.Stderr
	// Go would kill it at once: with SIGTERM the command can clean up. (On Windows leave this line out)
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) }
	cmd.WaitDelay = 15 * time.Second
	if err := cmd.Start(); err != nil {
		return -1, nil, err
	}
	over := make(chan error, 1)
	go func() { over <- cmd.Wait() }()
	for {
		select {
		case err := <-over:
			code := cmd.ProcessState.ExitCode()
			if code != 0 && loadcap != "" { // only a failure needs a second look
				if j := find(loadcap, "ended", label); j != nil {
					return code, j.Started, err
				}
			}
			return code, nil, err
		case <-time.After(2 * time.Second):
			if loadcap == "" {
				continue
			}
			j := find(loadcap, "jobs", label)
			switch {
			case j == nil:
			case j.State != "queued":
				show(j.State)
			case j.Reason == "":
				show(fmt.Sprintf("waits, number %d", j.Position))
			default:
				show(fmt.Sprintf("waits, number %d: %s", j.Position, j.Reason))
			}
		}
	}
}
```

### Rust

With the crate `serde_json`. It blocks, so give it a thread of its own.

```rust
use serde_json::Value;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

/// An app from the Dock has a short PATH, so the usual places too.
fn find_loadcap() -> Option<PathBuf> {
    let mut places: Vec<PathBuf> = std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()).collect();
    places.extend(std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/bin")));
    places.extend(["/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"].map(PathBuf::from));
    places.into_iter().map(|p| p.join("loadcap")).find(|p| p.is_file())
}

/// The job in "jobs" or "ended". Null: not there, or no answer, which is not an empty queue.
fn find(loadcap: &PathBuf, list: &str, label: &str) -> Value {
    let out = Command::new(loadcap).args(["status", "--json"]).stderr(Stdio::null()).output();
    let answer: Value = out.ok().and_then(|o| serde_json::from_slice(&o.stdout).ok()).unwrap_or_default();
    let jobs = answer[list].as_array();
    jobs.and_then(|jobs| jobs.iter().find(|j| j["label"] == label)).cloned().unwrap_or_default()
}

/// The exit code (None: a signal), and whether the command had started (None: not known). Set `cancel` to end it.
pub fn run(label: &str, dir: &str, command: &[String], cancel: &AtomicBool, show: impl Fn(String)) -> std::io::Result<(Option<i32>, Option<bool>)> {
    let loadcap = find_loadcap();
    let mut cmd = match &loadcap {
        Some(path) => Command::new(path),
        None => Command::new(&command[0]),
    };
    match &loadcap {
        Some(_) => cmd.args(["run", "--label", label, "--"]).args(command),
        None => cmd.args(&command[1..]),
    };
    let mut child = cmd.current_dir(dir).stdin(Stdio::null()).spawn()?;
    let (mut looked, mut asked) = (Instant::now(), false);
    loop {
        if let Some(status) = child.try_wait()? {
            let failed = loadcap.as_ref().filter(|_| !status.success()); // only a failure needs a second look
            return Ok((status.code(), failed.and_then(|path| find(path, "ended", label)["started"].as_bool())));
        }
        if cancel.load(Ordering::Relaxed) && !asked {
            asked = true; // child.kill() is SIGKILL: with SIGTERM the command can clean up
            Command::new("kill").args(["-TERM", &child.id().to_string()]).status()?;
        }
        if let Some(path) = loadcap.as_ref().filter(|_| looked.elapsed() >= Duration::from_secs(2)) {
            looked = Instant::now();
            let job = find(path, "jobs", label);
            match (job["state"].as_str(), job["reason"].as_str()) {
                (Some("queued"), Some(reason)) => show(format!("waits, number {}: {reason}", job["position"])),
                (Some("queued"), None) => show(format!("waits, number {}", job["position"])),
                (Some(state), _) => show(state.to_string()),
                (None, _) => {}
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}
```

### Python

```python
import json
import os
import shutil
import subprocess


def find_loadcap():
    # An app from the Dock has a short PATH, so the usual places too
    places = ["~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"]
    return shutil.which("loadcap", path=os.pathsep.join([os.environ.get("PATH", os.defpath)] + [os.path.expanduser(p) for p in places]))


def find(loadcap, kind, label):
    """The job in "jobs" or "ended". {}: not there, or no answer, which is not an empty queue."""
    try:
        out = subprocess.run([loadcap, "status", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout
        return next((j for j in json.loads(out).get(kind, []) if j["label"] == label), {})
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


class Run:
    def __init__(self, label, command, cwd):
        self.label, self.loadcap = label, find_loadcap()
        self.child = subprocess.Popen(([self.loadcap, "run", "--label", label, "--"] if self.loadcap else []) + command, cwd=cwd, stdin=subprocess.DEVNULL)

    def cancel(self):
        self.child.terminate()

    def wait(self, show):
        """-> (exit code, had the command started? None: not known)"""
        while True:
            try:
                code = self.child.wait(2)
                break
            except subprocess.TimeoutExpired:
                job = find(self.loadcap, "jobs", self.label) if self.loadcap else {}
                if job:
                    why = ": " + job["reason"] if job["reason"] else ""
                    show("waits, number %s%s" % (job["position"], why) if job["state"] == "queued" else job["state"])
        # Only a failure needs a second look
        return code, find(self.loadcap, "ended", self.label).get("started") if self.loadcap and code else None
```

## Show that it waits

`loadcap status --json` answers in about a tenth of a second. Every 2 seconds is enough, and only while something of yours is there. Shortened:

```json
{
  "schema": 1,
  "snapshot_status": "fresh",
  "jobs": [
    {"id": "j_27bff4edf59e", "label": "npm test", "cwd": "/w/shop-search", "state": "running", "position": null, "reason": null},
    {"id": "j_1c15fe7220c2", "label": "setup fix-login #12", "cwd": "/w/shop-fix-login", "state": "queued", "position": 1,
     "reason": "waiting for CPU cores (16 of 18 asked for)"}
  ],
  "ended": [
    {"id": "j_9364e09a759b", "label": "setup search #11", "cwd": "/w/shop-search", "result": "cancelled", "started": false,
     "reason": null, "ended_at": "2026-12-31T14:26:01Z"}
  ]
}
```

- **What the agents build is in it too,** not only what your tool started. `cwd` is the folder where the command was started, with links resolved (on a Mac `/private/tmp`, not
  `/tmp`). So a list of worktrees can say at each one what runs or waits there.
- **`state`** is `queued`, `running` or `paused`; [the rest is rare](API.md#jobs). `reason` is English text for people, and `null` for a job that only waits
  for those before it.
- **Without an answer** there are no `jobs` and `ended`, `snapshot_status` isn't `"fresh"`, and the exit code is 1. Then show nothing, not an empty queue.
- **`cwd` and `ended` need loadcap 0.8.0 or newer.** With 0.7.1 the code above works, but can't say whether a failed command had started.
  [All fields](look.md#the-queue-for-other-tools-loadcap-status---json)
- Your user's terminal has the same: `loadcap run` says on stderr that it waits, at once and about every 30 seconds. `-q` turns that off.

## Cancel, and time limits

- **Send SIGTERM to `loadcap run`.** If it waits, it leaves the queue and ends with 143. If the command runs, the command gets the signal. SIGHUP (a closed terminal) and
  SIGINT (Ctrl-C) do the same; after SIGINT your tool sees "ended by a signal", which a shell shows as 130.
- **The command has a process group of its own.** A signal to the group of `loadcap run` reaches it all the same, because `loadcap run` passes it on. After
  SIGKILL loadcap itself ends the command: SIGTERM, and 5 seconds later SIGKILL. Wait for that before you delete the worktree, or don't use SIGKILL.
- **From another place,** such as a list of all jobs: `loadcap cancel ID`, `loadcap pause ID`, `loadcap resume ID`, with the `id` from the JSON. Ask your
  user first when it is a job that your tool didn't start.
- **Your own time limit counts the waiting too.** Start it when the state is `running`, or let loadcap do it: `--max-time 10m` ends the command 10 minutes after its start with exit
  code 124. Older than 0.8.0, loadcap doesn't know the option and ends with 2.
- **Don't want to wait for ever?** `--max-wait 5m` gives up with exit code 75. The command was not started, and [its place is kept](run.md#giving-up-after-a-while---max-wait) for 10 minutes.

## Did it fail, or did it never start?

You get the command's own exit code. loadcap adds a few of its own, and a command can return the same ones:

| Exit code | From loadcap | Only with |
|---|---|---|
| 1 | not started: cancelled while it waited, or it asked for more than this computer has | |
| 2 | not started: a wrong option | |
| 69 | not started: the queue, or something you asked for, isn't there | `--strict`, `--slot`, `--disk`, `--max-cpu`, `--max-ram` |
| 75 | not started: gave up waiting | `--max-wait`, or the user's `LOADCAP_MAX_WAIT` |
| 122, 124 | ended at its memory or time limit | `--max-ram`, `--max-time`, or the user's settings |
| 126, 127 | not started: it can't be run, or wasn't found | |
| 143 | your SIGTERM. Or `loadcap stop`, `loadcap cancel` or the [memory guard](architecture.md#the-swapram-guard) ended it while it ran; then it can also be the command's own code or 137 | |

**Look into `ended` before you tell an agent to repair a failed build.** `"started": false` means that no line of it ran: show "not started" and offer to run it again.
Three things to know:

- `result` is `done`, `failed`, `stopped`, `cancelled` (also your own SIGTERM while it waited, and `--max-wait`), `refused`, `not_started` or `unknown`.
  After your SIGTERM to a running command it is mostly `failed`, so remember that it was you.
- Only the 20 newest are there. A command that ran without the queue, because loadcap's background process didn't answer, isn't.
- `started` is `null` when nobody knows, for example because `loadcap run` was killed at a bad moment, and for jobs that didn't come from `loadcap run`.

## What stays as it is

From now on you can build on these. A test (`tests/unit/test_for_tool_makers.py`) fails when one of them changes. If one ever has to, the changelog says so a release before.

- `loadcap run [options] -- command`, with `--label`, `--cpu`, `--ram`, `--max-cpu`, `--max-ram`, `--max-time`, `--max-wait`, `--slot`, `--priority`, `--strict` and `-q`
- the exit codes above; loadcap writes only to stderr, so stdout is the command's
- SIGTERM, SIGINT and SIGHUP to `loadcap run`, as above
- `loadcap status --json`: the names and meaning of its fields while `schema` is 1. New fields and new values of `state` and `result` can come: ignore what you don't know
- `loadcap pause`, `resume`, `stop` and `cancel` with an id
- `loadcap --version`, which prints `loadcap 0.8.0`

**Not promised:** the words on stderr and in `reason`, the files in `~/.loadcap`, and the [HTTP API](API.md), which can change with each release.

Something missing for your tool? [Open an issue](https://github.com/Ibrahem-al/loadcap/issues/new/choose).
