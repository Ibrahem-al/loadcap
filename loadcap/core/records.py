"""Research records a session posts: tabs, idea, plan, health, facts, recaps, decisions, events,
metrics, versions, baselines and panels."""
import math

from .procs import now
from .validate import (ApiError, as_list, clean_baseline, clean_health_item, clean_idea, clean_plan_item, clean_spec,
    fnum, new_id, scalar, src, text)


class RecordsMixin(object):
    """Research records a session posts: tabs, idea, plan, health, facts, recaps, decisions, events,
    metrics, versions, baselines and panels."""

    # ------------------------------------------------------------------ tabs
    def create_tab(self, b):
        sid = b.get("session_id")
        if sid:
            self.session(sid)
        title = text(b.get("title")).strip()
        if not title:
            raise ApiError(400, "title required")
        tid = new_id("t")
        self.db.insert("tabs", {"id": tid, "session_id": sid, "title": title[:200], "source": src(b.get("source")),
                                "private": bool(b.get("private")), "created_at": now(), "updated_at": now(),
                                "plan": [], "health": [], "facts": []})
        self.event("New tab: %s" % title, session_id=sid, tab_id=tid)
        return {"tab_id": tid}

    def tab_set(self, tid, field, value):
        self.tab(tid)
        fields = {field: value, "updated_at": now()}
        if field == "health":
            fields["health_checked_at"] = now()
        elif field in ("plan", "facts"):
            fields[field + "_at"] = now()       # (see visibility_boundary)
        self.db.update("tabs", "id", tid, fields)
        self.changed()
        return {"ok": True}

    def set_idea(self, tid, b):
        if not isinstance(b, dict):
            raise ApiError(400, "idea must be an object")
        return self.tab_set(tid, "idea", clean_idea(b))

    # A list can be sent as it is or inside an object: {"plan": [...]} or {"steps": [...]} for the plan,
    # {"health": [...]} or {"rows": [...]} for health, and {"facts": [...]} for facts (recaps read
    # {"items": [...]}). "private": true on that object holds for every item in it (it used to be dropped,
    # and the items were published).
    def set_plan(self, tid, b):
        wrap = False
        if isinstance(b, dict):
            wrap = bool(b.get("private"))
            b = b.get("plan") or b.get("steps") or []
        steps = []
        for s in as_list(b, "plan"):
            if isinstance(s, str):
                s = {"step": s}
            if not isinstance(s, dict):
                raise ApiError(400, "each plan item must be an object or a string")
            steps.append(clean_plan_item(dict(s, private=True) if wrap else s))
        return self.tab_set(tid, "plan", steps)

    def set_health(self, tid, b):
        wrap = False
        if isinstance(b, dict):
            wrap = bool(b.get("private"))
            b = b.get("health") or b.get("rows") or []
        rows = []
        t = now()
        for r in as_list(b, "health"):
            if not isinstance(r, dict):
                raise ApiError(400, "each health row must be an object")
            rows.append(clean_health_item(dict(r, checked_at=t, private=wrap or r.get("private"))))
        return self.tab_set(tid, "health", rows)

    def set_facts(self, tid, b):
        wrap = False
        if isinstance(b, dict):
            wrap = bool(b.get("private"))
            b = b.get("facts") or []
        return self.tab_set(tid, "facts", [{"label": text(f.get("label"), 300), "value": scalar(f.get("value")),
                                            "source": src(f.get("source")), "private": wrap or bool(f.get("private"))}
                                           for f in as_list(b, "facts") if isinstance(f, dict)])

    def add_recap(self, tid, b):
        self.tab(tid)
        wrap = False
        if isinstance(b, dict):
            wrap = bool(b.get("private"))
            b = b.get("items") or [b]
        for it in as_list(b, "recap")[:4]:
            if isinstance(it, str):
                it = {"msg": it}
            if not isinstance(it, dict):
                raise ApiError(400, "each recap item must be an object or a string")
            self.db.insert("recaps", {"tab_id": tid, "msg": text(it.get("msg"), 1000),
                                      "source": src(it.get("source")), "private": wrap or bool(it.get("private")),
                                      "created_at": now()})
        self.db.update("tabs", "id", tid, {"updated_at": now()})
        self.changed()
        return {"ok": True}

    def add_decision(self, b):
        tid = b.get("tab_id")
        if tid:
            self.tab(tid)
        rid = self.db.insert("decisions", {"tab_id": tid, "session_id": b.get("session_id"),
                                           "what": text(b.get("what"), 1000), "why": text(b.get("why"), 2000),
                                           "source": src(b.get("source")), "private": bool(b.get("private")),
                                           "created_at": now()})
        self.changed()
        return {"ok": True, "id": rid}

    # ------------------------------------------------------------------ records
    def add_event(self, b):
        jid = b.get("job_id")       # kept: an event about a private job stays private with it
        self.event(b.get("msg", ""), level=b.get("level", "info"), source=b.get("source", "agent"),
                   session_id=b.get("session_id"), tab_id=b.get("tab_id"), private=bool(b.get("private")),
                   job_id=str(jid)[:100] if jid else None)
        return {"ok": True}

    def add_metrics(self, b):
        private, owner = False, {}
        if isinstance(b, dict):
            # {private: true, metrics: [...]}: what holds for the envelope holds for every metric in it,
            # and so does the envelope's owner (session_id, tab_id, job_id) for a metric that names none:
            # it used to be dropped, and a batch of a private session was stored as nobody's, in public
            if isinstance(b.get("metrics"), list):
                private = bool(b.get("private"))
                owner = {k: b[k] for k in ("session_id", "tab_id", "job_id") if b.get(k)}
            b = b["metrics"] if isinstance(b.get("metrics"), list) else [b]
        items = as_list(b, "metrics")
        if any(not isinstance(m, dict) for m in items):
            raise ApiError(400, "each metric must be an object")
        n = 0
        for m in items:
            if m.get("name") is None:
                continue
            if owner:
                m = dict(m, **{k: v for k, v in owner.items() if not m.get(k)})
            self.insert_metric(dict(m, private=True) if private else m)
            n += 1
        return {"ok": True, "count": n}

    def insert_metric(self, m):
        val = fnum(m.get("value"), float("nan"))
        row = {"session_id": m.get("session_id"), "tab_id": m.get("tab_id"), "job_id": m.get("job_id"),
               "run": text(m.get("run") or "run", 1000), "version": m.get("version"), "step": fnum(m.get("step"), 0),
               "name": text(m["name"], 1000), "value": val if math.isfinite(val) else None,
               "source": src(m.get("source")), "created_at": now(),
               "private": bool(m.get("private")) or self._private_owner(m.get("session_id"), m.get("tab_id"),
                                                                        m.get("job_id"))}
        row["id"] = self.db.insert("metrics", row)
        self.check_metric(row, val)
        self.changed()

    def add_version(self, b):
        opt = lambda v: None if v is None else text(v)  # noqa  (a structured value is redacted, then becomes text)
        self.db.insert("versions", {"artifact": text(b.get("artifact")), "version": text(b.get("version")),
                                    "kind": opt(b.get("kind")), "session_id": b.get("session_id"),
                                    "tab_id": b.get("tab_id"), "where_": opt(b.get("where")),
                                    "metric": opt(b.get("metric")),
                                    "change": opt(b.get("change")), "source": src(b.get("source")),
                                    "private": bool(b.get("private")), "created_at": now()})
        self.changed()
        return {"ok": True}

    def add_baseline(self, b):
        keep = ("metric", "value", "source_url", "title", "authors", "year", "comparable", "setup", "note", "run")
        data = clean_baseline({k: b.get(k) for k in keep if k in b})
        rid = self.db.insert("baselines", {"tab_id": b.get("tab_id"), "session_id": b.get("session_id"), "data": data,
                                           "source": src(b.get("source"), "research"),
                                           "private": bool(b.get("private")), "created_at": now()})
        self.changed()
        return {"ok": True, "id": rid}

    def upsert_panel(self, b):
        pid = text(b.get("panel_id")).strip()
        if not pid:
            raise ApiError(400, "panel_id required")
        # an unknown kind or zone is kept as it was sent (the dashboard says "unknown panel kind"); only
        # something that is not text at all falls back to the default
        kind = b["kind"][:50] if isinstance(b.get("kind"), str) and b["kind"] else "text"
        zone = b["zone"][:50] if isinstance(b.get("zone"), str) and b["zone"] else \
            {"line": "curves", "comparison": "research"}.get(kind, "tiles")
        self.db.insert("panels", {"panel_id": pid[:200], "tab_id": b.get("tab_id"), "session_id": b.get("session_id"),
                                  "title": text(b.get("title"), 300),
                                  "kind": kind, "spec": clean_spec(kind, b.get("spec")), "source": src(b.get("source")),
                                  "zone": zone, "private": bool(b.get("private")), "updated_at": now()},
                       replace=True)
        self.changed()
        return {"ok": True, "panel_id": pid}
