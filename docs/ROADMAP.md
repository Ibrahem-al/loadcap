# Roadmap

loadcap 0.1 is early and macOS-first. This is the work planned after the first release, roughly grouped.
Nothing here has a date. Each item will be tracked as a GitHub issue; ones marked "good first issue" or
"help wanted" there are a good place to start (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## Linux parity

- Fan and thermal readings from `hwmon`, so the fan limit works on Linux.
- A Linux background-priority backend for throttle level 1 (today a no-op without macOS `taskpolicy`):
  `SCHED_IDLE`, `ionice`, or cgroup weights.
- A cgroup v2 / systemd slice backend for limits on CPU and memory, as an alternative to signal slicing.
- GPU utilisation for NVIDIA and AMD GPUs.
- Pausing jobs before suspend through systemd-logind.
- Running the throttle regression suites on Linux and fixing what they find.

## More platforms and deployment targets

- Windows support (Job Objects for grouping, limiting and suspending processes).
- A relay that runs on hosts other than Vercel (a plain Node server, other serverless platforms).

## Integrations

- Agent hooks that wrap heavy shell commands in `loadcap run` automatically, where agents support hooks.
- An MCP server exposing loadcap's status and controls as tools.
- A VS Code status bar extension.
- A Prometheus / OpenMetrics endpoint for machine and queue metrics.

## CLI and usability

- `loadcap doctor`: check the installation, helpers, service and configuration in one command.
- Default `--cpu`/`--ram` sizes for well-known commands when none are given.
- Clean up leftover names from the private tool loadcap was extracted from, and small CLI edge cases.

## Dashboard

- An accessibility pass (keyboard navigation, contrast, screen-reader labels), then translations.

## Packaging

- Wheels on PyPI through trusted publishing.
- Homebrew tap automation, then a submission to Homebrew core.
