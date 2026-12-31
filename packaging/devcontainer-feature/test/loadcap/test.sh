#!/bin/bash
# Runs in the container, as its user: `devcontainer features test` starts it (see ../../README.md).
set -e
source dev-container-features-test-lib

check "the command is there" loadcap --version
check "the data folder is ours" test -O "$HOME/.loadcap"
check "a command runs, and keeps its exit code" bash -c 'loadcap run --cpu 1 --ram 0.2 -- sh -c "exit 7"; [ $? = 7 ]'
check "the queue has started" loadcap status

# Two that each want the whole container run one after the other
loadcap run --cpu "$(nproc)" --ram 0.2 -- sh -c 'sleep 3; date +%s%N' > /tmp/first 2>/dev/null &
sleep 1.5
loadcap run --cpu "$(nproc)" --ram 0.2 -- date +%s%N > /tmp/second 2>/dev/null
wait
check "the second one waits for the first" test "$(cat /tmp/second)" -ge "$(cat /tmp/first)"

reportResults
