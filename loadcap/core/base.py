"""Core's foundation: the database handle, in-memory state, settings, events and the outbox."""
import socket
import threading
import time

from .. import limits_cmd, sysmon, system
from ..run_endings import DIRECT_ORPHAN, DIRECT_REASON
from .config import (ALLOW_PEER, EXTERNAL_CAP_PATH, default_ram_headroom_gb, HEAT_LIMIT_OVER_MIN_RPM, ISOLATED, LOG, NO_JOBS_CAP,
    PEER_PIDS_CMD, REMOVED_SETTINGS, API_LOCKED_SETTINGS)
from . import settings_table
from .procs import jobs_read, keep_boot, now
from . import limits_lock, when
from .settings_table import LOCAL_SETTINGS, SETTINGS
from .validate import (ApiError, fnum, src, text)


# What is taken back of a job whose process has ended: requests for that process, and a relaunch that waited
ENDED = {"exited": 1, "exit_after_save": 0, "stop_after_epoch": 0, "relaunch_wait": 0, "relaunch_lease": None}


class CoreBase(object):
    """State shared by every part of Core (see core/__init__.py)."""

    def __init__(self, db):
        self.db = db
        self.started_at = now()
        keep_boot(db)
        self.dirty = True              # state changed -> SSE broadcast
        self.relay_dirty = set()       # cloud job ids whose control doc must be pushed
        self.mac_awake = True
        self._asleep_mono = time.monotonic()    # when mac_awake last became false (see check_awake)
        self._clocks = None            # (wall, monotonic) at the last clock_tick
        self.last_wake_at = db.kv_get("last_wake_at", 0) or 0
        self.mac = sysmon.sample()
        self.guard = {"mode": "growth", "status": "ok", "reason": "", "swap_baseline_mb": None,
                      "headroom_gb": default_ram_headroom_gb(self.mac.get("ram_total_gb")), "free_gb": None, "last_action": "", "last_action_at": None,
                      "asked": None}      # asked: {job_id, label, why} of the last job this trip asked to stop
        self._target = None            # id of the job the current trip waits for
        self._guard_asked = set()      # jobs already asked to stop during the current trip
        self._guard_stopped_at = 0     # when it last stopped a job (last_action_at: also when it asked one and took that back)
        # The stop requests, one record per job (see _stop_open): job id -> {gen, asked_at,
        # stage: asked|term|kill|coop, at, kind: group|pid|None, pid, started, prev, force_now}
        self._stops = {}
        self._stops_restored = False   # the guard's requests from before a restart are open again (_stops_restore)
        # Signal authority lives in this process's memory; a database row alone gives none (it may be a copy). See
        # _adopt_running_jobs and _authority (jobs.py).
        self.groups = {}               # job id -> {pgid, started, child} of the groups it started or adopted (then: no child)
        self._self_pids = {}           # job id -> (pid, started) that client.py reported about itself
        self._owed = True              # look for kept Resumes (jobs.resume_owed) once the guard is not tripped
        self._relaunch_why = {}        # job id -> why its relaunch is waiting (one event per reason)
        self._relaunching = False      # relaunch_tick is running (it calls schedule, which calls it)
        self._housekept_at = 0         # last housekeeping run (at most one per HOUSEKEEPING_EVERY_S)
        self._guard_bad = 0            # consecutive samples that call for a trip
        self._guard_good = 0           # consecutive samples with enough RAM margin to end a RAM trip
        self._swap_seen = None         # (when (monotonic), swap in MB) with memory not short since then: _swap_settles
        self._guard_ram = False        # the current trip was (also) about free RAM
        self._short_since = None       # since when RAM has been short with no job of ours there (monotonic)
        self._alone_since = (None, 0)  # (the queued lease that could start alone, since when (monotonic)): alone.py
        self.guard_trip_samples = 2    # trip only after this many bad samples in a row
        self.guard_clear_samples = 3   # a RAM trip ends after this many samples with...
        self.guard_clear_margin_gb = 1.0   # ...free RAM >= headroom + this margin (at most a quarter of the headroom)
        self.pending_kaggle = set()    # Kaggle jobs waiting for `kaggle kernels push` (see app.kaggle_dispatch)
        self.ram_now = None            # reads the free RAM (app.py sets it to sysmon.ram): the last sample is up to 2 s old
        self._rss = {}                 # job id -> (when, GB, {pid: bytes}, good for so many s): memory of its processes
        self._drains_ok = 0            # complete relay drains in a row that worked, since the last wake (drain_pass)
        self._drain_seen = {}          # cloud job id -> when the last two of them that covered it ended (_drained_since)
        self._codes = {}               # job id -> exit code of the command that a relaunch started (check_jobs)
        # Jobs of a `loadcap run` whose process had ended when this coordinator started, so nobody saw how; and when
        # the process of others was first missed (check_jobs).
        self._ended_away, self._missed = set(), {}
        self._waiters_gone = set()     # jobs whose `loadcap run` was found gone at the last look (_reap_waiters)
        self._killed = {}              # job id -> since when its `loadcap run` and all of its command are gone (killed_tick)
        # unwaited.py: job id -> why nobody waits for it; the same at the last look; job id -> the agent that started it
        self.unwaited, self._unwaited_seen, self._starters = {}, {}, {}
        self._learning = {}            # job id -> what its run has shown so far (learned.py)
        self._use, self._use_others = {}, []    # real_use.py: job id -> its last readings; [(when, cores other programs used, cores in use)]
        self._others_known = None      # ...(when, the averages of the two), the last time that they were known: calm.py
        # over_use.py: job id -> (its session, what was said about its memory); job id -> (its processes at the last _count_once,
        # {pid: bytes}, and what it held then, surely and at most, in GB, until when no other count is made, by perf_counter, and
        # was it made in advance, when); the most memory that was left (GB) while the guard found only jobs not worth asking
        self._over_said, self._once, self._left_most = {}, {}, None
        # Jobs of a `loadcap run` in an agent's sandbox: job id -> when its process was first missed (0: not yet).
        # How such a command ended is known a moment later than that it did (sandbox_queue.py, check_jobs).
        self.sandbox_jobs = {}
        self._held = set()             # queued leases that hold up nobody (order.held_back, when.only_a_rule)
        self._aside = set()            # queued leases that wait for something else than room or a slot (order.held_back)
        self._by_age = set()           # jobs held by Pause, disk space or a rule they exceed even on their own
        self._slot_line = {}           # ...and the same for all that the current round has passed so far
        self._before = {}              # queued lease with slots -> {slot: (how many before it wait for it, the first)} (slots.py)
        self._guess_first = {}         # queued lease with a guessed size -> since when nobody in front of it holds it up
        self._disks = {}               # folder -> what is known of its volume (disk.py)
        self.home_free = None          # GB free on the home folder's volume, while a dashboard is open (app.py)
        self._rdb = db.reader()        # read-only connection to the file (rdb)
        self._memory_said = False      # was it said that the disk is full (disk.memory_tick)?
        self._metric_cache = {}        # (run, name) -> series; kept up to date incrementally (local state only)
        self._metric_seen = 0          # highest metrics.id already folded into the cache
        self._metric_lock = threading.Lock()
        self._lit = None               # (regex, {lowercased literal: replacement}) for scrub()
        self.secrets = set()           # more strings that never leave the Mac as they are (see scrub_literals)
        self._flag_last = {}
        self.publish = db.kv_get("publish_status", None) or {
            "last_at": None, "last_ok": None, "last_error": ""}
        self.hostname = socket.gethostname()
        self._settings = None
        self.situation = when.Situation()       # what the rules by situation go by (when.py)
        self._settings_wrong = []      # stored values that count as the default, as they were logged
        for k in REMOVED_SETTINGS:      # a value saved by an older version must not linger (nothing reads it any more)
            old = db.one("SELECT value FROM settings WHERE key=?", (k,))
            if old is not None:
                db.x("DELETE FROM settings WHERE key=?", (k,))
                LOG.info("removed the stored setting %s (%s)", k, REMOVED_SETTINGS[k])
        self._draw_boundaries(db)
        self._leases_answer = None     # the last answer to GET /leases (waiting.py)
        self.paused, self.waits_for_paused = {}, {}     # paused jobs that keep something, and which leases wait for them (paused.py)
        self._waits = {}               # lease id -> [last look (None until claim or requeue), {what it waits for: seconds}] (waiting.py)
        self._paused_said = {}         # ...and of which it was said that they hold up the queue: job id -> when it was paused
        self.children = {}             # pid -> Popen for Mac jobs this coordinator relaunched
        self._doc_step = {}            # cloud job id -> (step, when) its control doc was last refreshed for its step
        # the fan limit (heat_tick): none of it is ever published
        self.fans = None               # the last reading of the fan monitor (fan_sample)
        # the fans' own minimum speed (the highest of their minimums) or None; kept in kv, so that a custom limit can be
        # checked against it before the first reading after a start
        self.fan_min = fnum(db.kv_get("fan_min_rpm", None))
        self.heat = {"limit_rpm": self.fan_limit_rpm(), "status": "ok", "level": 0, "since": None, "action": ""}
        # since when every reading has been over the limit (above), under the limit minus the margin (below), at or under the
        # limit (atlimit), or missing (nodata; suspended: the limit was given up on for that, said once per outage).
        # paused: jobs paused for heat exist (None: not looked yet, they are found in the database)
        self._heat = {"above": None, "below": None, "atlimit": None, "stepped": 0, "level5": None, "paused_at": 0,
                      "resumed": 0, "nodata": None, "suspended": False, "paused": None}
        # jobs being slowed: job id -> {kind, pid, started (what may be signalled, see _authority), bg:
        # [(pid, start time)] moved to background priority, duty: stopped and continued in slices,
        # stopped: was ever in a slice plan, tty: has a terminal (never stopped), nobg: taskpolicy failed}
        # ...peer_after: the peer throttler's answer it was first seen after (it is sliced only once a newer one has come),
        # was_bg: [(pid, start time)] that were at background priority before us (never undone by us)
        self._throttled = {}
        # for throttle_cycle: (share of a slice to run, ((kind, pid, started), ...)), then the same two for agents' children, or None
        self.throttle_plan = None
        # The plan, and every SIGSTOP and SIGCONT, under one lock: the slicing thread looks at the plan again
        # under it right before each SIGSTOP, so a job that was released is never stopped again.
        self._throttle_lock = threading.RLock()
        # (kind, pid) -> start time: what this coordinator has stopped and not continued yet. Only these get SIGCONT,
        # and an entry stays until its SIGCONT has gone out or the process has verifiably exited (a failed SIGCONT
        # is tried again with every tick, see _continue_leftovers). The watchdog is told of every entry (_wd_note).
        self._stopped_now = {}
        # A process group that we have stopped -> what its processes had started outside it by then (_continue_strays)
        self._outside = {}
        # Another throttler on this machine, which must not be fought (_peer_fresh)
        self.peer_pgids = frozenset()  # the process groups it controls (PEER_PIDS_CMD)
        self.peer_seq = 0              # answers it has given so far
        self.peer_at = None            # when it last answered (wall clock)
        self.peer_failed = False       # it did not answer the last time it was asked
        self.peer_on = ALLOW_PEER and bool(PEER_PIDS_CMD)      # is there one, and does this instance ask it (a test instance does not)?
        self.peer_wanted = False       # a job was seen for the first time and waits for a fresh answer (app.py asks at once)
        self.heat_live = False         # the real coordinator (app.py sets it): keep a watchdog for what is slowed
        self._wd = self._wd_sig = None
        self._lease_local = {}         # queued or refused lease id -> its reason quotes a local setting (never public)
        # Direct CPU-% cap controller (cpu_cap_tick). Local state only; never published.
        # others_pct: what other programs use, on average over the last half minute (use_tick); None: not known yet
        self.cpu_cap = {"limit_pct": int(self.settings().get("cpu_cap_pct") or 0), "active": False, "duty": 1.0,
                        "total_pct": 0.0, "controlled_pct": 0.0, "uncontrolled_pct": 0.0, "unreachable": False,
                        "action": "", "tier3_bg": 0, "tier3_sliced": 0, "others_pct": None, "jobs": dict(NO_JOBS_CAP)}
        self._cpu_cap = {"last_over": 0.0, "slowed": None, "at": None, "seen": {}, "slices": []}
        self._limited = {}             # jobs held to a CPU limit of their own: job id -> job_limits.Limited
        self._limits_left = {}         # ...and those that can't be: job id -> why
        self._ram_said = set()         # jobs whose user was told that nobody holds their memory limit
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
        self._desc_scan_at = 0.0
        self.external_cap_path = EXTERNAL_CAP_PATH if not ISOLATED else None
        self._adopt_running_jobs()

    def _draw_boundaries(self, db):
        """Databases from older versions: how old a record has to be to be withheld from the public snapshot, because in its time
        its owner or its "private" could get lost. Each line is drawn once, when a version that knows it first starts."""
        def once(key, draw):
            if db.kv_get(key, None) is None:
                db.kv_set(key, draw())
            return db.kv_get(key, 0) or 0

        def after_all(table):
            return (db.one("SELECT MAX(id) AS m FROM %s" % table)["m"] or 0) + 1

        # events without a job id: those before the first one that has it
        self.legacy_events_before = once("legacy_events_before", lambda: db.one(
            "SELECT MIN(id) AS a FROM events WHERE job_id IS NOT NULL")["a"] or after_all("events"))
        # panels, baselines and flags: a time, when the first record that names its owner was written
        self.legacy_rows_before = once("legacy_rows_before", lambda: min([t for t in (
            db.one("SELECT MIN(created_at) AS t FROM events WHERE id >= ?", (self.legacy_events_before,))["t"],
            db.one("SELECT MIN(created_at) AS t FROM baselines WHERE COALESCE(session_id,'') != ''")["t"],
            db.one("SELECT MIN(updated_at) AS t FROM panels WHERE COALESCE(session_id,'') != ''")["t"]) if t] or [now()]))
        # metric rows that name no owner at all, and events that may quote a private capacity report or reservation
        self.legacy_metrics_before = int(once("legacy_metrics_before", lambda: after_all("metrics")))
        self.quoted_events_before = int(once("quoted_events_before", lambda: after_all("events")))
        # health, plan, facts, recaps and metrics, also under a public owner: withheld until the user says otherwise
        # (settings: publish_pre_2026_11_30). A time for what a tab holds, an id for recaps and metric rows
        if not isinstance(db.kv_get("visibility_boundary", None), dict):
            db.kv_set("visibility_boundary", {"at": now(), "metrics": after_all("metrics"), "recaps": after_all("recaps")})
        vb = db.kv_get("visibility_boundary", None) or {}
        self.boundary = {"at": fnum(vb.get("at"), 0) or 0, "metrics": int(fnum(vb.get("metrics"), 0) or 0),
                         "recaps": int(fnum(vb.get("recaps"), 0) or 0)}

    @property
    def drains_ok(self):
        return self._drains_ok

    @drains_ok.setter
    def drains_ok(self, n):
        self._drains_ok = n
        if not n:                       # the count starts again: so does the evidence for every job
            self._drain_seen.clear()

    # ------------------------------------------------------------------ helpers
    @property
    def rdb(self):
        """What build_state and public_snapshot read from (worker thread). While the disk is full there is only the one copy."""
        return self.db if self.db.in_memory else self._rdb

    def changed(self):
        self.dirty = True

    def settings(self):
        if self._settings is None:
            good, wrong = settings_table.stored([(r["key"], r["value"]) for r in self.db.q("SELECT key, value FROM settings")])
            for w in wrong:
                if w not in self._settings_wrong:       # (once, not every time they are read)
                    LOG.warning("settings: %s", w)
            self._settings_wrong = wrong
            self._headroom_saved = "ram_headroom_gb" in good
            self._settings = dict(settings_table.defaults(), **good)
        if not self._headroom_saved:
            # scaled to the machine as last sampled, unless the user saved a value
            self._settings["ram_headroom_gb"] = default_ram_headroom_gb((getattr(self, "mac", None) or {}).get("ram_total_gb"))
        return self._settings

    def update_settings(self, patch):
        """All or nothing: the whole patch is validated first, then written in one transaction, and only then does the cache change."""
        if not isinstance(patch, dict):
            raise ApiError(400, "settings must be an object")
        cur = self.settings()
        patch = when.one_target(patch, cur)
        new = {}
        for k in patch:
            if k in API_LOCKED_SETTINGS:
                raise ApiError(403, "%s: %s" % (k, API_LOCKED_SETTINGS[k]))
            if k in REMOVED_SETTINGS:
                raise ApiError(400, "%s: %s" % (k, REMOVED_SETTINGS[k]))
        for k, v in patch.items():
            if k not in SETTINGS:
                continue                # (the answer names it: settings_table.ignored)
            if k == "ram_headroom_gb" and v is None:        # back to the default, which only this machine knows
                v = default_ram_headroom_gb(self.mac.get("ram_total_gb"))
            v = settings_table.clean(k, v, cur[k])
            if k == "guard_mode" and v == "strict" and system.refuse("strict"):
                raise ApiError(400, system.refuse("strict"))
            if k == "fan_limit" and v != "full" and system.refuse("fan"):
                raise ApiError(400, system.refuse("fan"))
            new[k] = v
        if not new:
            return cur
        s = dict(cur, **new)
        rpm = s["fan_max_rpm"]
        if s["fan_limit"] == "custom" and self.fan_min and ("fan_limit" in new or "fan_max_rpm" in new) and \
                rpm < self.fan_min + HEAT_LIMIT_OVER_MIN_RPM:
            # (the fans never spin slower than their minimum: under a limit this close to it they would count as
            # "over" or "not quiet yet" for good, and jobs would stay slowed or paused)
            raise ApiError(400, "a fan limit of %d RPM is too low: the fans never spin slower than %d RPM, and a limit "
                                "under %d RPM (their minimum + %d) could never be met, so jobs would stay slowed or "
                                "paused. Choose %d or more" % (rpm, self.fan_min, self.fan_min + HEAT_LIMIT_OVER_MIN_RPM,
                                                              HEAT_LIMIT_OVER_MIN_RPM, self.fan_min + HEAT_LIMIT_OVER_MIN_RPM))
        limits_lock.check(cur, s)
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
                self.event("Settings changed: %s" % limits_cmd.changed(cur, s, keys), source="user", private=private)
        if set(new) & LOCAL_SETTINGS:
            self.fan_changed()
            self.cap_changed()
        if "ram_headroom_gb" in new:
            self.headroom_changed()
        if set(new) & LOCAL_SETTINGS or "ram_headroom_gb" in new:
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

    def job_event(self, j, msg, level="info", **more):
        """An event about job j."""
        self.event(msg, level=level, session_id=j["session_id"], tab_id=j["tab_id"], job_id=j["id"], **more)

    def job_flag(self, j, rule, msg, **more):
        """A flag about job j: one of each rule at a time."""
        self.flag(rule, "%s|%s" % (j["id"], rule), msg, session_id=j["session_id"], tab_id=j["tab_id"], job_id=j["id"], **more)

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
        read = jobs_read()
        if read is None:
            j = self.db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        else:
            if jid not in read:
                read[jid] = self.db.one("SELECT * FROM jobs WHERE id=?", (jid,))
            j = read[jid] and dict(read[jid])       # (a copy: some callers add to it)
        if j is None and must:
            raise ApiError(404, "unknown job %s (`loadcap status` lists the jobs that run or wait)" % jid)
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
