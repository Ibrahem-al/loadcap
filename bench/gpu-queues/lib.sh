# the same few words for each queue. Runs as the user ana, in a login over SSH
export PATH=$HOME/bin:$HOME/.local/bin:$PATH; T="python3 $HOME/train.py"
clean() { rm -f /srv/t/cards/0 /srv/t/cards/1 /srv/t/events; : > /srv/t/events; chmod 666 /srv/t/events; }
say() { printf '\n######## %s\n' "$*"; }
result() { python3 ~/result.py; }
idle() { for i in $(seq ${1:-60}); do n=$(grep -c ' start ' /srv/t/events); e=$(grep -c ' end ' /srv/t/events); o=$(grep -c OOM /srv/t/events); [ $((e+o)) -ge $2 ] && return; sleep 1; done; echo "(not all done after ${1:-60} s)"; }
sub() { q=$1; shift      # sub <queue> name secs [rc]: put a training in the queue and come back at once
  case $q in
    loadcap) nohup gpu $T "$@" > ~/out-$1.txt 2>&1 & sleep 0.4;;
    tsp) tsp -L $1 $T "$@" > /dev/null;;
    tsp2) card=$((1-${card:-1})); CUDA_VISIBLE_DEVICES=$card TS_SOCKET=/tmp/card$card-$USER tsp -L $1 $T "$@" > /dev/null;;
    gts) gts -G 1 -L $1 $T "$@" > /dev/null;;
    pueue) pueue add -l $1 -- "$T $*" > /dev/null;;
    pueuecard) pueue add -l $1 -- 'CUDA_VISIBLE_DEVICES=$PUEUE_WORKER_ID '"$T $*" > /dev/null;;
    sgs) echo "$T $*" >> ~/gpu.queue;;
  esac; }
