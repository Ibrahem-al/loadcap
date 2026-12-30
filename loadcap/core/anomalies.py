"""Anomaly flags: NaN/inf and loss spikes in metrics, stalled runs, stale checkpoints."""
import math
import re
import statistics

from .config import (CKPT_MAX_AGE_S, LOWER_IS_BETTER)
from .procs import now


# Anomaly flags computed from metric rows (Core.check_metric, periodic_checks). Each one records the lowest
# metric id among its inputs (flags.inputs_from, and on its "Anomaly flag:" event): it is published only while
# those rows would be (Core._inputs_public). One without that record (written by an older version) cannot be
# established as public and is withheld, with its line; such a line is told by its words.
METRIC_RULES = ("loss_spike", "nan", "stalled")
_METRIC_FLAG_RE = re.compile(r"^Anomaly flag: .*(?: in run '.*' is [-\w.]+ at step | jumped to .*, over 3x its rolling median "
                             r"| in run '.*' has not improved for \d+ steps)", re.S)


class AnomaliesMixin(object):
    """Anomaly flags: NaN/inf and loss spikes in metrics, stalled runs, stale checkpoints."""

    # ------------------------------------------------------------------ anomalies
    def flag(self, rule, key, msg, session_id=None, job_id=None, tab_id=None, cooldown=600, private=False, level="warn",
             inputs_from=None):
        """private: the record that raised the flag (a metric row) is private; the flag and its event
        are then private too, like those of a private session, tab or job. level: of its event.
        inputs_from: for a flag computed from metric rows, the lowest id among them (see METRIC_RULES)."""
        open_ = self.db.one("SELECT id FROM flags WHERE key=? AND resolved_at IS NULL", (key,))
        if open_ or now() - self._flag_last.get(key, 0) < cooldown:
            return
        self._flag_last[key] = now()
        private = bool(private) or self._private_owner(session_id, tab_id, job_id)
        fid = self.db.insert("flags", {"session_id": session_id, "job_id": job_id, "tab_id": tab_id, "rule": rule,
                                       "key": key, "msg": msg, "private": private, "created_at": now(),
                                       "inputs_from": inputs_from})
        self.outbox(session_id, "flag", {"id": fid, "rule": rule, "msg": msg, "job_id": job_id, "tab_id": tab_id,
                                         "at": now()})
        self.event("Anomaly flag: " + msg, level=level, session_id=session_id, tab_id=tab_id, private=private,
                   job_id=job_id, inputs_from=inputs_from)

    def resolve_flags(self, job_id=None, rule=None, key=None):
        sql, args = "UPDATE flags SET resolved_at=? WHERE resolved_at IS NULL", [now()]
        if job_id:
            sql += " AND job_id=?"
            args.append(job_id)
        if rule:
            sql += " AND rule=?"
            args.append(rule)
        if key:
            sql += " AND key=?"
            args.append(key)
        self.db.x(sql, args)

    def check_metric(self, row, val):
        # private and public rows of one series are judged apart (own key, own median): a public flag
        # must not quote numbers from rows the public snapshot withholds, and a private one must not block
        # a public one. "Public" is exactly what the published series is made of (_visible_sql: the rows'
        # owners as they are now, the old batches that name no owner, the visibility boundary), for the
        # new row as for every sample that feeds the flag; not the bit stored with the row.
        if math.isfinite(val) and "loss" not in row["name"].lower():
            return                      # (nothing to judge: no query per metric row of a bulk insert)
        vis = self._visible_sql()
        priv = not self.db.one("SELECT 1 AS x FROM metrics m WHERE m.id=? AND %s" % vis, (row["id"],))
        key = "%s|%s%s" % (row["run"], row["name"], "|private" if priv else "")
        who = dict(session_id=row["session_id"], job_id=row["job_id"], tab_id=row["tab_id"], private=priv)
        if not math.isfinite(val):
            self.flag("nan", key + "|nan", "%s in run '%s' is %s at step %g" % (row["name"], row["run"], val, row["step"]),
                      inputs_from=row["id"], **who)
            return
        if "loss" in row["name"].lower():
            prev = self.db.q(
                # served by the metrics_recent index (run, name, id); without it SQLite sorted the whole
                # series on every insert (46 ms per point at 300k points). At most the 400 latest samples
                # are looked at.
                "SELECT id, value FROM (SELECT * FROM metrics WHERE run=? AND name=? AND id < ? AND value IS NOT NULL "
                "ORDER BY id DESC LIMIT 400) m WHERE %s(%s) ORDER BY id DESC LIMIT 51" % ("NOT " if priv else "", vis),
                (row["run"], row["name"], row.get("id") or (1 << 62)))
            if len(prev) >= 10:
                med = statistics.median([r["value"] for r in prev])
                if med > 0 and val > 3 * med:
                    self.flag("loss_spike", key + "|spike", "%s jumped to %.4g, over 3x its rolling median %.4g (run '%s')"
                              % (row["name"], val, med, row["run"]), inputs_from=min(r["id"] for r in prev), **who)

    def periodic_checks(self):
        st = self.settings()
        # stalled metrics: no new best for N steps (series updated in the last 30 min)
        n = st["stall_steps"]
        # per privacy class, like check_metric: rows the public snapshot withholds neither feed nor hide a
        # public flag. The class is what the public series is made of (_visible_sql), not the stored bit.
        vis = self._visible_sql()
        for s in self.db.q("""SELECT run, name, CASE WHEN %s THEN 0 ELSE 1 END AS private, MAX(step) AS last_step,
                                     MIN(step) AS first_step, MAX(session_id) AS session_id, MAX(job_id) AS job_id,
                                     MAX(tab_id) AS tab_id
                              FROM metrics m WHERE created_at > ? GROUP BY run, name, 3""" % vis, (now() - 1800,)):
            if n <= 0 or (s["last_step"] or 0) - (s["first_step"] or 0) < n:
                continue
            lower = bool(LOWER_IS_BETTER.search(s["name"]))
            agg = "MIN" if lower else "MAX"
            priv = int(bool(s["private"]))
            cls = "%s(%s)" % ("NOT " if priv else "", vis)
            before = self.db.one("SELECT %s(value) AS v FROM metrics m WHERE run=? AND name=? AND step <= ? AND value IS NOT NULL "
                                 "AND %s" % (agg, cls), (s["run"], s["name"], s["last_step"] - n))
            after = self.db.one("SELECT %s(value) AS v FROM metrics m WHERE run=? AND name=? AND step > ? AND value IS NOT NULL "
                                "AND %s" % (agg, cls), (s["run"], s["name"], s["last_step"] - n))
            if before and after and before["v"] is not None and after["v"] is not None:
                improved = after["v"] < before["v"] if lower else after["v"] > before["v"]
                key = "%s|%s|stall%s" % (s["run"], s["name"], "|private" if priv else "")
                if not improved:
                    lo = self.db.one("SELECT MIN(id) AS lo FROM metrics m WHERE run=? AND name=? AND value IS NOT NULL AND %s"
                                     % cls, (s["run"], s["name"]))["lo"]
                    self.flag("stalled", key, "%s in run '%s' has not improved for %d steps" % (s["name"], s["run"], n),
                              session_id=s["session_id"], job_id=s["job_id"], tab_id=s["tab_id"], cooldown=3600,
                              private=bool(priv), inputs_from=lo)
                else:
                    self.resolve_flags(key=key)
        # checkpoint older than 15 min on a running job (a build or a test run under `loadcap run` has none to save)
        for j in self.db.q("SELECT * FROM jobs WHERE state='running'"):
            if self._no_reports(j):
                continue
            ref = max(j["last_checkpoint_at"] or 0, j["running_since"] or j["created_at"] or 0)
            if now() - ref > CKPT_MAX_AGE_S:
                self.flag("checkpoint", "%s|ckpt" % j["id"], "'%s' has not saved a checkpoint for %d min (limit 15)"
                          % (j["label"], (now() - ref) / 60), session_id=j["session_id"], job_id=j["id"],
                          tab_id=j["tab_id"], cooldown=900)
        # auto-resolve old flags after 6 h
        self.db.x("UPDATE flags SET resolved_at=? WHERE resolved_at IS NULL AND created_at < ?", (now(), now() - 21600))
