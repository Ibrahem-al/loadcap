"""Free disk space: a job waits while the volume it works on, or the one of the home folder, is nearly full.

The number is statvfs' f_bavail (what `df` shows), on purpose. On macOS the Finder also counts space that macOS could clear
(snapshots, caches), and nothing clears it in time for a write: on a small APFS volume with 84 MB marked as purgeable, writing
failed (ENOSPC) when f_bavail had run out, and the 84 MB were still there. GB are counted as everywhere in loadcap and in
`df -h`: 1024^3 bytes.

It is a check before a job starts, not a quota: nothing stops a running job from filling the disk. What a running job asked for
with --disk counts in full until it ends, also when it has written it already: who wrote what can't be seen in the free space.

Nothing here waits for a disk. Each look is in a thread of its own, and the scheduler goes by the last answer. Where there is
none yet, the job waits for it (LOOKS): until the next round, or for a moment in the request that brought it (disk_known in app.py).

A job that waits for this holds up nobody: no job of ours gives the space back by ending, so the queue would stand still, and
one behind it may work on another volume. Only while the first answer is due, those behind it wait with it. Running jobs are
left alone: pausing them would free nothing.
"""
import math
import os
import shutil
import sys
import threading
import time

from ..run_wait import DISK, NEVER, locked as locked_words
from .config import GB, HOME
from .procs import now

LOOK_S = 2.0            # a volume is looked at at most this often, except after a reservation ends...
FRESH_S = 10.0          # ...an answer that is no older than this counts while the next one is on its way (the scheduler comes every 2 s)...
PATIENCE_S = 0.5        # ...and a job waits for one no longer than this: a network drive that is gone answers after minutes, or never
FOLDER_DAYS, FOLDERS = 30, 100      # `loadcap disk` looks where jobs ran in this time
OLD_S = 30.0            # a volume that doesn't answer is judged by its last answer, until that is this old
LOOKS = "looking how much disk space is free"       # disk_look's answer while there is none, and the reason to wait for it


# ----------------------------------------------------------------------------------------- one volume
def mount_of(path, dev):
    """The folder where the volume of `path` begins, for people."""
    if sys.platform == "darwin":
        try:            # (/Users and /private are on a volume of their own there; everybody calls it /)
            if os.stat("/System/Volumes/Data").st_dev == dev:
                return "/"
        except OSError:
            pass
    path = os.path.realpath(path)
    while os.path.dirname(path) != path:
        try:
            if os.stat(os.path.dirname(path)).st_dev != dev:
                break
        except OSError:
            break
        path = os.path.dirname(path)
    return path


def measure(path):
    """-> {dev, mount, free, total} in GB; {} when there is nothing to keep free (read-only: no job writes there; or no
    real volume, such as /proc). OSError when it can't be read."""
    dev = os.stat(path).st_dev
    if os.name == "nt":
        u = shutil.disk_usage(path)
        total, free = u.total, u.free
    else:
        v = os.statvfs(path)
        if v.f_flag & os.ST_RDONLY:
            return {}
        total, free = v.f_blocks * v.f_frsize, v.f_bavail * v.f_frsize
    return {"dev": dev, "mount": mount_of(path, dev), "free": free / GB, "total": total / GB} if total > 0 else {}


def size(gb, down=False):
    """down: for what is free, so that it never reads as enough when it isn't."""
    cut = math.floor if down else round
    return "%g GB" % (cut(gb * 10) / 10.0) if gb >= 1 else "%d MB" % cut(gb * 1024)


# ----------------------------------------------------------------------------------------- the reason to wait
def why_not(core, l, granted, look=None):
    """Why the local lease `l` must wait for disk space, or None. A volume that can't be measured never holds a job up for
    the setting; a job that asked for space itself (--disk) waits, and says so. look: instead of core.disk_look."""
    look = look or core.disk_look
    keep, ask = core.settings()["keep_disk_gb"], l.get("disk_gb") or 0
    if not keep and not ask:
        return None
    own = _folder(core, l)
    if ask and own == "":
        return "%s: the path of its folder is too long to look at its volume; start it from another folder, or without --disk" % DISK
    folder = own or HOME
    here, home = look(folder), look(HOME)
    asked = [(g["disk_gb"], _reserved_on(core, g, look)) for g in granted
             if g.get("disk_gb") and g["backend"] == "mac"] if ask else []
    if LOOKS in [here, home] + [at for _, at in asked]:
        return LOOKS
    if ask and here is None:
        return "%s: the free space of the volume of %s can't be read" % (DISK, folder if len(folder) < 100 else folder[:60] + "..." + folder[-30:])
    here = here or home or {}           # (nothing is written on a read-only volume)
    for v in (here, home or {}):
        if not v or (v is not here and v["dev"] == here["dev"]):
            continue
        need, words, mine = keep, [], ask if v is here else 0
        if mine:
            others = sum(gb for gb, at in asked if (at or home or {}).get("dev") == v["dev"])
            need += ask + others
            words = ["needs %s" % size(ask)] + (["%s asked for by running jobs" % size(others)] if others else [])
        if mine + keep > v["total"]:
            # (more than the whole volume: keeping less free wouldn't help, so that isn't named)
            return "%s: %s, but %s has %s in all: %s" % (DISK, " and ".join(
                (["asked for %s" % size(ask)] if mine else []) + (["%s kept free" % size(keep)] if keep and mine <= v["total"] else [])),
                v["mount"], size(v["total"], down=True), NEVER)
        if v["free"] < need:
            words += ["%s kept free" % size(keep)] if keep else []
            return "%s: %s free on %s, %s" % (DISK, size(v["free"], down=True), v["mount"], ", ".join(words))
    return None


def _folder(core, l):
    """The folder the job works in. None: not known. "": too long (clean_cwd)."""
    j = core.job(l["job_id"], must=False) if l.get("job_id") else None
    return j["cwd"] if j else None


def _reserved_on(core, l, look):
    """A running job's folder may disappear. Its last known device still tells us where to count its reservation."""
    path = _folder(core, l) or HOME
    at = look(path)
    if at is None and path in core._disks:
        dev = core._disks[path]["good"].get("reserved_dev")
        if dev is not None:
            return {"dev": dev}
    return at


class DiskMixin(object):
    def disk_released(self, l):
        """The reservation no longer counts, but the last write may be newer than the last look. Look again when needed,
        also for other folders on the same volume. A thread still looking writes into the old dict, which we leave to it."""
        def device(hit):
            return hit["good"].get("v", (None, {}))[1].get("dev") if hit else None

        dev = device(self._disks.get(_folder(self, l) or HOME))
        for hit in self._disks.values():
            if dev is None or device(hit) in (None, dev):
                hit["good"] = {"reserved_dev": hit["good"].get("reserved_dev")}

    def disk_look(self, path, fresh=FRESH_S):
        """measure(path), None when that isn't possible (now), or LOOKS: ask again in a moment. Looks from a thread of its own and
        never waits for it: this runs on the event loop, and a drive that is slow or gone would stop everything. fresh: how old
        the last answer may be while the next one is due."""
        t, hit = time.monotonic(), self._disks.get(path)
        if hit is None or (not hit["thread"].is_alive() and ("ended" not in hit["good"] or t - hit["at"] >= LOOK_S)):
            hit = self._disk_measure(path, t, hit)
        if hit["thread"].is_alive() and t - hit["at"] < PATIENCE_S and t - hit["good"].get("ended", -fresh) >= fresh:
            return LOOKS
        when, v = hit["good"].get("v", (None, None))
        if when is None or time.monotonic() - when >= OLD_S:        # (it is only slow until then)
            v = None
        if v is None and not hit["said"]:
            self.event("The free disk space of %s can't be read (%s): only jobs with --disk wait for it there" % (
                path, hit["error"].get("v") or "no answer"), level="warn", private=True)
        hit["said"] = v is None
        return v

    def _disk_measure(self, path, t, old):
        """good: the last answer and when it came, whichever of the attempts got it, and when the last attempt ended. One that fails
        changes nothing about the answer. error: why the last one that ended failed."""
        good, error = (old["good"], old["error"]) if old else ({}, {})

        def look():
            try:
                v = measure(path)
                good["reserved_dev"] = v.get("dev")     # (only the device counts for a running job, even after the reading expires)
                good["v"] = (time.monotonic(), v)
                error.clear()
            except (OSError, ValueError) as e:
                error["v"] = getattr(e, "strerror", None) or str(e)
            good["ended"] = time.monotonic()
        th = threading.Thread(target=look, daemon=True)
        if len(self._disks) >= 200:         # (folders of jobs that are long over)
            self._disks = {p: h for p, h in self._disks.items() if h["thread"].is_alive() or t - h["at"] < 60}
        th.start()
        self._disks[path] = {"at": t, "thread": th, "good": good, "error": error, "said": bool(old and old["said"])}
        return self._disks[path]

    def disk_looking(self, b):
        """Does a request for a lease (or a question about one) with these fields need an answer that is still on its way? For
        disk_known in app.py. Each drive takes no longer than PATIENCE_S. (An answer from before the last command wrote its files
        is not good enough here: nobody looks while nobody waits.)"""
        if (b.get("backend") or "mac") != "mac" or not (b.get("disk_gb") or self.settings()["keep_disk_gb"]):
            return False
        row = {"job_id": b.get("job_id") if isinstance(b.get("job_id"), str) else None, "disk_gb": 1 if b.get("disk_gb") else 0}
        return why_not(self, row, self.db.q("SELECT * FROM leases WHERE status='granted'"),
                       lambda path: self.disk_look(path, LOOK_S)) == LOOKS

    def disk_free(self):
        """GB free on the volume of the home folder, for the settings of the dashboard, or None: not known (yet)."""
        v = self.disk_look(HOME)
        return math.floor(v["free"] * 10) / 10.0 if isinstance(v, dict) and v else None

    def disk_warn(self, l, why):
        """Lease `l` waits for disk space from now on. The user is told: only they can do something about it. (Private: it names
        a volume and quotes a setting.)"""
        if not (l["reason"] or "").startswith(DISK):
            j = self.job(l["job_id"], must=False)
            self.event("%s is %s" % ("'%s'" % j["label"] if j else "A job", why), level="warn", session_id=l["session_id"],
                       private=True, job_id=l["job_id"])

    def disk_full(self):
        """The folder that nothing can be written to at the moment, because its disk is full (db.DB), or None."""
        return os.path.dirname(self.db.path) if self.db.in_memory and not self.db.locked else None

    def database_locked(self):
        """The database, while another program has locked it (db.DB), or None."""
        return self.db.path if self.db.in_memory and self.db.locked else None

    def memory_tick(self, try_disk=False):
        if try_disk:
            self.db.back_to_disk()
        full, locked = self.disk_full(), self.database_locked()
        if bool(full or locked) != self._memory_said:
            self._memory_said = bool(full or locked)
            if locked:
                self.event(locked_words(locked), level="warn", private=True)
                return
            self.event("The disk with %s is full: loadcap goes on in memory. Free some space, or what changes now is lost when it stops"
                       % full if full else "loadcap can write to its folder again: everything is stored", level="warn" if full else "info",
                       private=True)

    def disk_view(self):
        """GET /disk: what `loadcap disk` needs to know. The command measures by itself, so nothing here waits for a disk."""
        rows = self.db.q("SELECT cwd, MAX(COALESCE(ended_at, updated_at, created_at)) AS last_at, "
                         "MAX(state != 'finished') AS running FROM jobs WHERE backend='mac' AND COALESCE(cwd,'') != '' "
                         "GROUP BY cwd HAVING last_at > ? OR running ORDER BY running DESC, last_at DESC LIMIT ?",
                         (now() - FOLDER_DAYS * 86400.0, FOLDERS))
        return {"keep_disk_gb": self.settings()["keep_disk_gb"], "days": FOLDER_DAYS,
                "folders": [{"path": r["cwd"], "last_at": r["last_at"], "running": bool(r["running"])} for r in rows]}
