---
name: setup
description: "Set up loadcap on this computer when the person asks for it: check what is there, show the install line for them to run, start the queue after a yes, and prove that it works."
disable-model-invocation: true
---

# Set up loadcap

The plugin only puts heavy commands in a queue. The queue itself is the free command-line tool `loadcap`, which is
installed separately. Take the person from here to a working queue: one line to paste and one question. Until they say yes, only
look: start and change nothing. If they say no, stop, and say that commands go on running as before.

## 1. Look

```bash
uname -s; which loadcap brew pipx uv
```

What isn't found may still be in `~/.local/bin`, `/opt/homebrew/bin` or `/usr/local/bin`: look there too, and use the full path.

- **Not macOS or Linux, or a cloud session:** stop. The plugin's hook doesn't work on Windows, and in the cloud there is
  nothing to share.
- **`loadcap` is there:** run `loadcap doctor --quick`. If the coordinator and the login service are `ok`, go to step 4.
  Otherwise only `loadcap init` is missing: go to step 3.
- **`loadcap` is missing:** go on.

## 2. The install line: the person runs it

Don't run an install line yourself: that is for the person. The lines are in this plugin's `README.md`, two folders above this
file, under "Install". Take the one for Homebrew on macOS if `brew` is there, else the one for `pipx`
or `uv`, whichever is there. If none is, show all of the README's lines and stop.

Show that one line. Say that it gets `loadcap` from its public GitHub repository, and the Python packages it needs, into its
own environment, and that it can take some minutes. They can paste it into a terminal, or type it here with `!` in front. Ask
them to say when it is done.

Then look for `loadcap` again. If the shell doesn't find it, use its full path, often `~/.local/bin/loadcap`.

## 3. Start it, after a yes

Say what `loadcap init` does, and how to undo it:

- it creates `~/.loadcap`, builds two small helpers there on a Mac with Apple's Command Line Tools, and starts the
  coordinator, now and at every login. No root, no account, no telemetry. With `loadcap start` instead, it runs now and not at
  login;
- to undo it: `loadcap uninstall --purge`, then `brew uninstall loadcap`, `pipx uninstall loadcap` or
  `uv tool uninstall loadcap`.

Ask: may I run `loadcap init`? Wait for the answer. After a yes run exactly that. In a sandbox, ask to run it outside: it needs
the home folder. If it fails, show the error and stop. Don't try another way without asking.

Don't run `loadcap agents install`, even though `loadcap init` mentions it: this plugin already brings the hook and the skill.

## 4. Prove it

Run `loadcap doctor`. It starts two tiny jobs, and the second has to wait for the first. Show the person the lines from
"Two tiny jobs" to `ok     queue`, and anything marked `TO DO`. Leave out a note that this agent does not know about loadcap
yet: `doctor` can't see every way the plugin is installed. (`doctor` came with loadcap 0.5.0. If it is unknown, say that
this loadcap is older and has to be upgraded the way it was installed.)

End with this: from now on, heavy commands such as `npm run build` wait for their turn, in this session too.
`loadcap status` shows what runs and what waits, and `LOADCAP_HOOK=off` in front of a command leaves the queue out.
