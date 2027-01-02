"""Every setting in one place: its default, which values are allowed, and what it does.

A new setting is one line in SETTINGS (and its row in docs/configuration.md; tests/unit/test_settings.py compares the two).
PUT /settings, the values read from the database and `loadcap doctor` all go by this table. A value is taken as it is or
refused: "false" is not false, and "4" is not 4.
"""
import copy
import re

from . import slots, when
from .validate import ApiError

LOCAL = True        # nobody's business but the user's: a change is logged in a private event, and the queue is looked at again
_NO = object()


class Kind(object):
    """allowed: what a value must be, in words that follow "must be". clean(value, old) -> the value to store, or _NO.
    A setting whose words depend on what is wrong with it raises its own ApiError(400) instead, naming its key."""

    def __init__(self, allowed, clean, most=None):
        self.allowed, self.clean, self.most = allowed, clean, most


def _is_number(v, lo, hi):
    # (compared as it came: float() of a huge whole number raises, and NaN and infinity fail the comparison)
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def yes_no():
    return Kind("true or false", lambda v, old: v if isinstance(v, bool) else _NO)


def one_of(*names):
    return Kind(", ".join(names[:-1]) + " or " + names[-1], lambda v, old: v if isinstance(v, str) and v in names else _NO)


def number(lo, hi, note=""):
    return Kind("a number from %d to %d%s" % (lo, hi, note and " (%s)" % note), lambda v, old: v if _is_number(v, lo, hi) else _NO, hi)


def whole(lo, hi, note=""):
    return Kind("a whole number from %d to %d%s" % (lo, hi, note and " (%s)" % note),
                lambda v, old: int(v) if _is_number(v, lo, hi) and v == int(v) else _NO, hi)


PERCENT = Kind("0 (off) or a whole number from 10 to 95",
               lambda v, old: int(v) if _is_number(v, 0, 95) and v == int(v) and not 0 < v < 10 else _NO, 95)
BACKENDS = ("mac", "colab", "kaggle")


def _backends(v, old):
    if not isinstance(v, dict) or not all(k in BACKENDS and isinstance(on, bool) for k, on in v.items()):
        return _NO
    return dict(old, **v)


def _https(v, old):
    v = v.strip().rstrip("/") if isinstance(v, str) else None
    # the publish token is sent to this address: https only, so it never travels in clear
    return v if v == "" or v and v.isprintable() and re.match(r"https://[^\s/?#@]+(?:/[^\s?#]*)?$", v, re.I) else _NO


class Setting(object):
    def __init__(self, default, kind, meaning, local=False):
        self.default, self.kind, self.meaning, self.local = default, kind, meaning, local


# The upper ends only keep out what must be a mistake (a number of bytes, 1e300); no machine comes near them.
SETTINGS = {
    "backends": Setting({"mac": True, "colab": True, "kaggle": True},
                        Kind("an object with true or false for mac, colab or kaggle", _backends), "where new work may start"),
    # (8 is a placeholder: the default scales with the machine, see default_ram_headroom_gb)
    "ram_headroom_gb": Setting(8, number(0, 100000), "free memory to keep, in GB"),
    "guard_mode": Setting("growth", one_of("growth", "strict"), "what trips the guard: swap that grows while memory is short, or any"),
    "swap_growth_mb": Setting(64, number(0, 100000000), "swap growth that trips the guard in growth mode, while memory is short"),
    "pause_cloud_on_sleep": Setting(False, yes_no(), "pause cloud jobs too when the machine sleeps"),
    "keep_warm_minutes": Setting(20, number(0, 525600, "0 = release at once"), "how long a paused Colab job keeps its runtime"),
    "stall_steps": Setting(500, number(0, 1000000000, "0 = off"), "steps without a new best before a metric counts as stalled"),
    # (publishing is manual: there is no timed publish, see REMOVED_SETTINGS)
    "public_site_url": Setting("", Kind("an https:// address (or empty)", _https), "the address of your relay"),
    "wake_grace_s": Setting(180, number(0, 86400), "seconds after a wake before leases are reaped"),
    "mac_gpu_slots": Setting(1, whole(0, 1000, "0 = none"), "local GPU jobs at once", LOCAL),
    "fan_limit": Setting("full", one_of("quiet", "balanced", "full", "custom"), "the fan limit, see Core.heat_tick", LOCAL),
    "fan_max_rpm": Setting(3000, whole(1500, 7000), "the limit when fan_limit is custom", LOCAL),
    # caps on what local leases may add up to
    "max_cpu_cores": Setting(0, whole(0, 10000, "0 = no cap"), "cores of all granted local leases together", LOCAL),
    "max_ram_gb": Setting(0, number(0, 100000, "0 = no cap"), "memory of all granted local leases together, in GB", LOCAL),
    "max_mac_jobs": Setting(0, whole(0, 10000, "0 = no cap"), "granted local leases at once", LOCAL),
    "keep_disk_gb": Setting(0, number(0, 100000, "0 = off"), "a job waits while less disk space than this is free, in GB (disk.py)", LOCAL),
    "start_below_pct": Setting(0, PERCENT, "a job waits while other programs use more of the machine, in percent (calm.py)", LOCAL),
    "limit_rules": Setting({}, Kind("an object, see Limits by situation", when.clean), "lower caps by situation, see when.py", LOCAL),
    "cpu_cap_pct": Setting(0, PERCENT, "live CPU cap in percent of the machine", LOCAL),
    "jobs_cap_pct": Setting(0, PERCENT, "the same for loadcap's jobs alone, whatever others use", LOCAL),
    "throttle_agent_children": Setting(True, yes_no(), "Tier 3: agents' busy children get background priority", LOCAL),
    "throttle_agent_duty": Setting(False, yes_no(), "Tier 3: also slice such children", LOCAL),
    "learn_sizes": Setting(True, yes_no(), "size a `loadcap run` without --cpu/--ram by its earlier runs (learned.py)", LOCAL),
    "take_turns": Setting(True, yes_no(), "agents take turns within a priority (order.py). false: age alone", LOCAL),
    "slots": Setting({}, Kind("an object, merged by name", lambda v, old: slots.merged(old, v)),
                     "how many places a named slot has, or its values (slots.py)", LOCAL),
    # Health, plan, facts, recaps and metrics written before the visibility boundary (Core: visibility_boundary)
    # are withheld from the public snapshot: an older version stored them without the "private" of the
    # envelope they came in. True: the user has looked at them and wants them published.
    "publish_pre_2026_11_30": Setting(False, yes_no(), "publish records from before the visibility boundary", LOCAL),
}
LOCAL_SETTINGS = {k for k, s in SETTINGS.items() if s.local}
# In answers, and not settings: a client that sends back what it got did nothing wrong
ANSWER_ONLY = ("approx_command", "finds_sizes", "ram_total_gb", "ignored")


def defaults():
    return {k: copy.deepcopy(s.default) for k, s in SETTINGS.items()}


def clean(key, value, old):
    """The value to store for a known key, or ApiError(400) with one line. old: what is in force (backends are merged)."""
    kind = SETTINGS[key].kind
    v = kind.clean(value, old)
    if v is _NO:
        raise ApiError(400, "%s must be %s" % (key, kind.allowed))
    return v


def stored(rows):
    """(key, value) as they are in the database -> ({key: value} of the good ones, [what is wrong with the others]).
    An older version let some values through that nothing can work with: they count as the default. It had no upper ends
    either: a number above one was meant as "never" or "no limit", so the largest that is allowed counts."""
    good, wrong = {}, []
    for k, v in rows:
        if k in SETTINGS:
            most = SETTINGS[k].kind.most
            if most is not None and isinstance(v, (int, float)) and v > most:
                v = most
            try:
                good[k] = clean(k, v, copy.deepcopy(SETTINGS[k].default))
            except ApiError as e:
                wrong.append("the stored %s is %.60r, so the default counts: %s" % (k, v, e.msg))
    return good, wrong


def ignored(patch):
    """The keys of a PUT /settings that are no settings, for its answer."""
    return sorted(k for k in patch if k not in SETTINGS and k not in ANSWER_ONLY)
