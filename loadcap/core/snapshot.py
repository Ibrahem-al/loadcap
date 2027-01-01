"""The dashboard state, job views, metric series and the allow-listed public snapshot."""
import math
import os
import re
import socket

import psutil

from .. import job_words, limits_cmd, system
from .config import (ALLOW_RELAUNCH, DETACHED, DETACHED_REASON, GB, JOB_STATES, LOWER_IS_BETTER, RELAUNCH_SOURCE, VERSION,
    WAITING)
from .scrub import (SECRET_KEYS, _APP_RE, _AUTH_HEADER_RE, _BEARER_RE, _COOKIE_HEADER_RE, _EMAIL_RE, _HEX_RE,
    _IP4_RE, _IP6_RE, _JWT_RE, _KEYQUOTE_RE, _KEYVAL_RE, _OPAQUE_RE, _OPTION_RE, _PATH_RE, _PREFIX_RE, _QPATH_RE,
    _URL_ANY_RE, _URL_RE, _USERINFO_RE, _USER_OPTION_RE, _WEBHOOK_RE, _WPATH_RE, _ip4, _ip6, _opaque, _path_sub,
    _try, _url_sub, machine_names, redact_json_text, redact_repr_text)
from .procs import now
from .validate import (ApiError, clean_baseline, clean_health_item, clean_idea, clean_plan_item, public_spec, scalar,
    text)
from .anomalies import (METRIC_RULES, _METRIC_FLAG_RE)


# How many finished jobs the state lists, the newest ones. The dashboard gets all of it again after every change, and
# a week of short commands made that several MB each time.
MOST_FINISHED = 300
# ...and how many ended sessions, next to those that something in the state belongs to: every `loadcap run` is a session.
MOST_ENDED = 300

# When a job ended or last changed. (As it is written in the index jobs_finished in db.py: another form of it reads all jobs.)
LAST_CHANGE = "COALESCE(ended_at, updated_at, created_at)"

# Who may appear in public, as SQL over the stored owners (used for metric rows and, through the same
# sets, for every other record in Core.public_snapshot). A missing (deleted) owner hides the record.
_PUB_S = "SELECT id FROM sessions WHERE COALESCE(private,0)=0"
_PUB_T = ("SELECT id FROM tabs WHERE COALESCE(private,0)=0 AND (COALESCE(session_id,'')='' OR session_id IN (%s))"
          % _PUB_S)
_PUB_J = ("SELECT id FROM jobs WHERE COALESCE(private,0)=0 AND (COALESCE(session_id,'')='' OR session_id IN (%s)) "
          "AND (COALESCE(tab_id,'')='' OR tab_id IN (%s))" % (_PUB_S, _PUB_T))
PUBLIC_ROW = ("(COALESCE(m.private,0)=0 AND (COALESCE(m.session_id,'')='' OR m.session_id IN (%s)) "
              "AND (COALESCE(m.tab_id,'')='' OR m.tab_id IN (%s)) AND (COALESCE(m.job_id,'')='' OR m.job_id IN (%s)))"
              % (_PUB_S, _PUB_T, _PUB_J))

# GET /prometheus (the text exposition format): fixed scales, so that every value is a plain number
_PRESSURE = {"normal": 0, "warn": 1, "critical": 2}
_GUARD = {"ok": 0, "watch": 1, "tripped": 2}


def _num(v):
    """A gauge value as the exposition format wants it: a finite number (NaN when it is not)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "NaN"
    return repr(f) if math.isfinite(f) else ("NaN" if math.isnan(f) else ("+Inf" if f > 0 else "-Inf"))


def _bytes(v, scale=GB):
    """A value in GB (or `scale` bytes per unit) as bytes, or None."""
    return None if v is None else float(v) * scale


def _any_private(db):
    return db.one("SELECT 1 AS x WHERE EXISTS (SELECT 1 FROM sessions WHERE private=1) OR "
                  "EXISTS (SELECT 1 FROM tabs WHERE private=1) OR EXISTS (SELECT 1 FROM jobs WHERE private=1)") is not None


class SnapshotMixin(object):
    def _visible_sql(self, db=None):
        """SQL over metrics rows (alias m): the row is one the public snapshot publishes (public_metric_series).
        Its stored owners are public now (PUBLIC_ROW); while anything is private, it is not an old batch that
        names no owner (legacy_metrics_before: whose it was cannot be established); and unless the user included them,
        it is not from before the visibility boundary. Every public number made from metric rows (the series, the
        anomaly flags) uses exactly these rows."""
        rows = PUBLIC_ROW
        if _any_private(db or self.db):
            rows = ("(%s AND NOT (m.id < %d AND COALESCE(m.session_id,'')='' AND COALESCE(m.tab_id,'')='' "
                    "AND COALESCE(m.job_id,'')=''))" % (PUBLIC_ROW, int(self.legacy_metrics_before)))
        if not self.settings()["publish_pre_2026_11_30"]:
            rows = "(%s AND m.id >= %d)" % (rows, int(self.boundary["metrics"]))
        return rows

    def _inputs_public(self, lo, any_private, old_ok):
        """May a flag (or its line) computed from metric rows from id `lo` on be published? Not if that
        is unknown (written by an older version), and not if those rows include any that are withheld now as a
        class: from before the visibility boundary (unless the user included them), or an old batch that
        names no owner while anything is private. (Owner privacy is the flag's own: see hidden().)"""
        if lo is None:
            return False
        if not old_ok and lo < self.boundary["metrics"]:
            return False
        return not (any_private and lo < self.legacy_metrics_before)

    # ------------------------------------------------------------------ state
    def _series(self, db, run, name, where=""):
        """One metric series from the rows matching `where` (all rows, or only the publishable ones):
        at most ~400 downsampled points; `last` and `best` come from the whole series, not from the
        points that survived downsampling."""
        agg = db.one("SELECT COUNT(*) AS n, MIN(value) AS lo, MAX(value) AS hi, MAX(tab_id) AS tab_id, "
                     "MAX(source) AS source, MAX(private) AS private, GROUP_CONCAT(DISTINCT job_id) AS jobs FROM metrics m WHERE run=? AND name=?" + where,
                     (run, name))
        if not agg or not agg["n"]:
            return None
        every = max(1, int(math.ceil(agg["n"] / 400.0)))
        pts = db.q("""SELECT step, value FROM (SELECT step, value, ROW_NUMBER() OVER (ORDER BY step, id) AS rn
                      FROM metrics m WHERE run=? AND name=?%s) WHERE (rn - 1) %% ? = 0 OR rn = ?""" % where,
                   (run, name, every, agg["n"]))
        last = db.one("SELECT value FROM metrics m WHERE run=? AND name=? AND value IS NOT NULL%s "
                      "ORDER BY step DESC, id DESC LIMIT 1" % where, (run, name))
        lower = bool(LOWER_IS_BETTER.search(name))
        return {"run": run, "name": name, "tab_id": agg["tab_id"], "source": agg["source"],
                "job_ids": sorted(filter(None, (agg["jobs"] or "").split(","))),
                "private": bool(agg["private"]), "points": [[p["step"], p["value"]] for p in pts],
                "last": last["value"] if last else None, "best": agg["lo"] if lower else agg["hi"]}

    def metric_series(self):
        """All series, kept up to date incrementally: only series that received rows since the last
        call are recomputed (a 300k-row history is no longer rescanned for every new point)."""
        db = self.rdb
        with db.lock, self._metric_lock:        # (the connection's lock first: public_snapshot holds it too)
            top = (db.one("SELECT MAX(id) AS m FROM metrics") or {}).get("m") or 0
            if top > self._metric_seen:
                for r in db.q("SELECT DISTINCT run, name FROM metrics WHERE id > ? AND id <= ?", (self._metric_seen, top)):
                    m = self._series(db, r["run"], r["name"])
                    if m:
                        # keyed by the pair itself: "a|b" + "c" and "a" + "b|c" are different series
                        self._metric_cache[(r["run"], r["name"])] = m
                self._metric_seen = top
            # the state (and the dashboard) know a series as "<run>|<name>"
            return {"%s|%s" % k: m for k, m in self._metric_cache.items()}

    def public_metric_series(self):
        """Series for the public snapshot, as a list. Nothing is taken from the local cache: each one is
        built from the rows that are publishable for exactly that (run, name) pair, every row checked
        against its stored owners now (not when it was written), all in one read transaction, so the
        check and the numbers come from the same state of the database."""
        db = self.rdb
        out = []
        with db.read_tx():
            rows = self._visible_sql(db)
            for r in db.q("SELECT run, name FROM metrics m WHERE %s GROUP BY run, name" % rows):
                m = self._series(db, r["run"], r["name"], " AND " + rows)
                if m:
                    out.append(m)
        return out

    def line_view(self):
        """For GET /line: the counts, and what the running jobs asked for of what they may have, as `loadcap limits` shows it."""
        db = self.rdb
        place = {q["job_id"]: q["position"] for q in self.queue(db) if q["job_id"]}
        jobs = db.q("SELECT id, state, pid, cwd, exited, released, relaunch_wait FROM jobs WHERE state != 'finished'")
        st = {"mac": self.mac_view(), "settings": self.settings(), "limits": self.limits_view(),
              "leases": db.q("SELECT * FROM leases WHERE status IN ('granted','queued')")}
        n = job_words.counts(jobs, st["leases"])
        waiting = [{"position": place.get(j["id"]), "cwd": j["cwd"]} for j in jobs if job_words.kind(j, j["id"] in place) == "waiting"]
        waiting += [{"position": None, "cwd": None}] * (n["waiting"] - len(waiting))        # (asked for without a job)
        cores = limits_cmd.cores(st)
        # Keep the same precision on both sides of a RAM limit given in MB.
        ram = [limits_cmd.requested(st, "ram_gb"), limits_cmd.totals(st)["max_ram_gb"][0]]
        return {"running": n["running"], "paused": n["paused"], "waiting": waiting,
                "cores": [cores["asked"], cores["limit"]], "ram_gb": ram}

    @staticmethod
    def recent_sessions(db, needed=None):
        """The sessions that are not over, and those that ended in the last day: all of them, or the newest MOST_ENDED and those in
        `needed` (ids). Oldest first."""
        since = now() - 86400
        rows = db.q("SELECT * FROM sessions WHERE status IN ('active','stale') OR rowid IN (SELECT rowid FROM sessions WHERE status='ended' AND ended_at > ? "
                    "ORDER BY ended_at DESC LIMIT ?) ORDER BY created_at, rowid", (since, -1 if needed is None else MOST_ENDED))
        more = sorted(set(filter(None, needed or ())) - {r["id"] for r in rows})
        for i in range(0, len(more), 500):          # (sqlite takes 999 at once at least)
            some = more[i:i + 500]
            some += some[-1:] * (500 - len(some))       # (always the same text: Python keeps 128 of them ready, which took 10 MB)
            rows += db.q("SELECT * FROM sessions WHERE ended_at > ? AND id IN (%s)" % ",".join("?" * len(some)), [since] + some)
        return sorted(rows, key=lambda r: r["created_at"] or 0) if more else rows

    @staticmethod
    def _note_owned(sessions, leases, jobs, tabs):
        """Adds to each session the ids of its granted leases, its jobs and its tabs. (Each list is read once: every `loadcap run` is a
        session with a job, and going through all jobs for each session took a second with a busy week of them.)"""
        mine = {s["id"]: s for s in sessions}
        for s in sessions:
            s["leases"], s["jobs"], s["tab_ids"] = [], [], []
        for key, rows in (("leases", [l for l in leases if l["status"] == "granted"]), ("jobs", jobs), ("tab_ids", tabs)):
            for r in rows:
                if r["session_id"] in mine:
                    mine[r["session_id"]][key].append(r["id"])

    def sessions_view(self):
        """GET /sessions: what the state has about them, with all that ended in the last day."""
        db, week = self.rdb, now() - 7 * 86400
        with db.read_tx():
            sessions = self.recent_sessions(db)
            self._note_owned(sessions, db.q("SELECT id, session_id, status FROM leases WHERE status='granted' ORDER BY created_at, rowid"),
                             db.q("SELECT id, session_id FROM jobs WHERE state != 'finished' OR updated_at > ? ORDER BY created_at DESC, rowid DESC", (week,)),
                             db.q("SELECT id, session_id FROM tabs ORDER BY created_at"))
        return sessions

    def build_state(self, all_jobs=False):
        """The full local state. Reads go through the read-only connection, so this can run in a
        worker thread without holding up the event loop. Of the jobs that finished in the last 7 days it has the newest
        MOST_FINISHED, the newest of each tab, and those that still hold or wait for something; jobs_left_out counts the
        others. Of the sessions that ended in the last day it has the newest MOST_ENDED and those of what it lists. all_jobs: all."""
        t = now()
        db = self.rdb
        week = t - 7 * 86400
        # (rows by their number: with an OR around all this, sqlite read each job of the whole history)
        jobs = db.q("SELECT * FROM jobs WHERE rowid IN (SELECT rowid FROM jobs WHERE state != 'finished' "
                    "UNION ALL SELECT rowid FROM jobs WHERE updated_at > ? AND id IN (SELECT job_id FROM leases WHERE status IN ('granted','queued')) "
                    "UNION ALL SELECT rowid FROM (SELECT rowid FROM jobs WHERE state='finished' AND updated_at > ? "
                    "ORDER BY " + LAST_CHANGE + " DESC, rowid DESC LIMIT ?) "
                    "UNION ALL SELECT rowid FROM (SELECT rowid, MAX(" + LAST_CHANGE + ") FROM jobs WHERE state='finished' AND updated_at > ? "
                    "AND tab_id IN (SELECT id FROM tabs) GROUP BY tab_id)) ORDER BY created_at DESC, rowid DESC",
                    (week, week, -1 if all_jobs else MOST_FINISHED, week))
        finished = db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='finished' AND updated_at > ?", (week,))["n"]
        left_out = max(0, finished - sum(j["state"] == "finished" for j in jobs))
        leases = db.q("SELECT * FROM leases WHERE status IN ('granted','queued') OR released_at > ? ORDER BY created_at, rowid",
                      (t - 3600,))
        tabs = db.q("SELECT * FROM tabs ORDER BY created_at")
        events = db.q("SELECT * FROM events ORDER BY id DESC LIMIT 200")
        sessions = self.recent_sessions(db, None if all_jobs else {r["session_id"] for rows in (jobs, leases, tabs, events) for r in rows})
        recaps = db.q("SELECT * FROM recaps ORDER BY created_at")
        decisions = db.q("SELECT * FROM decisions ORDER BY created_at")
        baselines = [dict(b["data"] or {}, **{k: b[k] for k in ("id", "tab_id", "session_id", "source", "private", "created_at")})
                     for b in db.q("SELECT * FROM baselines ORDER BY created_at")]
        for j in jobs:
            self.job_view(j)
            j["use"], j["paused"] = None, self.paused.get(j["id"]) if j["state"] == "paused" else None
        by_id = {j["id"]: j for j in jobs}
        for l in leases:
            l["waiting_since"] = None
            if l["status"] == "queued":
                l["waiting_since"] = l["created_at"]
                self.fit_guess(l)
            elif l["status"] == "granted" and l["backend"] == "mac" and l["job_id"] in by_id:
                by_id[l["job_id"]]["use"] = self.use_view(l)
            elif l["status"] == "refused" and l["job_id"] in by_id:
                j = by_id[l["job_id"]]
                # (its `loadcap run` finds out at its next look, unless it has given up on the queue and runs directly)
                if j["state"] == "running" and not j["pid"] and self.plain_run(j) and not j["runs_directly"]:
                    j.update(state="finished", end_reason="refused", reason=l["reason"], ended_at=l["released_at"])
        self._note_owned(sessions, leases, jobs, tabs)
        for tb in tabs:
            tb.update({k: tb[k] or [] for k in ("plan", "health", "facts")})
            tb.update({k: [r for r in rows if r["tab_id"] == tb["id"]] for k, rows in (
                ("recap", recaps), ("decisions", decisions), ("baselines", baselines))})
        caps = {r["backend"]: dict(r["data"] or {}, session_id=r["session_id"], private=bool(r.get("private")))
                for r in db.q("SELECT * FROM capacity")}
        versions = db.q("SELECT * FROM versions ORDER BY created_at DESC LIMIT 500")
        for v in versions:
            v["where"] = v.pop("where_", None)
        try:
            rss = psutil.Process().memory_info().rss / 1048576.0
        except Exception:           # (a number for people: the state never fails for it)
            rss = None
        st = self.settings()
        return {
            "server": {"version": VERSION, "started_at": self.started_at, "pid": os.getpid(),
                       "rss_mb": round(rss, 1) if rss else None, "uptime_s": round(t - self.started_at),
                       "relay_quarantined": db.one("SELECT COUNT(*) AS n FROM quarantine")["n"],
                       "disk_full": self.disk_full(), "database_locked": self.database_locked(), "unsupported": dict(system.UNSUPPORTED),
                       "mac_awake": self.mac_awake, "last_wake_at": self.last_wake_at, "public": False,
                       "publish": {"last_at": self.publish.get("last_at"), "last_ok": self.publish.get("last_ok"),
                                   "last_error": self.publish.get("last_error"), "site_url": st["public_site_url"],
                                   "configured": bool(st["public_site_url"])},
                       # read-only here: only the user turns it on, outside the API (config.ALLOW_RELAUNCH)
                       "relaunch": {"allowed": ALLOW_RELAUNCH, "source": RELAUNCH_SOURCE}},
            "mac": self.mac_view(), "guard": dict(self.guard), "heat": dict(self.heat),
            **self._live_limits(),
            "cloud": {"colab": caps.get("colab"), "kaggle": caps.get("kaggle")},
            "settings": st, "sessions": sessions, "tabs": tabs, "jobs": jobs, "jobs_left_out": left_out,
            "leases": leases,
            "queue": self.queue(db), "places": self.places_view(db),
            "events": events,
            "flags": db.q("SELECT * FROM flags WHERE resolved_at IS NULL ORDER BY id DESC"),
            "versions": versions, "baselines": baselines,
            "panels": db.q("SELECT * FROM panels ORDER BY updated_at"),
            "metrics": self.metric_series(),
        }

    def _live_limits(self):
        """A rule may have changed since the last CPU sample, or the first sample may still be due.
        Show today's targets alongside the measured duty. Drop explanations about a previous target."""
        limits = self.limits_view()
        cap = dict(self.cpu_cap, jobs=dict(self.cpu_cap["jobs"]))
        for key, reading in (("cpu_cap_pct", cap), ("jobs_cap_pct", cap["jobs"])):
            target = limits["now"][key]
            if target != reading["limit_pct"]:
                reading.update(limit_pct=target, action="")
                if key == "cpu_cap_pct":
                    reading["unreachable"] = 0 < target <= reading["uncontrolled_pct"]
        return {"limits": limits, "cpu_cap": cap}

    def live_view(self):
        """The rest of the `sys` event: what moves without a change of the state. use: {job id: its jobs[].use}"""
        return {**self._live_limits(), "use": {l["job_id"]: self.use_view(l) for l in self.db.q(
            "SELECT * FROM leases WHERE status='granted' AND backend='mac' AND job_id IS NOT NULL")}}

    def prometheus(self):
        """GET /prometheus: machine, guard, cap and queue numbers in the Prometheus text exposition
        format. Low cardinality only: no job, session or backend labels, no free text (a reason or a
        name) in a label value. Local matters (the fan limit, the CPU cap, the guard) are here as
        plain numbers: this endpoint is local-only, like the rest of the API, and is never published."""
        db, mac, guard, heat, cap = self.rdb, self.mac, self.guard, self.heat, self.cpu_cap
        guard_active = guard.get("status") == "tripped" or db.one(
            "SELECT 1 AS x FROM jobs WHERE state != 'finished' AND reason='guard' LIMIT 1")
        lines = []
        for name, value, help_ in (
                ("cpu_percent", mac.get("cpu_pct"), "CPU used, in percent of the whole machine."),
                ("ram_available_bytes", _bytes(mac.get("ram_available_gb")), "RAM available now, in bytes."),
                ("ram_total_bytes", _bytes(mac.get("ram_total_gb")), "RAM on the machine, in bytes."),
                ("swap_used_bytes", _bytes(mac.get("swap_used_mb"), 1048576.0), "Swap in use, in bytes."),
                ("swap_total_bytes", _bytes(mac.get("swap_total_mb"), 1048576.0), "Swap configured, in bytes."),
                ("memory_pressure", _PRESSURE.get(mac.get("pressure")), "Memory pressure: 0 normal, 1 warn, 2 critical."),
                ("guard_status", _GUARD.get(guard.get("status")), "Swap/RAM guard: 0 ok, 1 watch, 2 tripped."),
                ("guard_active", 1 if guard_active else 0, "1 while the guard is tripped or has paused a job."),
                ("guard_ram_headroom_bytes", _bytes(guard.get("headroom_gb")), "Free RAM the guard wants kept, in bytes."),
                ("guard_ram_free_bytes", _bytes(guard.get("free_gb")), "Free RAM at the last sample, in bytes."),
                ("cpu_cap_limit_percent", cap.get("limit_pct"), "The CPU cap, in percent (0: no cap)."),
                ("cpu_cap_duty", cap.get("duty"), "How much of the time capped processes run (1: always)."),
                ("cpu_cap_active", 1 if cap.get("active") else 0, "1 while the CPU cap holds anything back."),
                ("fan_limit_rpm", self.fan_limit_rpm() or 0, "The fan limit, in RPM (0: no limit)."),
                ("fan_limit_level", heat.get("level") or 0, "How far the fan limit slows jobs, 0-5.")):
            if value is not None:
                lines += ["# HELP loadcap_%s %s" % (name, help_), "# TYPE loadcap_%s gauge" % name, "loadcap_%s %s" % (name, _num(value))]
        for table, column, words, help_ in (("jobs", "state", sorted(JOB_STATES), "Jobs per state."),
                                            ("leases", "status", ("granted", "queued"), "Leases granted and queued.")):
            lines += ["# HELP loadcap_%s %s" % (table, help_), "# TYPE loadcap_%s gauge" % table]
            for word in words:
                n = db.one("SELECT COUNT(*) AS n FROM %s WHERE %s=?" % (table, column), (word,))["n"]
                lines.append('loadcap_%s{%s="%s"} %d' % (table, column, word, n))
        return "\n".join(lines) + "\n"

    def job_view(self, j):
        """A job row as the local state and GET /jobs show it: with its progress (0-1), how far the fan
        limit slows it, when it ended (for a job that finished before that was recorded: its last change)
        and, only while its relaunch waits for admission, since when."""
        j["progress"] = self.job_progress(j)
        j["throttle"] = self.throttle_of(j["id"])
        j["frozen"] = j["id"] in self._frozen
        self.job_limits_view(j)
        j["stop_after_save"] = bool(j.get("stop_after_epoch"))     # "Stop after next save" (local only)
        j["relaunches"] = int(j.get("relaunches") or 0)
        self.times_view(j)
        j["can_stop_after_save"] = self.can_stop_after_save(j)
        j["runs_directly"] = self.runs_directly(j)                  # (outside the queue: it takes no request, so no buttons)
        j["unwaited"] = self.unwaited.get(j["id"]) if j["state"] != "finished" and not j["exited"] else None      # (unwaited.py)
        j["waiting_since"] = j.get("waiting_since") if j.get("relaunch_wait") and j["state"] == "resuming" else None
        return j

    def times_view(self, j):
        """The times of job_view alone, for a report on thousands of jobs."""
        j["ended_at"] = (j.get("ended_at") or j["updated_at"]) if j["state"] == "finished" else None
        # A `loadcap run`: when its command started, how long that had waited, how long it ran (null: not known, or never)
        start, ran = self._run_start(j), j.get("run_s")
        if ran is None and start is not None and j["ended_at"] and j["end_reason"] != "unknown":
            ran = max(0.0, j["ended_at"] - start)           # (a row from before this was recorded)
        if start is None and ran is not None and j["ended_at"] and j.get("waiter_pid") is not None:
            start = max(j["created_at"], j["ended_at"] - ran)
        j["run_s"], j["started_at"] = ran, start
        j["wait_s"] = max(0.0, start - j["created_at"]) if start is not None else None
        return j

    def jobs_page(self, state=None, before=None, limit=None, before_id=None):
        """GET /jobs with parameters: jobs in `state` (any, if not given) that ended, or last changed,
        before `before` (a unix time), newest first, `limit` at most (default 50, 200 at most). The state
        lists finished jobs for 7 days only; this pages through all of them: ask again with `before` set
        to the last row's ended_at or updated_at and before_id to its id to include older ties."""
        if state is not None and state not in JOB_STATES:
            raise ApiError(400, "state must be one of %s" % sorted(JOB_STATES))
        limit = 50 if limit is None else limit
        if not 1 <= limit <= 200:
            raise ApiError(400, "limit must be from 1 to 200")
        when = LAST_CHANGE
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if state is not None:
            sql += " AND state='%s'" % state        # (one of JOB_STATES, and written out: sqlite doesn't use the index jobs_finished for a ?)
        if before_id is not None and before is None:
            raise ApiError(400, "before_id requires before")
        if before is not None:
            if before_id is None:
                sql += " AND %s < ?" % when
                args.append(float(before))
            else:
                # Match both sort keys. If the cursor job was removed, still return earlier times.
                sql += " AND (%s, rowid) < (?, (SELECT rowid FROM jobs WHERE id=?))" % when
                args.extend((float(before), before_id))
        return [self.job_view(j) for j in self.db.q(sql + " ORDER BY %s DESC, rowid DESC LIMIT ?" % when, args + [int(limit)])]

    @staticmethod
    def job_progress(j):
        return (min(1.0, j["step"] / float(j["total_steps"])) if j["total_steps"] and j["step"] is not None
                else (1.0 if j["state"] == "finished" and j.get("end_reason") not in ("refused", "not_started", "unknown") else None))

    # ------------------------------------------------------------------ public snapshot (allowlist)
    def scrub_literals(self):
        """Strings that are replaced wherever they appear in public text: every job token in the DB,
        the macOS user name, and the Mac's host / computer names. Rebuilt for each snapshot
        (public_snapshot reads the names again first). Two patterns, because the names have to wait until
        the paths are gone: for a user called root, "/[user]/x" is no path anymore."""
        lit = dict(machine_names())
        for h in {self.hostname, self.hostname.split(".")[0]}:
            if h and len(h) > 2:
                lit.setdefault(h.lower(), "[host]")
        for r in self.rdb.q("SELECT job_token FROM jobs WHERE job_token IS NOT NULL AND job_token != ''"):
            lit[str(r["job_token"]).lower()] = "[secret]"
        for t in list(self.secrets):        # the publish token (app.get_token): it has no telling prefix
            if isinstance(t, str) and len(t) >= 8:
                lit[t.lower()] = "[secret]"
        secrets, names = [], []
        for k in sorted(lit, key=len, reverse=True):
            if lit[k] == "[secret]":
                secrets.append(re.escape(k))
            else:       # a user name only as a whole word: a short one would otherwise eat parts of other words
                names.append(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(k) if lit[k] == "[user]" else re.escape(k))
        self._lit = tuple(re.compile("|".join(p), re.I) if p else None for p in (secrets, names)) + (lit,)
        return self._lit

    def scrub(self, v):
        """What leaves the Mac in a public snapshot goes through here. Best effort, not a guarantee: it
        knows the usual shapes of paths, addresses, names and credentials, and anything it does not
        recognise gets through. What must not be public is marked private; this is the second line."""
        if isinstance(v, str):
            secrets, names, lit = self._lit or self.scrub_literals()
            if secrets is not None:
                v = secrets.sub("[secret]", v)
            v = _WEBHOOK_RE.sub("[secret]", v)
            v = _USERINFO_RE.sub(r"\1[secret]@", v)
            v = _URL_ANY_RE.sub(_url_sub, v)    # (before the rules below, which would take the rest of a link for a value)
            v = redact_json_text(v)
            v = redact_repr_text(v)
            v = _AUTH_HEADER_RE.sub(r"\1: [secret]", v)
            v = _COOKIE_HEADER_RE.sub(r"\1: [secret]", v)
            v = _USER_OPTION_RE.sub(r"\1[secret]", _OPTION_RE.sub(r"\1[secret]", v))
            v = _QPATH_RE.sub(r"\1[path]\1", v)
            v = _WPATH_RE.sub(_path_sub, v)     # (before the next rule, which would take "/Users/…" out of "C:/Users/…")
            v = _APP_RE.sub(r"\1_.app", v)
            v = _PATH_RE.sub(_path_sub, v)
            v = _EMAIL_RE.sub("[email]", v)
            if names is not None:
                v = names.sub(lambda m: lit.get(m.group(0).lower(), "[secret]"), v)
            v = _IP4_RE.sub(_ip4, v)
            v = _IP6_RE.sub(_ip6, v)
            v = _BEARER_RE.sub(r"\1 [secret]", v)
            v = _JWT_RE.sub("[secret]", v)
            v = _PREFIX_RE.sub("[secret]", v)
            v = _KEYVAL_RE.sub(r"\1=[secret]", v)
            v = _KEYQUOTE_RE.sub(r"\1 [secret]", v)
            v = _HEX_RE.sub("[secret]", v)      # 32+ hex characters, also when they are all digits
            if len(v) >= 32:
                # opaque tokens, outside web addresses (a notebook link carries a long id that is no secret)
                parts = _URL_RE.split(v)
                v = "".join(p if i % 2 else _OPAQUE_RE.sub(_opaque, p) for i, p in enumerate(parts))
            return v
        if isinstance(v, (list, tuple)):
            return [self.scrub(x) for x in v]
        if isinstance(v, dict):
            # (a value under a credential-like key is replaced whole: an opaque password matches no pattern)
            return {(self.scrub(k) if isinstance(k, str) else k):
                    ("[secret]" if isinstance(k, str) and k.strip().lower() in SECRET_KEYS else self.scrub(x))
                    for k, x in v.items()}
        return v

    def public_snapshot(self):
        """Everything is read in one read transaction: owners, records and metric rows all come from
        the same state of the database."""
        # the Computer Name and host name as they are now (the Mac may have been renamed); asked before
        # the read transaction, which holds the read connection
        machine_names(refresh=True)
        self.hostname = _try(socket.gethostname) or self.hostname
        with self.rdb.read_tx():
            return self._public_snapshot()

    def _public_snapshot(self):
        s = self.build_state(all_jobs=True)
        db = self.rdb
        from ..sandbox_status import command_name
        self.scrub_literals()
        pick = lambda d, keys: {k: self.scrub(d.get(k)) for k in keys if k in d}  # noqa
        # A record is hidden if it is private itself or if its session, tab or job is private or no
        # longer exists. Owners are resolved here, from the DB, every time a snapshot is built: not from
        # the flag stored when the record was written (older rows predate that check, and an owner can
        # change afterwards), and not from the state, which lists only recent sessions and jobs.
        pub_s = {r["id"] for r in db.q(_PUB_S)}
        pub_t = {r["id"] for r in db.q(_PUB_T)}
        all_jobs = db.q("SELECT id, label, resume_cmd, unnamed FROM jobs")
        pub_j = {r["id"] for r in db.q(_PUB_J)}

        def hidden(r):
            return bool(r.get("private") or (r.get("session_id") and r["session_id"] not in pub_s) or
                        (r.get("tab_id") and r["tab_id"] not in pub_t) or
                        (r.get("job_id") and r["job_id"] not in pub_j))

        ok = lambda rows: [r for r in rows if not hidden(r)]  # noqa
        job_ids = {j["id"] for j in s["jobs"] if j["id"] in pub_j}
        tab_ids = {t["id"] for t in s["tabs"] if t["id"] in pub_t}
        # activity written before events carried a job id can only be tied to a hidden job by its
        # quoted label ("'label' is paused"): leave such lines out
        hidden_labels = ["'%s'" % j["label"] for j in all_jobs if j["id"] not in pub_j and len(j["label"] or "") > 2]
        # ...and a line from that time that names no job (a relayed message, free text) may still be about
        # one: if its session owns anything private, it is withheld
        mixed = {r["session_id"] for r in db.q("SELECT session_id FROM jobs WHERE id NOT IN (%s) UNION "
                                               "SELECT session_id FROM tabs WHERE id NOT IN (%s)" % (_PUB_J, _PUB_T))}
        legacy = lambda e: e["id"] < self.legacy_events_before and not e.get("job_id") and e.get("session_id") in mixed  # noqa
        # Records from before owners were recorded (see legacy_rows_before) that name no owner at all,
        # Overview panels and baselines: nothing says whose they were, so while anything is private they
        # are withheld. Anomaly flags from that time were stored without their metric's privacy: one whose
        # series has any row that is not publishable is withheld, and its activity line with it.
        cut = self.legacy_rows_before
        any_private = _any_private(db)

        def orphan(r, at):
            return any_private and (r.get(at) or 0) < cut and not (r.get("session_id") or r.get("tab_id") or r.get("job_id"))

        old_flags = db.q("SELECT id, rule, key, msg FROM flags WHERE created_at < ? AND rule IN ('loss_spike','nan','stalled')", (cut,))
        hidden_series = {"%s|%s" % (r["run"], r["name"]) for r in
                         db.q("SELECT DISTINCT run, name FROM metrics m WHERE NOT %s" % PUBLIC_ROW)} if old_flags else set()
        old_flags = [f for f in old_flags if re.sub(r"\|(?:nan|spike|stall)(?:\|private)?$", "", f["key"] or "") in hidden_series]
        hidden_flags = {f["id"] for f in old_flags}
        hidden_flag_lines = {"Anomaly flag: %s" % f["msg"] for f in old_flags}
        # (a relaunch that waited for its lease used to quote why: a quota or a reservation that may have been private)
        quoted = lambda e: e["id"] < self.quoted_events_before and "; waiting: its lease is queued (" in (e["msg"] or "")  # noqa
        old_ok = bool(s["settings"]["publish_pre_2026_11_30"])     # the user's word (a local setting)
        # An anomaly computed from metric rows is published only while all of its inputs would be (_inputs_public);
        # a line from before that was recorded is told by its words, and withheld
        made_public = lambda lo: self._inputs_public(lo, any_private, old_ok)  # noqa

        def anomaly_ok(e):
            if e.get("inputs_from") is not None:
                return made_public(e["inputs_from"])
            return not _METRIC_FLAG_RE.match(e["msg"] or "")
        events = [e for e in db.q("SELECT * FROM events ORDER BY id DESC LIMIT 600")
                  if not hidden(e) and not legacy(e) and not quoted(e) and not any(l in (e["msg"] or "") for l in hidden_labels)
                  and not (e["id"] < self.legacy_events_before and e["msg"] in hidden_flag_lines) and anomaly_ok(e)][:150]
        # The queue as the public sees it: positions count publishable leases only, and the stored reason is not published: it may
        # have been worked out from a capacity report or a lease that is private (or was, when it was written). The public reason
        # is worked out here, from what this snapshot itself shows: the publishable capacity cards and leases, the Mac's numbers
        # and the guard.
        pub_caps = {b: c if c and not hidden({k: c.get(k) for k in ("session_id", "private")}) else None for b, c in s["cloud"].items()}
        pub_granted = [l for l in ok(s["leases"]) if l["status"] == "granted"]
        queue, ahead = [], set()
        for l in ok(s["queue"]):
            if self.lease_held(l):
                why = "paused"
            elif l["backend"] in ahead:
                why = "waiting behind an earlier request"
            else:
                ahead.add(l["backend"])
                fits, why = self._admit(l, pub_granted, caps=pub_caps)
                if fits:        # what holds it back is not something this snapshot shows
                    why = {"kaggle": "waiting for Kaggle quota", "colab": "waiting for Colab quota"}.get(l["backend"], "waiting")
            queue.append(dict(l, position=len(queue) + 1, reason=why))
        # (`loadcap run` reports the label of its job as what the session holds)
        private_labels = {j["label"] for j in all_jobs if j["id"] not in pub_j and j["label"]}
        held = lambda x: "" if (x.get("holding") or "")[:200] in private_labels else x.get("holding")  # noqa
        # A command can hold a password in a shape that scrub() doesn't know (`mysql -pSECRET`), so a job whose label is only
        # its command is published as "cargo build" or "a job without a label", in the texts that quote its label too
        commands = {j["label"]: name for j in all_jobs for name in (command_name(j),) if name and j["label"]}

        def unquoted(msg):
            for label, name in commands.items():
                if isinstance(msg, str) and label in msg:
                    msg = name if msg == label else msg.replace("'%s'" % label, "'%s'" % name)
                    if msg.endswith("' joined: " + label):
                        msg = msg[:-len(label)] + name
            return msg
        rec_keys = ("msg", "source", "created_at")
        snap = {
            "generated_at": now(),
            "server": {"version": VERSION, "public": True, "mac_awake": s["server"]["mac_awake"],
                       "started_at": s["server"]["started_at"],
                       "publish": {"last_at": now()}},
            "mac": pick(s["mac"], ("cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "ram_used_pct", "pressure",
                                   "swap_used_mb", "swap_total_mb", "gpu_pct", "ts")),
            "guard": pick(s["guard"], ("mode", "status", "reason", "headroom_gb", "free_gb")),
            "cloud": {b: pick(c, ("gpu", "gpu_count", "vram_total_gb", "vram_used_gb", "runtime_left_min", "weekly_quota_left_h",
                                  "weekly_quota_total_h", "reported_at")) if c else None for b, c in pub_caps.items()},
            "sessions": [pick(dict(x, holding=unquoted(held(x)), task=unquoted(x["task"])), ("id", "name", "task", "priority", "status", "last_heartbeat", "created_at",
                                  "holding", "leases", "jobs", "tab_ids")) for x in ok(s["sessions"])],
            "tabs": [],
            # (a pause for the fan limit is published as a pause, without its reason; see _public_reason)
            "jobs": [pick(dict(j, reason=self._public_reason(j), label=commands.get(j["label"], j["label"])),
                          ("id", "session_id", "tab_id", "backend", "label", "state", "reason", "end_reason",
                           "needs_mac", "step", "total_steps", "epoch", "progress", "last_checkpoint_at",
                           "last_progress_at", "compute_s", "run_s", "wait_s", "vram_pct", "created_at", "updated_at"))
                     for j in s["jobs"] if j["id"] in job_ids],
            "leases": [pick(l, ("id", "session_id", "job_id", "backend", "cpu_cores", "ram_gb", "gpu", "vram_gb",
                                "est_minutes", "status", "created_at", "granted_at")) for l in ok(s["leases"])],
            "queue": [pick(l, ("id", "session_id", "session_name", "job_id", "backend", "cpu_cores", "ram_gb", "gpu",
                               "vram_gb", "est_minutes", "status", "reason", "position", "priority", "created_at"))
                      for l in queue],
            # (job_id: jobs without a label share a name, and the page would otherwise tell by it whose line this is)
            "events": [pick(dict(e, msg=unquoted(e["msg"])), ("id", "session_id", "job_id", "tab_id", "msg", "level", "source", "created_at")) for e in events],
            "flags": [pick(dict(f, msg=unquoted(f["msg"])), ("id", "session_id", "job_id", "tab_id", "rule", "msg", "created_at")) for f in ok(s["flags"])
                      if f["id"] not in hidden_flags and (f.get("rule") not in METRIC_RULES or made_public(f.get("inputs_from")))],
            "versions": [pick(v, ("id", "artifact", "version", "kind", "session_id", "tab_id", "metric", "change",
                                  "source", "created_at")) for v in ok(s["versions"])],
            "baselines": [], "panels": [], "metrics": {},
        }
        bkeys = ("id", "tab_id", "metric", "value", "source", "source_url", "title", "authors", "year", "comparable",
                 "setup", "note", "run", "created_at")
        lease_ids = {l["id"] for l in snap["leases"]}
        for x in snap["sessions"]:      # don't list ids of hidden jobs/tabs/leases either
            x["jobs"] = [i for i in x.get("jobs") or [] if i in job_ids]
            x["tab_ids"] = [i for i in x.get("tab_ids") or [] if i in tab_ids]
            x["leases"] = [i for i in x.get("leases") or [] if i in lease_ids]
        for t in s["tabs"]:
            if t["id"] not in tab_ids:
                continue
            # rows stored before text fields were coerced on write get the same treatment here
            dicts = lambda rows: [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []  # noqa
            idea = t.get("idea") if isinstance(t.get("idea"), dict) and not t["idea"].get("private") else None
            # what the tab held before the visibility boundary stays on the Mac unless the user included it
            fresh = lambda at: old_ok or (t.get(at) or 0) >= self.boundary["at"]  # noqa
            health, plan, facts = ((t[k] if fresh(at) else []) for k, at in (
                ("health", "health_checked_at"), ("plan", "plan_at"), ("facts", "facts_at")))
            snap["tabs"].append({
                "id": t["id"], "session_id": t["session_id"], "title": self.scrub(text(t["title"], 300)), "source": t["source"],
                "created_at": t["created_at"], "updated_at": t["updated_at"],
                "idea": pick(clean_idea(idea), ("idea", "why", "success", "source")) if idea else None,
                "plan": [pick(clean_plan_item(p), ("step", "state", "note", "source")) for p in ok(dicts(plan))],
                "health": [pick(clean_health_item(h), ("metric", "now", "expected", "verdict", "why", "checked_at", "source"))
                           for h in ok(dicts(health))],
                "health_checked_at": t.get("health_checked_at") if fresh("health_checked_at") else None,
                "recap": [pick(r, rec_keys) for r in ok(t["recap"]) if old_ok or r["id"] >= self.boundary["recaps"]],
                "decisions": [pick(d, ("id", "what", "why", "source", "created_at")) for d in ok(t["decisions"])],
                "facts": [pick(dict(f, label=text(f.get("label"), 300), value=scalar(f.get("value"))),
                               ("label", "value", "source")) for f in ok(dicts(facts))],
                "baselines": [pick(clean_baseline(b), bkeys) for b in ok(t["baselines"])]})
        snap["baselines"] = [pick(clean_baseline(b), bkeys) for b in ok(s["baselines"]) if not orphan(b, "created_at")]
        snap["panels"] = [pick(dict(p, title=text(p.get("title"), 300), spec=public_spec(p.get("kind"), p.get("spec"))),
                               ("panel_id", "tab_id", "title", "kind", "spec", "source", "zone", "updated_at"))
                          for p in ok(s["panels"]) if not orphan(p, "updated_at")]
        # the key repeats the run name, so build it from the scrubbed parts (panels look series up by
        # "<run>|<metric>" from their own scrubbed spec)
        for m in self.public_metric_series():
            # (numbers reported without a `run` are kept under the job's label)
            m = dict(m, run=commands.get(m["run"], m["run"]), job_ids=[i for i in m["job_ids"] if i in job_ids])
            key = "%s|%s" % (self.scrub(m["run"]), self.scrub(m["name"]))
            while key in snap["metrics"]:       # (two jobs without a label)
                key += "'"
            snap["metrics"][key] = pick(m, ("run", "name", "tab_id", "source", "job_ids", "points", "last", "best"))
        return snap

    @staticmethod
    def _public_reason(j):
        """A job's reason as the public snapshot shows it. A pause for the fan limit: none. A detached job: the
        generic words, also for a reason an older version stored with the other job's label in it (that job
        may be private). A relaunch that waits: only that it waits (what for can be a local matter: a cap). A job
        that was refused or could not be started: none (it names a cap, or a program)."""
        r = j.get("reason")
        if r is None or r == "heat" or j.get("end_reason") in ("refused", "not_started"):
            return None
        return DETACHED_REASON if r.startswith(DETACHED) else WAITING if r.startswith(WAITING) else r
