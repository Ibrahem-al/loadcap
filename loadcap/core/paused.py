"""A job that is paused after its start keeps the cores, the memory and the slots it asked for. Nothing about that changes by
itself, so everybody who looks is told: who paused it, since when, what it keeps, and how many jobs wait for it.

A job waits for a paused one when it couldn't start without the end of that one, even if all that run had ended. So does a
job that only stands behind such a one in the queue. One that starts when a running job ends needs nobody."""
from .. import run_wait
from . import slots
from .procs import now

SIZES = ("cpu_cores", "ram_gb")
BLOCKS = "holds up the queue"       # (in the event, by which a restarted coordinator knows that it was said)


class PausedMixin(object):
    def paused_now(self):
        """-> ({job id: {since, by, cpu_cores, ram_gb, slots, waiting, waiting_since}}, {lease id: the paused jobs it waits for}).
        waiting_since: since when it is paused and somebody waits for it."""
        keeps, on, of = {}, {}, {}
        for l in self.db.q("SELECT l.id, l.job_id, l.cpu_cores, l.ram_gb, l.slots, j.paused_at, j.reason AS paused_by FROM leases l "
                           "JOIN jobs j ON j.id = l.job_id WHERE l.status='granted' AND l.backend='mac' AND j.state='paused' "
                           "AND COALESCE(j.exited, 0)=0 AND COALESCE(j.released, 0)=0 ORDER BY l.created_at"):
            p = keeps.setdefault(l["job_id"], {"since": l["paused_at"], "by": l["paused_by"], "cpu_cores": 0, "ram_gb": 0, "slots": [],
                                               "waiting": 0, "waiting_since": None})
            p.update({k: p[k] + (l[k] or 0) for k in SIZES}, slots=p["slots"] + list(l["slots"] or {}))
            of[l["id"]] = l["job_id"]
        line = [q for q in self.queue() if q["backend"] == "mac"] if keeps else []
        if not line:
            return keeps, on
        held, st, first = self.db.q("SELECT * FROM leases WHERE status='granted' AND backend='mac'"), self.limits_now(), None
        free = self.free_now(held)
        # what the end of each gives back: a job may hold more than it asked for
        back = {g["id"]: {"cpu_cores": g["cpu_cores"] or 0, "ram_gb": max(g["ram_gb"] or 0, self._lease_held_gb(g) or 0)} for g in held}
        for q in line:
            if self.lease_held(q) or (q["reason"] or "").startswith((run_wait.DISK, run_wait.BUSY)):
                continue
            mine = list(dict.fromkeys(of[g["id"]] for g in self._paused_holders(q, held, of, free, back, st)))
            if not q["held_back"]:
                first = mine if first is None else first
                mine = mine or first
            for jid in mine:
                p, both = keeps[jid], max(keeps[jid]["since"] or 0, q["created_at"])
                p.update(waiting=p["waiting"] + 1, waiting_since=min(p["waiting_since"] or both, both))
            if mine:
                on[q["id"]] = mine
        return keeps, on

    def _paused_holders(self, l, held, paused, free, back, st):
        """Those of the granted leases `held` that belong to a paused job and that the queued lease l itself waits for. free:
        free_now(); back: what the end of each lease frees."""
        holders = self._holders(l, held, free, st)
        there = [g for g in holders if g["id"] in paused]
        if not there:
            return []
        if isinstance(self.held_back(l, held), slots.Lacks):
            return there if len(there) == len(holders) else []
        stay, others = ([g for g in held if (g["id"] in paused) is which] for which in (True, False))
        if st["max_mac_jobs"] and len(stay) >= st["max_mac_jobs"]:
            return there
        l = dict(l)
        self.fit_guess(l, held)
        lacks = {k: l[k] - free[k] for k in SIZES if (l[k] or 0) > free[k]}
        all_, run = ({k: sum(back[g["id"]][k] for g in some) for k in lacks} for some in (held, others))
        # (not when the ends of all would not be enough: then other programs have the memory)
        if not all(all_[k] >= lacks[k] for k in lacks) or not any(run[k] < lacks[k] for k in lacks):
            return []
        # of several only those without which it can't start: letting a small one go on would change nothing. None: any of them will do
        return [g for g in there if any(all_[k] - back[g["id"]][k] < lacks[k] for k in lacks)] or there

    def look_at_paused(self):
        """After every round of the scheduler, and when a job is paused or goes on: for GET /state (jobs[].paused)."""
        keeps, on = self.paused_now()
        if on != self.waits_for_paused:
            # A pause or resume can change what a lease waits for between rounds of the scheduler.
            for l in self._waiting():
                if l["id"] in self._waits and on.get(l["id"]) != self.waits_for_paused.get(l["id"]):
                    self.note_wait(l)
            self.waits_for_paused = on
        if keeps != self.paused:
            self.paused = keeps
            self.changed()
        self._paused_said = {i: since for i, since in self._paused_said.items() if i in keeps}
        for jid, p in keeps.items():
            if self._paused_said.get(jid) != p["since"] and run_wait.forgotten(p, p["waiting_since"], now()):
                self._paused_said[jid] = p["since"]
                if not self.db.one("SELECT 1 AS x FROM events WHERE job_id=? AND created_at >= ? AND instr(msg, ?)", (jid, p["since"] or 0, BLOCKS)):
                    j = self.job(jid)
                    # (private: how many wait, and for what, stays on the machine)
                    self.job_event(j, "'%s' %s: %s" % (j["label"], BLOCKS, run_wait.paused(p, jid, now())), level="warn", private=True)
