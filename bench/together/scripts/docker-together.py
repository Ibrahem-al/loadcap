#!/usr/bin/env python3
"""What happens when two docker build or docker compose commands run at the same time?

    python3 docker-together.py --list
    python3 docker-together.py compose-up-same-name build-same-tag --rounds 10
    python3 docker-together.py --all --json results.jsonl

NOT for a computer whose Docker you use: it deletes containers, images and volumes, and two cases run `docker system prune -af`, which
clears everything that isn't running. It refuses unless THROWAWAY_DOCKER=1 is set, as on a new CI machine. Uses the ports 8891 to 8893.
"""
import os
import re

from pairs import A, B, BASE, ENV, Run, alone, case, get, main, wipe, write

BASE_IMAGE = "busybox:1.37"
ENV.update({k: v for k, v in os.environ.items() if k.startswith("DOCKER_")}, DOCKER_CLI_HINTS="false", COMPOSE_MENU="false")


def prepare():
    if os.environ.get("THROWAWAY_DOCKER") != "1":
        raise SystemExit("This deletes images, containers and volumes of the Docker it finds. Set THROWAWAY_DOCKER=1 if nobody needs them.")
    alone(["docker", "pull", "-q", BASE_IMAGE])
    alone(["docker", "pull", "-q", "debian:stable-slim"], limit=600)
    print("# docker %s, compose %s, buildx %s" % (alone(["docker", "version", "-f", "{{.Server.Version}}"]).out.strip(),
          alone("docker compose version --short").out.strip(), alone("docker buildx version").out.split()[1]), flush=True)


def nothing_left():
    """An empty Docker, apart from the two base images."""
    ids = alone("docker ps -aq").out.split()
    if ids:
        alone(["docker", "rm", "-f", "-v"] + ids, check=False)
    alone("docker volume prune -af", check=False)
    alone("docker network prune -f", check=False)
    for name in alone(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"]).out.split():
        if name not in (BASE_IMAGE, "debian:stable-slim"):
            alone(["docker", "rmi", "-f", name], check=False)


def sh(line, cwd, **env):
    return Run(["sh", "-c", line], cwd, **env)


# ---------------------------------------------------------------- docker build
def dockerfile(folder, extra=""):
    wipe(folder)
    write(folder + "/who.txt", "this is folder %s\n" % os.path.basename(folder))
    write(folder + "/Dockerfile", "FROM %s\nWORKDIR /app\nCOPY . .\n%sRUN sleep 1 && cp who.txt built.txt\nCMD [\"cat\", \"built.txt\"]\n" % (BASE_IMAGE, extra))


def check_who(r, folders):
    for run, f in zip(r.runs, folders):
        r.bad("a folder ran the other folder's image", run.code == 0 and "this is folder %s\n" % os.path.basename(f) not in run.out)


@case
def build_two_folders(r):
    """docker build in two folders, each with a tag of its own, then docker run"""
    nothing_left()
    dockerfile(A), dockerfile(B)
    r.two(*(sh("docker build -q --no-cache -t shop-%s . && docker run --rm shop-%s" % (n, n if not r.damaged else "a"), f) for n, f in (("a", A), ("b", B))))
    check_who(r, (A, B))


@case
def build_same_tag(r):
    """docker build -t shop . && docker run shop in two folders: the same tag"""
    nothing_left()
    dockerfile(A), dockerfile(B)
    line = "docker build -q --no-cache -t shop . && docker run --rm shop"
    r.two(sh(line, A), sh(line if not r.damaged else "docker run --rm shop", B))
    check_who(r, (A, B))


@case
def build_same_folder(r):
    """docker build twice in one folder, the same tag, nothing cached"""
    nothing_left()
    dockerfile(A)
    line = "docker build -q --no-cache -t shop . && docker run --rm shop"
    r.two(sh(line, A), sh(line if not r.damaged else "echo nothing", A))
    check_who(r, (A, A))


def apt(r, sharing):
    nothing_left()
    alone("docker builder prune -af", check=False)
    for f in (A, B):
        wipe(f)
        write(f + "/Dockerfile", "FROM debian:stable-slim\nRUN --mount=type=cache,target=/var/lib/apt/lists%s --mount=type=cache,target=/var/cache/apt%s \\\n"
              "    apt-get update -qq && apt-get install -qq -y --no-install-recommends tree\nCOPY who.txt .\nCMD [\"tree\", \"--version\"]\n" % (sharing, sharing))
        write(f + "/who.txt", f)
        write(f + "/id.txt", f)
    # (another first layer, or BuildKit would notice that both do the same and run it once)
    for f, n in ((A, "a"), (B, "b")):
        write(f + "/Dockerfile", open(f + "/Dockerfile").read().replace("RUN --mount", "ENV FOLDER=%s\nRUN --mount" % n, 1))
    r.two(*(sh("docker build --progress=plain -t shop-%s . && docker run --rm %s" % (n, "shop-" + n if not r.damaged else BASE_IMAGE + " false"), f) for n, f in (("a", A), ("b", B))))
    for run in r.runs:
        r.bad("tree is not in the image", run.code == 0 and "tree v" not in run.out)


@case
def build_cache_mount_apt(r):
    """docker build in two folders, both install with apt into RUN --mount=type=cache (sharing is `shared` if one says nothing)"""
    apt(r, "")


@case
def build_cache_mount_apt_locked(r):
    """tried as a way out: sharing=locked"""
    apt(r, ",sharing=locked")


@case
def build_beside_prune(r):
    """docker build && docker run in one folder beside docker system prune -af in another"""
    nothing_left()
    dockerfile(A)
    if r.how == "together":
        r.delay = 0.3 * (r.n % 10)
    first = sh("docker build -q -t shop . && sleep 0.5 && docker run --rm shop", A)
    r.two(first, sh("docker system prune -af" if not r.damaged else "docker rmi -f shop", BASE))
    if r.damaged:
        r.runs[0] = Run(["docker", "run", "--rm", "--pull=never", "shop"], A)
        r.runs[0].work()
        r.bad("the image is gone", bool(r.runs[0].code))
    check_who(r, (A,))
    alone(["docker", "pull", "-q", BASE_IMAGE]), alone(["docker", "pull", "-q", "debian:stable-slim"], limit=600)


# ---------------------------------------------------------------- docker compose
def compose(folder, port="8891:80", top="", more=""):
    wipe(folder)
    write(folder + "/www/who.txt", "this is folder %s" % folder.replace(BASE, ""))
    write(folder + "/compose.yaml", '%sservices:\n  web:\n    image: %s\n    command: httpd -f -p 80 -h /www\n    init: true\n    volumes: ["./www:/www:ro", "data:/data"]\n'
          '    ports: ["%s"]\n%svolumes:\n  data:\n' % (top, BASE_IMAGE, port, more))


def up(r, folders, ports=(8891, 8891), look=None, each=({}, {})):
    """Both start their services; then each folder asks its own address, as its tests would."""
    line = "docker compose up -d --wait"
    if r.how == "together":
        r.two(*(Run(line.split(), f, **e) for f, e in zip(folders, each)))
    else:                                                     # the control: use it, take it down, then the other folder
        for f, port, e in zip(folders, ports, each):
            one = Run(line.split(), f, **e)
            one.work()
            r.runs.append(one)
            r.bad("a command failed", bool(one.code))
            ask(r, f, port, look, e)
            alone("docker compose down -v", f, **e)
        return
    for f, port, run, e in zip(folders, ports, r.runs, each):
        if run.code == 0:
            ask(r, f, port, look, e)


def ask(r, folder, port, look, env):
    if look:
        found = re.search(r":(\d+)\s*$", alone("docker compose port web 80", folder, check=False, **env).out)
        port = int(found.group(1)) if found else 0
    text = get("http://127.0.0.1:%s/who.txt" % port, 5)
    folder = "/x" if r.damaged else folder.replace(BASE, "")
    r.bad("a folder's service does not answer", text is None)
    r.bad("a folder reaches the other folder's service", text is not None and text != "this is folder " + folder)


@case
def compose_up_two_folders_fixed_port(r):
    """docker compose up in two folders, ports: "8891:80" in both"""
    nothing_left()
    compose(A), compose(B)
    up(r, (A, B))


@case
def compose_up_two_folders_free_port(r):
    """tried as a way out: ports: "80", then docker compose port web 80"""
    nothing_left()
    compose(A, "80"), compose(B, "80")
    up(r, (A, B), look=True)


@case
def compose_up_same_name(r):
    """docker compose up in two folders with `name: shop` in both files and free ports"""
    nothing_left()
    compose(A, "80", "name: shop\n"), compose(B, "80", "name: shop\n")
    up(r, (A, B), look=True)


@case
def compose_up_same_name_own_project(r):
    """tried as a way out: COMPOSE_PROJECT_NAME in front of the command, another one for each folder; `name: shop` stays in the files"""
    nothing_left()
    compose(A, "80", "name: shop\n"), compose(B, "80", "name: shop\n")
    up(r, (A, B), look=True, each=({"COMPOSE_PROJECT_NAME": "shop-a"}, {"COMPOSE_PROJECT_NAME": "shop-b"}))


@case
def compose_up_same_folder_running(r):
    """docker compose up -d twice in one folder where everything runs already"""
    nothing_left()
    compose(A)
    alone("docker compose up -d --wait", A)
    up(r, (A, A))


@case
def compose_up_same_folder_name(r):
    """the same without `name:`, in two worktrees whose folder with the compose file has the same name (x/app and y/app)"""
    nothing_left()
    x, y = BASE + "/x/app", BASE + "/y/app"
    compose(x, "80"), compose(y, "80")
    up(r, (x, y), look=True)


@case
def compose_up_container_name(r):
    """docker compose up in two folders with container_name: shop-web in both"""
    nothing_left()
    for f in (A, B):
        compose(f, "80", more="    container_name: shop-web\n")
    up(r, (A, B), look=True)


@case
def compose_up_same_folder(r):
    """docker compose up -d twice in one folder"""
    nothing_left()
    compose(A)
    up(r, (A, A))


def tests_beside(r, other, **more):
    nothing_left()
    x, y = more.get("folders", (A, A))
    for f in dict.fromkeys((x, y)):
        compose(f, "80")
    alone("docker compose up -d --wait", x)
    tests = Run(["docker", "compose", "run", "--rm", "-T", "web", "sh", "-c",
                 "echo mine > /data/row; for i in 1 2 3 4 5 6 7 8; do wget -q -O- http://web/who.txt >/dev/null || exit 1; sleep 0.5; done; cat /data/row; echo all tests passed"], x)
    r.two(tests, sh("sleep 1; " + (other if not r.damaged else "true"), y))
    if r.damaged:
        tests.out = ""
    r.bad("the tests did not end well", tests.code != 0 or "mine\nall tests passed" not in tests.out)


@case
def compose_run_beside_down(r):
    """docker compose run (tests against a service) beside docker compose down in the same folder"""
    tests_beside(r, "docker compose down")


@case
def compose_run_beside_down_other_folder(r):
    """the same, docker compose down in another folder with another name"""
    tests_beside(r, "docker compose down", folders=(A, B))


@case
def compose_run_beside_prune(r):
    """docker compose run beside docker system prune -af --volumes in another folder"""
    tests_beside(r, "docker system prune -af --volumes", folders=(A, B))
    alone(["docker", "pull", "-q", BASE_IMAGE]), alone(["docker", "pull", "-q", "debian:stable-slim"], limit=600)


if __name__ == "__main__":
    main(__doc__, step=0.4, prepare=prepare)
