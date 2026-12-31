#!/bin/bash
# Side effects of the limits and the lock on https://ibrahem-al.github.io/loadcap/shared-build-server-coding-agents/
# Run it after trial.sh, on the same throwaway machine: it needs the accounts, programs and the group that trial.sh made.
[ -e /etc/throwaway ] && id anna > /dev/null && [ -e /srv/build/heavy.lock ] || { echo "Run trial.sh first"; exit 1; }
as() { u=$1; shift; ssh -o StrictHostKeyChecking=accept-new -o LogLevel=ERROR "$u@127.0.0.1" "$@" 2>&1 | sed "s/^/$u| /"; }
title() { echo; echo "=== $*"; }
file=/etc/systemd/system/user-.slice.d/20-limits.conf
limit() { printf '[Slice]\nMemoryMax=40%%\nMemorySwapMax=0\nTasksMax=4000\n' | sudo tee $file > /dev/null; sudo systemctl daemon-reload; }
max() { cat /sys/fs/cgroup/user.slice/user-$(id -u "$1").slice/memory.max; }

title "The limit taken away, then set again while anna holds 2 GB (40% is 1.6 GB)"
sudo rm -f $file; sudo systemctl daemon-reload
as anna 'fill 2 15; echo "exit $?"' & sleep 6; echo "without the file: $(max anna)"; limit; echo "with it: $(max anna)"; wait
title "It counts for the administrator too, also with sudo"
echo "$(max "$USER")"; sudo fill 2 0; echo "sudo fill 2 0: exit $?"

title "CPU: three logins of anna, 4 processes each, against one of ben with 4"
for i in 1 2 3; do as anna spin 4 8 & done; as ben spin 4 8 & wait
title "MemoryPeak before and 15 s after the last logout"
as ben 'fill 0.5 0; systemctl show user-$(id -u).slice -p MemoryPeak'; sleep 15; as ben 'systemctl show user-$(id -u).slice -p MemoryPeak'

title "tmux: a program (as an agent) starts 11 workers of 0.25 GB. The kernel kills some. Does the program go on?"
tmux4() { for i in 1 2 3 4; do
  as anna 'tmux kill-server 2> /dev/null; rm -f agent.*'; sudo loginctl terminate-user anna; sleep 8; as anna true
  as anna 'cat > agent.sh; tmux new -d -s t; sleep 1; tmux send-keys -t t "exec python3 -c \"import subprocess,time; subprocess.run([\\\"bash\\\",\\\"agent.sh\\\"]); open(\\\"agent.log\\\",\\\"w\\\").write(\\\"goes on\\\"); time.sleep(300)\"" Enter' <<< 'for i in $(seq 11); do fill 0.25 14 & done; wait'
  sleep 28; as anna '[ -e agent.log ] && echo "the program goes on" || echo "the program is gone"'
done; as anna 'tmux kill-server 2> /dev/null'; }
sudo rm -f /etc/systemd/user.conf.d/oom.conf; tmux4
title "The same with DefaultOOMPolicy=continue"
sudo mkdir -p /etc/systemd/user.conf.d; printf '[Manager]\nDefaultOOMPolicy=continue\n' | sudo tee /etc/systemd/user.conf.d/oom.conf; tmux4

title "flock: anna's build leaves a daemon behind. Can ben have the lock within 5 s?"
for o in "" -o; do
  as anna "flock $o /srv/build/heavy.lock sh -c 'setsid sleep 60 > /dev/null 2>&1 & echo built'"
  as ben "timeout 5 flock $o /srv/build/heavy.lock true && echo 'flock $o: yes' || echo 'flock $o: no'"; sudo pkill -u anna -x sleep
done
title "flock: flock itself is ended, the build goes on. Can ben have the lock within 5 s?"
for o in "" -o; do
  as anna "flock $o /srv/build/heavy.lock sleep 60 > /dev/null 2>&1 < /dev/null & sleep 1; pkill -u anna -x flock; sleep 1; pgrep -u anna -x sleep > /dev/null && echo 'the build goes on'"
  as ben "timeout 5 flock $o /srv/build/heavy.lock true && echo 'flock $o: yes' || echo 'flock $o: no'"; sudo pkill -u anna -x sleep
done
