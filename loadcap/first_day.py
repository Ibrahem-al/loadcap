"""What somebody who has just installed loadcap will see of it, for the end of `loadcap init` and `loadcap doctor`.

Often nothing: builds that fit start at once, as they did before. Whoever isn't told waits for an effect that can't come on
this computer. So this says how many builds fit here, and how to keep a part of it free. `loadcap doctor` says it only until the first job."""
from . import limits_cmd, report, run_wait, usual_sizes

BUILD = "npm run build"


def _fit(st):
    """(how many such builds fit at once now, the cores and GB of one)"""
    cores, ram = usual_sizes.COMMAND_DEFAULTS[tuple(BUILD.split())]
    cores = min(cores, st["mac"]["cores"])
    n = int(min(st["free"]["cpu_cores"] // cores, st["free"]["ram_gb"] // ram))
    most = most_jobs(st)
    return min(n, most) if most else n, cores, ram


def most_jobs(st):
    return st["limits"]["now"]["max_mac_jobs"]


def _seen():
    """Can loadcap tell here whether somebody uses the computer?"""
    from .core import when
    try:
        return when.somebody() is not None
    except Exception:           # (no logind, no ioreg)
        return False


def lines(st, always=False):
    """[] once there was a job of the user's own (not with always: for `loadcap init`, which the README sends people to for this), or when nothing can start now: then `loadcap status` has more to say."""
    if not st.get("free") or limits_cmd.closed(st):
        return []
    if not always and (st.get("jobs_left_out") or not all(map(report.of_doctor, st.get("jobs") or []))):
        return []
    n, cores, ram = _fit(st)
    out = ["What you will notice: a build such as `%s` asks for up to %s the first time, later for what it used. Free for jobs now: %s and %g GB." % (
        BUILD, run_wait.size(cores, ram), run_wait.cores(st["free"]["cpu_cores"]), st["free"]["ram_gb"])]
    if n > 1:
        out.append("  So %d of them start at once, as without loadcap. One more would wait." % n)
    elif not n and st["free"]["cpu_cores"] >= cores and not most_jobs(st):
        out.append("  That is less than it asks for. With no other job it starts with less, at once or after a short wait, or it waits until there is more, "
                   "and says so. Two at once take turns.")
    else:
        out.append("  So they take turns: while one runs, the next one waits and says for what.")
    limits = st.get("limits") or {}
    if not any((limits.get("now") or {}).values()) and not (st.get("settings") or {}).get("limit_rules"):
        out.append("  To keep half of the computer for yourself%s: loadcap limits %s50%% (more builds may wait then, and those that run are slowed above half of the CPU)" % (
            (" while you use it", "when active ") if _seen() else ("", "")))
    return out
