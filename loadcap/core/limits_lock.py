"""`"limits_locked": true` in LOADCAP_HOME/config.json: the user's limits can be made stricter over the API, never looser.

Only a loosening is refused: whoever wants less load (the user at the dashboard, an agent told to be quiet) needs no
file for it. The other side of that: what was tightened under the lock can only be taken back in the file.

It holds against a program that uses loadcap as it is meant to be used, by order or by mistake, and against one whose
sandbox keeps it from writing the file. A program with all the rights of the user can edit the file, or state.db.
"""
from .config import FAN_PRESETS, LIMITS_LOCKED, LIMITS_LOCK_PROBLEM, USER_CONFIG_PATH
from .slots import places
from .validate import ApiError
from .when import CAPS

NONE = float("inf")


def _fan(st):
    return (st["fan_max_rpm"] if st["fan_limit"] == "custom" else FAN_PRESETS.get(st["fan_limit"])) or NONE


def _live(caps):
    """A target for the whole computer holds the jobs under it too."""
    return dict(caps, jobs_cap_pct=min(caps.get("jobs_cap_pct") or NONE, caps.get("cpu_cap_pct") or NONE))


def _load(st):
    """{name: how much it lets through}, for the settings that limit something. More is looser."""
    out = _live({k: st[k] or NONE for k in CAPS + ("start_below_pct",)})           # (0: no limit)
    out.update({k: st[k] for k in ("mac_gpu_slots", "swap_growth_mb")})     # (0: none at all)
    out.update(ram_headroom_gb=-st["ram_headroom_gb"], keep_disk_gb=-st["keep_disk_gb"], fan_limit=_fan(st), guard_mode=st["guard_mode"] != "strict",
               backends=bool(st["backends"].get("mac", True)),
               throttle_agent_children=not st["throttle_agent_children"], throttle_agent_duty=not st["throttle_agent_duty"])
    return out


def looser(old, new):
    """The names of the limits that the settings `new` loosen."""
    a, b = _load(old), _load(new)
    out = [k for k in a if b[k] > a[k]]
    if "cpu_cap_pct" in out and "jobs_cap_pct" in out:
        out.remove("jobs_cap_pct")          # (_live: one limit, one name)
    # (each rule for itself: whether another limit is stricter today says nothing about tomorrow)
    if any(_live(new["limit_rules"].get(name) or {}).get(k, NONE) > v for name, caps in old["limit_rules"].items() for k, v in _live(caps).items()):
        out.append("limit_rules")
    # (a name that isn't set up has one place)
    if any(places(new["slots"].get(name) or {}) > places(old["slots"].get(name) or {}) for name in new["slots"]):
        out.append("slots")
    return out


def check(old, new):
    """Called with the settings before and after a PUT /settings, before anything is stored."""
    _refuse(looser(old, new))


def check_job(job, new):
    """...and with a job and the limits it is to get while it runs (job_limits.py)."""
    _refuse([k for k in new if (new[k] or NONE) > (job[k] or NONE)])


def locked():
    return LIMITS_LOCKED


def _refuse(names):
    if names and LIMITS_LOCKED:
        raise ApiError(403, "%s: not changed. Your limits are locked, so they can only be made stricter. Only the user may unlock them: set "
                            "\"limits_locked\" to false in %s%s, then run loadcap shutdown and loadcap start" % (
                                ", ".join(names), USER_CONFIG_PATH, " (now %s)" % LIMITS_LOCK_PROBLEM if LIMITS_LOCK_PROBLEM else ""))
