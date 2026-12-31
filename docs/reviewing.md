# Reviewing a pull request

A checklist for whoever reviews a change to loadcap, and for authors who want to know what will be looked at.
Leave out what doesn't apply.

## Read

- [ ] The issue first, then the whole diff. Does the change do what the issue asks, and nothing else?
- [ ] Read a diff from somebody new before you start its checks or run it on your machine: both run its code.
      Look twice at `.github/`, `scripts/`, `pyproject.toml` and `web/package.json`.
- [ ] Python 3.9 can run it, and there is no new runtime dependency.
- [ ] Signals are sent only from the places named under [Code style](../CONTRIBUTING.md#code-style). Nothing new can leave the
      machine outside the public snapshot's allowlist.
- [ ] Tests start their own coordinator and never touch port 7777 or `~/.loadcap`. They wait for something to happen, not for
      a number of seconds.
- [ ] README, `docs/` and `--help` still say what the program does. `CHANGELOG.md` has a line that a user understands, with the
      contributor's name.

## Try

- [ ] The new test passes, and fails without the change. In a clean checkout of the pull request, with the test's own path:

  ```bash
  .venv/bin/python -m pytest -q tests/unit/test_cli.py
  git fetch https://github.com/Ibrahem-al/loadcap main
  git restore --source="$(git merge-base FETCH_HEAD HEAD)" -- loadcap    # the code as it was before
  .venv/bin/python -m pytest -q tests/unit/test_cli.py                   # the new test has to fail
  git restore loadcap                                                    # the change is back
  git status --short                                                     # empty; if not, delete the old files it lists
  ```

- [ ] The command itself, [with a temporary coordinator](../CONTRIBUTING.md#try-the-cli-by-hand-optional): the case from the
      issue, one case next to it, and one that must stay as it was.
- [ ] For a system you don't have, say so. The checks on GitHub cover macOS, Linux and Windows, but not everything on each.
      For a change in `docs/` alone they check only the website and its links to these files, so follow the commands and links
      in the text yourself.

## Write

Send it as a review on GitHub (**Files changed**, then **Review changes**) before the merge, not as a comment after it.

- Say what you read, what you ran and on which system, and what came out. "Looks good" helps nobody.
- Put a remark on the line it is about. Say whether it has to change before the merge or is only an idea.
- **Request changes** only for something that has to change. For a small slip, offer to fix it on the branch, and say what you
  changed.
- If you push to the branch after your review, look at the new diff and add a line about it.
- Your own pull request can't be approved by you. Write what you tried and what you are unsure of as a comment review, and
  don't call it an independent one.
- If a coding agent did the review, say so.

Two or three sentences are enough for a small change. Merge when the review is there and the checks are green.
Look at the pull request once more right before: somebody else may have written a review in the meantime. Answer it, also when nothing has to change.
