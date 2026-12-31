#!/bin/bash
# "all predefined address pools have been fully subnetted": how many networks Docker has room for, and what frees one.
# For a throwaway Linux machine only, such as a GitHub runner: it removes networks and restarts Docker with another daemon.json.
#   I_MAY_BREAK_DOCKER_HERE=1 bash bench/messages/docker-networks.sh
[ "$I_MAY_BREAK_DOCKER_HERE" = 1 ] || { echo "It removes networks and restarts Docker. Read the first lines."; exit 2; }
work=$(mktemp -d); cd "$work" || exit 1
say() { printf '\n## %s\n' "$*"; }
count() { docker network ls --filter driver=bridge -q | wc -l; }
fill() { # creates networks until Docker refuses
  n=0; while out=$(docker network create "fill-$n" 2>&1); do n=$((n + 1)); [ $n -ge "${MOST:-3000}" ] && break; done; echo "created $n, then: $out"; }
unfill() { docker network ls --filter name=fill- -q | xargs -r docker network rm > /dev/null; }
project() { mkdir -p "$1"; cat > "$1/compose.yaml" <<Y
services:
  db:
    image: busybox:1.37
    command: ["sh", "-c", "echo $1 > /name; httpd -f -p 8000 -h /"]
    init: true
Y
}

say versions; docker version --format '{{.Server.Version}}'; docker compose version; cat /etc/docker/daemon.json 2>/dev/null; docker network ls; ip -4 route
docker pull -q busybox:1.37

say "networks until it fails"; fill
docker network ls --filter name=fill- -q | xargs docker network inspect --format '{{(index .IPAM.Config 0).Subnet}}' | sort -t. -k1,1n -k2,2n -k3,3n | tr '\n' ' '

unfill; sudo ip link add lan0 type dummy; sudo ip addr add 192.168.1.5/24 dev lan0; sudo ip addr add 172.20.3.4/16 dev lan0; sudo ip link set lan0 up
echo "with 192.168.1.0/24 and 172.20.0.0/16 in use by other network cards:"; fill; sudo ip link del lan0; unfill; fill
say "a compose project when nothing is free"
project full; (cd full && docker compose up -d; echo "exit $?")
say "network prune frees the empty ones"; docker network prune -f | tail -2; count
(cd full && docker compose up -d; echo "exit $?"; docker compose down)

say "what each way of ending a project leaves: container, network"
state() { echo "$1: containers $(docker ps -aq --filter label=com.docker.compose.project=$1 | wc -l), networks $(docker network ls -q --filter label=com.docker.compose.project=$1 | wc -l)"; }
for p in stopped killed downed gone; do project $p; (cd $p && docker compose up -d 2>&1 | tail -1); done
(cd stopped && docker compose stop -t 1) 2>/dev/null; state stopped
(cd killed && docker compose kill) 2>/dev/null; state killed
(cd downed && docker compose down -t 1) 2>/dev/null; state downed
rm -r "$work/gone"; state gone
say "network prune with stopped, killed and running projects there"; docker network prune -f; for p in stopped killed gone; do state $p; done
say "a stopped project whose network was pruned"
(cd stopped && docker compose start; echo "start: exit $?"; docker compose up -d; echo "up: exit $?"; docker compose up -d --force-recreate; echo "up --force-recreate: exit $?"; docker compose stop -t 1) 2>&1
(cd killed && docker compose down && docker compose up -d; echo "down, up: exit $?"; docker compose kill) 2>&1
say "container prune, then network prune"; docker container prune -f | tail -1; docker network prune -f; for p in stopped killed gone; do state $p; done
say "the list with folders"
project here; (cd here && docker compose up -d 2>/dev/null)
docker ps -a --format '{{.Label "com.docker.compose.project"}}	{{.State}}	{{.Label "com.docker.compose.project.working_dir"}}' | sort -u
docker network ls --filter label=com.docker.compose.project --format '{{.Label "com.docker.compose.project"}}	{{.Name}}'
project once; (cd once && docker compose run --rm -T db true) 2>/dev/null; echo "after compose run --rm:"; state once
say "networks without a container"
docker network ls -q --filter driver=bridge | xargs docker network inspect --format '{{len .Containers}} {{.Name}}' | sort
say "down by name, folder gone"; docker compose -p gone down -t 1; echo "exit $?"; state gone
docker compose ls -a

say "one shared network for two projects: whose db is it?"
docker network create shared > /dev/null
for p in one two; do project $p; printf '  web:\n    image: busybox:1.37\n    command: ["sleep", "100000"]\n    init: true\nnetworks:\n  default:\n    name: shared\n    external: true\n' >> $p/compose.yaml; (cd $p && docker compose up -d 2>/dev/null); done
docker network ls --filter label=com.docker.compose.project -q | wc -l
echo "which db answers the web service of project one, 40 times: $(for i in $(seq 40); do docker exec one-web-1 wget -qO- http://db:8000/name; done | sort | uniq -c | tr -s '\n ' ' ')"
docker inspect -f '{{.Name}} {{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' one-db-1 two-db-1
for p in one two; do docker compose -p $p down -t 1 2>/dev/null; done; docker network rm shared
echo "the same with a network of their own:"; for p in one two; do sed -i '/^networks:/,$d' $p/compose.yaml; (cd $p && docker compose up -d 2>/dev/null); done; sleep 1
echo "$(for i in $(seq 40); do docker exec one-web-1 wget -qO- http://db:8000/name; done | sort | uniq -c | tr -s '\n ' ' ')"
for p in one two; do docker compose -p $p down -t 1 2>/dev/null; done

say "network_mode: bridge, no network of its own"
project plain; sed -i 's/    init: true/    init: true\n    network_mode: bridge/' plain/compose.yaml; (cd plain && docker compose up -d); state plain; docker compose -p plain down -t 1 2>/dev/null

say "smaller networks: daemon.json with size 24"
docker network create before > /dev/null; docker network inspect before --format 'before: {{(index .IPAM.Config 0).Subnet}}'
running=$(docker ps -q | wc -l)
sudo cp /etc/docker/daemon.json old.json 2>/dev/null || echo '{}' > old.json
sudo python3 - <<'P'
import json
d = json.load(open("old.json")); d["default-address-pools"] = [{"base": "172.17.0.0/12", "size": 24}, {"base": "192.168.0.0/16", "size": 24}]
json.dump(d, open("/etc/docker/daemon.json", "w"), indent=2)
P
cat /etc/docker/daemon.json; sudo systemctl restart docker; echo "restart: exit $?; running before $running, after $(docker ps -q | wc -l)"
docker network inspect before bridge --format '{{.Name}}: {{(index .IPAM.Config 0).Subnet}}'
start=$SECONDS; fill; echo "$((SECONDS - start)) s"; unfill
