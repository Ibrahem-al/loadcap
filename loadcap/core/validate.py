"""Input validation and normalisation for records posted to the API."""
import json
import math
import secrets

from .config import SOURCES
from .scrub import redact


def lease_sized(l):
    """Does a lease row say what its job needs (cores, RAM, a GPU or VRAM)? The slot of 0 cores and 0 GB that a
    relaunch without a resource record is given (Core._relaunch_admit) does not."""
    return bool((l.get("cpu_cores") or 0) > 0 or (l.get("ram_gb") or 0) > 0 or l.get("gpu") or (l.get("vram_gb") or 0) > 0)


def new_id(prefix):
    return "%s_%s" % (prefix, secrets.token_hex(6))     # 48 random bits: ids never collide in practice


def src(v, default="agent"):
    return v if isinstance(v, str) and v in SOURCES else default


def text(v, limit=4000):
    """A text field is always stored and published as a string: an object or list sent by mistake
    becomes its JSON text instead of something the dashboard cannot render. Cut to `limit`."""
    if v is None:
        return ""
    if not isinstance(v, str):
        try:
            # (credential-like keys go before the object becomes text: afterwards nothing can tell that
            # "abc123" was the value of a "cookie")
            v = json.dumps(redact(v), default=str) if isinstance(v, (dict, list, tuple)) else str(v)
        except (TypeError, ValueError):
            v = str(redact(v))
    return v[:limit]


def scalar(v, limit=1000):
    """A displayed value (table cell, stat value, health 'now'): numbers, booleans and null stay
    what they are, everything else becomes text."""
    return v if v is None or isinstance(v, (bool, int, float)) else text(v, limit)


def as_list(v, what):
    if v is None:
        return []
    if not isinstance(v, list):
        raise ApiError(400, "%s must be a list" % what)
    return v


def clean_idea(b):
    return {"idea": text(b.get("idea")), "why": text(b.get("why")), "success": text(b.get("success")),
            "source": src(b.get("source")), "private": bool(b.get("private"))}


def clean_plan_item(s):
    st = s.get("state") if s.get("state") in ("done", "running", "next", "skipped") else "next"
    return {"step": text(s.get("step"), 1000), "state": st, "note": text(s.get("note"), 2000),
            "source": src(s.get("source")), "private": bool(s.get("private"))}


def clean_health_item(r, checked_at=None):
    v = r.get("verdict") if r.get("verdict") in ("normal", "watch", "unusual", "not_comparable") else "watch"
    return {"metric": text(r.get("metric"), 300), "now": scalar(r.get("now")), "expected": scalar(r.get("expected")),
            "verdict": v, "why": text(r.get("why"), 2000), "checked_at": fnum(r.get("checked_at"), checked_at),
            "source": src(r.get("source")), "private": bool(r.get("private"))}


BASELINE_TEXT = ("metric", "source_url", "title", "authors", "setup", "note", "run")


def clean_baseline(d):
    """Baseline data: text fields as strings, value/year as scalars, comparable as a boolean."""
    out = {}
    for k, v in d.items():
        if k in BASELINE_TEXT:
            out[k] = text(v, 2000)
        elif k == "comparable":
            out[k] = v if v is None else bool(v)
        else:
            out[k] = scalar(v)
    return out


def clean_spec(kind, spec):
    """A panel spec with every label and text as a string and every cell a scalar, so that one bad
    record cannot break the page that renders it. Unknown fields are kept (scrubbed when published)."""
    if not isinstance(spec, dict):
        return {}
    out = dict(spec)
    for k in ("x_label", "y_label", "label", "sub", "metric", "text", "title", "unit"):
        if k in out:
            out[k] = text(out[k], 20000 if k == "text" else 300)
    if "value" in out:
        out["value"] = scalar(out["value"])
    if "columns" in out:
        out["columns"] = [text(c, 300) for c in out["columns"]] if isinstance(out["columns"], list) else []
    if "rows" in out and kind == "table":
        rows = out["rows"] if isinstance(out["rows"], list) else []
        out["rows"] = [[scalar(c) for c in r] if isinstance(r, list) else [] for r in rows]

    def items(key, texts, scalars=("value",)):
        rows = []
        for r in out[key] if isinstance(out.get(key), list) else []:
            if not isinstance(r, dict):     # the dashboard skips these too
                continue
            r = dict(r)
            for f in texts:
                if f in r:
                    r[f] = text(r[f], 2000)
            for f in scalars:
                if f in r:
                    r[f] = scalar(r[f])
            rows.append(r)
        out[key] = rows
    if kind == "bar" or "bars" in out:
        items("bars", ("label",))
    if kind == "comparison":
        items("rows", ("label", "note", "source_url"))
    if kind == "line" or "series" in out:
        items("series", ("name", "run", "metric"), ())
        for r in out["series"]:
            if "points" in r and not isinstance(r["points"], list):
                r["points"] = []
    return out




# What a published panel may contain, per kind: the fields in API.md and nothing else.
PUBLIC_SPEC = {"line": ("x_label", "y_label"), "bar": ("y_label",), "table": ("columns", "rows"),
               "stat": ("value", "label", "sub"), "text": ("text",), "comparison": ("metric", "higher_is_better")}
PUBLIC_ITEMS = {"line": ("series", ("name", "source", "run", "metric", "points")),
                "bar": ("bars", ("label", "value", "source")),
                "comparison": ("rows", ("label", "value", "source", "source_url", "note"))}


def public_spec(kind, spec):
    """The part of a panel spec that is published: the documented fields of its kind, and of each
    series, bar or row the documented fields too. Anything else that was posted with it (clean_spec
    keeps unknown fields for the local dashboard) stays on the Mac, and so does a series, bar or row
    marked private. An unknown kind has no documented fields: nothing of its spec is published."""
    spec = clean_spec(kind, spec)
    out = {k: spec[k] for k in PUBLIC_SPEC.get(kind, ()) if k in spec}
    if "higher_is_better" in out:
        out["higher_is_better"] = None if out["higher_is_better"] is None else bool(out["higher_is_better"])
    if kind in PUBLIC_ITEMS:
        key, fields = PUBLIC_ITEMS[kind]
        items = []
        for r in spec.get(key) if isinstance(spec.get(key), list) else []:
            if not isinstance(r, dict) or r.get("private"):
                continue
            it = {}
            for f in fields:
                if f not in r:
                    continue
                if f == "points":
                    it[f] = [[scalar(p[0]), scalar(p[1])] for p in r[f]
                             if isinstance(p, (list, tuple)) and len(p) >= 2] if isinstance(r[f], list) else []
                else:
                    it[f] = scalar(r[f]) if f == "value" else text(r[f], 2000)
            items.append(it)
        out[key] = items
    return out


def fnum(v, default=None):
    try:
        if v is None or isinstance(v, bool):
            return default if v is None else float(v)
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


class _Local(str):
    """An admission reason that quotes the fan limit or one of the user's caps: never published."""


class _Short(str):
    """An admission reason: everything else is fine, but it would go below the RAM headroom."""


class ApiError(Exception):
    def __init__(self, status, msg):
        Exception.__init__(self, msg)
        self.status = status
        self.msg = msg
