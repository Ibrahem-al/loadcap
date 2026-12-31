"""What the scripts beside this one have in common: a temporary folder, two commands at once, and proof that the check works.

A case is a function that plays one round and names what is wrong with it. It gets a Round, which says how to play:
    together  the two commands run at the same time (every second round the second one starts a little later)
    after     one after the other: the control. What is wrong here too, doesn't come from running at once
    damaged   one after the other, and the case spoils something itself: its check has to notice that
Standard library only, macOS and Linux.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import tempfile
import threading
import time
import urllib.request

BASE = os.path.realpath(tempfile.mkdtemp(prefix="together-"))
MARK = os.path.join(BASE, ".made-by-pairs")
open(MARK, "w").close()
SOCK = os.path.realpath(tempfile.mkdtemp(prefix="tg-", dir="/tmp"))       # (the path of a socket may have about 100 characters)
HOME, A, B = BASE + "/home", BASE + "/a", BASE + "/b"
ENV = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LOGNAME", "USER", "JAVA_HOME", "ANDROID_HOME", "SDKROOT")}
ENV.update(HOME=HOME, TMPDIR=BASE + "/t", LC_ALL="en_US.UTF-8", NO_COLOR="1", DO_NOT_TRACK="1", PYTHONDONTWRITEBYTECODE="1",
           XDG_CONFIG_HOME=HOME + "/.config", XDG_CACHE_HOME=HOME + "/.cache", XDG_DATA_HOME=HOME + "/.local/share")
for _d in (HOME, ENV["TMPDIR"]):
    os.makedirs(_d)
CASES, SERVERS = collections.OrderedDict(), []
SAYS = re.compile(r"lock|error|fatal|exception|in use|could not|cannot|can't|already|no such|does ?n.t|not exist|timed? ?out|busy|waiting|conflict|refus|another", re.I)


def wipe(*paths):
    """Delete files or folders, but only below the temporary folder this script made."""
    for p in paths:
        p = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))
        if not (os.path.exists(MARK) and p.startswith(BASE + os.sep)):
            raise SystemExit("refusing to delete " + p)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
        elif os.path.lexists(p):
            os.unlink(p)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def change(path, old, new):
    text = read(path)
    if old not in text:
        raise SystemExit("%s has no %r" % (path, old))
    write(path, text.replace(old, new, 1))


def fresh(template, *folders):
    """Copy a prepared project to each folder, new."""
    for f in folders:
        wipe(f)
        shutil.copytree(template, f, symlinks=True)


def plain(text):
    return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", text)      # (without colours)


def clean(text):
    return text.replace(BASE, "<tmp>").replace(SOCK, "<sock>")


class Run:
    def __init__(self, cmd, cwd=BASE, delay=0.0, limit=300, **env):
        self.cmd, self.cwd, self.delay, self.limit = cmd.split() if isinstance(cmd, str) else cmd, cwd, delay, limit
        self.env, self.out, self.code, self.secs = dict(ENV, **env), "", None, None

    def work(self):
        time.sleep(self.delay)
        t0 = time.monotonic()
        # (Output goes to a file: a daemon that stays in the background would keep a pipe open.)
        with tempfile.TemporaryFile("w+", dir=BASE, errors="replace") as f:
            p = subprocess.Popen(self.cmd, cwd=self.cwd, env=self.env, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                p.wait(self.limit)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                self.out = "ended by this script after %s s\n" % self.limit
            self.code, self.secs = p.returncode, time.monotonic() - t0
            f.seek(0)
            self.out += plain(f.read())

    def start(self):
        self.thread = threading.Thread(target=self.work)
        self.thread.start()


def alone(cmd, cwd=BASE, check=True, **env):
    r = Run(cmd, cwd, **env)
    r.work()
    if check and r.code:
        raise SystemExit("alone it fails already: %s\n%s" % (cmd, r.out[:1500] + "\n...\n" + r.out[1500:][-2500:]))
    return r


class Server:
    """A program that stays: start it, wait until it answers or ends, stop it."""

    def __init__(self, cmd, cwd, delay=0.0, **env):
        time.sleep(delay)
        self.log = tempfile.NamedTemporaryFile("w+", dir=BASE, errors="replace")
        self.p = subprocess.Popen(cmd.split() if isinstance(cmd, str) else cmd, cwd=cwd, env=dict(ENV, **env), stdout=self.log,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        SERVERS.append(self)

    @property
    def out(self):
        return plain(read(self.log.name))

    def ended(self):
        return self.p.poll() is not None

    def says(self, what, limit=60):
        """Wait until its output has this text. False if it ends before, or never says it."""
        end = time.monotonic() + limit
        while time.monotonic() < end and not self.ended():
            if re.search(what, self.out):
                return True
            time.sleep(0.1)
        return bool(re.search(what, self.out)) and not self.ended()

    def stop(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.p.pid, sig)
            except OSError:
                break
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                continue
            time.sleep(0.3)
        self.p.wait()


def get(url, limit=30):
    """The text behind a local address; asked again until something answers. None if nothing does."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=10) as answer:
                return answer.read().decode("utf-8", "replace")
        except OSError:
            time.sleep(0.2)
    return None


class Round:
    def __init__(self, how, n, step):
        self.how, self.damaged, self.n, self.wrong, self.runs, self.notes = how, how == "damaged", n, [], [], {}
        self.delay = step * (n // 2 % 5) if n % 2 else 0.0
        self.secs = None

    def two(self, first, second, exits=True):
        """Run both the way this round wants it. A failed command is a problem, unless exits is False."""
        t0 = time.monotonic()
        if self.how == "together":
            second.delay = self.delay
            first.start(), second.start()
            first.thread.join(), second.thread.join()
        else:
            first.work(), second.work()
        self.secs = time.monotonic() - t0
        self.runs += [first, second]
        for name, r in (("first", first), ("second", second)):
            if exits and r.code:
                self.bad("the %s command failed" % name)

    def bad(self, what, yes=True):
        if yes and what not in self.wrong:
            self.wrong.append(what)

    def note(self, what, yes=True):
        """Something to count that is neither right nor wrong."""
        self.notes[what] = self.notes.get(what, 0) + bool(yes)


def case(f):
    CASES[f.__name__.replace("_", "-")] = f
    return f


def play(name, rounds, step, controls):
    f, d = CASES[name], collections.OrderedDict(case=name, rounds=rounds, bad=0)
    problems, notes, says, secs, samples = collections.Counter(), collections.Counter(), collections.Counter(), collections.defaultdict(list), []
    for how, times in (("after", controls), ("damaged", 1), ("together", rounds)):
        wrong = 0
        for n in range(times):
            r = Round(how, n, step)
            try:
                f(r)
            finally:
                while SERVERS:
                    SERVERS.pop().stop()
            wrong += bool(r.wrong)
            if r.secs is not None and how != "damaged":
                secs[how].append(r.secs)
            if how != "together":
                if r.wrong and how == "after":
                    d.setdefault("after_notes", []).append(r.notes)
                if r.wrong:
                    d.setdefault(how + "_says", []).append(r.wrong)
                    samples += [clean(x.out)[-700:] for x in r.runs if x.code and how == "after"]
                continue
            problems.update(r.wrong)
            notes.update({k: v for k, v in r.notes.items() if v})
            for x in r.runs:
                says.update({re.sub(r"\b\d{4,}\b", "N", clean(l.strip()))[:240] for l in x.out.splitlines() if SAYS.search(l) and not re.match(r"\s*(from|at) /|.*assertions, ", l)})
            if r.wrong and len(samples) < 4:
                samples += [clean(x.out)[-1500:] for x in r.runs if x.code or len(r.runs) == 1][:2]
        if how == "together":
            d["bad"] = wrong
        else:
            d["control_" + how] = "%d of %d rounds bad" % (wrong, times)
    d.update(problems=problems.most_common(), notes=notes.most_common(), seconds={k: round(statistics.median(v), 2) for k, v in secs.items()},
             messages=says.most_common(10), samples=samples)
    d["check_can_fail"] = d["control_damaged"].startswith("1 of 1")
    return d


def main(doc, step=0.1, prepare=None, end=None):
    ap = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="*", metavar="CASE")
    ap.add_argument("--list", action="store_true", help="name the cases")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--controls", type=int, default=2, help="rounds one after the other (2)")
    ap.add_argument("--json", help="write the results there too, one line for each case")
    ap.add_argument("--keep", action="store_true", help="don't delete the temporary folder")
    args = ap.parse_args()
    try:
        unknown = [c for c in args.cases if c not in CASES]
        if args.list or unknown or not (args.cases or args.all):
            print("\n".join("%-34s %s" % (n, (f.__doc__ or "").strip()) for n, f in CASES.items()))
            raise SystemExit("no such case: " + ", ".join(unknown) if unknown else 0)
        if prepare:
            prepare()
        for name in args.cases or list(CASES):
            line = json.dumps(play(name, args.rounds, step, args.controls), ensure_ascii=False)
            print(line, flush=True)
            if args.json:
                with open(args.json, "a") as f:
                    f.write(line + "\n")
    finally:
        for s in SERVERS:
            s.stop()
        stop_postgres()
        if end:
            end()
        if args.keep:
            print("kept: " + BASE)
        else:
            shutil.rmtree(BASE, ignore_errors=True)
        shutil.rmtree(SOCK, ignore_errors=True)


# ---------------------------------------------------------------- projects with an output, for the cases that build something
class Text:
    """The output of a server, kept as a sample."""
    code = 1

    def __init__(self, out):
        self.out = out


def tree(folder):
    """{path: hash} of every file in it."""
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            try:
                with open(os.path.join(d, n), "rb") as f:
                    out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                pass                                          # (a temporary file that is gone already)
    return out


def size(folder):
    return sum(os.path.getsize(os.path.join(folder, n)) for n in tree(folder))


def clone(template, *folders):
    """As fresh(), but quick with a large node_modules: a folder that has this project already keeps its node_modules, without the caches in it."""
    for f in folders:
        mark = os.path.join(f, ".from")
        if read(mark) != template:
            wipe(f)
            # (-c and --reflink: a copy that shares the blocks on the disk)
            subprocess.run(["cp", "-Rc", template, f] if os.uname().sysname == "Darwin" else ["cp", "-R", "--reflink=auto", template, f], check=True)
            write(mark, template)
            continue
        for n in os.listdir(f):
            if n not in ("node_modules", ".from"):
                wipe(os.path.join(f, n))
        for n in os.listdir(f + "/node_modules"):
            if n.startswith(".") and not os.path.lexists(template + "/node_modules/" + n):
                wipe(f + "/node_modules/" + n)
        for n in os.listdir(template):
            if n != "node_modules":
                a, b = os.path.join(template, n), os.path.join(f, n)
                shutil.copytree(a, b, symlinks=True) if os.path.isdir(a) else shutil.copy2(a, b)


class Build:
    """A project, a command and the folder it writes. What three builds alone have in common is what every later one must have.
    loose: for an output that is a little different each time. Then only the number of files and their size count."""

    def __init__(self, project, cmd, out, loose=False, **env):
        self.project, self.cmd, self.out, self.env, self.loose = project, cmd, out, env, loose
        trees = []
        for f in (B, A, None):                                # (the third time once more in A, over the first output)
            if f:
                clone(project, f)
            alone(cmd, f or A, limit=900, **env)
            trees.append(tree((f or A) + "/" + out))
            self.size = size((f or A) + "/" + out)
        self.want = {k: v for k, v in trees[0].items() if all(t.get(k) == v for t in trees)}
        self.count = min(map(len, trees))
        if len(trees[1]) != self.count or not self.want and not loose:
            raise SystemExit("three builds alone have little in common: %s" % cmd)
        print("# %s: %d files, %d the same in every build" % (cmd, self.count, len(self.want)), flush=True)

    def run(self, folder, **more):
        return Run(self.cmd, folder, limit=900, **dict(self.env, **more))

    def check(self, r, folder, out=None):
        have = tree(folder + "/" + (out or self.out))
        if self.loose:
            r.bad("files are missing", len(have) < self.count)
            r.bad("the output is much smaller", size(folder + "/" + (out or self.out)) < 0.97 * self.size)
            return
        r.bad("files are missing", bool(set(self.want) - set(have)) or len(have) < self.count)
        other = sorted(k for k in set(self.want) & set(have) if have[k] != self.want[k])
        r.bad("files have other contents", bool(other))
        for k in other[:3] + sorted(set(self.want) - set(have))[:3]:
            r.note("differs or is missing: " + k)
        r.note("there are more files than after one build", len(have) > self.count)

    def spoil(self, folder, out=None):
        files = tree(os.path.join(folder, out or self.out))
        os.unlink(os.path.join(folder, out or self.out, sorted(set(self.want) & set(files) or files)[0]))

    def play(self, r, folders):
        """The build in both folders (or twice in one), and is the output right?"""
        clone(self.project, *dict.fromkeys(folders))
        r.two(*(self.run(f) for f in folders))
        if r.damaged:
            self.spoil(folders[1])
        for f in dict.fromkeys(folders):
            self.check(r, f)


def serve(r, folders, commands, address, shows, limit=60, **env):
    """A development server in each folder. address: how it prints its address, with the port as group 1. shows(url, folder): is it that folder's page?"""
    servers = []
    for f, cmd in zip(folders, commands):
        servers.append((Server(cmd, f, delay=r.delay if servers else 0, **env), f))
        if r.how != "together":
            look(r, *servers.pop(), address, shows, limit).stop()
    for s, f in servers:
        look(r, s, f, address, shows, limit)
    return servers


def look(r, s, folder, address, shows, limit=60):
    up = s.says(address, limit)
    r.bad("a server did not start", not up)
    r.note("a server that did not start went on running", not up and not s.ended())
    if up:
        port = re.search(address, s.out).group(1)
        r.note("port " + port)
        r.bad("the address on the screen shows something else", not shows("http://127.0.0.1:" + port, "/nowhere" if r.damaged else folder))
    if r.wrong:
        r.runs.append(Text(s.out))
    return s


def npm(folder, *packages, **fields):
    """A new project with these packages; says their versions."""
    write(folder + "/package.json", json.dumps(dict({"name": os.path.basename(folder), "version": "1.0.0", "private": True, "type": "module"}, **fields), indent=2).replace(',\n  "type": null', "") + "\n")
    ENV.update(npm_config_cache=HOME + "/npm", npm_config_update_notifier="false", npm_config_fund="false", npm_config_audit="false")
    alone(["npm", "install", "--silent"] + list(packages), folder, limit=1200)
    names = [re.sub(r"(?<=.)@.*", "", p) for p in packages]
    print("# node %s, %s" % (alone("node --version").out.strip(), ", ".join(
        "%s %s" % (n, json.loads(read("%s/node_modules/%s/package.json" % (folder, n)))["version"]) for n in names)), flush=True)


# ---------------------------------------------------------------- PostgreSQL, for the cases that need one
PG = BASE + "/pg"
with socket.socket() as _s:                                   # a port that is free now
    _s.bind(("127.0.0.1", 0))
    PGPORT = _s.getsockname()[1]


def postgres():
    """One server of our own on 127.0.0.1, started when the first case asks for it."""
    if not os.path.exists(PG):
        alone(["initdb", "-D", PG, "-U", "u", "-A", "trust", "-E", "UTF8", "--locale=C"])
        alone(["pg_ctl", "-D", PG, "-w", "-l", PG + ".log", "-o",
               "-p %d -c listen_addresses=127.0.0.1 -c unix_socket_directories=%s -c fsync=off" % (PGPORT, SOCK), "start"])


def psql(sql, db="postgres", check=True):
    return alone(["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", str(PGPORT), "-U", "u", "-d", db, "-c", sql], check=check).out.strip()


def new_db(*names):
    postgres()
    for n in names:
        psql('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % n)
        psql('CREATE DATABASE "%s"' % n)


def stop_postgres():
    if os.path.exists(PG + "/postmaster.pid"):
        alone(["pg_ctl", "-D", PG, "-m", "immediate", "-w", "stop"], check=False)
