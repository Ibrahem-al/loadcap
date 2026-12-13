"""Sleep and wake: checkpoint and pause Mac jobs before sleep, resume what sleep paused."""
import time

from .procs import now
from .snapshot import _PUB_J


class SleepMixin(object):
    """Sleep and wake: checkpoint and pause Mac jobs before sleep, resume what sleep paused."""

    # ------------------------------------------------------------------ sleep / wake
    def on_sleep(self):
        self.heat_release_all("the Mac is going to sleep")     # nothing sleeps stopped, and jobs save at full speed
        if not self.mac_awake:
            return []
        self.mac_awake = False
        self.drains_ok = 0
        self._asleep_mono = time.monotonic()
        waiting = []
        for j in self.active_jobs(cloud=False):
            if j["state"] in ("running", "resuming"):
                self.request_pause(j["id"], "sleep")
                waiting.append(j["id"])
        if self.settings()["pause_cloud_on_sleep"]:
            for j in self.active_jobs(cloud=True):
                if j["state"] in ("running", "resuming"):
                    self.request_pause(j["id"], "sleep")
        for j in self.active_jobs(cloud=True):
            if j["needs_mac"] or self.settings()["pause_cloud_on_sleep"]:
                self.relay_dirty.add(j["id"])
        # (the line that may be published counts publishable jobs only; the total goes into a private line)
        shown = len(self._publishable(waiting))
        self.event("Mac is going to sleep: paused %d Mac job(s)" % shown)
        if shown != len(waiting):
            self.event("Mac is going to sleep: paused %d Mac job(s) in all, %d of them private" % (len(waiting), len(waiting) - shown),
                       private=True)
        return waiting

    def _publishable(self, job_ids):
        """Those of the jobs that the public snapshot would show (not private themselves or through
        their session or tab, see _PUB_J)."""
        pub = {r["id"] for r in self.db.q(_PUB_J)}
        return [i for i in job_ids if i in pub]

    def finish_sleep(self, waiting):
        for jid in waiting:
            j = self.job(jid, must=False)
            if j and j["state"] == "pausing":
                self._job_update(j, {"state": "paused", "paused_at": now()},
                                 "'%s' marked paused for sleep (it had not confirmed its checkpoint yet)" % j["label"])

    def check_awake(self):
        """Self-heal for a missed wake notification. Called from the 2 s loop: the monotonic clock
        stands still while the Mac sleeps, so 60 s of it with mac_awake still false means the Mac has
        been up and running that long (or never went to sleep after all). Run the wake path."""
        if not self.mac_awake and time.monotonic() - self._asleep_mono > 60:
            self.on_wake("no wake notification, but the Mac has been awake for a minute")

    def on_wake(self, why="wake"):
        self.last_wake_at = now()
        self.db.kv_set("last_wake_at", self.last_wake_at)
        was_asleep = not self.mac_awake
        self.mac_awake = True
        self.drains_ok = 0              # what the cloud jobs sent meanwhile has yet to be fetched
        self.fans = None                # a reading from before the sleep says nothing now; the fan limit's clocks start again
        self._heat.update(above=None, below=None, atlimit=None, nodata=None, suspended=False, stepped=now(), paused_at=now(),
                          resumed=now())
        # a job the guard is waiting for (or force-stopping) had no time to react while the Mac slept:
        # its waits, which are wall-clock times, start again
        for r in self._stops.values():
            r["asked_at"] = now()
            if r["at"] is not None:
                r["at"] = now()
        woken = []
        for j in self.db.q("SELECT id FROM jobs WHERE state IN ('paused','pausing') AND reason='sleep'"):
            self.request_resume(j["id"], actor="Mac woke up")
            woken.append(j["id"])
        n = len(woken)
        for j in self.active_jobs(cloud=True):
            self.relay_dirty.add(j["id"])
        if was_asleep or n:
            shown = len(self._publishable(woken))
            self.event("Mac woke up (%s): resumed %d sleep-paused job(s); user-paused jobs stay paused" % (why, shown))
            if shown != n:
                self.event("Mac woke up (%s): resumed %d sleep-paused job(s) in all, %d of them private" % (why, n, n - shown),
                           private=True)
        self.changed()
        return n
