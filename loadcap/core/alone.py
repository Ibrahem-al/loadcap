"""A job that fits in the free memory, but not next to the RAM headroom, on a machine where nothing of ours runs.

Waiting cannot help it: no job of ours will end and make room. So the first lease in the queue starts below the
headroom when that has been so for ALONE_AFTER_S, and it is remembered on the lease (leases.alone) what is expected
to stay free. Until the headroom is there again nothing else is let in (the ordinary rule sees to that), and the guard
trips at half of what was expected to stay free (GuardMixin._ram_line) instead of stopping the job for being there.
"""
import math
import time

from .config import ALONE_AFTER_S, ALONE_AFTER_STOP_S, default_ram_headroom_gb
from .learned import _down, _under
from .procs import now
from .validate import _Short

GUARD_ACTIVE = "swap/RAM guard is active"      # how the reason to wait for the guard begins (_admit_mac)


def why_not(core, l, granted):
    """Why the local lease `l` can't start although no job of ours runs, or None. (One of order.HOLDS: other programs hold the
    memory, perhaps for hours, and the end of no job of ours changes that, so the next one that fits may go. While that one runs,
    `l` holds up the others again.) A guess is cut to what is free first, but not to less than fit_guess allows. Raised memory
    pressure counts only when none of ours has run for a while: a job that has just ended may have raised it, and with one short
    job after the other `l` would never see it normal."""
    if core.guard["status"] == "tripped" or any(g["backend"] == "mac" for g in granted):
        return None
    if l.get("guessed"):
        l = dict(l)
        core.fit_guess(l, granted)
    head, ram, free = core.settings()["ram_headroom_gb"], l["ram_gb"] or 0, core.mac["ram_available_gb"]
    if not _under(free - ram, head):
        return None
    ram = core._still_needs_gb(l)
    if core.ram_now is not None:        # (in the last sample is still what a job held that has just ended)
        free = max(free, core.ram_now()["ram_available_gb"])
    short = _Short("would leave %.1f GB free, under the %g GB headroom" % (max(0.0, _down(free - ram)), head))
    may, why = core._alone_case(l, granted, short, free)
    if may or why == short or not _under(free - ram, head):
        return None
    raised = free - ram >= core._alone_reserve() and core.mac.get("pressure") != "normal"
    return None if raised and core._just_ended() else why


class AloneMixin(object):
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

    def _just_ended(self):
        """Did a job of ours on this machine give back its lease in the last ALONE_AFTER_S?"""
        last = self.db.one("SELECT MAX(released_at) AS at FROM leases WHERE backend='mac' AND status='released' AND granted_at IS NOT NULL")["at"]
        return last is not None and 0 <= now() - last < ALONE_AFTER_S

    def _guard_rested(self):
        """The guard has not had to stop a job lately."""
        return now() - self._guard_stopped_at >= ALONE_AFTER_STOP_S

    def _alone_case(self, l, granted, why, free=None):
        """What becomes of a Mac lease that is not granted for the reason `why`. -> (may it start alone, the words)."""
        # (the guard is active for free RAM that only other programs hold: what this job needs of it says more, and stays the same line)
        guarded = self._guard_ram and why.startswith(GUARD_ACTIVE)
        if not (guarded or isinstance(why, _Short)) or any(g["backend"] == "mac" for g in granted) or self._our_jobs_there(l.get("job_id")):
            return False, why
        reserve, free = self._alone_reserve(), self.mac["ram_available_gb"] if free is None else free
        needs = self._still_needs_gb(l)
        at_hand = needs < (l["ram_gb"] or 0)        # (its Gradle daemon is what the guard has tripped for, and no time changes that)
        if free - needs < reserve:
            held = self._daemon_gb(l)
            return False, "needs %.1f GB, and other programs leave %.1f GB for a job: waiting is unlikely to help. Close some of " \
                          "them%s%s (an agent asks its user first), or ask for less RAM if the command needs less" % (
                              needs, _down(max(0.0, free - reserve)),
                              ", such as the idle Gradle daemon with its %.1f GB: `gradlew --stop` while no build runs" % held if held else "",
                              " or lower the headroom" if reserve > self.settings()["ram_headroom_gb"] / 5.0 else "")
        if guarded and not at_hand:
            return False, why
        if self.mac.get("pressure") != "normal":
            return False, "%s; it starts alone once memory pressure is normal" % why
        if not self._guard_rested():
            left = self._guard_stopped_at + ALONE_AFTER_STOP_S - now()
            return False, "%s; it starts alone in about %d min, as the guard stopped a job lately" % (why, math.ceil(left / 60))
        return True, "%s; it starts alone if that stays so for %d s" % (why, 0 if at_hand else ALONE_AFTER_S)

    def _alone(self, l, granted, ok, why, asked):
        """After _admit, for the first Mac lease in the queue: grant it all the same? Sets l["alone"]. -> (ok, why).
        asked: its ram_gb before a guess was cut to fit (fit_guess)."""
        l["alone"] = None
        may, words = (False, why) if ok else self._alone_case(l, granted, why)
        if may:
            t = time.monotonic()
            if self._alone_since[0] != l["id"]:
                self._alone_since = (l["id"], t)
            if t - self._alone_since[1] >= ALONE_AFTER_S or self._still_needs_gb(l) < (l["ram_gb"] or 0):
                self._look_again([])
                may, words = self._alone_case(l, granted, why)
                if may:
                    ok, l["alone"] = True, round(self.mac["ram_available_gb"] - self._still_needs_gb(l), 2)
                    words = "starts alone: %.1f GB would stay free, under the %g GB headroom" % (
                        l["alone"], self.settings()["ram_headroom_gb"])
        if not may or ok:
            self._alone_since = (None, 0)
        if ok and asked > (l["ram_gb"] or 0) and not any(g["backend"] == "mac" for g in granted):
            # A guess cut to fit next to the headroom. The command may still use all that was guessed: for going below the headroom
            # the guard must not stop it, or it would be stopped again in every run. Only when it is known to need more than there
            # is, the ordinary line counts.
            free, reserve = self.mac["ram_available_gb"], self._alone_reserve()
            rest = free - asked
            if rest < self.settings()["ram_headroom_gb"] and max(rest, free - self.used_before(l["job_id"])[0]) >= reserve:
                l["alone"] = round(max(reserve, rest), 2)
        return ok, words
