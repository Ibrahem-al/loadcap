# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 0.7.x | yes |
| 0.6.x and older | no, please upgrade |

## Reporting a vulnerability

Please don't open a public issue. On GitHub, open the repository's **Security** tab and choose **Report a vulnerability**. Only the maintainer sees it.

Say what you found, how to reproduce it (a small script or request is best), what it allows, your `loadcap --version` and your system.
You get an answer in that thread, as soon as the maintainer can. The fix and an advisory are published together. Please wait for them, within
reason, before you write about it in public.

## Scope and security model

**By design, any program that runs on your computer can use loadcap, also one of another user of the same computer.** The API listens on `127.0.0.1` only
and has no password. Treat access to it like running code as you: don't give an agent in a sandbox access to `127.0.0.1:7777` unless you accept that.

These would be vulnerabilities:

- **From outside:** a web page or another computer can use the API, past the checks of `Host`, `Origin` and `Sec-Fetch-Site`.
- **Signals:** loadcap signals, stops or slows a process it should not, for example because a process id was used again. It may signal only
  what it has started, or what a job reported as its own, and compares the start time first. That guards against mistakes. It doesn't prove who is
  asking, so a local program that reports somebody else's process of yours is not covered.
- **`loadcap leftovers --stop`** lists as certain, or ends, something that a live agent session, a service or another program still uses.
- **From an agent's sandbox:** a sandboxed command does more through [the sandbox queue](docs/SECURITY_REVIEW.md#the-sandbox-queue) than queue
  and end a job of its own, ask for the size learned for a command, and read the short lists of jobs and limits. Examples: signalling a process that
  isn't its own child, acting on another job, changing a setting or a size learned outside the sandbox, making the coordinator run, open or write something of its
  choice, or stalling it. Asking for a lot and holding it for long is not one. `"sandbox_queue": false` in `~/.loadcap/config.json` turns this way off.
- **The agents' hook** runs outside the agent's sandbox: it starts something that a sandboxed command wrote.
- **Somebody else's repository, folder or archive** gets something run because loadcap looked at it: through `.loadcap.json`, an agent's settings in it, names of
  files, or Git settings. (`loadcap run` and the shims do start the command that you or your agent typed, with whatever its Makefile does.)
- **Relaunch while it is off:** the coordinator runs a command that came over the API. [Relaunch](docs/configuration.md#relaunch-allow_relaunch) lets Resume start an
  ended job again with its `resume_cmd`, as you and outside any sandbox. It is off unless you turn it on outside the API. While it is on,
  anything that reaches the API can run commands as you. (For a Kaggle job, Resume pushes a notebook to your Kaggle account and runs nothing locally.)
- **Data that leaves the computer:** private records, paths, tokens or local settings get into the public snapshot, or the relay token is sent anywhere
  but to your own `https://` relay. Without a relay (`public_site_url`) there is no snapshot.
- **The relay** (`relay/`): its tokens and permissions, and one cloud job that reads or writes another's data.

Not in scope: attacks that need code already running as your user, a local program that overloads loadcap, and problems that exist only in a
version you changed.

What the automatic checks cover is in [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).
