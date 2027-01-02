"""The optional relay: control documents for cloud jobs and applying what they reported."""
import json
import os
import re
import sqlite3

from .config import (LOG, RELAY_SEQ_RESET_S)
from .procs import now
from .validate import (ApiError, fnum, text)


class RelayMixin(object):
    def relay_control_doc(self, j):
        st = self.settings()
        doc = {"job_id": j["id"], "desired": j["desired"] or "running", "reason": j["reason"],
               "state": j["state"], "finished": j["state"] == "finished",
               "cancel": bool(j["cancel_requested"]), "stop_after_epoch": bool(j["stop_after_epoch"]),
               "stop_after_save": bool(j["stop_after_epoch"]),
               "exit_after_save": bool(j["exit_after_save"]),
               # A paused Kaggle job is never released for keep-warm (null = never): nothing has shown yet
               # that a Kaggle relaunch finds its checkpoints again. It keeps its runtime until Resume, or
               # until Kaggle's own session limit ends it. Colab is told the setting.
               "keep_warm_minutes": None if j["backend"] == "kaggle" else st["keep_warm_minutes"],
               "needs_mac": bool(j["needs_mac"]),
               "pause_on_sleep": bool(st["pause_cloud_on_sleep"]), "mac_asleep": not self.mac_awake,
               # (see control; the fan limit never slows a cloud job: its throttle is always 0)
               "expected_step": int(j["step"] or 0), "fresh_start": bool(j.get("fresh_start")),
               "accept_older": bool(j.get("accept_older")), "throttle": self.throttle_of(j["id"]),
               "min_restore_step": self.min_restore_step(j), "updated_at": now()}
        slug = self.kaggle_slug(j)
        if slug:        # client.py restores from this notebook's own previous output under /kaggle/input, and from nothing else there
            doc["kaggle_slug"] = slug
        return doc

    def kaggle_slug(self, j):
        """"<user>/<notebook>" of a Kaggle job when the coordinator knows it: resume_cmd is the slug, or
        the notebook folder it names has one as `id` in kernel-metadata.json. Else None."""
        if j["backend"] != "kaggle" or not j["resume_cmd"]:
            return None
        kind, target = self.kaggle_target(j["resume_cmd"])
        slug = None
        if kind == "slug":
            slug = target
        elif kind == "folder":
            try:
                with open(os.path.join(target, "kernel-metadata.json")) as f:
                    meta = json.load(f)
                slug = meta.get("id") if isinstance(meta, dict) else None
            except (OSError, ValueError):
                slug = None
        return slug if isinstance(slug, str) and re.match(r"^[\w.-]+/[\w.-]+$", slug) and ".." not in slug else None

    def apply_relay_items(self, jid, items, which):
        """Apply drained relay items of one of a job's two lists, oldest first: "p" (state, progress and
        event items; the caller runs this on the event loop, in line with the HTTP handlers) or "m"
        (metrics items, the bulk; the caller runs it in a worker thread). Each item is applied exactly
        once: with what it changes, the item's relay sequence number is stored on the job
        (jobs.relay_seq), in the same transaction, and an item that is not newer than that is skipped.
        So the relay can keep items until they are acknowledged and hand them out again if the
        acknowledgement was lost. Items without `seq` (an older relay, which deletes what it returns)
        are always applied. -> True when every item was applied or deliberately skipped (the caller
        may acknowledge them); False when the database failed: nothing more is applied and nothing may
        be acknowledged, the items come again with the next drain."""
        for it in items:
            if not isinstance(it, dict):
                continue
            seq = it.get("seq") if isinstance(it.get("seq"), (int, float)) and not isinstance(it.get("seq"), bool) else None
            failed = None
            for attempt in ("apply", "set aside"):
                try:
                    with self.db.write_tx():
                        j = self.job(jid, must=False)
                        if j is None:
                            break
                        mark = dict(j["relay_seq"]) if isinstance(j.get("relay_seq"), dict) else {}
                        at, last, last_at = fnum(it.get("received_at")), mark.get(which), mark.get(which + "t")
                        if seq is not None and last is not None and seq <= last and not (
                                at is not None and last_at is not None and at > last_at + RELAY_SEQ_RESET_S):
                            break           # applied before: its acknowledgement did not reach the relay
                        if attempt == "apply":
                            self.apply_relay_item(jid, it)
                        else:               # it could not be applied (rolled back): kept in the quarantine table instead
                            self._quarantine(j, it.get("kind", "progress"), it, failed)
                        if seq is not None:
                            mark[which] = seq
                            if at is not None:
                                mark[which + "t"] = max(at, last_at or 0)
                            self.db.update("jobs", "id", jid, {"relay_seq": mark})
                    break
                except sqlite3.OperationalError:
                    LOG.exception("relay items for %s: database error, will be fetched again", jid)
                    return False
                except ApiError:
                    break                   # refused on purpose (e.g. a state the job cannot take): skipped
                except Exception as e:      # a bad item: it is set aside by itself, the others are applied, all may be acknowledged
                    if attempt != "apply":
                        LOG.exception("relay item for %s could not even be set aside", jid)
                        return False
                    failed = e
        return True

    def _quarantine(self, j, kind, item, err):
        """A relay item, or one metric row of one, that could not be applied: stored as it came (table
        quarantine, kept QUARANTINE_KEEP_DAYS), counted, logged by kind and error type only (never its
        content), and said once an hour per job. The caller acknowledges it like an applied one."""
        try:
            body = json.dumps(item, default=str)[:20000]
        except (TypeError, ValueError):
            body = str(item)[:20000]
        self.db.insert("quarantine", {"job_id": j["id"], "kind": str(kind)[:40], "item": body,
                                      "error": ("%s: %s" % (type(err).__name__, err))[:300], "created_at": now()})
        LOG.warning("relay %s for %s set aside (%s)", str(kind)[:40], j["id"], type(err).__name__)
        self.job_flag(j, "quarantine", "a report from '%s' could not be stored and was set aside (the rest was applied)" % j["label"],
                      cooldown=3600, private=True)

    def _relayed_runs(self, j):
        """-> f(run): the run under which a number that this job sent over the relay is kept. Its own label, or a name that is no other
        job's label and that only jobs of the same session and tab have used. Else the job's id is added to it: nothing is lost, and
        the other job's curve stays as it is."""
        mine = (j["id"], j["session_id"] or "", j["session_id"] or "", j["tab_id"] or "")
        labels, names = {r["label"] for r in self.db.q("SELECT label FROM jobs WHERE id!=?", mine[:1])}, {}

        def name(run):
            run = text(run or j["label"], 1000)
            if run not in names:
                taken = run != j["label"] and (run in labels or self.db.one(
                    "SELECT 1 AS x FROM metrics WHERE run=? AND COALESCE(job_id,'')!=? "
                    "AND (?='' OR COALESCE(session_id,'')!=? OR COALESCE(tab_id,'')!=?) LIMIT 1", (run,) + mine))
                names[run] = "%s (%s)" % (run[:900], j["id"]) if taken else run
            return names[run]
        return name

    @staticmethod
    def _relayed_name(name):
        """The dashboard knows a curve as "<run>|<name>": a name with a | in it could be taken for the curve of another job."""
        return text(name, 1000).replace("|", "/")

    def apply_relay_item(self, jid, item):
        """One buffered progress item from a cloud job (via the Vercel relay)."""
        kind = item.get("kind", "progress")
        j = self.job(jid, must=False)
        if j is None:
            return
        if kind == "event":
            self.job_event(j, item.get("msg", ""), item.get("level", "info"), private=bool(item.get("private")))
        elif kind == "metrics":
            run = self._relayed_runs(j)
            for m in item.get("metrics") or []:
                if not isinstance(m, dict) or m.get("name") is None:
                    continue
                m = dict(m, session_id=j["session_id"], tab_id=j["tab_id"], job_id=jid, run=run(m.get("run")), source="agent",
                         name=self._relayed_name(m["name"]))
                if item.get("private"):         # the item is private: so is every metric in it
                    m["private"] = True
                try:
                    with self.db.savepoint():   # row by row: one that cannot be stored does not undo the others
                        self.insert_metric(m)
                except sqlite3.OperationalError:
                    raise                       # the database, not the row: nothing is acknowledged
                except Exception as e:
                    self._quarantine(j, "metric", m, e)
        else:
            if item.get("state") == "running" and j["desired"] == "paused":
                item = dict(item)
                item.pop("state")      # stale report: the job will see desired=paused on its next poll
            self.progress(jid, item, via_relay=True)
