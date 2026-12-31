"""What the scripts beside this one have in common: a temporary folder, two commands at once, and proof that the check works.

A case is a function that plays one round and names what is wrong with it. It gets a Round, which says how to play:
    together  the two commands run at the same time (every second round the second one starts a little later)
    after     one after the other: the control. What is wrong here too, doesn't come from running at once
    damaged   one after the other, and the case spoils something itself: its check has to notice that
Standard library only, macOS and Linux.
"""
import argparse
import collections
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
        raise SystemExit("alone it fails already: %s\n%s" % (cmd, r.out[-4000:]))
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
