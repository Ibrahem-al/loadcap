# Roadmap

loadcap 0.2 is early and macOS-first. This is the work planned next, roughly grouped.
Nothing here has a date. Each item will be tracked as a GitHub issue; ones marked "good first issue" or
"help wanted" there are a good place to start (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## Linux parity

- Fan and thermal readings from `hwmon`, so the fan limit works on Linux.
- A cgroup v2 / systemd slice backend for CPU limits and pausing, as an alternative to signal slicing (`--max-ram` has one). Background
  priority (throttle level 1) on Linux depends on it too:
  [what else was tried](architecture.md#background-priority-on-linux).
- GPU utilisation for NVIDIA and AMD GPUs.
- Pausing jobs before suspend through systemd-logind.

## More platforms and deployment targets

- Windows support (Job Objects for grouping, limiting and suspending processes).
- A relay that runs on hosts other than Vercel (a plain Node server, other serverless platforms).

## Integrations

- The hook that wraps heavy commands (Codex CLI and Claude Code today) for other agents that support hooks.
- A VS Code status bar extension.

## CLI and usability

- `loadcap doctor`: check the installation, helpers, service and configuration in one command.
- Default `--cpu`/`--ram` sizes for well-known commands when none are given.
- Small CLI edge cases (for example `loadcap run` when the wait is interrupted).

## Dashboard

- An accessibility pass (keyboard navigation, contrast, screen-reader labels), then translations.

## Packaging

- Wheels on PyPI through trusted publishing.
- A submission to Homebrew core (the tap `ibrahem-al/tap` updates itself after each release).
