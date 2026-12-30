"""Kept places in the queue. A `loadcap run --max-wait` that gives up ends its job and its lease and leaves a note here:
which command it was and since when it has waited. The same command, asked for again in time, gets that time for its new
lease, and the queue is sorted by it. A note holds nothing up: the others move on as if nobody were coming back.

Two agents can run the same command in the same folder, and neither may get the other's place. The key has the agent's
session id in it (run_max_wait.py). Where there is none, or it comes out of a sandbox and so could be anything, the
processes decide: the nearest ancestor of the one that gave up which still lives (the agent, the user's shell) must be
an ancestor of the one that comes back."""
import re

from .. import process_id
from ..run_max_wait import GAVE_UP
from .config import PLACE_KEEP_S
from .procs import now
from .validate import ApiError

KV = "places"
MOST, MOST_BOXED = 100, 20      # (so that sandboxed processes cannot push out the notes of the others)


def _who(v):
    """What a client says about itself: {key, agent, boxed}, or None."""
    if not isinstance(v, dict) or not isinstance(v.get("key"), str) or not re.match(r"[0-9a-f]{32}\Z", v["key"]):
        return None
    return {"key": v["key"], "agent": v.get("agent") is True, "boxed": v.get("boxed") is True}


def _comes_from(chain, pid):
    alive = next((a for a, born in chain if not process_id.is_gone(a, born)), None)
    return alive is not None and alive in process_id.ancestors(pid)


class PlacesMixin(object):
    """`loadcap run --max-wait`: leaving the queue, and coming back to the same place."""

    def places(self, db=None):
        t = now()
        return [p for p in (db or self.db).kv_get(KV, None) or [] if t < p["until"] <= t + PLACE_KEEP_S]

    def places_view(self, db=None):
        return [{k: p[k] for k in ("id", "label", "asked_at", "until", "position", "private")} for p in self.places(db)]

    def leave_queue(self, lid, b):
        """Give up waiting: ends the lease and its job, unless the lease has been granted meanwhile (then the answer is
        that, and nothing changes). Asked twice it answers the same. -> {status: left|granted|..., reason, position?,
        kept_s: how long the place is kept, 0 = it is not}"""
        l = self.db.one("SELECT * FROM leases WHERE id=?", (lid,))
        if l is None:
            raise ApiError(404, "unknown lease")
        if l["status"] != "queued":
            p = next((p for p in self.places() if p["id"] == lid), None)
            if p:
                return {"status": "left", "position": p["position"], "reason": p["reason"], "kept_s": p["until"] - now()}
            return {k: l[k] for k in ("status", "reason", "cpu_cores", "ram_gb", "alone")}
        j = self.job(l["job_id"], must=False) if l["job_id"] else None
        place = next((q["position"] for q in self.queue() if q["id"] == lid), None)
        out = {"status": "left", "position": place, "reason": l["reason"], "kept_s": 0}
        who = _who(b.get("place"))
        if who and j:
            chain = [(a, process_id.birth(a)) for a in process_id.ancestors(j["waiter_pid"])] if j["waiter_pid"] else []
            chain = [x for x in chain if x[1] is not None]
            if chain or (who["agent"] and not who["boxed"]):
                kept = self.places() + [dict(
                    who, id=lid, chain=chain, asked_at=l["created_at"], until=now() + PLACE_KEEP_S, label=j["label"],
                    private=bool(j["private"] or l["private"]), position=place, reason=l["reason"])]
                boxed = [p["id"] for p in kept if p["boxed"]][:-MOST_BOXED]
                self.db.kv_set(KV, [p for p in kept if p["id"] not in boxed][-MOST:])
                out["kept_s"] = PLACE_KEEP_S
        self.release_lease(lid, "gave up waiting")
        if j and j["state"] != "finished":
            self._job_update(j, {"state": "finished", "end_reason": "cancelled", "reason": GAVE_UP, "exited": 1,
                                 "exit_after_save": 0, "stop_after_epoch": 0},
                             "'%s' gave up waiting for its lease (--max-wait)%s" % (j["label"], "; its place in the queue is "
                             "kept for %d min" % (PLACE_KEEP_S / 60) if out["kept_s"] else ""))
        return out

    def take_place(self, v, jid):
        """Since when the command of job `jid` has really waited, if a place is kept for it (it is used up), or None."""
        who = _who(v)
        if not who or not jid:
            return None
        kept, pid = self.places(), self.job(jid)["waiter_pid"]
        for p in sorted(kept, key=lambda p: p["asked_at"]):
            if p["key"] == who["key"] and ((who["agent"] and not who["boxed"] and not p["boxed"])
                                           or (pid and _comes_from(p["chain"], pid))):
                self.db.kv_set(KV, [q for q in kept if q["id"] != p["id"]])
                return p["asked_at"]
        return None
