# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 0.5.x | yes |
| 0.4.x and older | no, please upgrade |

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub private
vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**.

Include what you found, how to reproduce it (a minimal script or request is ideal), the loadcap version
(`loadcap --version`), your OS, and the impact you expect. Reports are handled on a best-effort basis by
the maintainer; you will get a reply in the advisory thread, and a fix and advisory will be published
once a fix is available. Please give a reasonable amount of time before disclosing publicly.

## Scope and security model

Useful context before you report:

- **The coordinator API binds `127.0.0.1` only and has no authentication by design.** Any program running
  as a user on the same machine can call it. That alone is not a vulnerability. Treat access to the API as
  equivalent to running code as you: do not give an agent you want to keep in a sandbox network access to
  `127.0.0.1:7777` unless you accept what the API can do (below).
- **`loadcap run` inside an agent's sandbox** that blocks `127.0.0.1` (Codex CLI's default one) queues through locks on
  a file in the loadcap home, not through the API. Through that a sandboxed process can queue one job for itself, ask
  what size was learned for a command, say which of its own child processes runs it, and end it, and nothing else. A way to do more is in scope: signal or slow
  a process that is not the caller's own child or a descendant of it, act on another job, change a setting or a learned
  size, make the
  coordinator run, open or write something of the caller's choice, or stall it. `loadcap status` in there reads one
  small file with the labels, states, places and reasons of the current jobs; a way to get more out of that file is in
  scope too. (Asking for a lot and holding it for
  long is not: that is what a queue is for.) `"sandbox_queue": false` in `LOADCAP_HOME/config.json` turns it off. The
  threat model is in [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md#the-sandbox-queue).
- It must not be possible for a **web page or a remote host** to drive the API. The coordinator checks
  the `Host` header (against DNS rebinding), the `Origin` header and `Sec-Fetch-Site`, and refuses
  framing. A way around these checks is in scope.
- loadcap sends signals only to process groups it launched itself or to a pid (or group) a job reported as
  its own (`"self_pid": true` / `"self_pgid": true`: the training client and `loadcap run` send these),
  bound to pid and creation time. This is a **safety invariant against accidental signalling** (stale or
  reused pids, ended jobs), not authentication: the coordinator cannot tell who sent a report, so a local
  process can report any of your processes as its own. A way to make loadcap **signal, stop or slow a
  process it should not** without such a local report (pid reuse, a race, a report from a web page or
  through the relay) is in scope.
- `loadcap leftovers --stop` is the one command that ends processes loadcap did not start: in the CLI, as you, after a
  question (or `--yes`). A way to make it list as certain, or end, something a live agent session, a service or another
  program still uses is in scope.
- **Relaunch runs a shell command.** A job registered with a `resume_cmd` can be relaunched by the
  coordinator when you press Resume after its process has exited: the coordinator runs that command with
  `/bin/sh` in the job's working directory, as you, outside any agent sandbox. Because the command arrives
  over the unauthenticated API, this is **off by default** and can only be turned on outside the API
  (`LOADCAP_ALLOW_RELAUNCH=1` in the service's environment, or `"allow_relaunch": true` in
  `LOADCAP_HOME/config.json`, read at startup); `PUT /settings` refuses to change it. With it on, anything
  that can reach the API can run commands as you. A way to get a command run while it is off is in scope.
  (A Kaggle job's `resume_cmd` is never run locally: it must be a notebook folder or slug, which the
  coordinator pushes to your Kaggle account with the `kaggle` CLI, when Kaggle is set up.)
- Nothing leaves the machine unless you deploy the optional relay and set `public_site_url`. A way to get
  **private data into the public snapshot** (records marked private, paths, tokens, local-only settings),
  or to make the coordinator **send the relay token** anywhere other than the configured `https://`
  relay, is in scope.
- The code in `relay/` is in scope: token handling, authorization of its routes, and anything that lets
  one cloud job read or write another job's data.
- Out of scope: attacks that require already running code as your user, denial of service by a local
  process, and problems that exist only in a deployment you modified.

The classes of issue the regression checks cover are listed in
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).
