"""Learned sizes: what a command really used in its earlier runs, and the lease its next run gets.

`loadcap run` sends two keys with a job (run_sizes.py: hashes of the project and of the command, and for tests also of the command
without its filter). The job is measured in memory only; when it ends, one row per key is written, without the command itself.

A size loadcap chose itself is a guess (leases.guessed). A guess must never make a command fail or wait for something that cannot
happen, so it is cut to what can be granted (fit_guess), where a size the user gave is taken as it is.

Runs in an agent's sandbox (sandbox_queue.py) have a table of their own (BOXED). Such a process can name any key and look as big or as
small as it likes, so what it teaches is for other sandboxed runs only, and only where nothing was learned outside.
"""
import json
import math
import re
import time

from ..run_sizes import DAEMONS, PLAIN
from .config import SIZE_KEEP_DAYS
from .procs import now, one_look
from .validate import fnum

# A guess from few runs is never below PLAIN, nor one for a program that hands its work to a daemon (docker, gradle): that is not
# in its process group, so a small measurement does not prove that it is small.
SMALL = {"cpu_cores": 1.0, "ram_gb": 1.0}       # the least after SMALL_RUNS whole runs of exactly this command, and see fit_guess
SMALL_RUNS = 3
KEEP_RUNS = 8                   # runs remembered per command: the largest of them counts, an unusual one drops out
RAM_MARGIN = 1.2                # on top of the highest footprint seen (samples miss short peaks)
SHORT_RUN_S = 10                # a shorter run, or one with fewer than two samples, teaches only a minimum
SHORT_LAST = 3                  # ...and a command whose last runs, this many or fewer, were all shorter need not wait (short_run)
SAMPLE_EVERY_S = 5.0            # per job...
SAMPLE_SHARE = 0.005            # ...and never more than this share of the time, however slow the reading is
OUTSIDE, BOXED = "command_sizes", "sandbox_sizes"       # the two tables
MAX_KEYS = {OUTSIDE: 1000, BOXED: 200}                  # rows kept in each, newest first
MAX_PENDING = {OUTSIDE: 500, BOXED: 100}                # jobs measured at once (more: runs that never said how they ended)
CUT_SHARE, CUT_GB = 0.25, 1.0   # a lease that is this much below what the command used, and by this many GB, is worth a line (cut_words)
GUESS_PATIENCE_S = 1800         # first in the queue for this long: a guess gives way (fit_guess)
TIMES = ("took", "ran")         # in a row's data: the seconds of the last SHORT_LAST runs (_took)
KEY_RE = re.compile(r"[0-9a-f]{16,64}$")


def _down(x):
    """Rounded down to 0.1, so that a size cut to a limit is not over it by a rounding error."""
    return math.floor(x * 10 + 1e-6) / 10.0


def _under(free, headroom):
    """Is less than the headroom free? In floats 7.3 - 4.9 is less than 2.4: a guess that was cut to leave just the headroom did not fit."""
    return round(free, 6) < headroom


def least(data, name, similar=False):
    """The floor of a learned size. name: the program. similar: learned from the same tests with another filter, and three
    small filters say nothing about the whole suite."""
    return SMALL if len(data.get("full") or []) >= SMALL_RUNS and name not in DAEMONS and not similar else PLAIN


def _seen(data):
    """All runs that a row's data tells of, as [GB, cores, ...]."""
    return (data.get("full") or []) + ([data["low"]] if data.get("low") else [])


def add_run(data, ram, cpu, full, ended=False):
    """The row's data after one more run, or None when the run teaches nothing new. data: {"full": [[GB, cores], ...] newest last
    (cores: the average), "low": [GB, cores, runs left, and the most GB and cores of the runs since that were not whole] or None}.
    full False: the run was cut short, failed, slowed or paused, so it only shows what the command needs at least. ended: it did end
    by itself. Then it counts as one of the KEEP_RUNS after which an unusual run drops out: tests can stay red for weeks, and one
    runaway would hold the size up all that time."""
    data = data or {}
    runs, low, seen = data.get("full") or [], data.get("low"), _seen(data)
    if full:
        return _one_less((runs + [[ram, cpu]])[-KEEP_RUNS:], low)
    floor = SMALL if runs else PLAIN        # (the next size may be as small as that, soon or already)
    top_ram = max([floor["ram_gb"] / RAM_MARGIN] + [r[0] for r in seen])
    top_cpu = max([floor["cpu_cores"]] + [r[1] or 0 for r in seen])
    if low and ended and ram <= top_ram:            # (also with more cores: they don't keep an old memory peak longer)
        since = low[3:] or [0, 0]
        return _one_less(runs, [low[0], max(cpu or 0, low[1] or 0), low[2], max(ram, since[0]), max(cpu or 0, since[1])])
    if ram <= top_ram and (cpu or 0) <= top_cpu:
        return None
    return {"full": runs, "low": [max(ram, low[0]) if low else ram, max(cpu or 0, (low[1] or 0) if low else 0), KEEP_RUNS]}


def _one_less(runs, low):
    """The row's data when one more run has passed since "low". After the last one the largest run since then takes its place:
    not simply the newest, which may have failed early."""
    if low and low[2] > 1:
        return {"full": runs, "low": low[:2] + [low[2] - 1] + low[3:]}
    return (low and low[3:] and add_run({"full": runs}, low[3], low[4], False)) or {"full": runs, "low": None}


def size_of(data, cores, floor=PLAIN):
    """The lease for a command with these earlier runs: {ram_gb, cpu_cores, runs}, or None. floor: least()"""
    seen = _seen(data)
    if not seen:
        return None
    ram = math.ceil(max(r[0] for r in seen) * RAM_MARGIN * 2) / 2.0
    # The average over the run, in whole cores. At most half of the machine: with too few cores a command is only
    # slower, and one that asked for all of them would wait until nothing else runs.
    cpu = min(math.ceil(max(r[1] or 0 for r in seen) - 0.1), max(4, int(cores or 0) // 2))
    return {"ram_gb": max(floor["ram_gb"], ram), "cpu_cores": max(floor["cpu_cores"], float(cpu)), "runs": len(seen)}


class LearnedMixin(object):
    """Learned sizes: measuring jobs, remembering them per command, and fitting a guessed lease to the machine."""

    # ------------------------------------------------------------------ measuring
    def learn_start(self, jid, b, boxed=False):
        """A new job. -> what earlier runs of its command taught ({ram_gb, cpu_cores, runs, similar, minimum?}), or None.
        boxed: it runs in an agent's sandbox."""
        keys = b.get("size_keys")
        if not self.settings()["learn_sizes"] or not self._keys_ok(keys):
            return None
        name = re.sub(r"[^A-Za-z0-9._+-]", "", str(b.get("size_name") or ""))[:40]
        table = BOXED if boxed else OUTSIDE
        same = [i for i, r in self._learning.items() if r["table"] == table and i != jid]
        for old in same[:max(0, len(same) + 1 - MAX_PENDING[table])]:       # (the oldest, and only of its own kind)
            self._learning.pop(old)
        self._learning[jid] = {"keys": keys, "table": table, "name": name, "ram": 0.0, "n": 0, "hurt": False, "due": 0.0,
                               "cpu_s": None, "run_s": None, "unless_short": b.get("unless_short") is True}
        return self.learned_for(keys, boxed)

    @staticmethod
    def _keys_ok(keys):
        return isinstance(keys, list) and 0 < len(keys) <= 2 and all(isinstance(k, str) and KEY_RE.match(k) for k in keys)

    def learned_for(self, keys, boxed=False):
        """The same for its keys, without measuring anything. boxed: also from runs in a sandbox, but only when none
        outside is known, neither of this command nor of the same tests with another filter."""
        size, i, data = self._known(keys, boxed) or (None, 0, {})
        # (minimum: only runs that failed or were cut short, slowed or paused are known. It may need much more)
        return size and dict(size, similar=i > 0, **({} if data.get("full") else {"minimum": True}))

    def _tables(self, keys, boxed):
        """Where to look for these keys, in this order; nowhere when learning is off."""
        if not self.settings()["learn_sizes"] or not self._keys_ok(keys):
            return ()
        return (OUTSIDE, BOXED) if boxed else (OUTSIDE,)

    def _known(self, keys, boxed):
        """-> (the size, which of the keys knows it, what is remembered under that key), or None."""
        for table in self._tables(keys, boxed):
            for i, key in enumerate(keys):
                row = self._row(table, key)
                size = row and size_of(row["data"], self.mac.get("cores"), least(row["data"], row["name"], similar=i > 0))
                if size:
                    return size, i, row["data"]
        return None

    def used_before(self, jid):
        """-> (the most memory in GB that earlier runs of this job's command used, 0 when none is known; were these only similar runs)"""
        r = self._learning.get(jid)
        _size, i, data = (r and self._known(r["keys"], r["table"] == BOXED)) or (None, 0, {})
        return max([run[0] for run in _seen(data)] or [0]), i > 0

    def cut_words(self, j, l):
        """For `loadcap run`, right before its command starts with the granted lease l of job j: that it was cut far below what
        earlier runs used, and why. None: it was not, or by little."""
        had = l["ram_gb"] or 0
        if "ram_gb" not in (l["guessed"] or "").split(",") or had >= ((j["resources"] or {}).get("ram_gb") or 0):
            return None
        used, similar = self.used_before(j["id"])
        if used - had < CUT_GB or had > used * (1 - CUT_SHARE):
            return None
        cap, most = self.limits_now()["max_ram_gb"], _down(self.mac["ram_total_gb"] - self.settings()["ram_headroom_gb"])
        if cap and had >= cap:
            why = "your limit for all jobs together is %g GB" % cap
        elif had >= most:
            why = "this machine has no more for jobs"
        else:
            why = "no more was free"
            if math.ceil(used) <= min(most, cap or most):       # (it would be refused otherwise)
                why += "; with `--ram %d` it waits for that much" % math.ceil(used)
        return "%s used up to %.3g GB before and this one gets %g GB now, because %s" % ("similar runs" if similar else "this command", used, had, why)

    def short_run(self, keys, boxed=False):
        """Did the last runs of exactly this command all take only seconds? Then a job that asks (`unless_short`: `loadcap run` does,
        for tests) need not stand behind a build of ten minutes. One long run ends that until SHORT_LAST short ones have followed."""
        for table in self._tables(keys, boxed):
            took = (self._learned_row(table, keys[0]) or {}).get("took")
            if took:
                return max(took) < SHORT_RUN_S
        return False

    def took_before(self, jid):
        """The most seconds that the last runs of exactly this job's command took, or None: for those who wait for its end."""
        r = self._learning.get(jid)
        for table in self._tables(r["keys"], r["table"] == BOXED) if r else ():
            data = self._learned_row(table, r["keys"][0]) or {}
            took = [s for field in TIMES for s in data.get(field) or []]
            if took:
                return max(took)
        return None

    def short_answer(self, b):
        """For the answer to POST /jobs."""
        return {"short": True} if b.get("unless_short") is True and self.short_run(b.get("size_keys")) else {}

    @one_look()
    def learn_tick(self):
        """Every round of the fast loop: read the footprint of the running jobs that are due. Memory only."""
        for jid, r in list(self._learning.items()):
            if jid not in self.groups:
                continue                        # still queued, or it has ended
            if jid in self._throttled or jid in self._frozen or jid in self._stops or self.limit_bites(jid):
                r["hurt"] = True                # slowed, paused or asked to stop: not a normal run
            u = self._use.get(jid)
            if u:                               # its cores and its memory were read together (real_use.py)
                if u["ram"] and r.get("read_at") != u["at"]:
                    r["ram"], r["n"], r["read_at"] = max(r["ram"], u["ram"]), r["n"] + 1, u["at"]
                continue
            t0 = time.perf_counter()
            if t0 < r["due"]:
                continue
            gb = self._used_gb({"id": jid, "backend": None, "pid": None})
            took = time.perf_counter() - t0
            r["due"] = t0 + max(SAMPLE_EVERY_S, took / SAMPLE_SHARE)
            if gb:
                r["ram"], r["n"] = max(r["ram"], gb), r["n"] + 1

    def learn_report(self, jid, b):
        """`loadcap run` says with "finished" how long its command ran and how much CPU time it used."""
        if b.get("memory_limit_gb"):            # ended for its memory: what a runaway reached is nothing to reserve again
            self._learning.pop(jid, None)
        r = self._learning.get(jid)
        cpu_s, run_s = fnum(b.get("cpu_s")), fnum(b.get("run_s"))
        if r is not None and cpu_s is not None and run_s is not None and cpu_s >= 0 and run_s > 0:
            r["cpu_s"], r["run_s"] = cpu_s, run_s

    def learn_end(self, jid, end_reason):
        """The job has finished: the only place that writes what was learned."""
        r = self._learning.pop(jid, None)
        if r is None or not self.settings()["learn_sizes"]:
            return
        # (a short one that failed proves nothing: it may have failed before it did any work)
        if r.get("unless_short") and r["run_s"] and not r["hurt"] and (end_reason == "done" or end_reason == "failed" and r["run_s"] >= SHORT_RUN_S):
            self._took(r["table"], r["keys"][0], r["name"], r["run_s"])
        elif not r.get("unless_short") and (r["run_s"] or 0) >= SHORT_RUN_S and not r["hurt"] and end_reason == "done":
            self._took(r["table"], r["keys"][0], r["name"], r["run_s"], "ran")      # (a row for each quick command would push out sizes)
        if not r["n"]:
            return
        cpu = min(r["cpu_s"] / r["run_s"], float(self.mac.get("cores") or 1)) if r["run_s"] else None
        ended = end_reason in ("done", "failed") and r["n"] >= 2 and (r["run_s"] or 0) >= SHORT_RUN_S
        full = ended and end_reason == "done" and not r["hurt"]

        def store():
            for i, key in enumerate(r["keys"]):
                old = self._learned_row(r["table"], key)
                data = add_run(old, round(r["ram"], 2), None if cpu is None else round(cpu, 2), full, ended)
                if data is not None:
                    data = dict({k: v for k, v in (old or {}).items() if k in TIMES}, job=jid, similar=i > 0, **data)
                    self._write(r["table"], key, r["name"], data)
            self._newest_only(r["table"])
        self.db.whole(store)

    def _took(self, table, key, name, run_s, field="took"):
        """How long it ran. took: also when that was too short to say what it needs, for short_run. ran: of a command that isn't asked about there."""
        data = self._learned_row(table, key) or {"full": [], "low": None}
        self._write(table, key, name, dict(data, **{field: ((data.get(field) or []) + [round(run_s, 1)])[-SHORT_LAST:]}))
        self._newest_only(table)

    def _write(self, table, key, name, data):
        self.db.insert(table, {"key": key, "name": name, "data": json.dumps(data), "updated_at": now()}, replace=True)

    def _row(self, table, key):
        """What is remembered under a key, {name, data}, or None."""
        row = self.db.one("SELECT name, data FROM %s WHERE key=? AND updated_at > ?" % table, (key, now() - SIZE_KEEP_DAYS * 86400.0))
        return row if row and isinstance(row["data"], dict) else None

    def _learned_row(self, table, key):
        """The same without the program's name."""
        return (self._row(table, key) or {}).get("data")

    def _newest_only(self, table):
        self.db.x("DELETE FROM %s WHERE key NOT IN (SELECT key FROM %s ORDER BY updated_at DESC LIMIT ?)" % (table, table),
                  (MAX_KEYS[table],))

    # ------------------------------------------------------------------ looking and forgetting
    def learned_sizes(self):
        out = []
        for row in self.db.q("SELECT *, 0 AS boxed FROM %s UNION ALL SELECT *, 1 FROM %s ORDER BY updated_at DESC"
                             % (OUTSIDE, BOXED)):
            data = row["data"] if isinstance(row["data"], dict) else {}
            similar = data.get("similar") is True
            size = size_of(data, self.mac.get("cores"), least(data, row["name"], similar))
            if size:
                # (the command is known as long as the history has the last job that taught it. Rows from before 0.6.0 name no job)
                j = self.job(data["job"], must=False) if isinstance(data.get("job"), str) else None
                out.append(dict(size, name=row["name"], updated_at=row["updated_at"], sandbox=bool(row["boxed"]),
                                label=j["label"] if j else None, cwd=j["cwd"] if j else None, similar=similar))
        return {"on": bool(self.settings()["learn_sizes"]), "sizes": out}

    def sizes_for(self, keys):
        """What a job with these size_keys would be told (`loadcap project`)."""
        return {"on": bool(self.settings()["learn_sizes"]), "learned": self.learned_for(keys)}

    def forget_sizes(self):
        self._learning.clear()          # (also what the running jobs have shown so far)

        def forget():
            n = sum(self.db.one("SELECT COUNT(*) AS n FROM " + t)["n"] for t in (OUTSIDE, BOXED))
            for t in (OUTSIDE, BOXED):
                self.db.x("DELETE FROM " + t)
            return n
        return {"ok": True, "forgotten": self.db.whole(forget)}

    # ------------------------------------------------------------------ fitting a guess
    @staticmethod
    def guessed_names(v):
        """leases.guessed from the list in a lease request: "cpu_cores,ram_gb", one of them, or None."""
        return ",".join(k for k in PLAIN if isinstance(v, list) and k in v) or None

    def _cut(self, l):
        """The lease row as it could be granted at best. A copy."""
        l = dict(l)
        self.fit_guess(l)
        return l

    def fit_guess(self, l, granted=None, rules=True):
        """Cut the guessed sizes of a Mac lease row, in place, to what can be granted. Never a size the user gave.

        Always: the machine and the caps. With granted (the scheduler looks at it): also the memory there would be if every other
        loadcap job ended, since waiting cannot free what other programs hold (that number moves, so it is stored only with the grant).
        A guess that has been first in the queue for GUESS_PATIENCE_S asks for what is free by then: something long-running holds the
        rest. rules=False: as if no rule by situation were in force."""
        names = [n for n in (l.get("guessed") or "").split(",") if n in PLAIN]
        if not names or l["backend"] != "mac":
            return
        # (a rule by situation may be over when it starts)
        st = self.limits_now() if granted is not None and rules else self.settings()
        late = granted is not None and now() - self._guess_first.get(l["id"], now()) >= GUESS_PATIENCE_S
        if "cpu_cores" in names:
            cpu = min(l["cpu_cores"], PLAIN["cpu_cores"]) if late else l["cpu_cores"]
            l["cpu_cores"] = min(cpu, self.mac["cores"], st["max_cpu_cores"] or self.mac["cores"])
        if "ram_gb" in names:
            ram, head = l["ram_gb"], st["ram_headroom_gb"]
            most = max(0.0, _down(self.mac["ram_total_gb"] - head))
            if granted is not None:
                mine = [g for g in granted if g["backend"] == "mac"]
                room = self._ram_free(mine) - head
                if late:
                    room -= sum(self._promised_gb(g) for g in mine)
                    if st["max_ram_gb"]:
                        room = min(room, st["max_ram_gb"] - sum(g["ram_gb"] or 0 for g in mine))
                else:
                    room += self._held_gb(mine)
                # With nothing of ours running, only other programs are in the way: then less than PLAIN is asked for, or on a
                # small machine with a browser open nothing would ever start. Not when it is known to need more than there is.
                alone = not mine and self.used_before(l["job_id"])[0] + self._alone_reserve() <= self.mac["ram_available_gb"]
                # (in a container with 1 GB, SMALL is more than there ever is: a little of `most` is always in use)
                least = min(SMALL["ram_gb"], _down(most * 0.75)) if alone else PLAIN["ram_gb"]
                ram = min(ram, max(least, _down(room)))
            ram = min(ram, most)
            l["ram_gb"] = min(ram, st["max_ram_gb"] or ram)
