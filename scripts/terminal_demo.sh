#!/bin/bash
# The terminal demo in docs/assets/demo.svg: real commands, run against a throwaway coordinator on a spare
# port with a temp home. Record with:  asciinema rec -c scripts/terminal_demo.sh docs/assets/demo.cast
set -e
cd "$(dirname "$0")/.."
export LOADCAP_HOME="$(mktemp -d)" LOADCAP_PORT="${DEMO_PORT:-7873}"
unset LOADCAP_URL LOADCAP_JOB_ID LOADCAP_SESSION_ID MLP_URL MLP_JOB_ID MLP_SESSION_ID
PY="${PYTHON:-.venv/bin/python}"
loadcap() { "$PY" -m loadcap "$@"; }
say() { printf '\n\033[1;32m$\033[0m %s\n' "$*"; sleep 0.8; }

say "loadcap start"
loadcap start
say "loadcap run -- python3 -c \"print('exit code is passed through')\"; echo \$?"
loadcap run -- python3 -c "print('exit code is passed through')"; echo $?
say "curl -s -X PUT localhost:$LOADCAP_PORT/settings -d '{\"max_cpu_cores\": 4}'   # cap loadcap jobs at 4 cores"
curl -s -X PUT -H 'Content-Type: application/json' "localhost:$LOADCAP_PORT/settings" -d '{"max_cpu_cores": 4}' >/dev/null && echo "ok"
say "loadcap run --cpu 4 --ram 2 --label 'build A' -- sleep 6 &"
loadcap run --cpu 4 --ram 2 --label 'build A' -- sleep 6 &
sleep 1.5
say "loadcap run --cpu 2 --ram 1 --label 'tests B' -- echo 'tests B ran after build A'"
loadcap run --cpu 2 --ram 1 --label 'tests B' -- echo 'tests B ran after build A' &
sleep 1.5
say "loadcap status"
loadcap status
wait
say "loadcap shutdown"
loadcap shutdown
rm -rf "$LOADCAP_HOME"
