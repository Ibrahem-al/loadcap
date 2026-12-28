## What and why

<!-- What does this change, and why? Link the issue it addresses, if any (e.g. "Fixes #12"). -->

## How it was tested

<!-- The commands you ran and on which OS. You don't need the full suite: GitHub runs it here.
     Tests must use isolated instances, never port 7777 or ~/.loadcap. -->

- [ ] The tests for this change pass, and fail without it (OS: )
- [ ] `ruff check .` passes
- [ ] Dashboard changes: `cd web && npm run build`, and `npm run build:public && npm run check:public` if the public page could be affected

## Checklist

<!-- Leave out what doesn't apply. -->

- [ ] Docs updated (`docs/`, `README.md`) where behaviour or settings changed
- [ ] A line in `CHANGELOG.md` under `Unreleased` if users will notice the change, with your name
- [ ] Signals are sent only through `_signal_job` or `_throttle_signal`, and nothing new can leave the machine outside the public snapshot allowlist
- [ ] If a coding agent helped: which one
