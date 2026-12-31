# Slurm on one computer with two stand-in cards, with the packages of Ubuntu
sudo apt-get install -yqq slurm-wlm > /dev/null 2>&1; slurmd -V; H=$(hostname -s)
for i in 0 1; do sudo mknod /dev/nvidia$i c 195 $i; done
sudo mkdir -p /etc/slurm /var/spool/slurmctld /var/spool/slurmd; sudo chown slurm /var/spool/slurmctld
sudo tee /etc/slurm/slurm.conf > /dev/null <<C
ClusterName=one
SlurmctldHost=$H
SlurmUser=slurm
StateSaveLocation=/var/spool/slurmctld
SlurmdSpoolDir=/var/spool/slurmd
ProctrackType=proctrack/linuxproc
TaskPlugin=task/none
ReturnToService=2
SelectType=select/cons_tres
SelectTypeParameters=CR_Core_Memory
GresTypes=gpu
NodeName=$H CPUs=$(nproc) $(slurmd -C | grep -o 'Boards=.*ThreadsPerCore=[0-9]*') RealMemory=12000 Gres=gpu:2 State=UNKNOWN
PartitionName=main Nodes=$H Default=YES MaxTime=INFINITE State=UP
C
echo 'Name=gpu File=/dev/nvidia[0-1]' | sudo tee /etc/slurm/gres.conf > /dev/null
cat /etc/slurm/slurm.conf | wc -l
sudo systemctl restart munge slurmctld slurmd; sleep 4; sudo systemctl is-active munge slurmctld slurmd; sinfo; sudo tail -5 /var/log/slurm/slurmctld.log /var/log/slurm/slurmd.log
sudo tee /tmp/s.sh > /dev/null <<'C'
. ~/lib.sh; clean; b() { n=$1; shift; sbatch -J $n --gres=gpu:$1 --mem=1G -c 1 -o $HOME/out-$n.txt --wrap "$T $n $2 ${3:-0}"; }
b r1 1 6; b r2 1 5 3; for n in r3 r4 r5 r6; do b $n 1 4; done; sleep 2; squeue; idle 60 6; sleep 2; result
clean; b x 1 5; WANT=2 sbatch -J both --gres=gpu:2 --mem=1G -c 1 --wrap "WANT=2 $T both 4"; b y 1 4; idle 60 3; result; cat /srv/t/events
C
timeout 200 ssh ana@localhost bash /tmp/s.sh < /dev/null 2>&1
echo "ana starts one, ben waits for the card"; ssh ana@localhost '. ./lib.sh; clean; for n in a1 a2; do sbatch --gres=gpu:1 --mem=1G -c 1 --wrap "$T $n 12"; done' < /dev/null; ssh ben@localhost '. ./lib.sh; sbatch --gres=gpu:1 --mem=1G -c 1 --wrap "$T b1 2"; sleep 1; squeue; scancel -u ana; sleep 14; result' < /dev/null
