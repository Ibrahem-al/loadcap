. ~/lib.sh
loadcap init 2>&1 | tail -3; systemctl --user is-active loadcap; loadcap slots set gpu --values 0,1; pueued -d; sleep 1; pueue parallel 2; tsp -S 2; gts -S 2
say "the running training is killed (kill -9), as by the kernel when memory runs out"
for q in loadcap tsp gts pueue; do [ $q = pueue ] && pueue parallel 1; [ $q = tsp ] && tsp -S 1; clean; sub $q v1 60; [ $q = loadcap -o $q = gts ] && sub $q v2 60; sub $q next 2; sleep 3
 kill -9 $(cat /srv/t/cards/0); sleep 6; echo $q; cat /srv/t/events; result; for c in 0 1; do [ -f /srv/t/cards/$c ] && kill $(cat /srv/t/cards/$c); done 2>/dev/null; sleep 3; done
say "loadcap: the coordinator is away for longer than a minute, two run, two wait"
for how in --slot --gpu; do clean; loadcap slots set gpu --values 0; sleep 1
 for n in a b c; do if [ $how = --gpu ]; then nohup loadcap run --gpu --cpu 1 --ram 1 -- $T $n 100 > ~/out-$n.txt 2>&1 & else sub loadcap $n 100; fi; sleep 0.4; done
 sleep 2; systemctl --user stop loadcap; echo "stop: $?"; loadcap shutdown 2>&1 | tail -2; sleep 80; echo "$how"; result; tail -n 6 ~/out-*.txt; loadcap start 2>&1 | tail -1; sleep 4; loadcap status; loadcap stop --help > /dev/null; sleep 45; result; done
say "the queue's own process is killed (kill -9) while one runs and two wait, then started again"
for q in loadcap tsp gts pueue; do clean; loadcap slots set gpu --values 0 > /dev/null; gts -S 1; for n in a b c; do sub $q $n 12; done; sleep 2
 case $q in loadcap) p=$(systemctl --user show -p MainPID --value loadcap);; tsp) p=$(pgrep -u $USER -x tsp | head -1);; gts) p=$(pgrep -u $USER -x gts | head -1);; pueue) p=$(pgrep -u $USER -x pueued | head -1);; esac
 echo "$q: kill -9 $p"; kill -9 $p; sleep 3
 case $q in loadcap) loadcap status;; tsp) tsp;; gts) gts;; pueue) pueue status; pueued -d; sleep 2; pueue status; pueue start; pueue status;; esac 2>&1
 idle 50 3; result; done
