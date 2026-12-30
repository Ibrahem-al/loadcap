# Roadmap

loadcap is early and macOS-first. This is the work planned next, roughly grouped.
Nothing here has a date. Each item will be tracked as a GitHub issue; ones marked "good first issue" or
"help wanted" there are a good place to start (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## Linux parity

- A cgroup v2 / systemd slice backend for CPU limits and pausing, as an alternative to signal slicing (`--max-ram` has one). Background
  priority (throttle level 1) on Linux depends on it too:
  [what else was tried](architecture.md#background-priority-on-linux).
- GPU utilisation for NVIDIA and AMD GPUs.

## More platforms and deployment targets

- Windows beyond the [experimental first version](faq.md#does-it-run-on-windows): the hook for Codex and Claude Code,
  `--max-ram`, `loadcap leftovers`, `loadcap awake`, pausing before sleep, relaunching jobs, the training client, and use on real desktops over days.
- A relay that runs on hosts other than Vercel (a plain Node server, other serverless platforms).

## Integrations

- The hook that wraps heavy commands (Codex CLI and Claude Code today) for other agents that support hooks.
- A VS Code status bar extension.

## Dashboard

- An accessibility pass (keyboard navigation, contrast, screen-reader labels), then translations.

## Packaging

- Wheels on PyPI through trusted publishing. The release workflow has the step; it is not switched on yet.
- A submission to Homebrew core (the tap `ibrahem-al/tap` updates itself after each release).
