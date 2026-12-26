"""A job that fits in the free memory, but not next to the RAM headroom, on a machine where nothing of ours runs.

Waiting cannot help it: no job of ours will end and make room. So the first lease in the queue starts below the
headroom when that has been so for ALONE_AFTER_S, and it is remembered on the lease (leases.alone) what is expected
to stay free. Until the headroom is there again nothing else is let in (the ordinary rule sees to that), and the guard
trips at half of what was expected to stay free (GuardMixin._ram_line) instead of stopping the job for being there.
"""
import time

from .config import ALONE_AFTER_S, ALONE_AFTER_STOP_S, default_ram_headroom_gb
from .procs import now
from .validate import _Short


class AloneMixin(object):
    """Starting one job below the RAM headroom when nothing of ours holds memory."""

    def _alone_reserve(self):
        """What stays free next to a job that runs alone, in GB: a fifth of the headroom, and all that the user has
        put on top of the default headroom (that is a wish of theirs, not our caution)."""
        head = self.settings()["ram_headroom_gb"]
        return max(head / 5.0, head - default_ram_headroom_gb(self.mac.get("ram_total_gb")))

    def _our_jobs_there(self, skip=None):
        """Does a job of ours hold memory on this machine, so that its end makes room? Those that wait in the queue do
        not count (a training client has a process while it waits), nor does the job `skip`."""
        if self.db.one("SELECT 1 AS x FROM leases WHERE status='granted' AND backend='mac'"):
            return True
        return any(self._group_state(j["id"]) in ("alive", "unknown") or self._alive(j) is True or self._coop_running(j)
                   for j in self.active_jobs(cloud=False) if j["id"] != skip and not self._lease_queued(j))

    def _guard_rested(self):
        """The guard has not had to stop a job lately."""
        return now() - (self.guard.get("last_action_at") or 0) >= ALONE_AFTER_STOP_S

    def _alone_case(self, l, granted, why):
        """What becomes of a Mac lease that is not granted for the reason `why`. -> (may it start alone, the words)."""
        if not isinstance(why, _Short) or any(g["backend"] == "mac" for g in granted) or self._our_jobs_there(l.get("job_id")):
            return False, why
        reserve, free = self._alone_reserve(), self.mac["ram_available_gb"]
        if free - (l["ram_gb"] or 0) < reserve:
            return False, "needs %.1f GB, and other programs leave %.1f GB for a job: waiting is unlikely to help, close some of " \
                          "them, ask for less RAM%s" % (l["ram_gb"] or 0, max(0.0, free - reserve), " or lower the headroom"
                                                        if reserve > self.settings()["ram_headroom_gb"] / 5.0 else "")
        if self.mac.get("pressure") != "normal":
            return False, "%s; it starts alone once memory pressure is normal" % why
        if not self._guard_rested():
            return False, "%s; it starts alone %d min after the guard last stopped a job" % (why, ALONE_AFTER_STOP_S / 60)
        return True, "%s; it starts alone if that stays so for %d s" % (why, ALONE_AFTER_S)

    def _alone(self, l, granted, ok, why, asked):
        """After _admit, for the first Mac lease in the queue: grant it all the same? Sets l["alone"]. -> (ok, why).
        asked: its ram_gb before a guess was cut to fit (fit_guess)."""
        l["alone"] = None
        may, words = (False, why) if ok else self._alone_case(l, granted, why)
        if may:
            t = time.monotonic()
            if self._alone_since[0] != l["id"]:
                self._alone_since = (l["id"], t)
            if t - self._alone_since[1] >= ALONE_AFTER_S:
                self._look_again([])
                may, words = self._alone_case(l, granted, why)
                if may:
                    ok, l["alone"] = True, round(self.mac["ram_available_gb"] - (l["ram_gb"] or 0), 2)
                    words = "starts alone: %.1f GB would stay free, under the %g GB headroom" % (
                        l["alone"], self.settings()["ram_headroom_gb"])
        if not may or ok:
            self._alone_since = (None, 0)
        if ok and asked > (l["ram_gb"] or 0) and not any(g["backend"] == "mac" for g in granted):
            # A guess cut to fit next to the headroom. The command will still use what it used before: if there is
            # room for that, the guard must not stop it for going below the headroom.
            rest = self.mac["ram_available_gb"] - asked
            if self._alone_reserve() <= rest < self.settings()["ram_headroom_gb"]:
                l["alone"] = round(rest, 2)
        return ok, words
