# Making a release

For the maintainer, and for anybody who has to go on with loadcap one day. Only the newest version gets repairs
([supported versions](../SECURITY.md#supported-versions)).

## Before the tag

1. In `CHANGELOG.md`, turn `Unreleased` into the version and its date. Every line is about what a user notices, and names who sent the change.
2. Set `__version__` in `loadcap/__init__.py`. The plugins, extensions, the MCP files and the website name the version too:
   `git grep -nF "0.7.0"`, with the old version, finds them. Leave the ones that tell history, such as the changelog.
3. In `SECURITY.md`, correct the supported versions.
4. Run the unit tests: they fail when a plugin or an extension still names another version. Nothing checks README.md, `docs/` and `site/` for that,
   so look at what `git grep` finds once more. `python3 scripts/check_site.py` checks the website's links.
5. Try the hooks with today's version of each agent: push the branch and `gh workflow run agents.yml --ref BRANCH`
   (about 10 minutes, more when something fails; away from `main` the issue is only printed). Read the table of the run, also when it is green:
   "not tried" means that nobody knows. It also runs every Monday and keeps one issue about what fails. GitHub switches such a schedule off after 60 days
   without a commit; the workflow's page then has a button to switch it on again.
6. Merge into `main`, and wait until CI is green on macOS, Linux and Windows.

## The tag

Push the tag `v` and the version. [The workflow](../.github/workflows/release.yml) stops if it isn't the version in the package. Otherwise it

- builds the package with the dashboard, and creates the release with its files and the checksum
- fills in the Homebrew formula and the Scoop manifest
- attaches the MCP bundle and lists it in the MCP Registry
- skips PyPI, which isn't set up

[The Homebrew tap](https://github.com/Ibrahem-al/homebrew-tap) looks for a new release once a day. To have it at once, start its "Update loadcap" workflow by hand.

## After the tag

1. Replace the workflow's one-line release notes: what to repair or do first, then what is new, who helped, and how to upgrade.
   For Windows it is different: wait until no job runs, `loadcap shutdown`, upgrade, `loadcap start`. With Scoop `scoop update` comes first.
2. Install it the way the [README](../README.md#install) says and run `loadcap doctor`.
3. If the release repairs a security problem, publish its advisory at the same time: who is affected, what can happen, what to do, and who found it.
   Put a line that points to the repaired version on top of the notes of each release that has the problem.
