"""Core's foundation: the database handle, in-memory state, settings, events and the outbox."""
import re
import socket
import threading
import time

from .. import sysmon, system
from ..run_endings import DIRECT_ORPHAN, DIRECT_REASON
from .config import (ALLOW_PEER, DEFAULT_SETTINGS, EXTERNAL_CAP_PATH, default_ram_headroom_gb, FAN_PRESETS, HEAT_LIMIT_OVER_MIN_RPM,
    INT_SETTINGS, ISOLATED, LOCAL_SETTINGS, LOG, REMOVED_SETTINGS, API_LOCKED_SETTINGS)
from .procs import now
from .validate import (ApiError, fnum, src, text)


class CoreBase(object):
    """State shared by every part of Core (see core/__init__.py)."""


    def __init__(self, db):
        self.db = db
        self.started_at = now()
        self.dirty = True              # state changed -> SSE broadcast
        self.relay_dirty = set()       # cloud job ids whose control doc must be pushed
        self.mac_awake = True
        self._asleep_mono = time.monotonic()    # when mac_awake last became false (see check_awake)
        self.last_wake_at = db.kv_get("last_wake_at", 0) or 0
        self.mac = sysmon.sample()
        self.guard = {"mode": "growth", "status": "ok", "reason": "", "swap_baseline_mb": None,
                      "headroom_gb": default_ram_headroom_gb(self.mac.get("ram_total_gb")), "free_gb": None, "last_action": "", "last_action_at": None}
        self._target = None            # the job the current trip waits for (see _guard_target)
        self._guard_asked = set()      # jobs already asked to stop during the current trip
        # The guard's stop requests, one record per job (see _stop_open): job id -> {gen, asked_at,
        # stage: asked|term|kill|coop, at, kind: group|pid|None, pid, started, prev}
        self._stops = {}
        self._stops_restored = False   # the guard's requests from before a restart are open again (_stops_restore)
        # Signal authority lives in this process's memory; a database row alone gives none. On start,
        # _adopt_running_jobs (jobs.py) re-adopts only the process groups and client pids on record that are
        # still alive with the same pid and creation time (also when the database is a copy). Kept here: the
        # process groups this coordinator started or adopted (job id -> {pgid, started, child}; an adopted
        # one has no child), and the pids client.py reported about itself (job id -> (pid, started)).
        self.groups = {}
        self._self_pids = {}
        self._owed = True              # look for kept Resumes (jobs.resume_owed) once the guard is not tripped
        self._relaunch_why = {}        # job id -> why its relaunch is waiting (one event per reason)
        self._relaunching = False      # relaunch_tick is running (it calls schedule, which calls it)
        self._housekept_at = 0         # last housekeeping run (at most one per HOUSEKEEPING_EVERY_S)
        self._guard_bad = 0            # consecutive samples that call for a trip
        self._guard_good = 0           # consecutive samples with enough RAM margin to end a RAM trip
        self._guard_ram = False        # the current trip was (also) about free RAM
        self._short_since = None       # since when RAM has been short with no job of ours there (monotonic)
        self._alone_since = (None, 0)  # (the queued lease that could start alone, since when (monotonic)): alone.py
        self.guard_trip_samples = 2    # trip only after this many bad samples in a row
        self.guard_clear_samples = 3   # a RAM trip ends after this many samples with...
        self.guard_clear_margin_gb = 1.0   # ...free RAM >= headroom + this margin
        self.pending_kaggle = set()    # Kaggle jobs waiting for `kaggle kernels push` (see app.kaggle_dispatch)
        self.ram_now = None            # reads the free RAM (app.py sets it to sysmon.ram): the last sample is up to 2 s old
        self._rss = {}                 # job id -> (when, GB, GB of the biggest one): memory of its processes, measured at most every 5 s
        # Relay drains (check_silent). _drains_ok: complete passes in a row that worked, since the last wake.
        # _drain_seen: per cloud job, when the last two of those passes that covered the job ended: a job is
        # silent only if both came after its last report and the newer one is recent.
        self._drain_seen = {}
        self._drains_ok = 0
        # Jobs of a `loadcap run` whose process had ended when this coordinator started, so nobody saw how; and when
        # the process of others was first missed (check_jobs).
        self._ended_away, self._missed = set(), {}
        self._waiters_gone = set()     # jobs whose `loadcap run` was found gone at the last look (_reap_waiters)
        self._learning = {}            # job id -> what its run has shown so far (learned.py)
        # Jobs of a `loadcap run` in an agent's sandbox: job id -> when its process was first missed (0: not yet).
        # How such a command ended is known a moment later than that it did (sandbox_queue.py, check_jobs).
        self.sandbox_jobs = {}
        self._guess_head = (None, 0)   # (the queued lease with a guessed size that is looked at first, since when)
        self.rdb = db.reader()         # read-only connection for build_state / public_snapshot (worker thread)
        self._metric_cache = {}        # (run, name) -> series; kept up to date incrementally (local state only)
        self._metric_seen = 0          # highest metrics.id already folded into the cache
        self._metric_lock = threading.Lock()
        self._lit = None               # (regex, {lowercased literal: replacement}) for scrub()
        self.secrets = set()           # more strings that never leave the Mac as they are (see scrub_literals)
        self._flag_last = {}
        self.publish = db.kv_get("publish_status", None) or {
            "last_at": None, "last_ok": None, "last_error": "", "last_hash": ""}
        self.hostname = socket.gethostname()
        self._settings = None
        for k in REMOVED_SETTINGS:      # a value saved by an older version must not linger (nothing reads it any more)
            old = db.one("SELECT value FROM settings WHERE key=?", (k,))
            if old is not None:
                db.x("DELETE FROM settings WHERE key=?", (k,))
                LOG.info("removed the stored setting %s (%s)", k, REMOVED_SETTINGS[k])
        # Events with a lower id were written before events carried a job id (set once, from the data:
        # the first event that has one, or everything there is when none has). See public_snapshot.
        if db.kv_get("legacy_events_before", None) is None:
            first = db.one("SELECT MIN(id) AS a, (SELECT MAX(id) FROM events) AS z FROM events WHERE job_id IS NOT NULL")
            db.kv_set("legacy_events_before", first["a"] if first["a"] is not None else (first["z"] or 0) + 1)
        self.legacy_events_before = db.kv_get("legacy_events_before", 0) or 0
        # The same line as a time, for records without such an id (panels, baselines, flags): when the
        # first record that names its owner was written. Set once, from the data: the first event with a
        # job id (or the first one after the line above), the first baseline or panel with a session;
        # if there is none of these yet, everything there is now is older.
        if db.kv_get("legacy_rows_before", None) is None:
            first = [db.one("SELECT MIN(created_at) AS t FROM events WHERE id >= ?", (self.legacy_events_before,))["t"],
                     db.one("SELECT MIN(created_at) AS t FROM baselines WHERE COALESCE(session_id,'') != ''")["t"],
                     db.one("SELECT MIN(updated_at) AS t FROM panels WHERE COALESCE(session_id,'') != ''")["t"]]
            db.kv_set("legacy_rows_before", min([t for t in first if t] or [now()]))
        self.legacy_rows_before = db.kv_get("legacy_rows_before", 0) or 0
        # Databases from older versions. Metric rows with a lower id were written while a batch could lose its owner and its
        # "private" on the way in: one that names no owner at all is withheld while anything is private.
        # Events with a lower id may quote a capacity report or reservation that was private (a relaunch
        # waiting for its lease). Both lines are drawn once, at what is there when this version first starts.
        for key, table in (("legacy_metrics_before", "metrics"), ("quoted_events_before", "events")):
            if db.kv_get(key, None) is None:
                db.kv_set(key, (db.one("SELECT MAX(id) AS m FROM %s" % table)["m"] or 0) + 1)
        self.legacy_metrics_before = int(db.kv_get("legacy_metrics_before", 0) or 0)
        self.quoted_events_before = int(db.kv_get("quoted_events_before", 0) or 0)
        # The visibility boundary (older databases): health, plan, facts, recaps and metrics from before it were written
        # by a version that could drop the "private" of the envelope they came in, also under a public owner.
        # Nothing in the rows says which ones were meant to be private, so all of them are withheld from the
        # public snapshot until the user says otherwise (settings: publish_pre_2026_11_30). Drawn once, when
        # this version first starts: a time for what a tab holds, an id for recaps and metric rows.
        if not isinstance(db.kv_get("visibility_boundary", None), dict):
            db.kv_set("visibility_boundary", {
                "at": now(), "metrics": (db.one("SELECT MAX(id) AS m FROM metrics")["m"] or 0) + 1,
                "recaps": (db.one("SELECT MAX(id) AS m FROM recaps")["m"] or 0) + 1})
        vb = db.kv_get("visibility_boundary", None) or {}
        self.boundary = {"at": fnum(vb.get("at"), 0) or 0, "metrics": int(fnum(vb.get("metrics"), 0) or 0),
                         "recaps": int(fnum(vb.get("recaps"), 0) or 0)}
        self.children = {}             # pid -> Popen for Mac jobs this coordinator relaunched
        self._doc_step = {}            # cloud job id -> (step, when) its control doc was last refreshed for its step
        # the fan limit (heat_tick). All of it lives in memory, and none of it is ever published.
        # the last reading of the fan monitor: {at, fans: [{rpm, min, max}], thermal, ok}. ok False: the monitor
        # said that it could not read the fans (or sent none from a Mac known to have some): no reading.
        self.fans = None
        # the fans' own minimum speed (the highest of their minimums), from the readings; kept in kv, so that a
        # custom limit can be checked against it before the first reading after a start. None: not known.
        self.fan_min = fnum(db.kv_get("fan_min_rpm", None))
        self.heat = {"limit_rpm": self.fan_limit_rpm(), "status": "ok", "level": 0, "since": None, "action": ""}
        # above/below: since when every reading has been over the limit / under the limit minus the margin;
        # paused: jobs paused for heat exist (None: not looked yet, they are found in the database)
        # atlimit: since when every reading has been at or under the limit; nodata: since when there has been
        # no usable reading; suspended: the limit was given up on for that (said once per outage)
        self._heat = {"above": None, "below": None, "atlimit": None, "stepped": 0, "level5": None, "paused_at": 0,
                      "resumed": 0, "nodata": None, "suspended": False, "paused": None}
        # jobs being slowed: job id -> {kind, pid, started (what may be signalled, see _authority), bg:
        # [(pid, start time)] moved to background priority, duty: stopped and continued in slices,
        # stopped: was ever in a slice plan, tty: has a terminal (never stopped), nobg: taskpolicy failed}
        # ...peer_after: the peer throttler's answer it was first seen after (it is sliced only once a newer one has come),
        # was_bg: [(pid, start time)] that were at background priority before us (never undone by us)
        self._throttled = {}
        self.throttle_plan = None      # (share of a slice to run, ((kind, pid, started), ...)) for throttle_cycle, or None
        # The plan, and every SIGSTOP and SIGCONT, under one lock: the slicing thread looks at the plan again
        # under it right before each SIGSTOP, so a job that was released is never stopped again.
        self._throttle_lock = threading.RLock()
        # (kind, pid) -> start time: what this coordinator has stopped and not continued yet. Only these get SIGCONT,
        # and an entry stays until its SIGCONT has gone out or the process has verifiably exited (a failed SIGCONT
        # is tried again with every tick, see _continue_leftovers). The watchdog is told of every entry (_wd_note).
        self._stopped_now = {}
        # A process group that we have stopped -> what its processes had started outside it by then (_continue_strays)
        self._outside = {}
        # Another throttler on this machine, which must not be fought. peer_pgids: process groups the peer
        # throttler controls (PEER_PIDS_CMD); peer_seq: answers it has given so far; peer_on: this instance asks
        # it at all (a test instance does not); peer_wanted: a job was seen for the first time and waits for a
        # fresh answer (app.py asks at once).
        self.peer_pgids = frozenset()
        self.peer_seq = 0
        # when the peer throttler last answered (wall clock), and whether the last time it was asked it did not: slicing is
        # suspended while the answer is older than PEER_STALE_S or the last refresh failed (_peer_fresh)
        self.peer_at = None
        self.peer_failed = False
        self.peer_on = ALLOW_PEER
        self.peer_wanted = False
        self.heat_live = False         # the real coordinator (app.py sets it): keep a watchdog for what is slowed
        self._wd = self._wd_sig = None
        self._lease_local = {}         # queued or refused lease id -> its reason quotes a local setting (never public)
        # Direct CPU-% cap controller (cpu_cap_tick). Local state only; never published.
        self.cpu_cap = {"limit_pct": int(self.settings().get("cpu_cap_pct") or 0), "active": False, "duty": 1.0,
                        "total_pct": 0.0, "controlled_pct": 0.0, "uncontrolled_pct": 0.0, "unreachable": False,
                        "action": "", "tier3_bg": 0, "tier3_sliced": 0}
        self._cpu_cap = {"last_over": 0.0, "last_up": 0.0}
        self._rates = {}               # Windows: {group: its CPU limit} (_cap_by_rate)
        # Frozen jobs (Pause on coordinator-owned (non-client) jobs, or 90 s fallback on stuck client.py pausing):
        # jid -> {"kind", "pid", "started", "extra": [(pid, started)], "at": ts}
        self._frozen = {}
        # Tier 3 agent children: (pid, started) -> {"was_bg": bool, "bg": bool, "duty": bool, "hot_since": ts|None}
        self._tier3 = {}
        self._tier3_procs = {}         # pid -> psutil.Process (cached for cpu_percent deltas)
        self._tier3_seen = {}          # pid -> last ts it exceeded TIER3_BG_CPU_PCT
        # Everything that is at background priority because of this coordinator: (pid, started) -> (since when, for whom:
        # ("job", id) or ("tier3", its key)). Also what inherited it: a process started by one of them (_bg_adopt).
        self._bg_mine = {}
        self._bg_old = set()           # pids that were there before any of that (not looked at again with every tick)
        self._bg_groups = {}           # the process groups those were in -> the same, for children whose parent has exited
        self._proc_cpu = {}            # pid -> psutil.Process (cached for Tier 1 cpu_percent deltas)
        self._desc_scan_at = 0.0
        self.external_cap_path = EXTERNAL_CAP_PATH if not ISOLATED else None
        self._adopt_running_jobs()

    @property
    def drains_ok(self):
        return self._drains_ok

    @drains_ok.setter
    def drains_ok(self, n):
        self._drains_ok = n
        if not n:                       # the count starts again: so does the evidence for every job
            self._drain_seen.clear()

    @property
    def _guard_target(self):
        """(job id, when it was asked) for the job the current trip waits for, or None."""
        r = self._stops.get(self._target)
        return (self._target, r["asked_at"]) if r else None

    @_guard_target.setter
    def _guard_target(self, v):
        self._target = v[0] if v else None
        if v and v[0] in self._stops:
            self._stops[v[0]]["asked_at"] = v[1]

    # ------------------------------------------------------------------ helpers
    def changed(self):
        self.dirty = True

    def settings(self):
        if self._settings is None:
            s = dict(DEFAULT_SETTINGS)
            s["backends"] = dict(DEFAULT_SETTINGS["backends"])
            self._headroom_saved = False
            for r in self.db.q("SELECT key, value FROM settings"):
                if r["key"] == "backends" and isinstance(r["value"], dict):
                    s["backends"].update(r["value"])
                elif r["key"] in DEFAULT_SETTINGS:
                    s[r["key"]] = r["value"]
                    self._headroom_saved = self._headroom_saved or r["key"] == "ram_headroom_gb"
            self._settings = s
        if not self._headroom_saved:
            # scaled to the machine as last sampled, unless the user saved a value
            self._settings["ram_headroom_gb"] = default_ram_headroom_gb((getattr(self, "mac", None) or {}).get("ram_total_gb"))
        return self._settings

    def update_settings(self, patch):
        """All or nothing: the whole patch is validated first, then written in one transaction, and
        only then does the cache change (a rejected patch used to leave its first fields committed)."""
        if not isinstance(patch, dict):
            raise ApiError(400, "settings must be an object")
        cur = self.settings()
        new = {}
        for k in patch:
            if k in API_LOCKED_SETTINGS:
                raise ApiError(403, "%s: %s" % (k, API_LOCKED_SETTINGS[k]))
            if k in REMOVED_SETTINGS:
                raise ApiError(400, "%s: %s" % (k, REMOVED_SETTINGS[k]))
        for k, v in patch.items():
            if k not in DEFAULT_SETTINGS:
                continue
            if k == "backends":
                if not isinstance(v, dict):
                    continue
                v = dict(cur["backends"], **{b: bool(x) for b, x in v.items()
                                              if b in ("mac", "colab", "kaggle")})
            elif k == "guard_mode" and v not in ("growth", "strict"):
                raise ApiError(400, "guard_mode must be growth or strict")
            elif k == "guard_mode" and v == "strict" and system.refuse("strict"):
                raise ApiError(400, system.refuse("strict"))
            elif k in ("pause_cloud_on_sleep", "throttle_agent_children", "throttle_agent_duty", "learn_sizes"):
                v = bool(v)
            elif k == "publish_pre_2026_11_30":
                if not isinstance(v, bool):     # (never guessed from "false" or 0: it decides what is published)
                    raise ApiError(400, "publish_pre_2026_11_30 must be true or false")
            elif k == "fan_limit":
                if not isinstance(v, str) or (v not in FAN_PRESETS and v != "custom"):
                    raise ApiError(400, "fan_limit must be quiet, balanced, full or custom")
                if v != "full" and system.refuse("fan"):
                    raise ApiError(400, system.refuse("fan"))
            elif k in INT_SETTINGS:
                lo, hi = INT_SETTINGS[k]
                f = None if isinstance(v, bool) else fnum(v)
                if f is None or f != int(f) or f < lo or (hi is not None and f > hi):
                    raise ApiError(400, "%s must be a whole number %s" % (
                        k, "from %d to %d" % (lo, hi) if hi is not None else "of %d or more" % lo))
                if k == "cpu_cap_pct" and 0 < int(f) < 10:
                    raise ApiError(400, "cpu_cap_pct must be 0 (off) or a whole number from 10 to 95")
                v = int(f)
            elif k == "public_site_url":
                v = str(v or "").strip().rstrip("/")
                # the publish token is sent to this address: https only, so it never travels in clear
                if v and not re.match(r"https://[^\s/?#@]+(?:/[^\s?#]*)?$", v, re.I):
                    raise ApiError(400, "public_site_url must be an https:// address (or empty)")
            elif isinstance(DEFAULT_SETTINGS[k], (int, float)) and not isinstance(DEFAULT_SETTINGS[k], bool):
                v = fnum(v)
                if v is None or v < 0:
                    raise ApiError(400, "%s must be a non-negative number" % k)
            new[k] = v
        if not new:
            return cur
        s = dict(cur, **new)
        rpm = s.get("fan_max_rpm")
        if s["fan_limit"] == "custom" and not (isinstance(rpm, (int, float)) and not isinstance(rpm, bool)
                                               and INT_SETTINGS["fan_max_rpm"][0] <= rpm <= INT_SETTINGS["fan_max_rpm"][1]):
            raise ApiError(400, "fan_limit custom needs fan_max_rpm, a whole number from %d to %d" % INT_SETTINGS["fan_max_rpm"])
        if s["fan_limit"] == "custom" and self.fan_min and ("fan_limit" in new or "fan_max_rpm" in new) and \
                rpm < self.fan_min + HEAT_LIMIT_OVER_MIN_RPM:
            # (the fans never spin slower than their minimum: under a limit this close to it they would count as
            # "over" or "not quiet yet" for good, and jobs would stay slowed or paused)
            raise ApiError(400, "fan_max_rpm %d is too low: the fans never spin slower than %d RPM, and a limit "
                                "under %d RPM (their minimum + %d) could never be met, so jobs would stay slowed or "
                                "paused. Choose %d or more" % (rpm, self.fan_min, self.fan_min + HEAT_LIMIT_OVER_MIN_RPM,
                                                              HEAT_LIMIT_OVER_MIN_RPM, self.fan_min + HEAT_LIMIT_OVER_MIN_RPM))
        self.db.tx([("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, self.db._enc("value", v)))
                    for k, v in new.items()])
        self._settings = s
        self._headroom_saved = self._headroom_saved or "ram_headroom_gb" in new
        if "pause_cloud_on_sleep" in new or "keep_warm_minutes" in new:
            for j in self.active_jobs(cloud=True):
                self.relay_dirty.add(j["id"])
        # (the fan limit and the caps are local matters: their line never reaches the public site)
        for private, keys in ((False, sorted(set(new) - LOCAL_SETTINGS)), (True, sorted(set(new) & LOCAL_SETTINGS))):
            if keys:
                self.event("Settings changed: %s" % ", ".join(keys), source="user", private=private)
        if set(new) & LOCAL_SETTINGS:
            self.heat["limit_rpm"] = self.fan_limit_rpm()
            self.cpu_cap["limit_pct"] = int(s.get("cpu_cap_pct") or 0)
            self.schedule()             # a cap that went up lets a queued lease in; one that went down refuses what can never fit
        self.changed()
        return s

    def _private_owner(self, session_id=None, tab_id=None, job_id=None):
        """True if a record belongs to a private session, tab or job: it must stay off the public site
        even though the record itself was not flagged private."""
        sids, tids = {session_id}, {tab_id}
        if job_id:      # a job is also private through its tab or session (a report may carry only job_id)
            j = self.db.one("SELECT session_id, tab_id, private FROM jobs WHERE id=?", (job_id,))
            if j and j["private"]:
                return True
            if j:
                sids.add(j["session_id"])
                tids.add(j["tab_id"])
        for tid in tids:
            t = self.db.one("SELECT session_id, private FROM tabs WHERE id=?", (tid,)) if tid else None
            if t and t["private"]:
                return True
            if t:
                sids.add(t["session_id"])
        return any(self.db.one("SELECT 1 AS x FROM sessions WHERE id=? AND private=1", (s,)) for s in sids if s)

    def event(self, msg, level="info", source="agent", session_id=None, tab_id=None, private=False, job_id=None,
              inputs_from=None):
        """job_id: the job this event is about, so the event stays private with it (the snapshot checks
        the stored owners again when it is built). inputs_from: the line quotes numbers computed from
        metric rows, the lowest id among them (see METRIC_RULES)."""
        private = bool(private) or self._private_owner(session_id, tab_id, job_id)
        self.db.insert("events", {"session_id": session_id, "tab_id": tab_id, "job_id": job_id, "msg": text(msg, 2000),
                                  "level": level if level in ("info", "warn", "error") else "info",
                                  "source": src(source), "private": private, "created_at": now(),
                                  "inputs_from": inputs_from})
        self.changed()

    def outbox(self, session_id, kind, payload):
        """-> the id of the outbox row, or None when there is no session to tell."""
        if not session_id:
            return None
        return self.db.insert("outbox", {"session_id": session_id, "kind": kind, "payload": payload,
                                         "created_at": now()})

    def session(self, sid, must=True):
        s = self.db.one("SELECT * FROM sessions WHERE id=?", (sid,))
        if s is None and must:
            raise ApiError(404, "unknown session %s" % sid)
        return s

    def tab(self, tid, must=True):
        t = self.db.one("SELECT * FROM tabs WHERE id=?", (tid,))
        if t is None and must:
            raise ApiError(404, "unknown tab %s" % tid)
        return t

    def job(self, jid, must=True):
        j = self.db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        if j is None and must:
            raise ApiError(404, "unknown job %s" % jid)
        return j

    @staticmethod
    def runs_directly(j):
        """Does the command of this job run outside the queue (run_retry.Tidy)? Only its `loadcap run` can end it."""
        return j["state"] == "running" and j["reason"] in (DIRECT_REASON, DIRECT_ORPHAN)

    def active_jobs(self, cloud=None, backend=None):
        """The jobs that are not over and that the coordinator can do something about."""
        rows = [r for r in self.db.q("SELECT * FROM jobs WHERE state != 'finished' ORDER BY created_at") if not self.runs_directly(r)]
        if cloud is True:
            rows = [r for r in rows if r["backend"] in ("colab", "kaggle")]
        elif cloud is False:
            rows = [r for r in rows if r["backend"] == "mac"]
        if backend:
            rows = [r for r in rows if r["backend"] == backend]
        return rows
