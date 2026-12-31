#!/bin/bash
# The trials behind https://ibrahem-al.github.io/loadcap/shared-build-server-coding-agents/
# ONLY for a throwaway Ubuntu 24.04 machine with about 4 GB of memory, no swap and 2 cores: it makes the accounts anna, ben and ci, changes the
# limits of ALL accounts, installs packages and fills the memory again and again. Run it as a user who may use sudo: bash trial.sh
[ -e /etc/throwaway ] || { echo "It changes the whole machine. If that is fine: sudo touch /etc/throwaway"; exit 1; }
id anna > /dev/null 2>&1 && { echo "Delete the accounts anna, ben and ci of an earlier run first: a loadcap left in one of them takes the port"; exit 1; }
export DEBIAN_FRONTEND=noninteractive
sudo apt-get install -y -q curl tmux python3 openssh-server slurm-wlm earlyoom systemd-oomd > /dev/null 2>&1
sudo systemctl disable --now earlyoom systemd-oomd systemd-oomd.socket slurmctld slurmd > /dev/null 2>&1

# three accounts, reached by real SSH logins (sudo -u would stay in the limits of the account that calls it)
mkdir -p ~/.ssh; [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
for u in anna ben ci; do
  sudo useradd -m -s /bin/bash $u
  sudo install -d -m 700 -o $u -g $u /home/$u/.ssh
  sudo install -m 600 -o $u -g $u ~/.ssh/id_ed25519.pub /home/$u/.ssh/authorized_keys
done
as() { u=$1; shift; ssh -o StrictHostKeyChecking=accept-new -o LogLevel=ERROR "$u@127.0.0.1" "$@" 2>&1 | sed "s/^/$u| /"; }

sudo tee /usr/local/bin/fill > /dev/null <<'P'
#!/usr/bin/env python3
"""fill GB SECONDS: a "build" that fills GB of memory step by step and holds it"""
import os, sys, time
gb, seconds = float(sys.argv[1]), float(sys.argv[2])
a = []
for i in range(int(gb * 20)):
    a.append(os.urandom(1024) * 51200)
    time.sleep(0.02)
time.sleep(seconds)
print(gb, "GB held to the end")
P
sudo tee /usr/local/bin/spin > /dev/null <<'P'
#!/usr/bin/env python3
"""spin PROCESSES SECONDS: prints how many cores the processes got together"""
import multiprocessing, sys, time
def f(seconds):
    end = time.time() + seconds
    while time.time() < end:
        pass
    return time.process_time()
if __name__ == "__main__":
    n, s = int(sys.argv[1]), float(sys.argv[2])
    with multiprocessing.Pool(n) as p:
        print(f"{n} processes got {sum(p.map(f, [s] * n, 1)) / s:.2f} cores")
P
sudo chmod 755 /usr/local/bin/fill /usr/local/bin/spin
many='for i in $(seq 11); do fill 0.25 14 & done; wait'
slice=/sys/fs/cgroup/user.slice
title() { echo; echo "=== $*"; }

title "The machine"
lsb_release -ds; systemctl --version | head -1; nproc; free -m | sed -n 2,3p

title "CPU without any setting: 8 processes against 1, then 8 with nice against 8"
as anna spin 8 8 & as ben spin 1 8 & wait
as anna nice -n 19 spin 8 8 & as ben spin 8 8 & wait
title "CPUWeight=20 for anna"
as anna sleep 12 & sleep 1; sudo systemctl set-property --runtime user-$(id -u anna).slice CPUWeight=20
as anna spin 8 8 & as ben spin 8 8 & wait
sudo rm -rf "/run/systemd/system.control/user-$(id -u anna).slice.d"; sudo systemctl daemon-reload

title "Memory without limits: 11 workers of anna (0.25 GB each), then one process of ben (1.5 GB); three times"
for i in 1 2 3; do as anna "$many" | uniq -c & sleep 6; as ben 'fill 1.5 3; echo "exit $?"' & wait; done
sudo journalctl -k --since -70s --no-pager | grep -o "Killed process.*UID:[0-9]*" | sed 's/total-vm.*UID/UID/'

title "Who takes what"
as anna fill 1 9 & sleep 5
systemd-cgtop -m -b -n 1 --depth=2 | grep user- | sed 's/ *$//'
systemctl show -p Id,MemoryCurrent,MemoryPeak,CPUUsageNSec 'user-*.slice'; wait

title "earlyoom instead of limits; twice"
sudo systemctl start earlyoom
for i in 1 2; do as anna "$many" | uniq -c & sleep 6; as ben 'fill 1.5 3; echo "exit $?"' & wait; done
sudo journalctl -u earlyoom --since -50s --no-pager | grep -o "sending.*"; sudo systemctl stop earlyoom

title "A limit for each account"
as anna sleep 4 & sleep 1
sudo mkdir -p /etc/systemd/system/user-.slice.d
sudo tee /etc/systemd/system/user-.slice.d/20-limits.conf <<'X'
[Slice]
MemoryMax=40%
MemorySwapMax=0
TasksMax=4000
X
sudo systemctl daemon-reload
echo "of a session that was already open: $(cat $slice/user-$(id -u anna).slice/memory.max)"; wait
for i in 1 2 3; do as anna "$many" | uniq -c & sleep 6; as ben 'fill 1.4 3; echo "exit $?"' & wait; done
title "More for ci"
d=/etc/systemd/system/user-$(id -u ci).slice.d; sudo mkdir -p $d
printf '[Slice]\nMemoryMax=60%%\n' | sudo tee $d/30-more.conf; sudo systemctl daemon-reload
for u in anna ci; do as $u 'cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/memory.max'; done
title "Two accounts, each below its own limit: ci 2.2 GB, ben 1.4 GB, together more than there is"
as ci 'fill 2.2 6; echo "exit $?"' & as ben 'fill 1.4 6; echo "exit $?"' & wait

title "MemoryHigh=30%, 1.4 GB wanted, given up after 40 s"
printf '[Slice]\nMemoryHigh=30%%\n' | sudo tee /etc/systemd/system/user-.slice.d/25-high.conf; sudo systemctl daemon-reload
as anna 'time timeout 40 fill 1.4 1; echo "exit $?"'
title "The same with systemd-oomd"
printf '[Slice]\nMemoryHigh=30%%\nManagedOOMMemoryPressure=kill\nManagedOOMMemoryPressureLimit=50%%\n' | sudo tee /etc/systemd/system/user-.slice.d/25-high.conf
sudo systemctl daemon-reload; sudo systemctl start systemd-oomd; t=$SECONDS
as anna 'timeout 90 fill 1.4 1; echo "exit $?"'; echo "after $((SECONDS - t)) s"
sudo journalctl -u systemd-oomd --since -90s --no-pager | grep -o "Killed /user.*"
sudo systemctl stop systemd-oomd systemd-oomd.socket 2> /dev/null; sudo rm /etc/systemd/system/user-.slice.d/25-high.conf; sudo systemctl daemon-reload

title "One lock for all accounts"
as anna 'flock /tmp/heavy.lock true; echo "exit $?"'; as ben 'flock /tmp/heavy.lock true; echo "exit $?"'
sudo groupadd -f builders; for u in anna ben ci; do sudo usermod -aG builders $u; done
sudo install -d -m 2775 -g builders /srv/build
sudo install -m 664 -g builders /dev/null /srv/build/heavy.lock
as anna 'flock /srv/build/heavy.lock fill 1.4 6; date +"ended %T"' & sleep 1
as ben 'date +"asked %T"; flock /srv/build/heavy.lock bash -c "date +\"began %T\"; fill 1.4 1"' & wait

title "After the logout"
as ben 'mkdir -p ~/.config/systemd/user; printf "[Service]\nExecStart=sleep 1000\n" > ~/.config/systemd/user/s.service; systemctl --user daemon-reload; systemctl --user start s; systemctl --user is-active s'
sleep 15; echo "a user service, 15 s after the logout: $(pgrep -u ben -x sleep -c) left"
as ben 'loginctl enable-linger; systemctl --user start s'; sleep 15; echo "the same with linger: $(pgrep -u ben -x sleep -c) left"
as ben 'loginctl disable-linger; systemctl --user stop s'; as anna 'tmux new -d "sleep 1001"'; sleep 15
echo "tmux without linger: $(pgrep -u anna -x sleep -c) left"; as anna tmux kill-server

title "/tmp and ports"
as anna 'echo anna > /tmp/build.log'; as ben 'echo ben > /tmp/build.log; rm -f /tmp/build.log; cat /tmp/build.log'
as ben 'mkdir -p ~/tmp; export TMPDIR=~/tmp; mktemp'
as anna 'mkdir -p web; cd web; echo "a page of anna" > index.html; timeout 6 python3 -m http.server 3000 --bind 127.0.0.1 > /dev/null 2>&1' & sleep 2
as ben 'curl -s http://127.0.0.1:3000/; python3 -m http.server 3000 --bind 127.0.0.1 2>&1 | tail -1; echo $((20000 + $(id -u) % 1000 * 10))'; wait
sudo du -xsh /home/* | sed "s/$USER/admin/"

title "Slurm on this one machine"
h=$(hostname -s); sudo mkdir -p /var/lib/slurm/slurmctld /var/lib/slurm/slurmd; sudo chown -R slurm /var/lib/slurm
sudo tee /etc/slurm/slurm.conf <<X
ClusterName=one
SlurmctldHost=$h
SlurmUser=slurm
StateSaveLocation=/var/lib/slurm/slurmctld
SlurmdSpoolDir=/var/lib/slurm/slurmd
ReturnToService=1
SelectType=select/cons_tres
SelectTypeParameters=CR_Core_Memory
ProctrackType=proctrack/cgroup
TaskPlugin=task/cgroup
DefMemPerCPU=500
NodeName=$h CPUs=2 RealMemory=3000
PartitionName=build Nodes=$h Default=YES MaxTime=2:00:00
X
echo 'ConstrainRAMSpace=yes' | sudo tee /etc/slurm/cgroup.conf
sudo systemctl restart munge slurmctld slurmd; sleep 5
as anna 'srun -c 1 --mem=1800 -J anna fill 1.5 8; date +"exit $?, ended %T"' & sleep 2
as ben 'date +"asked %T"; srun -c 1 --mem=1800 -J ben bash -c "date +\"began %T\"; fill 1.5 1"' & sleep 2
as ben 'squeue; scancel $(squeue -h -n anna -o %i)'; wait
as anna 'srun --mem=500 fill 1.2 1; echo "exit $?"'
as anna 'srun --mem=2500 cat /proc/self/cgroup'
sudo systemctl stop slurmctld slurmd

title "loadcap 0.7.1, one account that runs the builds"
as ci 'curl -LsSf https://astral.sh/uv/install.sh | sh > /dev/null 2>&1; ~/.local/bin/uv tool install -q https://github.com/Ibrahem-al/loadcap/archive/refs/tags/v0.7.1.tar.gz; loginctl enable-linger; bash -lc "loadcap init > /dev/null 2>&1; loadcap --version; loadcap limits | grep -i memory; loadcap limits --ram 2; loadcap limits | grep Memory"'
run() { as ci "bash -lc 'mkdir -p $1; cd $1; loadcap run --cpu 1 --ram 1.4 --label $1 -- fill 1.3 $2; date +\"$1: exit \$?, %T\"'"; }
run anna 8 & sleep 2; run ben 1 & sleep 2; as ci "bash -lc 'loadcap status'"; wait
title "loadcap run in other accounts, while that of ci is running"
for u in anna ben; do as $u 'curl -LsSf https://astral.sh/uv/install.sh | sh > /dev/null 2>&1; ~/.local/bin/uv tool install -q https://github.com/Ibrahem-al/loadcap/archive/refs/tags/v0.7.1.tar.gz'; done
as anna 'bash -lc "loadcap run --cpu 1 --ram 1.4 --label of-anna -- fill 1.3 8; echo exit \$?"' & sleep 3
as ben 'bash -lc "loadcap status | grep of-anna; loadcap cancel \$(loadcap status --json | python3 -c \"import json,sys; print(json.load(sys.stdin)[\\\"jobs\\\"][0][\\\"id\\\"])\"); sleep 1; loadcap status | grep of-anna"'; wait
title "loadcap and a limit that systemd sets for its account"
sudo rm $d/30-more.conf; sudo systemctl daemon-reload; as ci 'cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/memory.max; bash -lc "loadcap limits --ram off > /dev/null; loadcap limits | grep Memory; loadcap run --cpu 1 --ram 1.8 -- fill 1.7 1; echo exit \$?"'
