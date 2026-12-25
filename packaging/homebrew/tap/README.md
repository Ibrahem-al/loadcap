# Ibrahem-al/homebrew-tap

Homebrew formulae for [loadcap](https://github.com/Ibrahem-al/loadcap), a local compute governor for
parallel AI coding agents and heavy dev builds.

```bash
brew install ibrahem-al/tap/loadcap
loadcap init
```

Before `brew uninstall loadcap`, run `loadcap uninstall` to remove the background service.

## How updates arrive

`.github/workflows/update.yml` looks at the latest loadcap release once a day. A release carries its own
filled-in `loadcap.rb`; when its version differs from the one here, the workflow installs and tests it on
macOS and Linux and commits it if that passes. No token from another repository is involved.

Run it by hand with `gh workflow run update.yml`. GitHub disables scheduled workflows in a public
repository after 60 days without activity; re-enable it from the Actions tab if that happens.
