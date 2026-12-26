"""Learned sizes: what a command really used in its earlier runs, and the lease its next run gets.

`loadcap run` sends two opaque keys with a job (run_sizes.py: hashes of the project and the normalised command:
this exact command, and for a test runner the command without its filter). While the job runs, its memory footprint
is read every few seconds and kept in this process only. When it ends, one row per key is written; nothing is
written per sample, and the command itself is not in the table.

A size loadcap chose itself is a guess, and the lease says so (leases.guessed). A guess must never make a command
fail or wait for something that cannot happen: it is cut to what the machine, the caps and the memory that other
programs leave allow (fit_guess), where a size the user gave is taken as it is.
"""
import json
import math
import re
import time

from .config import SIZE_KEEP_DAYS
from .procs import now
from .validate import fnum

# loadcap run's plain default, in cores and GB. A guess is never below it: work that a command hands to a daemon
# (docker, gradle) is not in its process group, so a small measurement does not prove that a command is small.
PLAIN = {"cpu_cores": 2.0, "ram_gb": 2.0}
KEEP_RUNS = 8                   # runs remembered per command: the largest of them counts, an unusual one drops out
RAM_MARGIN = 1.2                # on top of the highest footprint seen (samples miss short peaks)
SHORT_RUN_S = 10                # a shorter run, or one with fewer than two samples, teaches only a minimum
SAMPLE_EVERY_S = 5.0            # per job...
SAMPLE_SHARE = 0.005            # ...and never more than this share of the time, however slow the reading is
MAX_KEYS = 1000                 # rows kept, newest first
GUESS_PATIENCE_S = 1800         # first in the queue for this long: a guess gives way (fit_guess)
KEY_RE = re.compile(r"[0-9a-f]{16,64}$")


def _down(x):
    """Rounded down to 0.1, so that a size cut to a limit is not over it by a rounding error."""
    return math.floor(x * 10 + 1e-6) / 10.0


def add_run(data, ram, cpu, full):
    """The row's data after one more run, or None when the run teaches nothing new. data: {"full": [[GB, cores], ...]
    newest last, "low": [GB, cores, runs left] or None}. full False: the run was cut short, failed, slowed or paused,
    so it only shows what the command needs at least."""
    runs = [r for r in (data or {}).get("full") or []]
    low = (data or {}).get("low")
    if full:
        if low:
            low = [low[0], low[1], low[2] - 1]
            low = low if low[2] > 0 else None
        return {"full": (runs + [[ram, cpu]])[-KEEP_RUNS:], "low": low}
    seen = runs + ([low] if low else [])
    top_ram = max([PLAIN["ram_gb"] / RAM_MARGIN] + [r[0] for r in seen])
    top_cpu = max([PLAIN["cpu_cores"]] + [r[1] or 0 for r in seen])
    if ram <= top_ram and (cpu or 0) <= top_cpu:
        return None
    return {"full": runs, "low": [max(ram, low[0]) if low else ram, max(cpu or 0, (low[1] or 0) if low else 0), KEEP_RUNS]}


def size_of(data, cores):
    """The lease for a command with these earlier runs: {ram_gb, cpu_cores, runs}, or None."""
    seen = (data.get("full") or []) + ([data["low"]] if data.get("low") else [])
    if not seen:
        return None
    ram = math.ceil(max(r[0] for r in seen) * RAM_MARGIN * 2) / 2.0
    # The average over the run, in whole cores. At most half of the machine: with too few cores a command is only
    # slower, and one that asked for all of them would wait until nothing else runs.
    cpu = min(math.ceil(max(r[1] or 0 for r in seen) - 0.1), max(4, int(cores or 0) // 2))
    return {"ram_gb": max(PLAIN["ram_gb"], ram), "cpu_cores": max(PLAIN["cpu_cores"], float(cpu)), "runs": len(seen)}


class LearnedMixin(object):
    """Learned sizes: measuring jobs, remembering them per command, and fitting a guessed lease to the machine."""

    # ------------------------------------------------------------------ measuring
    def learn_start(self, jid, b):
        """A new job. -> what earlier runs of its command taught ({ram_gb, cpu_cores, runs, similar}), or None."""
        keys = b.get("size_keys")
        if not self.settings()["learn_sizes"] or not self._keys_ok(keys):
            return None
        name = re.sub(r"[^A-Za-z0-9._+-]", "", str(b.get("size_name") or ""))[:40]
        while len(self._learning) >= 500:       # (runs that never said how they ended)
            self._learning.pop(next(iter(self._learning)))
        self._learning[jid] = {"keys": keys, "name": name, "ram": 0.0, "n": 0, "hurt": False, "due": 0.0,
                               "cpu_s": None, "run_s": None}
        return self.learned_for(keys)

    @staticmethod
    def _keys_ok(keys):
        return isinstance(keys, list) and 0 < len(keys) <= 2 and all(isinstance(k, str) and KEY_RE.match(k) for k in keys)

    def learned_for(self, keys):
        """The same for its keys, without measuring anything (all that a job from an agent's sandbox gets)."""
        if not self.settings()["learn_sizes"] or not self._keys_ok(keys):
            return None
        for i, key in enumerate(keys):
            row = self.db.one("SELECT data FROM command_sizes WHERE key=? AND updated_at > ?",
                              (key, now() - SIZE_KEEP_DAYS * 86400.0))
            size = size_of(row["data"], self.mac.get("cores")) if row and isinstance(row["data"], dict) else None
            if size:
                return dict(size, similar=i > 0)
        return None

    def learn_tick(self):
        """Every round of the fast loop: read the footprint of the running jobs that are due. Memory only."""
        for jid, r in list(self._learning.items()):
            if jid not in self.groups:
                continue                        # still queued, or it has ended
            if jid in self._throttled or jid in self._frozen or jid in self._stops:
                r["hurt"] = True                # slowed, paused or asked to stop: not a normal run
            t0 = time.perf_counter()
            if t0 < r["due"]:
                continue
            gb = self._job_rss_gb({"id": jid, "backend": None, "pid": None})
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
        if r is None or not r["n"] or not self.settings()["learn_sizes"]:
            return
        cpu = min(r["cpu_s"] / r["run_s"], float(self.mac.get("cores") or 1)) if r["run_s"] else None
        full = end_reason == "done" and not r["hurt"] and r["n"] >= 2 and (r["run_s"] or 0) >= SHORT_RUN_S
        with self.db.write_tx():
            for key in r["keys"]:
                old = self.db.one("SELECT data FROM command_sizes WHERE key=? AND updated_at > ?",
                                  (key, now() - SIZE_KEEP_DAYS * 86400.0))
                data = add_run(old["data"] if old and isinstance(old["data"], dict) else None,
                               round(r["ram"], 2), None if cpu is None else round(cpu, 2), full)
                if data is not None:
                    self.db.insert("command_sizes", {"key": key, "name": r["name"], "data": json.dumps(data),
                                                     "updated_at": now()}, replace=True)
            self.db.x("DELETE FROM command_sizes WHERE key NOT IN "
                      "(SELECT key FROM command_sizes ORDER BY updated_at DESC LIMIT ?)", (MAX_KEYS,))

    # ------------------------------------------------------------------ looking and forgetting
    def learned_sizes(self):
        out = []
        for row in self.db.q("SELECT * FROM command_sizes ORDER BY updated_at DESC"):
            size = size_of(row["data"], self.mac.get("cores")) if isinstance(row["data"], dict) else None
            if size:
                out.append(dict(size, name=row["name"], updated_at=row["updated_at"]))
        return {"on": bool(self.settings()["learn_sizes"]), "sizes": out}

    def forget_sizes(self):
        self._learning.clear()          # (also what the running jobs have shown so far)
        with self.db.lock:
            n = self.db.one("SELECT COUNT(*) AS n FROM command_sizes")["n"]
            self.db.x("DELETE FROM command_sizes")
        return {"ok": True, "forgotten": n}

    # ------------------------------------------------------------------ fitting a guess
    @staticmethod
    def guessed_names(v):
        """leases.guessed from the list in a lease request: "cpu_cores,ram_gb", one of them, or None."""
        return ",".join(k for k in PLAIN if isinstance(v, list) and k in v) or None

    def fit_guess(self, l, granted=None):
        """Cut the guessed sizes of a Mac lease row, in place, to what can be granted. Never a size the user gave.

        Always: the machine and the caps, so that a guess is not refused where a smaller lease would run. With
        granted (the scheduler looks at it): also the memory there would be if every other loadcap job ended, since
        waiting cannot free what other programs hold. That number moves, so it is worked out in every round and only
        stored when the lease is granted. A guess that has been first in the queue for GUESS_PATIENCE_S asks for
        what is free by then: something long-running holds the rest."""
        names = [n for n in (l.get("guessed") or "").split(",") if n in PLAIN]
        if not names or l["backend"] != "mac":
            return
        st = self.settings()
        late = False
        if granted is not None:
            if self._guess_head[0] != l["id"]:
                self._guess_head = (l["id"], now())
            late = now() - self._guess_head[1] >= GUESS_PATIENCE_S
        if "cpu_cores" in names:
            cpu = min(l["cpu_cores"], PLAIN["cpu_cores"]) if late else l["cpu_cores"]
            l["cpu_cores"] = min(cpu, self.mac["cores"], st["max_cpu_cores"] or self.mac["cores"])
        if "ram_gb" in names:
            ram, head = l["ram_gb"], st["ram_headroom_gb"]
            if granted is not None:
                mine = [g for g in granted if g["backend"] == "mac"]
                room = self._ram_free(mine) - head
                if late:
                    room -= sum(self._promised_gb(g) for g in mine)
                    if st["max_ram_gb"]:
                        room = min(room, st["max_ram_gb"] - sum(g["ram_gb"] or 0 for g in mine))
                else:
                    room += self._held_gb(mine)
                ram = min(ram, max(PLAIN["ram_gb"], _down(room)))
            ram = min(ram, max(0.0, _down(self.mac["ram_total_gb"] - head)))
            l["ram_gb"] = min(ram, st["max_ram_gb"] or ram)
