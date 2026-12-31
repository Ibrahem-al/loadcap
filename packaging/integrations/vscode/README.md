# loadcap for VS Code

Claude Code, Codex and other agents build and test at the same time, and your computer stands still or runs out of memory?
[loadcap](https://github.com/Ibrahem-al/loadcap) lets their builds take turns. This extension helps you set it up, and shows the queue in the
status bar: what runs, what waits and why.

![The status bar says: loadcap 1 running, 2 waiting (this project: no. 1). The menu lists the three jobs. The first in the queue is waiting for CPU cores.](https://raw.githubusercontent.com/Ibrahem-al/loadcap/main/packaging/integrations/vscode/queue.png)

The jobs in the picture are examples.

## The first minute

**The extension needs loadcap 0.6.0 or newer**, a free program of its own that runs on your computer. If it isn't there, the status bar says
`loadcap: set up`. Click it:

1. **Install loadcap and watch one job wait.** A line such as
   `brew install ibrahem-al/tap/loadcap && loadcap start && loadcap doctor` appears in a terminal. **It runs when you press Enter**, not before.
   Homebrew asks once whether you trust the formula. Without Homebrew it needs [uv](https://docs.astral.sh/uv/getting-started/installation/) or pipx with Git.
2. **Put a build in the queue.** This types `loadcap run --` with your project's own build, such as `npm run build`.
3. **Let your agents queue their builds by themselves.** This types `loadcap init`. It asks before it changes an agent's files.

The same steps, with explanations: `loadcap: First Steps` in the command palette. loadcap is experimental on Windows.

## The status bar

- **"this project"** is there when a waiting job was started in a folder that is open in this window, or below it. A worktree
  elsewhere doesn't count.
- **Point at it** for the cores and memory that the jobs that have started asked for; a paused one keeps them.
- **Click it** for the jobs, their place in the queue and what the next one waits for. The button at the right of a job pauses or
  resumes it. Below them: the dashboard, where the limits are, and pause or resume for all jobs.
- **Only commands started through loadcap are shown.** [Which ones your agents start that way](https://github.com/Ibrahem-al/loadcap#how-agents-use-it)

## Good to know

- **Another port than 7777:** set `loadcap.port`.
- **Privacy:** no telemetry, and nothing is sent to us or anybody else. The extension asks loadcap on `127.0.0.1` every 5 seconds, every 30
  while you use another window. To write the lines above, it looks whether loadcap, Homebrew, uv, pipx and Git are installed and which
  build files your project has.
- **It never runs a command by itself.** It doesn't install, start or stop loadcap without your Enter.
- **Don't want it in the status bar?** Right-click it and hide `loadcap`. To remove loadcap too:
  [uninstall](https://github.com/Ibrahem-al/loadcap#uninstall).
- **Remote-SSH, WSL, dev containers:** it runs there and shows the loadcap of that machine. If your own computer runs one on the same
  port, "Open dashboard" can't reach the other.
- **Tested** automatically in VS Code on macOS, Linux and Windows. [Tell us how it went for you](https://github.com/Ibrahem-al/loadcap/issues/6).

To change it: `extension.js` is all of it, without a build step. `node --test test.js` tests it, and F5 in VS Code tries it. To install your
own copy: `npx @vscode/vsce package` (Node.js 22 or newer), then `Extensions: Install from VSIX...` in the command palette.
