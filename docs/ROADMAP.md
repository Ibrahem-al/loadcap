# Roadmap

What is planned next. Nothing here has a date. The [open issues](https://github.com/Ibrahem-al/loadcap/issues) marked "good first issue" or
"help wanted" are a good place to start ([how to](../CONTRIBUTING.md)).

## Linux parity

- CPU limits and pausing through cgroups v2, instead of stopping and continuing jobs (`--max-cpu` and `--max-ram` use them already). Background
  priority depends on it too: [what else was tried](architecture.md#background-priority-on-linux).

## More platforms and deployment targets

- Windows beyond the [experimental first version](faq.md#does-it-run-on-windows): the queue inside Codex's sandbox,
  `loadcap leftovers`, `loadcap awake`, pausing before sleep, relaunching jobs, the training client, and days of real use.
- A relay that runs on other hosts than Vercel, such as a plain Node server.

## Integrations

- A hook for another agent, when [somebody who uses it asks or it can be tried without an account](../CONTRIBUTING.md#ground-rules), and it is known how a changed command meets the
  permission rules ([today's list](works-with.md)).
- The [VS Code extension](../packaging/integrations/vscode/README.md) in the marketplaces. Until then you install it by hand.

## Dashboard

- Accessibility (keyboard, contrast, screen readers), then translations.

## Packaging

- Wheels on PyPI. The release workflow has the step; it is not switched on yet.
- A submission to Homebrew core. The tap `ibrahem-al/tap` updates itself after each release.
