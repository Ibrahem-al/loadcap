# Agents in containers

Each agent in a container of its own, and all of them build at once on one computer. Can they share a queue?

| Where the containers run | One queue for | How |
|---|---|---|
| Linux, Docker Engine or Podman | the containers and your terminals | [show them one folder](#on-linux-share-the-queue-of-the-computer), read-only |
| A Mac or Windows with Docker Desktop, or any system | the containers among themselves, not with your terminals | [one container holds the queue](#one-container-holds-the-queue-also-on-a-mac) |
| Several agents in *one* container | these agents | nothing to set up: install loadcap in it |
| Sandboxes that are virtual machines, such as [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/) | each has its own | limit the CPU and memory of each instead |

No port is opened in any of these ways. Tried in December 2026 on Ubuntu 24.04 with Docker Engine and rootless Podman 4.9, and in January 2027 on Windows 11 with Docker Desktop 4.103.0 (one container holds the queue).
**Not tried: Docker Desktop on a Mac, Fedora with SELinux.** [Tell us](https://github.com/Ibrahem-al/loadcap/issues) how it goes.

**It needs loadcap 0.8.0 or newer, on the computer and in the image.** After an upgrade, restart loadcap on the computer: `loadcap shutdown`, `loadcap start`.

A queue doesn't limit anything. A container that must never take the whole computer needs `docker run --cpus 4 --memory 8g` as well.

## On Linux: share the queue of the computer

loadcap runs on the computer as usual (`loadcap init`), and is installed in the image too: `pip install https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz`.
Then three options for `docker run`:

```bash
docker run --user "$(id -u):$(id -g)" \
  -e LOADCAP_HOME=/loadcap -v ~/.loadcap/run:/loadcap/run:ro \
  my-image loadcap run -- npm run build
```

- **The user has to be yours.** loadcap can't see or stop the processes of another one, root included. Then the command runs without the queue, and says so.
  In rootless Podman it is the other way round: root in the container is you, so leave `--user` out.
- **The group too:** an image's own user can have your number and another group. And after `newgrp docker`, `id -g` says Docker's group in that terminal: open a new one,
  or log in again.
- **`~/.loadcap/run`, not `~/.loadcap`:** the folder above has the history of all your jobs.
- **Start loadcap once before the first container,** so that the folder is there. After that either may be restarted.

Pause, Stop, `--max-cpu`, `--max-ram` and `loadcap cancel` work from outside, and `loadcap status` and `loadcap limits` inside show a
[short view](agent-integration.md#codex-and-its-sandbox). When a container is killed, its place is free within seconds. An agent's hook in the container
queues as well (tried with the hook itself, not with a whole agent). It needs `loadcap agents install --codex --claude --hooks` in there.

If loadcap isn't running outside, commands start at once, without the queue. With [`--strict`](run.md#never-without-the-queue---strict) they don't start.

### In a dev container

The same in `devcontainer.json`, for a Linux computer. VS Code and the `devcontainer` command give the container's user your number by themselves.
Not if that user is root: then set `remoteUser` to another one of the image.

```json
{
  "image": "mcr.microsoft.com/devcontainers/python:3",
  "initializeCommand": "mkdir -p ~/.loadcap/run",
  "mounts": ["type=bind,source=${localEnv:HOME}/.loadcap/run,target=/loadcap/run,readonly"],
  "containerEnv": {"LOADCAP_HOME": "/loadcap"},
  "postCreateCommand": "pip install --user https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz"
}
```

Instead of the last line, the [loadcap feature](https://github.com/Ibrahem-al/devcontainer-features) can install it, also in images without Python:
`"features": {"ghcr.io/ibrahem-al/devcontainer-features/loadcap:1": {}}`.

If others on Macs open the same project, leave out `initializeCommand`, `mounts` and `containerEnv`: with them, a container on a Mac has no queue at all. Without them,
each dev container has one of its own.

## One container holds the queue, also on a Mac

Docker Desktop runs all containers in one virtual machine. They can't reach the loadcap of the Mac, but they can share one that runs in a
container. In the image, for a user with the number 1000:

```dockerfile
RUN pip install https://github.com/Ibrahem-al/loadcap/archive/HEAD.tar.gz && install -d -m 700 -o 1000 -g 1000 /loadcap
ENV LOADCAP_HOME=/loadcap
USER 1000:1000
```

```yaml
services:
  queue:
    image: my-agents
    command: loadcap serve
    user: "1000:1000"
    init: true              # with Podman leave this line out: it refuses it together with the next one
    pid: host               # it has to see the commands of the other containers
    network_mode: none      # nobody else can reach it
    volumes: ["loadcap:/loadcap"]
  agent-1:
    image: my-agents
    command: sleep infinity
    user: "1000:1000"
    init: true
    volumes: ["loadcap:/loadcap:ro"]
    depends_on: [queue]
  agent-2:
    image: my-agents
    command: sleep infinity
    user: "1000:1000"
    init: true
    volumes: ["loadcap:/loadcap:ro"]
    depends_on: [queue]
volumes:
  loadcap:
```

`docker compose exec queue loadcap status` shows the jobs. `pause`, `cancel` and `limits --cpu 6` work there too. `pid: host` lets that one container
see the processes of the computer (on a Mac: of Docker's virtual machine), so run nothing but loadcap in it. Without it no command is queued.

## What else people try

| | |
|---|---|
| `docker run --network host` (Linux) | Commands wait in the computer's queue. But Pause, Stop and `--max-cpu` don't reach them, the container can use [all of loadcap](SECURITY_REVIEW.md#the-local-api), which has no password, and a killed container keeps its place for up to 10 minutes. |
| `LOADCAP_URL=http://host.docker.internal:7777` | Doesn't work. loadcap listens on `127.0.0.1` only, and refuses requests under another name. |
| A relay such as `socat` to port 7777 | Works like `--network host`, and is worse: whoever reaches the relay controls your jobs. **Don't.** |
| One volume for all, and each container starts loadcap when it needs it | The first one that starts it can't see the others. They wait 2 s, and then run without the queue. Use the container above. |

## What a container can do with that folder

It can queue jobs of its own, and read the labels and the state of the others: no more than a command in Codex's sandbox.
[The whole list](SECURITY_REVIEW.md#the-sandbox-queue). It can't write to the folder, change settings, or touch another job.
