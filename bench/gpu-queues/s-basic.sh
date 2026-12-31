. ~/lib.sh
say "control: three trainings at once without a queue"; clean
for n in a b c; do CUDA_VISIBLE_DEVICES=0 $T $n 3 > /dev/null & done; wait; result
say "loadcap: start"; loadcap init 2>&1 | tail -15; loadcap slots set gpu --values 0,1; loadcap doctor --quick | head -20
say "the script before the cards have numbers"; clean; loadcap slots remove gpu; gpu $T z 1; echo "exit $?"; loadcap slots set gpu --values 0,1
say "loadcap --gpu, two GPU jobs allowed, nothing else said"; clean
curl -s -X PUT -H 'Content-Type: application/json' -d '{"mac_gpu_slots":2}' http://127.0.0.1:7777/settings | head -c 100; echo
for n in a b; do loadcap run --gpu --cpu 1 --ram 1 -- $T $n 4 & sleep 0.3; done; wait; result
curl -s -X PUT -H 'Content-Type: application/json' -d '{"mac_gpu_slots":1}' http://127.0.0.1:7777/settings | head -c 100; echo
say "loadcap --gpu, one"; clean
for n in a b; do loadcap run --gpu --vram 8 --cpu 1 --ram 1 -- $T $n 4 & sleep 0.3; done; sleep 2; loadcap status; wait; result
say "pueue, ts, sgs: start"
(pueued -d; sleep 1; pueue parallel 2; tsp -S 2; gts -S 2; gts --set_gpu_free_perc 80) 2>&1
: > ~/gpu.queue; (tail -f -n 0 ~/gpu.queue | simple_gpu_scheduler --gpus 0,1 > ~/sgs.txt 2>&1) & sleep 1
for q in loadcap tsp tsp2 pueue pueuecard gts sgs; do
  say "$q: six on two cards, the second exits 3"; clean
  sub $q r1 6; sub $q r2 5 3; for n in r3 r4 r5 r6; do sub $q $n 4; done; sleep 3
  case $q in loadcap) loadcap status; loadcap slots; loadcap limits | grep -i gpu; loadcap top --once | head -20;; tsp) tsp;; gts) gts; gts -g;; pueue*) pueue status;; esac
  idle 60 6; sleep 2; result
  case $q in loadcap) head -8 ~/out-r1.txt ~/out-r2.txt ~/out-r4.txt; loadcap history 2>/dev/null | head -10;; tsp) tsp; tsp -C;; gts) gts; gts -C;; pueue*) pueue status; pueue clean;; sgs) cat ~/sgs.txt;; esac
done
kill $(jobs -p) 2>/dev/null
say "both cards for one training, in between of two for one card"
for q in gts loadcap2 tspN; do clean
 case $q in
 gts) sub gts x 4; WANT=2 gts -G 2 $T both 4; sub gts y 4;;
 tspN) sub tsp x 4; WANT=2 tsp -N 2 $T both 4; sub tsp y 4;;
 loadcap2) loadcap run --slot gpu0 --cpu 1 --ram 1 -- sh -c "CUDA_VISIBLE_DEVICES=0 $T x 4" & sleep 0.4
   WANT=2 loadcap run --slot gpu0 --slot gpu1 --cpu 1 --ram 1 -- $T both 4 & sleep 0.4; loadcap run --slot gpu1 --cpu 1 --ram 1 -- sh -c "CUDA_VISIBLE_DEVICES=1 $T y 4" & ;;
 esac; idle 30 3; echo $q; result; cat /srv/t/events; done
say "an urgent one: five wait, the last is to go first"
for q in loadcap tsp gts pueuecard; do clean; sub $q h1 5; sub $q h2 5; for n in w1 w2 w3; do sub $q $n 1; done
 case $q in loadcap) nohup loadcap run --priority 1 --slot gpu --cpu 1 --ram 1 -- sh -c "CUDA_VISIBLE_DEVICES=\$LOADCAP_SLOT_GPU $T urgent 1" > /dev/null 2>&1 & ;;
  tsp) sub tsp urgent 1; tsp -u;; gts) sub gts urgent 1; gts -u;; pueuecard) pueue add -o 10 -- 'CUDA_VISIBLE_DEVICES=$PUEUE_WORKER_ID '"$T urgent 1";; esac
 idle 40 6; sleep 1; echo $q; result; done
say "another program has card 0 (nobody asked a queue)"
for q in gts loadcap; do clean; CUDA_VISIBLE_DEVICES=0 $T foreign 9 & sleep 1; sub $q k1 2; sub $q k2 2; idle 40 3; echo $q; result; cat /srv/t/events; wait %1 2>/dev/null; done
say "a project file for agents"
mkdir -p ~/proj; cd ~/proj; git init -q; cp ~/train.py .; echo '{"commands": {"python3 train.py": {"slot": "gpu", "cpu": 1, "ram": "1GB"}}}' > .loadcap.json
loadcap project -- python3 train.py a 3; loadcap run -- python3 -c 'import os; print({k:v for k,v in os.environ.items() if "SLOT" in k or "CUDA" in k})'
loadcap run -- python3 train.py a 1; echo '{"tool_name":"Bash","session_id":"x","cwd":"'$PWD'","hook_event_name":"PreToolUse","tool_input":{"command":"python3 train.py --lr 1"}}' | loadcap hook claude 2>&1 | head -5
say "what waiting costs"; cd; clean; sub loadcap h1 40; sub loadcap h2 40; for i in $(seq 20); do sub loadcap w$i 0; done; sleep 4
python3 ~/mem.py loadcap; for i in $(seq 20); do sub tsp t$i 30; done; for i in $(seq 20); do pueue add -- sleep 30 > /dev/null; done; sleep 1; python3 ~/mem.py tsp; python3 ~/mem.py pueued
tsp -K; pueue kill -a; pueue reset -f; loadcap status --line; idle 90 22; result
