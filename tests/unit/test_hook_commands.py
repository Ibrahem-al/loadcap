"""What the agents' hook does with the commands that coding agents run all day: a table, input -> label or None (left alone).

A heavy command that is missed is a small loss. A light one that waits, or one that never ends and keeps its place, is not.
"""
import json
import os
import shlex
import sys

import pytest

from loadcap import agent_hooks, run_sizes

sys.path.insert(0, os.path.dirname(agent_hooks.SCRIPT))
import pre_tool_use as hook  # noqa: E402
sys.path.pop(0)

COMMON = [line.rsplit(" -> ", 1) for line in """
npm install -> None
npm ci -> None
npm test -> npm test
npm run build -> npm run build
npm run lint -> None
npm run typecheck -> npm run typecheck
npm run dev -> None
npm run test:unit -> None
npm run check -> npm run check
npm run format -> None
npm test -- src/a.test.ts -> None
npm exec -y -- vite build -> vite build
npm exec --yes vite build -> vite build
npx -p typescript tsc --noEmit -> tsc
npx --package=typescript -- tsc --noEmit -> tsc
npx -y -p create-vite create-vite app -> None
pnpm install -> None
pnpm build -> pnpm build
pnpm build --mode staging -> pnpm build
pnpm test --run -> pnpm test
pnpm test --coverage -> pnpm test
pnpm test --watch -> None
pnpm test src/a.test.ts -> None
pnpm ci -> None
pnpm run check -> pnpm run check
pnpm -C . exec vite build -> vite build
pnpm -C . exec vite -> None
pnpm --color build -> pnpm build
pnx vite build -> vite build
corepack pnpm build -> pnpm build
corepack enable -> None
npx pnpm@12 run build -> pnpm run build
yarn build -> yarn build
yarn test --watch -> None
yarn run tsc --noEmit -> tsc
yarn run vite build -> vite build
yarn run vite -> None
yarn run -T tsc --noEmit -> tsc
yarn run --top-level vitest run -> vitest
yarn run -T vite -> None
bun install -> None
bun run build -> bun run build
bun test -> bun test
bun test src/a.test.ts -> None
bun test --watch -> None
bun test -t login -> None
bun test --parallel -> bun test
bun test --retry 2 --environment jsdom -> bun test
bun test --only-failures -> bun test
bun test --only -> None
bun test --inspect-wait -> None
deno test -A --parallel -> deno test
deno test --allow-read=. -> deno test
deno test a_test.ts -> None
deno test --filter x -> None
deno test --watch -> None
deno run -A main.ts -> None
deno test --config deno.json --junit-path out.xml -> deno test
deno task dev -> None
deno task build -> deno task build
deno task test src/a.test.ts -> None
deno task gone -> None
deno run -A npm:vite build -> vite build
deno run -A npm:vite@7 build -> vite build
deno run -A npm:vite -> None
bun build src/index.ts -> None
bun next build -> next build
bun --bun next build -> next build
bun --bun run build -> bun run build
bun run --bun build -> bun run build
bun run -b build -> bun run build
bun run next build -> next build
bun run next dev -> None
bun x --bun next build -> next build
bunx -b vite build -> vite build
bun --bun vite -> None
bun install vite build -> None
bun run --parallel build dev -> None
npx tsc --noEmit -> tsc
npx tsc --noEmit --pretty false -> tsc
npx tsc --noEmit --incremental false --types node --checkers 4 -> tsc
npx tsc src/a.ts --noEmit -> None
npx tsc -noEmit -watch -> None
npx tsc -b -watch -> None
npx tsc -b -v packages -> tsc
npx tsc -b -v --clean -> None
npx tsc --noEmit --Watch -> None
npx tsc -W -> None
npx tsc -V -> None
npx tsc --lsp --stdio -> None
npx tsc --api -> None
npx vue-tsc --build -> vue-tsc
npx vue-tsc --noEmit --watch -> None
npx tsgo --noEmit -> tsgo
npx tsgo --lsp --stdio -> None
npx svelte-check --tsconfig ./tsconfig.json -> svelte-check
npx svelte-check --watch -> None
npx vitest run -> vitest
npx vitest run src/a.test.ts -> None
npx vitest run -- src/a.test.ts -> vitest
npx vitest run --exclude e2e --coverage.reporter text --max-workers 2 -> vitest
npx vitest run --lastFailed -> None
npx vitest --testTimeout 8000 run --coverage -> vitest
npx vitest --testTimeout 8000 run src/a.test.ts -> None
npx vitest --testTimeout 8000 watch -> None
npx vitest run --test-name-pattern=adds -> None
npx vitest run --tags-filter=unit -> None
npx vitest run -p=unit -> vitest
npx vitest --project unit* --project scripts-unit --no-watch -> vitest
npx vitest run --coverage --project=unit -> vitest
npx vitest run --project unit src/a.test.ts -> None
npx vitest --project unit -t adds -> None
npx vitest bench --project=unit -> None
npx vitest --listTags -> None
npx vitest --clearCache -> None
npx vitest --inspectBrk --no-file-parallelism -> None
npx vitest --inspect-brk -> None
npx jest src/a.test.ts -> None
npx jest -- src/a.test.ts -> None
npx jest -w 4 -> jest
npx jest --max-workers 2 -> jest
npx jest --run-in-band --no-cache -> jest
npx jest --debug -> jest
npx jest --coverage --collectCoverageFrom src/**/*.js --testPathIgnorePatterns e2e -> jest
npx jest --testPathIgnorePatterns e2e src/a.test.ts -> None
npx jest --collectTests -> None
npx jest --only-changed -> None
npx jest --changed-since=main -> None
npx jest --clear-cache -> None
npx jest --watch-all -> None
npx eslint . -> None
npx prettier --check . -> None
npx playwright test -> playwright test
npx playwright test --project chromium --workers=2 -> playwright test
npx playwright test e2e/login.spec.ts -> None
npx playwright test -g login -> None
npx playwright install -> None
npx playwright test --debug=cli -> None
npx playwright test --ui-host=0.0.0.0 -> None
npx playwright test --ui-port 8080 -> None
env PWDEBUG=1 npx playwright test -> None
npx playwright show-report -> None
npx cypress run --headed --no-exit -> None
npx cypress run -> cypress run
npx cypress run --spec a.cy.ts -> None
npx next build -> next build
npx next dev -> None
npx next build --debug -> next build
npx react-router build -> react-router build
npx react-router dev -> None
npx remix vite:build -> remix vite:build
npx react-scripts build -> react-scripts build
npx react-scripts test -> None
npx expo export -p web -> expo export
npx expo start -> None
npx tauri build --debug -> tauri build
npx tauri dev -> None
npx tauri icon build -> None
cargo tauri build -> cargo tauri build
cargo tauri dev -> None
npx ng build -> ng build
npx ng b -> ng build
npx ng test -> None
npx ng test --no-watch -> ng test
npx ng test --watch=false -> ng test
npx webpack --mode production -> webpack
npx webpack-cli build -> webpack-cli
npx webpack server -> None
npx webpack version -> None
npx webpack -v -> None
npx webpack i -> None
npx rspack build -> rspack
npx rspack dev -> None
npx rsbuild build -> rsbuild build
npx rsbuild -> None
npx docusaurus build -> docusaurus build
npx docusaurus start -> None
npx storybook build -o out -> storybook build
npx storybook dev -p 6006 -> None
npx vitepress build docs -> vitepress build
npx vitepress dev docs -> None
sphinx-build -M html docs out -j auto -w warnings.txt -> sphinx-build -j
python -m sphinx -j8 -b html docs out -> sphinx -j
sphinx-build -j 2 docs out -> None
sphinx-build docs out -> None
npx rollup -c -> rollup
npx rollup --config x.mjs -> rollup
npx rollup -cw -> None
npx rollup -c --watch -> None
npx parcel build src/index.html -> parcel build
npx parcel src/index.html -> None
npx lerna run build -> lerna build
npx lerna run build,test --stream --scope web -> lerna build
npx lerna run dev -> None
npx lerna run build,dev -> None
npx lerna publish -> None
npx turbo run build -> turbo build
npx turbo run lint build test:unit --filter web -> turbo build
npx turbo run build --dry=json -> None
npx turbo run build --dry-run=json -> None
npx turbo run build --ui stream --cache-workers 4 -> turbo build
npx turbo run build --remote-cache-timeout 60 --summarize true -> turbo build
npx turbo run build dev -> None
npx turbo build web#start -> None
npx turbo run build deploy -> None
npx turbo run lint -> None
npx turbo watch build -> None
npx turbo run typecheck -> turbo typecheck
npx turbo run lint check-types --filter web -> turbo typecheck
npx turbo run lint format check -> None
npx turbo run typecheck dev -> None
npx nx typecheck web -> nx typecheck
npx nx build web -> nx build
npx nx run web:build:production -> nx build
npx nx run web:serve -> None
npx nx build web --configuration production -> nx build
npx nx test web --testFile=a.spec.ts -> None
npx nx test web -- src/a.test.ts -> None
npx nx run-many -t build test --parallel 3 -> nx run-many
npx nx run-many -t build serve -> None
npx nx run-many --target=clean --all -> None
npx nx run-many -t clean build -> nx run-many
npx nx affected -t format -> None
npx nx run-many --target build serve -> None
npx nx affected -t=build,watch -> None
pytest -> pytest
pytest -q tests/test_a.py -> None
pytest -q -- tests/test_a.py -> None
pytest -q -- tests -> pytest
pytest -x -k name -> None
pytest -f -> None
pytest -xf -> None
pytest --looponfail -> None
pytest -n 4 -f -> None
pytest -n auto --looponfail -> None
pytest -rf --ff -> pytest
pytest -V -> None
pytest -n auto -V -> None
pytest --cov=pkg --cov-report term-missing --cov-fail-under 80 -> pytest
pytest --ds proj.settings --timeout 60 --timeout-method thread -> pytest
pytest -n auto -> pytest -n
pytest -n auto -k foo -> None
pytest -n auto --lf -> None
pytest -n 4 tests/test_a.py::test_b -> None
pytest -n auto tests/unit -> pytest -n
pytest -n auto --ignore tests/slow.py -> pytest -n
pytest -n auto -m slow -> pytest -n
python -m pytest tests/ -v -> pytest
uv run pytest -> pytest
uv sync -> None
pip install -e . -> None
ruff check . -> None
mypy . -> None
python manage.py runserver -> None
python manage.py test --parallel -> manage.py test
./manage.py test --parallel 4 -> manage.py test
uv run manage.py test --parallel=auto -> manage.py test
django-admin test --parallel -> manage.py test
python manage.py test -> None
python manage.py test --parallel 1 -> None
python manage.py test --parallel 4 app.tests -> None
coverage run -m pytest -> pytest
uv run coverage run -m pytest tests/test_a.py -> None
uv run --only-dev cargo nextest run -> cargo nextest
uv run --locked --no-default-groups --group test pytest -> pytest
uv run --only-dev ruff check -> None
uvx pytest -> pytest
uvx ruff check -> None
maturin develop --release -> maturin develop
uv run maturin build -> maturin build
maturin sdist -> None
bundle exec rspec -> rspec
rbenv exec bundle exec rspec -> rspec
bin/rspec --format documentation -> rspec
rspec spec/a_spec.rb -> None
rspec -e login -> None
rspec --only-failures -> None
rspec -n -> None
rspec --only-pending -> None
rspec -v -> None
rspec --tag ~slow spec -> rspec
rspec --tag ~slow --tag login -> None
rspec --tag ~slow spec/a_spec.rb -> None
rspec --profile 10 -> rspec
rspec --profile -- spec/a_spec.rb -> None
bin/rails test -> rails test
bundle exec rails test:all -> rails test
bin/rails test test/models/a_test.rb -> None
rails test -n login -> None
bin/rails db:test:prepare test -> rails test
bin/rails db:test:prepare test test:system -> rails test
bin/rails test:system -> rails test
bin/rails db:test:prepare -> None
bin/rails db:test:prepare test test/models/a_test.rb -> None
rails server -> None
rails console -> None
bundle exec rake test -> rake test
rake db:test:prepare spec -> rake spec
bundle exec rake parallel:spec -> rake parallel:spec
rake parallel:prepare parallel:test[4] -> rake parallel:test
bin/rails parallel:spec -> rails parallel:spec
rake parallel:spec[4,models] -> None
rake parallel:create -> None
rake -> None
rake test db:drop -> None
bundle exec parallel_rspec -n 4 spec/ -> parallel_rspec
parallel_test -t rspec --group-by runtime --runtime-log tmp/r.log spec -> parallel_test
parallel_rspec spec/models -> None
parallel_rspec --only-group 1 -n 4 spec -> None
parallel_test -e true -> None
bundle install -> None
vendor/bin/paratest -p8 -> paratest
vendor/bin/pest --parallel --processes=10 -> pest
vendor/bin/pest -> None
vendor/bin/pest --parallel --filter login -> None
vendor/bin/pest --parallel tests/ATest.php -> None
php artisan test --parallel -> artisan test
php artisan test -p --filter=x -> None
php artisan test -> None
php artisan serve -> None
vendor/bin/phpstan analyse --memory-limit=2G src tests -> phpstan
php -d memory_limit=-1 vendor/bin/phpstan analyse -c phpstan.neon -> phpstan
vendor/bin/phpstan analyse src/A.php -> None
vendor/bin/phpstan -> phpstan
vendor/bin/phpstan --memory-limit=1G -> phpstan
vendor/bin/phpstan -V -> None
vendor/bin/phpstan clear-result-cache -> None
vendor/bin/phpstan analyse --watch -> None
vendor/bin/psalm --no-cache --threads=8 -> psalm
vendor/bin/psalm --init -> None
vendor/bin/rector -> rector
vendor/bin/rector process --dry-run -> rector
vendor/bin/rector process src/A.php -> None
vendor/bin/rector list-rules -> None
php -S localhost:8000 -> None
go build ./... -> go build
go build ./cmd/app -> None
go install ./... -> go install
go install ./cmd/app -> None
go install example.com/tool/...@latest -> None
go test ./... -> go test
go test ./pkg/a -> None
go vet ./... -> go vet
go vet ./cmd/app -> None
go -C backend test ./... -> go test
go test -fuzz=FuzzParse ./... -> None
go test -fuzz FuzzParse -fuzztime 30s ./... -> go test
gotestsum -> gotestsum
gotestsum --format testname -- -race ./... -> gotestsum
gotestsum --watch -> None
gotestsum tool slowest -> None
gotestsum -- ./pkg/a -> None
gotestsum -- -fuzz=X ./... -> None
golangci-lint run -> golangci-lint
golangci-lint run -j 4 ./... -> golangci-lint
golangci-lint run a.go -> None
golangci-lint fmt -> None
go run . -> None
go mod tidy -> None
cargo build --release -> cargo build
cargo check -> cargo check
cargo test -> cargo test
cargo clippy --all-targets -- -D warnings -> cargo clippy
cargo fmt -> None
cargo run --release -> None
cargo watch -x test -> None
cargo install --list -> None
cargo install --path . --debug -> cargo install
cargo install cargo-pgo --version 0.2.9 -> cargo install
cargo clippy --version -> None
cargo nextest run --version -> None
cargo tauri build --version -> None
cargo test -- --version -> cargo test
cargo --config net.offline=true build -> cargo build
cargo --color always test -> cargo test
cargo d --no-deps -> cargo doc
cargo fix --lib -> cargo fix
cargo nextest r -> cargo nextest
cargo nextest list -> None
cargo +nightly miri test -> cargo miri
cargo miri run -> None
cargo llvm-cov --lcov --output-path lcov.info -> cargo llvm-cov
cargo llvm-cov report -> None
cargo llvm-cov run -> None
./gradlew build -> gradle build
./gradlew build -x test -> gradle build
./gradlew :app:assembleDebug -> gradle assembleDebug
./gradlew clean -> None
./gradlew bootRun -> None
./gradlew bootRun -x test -> None
./gradlew build bootRun -> None
./gradlew test --continuous -> None
./gradlew test --debug-jvm -> None
./gradlew build --debug -> gradle build
./gradlew build -it -> None
./gradlew build serve -> None
./gradlew build dev -> None
./gradlew build composeUp -> None
./gradlew :app:dependencies --configuration compileClasspath -> None
./gradlew dependencyInsight --dependency test -> None
./gradlew jvmTest -> gradle jvmTest
./gradlew bootJar -> gradle bootJar
./gradlew :app:shadowJar -> gradle shadowJar
./gradlew jar -> gradle jar
./gradlew cleanJar -> None
./gradlew nativeCompile -> gradle nativeCompile
mvn -Pnative native:compile -> mvn native:compile
./gradlew :shared:allTests -> gradle allTests
./gradlew :shared:linkDebugFrameworkIosSimulatorArm64 -> gradle linkDebugFrameworkIosSimulatorArm64
./gradlew assembleSharedXCFramework -> gradle assembleSharedXCFramework
./gradlew :web:wasmJsBrowserDistribution -> gradle wasmJsBrowserDistribution
./gradlew jsBrowserProductionWebpack -> gradle jsBrowserProductionWebpack
./gradlew publishToMavenLocal -> gradle publishToMavenLocal
./gradlew cleanJsBrowserDistribution -> None
./gradlew jsBrowserProductionWebpack --continuous -> None
./gradlew wasmJsBrowserDevelopmentRun -> None
./gradlew cleanTest -> None
./gradlew test --tests LoginTest -> gradle test
mvn -q -DskipTests package -> mvn package
mvn --debug test -> mvn test
mvn clean test-compile -> mvn test-compile
mvn compile exec:java -> None
mvn package jetty:run-war -> None
mvn package spring-boot:run@web -> None
mvn package liberty:devc -> None
mvn -Dmaven.surefire.debug test -> None
mvn -pl test dependency:tree -> None
mvn -P test spring-boot:help -> None
mvnd clean install -> mvn install
sbt test -> sbt test
sbt clean Test/compile -> sbt compile
sbt core/test -> sbt test
sbt clean coverage test coverageAggregate -> sbt test
sbt +test -> sbt test
sbt ++2.13.16 test -> sbt test
sbt -mem 4096 testFull -> sbt testFull
sbt -> None
sbt run -> None
sbt ~test -> None
sbt test console -> None
mvn clean install -> mvn install
mvn clean -> None
mvn spring-boot:run -> None
mvn package spring-boot:run -> None
swift build -> swift build
swift test -> swift test
swift test list -> None
swift build --show-bin-path -> None
swift test --show-codecov-path -> None
swift test -l -> None
swift build --print-manifest-job-graph -> None
swift test --enable-code-coverage -> swift test
swift package resolve -> None
swift run -> None
xcodebuild -list -> None
xcodebuild -help -> None
xcodebuild -showTestPlans -scheme App -> None
xcodebuild -showBuildTimingSummary -scheme App build -> xcodebuild build
xcodebuild -find-executable swift -> None
xcodebuild test -enumerate-tests -> None
xcodebuild -downloadAllPlatforms -> None
xcodebuild -importPlatform a.dmg -> None
xcodebuild -scheme App -derivedDataPath build clean -> None
xcodebuild -scheme App -derivedDataPath build test -> xcodebuild test
xcodebuild -exportArchive -archivePath build/App.xcarchive -exportPath build -exportOptionsPlist e.plist -> None
xcrun xcodebuild -scheme App build -> xcodebuild build
xcrun simctl list -> None
dotnet build -> dotnet build
dotnet build App.sln -t:Rebuild /p:X=Y -> dotnet build
dotnet build -t:Run -f net10.0-android -> None
dotnet build /t:Clean -> None
dotnet build -t:Clean;Build -> dotnet build
dotnet build -getProperty:TargetPath -> None
dotnet build -t:Build -getProperty:TargetPath -> dotnet build
dotnet build -pp:out.xml -> None
dotnet build /? -> None
dotnet test --no-build -> dotnet test
dotnet test -t --no-build -> None
dotnet pack -c Release -> dotnet pack
dotnet pack --no-build -> None
dotnet msbuild App.sln -m:4 -> dotnet msbuild
dotnet msbuild -version -> None
dotnet run -> None
dotnet watch test -> None
msbuild App.sln -m -> msbuild
xcodebuild -scheme App clean build -> xcodebuild build
xcodebuild -scheme App clean -> None
xcodebuild -scheme App -showBuildSettings build -> None
xcodebuild -resolvePackageDependencies -> None
make -> None
make -j8 -> make -j
make -j8 -w -> make -j
make -w -j 8 all -> make -j
make -j8 clean -> None
make -j 8 CC=clang clean -> None
make -C sub -j $(nproc) clean -> None
make -j8 clean all -> make -j
make -j8 run -> None
make -j8 all docs-serve -> None
make -j4 flash monitor -> None
make -j8 menuconfig -> None
make -j8 defconfig -> None
make -C docs -j8 livehtml -> None
make -j8 docs-live -> None
make -j8 runserver -> None
make -j4 compose-logs -> None
make -j8 console -> None
make -kj8 -> make -j
scons -j8 -> scons -j
scons -Qj8 platform=macos target=editor -> scons -j
scons -w platform=macos --jobs=$(nproc) -> scons -j
scons -> None
scons -j2 -> None
scons -j8 -c -> None
scons -j8 run -> None
scons -j8 --interactive -> None
make -sj8 check -> make -j
ninja -C build -> ninja
ninja -C run -> ninja
ninja clean -> None
cmake -B build -> None
cmake --build build -> cmake --build
cmake --build build --target clean -> None
cmake --build build --target=clean -> None
cmake --build build --target clean all -> cmake --build
cmake --build build --target=run -> None
cmake --build build --target app run -> None
cmake --build build --target menuconfig -> None
cmake --build build -- -j4 -> cmake --build
cmake --build --list-presets -> None
cmake --workflow --preset ci -> cmake --workflow
ninja -C build monitor -> None
ninja -tcompdb -> None
ctest --test-dir build -j8 -> ctest -j
ctest --test-dir build --parallel -> ctest -j
ctest --test-dir build -> None
ctest -j8 -R login -> None
ctest -j8 -N -> None
meson compile -C build -> meson compile
meson test -C build -> meson test
meson test -C build login -> None
meson test --suite unit -> None
meson setup build -> None
meson compile -C build --clean -> None
bazel --output_base /x build //... -> bazel build
bazel coverage //... -> bazel coverage
bazel run //a -> None
buck2 test //... -> buck2 test
buck2 --isolation-dir agent2 build //... -> buck2 build
mix compile --warnings-as-errors -> mix compile
mix deps.compile -> mix deps.compile
mix test --max-cases 4 -> mix test
mix test test/a_test.exs:12 -> None
mix test --slowest 10 --cover -> mix test
mix precommit -> mix precommit
mix dialyzer --format short -> mix dialyzer
mix release --overwrite -> mix release
mix do deps.get + compile --warnings-as-errors -> mix compile
mix do compile --warnings-as-errors + test --warnings-as-errors -> mix test
mix do deps.get, compile -> mix compile
mix do compile + test test/a_test.exs -> mix compile
mix do --app web test -> mix test
mix do --app web --app api compile + phx.server -> None
mix do --app web run --no-halt + compile -> None
mix do deps.get + ecto.migrate -> None
mix do compile + phx.server -> None
mix do compile + run --no-halt -> None
mix do compile + cmd ./serve -> None
mix help dialyzer -> None
mix dialyzer.explain unknown_type -> None
mix test -n login -> None
mix test -b -> None
mix test --stale -> None
mix test --listen-on-stdin -> None
mix test.watch -> None
mix phx.server -> None
mix run --no-halt -> None
dune build -> dune build
dune build @all --profile release -> dune build
dune build @fmt -> None
dune build -w -> None
dune runtest -> dune runtest
dune test test/unit -> None
dune exec ./main.exe -> None
zig build -Doptimize=ReleaseFast --summary all -> zig build
zig build test -> zig build
zig build test --fuzz -> None
zig build --watch -> None
zig build run -> None
zig build -l -> None
zig build --fetch -> None
zig build test --test-timeout 30s --error-style minimal -> zig build
zig build test --fork ../dep --prefix-include-dir inc -> zig build
zig test src/main.zig -> None
docker build . -> docker build
docker build --check . -> None
docker compose -f a.yml build web -> docker compose build
docker-compose -f a.yml build -> docker-compose build
docker compose -f build up -> None
docker compose up --build -> None
docker compose up -d --build -> docker compose up
docker compose -f a.yml up --build --wait web -> docker compose up
docker compose up -d --build --watch -> None
docker compose up -d -> None
docker-compose up -d --build -> docker-compose up
docker run -d --build x -> None
docker bake -> docker bake
docker buildx bake --print -> None
docker compose build --print -> None
docker build --call=targets . -> None
docker build --call check . -> None
docker compose logs build -> None
flutter test -> flutter test
flutter test test/a_test.dart -> None
flutter build apk --debug -> flutter build
flutter test --platform chrome -> flutter test
fvm flutter build apk -> flutter build
fvm use 3 -> None
dart test --coverage=c -> dart test
dart test test/a_test.dart -> None
dart test -n login -> None
dart run bin/server.dart -> None
ffmpeg -i a.mov -c:v libx264 b.mp4 -> ffmpeg
ffmpeg -i a.mov -c copy b.mp4 -> None
ffmpeg -i a.mov -frames:v 1 b.png -> None
ffmpeg -f avfoundation -i 1 b.mp4 -> None
ffmpeg -f avfoundation -t 5 -i 1 b.mp4 -> ffmpeg
ffmpeg -re -i a.mp4 -f flv rtmp://x -> None
ffmpeg -stream_loop -1 -i a.mp4 b.mp4 -> None
ffmpeg -hide_banner -i a.mp4 -> None
ffmpeg -i a.mp4 -hide_banner -> None
ffmpeg -i a.mp4 -f null /dev/null -> ffmpeg
ffmpeg -i a.mov -c copy -c:v libx264 b.mp4 -> ffmpeg
ffmpeg -i a.mov -codec:v copy -an b.mp4 -> None
ffmpeg -i a.mov -vn -acodec copy b.mka -> None
ffmpeg -i a.mov -ar 16000 b.wav -> None
ffmpeg -i a.mov -frames 1 b.png -> None
ffmpeg -i a.mp4 -map 0:s:0 b.srt -> None
ffmpeg -i a.srt b.vtt -> None
ffmpeg -i a.mp4 -vf subtitles=a.srt b.mp4 -> ffmpeg
ffmpeg -i a.wav -af loudnorm=print_format=json -f null - -> None
ffmpeg -i a.mp4 -af loudnorm=print_format=json -f null - -> ffmpeg
ffmpeg -i a.mp3 -filter_complex showwaves b.mp4 -> ffmpeg
ffmpeg -i a.png -vf scale=640:-1 b.webp -> None
ffmpeg -i f%04d.png b.mp4 -> ffmpeg
ffmpeg -i a.mp4 f%04d.png -> ffmpeg
ffmpeg -i rtsps://cam/1 b.mp4 -> None
ffmpeg -i tcp://0.0.0.0:9000?listen b.mp4 -> None
ffmpeg -listen 1 -i http://0.0.0.0:8080 b.mp4 -> None
ffmpeg -i /dev/video0 b.mp4 -> None
ffmpeg -f decklink -i Mini b.mp4 -> None
ffmpeg -readrate 1 -i a.mp4 b.m3u8 -> None
ffmpeg -f lavfi -i testsrc=duration=10 b.mp4 -> ffmpeg
ffmpeg -f lavfi -i testsrc b.mp4 -> None
HandBrakeCLI --input a.mkv --output b.mp4 -> HandBrakeCLI
HandBrakeCLI -i a.mkv -o b.mp4 -w 1280 -> HandBrakeCLI
HandBrakeCLI -i a.mkv --scan -> None
HandBrakeCLI -i a.mkv -o b.mp4 -t 0 -> None
/Applications/Blender.app/Contents/MacOS/Blender -b a.blend -a -> blender render
blender -b --python-console -> None
npx remotion render src/index.ts Main out.mp4 -> remotion render
npx remotion studio -> None
npx remotion lambda render url Main -> None
webpack -w -> None
vite build -w -> None
nx run-many -t serve -> None
nx run-many --target=serve --all -> None
nx affected --targets=build,serve -> None
nx run-many -t build -> nx run-many
nx affected --target=build --base=dev -> nx affected
nx run-many -t build --projects=serve,dev -> nx run-many
cross-env NODE_ENV=production webpack -> webpack
npx cross-env NODE_ENV=production webpack -> webpack
npx -y cross-env@7 NODE_ENV=production webpack -> webpack
timeout 1 cargo build -> None
gtimeout -k 5 600 npm test -> None
nice env A=1 timeout 60 pytest -> None
""".strip().splitlines()]


def scripts(folder, name="root", more=None, **s):
    folder.mkdir(exist_ok=True)
    (folder / "package.json").write_text(json.dumps(dict({"name": name, "scripts": s}, **(more or {}))))
    return str(folder)


def label(command, cwd):
    hit = hook.heavy(command.split(), cwd)
    return hit[0] if hit else None


@pytest.mark.parametrize("command, want", COMMON, ids=[c for c, _ in COMMON])
def test_common_commands(tmp_path, command, want):
    cwd = scripts(tmp_path, build="vite build", test="vitest", lint="eslint .", typecheck="tsc --noEmit", dev="vite", format="prettier --write .",
                  check="tsc --noEmit && eslint . && vitest run", **{"test:unit": "vitest run src/a.test.ts"})
    assert str(label(command, cwd)) == want


@pytest.mark.parametrize("command, want", [
    ("npm exec -y -- vite build", "vite build"),
    ("npm exec --yes vite build", "vite build"),
    ("npm --no-fund exec vite dev", "vite dev"),
    ("npm exec --no-fund vite dev", "vite dev"),
    ("pnpm --filter web exec vercel dev", "vercel dev"),
    ("npm --prefix web exec -- quarto preview", "quarto preview"),
    ("bun --filter web x react-router dev", "react-router dev"),
    ("bun --bun run dev", "bun run dev"),
    ("node /a/node_modules/npm/bin/npm-cli.js exec -- vercel dev", "vercel dev"),
    ("node /a/node_modules/npm/bin/npx-cli.js -y react-router dev", "react-router dev"),
])
def test_unwraps_package_manager_commands_after_global_options(command, want):
    assert " ".join(run_sizes.unwrap(command.split())) == want


@pytest.mark.parametrize("command, want", [
    ("npm --prefix web run dev", "npm run dev"),
    ("npm --prefix=web run dev", "npm run dev"),
    ("npm --silent run dev", "npm run dev"),
    ("npm --loglevel verbose run dev", "npm run dev"),
    ("pnpm --filter web run dev", "pnpm run dev"),
    ("pnpm -F web run dev", "pnpm run dev"),
    ("pnpm --silent run dev", "pnpm run dev"),
    ("pnpm --reporter append-only run dev", "pnpm run dev"),
    ("yarn --cwd web run dev", "yarn run dev"),
    ("yarn --silent run dev", "yarn run dev"),
    ("bun --cwd web run dev", "bun run dev"),
    ("bun --silent run dev", "bun run dev"),
    ("pnpm --silent dev", "pnpm dev"),
    ("yarn --cwd web dev", "yarn dev"),
    ("bun --cwd web dev", "bun dev"),
])
def test_unwraps_package_manager_options_before_run(command, want):
    assert " ".join(run_sizes.unwrap(command.split())) == want


@pytest.mark.parametrize("command, want", [
    ('sbt "core / test"', 'sbt test'),
    ('sbt "Test / compile"', 'sbt compile'),
    ('sbt "clean; coverage; test; coverageReport"', 'sbt test'),
    ('sbt "project core" test', 'sbt test'),
    ('sbt "set core / Test / parallelExecution := false" test', 'sbt test'),
    ('sbt "+ core/test"', 'sbt test'),
    ('sbt "++2.13.16 test"', 'sbt test'),
    ('sbt "project test"', None),
    ('sbt "testOnly a.LoginTest"', None),
    ('sbt "~ test"', None),
    ('sbt "test; run"', None),
    ('sbt "; ~test"', None),
    ('sbt "project core; run"', None),
])
def test_an_sbt_command_can_have_spaces_and_semicolons_in_it(command, want):
    assert ([hit[0] for hit in [hook.heavy(shlex.split(command), "/")] if hit] or [None]) == [want]


def test_the_tauri_script_of_a_new_project(tmp_path):
    """create-tauri-app writes `"tauri": "tauri"`, and what it is to do comes from the command line."""
    cwd = scripts(tmp_path, tauri="tauri")
    assert [label(c, cwd) for c in ("npm run tauri build", "pnpm tauri dev", "yarn tauri info")] == ["npm run tauri", None, None]


def test_bun_runs_a_script_by_its_name(tmp_path):
    """...unless the name is one of its own commands: `bun build` bundles files, and `bun ci` installs."""
    cwd = scripts(tmp_path, tauri="tauri", typecheck="tsc -b", dev="vite", build="vite build", ci="vite build", **{"build:web": "vite build"})
    assert [label(c, cwd) for c in ("bun typecheck", "bun build:web", "bun tauri build")] == ["bun typecheck", "bun build:web", "bun tauri"]
    assert [label(c, cwd) for c in ("bun build", "bun ci", "bun dev", "bun tauri dev")] == [None] * 4


@pytest.mark.parametrize("script, queued", [
    ("vite build && node server.js", False), ("vite build; ./bin/app", False), ("vite build && docker compose up", False),
    ("next build && concurrently a b", False), ("next build && npm run other", False), ("next build && npm run gone", False),
    ("npm run nested", False), ("next build && playwright test --ui", False), ("next build && rollup -c -w", False),
    ("next build && esbuild a.ts --serve", False), ("turbo run build dev", False), ("turbo run build && node a.js", False),
    ("node gen.js && next build", True), ("next build && rollup -c && cp a b", True), ("next build && npm run lint", True),
    ("next build && make lint", False), ("next build && run-p lint", True), ("next build && run-p lint other", False), ("run-s lint build", True),
    ("run-p lint nested", False), ("npm-run-all -p lint build", True), ("npm-run-all -p lint gone", False), ("next build && run-p l*", True),
    ("concurrently \"npm:lint\" \"tsc --noEmit\"", True), ("concurrently \"vite\" \"tsc -w\"", False), ("concurrently -n a,b 'next build' 'node a.js'", False),
    ("next build && next export", True), ("next build | tee log", True), ("timeout 60 next build", True), ("tsc && tsup", True),
    ("cross-env NODE_ENV=production webpack", True), ("npx cross-env NODE_ENV=production next build", True), ("cross-env NODE_ENV=development next dev", False), ("turbo run build --ui stream", True),
])
def test_a_package_script_is_queued_only_when_it_surely_ends(tmp_path, script, queued):
    cwd = scripts(tmp_path, it=script, other="node server.js", nested="vite build && npm run other", lint="eslint .",
                  build="vite build")
    assert bool(label("npm run it", cwd)) == queued


@pytest.mark.parametrize("name, trusted", [
    ("build", True), ("test", True), ("build:web", True), ("web:build", True), ("test:e2e", True), ("postbuild", True), ("prebuild:web", True),
    ("build:watch", False), ("build:serve", False), ("test:watch", False), ("test:ui", False), ("build-and-serve", False), ("dev:build", False),
    ("serve-app", False), ("start", False), ("preview", False), ("dev:all", False), ("rebuild-all", False), ("latest", False)])
def test_a_script_called_build_or_test_is_trusted_to_end(tmp_path, name, trusted):
    for step in ("node scripts/copy.js", "tsx x.ts", "sh x.sh", "npm run other"):
        cwd = scripts(tmp_path, other="node gen.js", **{name: "next build && " + step})
        assert bool(label("npm run " + name, cwd)) == trusted, step


@pytest.mark.parametrize("script, queued", [
    ("run-s db:migrate build:next", True), ("run-s migrate:* build:next", True), ("npm-run-all db:migrate -p build:next", True),
    ("run-p --race db:migrate build:next", True), ("concurrently npm:db:migrate npm:build:next", True),
    ("run-s build:next start", False), ("run-p preview build:next", False), ("run-s gone build:next", False)])
def test_run_s_in_a_build_script_trusts_its_steps_as_double_ampersands_do(tmp_path, script, queued):
    """`"build": "run-s db:migrate build:next"` (ixartz/Next-js-Boilerplate): nobody here knows drizzle-kit, but a build ends."""
    steps = {"db:migrate": "dotenv -c -- drizzle-kit migrate", "migrate:a": "./migrate", "build:next": "next build", "start": "next start",
             "preview": "vite preview"}
    assert label("npm run build", scripts(tmp_path, build=script, **steps)) == ("npm run build" if queued else None)
    assert label("npm run it", scripts(tmp_path, it=script, **steps)) is None


@pytest.mark.parametrize("script, queued", [
    ("node scripts/build.js", True), ("./scripts/test", True), ("sh -e build.sh", True), ("bun run build.ts", True), ("tsx tools/build.mts --all", True), ("wasm-pack build", True),
    ("mocha --reporter spec test/", True), ("node --test", True), ("npm run clean && npm run work", True), ("run-s clean work", True),
    ("eslint . && mocha", True), ("NODE_ENV=production node build.js", True),
    ("npm run clean && cp -r a b", False), ("echo \"Error: no test specified\" && exit 1", False), ("node -e \"process.exit(1)\"", False),
    ("tsup", False), ("eslint .", False), ("react-scripts test", False), ("ng test", False), ("make", False), ("karma start", False),
    ("node server.js", False), ("node --watch a.js", False), ("npm run gone", False), ("jest --watch", False), ("vitest src/a.test.ts", False)])
def test_a_build_or_test_script_that_starts_something_unknown(tmp_path, script, queued):
    """vuejs/core, react, prettier and many more have `"build": "node scripts/build.js"`: nobody sees in there, but the name says enough."""
    for name in ("build", "test"):
        cwd = scripts(tmp_path, clean="rimraf dist", work="node work.js", **{name: script})
        hit = hook.heavy(["npm", "run", name], cwd)
        assert hit == (("npm run " + name, 4, 4, "short") if queued else None)
        assert label("npm run it", scripts(tmp_path, clean="rimraf dist", work="node work.js", it=script)) is None


def test_only_the_whole_unknown_build_and_only_by_these_names(tmp_path):
    cwd = scripts(tmp_path, build="node build.js", test="mocha", start="npm run build && ./server", dev="npm run build && vite",
                  check="npm run lint && npm run build && npm test", lint="eslint .", **{"build:css": "node css.js"})
    assert label("pnpm build", cwd) == "pnpm build" and label("npm test", cwd) == "npm test" and label("npm run check", cwd) == "npm run check"
    for c in ("pnpm build vue -f cjs", "npm test -- test/a.js", "npm test -- --watch", "npm run build:css", "npm start", "npm run dev", "node build.js"):
        assert label(c, cwd) is None, c


@pytest.mark.parametrize("step", [
    "node dist/server.js", "tsx watch a.ts", "node --watch a.js", "next start", "vite", "nodemon a.js", "docker compose -f a.yml up", "npm run other",
    "rollup -c -w", "rollup -cw", "esbuild a.ts --serve", "vitest --ui", "turbo run lint dev", "uvicorn a:app", "npm run dev",
    "node .output/server/index.mjs", "node dist/server/entry.mjs", "react-router-serve build/server/index.js", "wrangler dev", "expo start",
    "netlify dev", "sirv dist", "electron .", "browser-sync start", "chokidar 'src/**' -c x", "python3 -m http.server", "playwright show-report",
    "webpack-bundle-analyzer stats.json", "PWDEBUG=1 playwright test", "cross-env PWDEBUG=1 playwright test", "playwright test --ui-port=8080",
    "vite build -w", "tsc -w", "webpack server", "tail -f x.log", "docker compose watch", "docker compose up -d && docker compose logs -f",
    "sh -c 'vite preview'", "just serve", "make -C web serve", "task dev", "mise run dev", "run-p preview test", "yarn run vite",
    "concurrently \"vite preview\" \"playwright test\"", "concurrently npm:preview npm:test"])
def test_a_known_server_keeps_even_a_build_out(tmp_path, step):
    cwd = scripts(tmp_path, build="next build && " + step, other="cp a b && node server.js", dev="next dev", ok="npm run build",
                  preview="vite preview", test="playwright test")
    assert label("npm run build", cwd) is None and label("npm run ok", cwd) is None
    assert label("npm run build", scripts(tmp_path, build="next build", postbuild=step, other="node server.js", dev="next dev",
                                                 preview="vite preview", test="playwright test")) is None


@pytest.mark.parametrize("step", [
    "webpack-bundle-analyzer -m static stats.json", "docker compose up -d", "start-server-and-test start 3000 test", "cp -r dev dist", "tail -5 x.log",
    "concurrently -k -s first \"vite preview\" \"playwright test\"", "node scripts/dev-data.js", "docker compose logs", "PWDEBUG=0 playwright test"])
def test_a_step_that_only_looks_like_a_server(tmp_path, step):
    assert label("npm run build", scripts(tmp_path, build="next build && " + step)) == "npm run build"


def test_the_scripts_that_create_vue_writes(tmp_path):
    cwd = scripts(tmp_path, build='run-p type-check "build-only {@}" --', dev="vite", **{"type-check": "tsc --build", "build-only": "vite build"})
    assert hook.heavy(["npm", "run", "build"], cwd)[:3] == ("npm run build", 4, 4)
    assert label("npm run build -- --mode staging", cwd) == "npm run build" and label("npm run build -- --watch", cwd) is None
    assert label("npx run-p type-check build-only", cwd) == "run-p" and label("npx run-p dev build-only", cwd) is None


@pytest.mark.parametrize("build", ["tsc && webpack", "tsc -b && vite build", "tsc && rollup -c"])
def test_a_watcher_may_come_from_the_command_line(tmp_path, build):
    cwd = scripts(tmp_path, build=build)
    assert label("npm run build", cwd) and not label("npm run build -- -w", cwd) and not label("yarn build -w", cwd)


def test_what_is_heavy_in_the_script_before_counts(tmp_path):
    cwd = scripts(tmp_path, pretest="npm run build", build="next build", test="node --test")
    assert hook.heavy(["npm", "test"], cwd)[:3] == ("npm test", 4, 6)
    assert label("npm test", scripts(tmp_path, pretest="eslint .", test="node -e 1")) is None

@pytest.mark.parametrize("after, queued", [("node server.js", False), ("node \"$(cat x)\" <<E", True), ("node a.js", True), ("next start", False), ("next-sitemap", True)])
def test_a_script_that_npm_runs_afterwards_has_to_end_too(tmp_path, after, queued):
    assert bool(label("npm run build", scripts(tmp_path, build="next build", postbuild=after))) == queued


DENO = r"""{
  // "test": "a comment"
  "tasks": {
    "test": "deno test -A", /* the
    second one */ "web": "deno run -A npm:vite build", "url": "echo https://a.b // c,}",
    "check": "deno fmt --check && deno lint && deno task test",
    "cov": "deno test -A --coverage=cov && deno coverage cov",
    "ci": {"description": "all", "dependencies": ["test", "web"]},
    "copy": {"command": "deno run -A copy.ts", "dependencies": ["test"]},
    "build": {"command": "deno run -A copy.ts", "dependencies": ["web"]},
    "dev": "deno run --watch main.ts", "all": {"dependencies": ["dev", "test"]}, "serve-it": "deno task web && deno serve main.ts",
    "loop": {"dependencies": ["loop"]},
  },
}"""


@pytest.mark.parametrize("command, want", [
    ("deno task test", ("deno task test", 2, 3)), ("deno task test --watch", None), ("deno task test a_test.ts", None),
    ("deno task web", ("deno task web", 4, 4)), ("deno task url", None), ("deno task check", ("deno task check", 2, 3)),
    ("deno task cov", ("deno task cov", 2, 3)),
    ("deno task ci", ("deno task ci", hook.ALL, 4)), ("deno task copy", None), ("deno task build", ("deno task build", 4, 4)),
    ("deno task dev", None), ("deno task all", None), ("deno task serve-it", None), ("deno task loop", None),
    ("deno task from-npm", ("deno task from-npm", 4, 6)), ("deno task", None), ("deno task --eval test", None)])
@pytest.mark.parametrize("file", ["deno.json", "deno.jsonc"])
def test_deno_tasks(tmp_path, monkeypatch, file, command, want):
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    scripts(tmp_path, test="node --test", **{"from-npm": "next build"})
    (tmp_path / file).write_text(DENO)
    (tmp_path / "src").mkdir()
    for cwd in (tmp_path, tmp_path / "src"):
        hit = hook.heavy(command.split(), str(cwd))
        assert (hit[:3] if hit else None) == want


# (as in Laravel's starter kits, and a few that must stay out)
COMPOSER = {
    "test": ["@php artisan config:clear --ansi @no_additional_args", "@lint", "@types:check", "@php artisan test"],
    "types:check": ["phpstan analyse"], "lint": ["pint --parallel --test"], "ci:check": ["Composer\\Config::disableProcessTimeout", "@test"],
    "check": ["@putenv XDEBUG_MODE=off", "@types:check", "@test:one"], "test:one": "phpunit", "test:unit": 'XDEBUG_MODE="coverage" pest --parallel',
    "dev": ["Composer\\Config::disableProcessTimeout", "@php artisan dev"], "all": ["@types:check", "@dev"], "then": ["phpstan", "@php worker.php"],
    "loop": "@loop", "queued": "loadcap run -- phpstan"}


@pytest.mark.parametrize("command, want", [
    ("composer test", "composer test"), ("composer run test", "composer test"), ("composer run-script --timeout=0 -- types:check", "composer types:check"),
    ("composer -n ci:check", "composer ci:check"), ("composer check", "composer check"), ("composer test:unit", "composer test:unit"),
    ("composer test:unit -- --filter login", None), ("composer types:check src/A.php", None), ("composer types:check -- src", "composer types:check"),
    ("composer test:one", None), ("composer lint", None), ("composer dev", None), ("composer all", None), ("composer then", None), ("composer loop", None),
    ("composer queued", None), ("composer install", None), ("composer run -l", None), ("composer", None)])
def test_composer_scripts(tmp_path, command, want):
    assert label(command, str(tmp_path)) is None
    (tmp_path / "composer.json").write_text(json.dumps({"scripts": COMPOSER}))
    assert label(command, str(tmp_path)) == want


MAKEFILE = r"""
# as Go, Python and Rust projects write them
GO ?= go
GOTEST = $(GO) test
PKGS := $(shell go list ./... | grep -v e2e)
VERSION := $(shell git describe --tags 2>/dev/null)
FLAGS := -ldflags "-X main.version=$(VERSION)"
ifeq ($(OS),Windows_NT)
EXT := .exe
endif
.PHONY: all build test
.DEFAULT_GOAL := help
help: ; @echo "make test"
all: lint build ## everything
build: gen
	$(GO) build $(FLAGS) \
	-o bin/app$(EXT) ./...
one:
	go build -o bin/app ./cmd/app
test: export CGO_ENABLED = 0
test: | gen
	@echo ">> testing"
	-@$(GOTEST) $(TESTFLAGS) $(PKGS)
ci: build test
	./scripts/upload.sh
gen:
	go generate ./...
lint:
	@if ! command -v golangci-lint; then \
	echo install it; \
	fi
	golangci-lint run
everything: build
	./scripts/upload.sh
serve: build
	./bin/app serve
test-server: build
	./bin/app serve &
	npm run dev
sub:
	$(MAKE) -C sub check
web-build:
	cd web && npm run build
cover:
ifdef RACE
	go test -race ./...
else
	go test ./pkg
endif
wait:
	loadcap run -- go test ./...
py: export PYTHONPATH=src
py:
	uv run pytest $(ARGS)
loop: loop
	$(MAKE) loop
quick:
	timeout 60 go test ./...
%.o: %.c
	$(CC) -c $<
app: a.o
	$(CC) -o $@ $^
"""


@pytest.mark.parametrize("command, want", [
    ("make", None), ("make help", None), ("make build", ("make build", hook.ALL, 4)), ("make one", None), ("make test", ("make test", hook.ALL, 4)),
    ("make -s -C . test", ("make test", hook.ALL, 4)), ("make --directory=. test V=1", ("make test", hook.ALL, 4)), ("make GO=echo build", None),
    ("make lint test", ("make lint test", hook.ALL, 4)), ("make ci", ("make ci", hook.ALL, 4)), ("make everything", None), ("make gen", None),
    ("make all", ("make all", hook.ALL, 4)), ("make serve", None), ("make test-server", None), ("make sub", ("make sub", 4, 4)), ("make -C sub check", ("make check", 4, 4)),
    ("make web-build", ("make web-build", 4, 6)), ("make cover", None), ("make wait", None), ("make py", ("make py", 4, 4)), ("make py ARGS=tests/test_a.py", None),
    ("make py ARGS=$X", None), ("make loop", None), ("make quick", ("make quick", hook.ALL, 4)), ("make app", None), ("make a.o", None),
    ("make -n test", None), ("make -q test", None), ("make -f other.mk test", None), ("make nothing", None), ("make test $T", None),
    ("make -j8 one", ("make -j", hook.ALL, 4)), ("make -j2 test", ("make test", hook.ALL, 4)), ("gmake test", ("gmake test", hook.ALL, 4))])
def test_targets_of_a_makefile(tmp_path, monkeypatch, command, want):
    for name in ("GO", "RACE", "ARGS", "OS", "TESTFLAGS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    (tmp_path / "Makefile").write_text(MAKEFILE)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "Makefile").write_text("check:\n\tpytest\n\tnode gen.js\n")
    scripts(tmp_path / "web", build="next build")
    hit = hook.heavy(command.split(), str(tmp_path))
    assert (hit[:3] if hit else None) == want


def test_what_only_make_can_find_out_keeps_a_target_out(tmp_path):
    def asks(text, command="make test"):
        (tmp_path / "Makefile").write_text(text)
        return label(command, str(tmp_path))
    assert asks("test:\n\tpytest\n") == "make test"
    assert asks("test:\n\t$(TOOL)\n\nTOOL = pytest\n") == "make test"            # (a value may stand further down)
    assert asks("SHELL := /bin/bash -e\ntest:\n\tpytest\n") == "make test"
    for text in ("SHELL = python3\ntest:\n\tpytest\n", ".ONESHELL:\ntest:\n\tpytest\n", "include a.mk\nTESTS = $(FROM_A)\ntest:\n\t$(TESTS)\n",
                 "define run\npytest\nendef\ntest:\n\t$(run)\n", "$(eval $(call T,test))\n", "include a.mk\n"):
        assert asks(text) is None, text
    assert asks("include a.mk\nit:\n\tpytest\n", "make") is None                   # (the first target may be one of a.mk)
    assert asks("include a.mk\nit: other\n\tpytest\n", "make it") == "make it"     # (it comes before, so it ends)
    assert asks("T = pytest\nifdef CI\nT = ./serve\nendif\ntest:\n\t$(T)\n") is None


@pytest.mark.parametrize("text", [
    "\n".join("V%d = %s" % (i, "$(V%d) " % (i + 1) * 60) for i in range(8)) + "\ntest:\n\t$(V0)\n",
    "".join("t%d: t%d\n" % (i, i + 1) for i in range(3000)) + "test: t0\n\tpytest\n",
    "a" + " " * 200000 + "b\nx = " + "a\\\n" * 40000 + "\n" + "$(" * 50000 + "\ntest:\n\techo\n",
    "test:\n" + "\t$(MAKE) -C . test\n" * 300], ids=["variables", "targets", "one line", "itself"])       # (Windows: the name goes into a variable)
def test_a_hostile_makefile_takes_no_time(tmp_path, text):
    import time
    (tmp_path / "Makefile").write_text(text)
    start = time.process_time()
    try:
        assert label("make test", str(tmp_path)) is None
    except hook.UNREADABLE:
        pass                                # (the hook leaves the command alone then)
    assert time.process_time() - start < 3


JUSTFILE = r"""
set shell := ["bash", "-euo", "pipefail", "-c"]
set dotenv-load
profile := "dev"
root := justfile_directory()
alias t := test

default:
    just --list

# all tests, or those that are named
test *args:
    @go test {{ if args == "" { "./..." } else { args } }}

[group('tests')]
unit *args='./...':
    go test {{args}} -short
[doc("everything"), private]
ci: lint (unit "./...") && report
report:
    node report.js
lint:
    cargo clippy --all-targets -- -D warnings
build target=profile:
    cd {{root}} && cargo build --profile {{ target }}
serve port='8080': build
    ./target/debug/app --port {{port}}
one name:
    cargo test {{name}}
[parallel]
both: lint build
[confirm]
publish: build
    cargo publish
script:
    #!/usr/bin/env python3
    pytest
[windows]
os:
    ./serve.ps1
[unix]
os:
    pytest
"""


@pytest.mark.parametrize("command, want", [
    ("just", None), ("just --list", None), ("just unit", "just unit"), ("just unit ./pkg/a", None), ("just -q unit", "just unit"), ("just ci", "just ci"),
    ("just lint", "just lint"), ("just build", "just build"), ("just build release", "just build"), ("just lint build", "just lint build"),
    ("just serve", None), ("just one login", "just one"), ("just both", "just both"), ("just report", None), ("just script", None), ("just test", None), ("just t", None),
    ("just os", "just os" if os.name != "nt" else None), ("just web::test", None), ("just profile=x build", None), ("just nothing", None), ("just -f a unit", None)])
def test_recipes_of_a_justfile(tmp_path, command, want):
    (tmp_path / "justfile").write_text(JUSTFILE)
    (tmp_path / "src").mkdir()
    assert label(command, str(tmp_path)) == want and label(command, str(tmp_path / "src")) == want


def test_a_justfile_with_another_shell_or_folder(tmp_path):
    (tmp_path / ".justfile").write_text("set shell := ['python3', '-c']\nunit:\n  pytest\n")
    assert label("just unit", str(tmp_path)) is None
    (tmp_path / ".justfile").write_text("set working-directory := 'web'\nunit:\n  npm run build\n")
    scripts(tmp_path / "web", build="next build")
    assert label("just unit", str(tmp_path)) == "just unit"
    (tmp_path / ".justfile").write_text("unit a:\n  pytest\n")
    with pytest.raises(hook.UNREADABLE):    # (just only says that the argument is missing)
        label("just unit", str(tmp_path))


def test_a_script_that_goes_into_a_folder_first(tmp_path):
    scripts(tmp_path / "web", build="next build", dev="next dev")
    cwd = scripts(tmp_path, build="cd web && npm run build", all="cd web && npm run build && npm run dev")
    assert hook.heavy(["npm", "run", "build"], cwd)[:3] == ("npm run build", 4, 6) and label("npm run all", cwd) is None


def test_go_with_the_packages_from_go_list(tmp_path):
    assert hook.heavy(["go", "test", "$(go list ./... | grep -v e2e)"], str(tmp_path))[0] == "go test"
    assert hook.heavy(["go", "test", "$(go list ./cmd/app)"], str(tmp_path)) is None


def test_a_listed_composer_script(tmp_path):
    """One that isn't known to be heavy (PHPUnit is one process), but the project says so."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "composer.json").write_text(json.dumps({"scripts": {"test": "phpunit"}}))
    (tmp_path / ".loadcap.json").write_text(json.dumps({"commands": {"composer test": {"ram": 3}, "composer install": {"ram": 3}}}))
    for command, want in (("composer test", ({"ram": 3}, "composer test")), ("composer run test", ({"ram": 3}, "composer test")),
                          ("composer install", ({"ram": 3}, None))):
        assert hook.listed(command.split(), str(tmp_path)) == want


WORKSPACE = [
    ("pnpm -r run build", True), ("pnpm -r build", True), ("pnpm --recursive --parallel run build", True), ("pnpm --filter web build", True),
    ("pnpm --filter=@acme/web run build", True), ("pnpm -F ./apps/* build", True), ("pnpm -C apps/web build", True), ("pnpm -r test", True),
    ("pnpm --filter web dev", False), ("pnpm -r dev", False), ("pnpm --filter api build", False), ("pnpm --filter web... build", True),
    ("pnpm --filter ...^@acme/web run build", True), ("pnpm --filter web^... dev", False), ("pnpm --filter [main]... build", False),
    ("pnpm --filter gone build", False), ("pnpm --unknown web build", False), ("pnpm --filter web install", False), ("pnpm -C gone build", False),
    ("pnpm --filter", False), ("pnpm --filter web test src/a.test.ts", False), ("pnpm --filter old build", False),
    ("yarn workspace @acme/web build", True), ("yarn workspace @acme/web dev", False), ("yarn workspaces run build", True),
    ("yarn workspaces foreach -Apt run build", True), ("yarn workspaces foreach --from x run build", False),
    ("yarn workspaces foreach -Apt -j 4 --exclude root run build", True), ("yarn workspaces foreach -Wp --jobs=unlimited --no-private run build", True),
    ("yarn workspaces foreach -Apt run dev", False), ("yarn workspace @acme/web vite build", True), ("yarn workspace @acme/web exec vite build", True),
    ("yarn workspace @acme/web vite", False), ("pnpm --filter web exec vite build", True), ("pnpm -r exec tsc --noEmit", True),
    ("pnpm --filter web exec vite", False), ("pnpm -r exec rm -rf dist", False), ("pnpm --filter web test --run", True),
    ("pnpm -r --workspace-concurrency=1 build", True), ("pnpm -r --workspace-concurrency 1 --no-sort --bail build", True),
    ("pnpm --reporter=append-only -r build", True), ("bun run --filter @acme/web --parallel build dev", False), ("yarn --cwd apps/web build", True),
    ("npm run build -w @acme/web", True), ("npm run build --workspace=apps/web", True), ("npm -w apps/web run dev", False),
    ("npm run build --workspaces --if-present", True), ("npm --prefix apps/web run build", True), ("npm run dev --prefix apps/web", False),
    ("npm test -w apps/web -- src/a.test.ts", False), ("npm test -w apps/web", True), ("bun --filter @acme/web build", True), ("bun run --workspaces build", True), ("bun run --workspaces dev", False),
]


@pytest.mark.parametrize("pnpm", [True, False])
@pytest.mark.parametrize("command, queued", WORKSPACE, ids=[c for c, _ in WORKSPACE])
def test_packages_of_a_workspace(tmp_path, command, queued, pnpm):
    """The scripts of the packages that are chosen count, not those of the folder where the command is typed."""
    (tmp_path / "apps").mkdir()
    scripts(tmp_path, more={} if pnpm else {"workspaces": {"packages": ["apps/*", "!apps/old"]}},
            build="eslint .", dev="next build", test="next build")
    if pnpm:
        (tmp_path / "pnpm-workspace.yaml").write_text("# ours\npackages:\n  # all\n  - 'apps/*'\n  - \"!apps/old\"\ncatalog:\n  - x\n")
    scripts(tmp_path / "apps" / "web", "@acme/web", build="next build", dev="next dev", test="vitest")
    scripts(tmp_path / "apps" / "api", "@acme/api", build="tsup", dev="node server.js", test="node a.js")
    scripts(tmp_path / "apps" / "old", "old", build="next build && node server.js")
    assert bool(label(command, str(tmp_path))) == queued


def test_npm_workspace_parent_directory(tmp_path):
    cwd = scripts(tmp_path, more={"workspaces": ["packages/*", "other"]})
    (tmp_path / "packages").mkdir()
    scripts(tmp_path / "packages" / "web", "@demo/web", build="go build -p 1 ./...")
    scripts(tmp_path / "packages" / "api", "@demo/api", build="go build -p 2 ./...")
    scripts(tmp_path / "other", "other", build="node server.js")
    assert hook.heavy("npm run build -w packages".split(), cwd) == ("npm run build", 2, 4)
    assert label("pnpm --filter packages build", cwd) is None
    scripts(tmp_path / "packages" / "web", "@demo/web", build="node server.js")
    assert label("npm --workspace=./packages run build", cwd) is None
    scripts(tmp_path / "other", "other", build="next build")
    assert label("npm run build -w .", cwd) is None
    assert label("npm run build -w ./", cwd) == "npm run build"


@pytest.mark.parametrize("folder, command, want", [
    ("packages/api", "npm run build -w ..", "npm run build"),
    ("packages/api", "npm --workspace=../.. run build", "npm run build"),
    ("packages", "npm run check -w ../packages", None),
])
def test_npm_workspace_parent_from_a_subdirectory(tmp_path, folder, command, want):
    scripts(tmp_path, more={"workspaces": ["packages/*", "tools"]})
    (tmp_path / "packages").mkdir()
    scripts(tmp_path / "packages" / "api", "@app/api", build="node server.js", check="next build")
    scripts(tmp_path / "packages" / "ui", "@app/ui", build="next build", check="next build")
    scripts(tmp_path / "tools", "tools", build="next build")
    assert label(command, str(tmp_path / folder)) == want


def test_npm_workspace_repeated_separators(tmp_path):
    scripts(tmp_path, more={"workspaces": ["packages/*", "packages/ui/editor"]})
    (tmp_path / "packages").mkdir()
    cwd = scripts(tmp_path / "packages" / "api", "@app/api")
    ui = tmp_path / "packages" / "ui"
    scripts(ui, "@app/ui", build="next build")
    scripts(ui / "editor", "@app/editor", build="node server.js")
    assert label("npm run build -w @app/ui", cwd) == "npm run build"
    assert label("npm run build -w ..//ui/", cwd) is None
    scripts(ui / "editor", "@app/editor", build="go build -p 2 ./...")
    assert label("npm run build -w ..//ui/", cwd) == "npm run build"


def test_packages_that_are_built_at_once_add_up(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    scripts(tmp_path, more={"workspaces": ["*"]})
    for n in "abc":
        scripts(tmp_path / n, n, build="run -T tsc -p .")
    size = lambda c: hook.heavy(c.split(), str(tmp_path))[1:3]      # noqa: E731
    assert size("yarn workspaces foreach -At run build") == (2, 3) and size("yarn workspaces foreach -Apt run build") == (6, 4)
    assert size("yarn workspaces foreach -Apt -j 2 run build") == (4, 4)
    for n in "defgh":
        scripts(tmp_path / n, n, build="tsc")
    assert size("yarn workspaces foreach -Apt run build") == (hook.ALL, 4)


def test_one_package_without_an_end_keeps_all_out(tmp_path):
    scripts(tmp_path, more={"workspaces": ["*"]})
    scripts(tmp_path / "a", "a", build="next build")
    assert label("npm run build --workspaces", str(tmp_path)) == "npm run build"
    scripts(tmp_path / "b", "b", build="node server.js")
    assert label("npm run build --workspaces", str(tmp_path)) is None
    scripts(tmp_path, more={"workspaces": ["**"]})                  # (would search all of node_modules)
    assert label("npm run build -w a", str(tmp_path)) is None


@pytest.mark.parametrize("command, once", [
    ("npx vitest", False), ("npm test", False), ("npx vitest run", True), ("npx vitest --run", True), ("npx vitest --watch=false", True),
    ("npm test -- --run", True), ("npm run check", True)])
def test_vitest_watches_in_a_terminal(tmp_path, monkeypatch, command, once):
    cwd = scripts(tmp_path, test="vitest", check="tsc && vitest run")
    monkeypatch.delenv("CI", raising=False)
    assert label(command, cwd)
    monkeypatch.setattr(sys.modules["heavy_programs"], "TERMINAL", True)
    assert bool(label(command, cwd)) == once
    monkeypatch.setenv("CI", "1")
    assert label(command, cwd)


@pytest.mark.parametrize("version, ends", [("0.34.0", False), ("2.1.9", False), ("3.1.4", False), ("3.2.0", True), ("5.1.2", True), ("beta", True)])
def test_a_vitest_before_3_2_watches_without_a_terminal_too(tmp_path, monkeypatch, version, ends):
    """An agent's `npm test` never ended, and kept half of the cores in the queue meanwhile."""
    monkeypatch.delenv("CI", raising=False)
    cwd = scripts(tmp_path, test="npm run unit", unit="vitest --environment jsdom", check="tsc && vitest", once="vitest run", both="run-s once unit")
    web = scripts(tmp_path / "web", "web", test="vitest")
    (tmp_path / "node_modules" / "vitest").mkdir(parents=True)
    (tmp_path / "node_modules" / "vitest" / "package.json").write_text(json.dumps({"name": "vitest", "version": version}))
    for c in ("npm test", "npx vitest", "npm run check", "npm run both"):
        assert bool(label(c, cwd)) == ends, c
    assert bool(label("npm test", web)) == ends             # (a package of a workspace: Vitest lies above it)
    assert label("npm run once", cwd) and label("npm run unit -- --run", cwd) and label("npx vitest --watch=false", cwd)
    monkeypatch.setenv("CI", "1")
    assert label("npm test", cwd)


LAUNCHERS = [line.rsplit(" -> ", 1) for line in """
nice -10 cargo build -> cargo build
nice -n 10 cargo build -> cargo build
nice -n10 cargo build -> cargo build
nice --adjustment=10 cargo build -> cargo build
env -u CI cargo build -> cargo build
env --unset=CI FOO=1 cargo build -> cargo build
env -i -u CI cargo build -> cargo build
caffeinate -i cargo build -> cargo build
caffeinate -di cargo build -> cargo build
caffeinate -i -t 60 cargo build -> cargo build
/usr/bin/time -l cargo build -> cargo build
time -o f -v cargo build -> cargo build
mise exec -- cargo build -> cargo build
mise x node@22 -- npm run build -> npm run build
mise run build -> mise run build
direnv exec . make -j8 -> make -j8
nix develop -c cargo build -> cargo build
nix develop .#x --command cargo test -> cargo test
nix develop -> nix develop
dotenv -e .env -- next build -> next build
bundle exec rspec -> rspec
uvx pytest -> pytest
uvx --with pytest-xdist pytest -n auto -> pytest -n auto
uv tool run pytest -> pytest
uv run -m pytest -> pytest
uv run -q --env-file .env --directory api pytest -n 4 -> pytest -n 4
uv run --no-project --only-group test --with-requirements r.txt pytest -> pytest
uv --directory api run pytest -> pytest
coverage run --source=pkg -m pytest -q -> pytest -q
python -m coverage run -m pytest -> pytest
python -X dev -m pytest -> pytest
python -W error -m mypy src -> mypy src
python3 -u -m pytest -> pytest
python -u scripts/a.py -> python scripts/a.py
python manage.py test -> ./manage.py test
node --experimental-vm-modules node_modules/jest/bin/jest.js --ci -> jest --ci
node --max-old-space-size=8192 ./node_modules/.bin/tsc -b -> tsc -b
node node_modules/typescript/bin/tsc --noEmit -> tsc --noEmit
php -d memory_limit=-1 vendor/bin/phpstan analyse -> phpstan analyse
fvm flutter build apk -> flutter build apk
fvm use 3 -> fvm use 3
xcrun --sdk macosx swift build -> swift build
arch -arm64 swift build -> swift build
bash -lc 'npm run build' -> npm run build
""".strip().splitlines()]


@pytest.mark.parametrize("command, inner", LAUNCHERS, ids=[c for c, _ in LAUNCHERS])
def test_launchers_are_looked_through(command, inner):
    """By the hook and by `loadcap run`, which has a function of its own for it."""
    words = [w.text for w in hook.parse(command)[0].words]
    assert inner != "cargo build" or hook.heavy(words, None) == ("cargo build", hook.ALL, 8)
    assert " ".join(hook.unwrap(words)) == inner and " ".join(run_sizes.unwrap(words)) == inner


@pytest.mark.parametrize("command", [
    "node --inspect-brk node_modules/jest/bin/jest.js", "node server.js", "node --test", "python -m http.server", "uv run -m http.server", "coverage report",
    "coverage run app.py", "bash -c 'npm run build && node server.js'", "nix develop -c just serve", "bash scripts/ci.sh", "timeout 60 mise exec -- cargo build",
    "env", "env -i", "env -u CI", "env CI=1", "env -Z cargo build", "env --unset-extra cargo build", "env -C /tmp cargo build", "caffeinate",
    "caffeinate -t 60", "caffeinate -z cargo build", "caffeinate -iz cargo build", "nice -10", "nice -x cargo build", "cross-env NODE_ENV=production",
    "cross-env -x NODE_ENV=production webpack", "sudo make -j8"])
def test_launchers_of_something_else(tmp_path, command):
    assert hook.heavy([w.text for w in hook.parse(command)[0].words], scripts(tmp_path, build="next build")) is None


def test_a_command_with_a_time_limit_is_not_queued_by_the_project_file_either(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".loadcap.json").write_text('{"commands": {"make check": "heavy"}}')
    assert hook.listed(["make", "check"], str(tmp_path)) == ({}, "make")
    assert hook.listed(["timeout", "60", "make", "check"], str(tmp_path)) == ({}, None)


LISTED = {n: "heavy" for n in (
    "mix", "zig build", "task build", "mise run ci", "mise", "pre-commit", "lefthook run pre-commit", "cabal build", "stack", "rebar3 ct", "mypy",
    "just", "./bench.sh", "bin/console lint", "bundle exec rubocop", "nix build", "git gc", "jekyll build", "make test", "dbt")}
LISTED["just"] = {"slot": "device"}


@pytest.mark.parametrize("command, want", [line.rsplit(" -> ", 1) for line in """
mix credo -> mix
mix phx.server -> None
mix run --no-halt -> None
mix test.watch -> None
mix cmd rm -rf x -> None
zig build docs -> zig
zig build run -> None
zig build docs --webui -> None
task build -> task
task dev -> None
mise run ci -> mise
mise r ci -> mise
mise run dev -> None
mise install -> None
pre-commit run --all-files -> pre-commit
lefthook run pre-commit -> lefthook
cabal build -w ghc-9.12 all -> cabal
stack build -> stack
stack build --file-watch -> None
stack exec server -> None
rebar3 ct -> rebar3
uv run mypy src/server.py -> mypy
python -m mypy . -> mypy
just monitor -> just
just serve -> just
./bench.sh run -> bench.sh
php bin/console lint -> console
bundle exec rubocop -> rubocop
rubocop -A -> rubocop
jekyll build -w -> None
make test server -> None
dbt run --select orders -> dbt
uv run dbt build --threads 4 -> dbt
dbt build --target dev -> dbt
dbt docs serve -> None
nix build -> None
git gc -> None
""".strip().splitlines()])
def test_what_a_project_lists(tmp_path, command, want):
    """Also with a short entry no server is queued, and nothing that starts any program at all."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".loadcap.json").write_text(json.dumps({"commands": LISTED}))
    hit = hook.to_queue(command.split(), str(tmp_path), *hook.listed(command.split(), str(tmp_path)))
    assert (hit[0] if hit else None) == (None if want == "None" else want)
