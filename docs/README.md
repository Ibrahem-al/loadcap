# All pages, and who needs which

New here? [Install loadcap](../README.md#install), do the [quickstart](../README.md#quickstart), then
[connect your agents](agent-integration.md). That is enough for most people. The rest is for looking things up.

**Every day**

| You want to | Page |
|---|---|
| put a command in the queue: sizes, limits, slots, exit codes, `.loadcap.json`, Makefiles and Git hooks | [`loadcap run`](run.md) |
| keep the computer usable while agents build, by problem | [When several coding agents slow down your computer](control.md) |
| see what runs, what waited, what fills the disk, or put the queue in a status bar | [See what goes on](look.md) |
| solve a problem, or know what differs on Linux and Windows | [FAQ](faq.md) |

**Your agents**

| You use | Page |
|---|---|
| Claude Code, Codex or Gemini CLI: the hook, the rules, permission rules, the sandbox, MCP | [Connect your coding agents](agent-integration.md) |
| Codex, from a first try to removing it | [Using loadcap with Codex CLI](codex.md) |
| Cursor, Copilot CLI, opencode, Zed or another agent, or an app that runs several | [Works with](works-with.md) |
| agents in containers or dev containers | [Agents in containers](containers.md) |
| several Git worktrees, with one test database or one Cargo target folder | [Build in three Git worktrees](worktrees.md) |

**Only if you need it**

| You want to | Page |
|---|---|
| look up a setting, a variable or a file, lock your limits, or use another port | [Configuration](configuration.md) |
| run several CI runners on one machine | [CI runners](ci-runners.md) |
| offer loadcap in a tool of your own that starts agents or builds | [For tool makers](for-tool-makers.md) |
| pause and continue a training run | [Training client](training-client.md) |
| steer jobs on Colab or Kaggle, or show your dashboard to others | [Relay](relay.md) |

**Before you decide, and behind the scenes**

| You want to know | Page |
|---|---|
| what it gains and what it costs, measured | [Benchmark](benchmark.md) |
| what changes if you already have a lock or script of your own | [You already have a script for this](own-queue.md) |
| what other queues do | [Comparison](comparison.md) |
| how it works, and what it does to your processes | [Architecture](architecture.md) |
| what it protects against, and what it doesn't | [Security review](SECURITY_REVIEW.md) |
| how a script talks to it | [HTTP API](API.md) |
| how changes to loadcap are reviewed | [Reviewing](reviewing.md) |
| how a release is made, and which versions get repairs | [Releasing](releasing.md) |
| what comes next | [Roadmap](ROADMAP.md) |
