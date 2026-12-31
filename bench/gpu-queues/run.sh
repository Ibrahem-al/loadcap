# run.sh basic|crash|login|two|more|slurm: on a throwaway Ubuntu 24.04 computer only. It adds the users ana and ben, installs and kills things
D=$PWD/bench/gpu-queues; as() { u=$1; shift; timeout ${LIM:-600} ssh $u@localhost "$@" < /dev/null 2>&1; }
bash $D/setup.sh; sudo install -o ana -m 644 $D/mem.py /home/ana/mem.py
case $1 in
 basic) as ana bash s-basic.sh;;
 crash) as ana bash s-crash.sh;;
 login) for w in "loadcap plain" "loadcap nohup" "loadcap tmux" "loadcap-nosvc nohup" "tsp x" "gts x" "pueue x"; do
   echo; echo "######## logout: $w"; set -- $w
   if [ $1 = loadcap-nosvc ]; then as ana 'loadcap uninstall 2>&1 | tail -3'; set -- loadcap nohup
   elif [ $1 = loadcap ]; then as ana 'loadcap init 2>&1 | tail -3'; fi
   LIM=60 as ana -T bash s-login1.sh $1 $2; sleep 32; loginctl list-sessions --no-legend; ps -u ana -o pid,args | head -20; as ana bash s-login2.sh; as ana 'rm -f out-*.txt'; sleep 12; done;;
 more) as ana bash s-more.sh;;
 slurm) bash $D/slurm.sh;;
 two) as ana 'loadcap init 2>&1 | tail -3; loadcap slots set gpu --values 0,1; . ./lib.sh; clean; sub loadcap ana1 25; sub loadcap ana2 25; sleep 1; loadcap status' ; as ben bash s-ben.sh; as ana 'loadcap status; . ./lib.sh; result';;
esac; true
