#!/bin/bash
# Runs commands as five of the six pages show them, taken from the pages themselves (the browser page needs an open session). For a throwaway GitHub runner only.
#   I_MAY_BREAK_THIS_COMPUTER=1 bash bench/messages/page-commands.sh docker|postgres|busy|ports-linux|ports-mac|vitest
[ "$I_MAY_BREAK_THIS_COMPUTER" = 1 ] || { echo "It restarts Docker and uses up ports. Read the first lines."; exit 2; }
repo=$(cd "$(dirname "$0")/../.." && pwd); work=$(mktemp -d); cd "$work" || exit 1
say() { printf '\n## %s\n' "$*"; }
code() { # the code block of a page that contains a text
  python3 - "$repo/site/$1/index.html" "$2" <<'P'
import html, re, sys
found = [html.unescape(re.sub("<[^>]+>", "", b)) for b in re.findall(r"<pre[^>]*>(.*?)</pre>", open(sys.argv[1], encoding="utf-8").read(), re.S)]
print([b for b in found if sys.argv[2] in b][0])
P
}
page() { code "$1" "$2" | sed "${3:-}" > cmd.sh; echo "--- $(cat cmd.sh)"; bash cmd.sh; echo "exit $?"; }

case $1 in
docker)
  p=docker-address-pools-fully-subnetted
  mkdir shop-login shop-api; printf 'services:\n  db:\n    image: busybox:1.37\n    command: sleep 100000\n    init: true\n    volumes: ["data:/data"]\nvolumes:\n  data:\n' | tee shop-login/compose.yaml > shop-api/compose.yaml
  for d in shop-login shop-api; do (cd $d && docker compose up -d 2>&1 | tail -1); done; (cd shop-api && docker compose stop -t 1 2>&1 | tail -1)
  say "the list of networks"; page $p 'docker network inspect'
  say "the list of projects"; page $p working_dir
  say "down by name, folder gone"; rm -r "$work/shop-login"; page $p 'compose -p'; docker volume ls; docker network ls --filter driver=bridge
  say "a single service on the built-in network"; mkdir one; code $p network_mode | sed 's/^    network_mode/    environment: {POSTGRES_PASSWORD: x}\n    ports: ["127.0.0.1:55432:5432"]\n&/' > one/compose.yaml; cat one/compose.yaml
  (cd one && docker compose up -d --quiet-pull 2>&1 | tail -1; sleep 8; docker network ls --filter driver=bridge; PGPASSWORD=x psql -h 127.0.0.1 -p 55432 -U postgres -Atc 'select 1'; docker compose down 2>&1 | tail -1)
  say "daemon.json as on the page"; code $p default-address-pools | sudo tee /etc/docker/daemon.json; sudo systemctl restart docker; echo "restart: exit $?"
  n=0; while [ $n -lt 60 ] && docker network create "fill-$n" > /dev/null; do n=$((n + 1)); done; echo "created $n"; docker network inspect fill-0 fill-59 --format '{{(index .IPAM.Config 0).Subnet}}' ;;
postgres)
  p=too-many-clients-already-parallel-tests
  docker rm -f db > /dev/null 2>&1; page $p 'docker run -d' 's/docker run -d/docker run -d --name db/'; sleep 10
  docker exec db psql -U postgres -Atc 'show max_connections' -c 'show client_connection_check_interval'
  npm install --silent pg; mkdir shop-login; cd shop-login || exit 1; code $p PGAPPNAME= > name.sh; . ./name.sh
  NODE_PATH=../node_modules node -e 'const { Pool } = require("pg"); const p = new Pool({ host: "127.0.0.1", user: "postgres", password: "x", max: 2 }); p.query("select pg_sleep(15)"); p.query("select pg_sleep(15)").then(() => {}, e => console.log("client:", e.message)); p.on("error", () => {}); process.on("unhandledRejection", () => {})' &
  sleep 2; cd ..
  say "who holds them"; page $p pg_stat_activity 's/^psql /docker exec db psql /'
  say "drop them by name"; page $p pg_terminate_backend 's/^psql /docker exec db psql /'; page $p pg_stat_activity 's/^psql /docker exec db psql /'
  say "role with a limit"; code $p 'create role' > role.sql; cat role.sql; docker exec -i db psql -U postgres < role.sql
  docker rm -f db > /dev/null
  say "Compose: the command line of the page"; line=$(grep -o 'command: postgres -c max_connections=[0-9]*' "$repo/site/$p/index.html" | head -1); echo "$line"
  mkdir c; printf 'services:\n  db:\n    image: postgres:18\n    environment: {POSTGRES_PASSWORD: x}\n    %s\n' "$line" > c/compose.yaml
  cd c && docker compose up -d 2>&1 | tail -1; sleep 8; docker compose exec -T db psql -U postgres -Atc 'show max_connections'; docker compose down 2>&1 | tail -1 ;;
busy)
  p=text-file-busy-tests
  { echo 'use std::{process::{Child, Command}, thread::sleep, time::Duration};'; code $p 'fn start'; echo 'fn main() { println!("{:?}", start(Command::new("/bin/true").arg("x")).unwrap().wait()); println!("{:?}", start(&mut Command::new("/none")).map(|_| ())); }'; } > a.rs
  rustc -o a a.rs && ./a
  { printf 'package main\nimport ("fmt"; "os"; "os/exec"; "syscall")\nfunc main() {\npath, script := "./fake-git", []byte("#!/bin/sh\\necho hello\\n")\n'; code $p ForkLock; printf 'fmt.Println(err)\nout, err := exec.Command(path).Output()\nfmt.Println(string(out), err)\n}\n'; } > main.go
  cat main.go; go run main.go
  mkdir -p ~/.local/bin; cp /bin/sleep ~/.local/bin/tool; ~/.local/bin/tool 20 & sleep 1; page $p 'fuser -v'
  say "load to another name, then mv"; cp /bin/sleep ~/.local/bin/tool.new && mv ~/.local/bin/tool.new ~/.local/bin/tool; echo "exit $?"; kill %1 ;;
ports-linux) # does connect say EADDRNOTAVAIL here, too? A small range of ports, so that it goes fast
  node -v; sudo sysctl -w net.ipv4.ip_local_port_range='40000 40999'; ip -4 addr show docker0 | grep inet
  cat > t.mjs <<'J'
import http from 'node:http'
const server = http.createServer((q, r) => r.end('ok')); await new Promise(r => server.listen(3999, '0.0.0.0', r))
for (const host of ['127.0.0.1', process.argv[2]]) {
  let ok = 0, first; const errors = {}
  for (let i = 0; i < 3000; i++) await new Promise(r => http.get({ host, port: 3999, agent: new http.Agent({ keepAlive: false }) }, m => { m.resume(); m.on('end', () => { ok++; r() }) }).on('error', e => { first ??= i; const t = e.message.replace(/:4\d{4}/, ':PORT'); errors[t] = (errors[t] || 0) + 1; r() }))
  console.log('one server, a new connection each time, to', host, JSON.stringify({ ok, first_failure_after: first, errors }))
}
const net = await import('node:net'), open = []; let e
while (!e && open.length < 2000) await new Promise(r => { const s = net.connect(3999, '127.0.0.1', () => { open.push(s); r() }).on('error', x => { e = x; r() }) })
console.log('connections kept open at once to 127.0.0.1:', open.length, 'then', e?.message); process.exit(0)
J
  node t.mjs "$(ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1)" ;;
ports-mac)
  p=eaddrnotavail-tests-mac
  echo '{"private":true,"type":"module"}' > package.json; npm install --silent express supertest jest@latest
  { echo "import express from 'express'; import { beforeAll, afterAll, test } from '@jest/globals'; const app = express(); app.get('/', (q, r) => r.send('ok'))"; code $p "import request" | sed "s/^test('home', \(.*\))\$/for (let i = 0; i < 500; i++) test('home ' + i, \1)/"; } > a.test.js
  cat a.test.js; page $p 'grep -c TIME_WAIT'; NODE_OPTIONS=--experimental-vm-modules npx jest 2>&1 | tail -6; page $p 'grep -c TIME_WAIT'
  page $p net.inet.tcp.msl; say "wait"; page $p 'do sleep 2' ;;
vitest)
  p=vitest-failed-to-start-forks-worker
  echo '{"private":true,"type":"module"}' > package.json; npm install --silent vitest jsdom; mkdir src
  echo "import { expect, test } from 'vitest'; test('a', () => expect(typeof document).toBe('undefined'))" > src/cart.test.ts
  { code $p '@vitest-environment'; echo "import { expect, test } from 'vitest'; test('b', () => expect(typeof document).toBe('undefined'))"; } > src/b.test.ts; cat src/b.test.ts
  page $p 'src/cart'; page $p filesOnly; page $p VITEST_MAX_WORKERS
  echo "export default { test: { environment: 'jsdom' } }" > vitest.config.js; say "jsdom is the default, b.test.ts names node: one passes, one fails"; npx vitest run 2>&1 | grep -E '✓|FAIL|Tests' ;;
esac
