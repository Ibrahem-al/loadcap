---
name: setup
description: "Set up loadcap on this computer when the person asks for it: check what is there, show the install line for them to run, start the queue after a yes, and prove that it works."
disable-model-invocation: true
---

# Set up loadcap

This plugin only tells Claude when to use the queue. The queue itself is the free command-line tool `loadcap`, which is
installed separately. Take the person from here to a working queue: one line for them to paste, and one question. Until they
say yes, only look: start and change nothing. If they say no, stop, and say that commands go on running as before.

## 1. Look

```bash
uname -s; which loadcap brew pipx uv
```

What isn't found may still be in `~/.local/bin`, `/opt/homebrew/bin` or `/usr/local/bin`: look there too, and use the full path.

- **Not macOS or Linux, or a cloud session:** stop, and say that this plugin is of no use here.
- **`loadcap` is there:** run `loadcap status`. If it answers, go to step 4. If the coordinator isn't running, go to step 3.
- **`loadcap` is missing:** go on.

## 2. The install line: the person runs it

Don't run an install line yourself: that is for the person. The lines are in this plugin's `README.md`, two folders above this
file, under "Install". Take the one for Homebrew on macOS if `brew` is there, else the one for `pipx` or `uv`, whichever is
there. If none is, show all of the README's lines and stop.

Show that one line. Say that it gets `loadcap` from its public GitHub repository, and the Python packages it needs, into its
own environment, and that it can take some minutes. Ask them to paste it into a terminal and to say when it is done.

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

At its end, `loadcap init` offers more: rules and a hook for the agents on this computer. Leave that alone. It is the person's
choice, and this plugin works without it.

## 4. Prove it

```bash
loadcap run --cpu 1 --ram 0.1 --label "first job" -- sleep 15 &
sleep 3; loadcap status; wait
```

"first job" has to be in the list of active jobs, and there has to be no line that says the coordinator couldn't be reached.
Show the person that part.

End with this: from now on, Claude starts heavy commands such as `npm run build` through the queue. `loadcap status` shows
what runs and what waits. "Without loadcap, please" is enough to leave the queue out.
