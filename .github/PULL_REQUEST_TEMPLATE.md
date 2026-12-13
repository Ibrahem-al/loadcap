## What and why

<!-- What does this change, and why? Link the issue it addresses, if any (e.g. "Fixes #12"). -->

## How it was tested

<!-- Commands you ran and on which OS. Tests must use isolated instances, never port 7777 or ~/.loadcap. -->

- [ ] `make test` passes (OS: )
- [ ] `make lint` passes
- [ ] Dashboard changes: `cd web && npm run build`, and `npm run build:public && npm run check:public` if the public page could be affected

## Checklist

- [ ] New behaviour has tests; safety-relevant changes (signals, throttling, the guard, what is published) have a regression check
- [ ] Signals are sent only through `_signal_job` or `_throttle_signal`
- [ ] Nothing new can leave the machine outside the public snapshot allowlist
- [ ] Docs updated (`docs/`, `README.md`) where behaviour or settings changed
- [ ] `CHANGELOG.md` updated under `Unreleased` for user-visible changes
