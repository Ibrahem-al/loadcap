"""What a queued lease waits for: its place in the queue, what is free, and which jobs hold the rest."""
import math
from decimal import Decimal

from . import slots
from .. import run_wait, top
from ..run_wait import BUSY, DISK

from .learned import SMALL
from .procs import now, same_jobs


class WaitingMixin(object):
    # ------------------------------------------------------------------ for `loadcap report`
    def note_wait(self, l):
        """Count the elapsed time against the reason on the lease before the scheduler changes it."""
        t = now()
        seen = self._waits.setdefault(l["id"], [t, {}])         # (what it waited for before a restart isn't known)
        if seen[0] is None:             # put back into the queue before claim: skip the time it held a grant
            seen[0] = t
        if t == seen[0]:
            return
        jobs = self.waits_for_paused.get(l["id"])
        what = "'%s', which was paused" % run_wait.plain((self.job(jobs[0], must=False) or {}).get("label")) if jobs else run_wait.what_for(l["reason"])
        seen[1][what] = seen[1].get(what, 0) + max(0.0, t - seen[0])
        seen[0] = t

    def note_waited(self, l, granted=False):
        """It waits no longer. jobs.waited_for is what it waited for most of the time."""
        if l["id"] not in self._waits:
            return
        self.note_wait(l)               # the final interval, up to the grant, refusal or cancellation
        _at, kinds = self._waits.pop(l["id"])
        if l["job_id"] and any(kinds.values()):
            self.db.update("jobs", "id", l["job_id"], {"waited_for": max(kinds, key=kinds.get)})
            # A pause can put this grant back into the queue until loadcap run claims it (held.py).
            if granted and self.db.one("SELECT 1 FROM jobs WHERE id=? AND waiter_pid IS NOT NULL AND claimed=0", (l["job_id"],)):
                self._waits[l["id"]] = [None, kinds]

    # ------------------------------------------------------------------ what is free
    def free_now(self, mine):
        """{cpu_cores, ram_gb}: what a new Mac lease could get next to the granted ones `mine`, after the headroom, promised memory
        and the caps. Never rounded up, and below 0 when more is in use than the limits allow."""
        def left(limit, field):
            # Compare the same decimal requests as _over_limit. Even converting the balance to a float can round it up.
            balance = Decimal(str(limit)) - sum(Decimal(str(g[field] or 0)) for g in mine)
            value = float(balance)
            return math.nextafter(value, -math.inf) if Decimal(str(value)) > balance else value

        st = self.limits_now()
        ram = float(Decimal(str(self._free_after({"ram_gb": 0}, mine))) - Decimal(str(st["ram_headroom_gb"])))
        return {"cpu_cores": left(min(self.mac["cores"], st["max_cpu_cores"] or self.mac["cores"]), "cpu_cores"),
                "ram_gb": min(ram, left(st["max_ram_gb"], "ram_gb")) if st["max_ram_gb"] else ram}

    @staticmethod
    def _shown(free):
        """free_now() for people: never more than there is"""
        return {"ram_gb": max(0.0, int(Decimal(str(free["ram_gb"])) * 10) / 10), "cpu_cores": max(0, free["cpu_cores"])}

    def free_view(self):
        """What a new job can get now, for GET /state."""
        return self._shown(self.free_now(self.db.q("SELECT * FROM leases WHERE status='granted' AND backend='mac'")))

    # ------------------------------------------------------------------ GET /leases
    def leases_answer(self, encode):
        """GET /leases, encoded. Every waiting `loadcap run` asks for it every 2 seconds, the first one more often, and one
        answer is work for each job there is. So all of them get the same one, until something is written to the database, the
        machine is measured again, or a round of the fast loop ends (which clears it: caps and the memory of jobs count too)."""
        writes, mac, kept = self.db.writes(), self.mac, self._leases_answer
        if kept is not None and kept[0] == writes and kept[1] is mac:
            return kept[2]
        rows = self.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') ORDER BY created_at")
        for l in rows:
            l["waiting_since"] = l["created_at"] if l["status"] == "queued" else None
        answer = encode(self.explain_waits(rows))
        self._leases_answer = (writes, mac, answer)
        return answer

    @same_jobs()
    def explain_waits(self, rows):
        """rows: the granted and queued leases. Adds to each queued Mac lease position, held_back (as in `queue`), free ({ram_gb, cpu_cores}: what
        a new lease could get now, after the headroom, promised memory and the caps) and held_by (_holders, each as
        {job_id, label, state, since, took_s, cpu_cores, ram_gb, unwaited, folder}; [] when no job is running, None when the end of those that run
        changes nothing). One whose job is paused waits for nothing but Resume: it gets on_hold instead of the last two."""
        waiting = [l for l in rows if l["status"] == "queued"]
        if not waiting:
            return rows
        place = {q["id"]: q for q in self.queue()}
        for l in waiting:
            q = place.get(l["id"]) or l
            l.update({k: q[k] for k in ("cpu_cores", "ram_gb")}, position=q.get("position"), reason=q["reason"], held_back=bool(q.get("held_back")))
            if self.lease_held(l):
                l["on_hold"] = True
        if not any(l["backend"] == "mac" for l in waiting):
            return rows
        st = self.limits_now()
        held = [l for l in rows if l["status"] == "granted" and l["backend"] == "mac"]
        free = self.free_now(held)
        paused, on = self.paused_now()
        by = {}
        for g in held:
            j = self.job(g["job_id"], must=False)
            by[g["id"]] = {"job_id": g["job_id"], "label": j["label"] if j else None, "state": j["state"] if j else None,
                           "since": g["granted_at"], "took_s": self.took_before(g["job_id"]), "cpu_cores": g["cpu_cores"], "ram_gb": g["ram_gb"],
                           "paused": None, "unwaited": self.unwaited.get(g["job_id"])}
        for l in waiting:
            if l["backend"] == "mac" and not l.get("on_hold") and not (l["reason"] or "").startswith((DISK, BUSY)):     # (cores don't matter then)
                self.fit_guess(l, held)         # (its reason speaks of the size that it would start with)
                # (a paused one that it waits for comes first: the others end by themselves)
                holds, waits = [by[g["id"]] for g in self._holders(l, held, free, st)], on.get(l["id"], ())
                first = [dict(h, paused=paused[h["job_id"]]) for h in by.values() if h["job_id"] in waits]
                l.update(free=self._shown(free), held_by=first + [h for h in holds if h["job_id"] not in waits] or (None if held else []))
                if l["held_by"]:
                    l["held_by"][0] = dict(l["held_by"][0], folder=self._other_folder(l, l["held_by"][0]))
        return rows

    def _other_folder(self, l, holder):
        """The folder of the job that l waits for (the only one that is named), when l's job has the same name and runs in another folder:
        "held by 'npm run build'" alone would sound as if it waited for itself. Else None."""
        mine, other = (self.job(i, must=False) if i else None for i in (l["job_id"], holder["job_id"]))
        return (top.apart([mine, other])[other["id"]].partition(" in ")[2] or None) if mine and other else None

    def _holders(self, l, held, free, st):
        """Of the granted Mac leases `held` those whose end lets the waiting lease l start, the one with most of what it lacks
        first. None of them when their end changes nothing: it is too big for a rule in force, other programs
        have the memory, or it waits for something else."""
        if not st["backends"].get("mac", True) or self.guard["status"] == "tripped" or self.heat["status"] == "over":
            return []
        why = self.held_back(l, held)
        if why:
            miss = slots.lacking(self, l, held) if isinstance(why, slots.Lacks) else None
            return miss[1] if miss else []
        l = dict(l)
        self.fit_guess(l, held)         # (a size that loadcap chose is cut to the limit when the job starts)
        lacks = [k for k in ("cpu_cores", "ram_gb") if (l[k] or 0) > free[k]]
        if "ram_gb" in lacks:           # (what other programs hold stays, and it would not even start alone: alone.py)
            # (nothing measured counts as all that was asked for, but a command that is only about to start holds nothing yet)
            gives = [(self._lease_held_gb(g, most=True), 0 if self._starting(g) else g["ram_gb"] or 0) for g in held]
            then, reserve = self._ram_free(held) + sum(asked if has is None else has for has, asked in gives), self._alone_reserve()
            alone = "ram_gb" in (l.get("guessed") or "") and self.used_before(l["job_id"])[0] + reserve <= then
            if then - (min(l["ram_gb"], SMALL["ram_gb"]) if alone else l["ram_gb"]) < reserve:      # (fit_guess, when nothing runs)
                return []
        if lacks:
            return sorted((g for g in held if g[lacks[0]]), key=lambda g: (-g[lacks[0]], g["created_at"]))
        return held if st["max_mac_jobs"] and len(held) >= st["max_mac_jobs"] else []

    def _starting(self, g):
        """The command of this granted lease has no process yet, or has had one for some seconds only: that it can't be measured says
        nothing then (_job_rss_gb looks every 5 s)."""
        j = self.job(g["job_id"], must=False)
        return j is not None and j["waiter_pid"] is not None and (not j["pid"] or 0 <= now() - g["granted_at"] < 10)

    @same_jobs()
    def wait_ahead(self, b):
        """For the agents' hook, just before it queues a command: would it wait now, for what, and how many are ahead?
        -> {waits, reason, ahead, holder: {label, for_s, cwd} or None}. A dry run like check_lease(), with one difference: sizes that are
        guessed are cut to what fits, as they will be."""
        rows = self.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') ORDER BY created_at")
        granted = [r for r in rows if r["status"] == "granted"]
        size = self._lease_size(b)
        mine = dict({k: None for k in (rows[0] if rows else ())}, id="", backend="mac", status="queued", reason="", gpu=0, job_id=None,
                    created_at=now(), guessed="cpu_cores,ram_gb" if b.get("guessed") else None, cpu_cores=size["cpu_cores"],
                    ram_gb=size["ram_gb"])
        self.fit_guess(mine, granted)
        r = self.check_lease(dict(b, cpu_cores=mine["cpu_cores"], ram_gb=mine["ram_gb"]))
        if r["status"] != "queued":
            return {"waits": False}
        ahead = [q for q in self.queue() if self.stands_before(q, granted)]
        mine["guessed"] = None
        self.explain_waits(rows + [mine])
        # (what holds up only the first in front of it holds it up too)
        line = [mine] + sorted((l for l in rows if l["id"] in {q["id"] for q in ahead}), key=lambda l: l["position"])
        held = next((h for l in line for h in l.get("held_by") or [] if h.get("since")), None)
        job = self.job(held["job_id"], must=False) if held else None
        return {"waits": True, "reason": r["reason"], "ahead": len(ahead),
                "holder": {"label": held["label"], "for_s": max(0, round(now() - held["since"])), "cwd": job["cwd"] if job else None} if held else None}
