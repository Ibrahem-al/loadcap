"""Agent sessions: registration, heartbeats, the inbox (commands, notes), priorities, cloud capacity."""

from .. import system
from .config import LOG
from .procs import now
from .validate import (ApiError, fnum, new_id, src, text)


class SessionsMixin(object):
    """Agent sessions: registration, heartbeats, the inbox (commands, notes), priorities, cloud capacity."""

    # ------------------------------------------------------------------ sessions
    def register_session(self, b):
        sid = new_id("s")
        pr = int(fnum(b.get("priority"), 2))
        self.db.insert("sessions", {
            "id": sid, "name": text(b.get("name") or "agent session", 200),
            "task": text(b.get("task"), 1000), "priority": min(3, max(1, pr)),
            "cwd": b.get("cwd"), "status": "active", "created_at": now(), "last_heartbeat": now(),
            "source": src(b.get("source")), "private": bool(b.get("private"))})
        self.event("Session '%s' joined: %s" % (text(b.get("name") or sid, 200), text(b.get("task"), 1000)), session_id=sid)
        return {"session_id": sid}

    def heartbeat(self, sid, b):
        s = self.session(sid)
        fields = {"last_heartbeat": now()}
        if s["status"] != "active":
            fields["status"] = "active"
            if s["status"] == "stale":
                self.event("Session '%s' is back" % s["name"], session_id=sid)
        if isinstance(b, dict) and b.get("holding") is not None:
            fields["holding"] = text(b["holding"], 300)
        # the heartbeat itself is recorded first: nothing in the optional payload below may cost the
        # session its leases
        self.db.update("sessions", "id", sid, fields)
        if isinstance(b, dict):
            caps = b.get("capacity")
            if isinstance(caps, dict):
                caps = [caps]
            for c in caps if isinstance(caps, list) else []:
                try:
                    if not isinstance(c, dict):
                        raise ApiError(400, "capacity entry must be an object")
                    self.set_capacity(dict(c, session_id=sid))
                except Exception as e:  # noqa
                    # field names only, never the values: a malformed entry can hold anything, also a credential
                    LOG.warning("heartbeat of %s: capacity entry skipped (%s); fields: %s", sid,
                                e.msg if isinstance(e, ApiError) else type(e).__name__,
                                sorted(str(k)[:40] for k in c)[:20] if isinstance(c, dict) else "none (a %s)" % type(c).__name__)
        keepalive = bool(isinstance(b, dict) and b.get("keepalive"))
        out = {"ok": True, "server_time": now(), "commands": [], "notes": [], "job_changes": [],
               "flags": [], "lease_changes": [], "settings": self.public_settings_for_sessions(),
               # so a session sees a trip (and its end) without reading the whole state
               "guard": {"status": self.guard["status"], "reason": self.guard["reason"]},
               "heat": {"status": self.heat["status"], "level": self.heat["level"]},
               "cpu_cap": {"limit_pct": self.cpu_cap["limit_pct"], "active": self.cpu_cap["active"],
                           "duty": round(self.cpu_cap["duty"], 2)}}
        rows = self.db.q("SELECT * FROM outbox WHERE session_id=? AND delivered_at IS NULL ORDER BY id", (sid,))
        key = {"command": "commands", "note": "notes", "job_change": "job_changes", "flag": "flags",
               "lease_change": "lease_changes"}
        if keepalive:
            # Background loops (the training client, loadcap run, shell heartbeat loops) keep the session alive without consuming
            # user notes or commands meant for the agent chat.
            unread_notes, unread_cmds = 0, 0
            for r in rows:
                if r["kind"] == "note":
                    unread_notes += 1
                elif r["kind"] == "command" and not self._superseded(r["payload"]):
                    unread_cmds += 1
                elif r["kind"] in ("job_change", "lease_change"):
                    out[key[r["kind"]]].append(r["payload"])
            out["unread_notes"] = unread_notes
            out["unread_commands"] = unread_cmds
        else:
            for r in rows:
                if r["kind"] == "command" and self._superseded(r["payload"]):
                    continue        # (marked delivered below, like the rest: it is never sent)
                out[key.get(r["kind"], "commands")].append(r["payload"])
            if rows:
                self.db.x("UPDATE outbox SET delivered_at=? WHERE session_id=? AND delivered_at IS NULL AND id<=?",
                          (now(), sid, rows[-1]["id"]))
        self.changed()
        return out

    def inbox(self, sid, peek=True):
        """Read undelivered outbox messages for session `sid`. peek=True leaves them unread."""
        self.session(sid)
        out = {"ok": True, "session_id": sid, "peek": bool(peek), "commands": [], "notes": [],
               "job_changes": [], "flags": [], "lease_changes": []}
        rows = self.db.q("SELECT * FROM outbox WHERE session_id=? AND delivered_at IS NULL ORDER BY id", (sid,))
        key = {"command": "commands", "note": "notes", "job_change": "job_changes", "flag": "flags",
               "lease_change": "lease_changes"}
        for r in rows:
            if r["kind"] == "command" and self._superseded(r["payload"]):
                continue
            out[key.get(r["kind"], "commands")].append(r["payload"])
        if not peek and rows:
            self.db.x("UPDATE outbox SET delivered_at=? WHERE session_id=? AND delivered_at IS NULL AND id<=?",
                      (now(), sid, rows[-1]["id"]))
            self.changed()
        return out

    def _superseded(self, c):
        """A `relaunch` or `stop_job` command that waited in the outbox while things moved on is not
        delivered: the job was paused, cancelled or resumed again since (a newer launch has its own
        command), or it is no longer asked to stop (Resume, the trip ended, it stopped by itself)."""
        if not isinstance(c, dict) or c.get("kind") not in ("relaunch", "stop_job") or not c.get("job_id"):
            return False
        j = self.job(c["job_id"], must=False)
        if j is None or j["state"] == "finished":
            return True
        if c["kind"] == "relaunch":
            if j["state"] != "needs_relaunch" or j["desired"] != "running":
                return True
            return c.get("launch_gen") is not None and int(c["launch_gen"]) < int(j.get("launch_gen") or 0)
        if c.get("reason") == "heat":       # asked to pause for the fan limit (no save-and-exit, no generation)
            return bool(j["exited"]) or j["desired"] != "paused" or j["reason"] != "heat"
        if j["exited"] or not (j["exit_after_save"] and j["desired"] == "paused"):
            return True
        return c.get("stop_gen") is not None and int(c["stop_gen"]) != int(j.get("stop_gen") or 0)

    def public_settings_for_sessions(self):
        s = self.settings()
        return {k: s[k] for k in ("backends", "ram_headroom_gb", "guard_mode", "pause_cloud_on_sleep",
                                  "keep_warm_minutes", "max_cpu_cores", "max_ram_gb", "max_mac_jobs", "mac_gpu_slots")}

    def end_session(self, sid):
        s = self.session(sid)
        kept = 0
        for l in self.db.q("SELECT * FROM leases WHERE session_id=? AND status IN ('granted','queued')", (sid,)):
            if self._lease_job_alive(l):
                # the job runs on: its lease stays until the job exits or goes quiet (reap). The line
                # below may be published: it counts publishable leases only.
                kept += 0 if l.get("private") or self._private_owner(job_id=l["job_id"]) else 1
            else:
                self.release_lease(l["id"], why="session ended")
        self.db.update("sessions", "id", sid, {"status": "ended", "ended_at": now()})
        self.event("Session '%s' finished%s" % (s["name"], "; %d lease(s) stay with jobs that are still running" % kept
                                               if kept else ""), session_id=sid)
        return {"ok": True}

    def set_priority(self, sid, pr):
        s = self.session(sid)
        pr = min(3, max(1, int(fnum(pr, 2))))
        self.db.update("sessions", "id", sid, {"priority": pr})
        self.outbox(sid, "command", {"kind": "set_priority", "value": pr, "at": now()})
        self.event("Priority of '%s' set to %d" % (s["name"], pr), source="user", session_id=sid)
        self.schedule()
        return {"ok": True, "priority": pr}

    def add_note(self, sid, text):
        s = self.session(sid)
        text = str(text or "").strip()
        if not text:
            raise ApiError(400, "empty note")
        self.outbox(sid, "note", {"text": text[:4000], "source": "user", "at": now()})
        self.event("You sent a note to '%s'" % s["name"], source="user", session_id=sid)
        return {"ok": True}

    def add_command(self, sid, b):
        self.session(sid)
        kind = b.get("kind")
        jid = b.get("job_id")
        if kind not in ("pause", "resume", "stop_after_epoch", "stop_after_save", "cancel", "set_priority"):
            raise ApiError(400, "unknown command kind")
        if kind == "set_priority":
            return self.set_priority(sid, b.get("value"))
        if jid and self.job(jid)["session_id"] != sid:
            raise ApiError(400, "job %s does not belong to session %s" % (jid, sid))
        if jid:
            return {"pause": lambda: self.request_pause(jid, "user"),
                    "resume": lambda: self.request_resume(jid),
                    "stop_after_epoch": lambda: self.stop_after_epoch(jid),
                    "stop_after_save": lambda: self.stop_after_epoch(jid),
                    "cancel": lambda: self.cancel(jid)}[kind]()
        if kind == "pause":
            return self.pause_session(sid)
        if kind == "resume":
            return self.resume_session(sid)
        self.outbox(sid, "command", {"kind": kind, "at": now()})
        return {"ok": True}

    def pause_session(self, sid, reason="user"):
        self.session(sid)
        if system.NO_ACCESS:
            self.refuse_pause(self.db.q("SELECT * FROM jobs WHERE session_id=? AND state!='finished'", (sid,)))
        # also jobs that are already paused (for sleep, by the guard) or waiting for a relaunch: they
        # get the user hold too, so a wake or a returning notebook can't start them again
        for j in self.active_jobs():
            if j["session_id"] == sid:
                self.request_pause(j["id"], reason)
        return {"ok": True}

    def resume_session(self, sid):
        self.session(sid)
        for j in self.db.q("SELECT id FROM jobs WHERE session_id=? AND state IN ('paused','pausing','needs_relaunch')", (sid,)):
            self.request_resume(j["id"])
        return {"ok": True}

    def set_capacity(self, c):
        backend = c.get("backend")
        if backend not in ("colab", "kaggle"):
            raise ApiError(400, "capacity backend must be colab or kaggle")
        keep = ("gpu", "gpu_count", "vram_total_gb", "vram_used_gb", "runtime_left_min",
                "weekly_quota_left_h", "weekly_quota_total_h")
        data = {k: c.get(k) for k in keep if c.get(k) is not None}
        data["reported_at"] = now()
        private = bool(c.get("private"))        # honoured: the card stays off the public site, and so does its VRAM flag
        self.db.insert("capacity", {"backend": backend, "data": data, "session_id": c.get("session_id"),
                                    "private": private, "updated_at": now()}, replace=True)
        tot, used = fnum(data.get("vram_total_gb")), fnum(data.get("vram_used_gb"))
        if tot and used is not None and used / tot > 0.9:
            self.flag("vram", "%s|vram" % backend, "%s VRAM is above 90%% (%.1f of %.1f GB)" % (backend, used, tot),
                      session_id=c.get("session_id"), private=private)
        self.changed()
        return {"ok": True}
