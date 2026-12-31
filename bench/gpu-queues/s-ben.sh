. ~/lib.sh; say "a second person on the same computer"
loadcap status 2>&1 | head; CORES=1 timeout 20 gpu $T ben1 2 2>&1 | head -12; loadcap slots 2>&1 | head; tsp; pueue status 2>&1 | head -3; systemctl --user is-active loadcap
