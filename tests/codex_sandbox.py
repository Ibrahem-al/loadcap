"""`loadcap run` in the real sandbox of Codex CLI: two commands that cannot fit together run one after the other, one
inside another does not wait for it, and other sandboxed processes that try to get in the way do not keep a command from
running or make it look crashed.

    python tests/codex_sandbox.py           # needs the `codex` program on the PATH

Not part of run_all.py or CI, which have no Codex. It runs only `codex sandbox -- <command>`: no login, no model, and
an empty CODEX_HOME. The coordinator is an isolated one. Its home is made next to this checkout, not in the temporary
folder, because Codex lets sandboxed commands write there and a real ~/.loadcap is out of their reach.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

# What `loadcap run` says then. "directly" alone also stands in its notice that the coordinator is away, after 4 s of waiting on.
DIRECTLY = "running the command directly"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from instance import ROOT, Instance  # noqa: E402

WORK = """import json, os, socket, sys, time
def tries(f):
    try: f(); return True
    except OSError: return False
start = time.time(); time.sleep(1)
print(json.dumps({"start": start, "end": time.time(), "job": os.environ.get("LOADCAP_JOB_ID"),
    "network": tries(lambda: socket.create_connection(("127.0.0.1", int(sys.argv[1])), 2)),
    "home": tries(lambda: open(os.path.join(os.environ["LOADCAP_HOME"], "x"), "w"))}))
"""


# A sandboxed process that does harm: argv[1] says what. It prints "ready" once it does, and stays.
HARM = """import fcntl, json, os, signal, subprocess, sys, time
from loadcap import sandbox_queue as sq, sandbox_server as srv
path = sq.folder()
fd = os.open(os.path.join(path, "box"), os.O_RDONLY)
born = 0
signal.alarm(200)                   # whatever happens to the test: none of these stays
def fork():                         # -> in the child. A line of processes, never a tree, and never more than 60
    global born
    born += 1
    if born > 60 or os.fork(): return False
    signal.alarm(200)
    return True
def lock(at): fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, at)
def ack(n):
    try: return json.load(open(os.path.join(path, "%05x.json" % n)))["ack"]
    except (OSError, ValueError): return 0
def believed(n):                    # does the coordinator take this process for client n?
    try: return json.load(open(os.path.join(path, "%05x.json" % n)))["who"]["pid"] == os.getpid()
    except (OSError, ValueError): return False
def copy(n):                        # the locks that say the first message of client n
    base = sq.slot_base(n, 1)
    head = sq.getlk(fd, base, sq.INDEX)
    size = 0 if head is None else (head[0] - base) >> 23
    words = [sq.getlk(fd, base + i * sq.INDEX, sq.INDEX) for i in range(1, (size + 3) // 4 + 1)]
    return [w[0] for w in words] + [head[0]] if words and None not in words else []
if sys.argv[1] == "hijack":         # repeats a client's hello under its number, and speaks for it if it is believed
    lock(sq.TOP - 1)                                    # (the system names locks of an early owner first)
    print("ready", flush=True)
    done = set()
    while True:
        seen = sq.getlk(fd, sq.BASE, sq.TOP - sq.BASE - sq.CLIENT)
        n = 0 if seen is None else (seen[0] - sq.BASE) // sq.CLIENT
        if n in done:
            time.sleep(0.01)
            continue
        try:
            said = copy(n) if seen else []
            for at in said: lock(at)
        except OSError: continue
        if not said and not ack(n):
            time.sleep(0.001)
            continue
        # Until the coordinator has heard one of the two. Never the next client's number before that: it may know this
        # process under the first one by now, does not answer it again, and the locks here would hide the client's.
        while not ack(n) and sq.getlk(fd, sq.slot_base(n, 1), sq.INDEX): time.sleep(0.001)
        for seq, m in ((2, dict(op="job", name="x", label="hijacked", priority=1)),
                       (3, dict(op="sizes", keys=[])),
                       (4, dict(op="lease", cpu=1e6, ram=0, gpu=False, vram=0, est=0, guessed=[]))):
            for at in sq.encode(n, seq, dict(m, q=seq)): lock(at)
            end = time.time() + (2 if believed(n) else 0.3)     # (or it only talks the client down for a while)
            while ack(n) < seq and time.time() < end: time.sleep(0.001)
        fcntl.lockf(fd, fcntl.LOCK_UN, 0, sq.BASE)
        done.add(n)
        if len(done) > 5 or not fork(): time.sleep(1e6)     # a process gets one job: another one for the next client
        lock(sq.TOP - 1)
if sys.argv[1] in ("flood", "early"):
    if sys.argv[1] == "flood":      # many clients at the end of a long chain of processes, all repeating themselves
        print("ready", flush=True)
        os.close(fd)
        for i in range(59):         # (the last 30 of them are the clients)
            if i >= 30 and not fork(): break
            if i < 30 and not fork(): time.sleep(1e6)
    c = sq.Client(path); c.open()
    c.call("hello", 30, v=sq.VERSION, n=c.nonce)
    c.call("job", 30, name="n", label=sys.argv[1], priority=2)
    if sys.argv[1] == "early":      # says that its command has ended, which runs on
        c.call("lease", 30, cpu=1, ram=0, gpu=False, vram=0, est=0, guessed=[])
        k = subprocess.Popen(["sleep", "60"], start_new_session=True)
        c.call("started", 30, pid=k.pid)
        c.call("finished", 30, how="done")
        print("ready", flush=True)
        sys.stdin.readline() or time.sleep(12)
        k.kill(); k.wait(); time.sleep(1e6)
    while True:
        for m in (dict(op="hello", v=sq.VERSION, n=c.nonce), dict(op="started", pid=os.getppid())):
            try: c.call(m.pop("op"), 60, **m)
            except OSError: pass
if sys.argv[1] == "all":            # every number looks taken
    fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 0, 1 << 62)
print("ready", flush=True)
hidden = set()
while True:
    if sys.argv[1] == "hide":       # lies over whatever a client says after its first message
        for n in set(x for x in os.listdir(path) if len(x) == 10) - hidden:
            for seq in (2, 3, 4):
                try: fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, sq.SLOT, sq.slot_base(int(n[:5], 16), seq))
                except OSError: break
            else:
                hidden.add(n)
    if sys.argv[1] == "flock":      # poses as the coordinator as soon as that is gone
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print("locked", flush=True)
            time.sleep(1e6)
        except OSError: pass
    time.sleep(0.01)
"""


def attacks(inst, codex, base, check):
    """The ways to get in the way that a review found (docs/SECURITY_REVIEW.md, "The sandbox queue")."""
    cores = get(inst, "/state")["mac"]["cores"]
    work = os.path.join(base, "work")
    env = inst.env(CODEX_HOME=os.path.join(base, "codex"))
    boxed = [codex, "sandbox", "-c", 'sandbox_mode="read-only"', "--", sys.executable]
    procs = []

    def start(*args):
        procs.append(subprocess.Popen(boxed + list(args), cwd=work, env=env, text=True, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True))
        return procs[-1]

    def harm(what):
        p = start("-c", HARM, what)
        assert p.stdout.readline() == "ready\n", p.stderr.read()
        return p

    def end(p):
        if p.poll() is None:
            try:
                os.killpg(p.pid, 9)
            except OSError:
                p.kill()
        p.communicate()

    def run(*args):
        return start("-m", "loadcap", "run", *args)

    def result(p, seconds=90):
        t0 = time.time()
        try:
            out, err = p.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            end(p)
            return None, "(still there after %d s)" % seconds, seconds
        print("\n".join("    " + x for x in (out + err).splitlines()))
        return p.returncode, err, time.time() - t0

    try:
        full = str(cores)
        rc, err, _ = result(run("--cpu", full, "--ram", "0.1", "--", sys.executable, "-m", "loadcap", "run", "--cpu", full,
                                "--ram", "0.1", "--", "sh", "-c", "exit 5"))
        check("one inside another runs in its lease", rc == 5 and "already inside a loadcap job" in err)

        p = harm("all")
        rc, err, took = result(run("--cpu", "1", "--ram", "0.1", "--", "sh", "-c", "exit 5"))
        end(p)
        check("a lock on everything: the command runs directly, at once", rc == 5 and DIRECTLY in err and took < 20)

        p = harm("hide")
        rc, err, took = result(run("--cpu", "1", "--ram", "0.1", "--", "sh", "-c", "exit 5"))
        end(p)
        check("messages hidden after the hello: the command runs directly", rc == 5 and DIRECTLY in err and took < 60)

        p = harm("hijack")
        for _ in range(3):
            rc, err, took = result(run("--cpu", "1", "--ram", "0.1", "--", "sh", "-c", "exit 5"))
            check("somebody repeats its hello to speak for it (%.0f s): the command runs" % took,
                  rc == 5 and "refused" not in err and took < 30)
        end(p)
        check("...and it did reach the coordinator", "hijacked" in [j["label"] for j in get(inst, "/jobs")])

        p = harm("early")
        time.sleep(3)
        check("a command that is said to have ended, and runs: job and lease stay",
              [j["state"] for j in get(inst, "/jobs") if j["label"] == "early"] == ["running"] and len(get(inst, "/leases")) == 1)
        t0 = time.time()
        while get(inst, "/leases") and time.time() - t0 < 40:
            time.sleep(0.5)
        check("...until it has ended", [j["state"] for j in get(inst, "/jobs") if j["label"] == "early"] == ["finished"])
        end(p)

        p = harm("flood")
        slowest, t0 = 0, time.time()
        while time.time() - t0 < 15:
            t = time.time()
            get(inst, "/leases")
            slowest = max(slowest, time.time() - t)
            time.sleep(0.05)
        there = len([j for j in get(inst, "/jobs") if j["label"] == "flood"])
        check("...there are 30 of them (%d)" % there, there == 30)
        check("30 clients that repeat themselves: the slowest answer of the coordinator took %.2f s" % slowest, slowest < 0.5)
        end(p)
        time.sleep(8)

        hog = run("--cpu", full, "--ram", "0.1", "--label", "hog", "--", "sleep", "25")
        t0 = time.time()
        while not get(inst, "/leases") and time.time() - t0 < 30:
            time.sleep(0.2)
        waiting = run("--cpu", full, "--ram", "0.1", "--label", "waiting", "--", "sh", "-c", "exit 5")
        while len(get(inst, "/leases")) < 2 and time.time() - t0 < 30:
            time.sleep(0.2)
        p = harm("flock")
        inst.stop()
        locked = p.stdout.readline() == "locked\n"
        inst.start()
        rc, err, _ = result(waiting)
        end(p)
        result(hog)
        check("somebody poses as the coordinator during a restart (it got the lock: %s): the command that waited has its turn"
              % locked, rc == 5 and DIRECTLY not in err)
        check("...and the queue is on again", DIRECTLY not in result(run("--cpu", "1", "--ram", "0.1", "--", "true"))[1])

        ran = [result(p)[0] for _ in range(6) for p in
               [run("--cpu", "0", "--ram", "0", "--label", "short", "--", "sleep", "0.3") for _ in range(6)]]
        time.sleep(2)
        jobs = [j for j in get(inst, "/jobs") if j["label"] == "short"]
        ends = sorted("%s/%s" % (j["state"], j["end_reason"]) for j in jobs)
        crashed = [e["msg"] for e in get(inst, "/state").get("events", []) if "unexpectedly" in e["msg"]]
        check("36 short commands: none is taken for crashed", ran == [0] * 36 and ends == ["finished/done"] * 36 and not crashed)
        check("nothing is left of any of them", get(inst, "/leases") == [] and
              [j["label"] for j in get(inst, "/jobs") if j["state"] != "finished"] == [])
        check("none of it would be published", "short" not in json.dumps(get(inst, "/publish/preview")))
    finally:
        for p in procs:
            end(p)


def linked_run_folder(base, check):
    """A loadcap home that a sandbox can write to, with a link in place of its `run`."""
    home, victim = os.path.join(base, "home2"), os.path.join(base, "victim")
    os.mkdir(home)
    os.mkdir(victim)
    os.symlink(victim, os.path.join(home, "run"))
    with Instance(home=home):
        time.sleep(3)
    left = [x for x in os.listdir(victim) if x.startswith("sandbox")]
    check("a link in place of the run folder is not followed", left == [])


def get(inst, path):
    with urllib.request.urlopen(inst.url + path, timeout=10) as r:
        return json.loads(r.read().decode())


def short_status(inst, codex, base, mode, check):
    """`loadcap status --json` from inside: a job of a terminal and one of the sandbox, then no coordinator."""
    env, work = inst.env(CODEX_HOME=os.path.join(base, "codex")), os.path.join(base, "work")
    boxed = [codex, "sandbox", "-c", 'sandbox_mode="%s"' % mode, "--", sys.executable, "-m", "loadcap"]
    size = ["run", "-q", "--cpu", str(get(inst, "/state")["mac"]["cores"]), "--ram", "0.1", "--label"]

    def status(**more):
        r = subprocess.run(boxed + ["status", "--json"], cwd=work, env=dict(env, **more), capture_output=True, text=True, timeout=60)
        return r.returncode, json.loads(r.stdout or "null")

    outside = subprocess.Popen([sys.executable, "-m", "loadcap"] + size + ["terminal", "--", "sleep", "6"], env=env)
    time.sleep(2)
    inside = subprocess.Popen(boxed + size + ["sandbox", "--", "true"], cwd=work, env=env)
    time.sleep(3)
    code, doc = status()
    print("    " + json.dumps(doc))
    check(mode + ": status shows the running and the waiting job", code == 0 and doc["snapshot_status"] == "fresh" and
          [(j["label"], j["state"], j["position"]) for j in doc["jobs"]] == [("terminal", "running", None), ("sandbox", "queued", 1)])
    check(mode + ": both commands ended well after that", (outside.wait(60), inside.wait(60)) == (0, 0))
    code, doc = status(LOADCAP_PORT="7799")
    check(mode + ": without a coordinator the status is unavailable, not empty",
          code == 1 and doc["snapshot_status"] == "unavailable" and "jobs" not in doc)


def learns(inst, codex, base, mode, check):
    """A run in the sandbox teaches the next one there how much memory it needs, and none outside."""
    env, work = inst.env(CODEX_HOME=os.path.join(base, "codex")), os.path.join(base, "work")
    size = [sys.executable, "-m", "loadcap", "run", "--", sys.executable, "-c",
            "import time; x = bytearray(100 << 20); time.sleep(11); print(len(x), %r)" % mode]
    boxed = [codex, "sandbox", "-c", 'sandbox_mode="%s"' % mode, "--"] + size

    def run(argv):
        r = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True, timeout=60)
        print("    " + r.stderr.strip())
        return r.stderr

    first = run(boxed)
    known = [s for s in get(inst, "/sizes")["sizes"] if s["sandbox"]]
    print("    " + json.dumps(known))
    check(mode + ": the first run knows nothing, and is measured", "no earlier run of 10 s or more known" in first and len(known) == 1)
    procs = [subprocess.Popen(argv, cwd=work, env=env, text=True, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
             for argv in (boxed, size)]
    inside, outside = [p.communicate(timeout=60)[1] for p in procs]
    print("    in:  %s\n    out: %s" % (inside.strip(), outside.strip()))
    check(mode + ": the next one there is told", "learned from 1 earlier run" in inside)
    check(mode + ": one outside is not", "no earlier run of 10 s or more known" in outside)


def main():
    codex = shutil.which("codex")
    if not codex:
        print("skipped: no codex on the PATH")
        return 0
    base = tempfile.mkdtemp(prefix=".loadcap-codex-test-", dir=os.path.dirname(ROOT))
    bad = []

    def check(what, ok):
        print("%s  %s" % ("PASS" if ok else "FAIL", what), flush=True)
        if not ok:
            bad.append(what)

    try:
        for d in ("home", "codex", "work"):
            os.mkdir(os.path.join(base, d))
        with Instance(home=os.path.join(base, "home")) as inst:
            urllib.request.urlopen(urllib.request.Request(      # (a machine short of memory would queue everything)
                inst.url + "/settings", method="PUT", data=b'{"ram_headroom_gb": 0}', headers={"Content-Type": "application/json"}),
                timeout=10).close()
            cores = get(inst, "/state")["mac"]["cores"]
            for mode in ("workspace-write", "read-only"):
                env = inst.env(CODEX_HOME=os.path.join(base, "codex"))
                argv = [codex, "sandbox", "-c", 'sandbox_mode="%s"' % mode, "--", sys.executable, "-m", "loadcap", "run",
                        "--cpu", str(cores), "--ram", "0.1", "--label", mode, "--", sys.executable, "-c", WORK, str(inst.port)]
                procs = [subprocess.Popen(argv, cwd=os.path.join(base, "work"), env=env, text=True,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
                most = 0
                t0 = time.time()
                while any(p.poll() is None for p in procs) and time.time() - t0 < 90:
                    held = [x for x in get(inst, "/leases") if x["status"] == "granted"]
                    most = max(most, len(held))
                    time.sleep(0.2)
                for p in procs:
                    if p.poll() is None:
                        p.kill()
                outs = [p.communicate() for p in procs]
                print("\n".join("    " + x for o in outs for t in o for x in t.splitlines()))
                check(mode + ": both commands ended well", [p.returncode for p in procs] == [0, 0])
                runs = sorted((json.loads(o[0]) for o in outs if o[0].startswith("{")), key=lambda r: r["start"])
                check(mode + ": no connection and no writing to the loadcap home from inside",
                      len(runs) == 2 and not any(r["network"] or r["home"] for r in runs))
                check(mode + ": one after the other", len(runs) == 2 and runs[1]["start"] >= runs[0]["end"] and most == 1)
                check(mode + ": one of them said that it was queued", sum("queued" in o[1] for o in outs) == 1)
                jobs = [get(inst, "/jobs/" + str(r["job"])) for r in runs]
                check(mode + ": both were jobs with a process of their own, and are finished",
                      [(j["state"], j["end_reason"], j["label"], bool(j["pid"])) for j in jobs]
                      == [("finished", "done", mode, True)] * 2)
                check(mode + ": no lease is left", get(inst, "/leases") == [])
                short_status(inst, codex, base, mode, check)
            learns(inst, codex, base, "workspace-write", check)
            attacks(inst, codex, base, check)
        linked_run_folder(base, check)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("%s" % ("FAILED: %d" % len(bad) if bad else "all passed"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
