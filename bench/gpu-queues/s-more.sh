. ~/lib.sh
gts -S 2; gts --set_gpu_free_perc 80
for q in tsp2 gts; do say "$q: six on two cards, the second exits 3"; clean; sub $q r1 6; sub $q r2 5 3; for n in r3 r4 r5 r6; do sub $q $n 4; done; sleep 3; [ $q = gts ] && { gts; gts -g; }; idle 60 6; sleep 1; result; done
say "gts: both cards"; clean; sub gts x 4; WANT=2 gts -G 2 $T both 4; sub gts y 4; idle 30 3; result; cat /srv/t/events
say "gts: urgent"; clean; sub gts h1 5; sub gts h2 5; for n in w1 w2 w3; do sub gts $n 1; done; sub gts urgent 1; gts -u; idle 40 6; sleep 1; result
say "gts: another program has card 0"; clean; CUDA_VISIBLE_DEVICES=0 $T foreign 12 & sleep 1; sub gts k1 2; sub gts k2 2; idle 40 3; result; cat /srv/t/events
say "gts: training killed"; clean; sub gts v1 60; sub gts v2 60; sub gts next 2; sleep 3; kill -9 $(cat /srv/t/cards/0); sleep 5; cat /srv/t/events; kill $(cat /srv/t/cards/1); sleep 2
say "gts: server killed"; clean; for n in a b c; do sub gts $n 12; done; p=$(pgrep -u $USER -o -x gts-real); echo "pid $p"; ps -u $USER -o pid,ppid,args | grep gts-real | head; kill -9 $p; sleep 2; gts; idle 20 3; result
say "gts without -G"; clean; gts $T noG 1; sleep 2; cat /srv/t/events
