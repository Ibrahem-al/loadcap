#!/bin/bash
# What stays in memory when Codex is closed: bash bench/codex_daemon.sh OUTPUT.txt
# As root, after `agent_memory.py --install codex`, on a computer that you throw away: it makes and deletes the user u-codexd. Needs no account.
o=$(realpath "${1:?file for the output}"); : > "$o"
u=u-codexd h=/home/u-codexd codex=/opt/agents/codex/node_modules/.bin/codex
as() { sudo -u $u -H env "PATH=/opt/agents/codex/bin:$PATH" "$@"; }
see() {
  echo "== $1" >> "$o"
  for p in $(pgrep -u $u); do
    line=$(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null | cut -c1-170)
    case "$line" in */bin/codex\ *) echo "$(awk '/^(Pss|SwapPss):/ {s += $2} END {printf "%.0f MB", s / 1024}' /proc/$p/smaps_rollup)  $line" >> "$o";; esac
  done
}
as true 2>/dev/null; echo "codex $(PATH=/opt/agents/codex/bin:$PATH $codex --version)" >> "$o"
for mode in as-it-comes daemon_auto_start=false; do
  pkill -KILL -u $u; sleep 1; userdel -rf $u 2>/dev/null; useradd -m -s /bin/bash $u
  mkdir -p $h/.codex $h/p
  { printf 'model = "m"\nmodel_provider = "s"\ncheck_for_update_on_startup = false\n'
    [ $mode = as-it-comes ] || printf '[features]\ndaemon_auto_start = false\n'
    printf '[model_providers.s]\nname = "s"\nbase_url = "http://127.0.0.1:9/v1"\nwire_api = "responses"\n[projects."%s"]\ntrust_level = "trusted"\n' $h/p; } > $h/.codex/config.toml
  chown -R $u: $h; as git -C $h/p init -q
  as tmux new-session -d -s a -x 120 -y 40 -c $h/p "exec $codex"
  sleep 25; see "$mode: open"
  as tmux send-keys -t a -l /quit; sleep 2; as tmux send-keys -t a Enter; sleep 60
  as tmux has-session -t a 2>/dev/null && echo "(still open)" >> "$o"
  see "$mode: a minute after /quit"
  [ $mode = as-it-comes ] && { as $codex app-server daemon stop >> "$o" 2>&1; sleep 5; see "$mode: after 'codex app-server daemon stop'"; }
done
pkill -KILL -u $u; sleep 1; userdel -rf $u 2>/dev/null
