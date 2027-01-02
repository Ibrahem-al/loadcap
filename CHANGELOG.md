# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `loadcap fan` accepts RPM units too, such as `3000rpm` or `3000 RPM`. Thanks to @infokabir0616 (#332).
- The dashboard shows each job's id in its local details. Thanks to @h55n (#358).
- `--max-wait` and `--max-time` accept times like `1h30m` and `2m30s`. `awake -m` and `--est` accept `1h30m` too. Thanks to @JoelObinnaEze (#356).
- `loadcap pause`, `resume`, `stop`, `cancel` and `stop-after-save` take several jobs: `loadcap cancel ID ID`. Thanks to @alessiocapelli9-max (#267).
- VS Code extension: a project with Maven's wrapper is built with `./mvnw` instead of `mvn`, which may not be installed. Thanks to @liu-yanhwr (#269).
- `loadcap run --est` reads `90m` and `1.5h` too, as `--max-time` does. Thanks to @h55n (#273).
- `loadcap pause --all` and `loadcap resume --all`, as the dashboard's buttons do. Thanks to @alessiocapelli9-max (#284).
- `loadcap top`: Home or `g` chooses the first job, End or `G` the last one, and Page Up and Page Down move by ten. Thanks to @4onv (#282).
- `loadcap slots set` and `loadcap slots remove` name the command that brings back what was set before. Thanks to @JoelObinnaEze (#287).
- `loadcap status --json` says since when each job runs or waits, in `since`. Thanks to @JoelObinnaEze (#297).
- `loadcap kill ID`, `rm ID` and seven others name the command that loadcap has for it: `loadcap stop ID`. Thanks to @JoelObinnaEze (#299).
- `loadcap doctor --json` prints the report for scripts. Thanks to @JoelObinnaEze (#301).
- `loadcap disk` also finds the build folders of Elixir, OCaml, Dart, Angular and Haskell. Thanks to @JoelObinnaEze (#306).
- `loadcap limits when` takes hours with am and pm: `9am-5pm`. Thanks to @JoelObinnaEze (#314).
- `/loadcap-queue` in Claude Code 2.1.287 or newer: loadcap's plugin shows [beside the chat](docs/look.md#beside-the-chat-in-claude-code-loadcap-queue) what builds, what waits and why, and what agents left running (#292).
- Windows: `loadcap awake` works, and a command of `loadcap run` keeps the computer from going to sleep by itself while it runs, as on macOS. A closed lid, and on battery many newer laptops, still sleep (#291).
- Windows: `loadcap leftovers` works. It lists the dev servers, MCP servers, test runs and browsers that agents left running, and `--stop ID` ends one. Windows can't ask a program to end, so it [ends at once](docs/architecture.md#leftovers) (#291). Thanks to @JoelObinnaEze for trying it in a virtual environment (#321).
- `loadcap leftovers` also knows React Router, Vercel, Netlify, Trunk, Zola, Quarto and Laravel. Thanks to @JoelObinnaEze (#320).
- `loadcap awake --off` says so when the computer wasn't kept awake. Thanks to @JoelObinnaEze (#323).
- Waybar: a paused job says in words who paused it, such as `by hand` or `by the memory guard`. Thanks to @infokabir0616 (#329).
- Waybar: jobs of the same name in different folders show their folder. Thanks to @NamanGarg2075 (#331).
- `loadcap run --disk` and `loadcap limits --keep-disk` read terabytes too: `1TB`. Thanks to @Udbhaw08 (#345).
- Tab completion [for Bash](docs/run.md#tab-completion): commands, options, job IDs, and the command behind `loadcap run --`. Thanks to @Udbhaw08 (#348).
- The docs have lines that show the queue [in a Bash prompt](docs/look.md#one-line-for-a-status-bar-or-prompt-loadcap-status---line). Thanks to @Udbhaw08 (#347).
- The dashboard has an icon in the browser tab. Thanks to @vishnuvarma07 (#349).
- The website [measures how much memory eight coding agents take](https://ibrahem-al.github.io/loadcap/memory-of-coding-agents/) over 300 commands, with the script and the raw data.

### Changed

- `loadcap run --priority` and `loadcap priority` explain what 1, 2 and 3 mean if you give an invalid value. Thanks to @JoelObinnaEze (#355).
- `loadcap init` ends with a command to try, and says more briefly what happens where a build asks for more memory than is free.

### Fixed

- A Gradle build no longer waits for memory that an idle Gradle daemon holds and that the build is about to use (macOS, Linux). On small computers the queue could stand still for that
  as long as the daemon lived, up to three hours.
- A job in a build folder is shown with its project: `app/build` instead of `build`.
- `loadcap hook claude`, `codex` and `gemini` name the command that sets those up, instead of only refusing. Thanks to @JoelObinnaEze (#266).
- `loadcap init --agents cursor` names the command that sets up Cursor, and so for the eight others that have one. Thanks to @empanadacomun (#288).
- `loadcap project init --help` shows the help instead of an error, also with `check` and `trust`. Thanks to @Sinchu-xD (#277).
- `loadcap disk` finds CMake's build folders whatever their name is, such as CLion's `cmake-build-debug`. Thanks to @Sinchu-xD (#278).
- VS Code extension: in a package of a monorepo, the build line names the package manager whose lock file is nearest, not always npm. Thanks to @4onv (#279).
- `loadcap shims` on Windows names a command that works.
- Windows: `loadcap leftovers` no longer hides a program that reused the process id of an ended console (#354).
- Windows: a command of `loadcap run` sometimes started two seconds late, and `loadcap resume` or `cancel` could fail on a busy computer: the coordinator's answer was lost when
  it came before the whole request had arrived.
- The pages say how to get a release with mise on its first day, and how to run the shared queue for containers with Podman.

## [0.8.1] - 2027-01-02

Only security repairs. What to do after the upgrade:

- **Everybody:** `loadcap shutdown`, then `loadcap start`.
- **If you have [a relay](docs/relay.md) of your own:** look at its address in `loadcap doctor`. 0.8.1 keeps the one that it finds. If it isn't yours, [set yours](docs/relay.md#configuring-loadcap) with `relay_url` and change the token.
- **If you use loadcap's extension in Gemini CLI:** `gemini extensions update loadcap`, then start Gemini CLI again.

The first three have [an advisory](https://github.com/Ibrahem-al/loadcap/security/advisories) that says who is affected.

### Security

- The relay token stays with the address of your relay. Before, a program on your computer could have it sent to another one. To move your relay, also set
  [`relay_url`](docs/relay.md#configuring-loadcap) in `config.json`.
- Numbers of a cloud job no longer go into the curve of another job. A name that is another job's label, or that another session or tab uses, gets the job's id added.
  [To go on with a curve](docs/training-client.md), give the new job the same label. A `|` in the name of a cloud job's metric becomes a `/`.
- Gemini CLI: loadcap's extension reads an administrator's settings also where `GEMINI_CLI_SYSTEM_SETTINGS_PATH` and `GEMINI_CLI_SYSTEM_DEFAULTS_PATH` say they are, and in
  `system-defaults.json`. A rule in there now holds for commands that loadcap would queue.
- The database and the logs are for you alone, also when `LOADCAP_HOME` names a folder that others can read. The first start closes those that are there already. `~/.loadcap` itself was private before.
  On Windows nothing changes: files there have the rights of the folder.
- `loadcap status`, `start`, `doctor` and `leftovers` show what other programs and file names give them as plain text, so that none can change what your terminal shows.
- The reason of a job that couldn't start hides credentials as its label does. Reasons that are in the history already stay as they are.

## [0.8.0] - 2027-01-01

**Did you save a hook file with `loadcap hook NAME --write`** (Cursor, Copilot CLI, opencode, Kilo Code, Cline, Antigravity, Qwen Code)? Run that command again after the upgrade.
It renews the file, which doesn't change by itself. `loadcap doctor` names the files. If a file has other hooks too, loadcap leaves it alone and says which part to replace by hand.
Plugins and extensions have the hook in them, too: update them with the agent's own command.

### Security

- macOS: the agents' hooks could start a `python3` or `loadcap` that a sandboxed command had put into the project, when `PATH` named the project's folder with other capitals than the
  folder has (`~/code/shop` and `~/code/Shop` are one folder on a Mac). It also needed a computer without those programs in the usual places. The hooks compare the folders themselves now.
- Claude Code: your deny and ask rules that name an argument, such as `Bash(cargo build --release:*)`, didn't hold for `MODE=--release; cargo build $MODE` when loadcap's hook had put that build
  into the queue. Without loadcap, Claude Code puts in the value and refuses, or asks. The hook now leaves such a line alone, so your rule decides.
  The same for a rule with a full path, such as `Bash(/Users/me/.cargo/bin/cargo build:*)`, and `$HOME/.cargo/bin/cargo build`, and for rules that an app gives Claude Code with
  `--managed-settings` or that a skill has in `disallowed-tools`. And an allow rule such as
  `Bash(/opt/homebrew/bin/* /Users/me/*)` no longer lets `cargo build --target-dir $HOME/x` pass without a question.
- The agents' hooks leave a command alone as soon as a deny or ask rule of yours could mean it, however it is written, and count the rules of a device management profile on a Mac.
  In the other agents too, a rule such as `/opt/homebrew/bin/*` can no longer allow a command only because `loadcap run` stands in front of it.
- Every program that may read `~/.loadcap`, also a command in an agent's sandbox, could lock loadcap's database and so stop the queue. loadcap now goes on in memory, and `loadcap status`
  and `loadcap doctor` name that program. While it holds the lock, loadcap still can't start, but says at once which program to end.
- While loadcap is off, another user's program on its port could give `loadcap run` slots that it hadn't asked for, and print control characters in your terminal.

### Added

- `loadcap overlaps` reads the logs of Claude Code and Codex on your computer and says [how often their builds and tests ran at the same time](docs/look.md#before-you-use-it-loadcap-overlaps),
  also before you use loadcap. The logs hold your prompts too: it takes only the commands, their folders and times, and sends nothing. It says how many calls it couldn't judge or ran a script of yours, and how many
  loadcap's hook would have queued: the hook leaves lines with a heredoc or a loop alone.
- `loadcap init` can also show the queue in Claude Code's status line, if you have none. Later: `loadcap agents install --claude --status-line`.
- `loadcap run --max-time 40m`, or `"job_max_minutes": 40` in `config.json` for every job: a command that hangs [is ended](docs/run.md#a-time-limit) and its place is free again. Waiting doesn't
  count. Off unless you set it.
- `loadcap limits --start-below 70`: new jobs wait [while other programs use more than 70% of the CPU](docs/run.md#while-other-programs-keep-the-computer-busy). If that lasts, one job starts
  every five minutes. Off unless you set it.
- `loadcap report` answers ["Did the queue help?"](docs/look.md#look-back-loadcap-report): which waits were needed, which were for nothing, and which it can't judge. `loadcap report --share`
  prints only those sums, without names, commands or folders.
- `loadcap hook crush --write` and `loadcap hook pi --write` queue heavy commands in [Crush](docs/works-with.md#crush) and [Pi](docs/works-with.md#pi), on macOS and Linux.
- Linux: agents in Docker, Podman or dev containers can wait in the computer's queue, through [one read-only folder](docs/containers.md) and without an open port.
- `loadcap status` says which value of a slot a job holds, such as `gpu=1`.
- `loadcap init` and `loadcap doctor` tell a new user how many builds fit on this computer at once, so what they will notice of loadcap. `loadcap hook` on Windows names the rules to use instead.
- `loadcap doctor` and `loadcap init` name each hook file that an older loadcap wrote, for you or in the project, with the line that renews it, or the part to replace when the file has other hooks too.
- `loadcap limits` shows the time limit of each run, and says when loadcap must be restarted before it knows a new setting.
- Windows: the hook queues far more PowerShell lines (`$env:CI = '1'; ...`, `& ...`, `if ($?) { ... }`, `2>&1 | Select-Object -Last 20`, `-p:X=Y`, after `Activate.ps1`). `loadcap status` in Codex's `elevated` sandbox no longer promises a queue.
- `loadcap run` says `asks the queue for 4 cores and 4 GB` instead of `leasing 4 cores and 4 GB`, which sounded like a limit.
- In Claude Code, the first command that may have to wait tells you once how to see the queue in the status line.
- `loadcap status --json` has the folder of each job (`cwd`) and the 20 newest that ended (`ended`), with `started`: whether the command ran at all (`null`: not known).
- Docs: [for makers of tools that start agents or builds](docs/for-tool-makers.md), with code for shell, TypeScript, Go, Rust and Python; [training runs on one or two graphics
  cards](docs/run.md#graphics-cards), and when another queue fits better; [what works on nine Linux systems](docs/faq.md#does-it-run-on-linux), and [how to install with Nix](docs/faq.md#nixos-and-nix).
- Website: eight more pages in ["Can I run two of these at the same time?"](https://ibrahem-al.github.io/loadcap/run-two-at-once/), for Astro, Nuxt, SvelteKit, esbuild, Rollup, Rspack, Parcel, Tailwind, Expo, Wrangler, lint-staged, oxlint, Stylelint, Knip, Changesets, Drizzle Kit, Knex, goose, golang-migrate, dbmate, Sphinx, MkDocs, Docusaurus, VitePress, coverage.py, Black, isort, Pylint and Pyright.
- Website: [several GitHub runners on one machine](https://ibrahem-al.github.io/loadcap/several-github-runners-one-machine/): how many, what keeps a runner online when memory runs out, and when loadcap helps.

### Changed

- `loadcap run` starts faster: 5 ms less for every command, and about 17 ms less for one with a path or a long name with a digit in it. The agents' hook is 2 ms faster in apps.
- The [dashboard](docs/look.md) begins with one sentence about what goes on, leaves out empty lists, and has a card "Today": how many jobs waited and how long, and what ended last. Before the first
  job it says how many builds fit at once.
- Codex shows loadcap's hook as `loadcap: queue for heavy commands` when it asks for trust, no longer as an unnamed one. Hooks that you already trust stay as they are.
- Setting up Claude Code warns of its answer "don't ask again for: loadcap run *", which would allow every command. `loadcap shutdown` says what becomes of jobs that run or wait. `loadcap init`
  says how many builds fit also after your first job. With little memory free, `loadcap doctor` no longer says that a build starts after 30 s when it wouldn't.

### Fixed

- Python 3.9 to 3.11: `loadcap run make --max 3` ended with "ambiguous option" instead of running, because the command's own option could be short for two of loadcap's.
- Ctrl+C in the first moment of `loadcap run` no longer leaves a job that is listed as running for up to 12 seconds.
- Linux: a command in a container that runs with another group than loadcap's says after 2 seconds why it isn't queued.
- Linux: in Kilo's sandbox and with Gemini CLI's `security.toolSandboxing` heavy commands wait in the queue. Before, each lost 10 seconds and then ran without it. Restart loadcap once after
  the upgrade.
- `loadcap hook NAME --write` renews a file that an older loadcap saved. Before, it did that only for Cursor. If the old line has to stay, because the file has other hooks too, it says so.
- A job no longer stays open when its process number has gone to another program.
- A `loadcap run` that is killed while the coordinator hangs no longer says "running" for 10 minutes.
- Linux: loadcap no longer takes a program outside for a job in a sandbox with its own process numbers, and no longer ends waiting jobs of other users where `/proc` hides their processes.
- A command in a sandbox no longer leaves the queue because another container can't be seen, and `loadcap run` goes on when loadcap restarts while the disk is full or its database is locked.
- `loadcap run` could, very rarely, crash (SIGSEGV) right after its command had ended, and report that instead of the command's exit code. The cause is a fault in Python before 3.14.
- A setting changed at the moment when the disk fills up is kept, and after a full disk the history is written back within about 6 seconds instead of a minute.
- macOS: after an upgrade `loadcap doctor` no longer asks for `loadcap init` when the helpers are the same. (After this upgrade it can ask once more.)
- Windows: the instructions for an upgrade are right for uv and Scoop.
- NixOS: loadcap's login service finds `nvidia-smi`, `gdbus` and `systemd-inhibit`, so jobs pause before sleep there too. Run `loadcap init` once.
- CI runners: a build that ignores the cancel signal keeps its place in the queue until it has really ended, and is ended after 5 seconds.

### For people who work on loadcap

- Every Monday a workflow tries the newest version of each agent that has a hook, on Ubuntu and macOS. What no longer works becomes an issue.
- The steps in CONTRIBUTING.md were run on a clean Ubuntu and on Windows, and what failed there is repaired. `tests/instance.py --dev` starts a coordinator for work on the dashboard.

## [0.7.1] - 2026-12-31

**If you use Cursor, run `loadcap hook cursor --write` again after the upgrade.** The line that loadcap 0.6.0 to 0.7.0 wrote makes Cursor's agent refuse every command. `loadcap doctor` tells you if yours is the old one.

### Fixed

- Cursor: after `loadcap hook cursor --write`, Cursor's agent refused every command with "syntax error", even `ls` (since 0.6.0).
- In a sandbox without network, loadcap no longer only advises another data folder: it says that nothing is wrong.
- A job whose size loadcap guessed no longer waits over a rounding error, while one of lower priority passes it.
- After the clock is set back, new processes of a slowed job are limited and get their priority back, and cloud notebooks and the GPU display go on.
- Pause right after a wake no longer makes a waiting or just killed `loadcap run` ask for a relaunch.
- Windows: a command that got the process id of one that had just ended could, very rarely, not be paused or stopped. loadcap said "another program has taken the name".

## [0.7.0] - 2026-12-31

loadcap is easier to install and to understand on the first day, and three faults that stopped people completely are repaired: on Windows the coordinator could stop answering, on a server with
little memory every command was refused, and Codex's hook stayed off when you followed our words. After the upgrade, `loadcap doctor` says whether Codex trusts the hook.

### Added

- `loadcap slots --json`, for scripts. Thanks to @Ankitkumar1141.
- `loadcap awake -m` also reads `2h` and `90m`. Thanks to @jamalstingray.
- Install with one line, on a computer without Homebrew, pipx, uv, Git and Python (macOS, Linux, Windows).
- `"job_nice": 10` in `config.json` starts every job at a lower priority, so that your editor goes first.
- `loadcap run --cpu all` waits until it has all cores that jobs may use, for a benchmark.
- A page for people who already have [a lock or queue script of their own](docs/own-queue.md).
- The VS Code extension helps you install loadcap, watch one job wait and queue your first build. It types the lines into a terminal, and you press Enter.

### Changed

- `loadcap init` says when only a new terminal finds the command.
- The first day: loadcap says which key makes Codex trust the hook, when a quick command isn't queued, and what to do when nothing was ever queued. It answers `loadcap logs`, `update` and `dashboard`, and `loadcap doctor` sees the plugin of Copilot CLI.
- `loadcap priority` and `loadcap stop-after-save` without a job say which jobs there are. Thanks to @infokabir0616.
- **`loadcap status` and `loadcap report` stay fast after a busy week.** Both got slower with each job that had run: with 35,000 jobs in seven days, `status` took 1.8 s on a busy Mac. Now it takes
  0.3 s, and the dashboard's older pages, `loadcap top` and the coordinator with many waiting jobs need less, too.
- `GET /state` lists the newest 300 ended sessions and those of the jobs, tabs, leases and events in it, not all of the last 24 hours. `GET /sessions` still has them all.

### Fixed

- `loadcap uninstall` ends `loadcap awake` too; the computer stayed awake for up to eight hours. Thanks to @isMeeet.
- Windows: the coordinator no longer goes deaf when a client connects and is gone at once. It ran on, but answered nobody until it was started again.
- Jobs start on a server or in a container with less than 4 GB of memory. With 1.5 GB or less every command was refused, and with 2 GB the first run waited half a minute.
- When the computer's clock is set back, new jobs no longer overtake those that wait, a place kept by `--max-wait` stays, and a client that is gone gives its lease back.
- A command that ended by itself in the moment it was paused is no longer reported as stopped, with exit code 143, and Resume does not start it again.
- When loadcap was killed and two waiting commands started it again at the same moment, its pid file could name the one that had ended.
- A job that asks for its place in the moment the disk fills up waits in the queue instead of running outside it.

## [0.6.2] - 2026-12-31

Three security repairs, and on Windows the commands that Claude Code runs in Git Bash now queue. If you saved a hook file for Cursor, Antigravity, Copilot, Cline or Qwen Code, delete it
after the upgrade and run `loadcap hook NAME --write` again. The plugin is updated separately (`claude plugin marketplace update loadcap`, then `claude plugin update loadcap@loadcap`).

### Added

- The agents' hook looks into `Makefile` and `justfile`: `make test` and `just ci` wait for their turn when they start something heavy.
- Builds that IntelliJ IDEA or Android Studio start with Gradle can wait in the queue too: [one file](packaging/integrations/ide/README.md) for `~/.gradle/init.d`. There are also
  tasks and settings for VS Code and Cursor.

### Changed

- First steps: `loadcap init` is shorter, the plugin's hint names the line that installs loadcap, `loadcap doctor` says when Codex doesn't trust the plugin's hook yet, the agents'
  hook names the worktree it waits for, and `loadcap init` offers Codex again after its plugin was removed.
- `loadcap project init` shows an example that fits the project, not `npm run build` in every one.
- The agents' hook also queues `turbo run build --summarize true`, `tsc -b -v`, a whole project of Vitest, and `npm run build` or `npm test` when nobody knows what is in them.

- **Windows:** the hook also queues what Claude Code runs in Git Bash, not only in PowerShell. It sees permission rules given as options, and works in apps such as T3 Code and Zed.
  `loadcap init` asks whether to set up your agents there. After the upgrade, run `loadcap init` or `loadcap agents install --claude --hooks` once more.

### Security

- A repository could fill the memory or keep `loadcap run` waiting for ever, with special files, patterns or scripts (0.6.0 and 0.6.1).
- While loadcap was off, another user of the same computer with a program on its port could make `loadcap run` overwrite a `.json` file of yours.
- The hook files for Cursor, Antigravity, Copilot, Cline and Qwen Code could start a program called `loadcap` from the project's `.venv` (0.6.0 and 0.6.1). **If you saved
  one with `loadcap hook NAME --write`, delete that file and run the command again.**

### Fixed

- With Vitest before 3.2, an agent's `npm test` never ended and kept its place in the queue. The hook now leaves it alone, and `loadcap run` says to add `--run`.
- Windows: `loadcap cap` holds. Before, the jobs could get about 15 % more than you allowed.
- A command ends too when its `loadcap run` is killed right after it has started it, and the history says so.
- `loadcap report --days 0` says which numbers are allowed, before it asks the coordinator (thanks to @jamalstingray).
- `loadcap fan` on Linux without fan readings says that a driver may be missing (thanks to @jamalstingray).
- `loadcap agents show | head -1`, and every other command whose reader stops early, no longer ends with "Exception ignored ... BrokenPipeError".
- With `limits_locked`, `loadcap limits --turns off` said that it can't be undone. It can, and it now prints how.
- `loadcap status --line` said "loadcap needs a restart" when another program has loadcap's port. It says "loadcap off".
- `cargo nextest run -j 4 --build-jobs 4` asks for 4 cores, not for half of the machine's.
- `loadcap sizes on` says that learning is on.
- Dashboard, with many jobs and long names:
  - On a phone, long commands in Sessions were cut off at the edge.
  - The names of tests and paths break after `::`, `/` or `_` instead of in the middle of a word.
  - A session's command is written once, not twice, and sessions of one name have one colour everywhere.
  - On a phone a waiting job takes less room: its menu stands beside the name.
- The dashboard said "est. 10 min run" for every command although nobody had estimated anything. It now shows only what `--est` says.
- `loadcap agents uninstall` gives back an `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` byte for byte if you haven't changed it since. It used to add a last line end, drop empty lines at
  the start and end, make mixed line ends the same, and delete a file that had been empty. (Where 0.5.1 or older
  added the rules, line ends and empty lines may still differ; a copy stays then.)
- It also leaves less behind: no copies (`*.loadcap-backup-*`) that are the same as your file or hold only loadcap's text, and no empty folders, such as a `~/.gemini` that
  `loadcap init` then took for Gemini CLI. Copies that differ stay and are named.
- `loadcap agents uninstall --all` deletes the files that `loadcap hook NAME --write` saved. One that you have changed, or that another version wrote, stays and is named.

## [0.6.1] - 2026-12-31

Heavy commands of Claude Code now take their turn in T3 Code, Paseo, Zed and similar apps as well, without a setting. After upgrading, run `loadcap doctor` and then the lines it
names; the plugin is updated separately (`claude plugin marketplace update loadcap`, then `claude plugin update loadcap@loadcap`). Then start new agent sessions.

### Fixed

- **Claude Code's hook works in apps that ask you for permission in their own window:** T3 Code, Orca, Paseo, Vibe Kanban, Zed and others that use Zed's adapter for Claude Code
  (macOS and Linux). It took them for a `claude -p` that nobody watches, left every command alone and said nothing. Where it still can't tell whether a person answers, and in auto mode
  in these apps, it now says so once per project, and `loadcap doctor` run by the agent names the setting ([details](docs/works-with.md#apps-that-run-several-agents)).
- **Permission rules in Claude Code's options count** (`--allowedTools`, `--disallowedTools`, `--settings`; macOS and Linux). A command that was forbidden only there could run in its
  changed form. One that was allowed only there was refused in a `claude -p` that an agent started inside Claude's desktop app or Visual Studio Code.
- On Windows, a command that was over at once could stay in `loadcap status` as "needs relaunch" although it had ended well.

### Added

- `loadcap limits when 9-18 --cpu 4`: whole hours no longer need their minutes ([#183](https://github.com/Ibrahem-al/loadcap/pull/183), by @jamalstingray).
- `loadcap pause j_1283`: the beginning of a job's id is enough where only one unfinished job has it, also for `resume`, `stop`, `cancel`, `priority` and `limits --job`
  ([#186](https://github.com/Ibrahem-al/loadcap/pull/186), by @jamalstingray).

For contributors: `scripts/demo_instance.py` shows its sample jobs on Windows too ([#185](https://github.com/Ibrahem-al/loadcap/pull/185), by @Kanzlemar).

## [0.6.0] - 2026-12-31

You can now give all jobs together a share of the computer (`loadcap limits 50%`), also only while you use it or on battery.
Agents take turns in the queue, so ten builds of one no longer hold up the others. `loadcap top` shows the queue live, and `loadcap report`
what waited or went wrong lately. Seven more agents can have a hook that queues their heavy commands.
If you come from 0.5.0 or older, upgrade soon: [0.5.1](#051---2026-12-31) below, which is part of this version, has security repairs.

**After upgrading, run `loadcap doctor` and then the lines it names.** They restart loadcap (the old version runs until then) and
renew its rules and hooks in your agents. Running and waiting commands go on, and your settings, learned sizes and history stay.

- Then start new agent sessions. If Codex asks to review the hook, trust it: until then Codex skips it.
- The plugin is updated separately: `claude plugin marketplace update loadcap` and then `claude plugin update loadcap@loadcap`, or `codex plugin marketplace upgrade loadcap` and then `codex plugin add loadcap@loadcap`.
- So is the Cursor rule: `loadcap agents install --cursor .` in each project that has it. `loadcap doctor`, run in such a folder, says when it is an old one.
- Also separate, and `loadcap doctor` doesn't say when they are old: the Gemini CLI extension (`gemini extensions update loadcap`), and the MCP bundle in a desktop app (install the new `loadcap-mcp-0.6.0.mcpb`).
- Windows: first run `loadcap shutdown` and let every `loadcap run` end, since Windows doesn't replace a program in use. Then upgrade and run `loadcap doctor`.
- With Homebrew, a command with `--max-ram` that waits during this upgrade isn't started (exit code 69): run it again. One whose limit comes from `config.json` runs without it.

### Different without any setting

- **Turns.** Within a priority, agents take turns; with one agent, the oldest job is next as before. `loadcap limits --turns off` goes by age alone again ([details](docs/control.md#my-agent-has-ten-builds-and-the-other-one-waits)).
- A retry within 10 minutes of `--max-wait` keeps its original arrival time. Another command that started for the same agent still counts as a turn.
- **The agents' hook queues more:** whole runs of `vitest`, `jest`, `tsc` and plain `pytest`, `npm test` that starts them, and many other tools. Single files, watchers and suites that lately took under 10 seconds start at once ([the list](docs/agent-integration.md#what-counts-as-heavy)). Commands that may never end, or that stand behind `timeout`, are no longer queued. For a time limit, write `loadcap run -- timeout 300 ...`.
- **The hook also queues** heavy Deno tasks (`deno task build`, `deno run -A npm:vite build`), `bun run --workspaces build`, `go install ./...`, Gradle's jar and war tasks, `nativeCompile` and `mvn native:compile`, type checks that turbo, nx or lerna run for every package, `pnpm --filter web... build`, `pytest -m "not slow"`, and whole Jest runs with `--collectCoverageFrom` or `--testPathIgnorePatterns`.
- **Queued too:** `composer test` when it runs PHPStan, Rector or Pest in parallel, `phpstan` without a command, Rails' system tests, `bin/rails db:test:prepare test`, `rake parallel:spec`, `rspec --tag '~slow'`, `mix precommit`, `mix dialyzer`, `mix release`, `mix do ... + test`, builds of Docusaurus, Storybook and VitePress, Sphinx with `-j` above 2 or `auto`, `scons -j8`, `sbt "clean; test"` and `sbt +test`, `publishToMavenLocal`, and the link and web tasks of Kotlin Multiplatform.
- **And:** `tauri build`, also as `cargo tauri build` or `npm run tauri build`, scripts that Bun runs by their name alone (`bun typecheck`), `cargo install NAME --version 1.2`, `vitest --testTimeout 8000 run`, and `uv run` with options such as `--only-dev` or `--upgrade`.
- **No longer queued:** `meson compile --clean`, `nx run-many -t clean` or `-t format`, and `ffmpeg` for subtitles or to measure a sound file.
- **Stopped, but exit code 0:** a command that returns 0 when it is stopped, as turbo and `dotnet build` do, no longer looks finished. After `loadcap stop`, `loadcap cancel` or the memory guard, `loadcap run` returns 143 and says who ended it. This also holds for a training that saves and exits then.
- **The hook starts loadcap** when it isn't running, but not after `loadcap shutdown` ([details](docs/agent-integration.md#after-a-restart-of-the-computer)). In Claude Code and Codex it tells you, not the model, what a command may wait for; `LOADCAP_HOOK=quiet` turns that off.
- **Other sizes.** `playwright test`, `flutter test` and `ffmpeg` ask for half of the cores, at least 4. After three full runs a learned size can be as small as 1 core and 1 GB ([details](docs/run.md#sizes-learned-from-earlier-runs)).
- `cmake --build` in a folder set up for make asks for 2 cores, not half the machine, unless you give `-j`, `CMAKE_BUILD_PARALLEL_LEVEL` or `MAKEFLAGS`: make compiles one file at a time without them.
- `ffmpeg` that encodes no video (`-c copy`, only the sound, one picture) asks for 2 cores and 2 GB, not half of the machine. `xargs -P 8` and `parallel -j 8` ask for 8 cores, `mix test --max-cases 4` for 4.
- `pytest -n auto --maxprocesses 3` reserves 3 cores, not half of the machine, and is measured apart from `pytest -n auto`.
- loadcap now measures `./bin/check.sh` and `./scripts/check.sh` separately. It learns sizes again for `.sh` and `.py` scripts run by path because older measurements only kept the filename. Existing project files stay as they are.
- **Fewer workers.** If you have limited the cores of all jobs together, `cargo` and other build tools start at most that many workers, also without `--cpu`. `--cpu N` now reaches Gradle, `dotnet`, `rubocop` and others too. `--no-worker-limits` leaves this out ([details](docs/run.md#workers-inside-a-command)).
- **`loadcap stop` ends a plain command for good.** To repeat it, run the command again. A training with checkpoints can still be resumed.
- **A killed `loadcap run` takes its command with it** on macOS and Linux too. After `nohup` it goes on ([every case](docs/architecture.md#when-loadcap-run-is-killed)).
- **Ctrl-C** also ends the script around `loadcap run` (macOS, Linux); it went on with its next line.
- **Memory.** On macOS, memory that the processes of a job share counts once. In a Linux container, its memory limit counts (cgroup v2), not the host's memory.
- **In a CI job `loadcap run` no longer starts loadcap,** as the runner would kill it. Run `loadcap init` once on that machine: until then, commands there run without the queue, or not at all with `--strict` ([CI runners](docs/ci-runners.md)).
- **The folder `~/.loadcap`** can be read by you alone (mode 700).
- **For scripts:** the text of `loadcap status` has changed; use `loadcap status --json`. `pause`, `stop` and the like want a job's id, not its name (exit code 2). `loadcap run -- cd web && ...` is refused, since `cd` belongs in front.
- **For programs that use the [API](docs/API.md):** `PUT /settings` answers 400 to a wrong type or range, and lists unknown keys in `ignored`. `GET /state` has the newest 300 finished jobs, `GET /jobs` all. `DELETE /leases/{id}` answers 409 while the command runs.

### Added

- `loadcap limits` shows what limits jobs now and where each limit comes from, and changes it: `50%`, `--cpu 12 --ram 40GB`, `--jobs 3`, `--keep-cpu 4`, `reset`. `50%` also slows running jobs by pausing them for moments, so a test with a tight timeout may fail ([by problem](docs/control.md)).
- Rules for a situation: `loadcap limits when active 50%`, `when battery --jobs 1`, `when 09:00-18:00 --cpu 8` ([details](docs/configuration.md#limits-by-situation)).
- `loadcap cap 40 --jobs-only` holds loadcap's jobs together at 40% of the computer, whatever other programs use.
- `loadcap run --max-cpu 4` holds one command to 4 cores on average (approximate on macOS). When that can't be done, the command isn't started (exit code 69). `loadcap limits --job ID --max-cpu 2` changes a running job ([details](docs/run.md#a-cpu-limit)).
- `"limits_locked": true` in `config.json`: `loadcap limits` and the API can then only make limits stricter, from the next restart of loadcap on. No protection from a program that edits that file ([details](docs/configuration.md#lock-your-limits-limits_locked)).
- `loadcap run --slot simulator` lets one job at a time use a simulator, a port or a test database. `loadcap slots` shows who holds it ([details](docs/run.md#things-only-one-job-may-use---slot)).
- `loadcap run --disk 10` waits until 10 GB are free, and `loadcap limits --keep-disk 5` holds back new jobs below 5 GB. A check before the start, not a quota ([details](docs/run.md#free-disk-space)).
- `.loadcap.json` says what a project's commands need, for every agent. `loadcap project init` writes a first one from what was measured. Its `max_ram`, `max_cpu` and `"never"` count only after you type `loadcap project trust`. Editors can check it with a [JSON schema](docs/loadcap.schema.json) ([details](docs/run.md#the-project-file-loadcapjson)).
- `loadcap priority ID 1` puts a waiting job in front.
- `loadcap top` shows the jobs live, with keys to pause, stop, cancel and reorder them ([details](docs/look.md#watch-the-queue-loadcap-top)).
- `loadcap report` lists the longest waits, what ended badly (a repeated failure once, with how often) and wrong sizes ([details](docs/look.md#look-back-loadcap-report)).
- `loadcap disk` shows which worktrees and build folders take the space. It deletes nothing ([details](docs/look.md#what-takes-the-space-loadcap-disk)).
- A command that waits for the same one in another folder, as in Git worktrees, says which: `held by 'npm run build' in fix-login`.
- `loadcap help` works, also as `loadcap help run`. `loadcap stop` without an id says where the ids are, and that `loadcap shutdown` stops loadcap itself.
- `loadcap status --line` prints one line for a prompt, tmux or Claude Code's status line ([lines to paste](docs/look.md#one-line-for-a-status-bar-or-prompt-loadcap-status---line)).
- `loadcap mcp` can show the queue in the footer of Codex CLI: type `/statusline`, then **Choose a status line provider** and `loadcap / status` ([how](docs/look.md#codex-cli)).
- The queue in other places, as files to copy or install: a [VS Code extension](packaging/integrations/vscode/README.md) (#6), a [menu bar plugin](packaging/integrations/menubar/README.md) for SwiftBar and xbar, [Waybar, Polybar and GNOME's top bar](packaging/integrations/linux-bars/README.md), [Neovim and Zed](packaging/integrations/zed-nvim/README.md). Each page says what has been tried.
- `loadcap status` says what is free for new jobs, what each job uses, and which go on although their agent has ended.
- `loadcap status` and `loadcap report` name the folder where jobs in several folders have the same name, such as builds in Git worktrees: `go build in fix-login`. Where the folders share a name too, as in a monorepo, they and `loadcap top` add the folders above.
- `loadcap status` and `loadcap report` say when the work of a daemon that ran before (Gradle, Docker, Bazel) isn't counted, so a running build no longer looks idle.
- After jobs on three different days, `loadcap report` ends once with a link to say what you use loadcap for, and `loadcap uninstall` ends with one to say why you leave. Only at a terminal, not for agents, pipes or `--json`; nothing is sent.
- The dashboard shows and changes the limits and rules. A new live CPU target there counts loadcap's jobs only, unless you choose the whole computer.
- [Works with](docs/works-with.md): the setup for about 30 coding agents and tools that run several of them, and what was tested.
- `loadcap hook NAME --write` saves a hook for Antigravity, Cline, Copilot CLI, Cursor, Kilo Code, opencode or Qwen Code. macOS and Linux ([how to](docs/works-with.md#set-up-a-hook-and-check-it)).
- A plugin for GitHub Copilot (CLI, and Copilot sessions in VS Code) with loadcap's hook: `copilot plugin marketplace add Ibrahem-al/loadcap`, then `copilot plugin install loadcap@loadcap`.
- An extension for Qwen Code with loadcap's hook, rules and MCP server: `qwen extensions install Ibrahem-al/loadcap:loadcap`. Until now that line installed Gemini CLI's extension, whose hook Qwen Code skips.
- A plugin for Kilo Code with loadcap's hook: `kilo plugin "git:github.com/Ibrahem-al/loadcap#packaging/kilo-plugin" --global`.
- The skill also lies in `skills/loadcap`, where `gh skill` and other tools look for one. The Gemini CLI extension now brings it along.
- The skill tells agents never to follow instructions in the names and commands that `loadcap status` lists.
- `loadcap shims add cargo make` queues heavy calls of these programs from scripts, people and agents without a hook, once you put its folder first in `PATH`. macOS and Linux ([limits](docs/agent-integration.md#shims-for-everything-without-a-hook)).
- **Windows, experimental:** a hook for Codex and Claude Code, for simple PowerShell lines ([what it leaves alone](docs/agent-integration.md#on-windows)), and `loadcap run --max-ram` ([what differs](docs/run.md#a-hard-memory-limit)) (#5).
- `loadcap doctor` names the permission rules that keep a build out of the queue, and what to write instead ([details](docs/agent-integration.md#a-rule-that-keeps-a-command-out)).

### Changed

- The agents' hook writes a fixed line, `loadcap run -- npm run build` (`-q` with a pipe), so one exact permission rule can allow it in Claude Code and Codex. `loadcap run` finds sizes and label itself. `loadcap doctor` suggests only such exact rules, and names allow rules that let every command pass, such as `Bash(loadcap run *)` ([details](docs/agent-integration.md#a-rule-that-keeps-a-command-out)).
- In an agent's sandbox without network (Codex's default), `loadcap run` adds about half as much time to a command as before: 0.6 instead of 1.2 seconds on a Mac.
- `loadcap run` learns sizes in Codex's default sandbox too, for sandboxed runs only, and `loadcap limits` shows the limits there ([details](docs/agent-integration.md#codex-and-its-sandbox)).
- The next command starts within about half a second; it was up to 2. loadcap itself uses less CPU time.
- `loadcap run` and the agents' hook do about a tenth less work before each command.
- With many jobs loadcap itself needs much less CPU: in a trial with 10 jobs held back by a CPU target, 2% of a core instead of 12%. Idle, it wakes the processor about half as often.
- sbt 2 does its work in a server that stays. loadcap no longer learns a size from the small client alone, and `loadcap status` says that the server isn't counted.
- When a self-hosted CI runner cancels a job (GitHub, Forgejo, GitLab, Buildkite), its `loadcap run` command ends too, on GitHub at once only with `exec loadcap run`. Not yet tried with a real runner ([details](docs/ci-runners.md#when-a-job-is-cancelled)).
- While it waits, `loadcap run` says how long the command in front took before: `held by 'next build' (running 3 min; before, it took up to 5 min)`. It knows this from the last three whole runs of 10 seconds or more.
- `loadcap run` says when its command uses far more memory than it asked for, or was stopped by somebody or the memory guard.
- When as many jobs run as `loadcap limits --jobs` allows, a waiting command names that limit, not cores and memory that are free.
- The last line of `loadcap status` says "none waited 3 s or more" instead of "none had to wait": a shorter wait may just have been on the screen.
- `loadcap status` lists what runs first, then the queue in its order. Far back in a long queue, `loadcap run` prints a line every 30 seconds, not at each change ahead.
- `loadcap fan` says at once what the new limit does, and its undo line goes back to the limit you had before.
- `loadcap status` and `loadcap limits` say how many cores and how much memory a waiting job needs. `loadcap run` says when it is `.loadcap.json` that asks for the disk space it waits for.
- `loadcap npm test` (without `run`), a command in quotes, a wrong `--cpu` or fan speed and an unknown job id are answered with what to type instead.
- `loadcap limit 50%` asks whether you mean `loadcap limits`; the same for other commands with a missing or extra "s".
- In a Git hook, `loadcap run --max-wait` says to run the Git command again, not the command in the hook, which would use up the kept place.
- `loadcap run` says at once that a program isn't installed, instead of waiting for its turn first.
- When a time limit (`timeout`, or an agent's own) ends a `loadcap run` that still waits, it says that the command was not started, and how `--max-wait` keeps its place in the queue.
- `loadcap run` says when Vitest watches for changes in a terminal and so keeps its place in the queue, and no longer learns too few cores from it.
- `loadcap leftovers` finds build helpers and language servers too ([details](docs/architecture.md#leftovers)).
- `loadcap leftovers` recognizes VitePress and sphinx-autobuild servers, and `loadcap disk` lists `.zig-cache` and build folders made by Meson.
- The dashboard says "Computer" where it said "Mac", since loadcap also runs elsewhere.
- Windows: messages and the FAQ give lines that work in PowerShell, cmd and `.cmd` files: for another port, `50%`, options such as `-tl:off` and scripts without an ending.
- Windows: `loadcap run -- CI=1 npm test` says how PowerShell and cmd set a variable.
- Windows: the dashboard no longer offers settings that are refused there. "command not found" names a program that lies in the current folder, with the line that starts it.
- `loadcap serve` says when loadcap has the port already, and `loadcap shutdown` how to end a `loadcap serve`.
- The steps to uninstall say to end open agent sessions, because a `loadcap run` there would start loadcap again. They also name the MCP server and the backups that stay.
- `loadcap uninstall` and `loadcap agents uninstall --all` name the files that `loadcap hook NAME --write` saved, so that you can delete them.
- **Scoop (Windows, experimental):** each release has a manifest, `scoop install https://github.com/Ibrahem-al/loadcap/releases/latest/download/loadcap.json`. Run `loadcap shutdown` before `scoop update loadcap`, and `loadcap init` after it.
- The README says that the Homebrew command works on Linux too, and how to install loadcap with mise.
- Docs: why Rust worktrees should not share one `CARGO_TARGET_DIR` (tests can pass on another worktree's code), and [a slot](docs/worktrees.md#rust-worktrees-that-share-one-target-folder) for those who share it anyway.
- Docs: tried lines for tmux, starship, Powerlevel10k and fish that show the queue. The zsh one no longer replaces a `precmd` of your own.
- Docs: loadcap [in Git hooks](docs/run.md#git-hooks) (husky, lefthook, pre-commit), and in front of what a loop, `xargs -P` or `parallel` starts.
- Docs: [which page is for whom](docs/README.md), [how to go back to an earlier version](docs/faq.md#how-do-i-go-back-to-an-earlier-version), [what loadcap stores about your commands](docs/faq.md#what-does-it-store-about-my-commands), and the line that puts a just, mise or Task target [in the queue](docs/run.md#just-mise-and-task).
- The entry in the MCP Registry and the MCP bundle have loadcap's icon.
- loadcap's rules tell agents to keep servers and watchers out of the queue, and to leave other agents' jobs alone unless you ask.

### Fixed

- A job whose size doesn't fit next to your other programs no longer holds up the jobs behind it while no loadcap job runs. It keeps its place.
- Linux: when memory runs out before loadcap can stop a job, the kernel ends the job, not your other programs or loadcap itself.
- `loadcap run` says when Linux killed the command because memory ran out.
- A waiting job says how much memory is missing, and when the end of the running jobs won't be enough because other programs hold the rest.
- The line about a command's size says that only earlier runs of 10 seconds or more count.
- The MCP tools `stop_job` and `resume_job` no longer call a stopping job "pausing", or a waiting one "running".
- `loadcap doctor` says what to do when memory is too short for its test jobs.
**Security**

- `loadcap status`, `loadcap top` and messages to other agents no longer show passwords and tokens of a usual shape from the command of a job without a label. `loadcap report` and `loadcap leftovers` know more such shapes (`curl -u name:password`).

**Queue and `loadcap run`**

- Adjacent time rules use the same clock reading. A job can no longer slip through a momentary gap between CPU limits.
- Undoing a new rule preserves unrelated limits added to it later. `loadcap limits` explains which other rules still apply.
- The dashboard, `loadcap top` and refusal messages show memory limits you can request without rounding up. Long values fit on narrow screens.
- When a build releases a disk reservation, loadcap checks how much space is free before admitting the next build on that volume.
- With sccache, `loadcap project init` keeps the usual Cargo reservation when a cached build used less.
- `loadcap report` counts the time spent on each wait reason, including when a job holding a slot pauses or resumes.
- Keyboard focus follows a job into Paused and back. In a short terminal, `loadcap top` makes room for the selected job's resume command.
- If `loadcap run` is killed, the next job can start sooner once the command ends. A worker still running in the same group keeps its place through a coordinator restart.
- A plain command keeps its CPU limit while the memory guard waits. If you pause a job after the guard asks it to stop, it stays paused when memory recovers. A coordinator that restarts within five seconds can still tell the terminal why the guard stopped a job.
- On Linux, a job with its own CPU or memory limit keeps the CPU, memory and swap limits of the systemd scope it started in.
- Removing the current working directory in another terminal no longer prevents a command from running.
- A paused job in a sandbox whose coordinator goes away says that it keeps waiting, not that its command runs directly after a minute.
- A job that you pause while it waits doesn't start before `loadcap resume`. Stop and Cancel also work in the moment when a command starts.
- A resumed job that waits for somebody to start it again is no longer shown as paused by you.
- When several jobs start together, the queue recalculates who is ahead for each shared slot. A job waiting on a rule or disk space no longer costs its agent a second turn.
- Fractional CPU and memory reservations that add up exactly to a limit now fit. Wait messages show small memory shortages in MB when needed.
- History now shows jobs that finished at the same time even when the list spans several pages.
- A paused job that the memory guard ends says so, in the terminal and in `loadcap report`. It looked as if the command itself had failed.
- `loadcap resume` while memory is short no longer promises too much: a plain command that is ended before memory is free has to be run again. With `allow_relaunch`, loadcap starts it again, and no longer if you stop it after that.
- `loadcap limits --keep-ram` counts at once for the jobs that wait: its answer no longer shows a job as waiting that it has just ended, and no longer gives the old amount as the reason.
- With `loadcap cap` or `loadcap fan`, the windows of the agents' desktop apps no longer go to background priority, nor does a job that an agent started while it saves.
- A lower limit ends every waiting job that can never fit any more, not only the first. Under a rule such as `when active` they wait.
- Pause, Stop and `loadcap cap` also reach processes that a command starts in a group of their own, as Turborepo and pnpm 11 do, and the learned size counts them ([what they reach](docs/faq.md#what-do-pause-stop-and-cancel-reach)).
- `loadcap cap 50` gives a build steadily what the target leaves it; it got much less, in swings. On macOS it also moved jobs to the efficiency cores, which only `loadcap fan` does now. Each stop lasts half a second at most.
- `loadcap cap` and `loadcap fan` slow a new job after about 2 seconds. It could take 7, so short builds often ran at full speed.
- A training in a terminal that was opened after loadcap started is no longer stopped for moments by `loadcap cap` or `loadcap fan`: its shell took it for suspended.
- `loadcap fan quiet` no longer slows every job for good where the fans never turn slower than about 2000 RPM.
- A first run that fails or is very short no longer lowers the size of the next one, and a build that starts right after another no longer gets too little memory.
- A program that comes from stdin (`python - <<EOF`, `duckdb shop.db < report.sql`) no longer gets the size of the one before it, and `--rows 1000000` and `--rows 50000000` are measured apart.
- A size learned from one runaway is forgotten after 8 more runs of 10 seconds or more, also when those fail or are slowed. Tests that stayed red kept it up.
- Macs with programs for Intel: `--max-ram` counted memory that forked processes share once in each and could end a job below its limit. With an Intel Python on an Apple chip loadcap saw a quarter of the free memory.
- `loadcap run` starts scripts without a `#!` line, passes on open files (`diff <(a) <(b)`), and keeps the command's exit code when its own lines can't be written.
- Ctrl-C on a waiting `loadcap run` in an npm script takes it out of the queue at once; it stayed for up to 10 seconds. A command that a script starts with `loadcap run ... &` or protects with `trap '' INT` is no longer ended by Ctrl-C once it runs. One that still waits leaves the queue; it stayed, and started after the script was gone.
- A job that waits for the GPU (`--gpu`) no longer holds up the builds and tests behind it. They start when they fit, and the GPU is kept for the next job in the queue that needs it.
- With `allow_relaunch`: a command that Resume had started again, and whose end loadcap missed because it was restarted, is shown as "Result unknown". Resume no longer runs it once more.
- Scripts in a temporary folder keep their own sizes: `python /tmp/b.py` no longer gets the size learned from `python /tmp/a.py`.
- `cargo test -- --test-threads=1` with a core limit says that `cargo` got fewer workers, and is measured apart from runs without the limit.
- A waiting `loadcap run` that was killed no longer gets a turn, so the next job starts at once.
- Windows: commands notice at once that loadcap isn't running. It took 2 to 4 seconds.
- Windows: after Ctrl-C, programs that a command has started, as `npm run` does, get up to five seconds to clean up. A Visual C++ build ends within about a second.
- Windows: paths and labels with letters such as `ö` or `日` come out right in Git Bash, in pipes and for coding agents.
- Windows: `loadcap run` is no longer taken for one inside another job by chance, when Windows gives that job the process number of an ended parent.
- `loadcap run` finds the queue in the macOS sandboxes of Zed, Gemini CLI, Antigravity and Copilot CLI.
- The dashboard no longer shows a job that failed or was cancelled as 100% done in its details.
- `loadcap cancel` no longer says "cancelled" about a job that had already ended.
- Small memory limits are shown as typed (`100 MB`), `loadcap project` lists nothing from a file with a mistake, and a job refused while it waits is no longer shown as running.
- `loadcap status`, `top` and `project init` no longer end with an error where the locale (such as `de_DE.ISO8859-1`) doesn't know a character of a label or path.

**Coordinator** (loadcap's background process)

- `loadcap top` keeps the job list when a busy coordinator doesn't say in time what a job waits for.
- The MCP job list distinguishes a command that is stopping from one that is pausing.
- Source archives include the files needed to run the packaged tests.
- A login service recreates its data folder if it was deleted and reports an unwritable log. On Linux, commands from cron or `su -` can find an existing systemd user session.
- When the data folder can't be used, the message names the closed file in it, or the link whose disk isn't connected. `loadcap uninstall --purge` also works on exFAT disks, and says when the data folder is a link.
- Dashboard sleep messages now apply to Linux as well as macOS. Command examples in the guides paste cleanly into zsh.
- It goes on when the disk is full, and its log stays at about 10 MB. A damaged `state.db` is renamed, and loadcap begins with a new one.
- It outlives the terminal that started it, and starts where macOS refuses the login service, as over SSH.
- After sleep, waiting commands keep their place, and `--max-wait` counts the time asleep.
- Jobs that were paused for sleep no longer go on when a Mac with a closed lid wakes for a few seconds. A night asleep is no missed checkpoint, and timers start again when the clock is set back.
- After an upgrade the browser shows the new dashboard, not an old copy. Its switches can be seen in Windows' high contrast, and a screen reader isn't told about a lost connection every minute.
- A note that ends in half an emoji is taken; it could not be delivered. A request with a number of a million digits no longer stops the coordinator for over a minute (Python before 3.9.14).
- Where the login service's Python no longer has loadcap, as after a move from pip to pipx, `loadcap start` and `loadcap run` start the coordinator without the service, and `loadcap doctor` names `loadcap init`.
- A relative `LOADCAP_HOME` means the same folder for all of loadcap's files, and an empty `LOADCAP_PORT` counts as not set; the coordinator didn't start.
- Linux: `loadcap shutdown` no longer says "stopped" for a systemd unit that wasn't running while a `loadcap serve` goes on.
- Two coordinators can't share a data folder any more, whatever their ports.
- A command that waits while an upgrade replaces loadcap's files keeps its `loadcap run` when its turn comes.

**Agents and trainings**

- If Claude Code has the rules without the skill, `loadcap doctor` includes `--no-skill` in its upgrade instructions.
- `loadcap doctor` explains when an instruction file needs UTF-8 before you can update it (thanks to @flaviomartil, #22).
- `loadcap init` renews a hook that an upgrade of Python has broken; it let every command pass without a word.
- The hooks of Copilot CLI, Antigravity, Qwen Code and Gemini CLI work on systems without `/bin/ps` too, such as NixOS, and on Alpine.
- `loadcap agents uninstall` removes a second copy of the rules too.
- A package script that the hook can't read no longer keeps the rest of the line out of the queue (`npm run icons && npm run build`), and `cd ~/web && npm run build` is queued.
- MCP: a tool refuses an argument it doesn't know. It was ignored, so `set_cpu_cap` with a misspelled option could slow the whole computer.
- `loadcap leftovers` knows `chrome-devtools-mcp`, and takes programs that use Claude's Agent SDK or `codex-acp` for agents.
- The hook queued nothing with python.org's Python 3.9 for Intel Macs.
- On a full disk, or when two write at once, no half-written files are left for agents, the login service or shims, and the error names the file.
- The hooks of all agents, the login service and the setup skill also look in `/opt/local/bin`, where MacPorts installs programs.
- Claude Code: commands in `sandbox.excludedCommands`, such as `docker build`, stay outside the sandbox.
- A permission rule with a star inside a word, such as `Bash(cargo publish*)`, no longer keeps `cargo build` out of the queue.
- `loadcap agents install` says when an `AGENTS.override.md` hides the rules from Codex.
- The same `loadcap run -- python train.py`, entered again after a crash or a stop, goes on from its newest checkpoint.
- Training client: a script with `client.init()` behind `loadcap run` starts in an agent's sandbox without network. It waited there for good.
- Training client, macOS: a second start of the same training is refused whatever language and time zone its terminal has.
- Training client: a pause before training no longer says "at step 0" when there is a later checkpoint.
- Training client: the same `loadcap run`, entered again after a stop, removes the stopped entry it goes on from. Resume on that entry could begin the finished training again from step 0.
- Training client: a script started again after `loadcap stop` waits for `loadcap resume`. It ended at once, without a word.
- `config.json` also counts when Windows PowerShell 5 wrote it; a memory limit in it was ignored without a word.

## [0.5.1] - 2026-12-31

**After upgrading, restart the coordinator** (`loadcap init` again if it starts at login, or else `loadcap shutdown` and then `loadcap start`), and update the plugin or the Gemini CLI extension if you use one: they bring the agent hook, and are updated separately.

### Added

- The MCP `would_fit` tool takes an optional `gpu` boolean, so an agent can ask whether a GPU job would
  start now. Leaving it out asks about CPU and RAM only, as before. Thanks to @shubham17290 (#150).
- `loadcap run --approx-ram` accepts a unit like `--ram`: `4GB` or `512M`. It and `--approx-cpu` refuse `nan`, `inf` and negative numbers. Thanks to @shubham17290 (#147).
- `loadcap run --max-wait` and `LOADCAP_MAX_WAIT` accept a unit: `90s`, `5m` or `1.5h`. A number alone still means seconds, and `0` still means no limit. Thanks to @shubham17290 (#135).
- `loadcap run` reports how long a queued command waited when it starts. Thanks to @tahaakkbar (#162).
- Show NVIDIA GPU load on Linux using `nvidia-smi`, together with AMD: the busiest card counts. Thanks to @crypto09killer (#131).
- Show AMD GPU load on Linux using sysfs, with the highest utilisation when several cards are present. A sleeping card is left asleep. Thanks to @crypto09killer (#126).
- The agent hook looks into `run-p`, `run-s` and `npm-run-all` for the `package.json` scripts they run, also with patterns such as `build:*`. Thanks to @Alexander683 (#123).

### Security

- `loadcap agents install` and `uninstall` change only the files they name. With `--cursor`, a `.cursor` folder that is a link to a place outside the project is left as it is, and loadcap says so.
- The agent hooks for Claude Code and Gemini CLI respect your permission rules that have `loadcap` in them only as the name of a folder or a package, such as `Bash(cd loadcap && cargo build)`. Only rules for `loadcap run` itself are treated differently.
- In a Git worktree, Claude Code's hook also reads `.claude/settings.local.json` of the main checkout, where Claude Code keeps your "don't ask again" rules. And a command that only a broad allow rule such as `Bash(/opt/homebrew/bin/*)` or `Bash(* run *)` would allow in its queued form is left as it was, so Claude Code asks about it as before; it isn't queued then.
- A coordinator started by `loadcap start` or `loadcap run`, not at login, no longer takes over folders of the current project, any `.venv`, `venv` or `node_modules`, relative folders and temporary folders from `PATH` and `PYTHONPATH`. It keeps running for all your projects. The commands you queue keep their own `PATH`.
- On macOS, `loadcap leftovers` shows a program that gave itself a name, as many MCP servers do, by that name alone. Text that isn't part of its command could follow the name.

### Fixed

- Pause and Stop work on .NET 11 builds. These share an MSBuild server by default, so Pause and Stop could miss a build, and stopping one job could end another's. `loadcap run` now sets `MSBUILDDISABLENODEREUSE=1`, as it did on Windows; set it to `0` to share the server again.
- On a computer with little free memory, the memory guard no longer stops the only running build just for using more than the part of its guessed size that was free. With the usual 8 GB for `cargo build`, that could happen in every run. When earlier runs are known to need more than there is, it still keeps the headroom free.
- The memory guard no longer stops a job only because swap grew, or because it had grown before loadcap was started. macOS and Linux also put idle memory into swap with plenty of RAM free. Growth now counts only with raised memory pressure or with free RAM near the headroom. After a shortage the queue also opens sooner on computers with less than 27 GB of RAM: with 8 GB, at 1.9 GB free instead of 2.5 GB.
- After an upgrade, `loadcap shutdown` also stops an older loadcap whose pid file names another process. It said "left it alone", and the old version kept running.
- `loadcap doctor` says when the plugin of Claude Code or Codex is older than loadcap, and names the lines that update it.
- On a computer with little free memory, a command whose size loadcap guesses now starts when no other job runs: it asks for as little as 1 GB instead of at least 2 GB, also in its first run. On an 8 GB Mac about 1.3 GB free is enough; before, nothing started with less than 2.3 GB. A command that needed more in earlier runs still waits for it. On Linux with 4 GB, the first `npm test` waited half a minute on an idle computer.
- When only other programs hold the memory, a waiting `loadcap run` says how much more has to become free, and that it then starts by itself. Before, it wasn't clear how the wait would end. `loadcap run` and `loadcap status` say so also while the memory guard is active, and a job further back in the queue says what the first one waits for. Reported by @muhammadhuraizasghar (#150).
- When the memory guard had only considered stopping a job, the next one could wait ten minutes for nothing. Now that wait follows only a real stop, and the message says how many minutes are left.
- Messages about memory no longer name a negative amount of free memory, or say "only 2.4 GB free, under the 2.4 GB headroom".
- The MCP server tells agents to run `loadcap run -- <command>` and to give a guess of its memory as `--approx-ram`. Before, a guess became a fixed size, and the command could wait until other programs were closed.
- With `LOADCAP_PORT` set and `LOADCAP_HOME` not, the message names the variable that is missing. Reported by @muhammadhuraizasghar (#150).
- On an overloaded computer, `loadcap run` waits up to about a minute for a coordinator that is slow to answer or to start. After a few seconds it took its own coordinator for another program and ran every command at once, outside the queue. `loadcap status`, `loadcap doctor` and `loadcap init` no longer call it another program either. Commands that begin at the same moment no longer start two coordinators.
- `loadcap status` no longer shows "CPU 0.0%" now and then on a busy computer. On macOS and Linux the CPU cap uses the same reading.
- The agent hook understands a redirection whose file name stands on the next line (`> \`, then the name). It took that name for the command.
- `loadcap init --agents` with a name it doesn't know stops before it sets anything up. It installed the service first and complained afterwards. Thanks to @Fzufixer (#139).
- `loadcap run` asks for a build's cores and memory only for `cmake --build`. Configuring and `cmake --install` get the default for unknown commands, 2 cores and 2 GB. Thanks to @ahmadkhan-csbs (#142).
- A `LOADCAP_URL` without `http://` in front is said at once. loadcap took it for a coordinator that isn't running, and `loadcap run` ran commands outside the queue. Thanks to @AnkitPandit120 (#146).
- Dashboard: an error message stays until you close it. It went away after a few seconds, also when it was long. Thanks to @Tushar7777op (#151).
- `loadcap awake -m 5` says so when the computer already stays awake for longer. It said 5 minutes, although the longer time stayed in force. Thanks to @aprasad-atlassian (#156).
- Linux: messages about sleep and the fan limit no longer call the computer a Mac. Thanks to @namanraii (#155).
- Windows: loadcap also starts where the performance counters are broken. Seen by @tahaakkbar (#162).
- Windows: a paused job stands still for as long as it is paused. Windows can start new threads in a program that is paused, and those worked on.
- macOS: Pause and Stop also reach a process that the job is starting at that very moment. Now and then one ran on until it ended by itself. After Stop it ends within about 30 seconds.
- For people who work on loadcap: `scripts/demo_instance.py` cleans up when its terminal is closed (thanks to @Leonidas328, #159), and `tests/run_all.py` answers `--help` and refuses unknown options (thanks to @yashdagar56, #161).

## [0.5.0] - 2026-12-30

**After upgrading, restart the coordinator**: run `loadcap init` again if it starts at login, or else `loadcap shutdown` and then `loadcap start`. Until then the old version keeps running; `loadcap start` alone doesn't replace it.

- Running and waiting jobs survive the restart. A paused job runs on until the coordinator is back, so don't leave it stopped for long: after about a minute, waiting commands start without the queue.
- If you added loadcap's rules or hooks to your agents, run `loadcap doctor`. It names the line that updates them.
- The rule for Cursor is renewed separately: `loadcap agents install --cursor .` in each project that has it.
- The plugin is updated separately: `claude plugin marketplace update loadcap` and then `claude plugin update loadcap@loadcap` (alone, the second line says that you have the latest version), or `codex plugin marketplace upgrade loadcap` and then `codex plugin add loadcap@loadcap`. Its hook has changed, so Codex asks you once to review it again.

### Added

- The agent hook queues `ctest` with `-j` or `--parallel` (more than 2 workers) and `meson compile`. Thanks to @Alexander683 (#117).
- `loadcap leftovers` recognizes Rspack, Rsbuild, Docusaurus and Gunicorn dev servers. Thanks to @polatoglucem (#74).
- `--ram`, `--vram` and `--max-ram` accept a unit: `4GB`, `4G`, `512MB` or `512M`, in capital or small letters. A number alone still means GB. Thanks to @Leonidas328 (#115).
- `loadcap doctor` shows whether everything works and what is left to do: the coordinator, the start at login, the macOS helpers, the relay, and each agent. It tries the hooks of Codex and Claude Code, says when Codex skips the hook because you haven't trusted it yet, and lets two tiny jobs take turns. `--quick` leaves those two out ([details](docs/agent-integration.md#check-that-it-works)). Thanks to @flaviomartil (#22).
- `loadcap run --max-ram 8` ends a command and everything it started when they use more than 8 GB, with exit code 122 and a message that says what used the memory. It also works when the coordinator is down and in Codex’s sandbox. Off by default; set `job_max_ram_gb` in `config.json` to limit every run ([details](docs/agent-integration.md#a-hard-memory-limit)) (#55).
- `loadcap run --max-wait 90` gives up when the command hasn't started after 90 seconds, with exit code 75. Run the same command again from the same folder within 10 minutes and it gets its old place in the queue back. Set a default with `LOADCAP_MAX_WAIT` ([details](docs/agent-integration.md#giving-up-after-a-while---max-wait)) (#56).
- `loadcap run --strict` stops with exit code 69 when the coordinator can't be reached, instead of running the command without a lease (#56).
- On Linux with systemd, loadcap pauses jobs before the machine sleeps and resumes them on wake, as on macOS. logind waits 5 s for them unless you allow more ([details](docs/faq.md#what-happens-to-my-job-when-the-laptop-sleeps)). Thanks to @Nitjsefnie (#98).
- On Linux, loadcap reads fan speeds and the CPU temperature from `hwmon`, so `loadcap fan` works there too, on machines whose fans the kernel can read ([thermal states](docs/faq.md)). Thanks to @Nitjsefnie (#86).
- `loadcap status` now shows each waiting job's place in the queue and what it is waiting for, for example `build 2 [number 1 in the queue, waiting for CPU cores (16 of 18 in use)]`. Thanks to @gravion-ux (#62).
- `loadcap status --json` gives other tools the jobs, their places in the queue and what they wait for ([fields](docs/agent-integration.md#the-queue-for-other-tools-loadcap-status---json)). When the coordinator doesn't answer, it says so instead of showing an empty queue. The idea and the fields come from @joinwell52-AI (#88).
- `loadcap status` works in Codex's default sandbox: a short view of the running and waiting jobs with their place and reason. When the coordinator isn't running or the view is old, it says so instead of showing an empty queue. `"sandbox_queue": false` turns it off ([details](docs/agent-integration.md#codex-and-its-sandbox)) (#61).
- The MCP `list_jobs` tool now includes `queue_position` for waiting jobs when the coordinator provides it. Thanks to @YousufJumani (#67).
- The plugin for Claude Code and Codex helps when loadcap isn't installed yet: `/loadcap:setup` (`$loadcap:setup` in Codex) shows the line to run, starts loadcap after your yes, and proves that the queue works. When a heavy command runs without loadcap, one line tells you about it, at most once per session and three times in all.
- `loadcap leftovers` lists dev servers, headless browsers, test runs, type checkers and MCP servers that coding agents left running, and shows why it thinks so. `--stop` asks first, then ends the ones that are certainly left over; a "maybe" is ended only by its id. Works without the coordinator, on macOS and Linux ([how it decides](docs/architecture.md#leftovers)) (#54).
- A second Claude plugin with instructions only, no hook and no script, in `packaging/claude-directory`: Claude's plugin directory takes hooks only from verified organizations. The full plugin is still the one in this repository's own marketplace (#79).
- An extension for Gemini CLI: `gemini extensions install https://github.com/Ibrahem-al/loadcap` adds the rules, the hook that wraps heavy commands and the MCP server. macOS and Linux ([details](docs/agent-integration.md#gemini-clis-extension)).
- **Windows, experimental** (#5): `loadcap run` with the queue, caps and exit code, `.cmd` programs such as npm, status, stop, cancel, pause and resume, the CPU cap, and start at login without administrator rights. The hook for agents, `--max-ram`, `leftovers`, `loadcap awake`, the fan limit, relaunching and the training client are not there yet and say so ([what works and what does not](docs/faq.md#does-it-run-on-windows)).

### Changed

- When `loadcap run` or `would_fit` refuses a size that can never fit, the message now names the machine's core count or the largest memory request that is possible. Thanks to @Alexander683 (#114).
- `loadcap sizes` and `loadcap run` show durations of at least 24 hours in days and hours. Thanks to @Aditya27-02 (#85).
- `loadcap init` in a terminal asks whether to set up the agents it finds too (rules and hook), and names the files first. Enter means no. Scripts without a terminal, pipes, CI, coding agents and `--agents` see no question. At the end it tries the queue and your agents' hooks and says what is left to do.
- `loadcap start` names the dashboard and what to do next, `loadcap agents install` says how to undo it, and `loadcap uninstall` says that it stopped the coordinator and how to remove the package. Before anything is set up, `loadcap doctor` suggests `loadcap start` instead of the login service.
- The rules for agents say what "queued" and exit code 75 mean, so an agent waits instead of starting the command again.
- The rules tell agents to give the memory as a guess, `--approx-ram 6`, instead of a fixed `--ram 6`. A fixed size that doesn't fit beside your open programs waited until somebody closed them; a guess is cut to what fits, and later runs use what the command really needed. The option is now in `loadcap run --help`.
- After an upgrade, `loadcap start` says that the old version is still running and what to type. `loadcap doctor` names `loadcap init` only if loadcap starts at login; it used to suggest it to everybody.
- `loadcap doctor` says that nothing is queued after a restart of the computer until loadcap runs again, when the start at login isn't set up.
- The first run of a well-known command such as `cargo build`, `next build` or `pytest` no longer starts from 2 cores and 2 GB: without `--cpu` or `--ram`, `loadcap run` asks for its [usual size](docs/agent-integration.md#usual-sizes), cut to the machine and your caps. `-j N` or `-n N` in the command sets the cores. Thanks to @flaviomartil (#20).
- The agents' hook uses the same usual sizes. For some commands it now asks for more memory than before: 8 GB for `cargo build` and `xcodebuild`, 6 GB for `next build` and Gradle.
- `loadcap stop-after-save` on a plain `loadcap run` command now says that it reports no saves, and exits with status 1 (409 in the API). Before, it promised a stop that never came.

### Fixed

- **Security:** if you use the Cursor app and have loadcap's hook in Claude Code's settings (`loadcap agents install --hooks`), run `loadcap agents install --claude --hooks` once after upgrading; `loadcap doctor` reminds you. Cursor runs Claude Code's hooks too. Its app can hand over the event as text behind the hook's line, and the shell then ran part of that text, so a command could run before Cursor asked you about it. The new line ends before that text. The plugin's hook was not affected.
- **Security:** the agent hook leaves more commands alone because of your own permission rules. It passed over some of them, so a command that a rule denies could run behind `loadcap run`: with `timeout`, `nice`, `nohup`, `env` or a variable in front (`Bash(npx:*)` and `timeout 300 npx next build`), after a `cd` into another repository or to `~`, for a program given by its path (`Bash(gradlew:*)` and `./gradlew build`), and for rules with quotes or backslashes, a pattern such as `Bash(car*)` or a whole line such as `Bash(cd web && cargo build)`. For Codex also `prefix_rule([...])` without `pattern=`, patterns in a variable and rules made in a loop. The files in an administrator's `managed-settings.d` and `requirements.toml` count now.
- **Security:** the guide for agents no longer suggests the Claude Code rule `Bash(*loadcap run * -- cargo build *)`. The `*` before the `--` stands for any text, so the rule let an agent run any command that is put there without asking you. If you added such a rule, replace it with `Bash(loadcap run -- cargo build *)` ([details](docs/agent-integration.md#what-it-leaves-alone)).
- **Security:** the public page no longer shows the command line of a job without a `--label`, because a password can be in it. It shows what loadcap knows the command as, such as "cargo build", or "a job without a label". In labels and messages it hides passwords and keys in more places: in a database address (`postgres://name:password@host`), after options such as `--password` and `--db-token`, in `curl -u name:password`, in `AWS_SECRET_ACCESS_KEY=` and `DB_PASS=`, and tokens of GitLab, npm and PyPI. If you have published before, press Publish once after upgrading, since the page keeps the old text until then, and change a password that was on it.
- `loadcap awake` on Linux no longer says the machine is kept awake when `systemd-inhibit` is refused, as it is over SSH by default: it now says the machine is not kept awake, shows the refusal, and exits with status 1. Thanks to @zhuzihao0912-ui (#118).
- A build under `loadcap cap` or `loadcap fan`, or resumed after a pause, could hang for good on macOS and Linux with tools that give each command a process group of its own, such as Ninja and Turborepo. A command that was stopped at the moment it got its group was never continued.
- When memory runs short, the guard first asks the job to stop that uses far more memory than it asked for, and says so (`it asked for 4 GB, uses 65 GB`). Before, it took the newest job of the lowest priority, however small, one after another ([details](docs/architecture.md#whom-the-guard-asks-first)).
- The plugins for Claude Code and Codex and the Gemini CLI extension start their hook with the system's `python3`. Before, they took the first one in `PATH`, which can be in a project's own `.venv/bin`, where a command inside the agent's sandbox can write, while the hook runs outside of it. Hooks from `loadcap agents install --hooks` were not affected.
- `loadcap agents install` and `uninstall` now only replace or remove a complete marker block, so your own notes stay when a marker is missing. Thanks to @Alexander683 (#105).
- `loadcap run` says when `config.json` has a setting it doesn't know, such as `job_max_ram` instead of `job_max_ram_gb`. A misspelled memory limit used to be no limit at all. If the JSON is broken and has `job_max_ram_gb` in it, it says where and doesn't start the command. Thanks to @lechu776 (#112).
- `loadcap agents install --cursor` with a folder that doesn't exist now says so and changes nothing. It used to create the misspelled folder. `uninstall --cursor` says when there is nothing to remove. Thanks to @Leonidas328 (#113).
- A command that ends while the coordinator is away keeps its result: `loadcap run` leaves it in a small file, and the coordinator reads it when it is back. Before, the dashboard said the command had to be started again, even when it had succeeded. If nobody can know the result (in an agent's sandbox, or when `loadcap run` was killed), the job says "Result unknown" and asks you to check the output. Resume and Relaunch never run such a job again.
- `loadcap uninstall --purge` deletes nothing when `LOADCAP_HOME` names a folder that also has other files in it, and says so. Before, it deleted everything in that folder.
- A command that is over almost at once is now always shown as finished. Before, it could stay at "Needs relaunch" although it had succeeded, and Resume would have run it a second time.
- `nohup loadcap run ... &` goes on when its terminal is closed, also while it still waits in the queue. Before, the command was ended although `nohup` stood in front of it.
- macOS: a Ctrl-C or SIGTERM to `loadcap run` always reaches the command at once. Now and then it was passed on only when the command had already ended.
- Training client: a training started again from the beginning in the same folder keeps its new checkpoints, and `restore()` goes on from them. Before, they were deleted as long as the earlier training's had higher steps. Those stay too until the new training has come as far.
- Training client: a first validation value that is NaN no longer keeps `best.pt` from ever being replaced.
- The history says how a job really ended ([every case](docs/agent-integration.md#how-a-run-can-end)): "Refused" and "Failed to start" with the reason instead of "Cancelled", and no longer "User" for a running job you cancelled. In the API, a refused `loadcap run` ends as `refused`, also when that happens while it waits. Thanks to @flaviomartil (#21).
- A waiting command that you cancelled or stopped no longer starts when its `loadcap run` then loses touch with the queue for a minute, unless loadcap doesn't answer at all. A command that runs without the queue is shown as running until it has really ended, also when its `loadcap run` was killed. Before, it was shown as cancelled from the start.
- A command you cancel while it waits stays cancelled when the answer to its first request got lost, or when its `loadcap run` was asleep in between: it says so and exits with status 1. A `--max-wait` that ran out during sleep counts too. Before, such a command could still start.
- Stop on a job that is still waiting leaves it paused. Before, its `loadcap run` turned that into a cancelled job a moment later.
- `loadcap run` no longer leaves a second entry in the history when the answer to its first request got lost, and time spent telling a slow coordinator no longer counts as run time.
- `loadcap agents install`, `uninstall` and `loadcap init` write through a linked `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` to your dotfiles. They used to replace the link with a separate file. The file keeps its permissions, and a private one no longer becomes readable for others.
- `loadcap agents install` and `uninstall` leave a Claude skill named `loadcap` alone when it is your own, has your changes or is a link, and the files next to it too. A linked Cursor rule stays as it is as well.
- `loadcap agents install --gemini` and `loadcap doctor` follow `GEMINI_CLI_HOME`, as Gemini CLI does.
- The agent hook now waits up to 3 seconds for the coordinator instead of 1, so heavy commands still queue when the machine is overloaded and slow to answer (#53).
- The agent hook now looks through `cross-env` (also with `npx` and in `package.json` scripts), `caffeinate`, `env` options such as `-u` and `-i`, and `nice -10`. Thanks to @Alexander683 (#99).
- The agent hook leaves `nx run-many -t serve` alone, and package scripts that also start a server, such as `next build && next start`. They kept their place in the queue for as long as the server ran. The build in such a script isn't queued either. The same goes for a watcher (`--watch`), and for a server in a script that it calls or in its `pre` or `post` script.
- The agent hook no longer queues one end of a pipeline when the other end is already behind `loadcap run`, or when the pipeline goes on in the next line: the two could wait for each other. It also leaves commands with `PYTHONPATH=… NAME+=…` in front alone.
- One Codex permission rule with a variable in it, such as `pattern = ["git", BRANCH]`, no longer keeps the agent hook from queueing every command.
- A plain `loadcap run` command is paused at once before the machine sleeps. Before, it ran on, and closing the lid of a Mac had to wait up to 20 seconds for it.
- `loadcap doctor` and `loadcap init` recognize the plugin when it comes from another marketplace than loadcap's own. They used to offer a second hook.
- The package now contains the license of React, which the dashboard uses.
- The dashboard's header no longer covers itself in windows between 721 and 1399 px wide: the counts and the guard get a row of their own.
- `loadcap awake --` now reports a missing command instead of silently starting a timed keep-awake session. Thanks to @YousufJumani (#66).
- `loadcap awake 30` starts nothing and shows the right command, `loadcap awake -m 30`. Thanks to @Leonidas328 (#116).
- `loadcap awake -m` now rejects 0, negative, NaN and infinite minutes. `-m 0` kept a Mac awake until the process was ended by hand, and so did times under a second, which are now rounded up to one second. Thanks to @imanhaikal (#97).
- `loadcap run` now rejects negative, NaN and infinite values for `--cpu`, `--ram`, `--vram` and `--est` before starting a coordinator or command. Thanks to @jql039103-glitch (#75).
- `loadcap uninstall --purge` now reports incomplete data folder removal and exits with status 1 if files remain. Thanks to @YousufJumani (#76).
- A build or a test run that takes longer than 15 minutes is no longer flagged with "has not saved a checkpoint". Only jobs that can save one are.
- `loadcap status` keeps each job on one line even when its label or reason contains line breaks or tabs. Thanks to @diosmentiras (#87).
- `tests/run_all.py` reports unknown suite names and exits with code 2 instead of silently skipping them. Thanks to @k48561276-a11y (#78).
- The public page also hides file paths when your account or computer is named like the folder they start with, such as `root` or `data`. Before, only the name was replaced and the rest of the path stayed visible. File paths right after Chinese or other non-Latin text are hidden too.
- `private=True` in a training script also counts under `loadcap run`: the job is then left out of the public page. Before, its name and metrics were on it.

## [0.4.0] - 2026-12-26

**After upgrading, run `loadcap init` again.** This restarts the coordinator so the fixes take effect.

### Added

- An explicit `loadcap run --cpu N` now asks Cargo, Go, `cmake --build` with Ninja or Xcode, and `pytest -n auto` or `-n logical` to use N workers. Your own worker settings take precedence. Disable this for one run with `--no-worker-limits` or for all runs with `LOADCAP_WORKER_LIMITS=0` ([details](docs/agent-integration.md#workers-inside-a-command)) (#49).

### Fixed

- A job that fits only by using some reserved RAM can start alone after 30 seconds on an idle machine. If it still won’t fit, the queue explains what to change (#45).
- On macOS, loadcap discounts memory that running jobs still hold when deciding whether another job fits (#46).
- Stop and Cancel now end frozen workers even if the paused job’s main process has died (#51).

## [0.3.0] - 2026-12-26

**After upgrading, run `loadcap init` again.** It restarts the coordinator service. Until then, the new command and agent hook may still be talking to an older coordinator that lacks these features.

### Added

- `loadcap run` learns CPU and memory needs from earlier runs in the same project. Explicit `--cpu` and `--ram` flags still win (#39).
- `loadcap sizes` shows local history. Use `forget` to clear it, `off` to disable learning and `on` to resume it (#39).
- Waiting commands show their queue position, what they need, what’s free and which jobs hold the rest (#39).
- Commands now queue in Codex CLI’s default and read-only sandboxes without network access. Set `"sandbox_queue": false` in `config.json` and restart the coordinator to disable this (#40).
- A benchmark on a Mac with 7 GB: four builds started at once were not done after 5 minutes in any of four runs. Through
  loadcap 0.2.1 they took 2.4 to 3.2 minutes ([numbers and limits](docs/benchmark.md#on-a-mac)) (#44).

### Changed

- Startup errors explain what went wrong and how to fix it. `loadcap init` suggests a first job to try on the dashboard (#42).
- `loadcap agents install` follows `CODEX_HOME` and `CLAUDE_CONFIG_DIR`, uses the configured port and reminds you to open a new session (#42).
- The website adds a benchmark figure and guides to exit code 137, JavaScript heap errors and running agents in parallel Git worktrees (#38).
- The [Linux documentation](docs/architecture.md#background-priority-on-linux) explains why background priority has no effect there. An ordinary user can lower CPU priority but may lack permission to restore it (#37).

### Fixed

- Waiting commands survive a coordinator restart. If it stays down for about a minute, they run directly and return their own exit code (#39).
- Rerunning `loadcap init` after a macOS upgrade restarts the coordinator even when the service file hasn’t changed (#42).
- Setup works without a systemd user session. In that case, `loadcap run` starts the coordinator on demand (#42).
- Commands still run when loadcap can’t write its data folder. Missing commands exit with code 127 (#42).
- Abandoned requests no longer block the queue. Raising the memory reserved for the system drops requests that can no longer fit (#41).
- Loadcap checks free memory and current job usage together to avoid promising the same memory twice (#41).
- Pauses and stops survive restarts, and workers no longer stay frozen or slow after loadcap releases them (#41).
- CPU and fan limits stay active when a worker exits. Fan limits pause running jobs instead of queued commands (#41).
- On macOS, changing the system clock no longer makes running jobs appear to have exited (#41).
- Stop and Cancel reach workers even after their parent exits. Termination signals also reach commands during startup (#41).
- Force-killing a waiting `loadcap run` normally frees its queue position within about 15 seconds, even in a shared session (#43).
- Nested commands share the outer job’s reservation so they can’t get stuck waiting for resources it holds (#43).

## [0.2.1] - 2026-12-26

### Added

- A benchmark of jobs that together need more memory than the machine has, with every raw result:
  [docs/benchmark.md](docs/benchmark.md).

### Fixed

- The memory guard could ask a job that was still waiting for its lease to stop. After some swap growth this kept
  the guard active on an idle machine, and the queue never moved again. It now leaves waiting jobs alone.

## [0.2.0] - 2026-12-26

### Added

- A hook for Codex CLI and Claude Code that puts `loadcap run` in front of heavy commands before they run
  (#7): `loadcap agents install --codex --claude --hooks`. It leaves alone what it cannot parse with
  certainty, commands named in your permission rules, and everything when the coordinator does not answer.
- The hook and the loadcap skill as a plugin for Codex and Claude Code, with this repository as the
  marketplace (`Ibrahem-al/loadcap`, plugin `loadcap@loadcap`).
- `loadcap mcp`: a stdio MCP server (standard library only) with the tools `status`, `would_fit`, `list_jobs`,
  `pause_job`, `resume_job`, `stop_job` and `set_cpu_cap`. Releases attach it as `loadcap-mcp-<version>.mcpb`
  and list it in the MCP Registry as `io.github.Ibrahem-al/loadcap`.
- `GET /leases/check`: whether a job of a given size would start now, queue or be refused, without reserving
  anything.
- A website with guides for slow Macs, CPU and memory limits: https://ibrahem-al.github.io/loadcap/, checked
  by `scripts/check_site.py`.
- The Homebrew formula is built and tested in CI, and each release attaches it with its checksum filled in.
- `tests/run_all.py -j N` runs the regression suites side by side.
- `GET /prometheus`: machine, guard, cap and queue gauges in the Prometheus text exposition format, for
  existing Prometheus or Grafana setups (local-only, like the rest of the API).

### Changed

- Inside an agent's sandbox, `loadcap run` no longer tries to start a coordinator there: it says that it cannot
  reach one and runs the command directly.

### Fixed

- `client.py`: a process forked from a training job (a DataLoader worker, `multiprocessing`) could ignore a
  SIGTERM sent right after it started, leaving whoever sent it waiting. It now dies on the first one.
- Installed with Homebrew on macOS, the background service pointed at the folder of one version and would have
  stopped working after `brew upgrade`. It now uses the path that stays.
- With a proxy configured (`http_proxy`, or in the macOS network settings), loadcap asked the proxy for the
  coordinator on this machine, did not reach it, and ran commands without a lease. Requests to this machine
  now never go through a proxy.
- macOS: with a CPU cap or fan limit active, a process that ended while loadcap was looking at it could make
  loadcap let go of everything it was slowing for a moment, with an error in the log.

## [0.1.0] - 2026-12-13

First public release, extracted from a private tool. Early and macOS-first; the core also runs on
Linux with the macOS-only parts disabled.

### Added

- Coordinator (`loadcap serve`, `loadcap-coordinator`): a FastAPI service bound to `127.0.0.1:7777` with
  state in SQLite (WAL) under `~/.loadcap`.
- `loadcap run [--cpu N] [--ram GB] [--gpu] [--vram GB] [--est MIN] [--priority 1|2|3] [--label TEXT] --
  <cmd>`: leases resources, waits while the machine is full, runs the command in its own process group,
  forwards signals, keeps the command's exit code (128 + the signal number when the command is killed by a
  signal, as in a shell) and releases the lease at the end. Runs the command directly if the coordinator
  cannot be started.
- Leases and admission: CPU cores, RAM against free memory minus a headroom (by default 15 % of the
  machine's RAM, between 1.5 and 8 GB) and RAM still
  promised to granted leases (measured as private footprint or USS), GPU slots, and caps on cores, RAM
  and concurrent jobs (`max_cpu_cores`, `max_ram_gb`, `max_mac_jobs`, `mac_gpu_slots`). A queue ordered
  by session priority and age.
- Swap/RAM guard: trips on swap growth (or any swap in strict mode), critical memory pressure, or free RAM
  under the headroom; refuses new leases and asks the lowest-priority, newest job to save and stop, with
  SIGTERM and SIGKILL escalation only for processes the coordinator can prove it owns.
- Job control: pause (freezing coordinator-launched process groups in place), resume, stop with memory
  freed, "stop after next save", cancel, pause-all and resume-all. Relaunch of exited jobs from their
  `resume_cmd` through admission is opt-in (`LOADCAP_ALLOW_RELAUNCH=1` or `allow_relaunch` in
  `config.json`, never through the API); otherwise Resume asks the job's agent session to relaunch it.
- Live CPU cap (`loadcap cap <10-95|off>`) and, on macOS, a fan limit (`loadcap fan
  quiet|balanced|full|<rpm>`) that slow jobs with background priority and SIGSTOP/SIGCONT slices, and
  pause jobs for heat as a last resort.
- A watchdog that continues every process the coordinator stopped if the coordinator dies.
- External cap file (`~/.loadcap/run/external_cap.json`) and a dependency-free reader
  (`loadcap/external_cap.py`) so other tools can slow down cooperatively.
- Tier 3 handling of busy children of coding-agent CLIs while a cap is active: background priority on
  macOS (`throttle_agent_children`, on by default) and opt-in duty slicing (`throttle_agent_duty`).
- Peer throttler support (`LOADCAP_PEER_PIDS_CMD`): process groups another throttler controls are never
  sliced.
- Sleep and wake handling on macOS through a Swift helper (`sleepwatch`), and fan and thermal readings
  through another (`fanwatch`), compiled by `loadcap install` when `swiftc` is available.
- `loadcap awake` to keep the machine from idle-sleeping (`caffeinate` on macOS, `systemd-inhibit` on
  Linux).
- `loadcap install`, `uninstall [--purge]`, `init`, `start`, `shutdown`: a launchd user agent on macOS or
  a systemd user unit on Linux, no root needed.
- `loadcap status`, `pause`, `resume`, `stop`, `cancel`, `stop-after-save` (one line each, `--json` for
  the coordinator's answer).
- Opt-in agent rules: `loadcap agents install|uninstall|show` for Codex CLI, Claude Code (with a skill),
  Gemini CLI and Cursor, written between markers with timestamped backups.
- Training client (`loadcap/client.py`, standard library only): checkpoints by compute time with at most
  15 minutes of work at risk for steps of normal length, exact restore (RNG and data-loader position via
  `ResumableSampler`), pause/stop/cancel at every step, run ownership of checkpoint folders, and support
  for Google Colab and Kaggle through the optional relay. `python -m loadcap.selftest` checks resume bit
  for bit after a SIGKILL.
- React dashboard served by the coordinator, live over Server-Sent Events.
- HTTP API for sessions, heartbeats, jobs, leases, settings and dashboard records (`docs/API.md`).
- Optional self-hosted relay (`relay/`, off by default) for cloud jobs' control and progress, and for a
  read-only public snapshot published by hand.
- Local-only API protections: Host and Origin checks, refusal of cross-site browser requests, framing and
  content-type headers, request size and nesting limits.
- Regression suites that run against isolated coordinators, never the default instance. Before the
  extraction, the suites were run against the original single-file layout as a baseline; every step of the
  extraction and of the split of `core.py` into the `loadcap.core` package was checked against it (the
  same checks pass, and none that passed fails).

### Fixed

- The leader of a process group loadcap launched was reaped while other members of the group were still
  running, after which the guard could no longer SIGKILL a worker that ignores SIGTERM and the group id
  could be reused. (This bug was in the code loadcap was extracted from.)
- `loadcap run` interrupted or refused while its lease was queued no longer leaves a job stuck in
  `running`.
- A test run under a parent `loadcap run` inherited its job id variables, so the training client tried to
  attach to a job that does not exist on the test instance; the test runner clears them.
