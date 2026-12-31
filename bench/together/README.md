# Can I run two of these at the same time?

What happens when a developer tool runs twice at once: in two folders, in the same folder, and beside another command of the same tool.
The pages are at <https://ibrahem-al.github.io/loadcap/run-two-at-once/>. They have little to do with loadcap itself.

- `<family>.json`: the measurements, one entry for each command. The pages are made from them.
- `overview.html`: the text around the big table.
- `numbers.html`: the text of [the page with every pair](https://ibrahem-al.github.io/loadcap/run-two-at-once/numbers/), its totals and the CSV file.
- `translations/`: the sentences of the pages in other languages.
- `scripts/`: the programs that measured it.

All of it is under the [Apache License 2.0](../../LICENSE), like the rest of the repository.

## Correct an entry

A number is wrong, your version behaves differently, or you know a better way out? Change the JSON file, then:

```bash
python3 scripts/together.py      # writes the pages
python3 scripts/check_site.py    # says if something doesn't fit
```

Open a pull request with the JSON file and the pages. Say in it what you ran, on which system and how often, and paste the output. Raise the family's `updated` date.
A result from Linux or Windows is welcome: we only have one Mac. Add it to `notes`, with the system, the file system and the version.
On Linux `/tmp` is often in memory (`df -T /tmp` says tmpfs). To measure on your disk, name a folder that doesn't exist yet with `--root`, if the script has it, or set `TMPDIR`.
Without a pull request, [an issue](https://github.com/Ibrahem-al/loadcap/issues/new/choose) with the same facts helps as well.

The page with every pair and its CSV file change by themselves. The picture there doesn't, and needs no new one for each correction: it has a date. To draw it again, run
`python3 scripts/together.py --picture share.html`, open the file in a window of 1200 x 630 and save a screenshot as `site/run-two-at-once/numbers/og.png`.

## Add a tool

Put an entry into the family that fits. Required are the fields without a "can be left out":

| Field | What it says |
|---|---|
| `tool`, `version`, `command` | what was run, with the exact version |
| `do` | one or two sentences: what should somebody do? |
| `two_folders`, `same_folder` | a case, see below |
| `beside` | cases with another command, named in `with`. Can be left out |
| `messages` | the exact text people see, so that they find the page by it. Can be left out |
| `silent` | what goes wrong without any message. Can be left out |
| `tried` | the setting that helped, tried by you, with the numbers. Can be left out |
| `shares` | files, ports and caches that two runs have in common. Can be left out |
| `read` | what you only read, or didn't try. Can be left out |
| `notes`, `again` | about the measurement; a second try. Can be left out |
| `docs` | links. Can be left out |
| `scripts` | what measured it. Without one, the page says "Not run by us" |
| `system` | for example `Ubuntu 26.04, Ryzen 9` |

A case is `{"verdict": ..., "says": "One sentence.", "rounds": 20, "bad": 3}`. Without a measurement leave out `rounds` and `bad`. The verdicts:

- `safe`: no failed command and no wrong result
- `waits`: the second one waits, then goes on
- `slower`: right, but work is done again
- `breaks`: a command fails or refuses
- `wrong-result`: the commands report success, and something is lost, mixed up or left over
- `unknown`: not tried, or the trial couldn't tell

Text between backticks becomes code. A new family also needs its name in `FAMILIES` in `scripts/together.py`. Its fields `machine` and `elsewhere` say where it was
measured and where not, if that wasn't the Mac below.

What we ask of a measurement: at least 10 rounds, each compared with the same command run alone; the current stable version; a small project of your own
that anybody can make again; a check that sees a wrong result, not only an exit code; and "not reproduced in 10 rounds" instead of "safe" if you expected a fault and saw none.

## Chinese and Japanese

The overview and four families are also in Chinese and Japanese. Their numbers, commands and messages come from the same JSON files;
`translations/zh.json` and `translations/ja.json` hold only the sentences, each under its English one, letter for letter.

You don't need to translate anything to correct an entry. A sentence without a translation stands there in English, and `together.py` names it at the end.
To correct a translation, change it there and run `python3 scripts/together.py`. It refuses a translation in which a number, a command between backticks
or a link differs from the English text. Corrections from native speakers are very welcome: nobody has checked these pages yet but the AI that wrote them.

Another family gets its pages when its name is in `TRANSLATED` in `scripts/together.py` and its sentences are in both files.
A new language is one more file; its home page in `site/` must be there already, because header and footer come from it.

## Run the scripts again

Each works in a temporary folder of its own, with its own home folder and caches, and deletes only that. Still, read a script before you run it: some download
packages, start servers on ports between 8700 and 8900, or stop the build servers of the tool they measure. `--list` or the text at the top names the cases.

| Script | Measures | Needs |
|---|---|---|
| `js-install-together.py`, `js-install-lost-add.sh`, `js-install-lost-edit.mjs` | npm, pnpm, Yarn, Bun, Corepack | Node, npm |
| `js-build-run.py` | Vite, Next.js, webpack, tsup | Node, npm |
| `js-test-twice.py`, `js-test-small.sh` | Jest, Vitest, Mocha, `node --test` | Node 24, npm |
| `browsers-measure.mjs`, `browsers-cypress-install.mjs` | Playwright, Puppeteer, Cypress' installer | Node, npm |
| `js-check-run.py`, `js-check-*-repro.*` | tsc, ESLint, Prettier, Biome, Turborepo, Nx | Node, npm, git |
| `python-together.py`, `python-dmypy-orphan.sh` | uv, pip, pytest, mypy, Ruff, Poetry, tox, nox | Python 3.11 |
| `rust-together.py` | Cargo, nextest, sccache, rust-analyzer | cargo and the tool |
| `go-twice.py` | Go, golangci-lint, gopls | go, git and the tool |
| `jvm-together.py`, `jvm-gradle-stuck-repro.sh` | Gradle, Kotlin, Maven, sbt | a JDK and the tool |
| `native-together.py` | Make, Ninja, CMake, ccache, Meson, Bazel | a C++ compiler and the tool |
| `swift-together.py` | SwiftPM, SwiftLint, SwiftFormat | macOS with Xcode |
| `dotnet-together.py`, `dotnet-server-lost-tmpdir.sh` | dotnet, NuGet | an SDK that nothing else uses meanwhile |
| `scripts-together.py` | Bundler, RSpec, Composer, PHPUnit, Mix, Deno, Zig | the tool |
| `data-together.py` | SQLite, PostgreSQL, Redis, Django, Prisma | the tool |
| `git-together.py` | git, Git LFS, pre-commit, lefthook, husky | git and the tool |
| `infra-together.py` | Terraform, OpenTofu, Helm, Ansible, act | the tool; for Helm a Kubernetes API server |
| `rails-together.py` | Ruby on Rails | Ruby with rails, sqlite3, pg, puma, propshaft; PostgreSQL |
| `laravel-together.py` | Laravel | PHP, Composer; PostgreSQL |
| `alembic-piptools-buf-together.py` | Alembic, pip-compile, buf | uv; PostgreSQL; buf and protoc |
| `flutter-dart-together.py` | Dart, build_runner, Flutter | flutter |
| `storybook-angular-together.py` | Storybook, Angular | Node, npm |
| `android-together.py` | Android builds | a JDK, Gradle, an Android SDK |
| `sites-together.py` | Astro, Nuxt, SvelteKit | Node, npm |
| `bundlers-together.py` | esbuild, Rollup, Rspack, Parcel, Tailwind CSS | Node, npm |
| `expo-together.py` | Expo, Metro | Node, npm |
| `wrangler-together.py` | Wrangler, all local | Node, npm |
| `lint-staged-together.py` | lint-staged, oxlint, Stylelint, Knip, Changesets | Node, npm, git |
| `migrations-together.py` | Drizzle Kit, Knex, goose, golang-migrate, dbmate | Node, npm; PostgreSQL; goose and migrate |
| `docs-together.py` | Sphinx, MkDocs, Docusaurus, VitePress | Node, npm, uv |
| `python-checks-together.py` | coverage.py, Black, isort, Pylint, Pyright | uv, Node |
| `docker-together.py` | docker build, Docker Compose | a Docker that nobody else uses: it deletes images and volumes |

The last fifteen share `pairs.py`. A new case is one function there: it plays a round and names what is wrong. `pairs.py` runs it together, one after the other
(the control) and once with something spoiled or a wrong answer expected on purpose, which the check has to notice. Copy one of them to begin a new tool. `Build` in it compares
what a command writes with three builds alone, and `serve` looks at two development servers.

Claude, an AI model, wrote and ran them on one Mac (macOS 27.2.1, M5 Pro), which was busy with other work; Docker on one of GitHub's Ubuntu machines. The raw lines of the single rounds are not in this folder.
