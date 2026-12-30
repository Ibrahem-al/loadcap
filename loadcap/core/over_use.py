"""Whom the guard asks to stop first when memory is short: the job that is the reason (docs/architecture.md, "Whom the guard
asks first"). Whatever can't be measured, or goes wrong here, leaves the order by priority and age."""
import sys

from .config import LOG


def much_gb(total):
    """Memory that matters on a machine with `total` GB."""
    return max(1.0, (total or 0) / 16.0)


def use_words(asked, used):
    return "asked for %s, uses %g GB" % ("%g GB" % round(asked, 1) if asked else "nothing", round(used, 1))


class OverUseMixin(object):
    """The guard's choice among the jobs it may ask."""

    def guard_choice(self, cands):
        """The next job to ask. -> (job, why it and not the newest, in words or "")"""
        pri = {s["id"]: s["priority"] for s in self.db.q("SELECT id, priority FROM sessions")}
        cands = sorted(cands, key=lambda j: (-(pri.get(j["session_id"]) or 2), -(j["created_at"] or 0)))
        try:
            over = [(j, use) for j, use in ((j, self._over_asked(j)) for j in cands) if use]
            if over:
                j, (asked, used, sure) = max(over, key=lambda x: x[1][2] - x[1][0])
                return j, "it " + use_words(asked, used)
        except Exception:
            LOG.exception("guard: measuring the jobs failed, so priority and age decide")
        return cands[0], ""

    def _over_asked(self, j):
        """-> (GB asked for, GB used, GB used for sure) when the job uses far more than it asked for, else None."""
        self._rss.pop(j["id"], None)        # measured now: a peak that is over is no reason to stop a job
        used, asked = self._job_rss_gb(j), self._asked_gb(j)
        if used is None:
            return None
        # macOS counts memory that processes share once in each of them. So there one process alone has to be far over: forked
        # workers are never taken for a runaway. (Elsewhere the USS is measured, which leaves shared memory out.)
        sure = self._rss[j["id"]][-1] if sys.platform == "darwin" else used
        return (asked, used, sure) if sure >= max(asked * 1.5, asked + much_gb(self.mac.get("ram_total_gb"))) else None

    def _asked_gb(self, j):
        """What was asked for on behalf of a job: its leases, or those of its session that name no job, or what it said at its start."""
        granted = "SELECT SUM(ram_gb) AS gb FROM leases WHERE backend='mac' AND status='granted' AND "
        gb = self.db.one(granted + "job_id=?", (j["id"],))["gb"]
        if gb is None:
            gb = self.db.one(granted + "job_id IS NULL AND session_id=?", (j["session_id"],))["gb"]
        said = j.get("resources")
        return gb if gb is not None else (said.get("ram_gb") or 0) if isinstance(said, dict) else 0
