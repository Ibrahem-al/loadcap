# s-login1.sh <queue> <how>: four trainings, then the connection ends
. ~/lib.sh; clean
case $1 in
 loadcap) loadcap start 2>&1 | tail -1; loadcap slots set gpu --values 0;;
 tsp) tsp -S 1;; gts) gts -S 1;; pueue*) pueued -d; sleep 1; pueue parallel 1;; esac 2>&1
case $2 in
 plain) for n in a b c; do gpu $T $n 8 > ~/out-$n.txt 2>&1 & sleep 0.4; done;;
 tmux) for n in a b c; do tmux new-session -d -s $n "$HOME/bin/gpu $T $n 8 > $HOME/out-$n.txt 2>&1"; sleep 0.4; done;;
 *) for n in a b c; do sub $1 $n 8; done;; esac
sleep 1; systemctl --user is-active loadcap 2>&1; loginctl show-user $USER -p Linger; echo "logging out"
