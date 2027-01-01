"""`loadcap limits`: everything that limits jobs now, in one table, and the way to change it.

The table is a list of rows. Another limit gets its own line by adding a function to ROWS: it takes what the coordinator
says (GET /state) and returns row(...), or None to leave the line out.
"""
import argparse
import json
import os
import re
import sys

from . import job_words, run_limits, run_memory, run_wait, sandbox_status
from .job_words import count

# setting: (its option, its name, its unit, how a rule says it)
LIMITS = {
    "max_cpu_cores": ("--cpu", "CPU cores", "", "%g CPU cores"),
    "max_ram_gb": ("--ram", "Memory", "GB", "%g GB of memory"),
    "max_mac_jobs": ("--jobs", "Jobs at once", "", "%g jobs at once"),
    "ram_headroom_gb": ("--keep-ram", "Memory kept free", "GB", None),
    "keep_disk_gb": ("--keep-disk", "Disk kept free", "GB", None),
    "start_below_pct": ("--start-below", "New jobs start below", "%", None),
    "cpu_cap_pct": ("--cap", "Live CPU target", "%", "live CPU target %g%%"),
    "jobs_cap_pct": ("--cap", "Live CPU target, jobs only", "%", "live CPU target %g%%, jobs only")}
FLAG, WHAT, UNIT = ({k: v[i] for k, v in LIMITS.items()} for i in range(3))
LIVE_CAPS = ("cpu_cap_pct", "jobs_cap_pct")                     # (they slow the jobs that run)
KEEP = ("ram_headroom_gb", "keep_disk_gb", "start_below_pct")       # (always count; a rule by situation can't set them)
TURNS = {True: "agents take turns", False: "oldest first"}      # (setting take_turns: who is next within a priority)
OLDER = "the coordinator that runs is older than this command. Restart it: loadcap shutdown, then loadcap start"
USAGE = "expected nothing, a part of this computer such as 50%, `reset`, or `when SITUATION 50%|off` (active, battery, or hours such as 22:00-07:00)"
EPILOG = """examples:
  loadcap limits 50%                   at most half of the computer for all jobs
                                       together: cores, memory and live CPU use
  loadcap limits when active 50%       only while you use the computer
  loadcap limits when active off       remove that rule
  loadcap limits reset                 take off all of it, and every other limit
                                       but the fan limit and one job's own

exact numbers:
  loadcap limits --cpu 12 --ram 40GB   all jobs together may ask for this much
  loadcap limits --keep-cpu 4 --keep-ram 8GB       what stays free for you
  loadcap limits --jobs 3              at most 3 jobs at once
  loadcap limits --keep-disk 10GB      new jobs wait while less disk is free
  loadcap limits --start-below 70      new jobs wait while other programs use
                                       more than 70% of the CPU
  loadcap limits when battery --jobs 1
  loadcap limits when 09:00-18:00 50% --ram 16GB   --ram counts, not its half
  loadcap limits --cpu off --ram off --cap off     take off what 50% has set
  loadcap limits --job j_1a2b --max-cpu 4          one running job
  loadcap limits --turns off           who asked first is next, not agents in turn

A situation is active (keyboard or mouse used in the last 5 minutes),
battery, or hours in local time. Its limits only count while it lasts.

The smallest limit in force counts. A request above a limit that is always
there is refused (exit code 1); above a rule by situation it waits. A lower
--cpu, --ram or --jobs never stops or slows a running job. --cap slows them
(see loadcap cap), and so does 50%."""


# --------------------------------------------------------------------------------------------------- the table
QUEUE, LIVE, JOB = "Queue totals", "Live CPU target", "This job"      # (the same words as everywhere in loadcap)


def row(key, group, what, limit, unit, source, change, asked=None, used=None, used_words=None):
    """group: the heading it stands under; a row without a `what` is its heading's own. limit: a number or None (no
    limit). asked, used: numbers, None when that means nothing here. used_words: shown instead of `used` and its unit.
    source: where the limit comes from. change: the command or file that sets it."""
    return {"key": key, "group": group, "what": what, "limit": limit, "unit": unit, "asked": asked, "used": used,
            "used_words": used_words, "source": source, "change": change}


def _held(st):
    return [l for l in st.get("leases") or [] if l.get("status") == "granted" and l.get("backend") == "mac"]


def _waiting(st):
    return [l for l in st.get("queue") or [] if l.get("backend") == "mac"]       # (in its order)


def _count(st):
    """How many jobs run, wait and so on, as in `loadcap status`."""
    return job_words.counts(st.get("jobs") or [], st.get("leases") or [])


def _paused(st):
    return {j["id"] for j in st.get("jobs") or [] if j["state"] == "paused"}


def requested(st, field):
    return sum(l.get(field) or 0 for l in _held(st))


def _asked(st, field):
    return round(requested(st, field), 1)


def _used(st, field):
    """What the running jobs use together: {used, used_words}, for row(). A job that isn't measured (yet) is not counted as
    zero: then it is "at least" the sum of the others, or not known at all."""
    use = {j["id"]: j.get("use") or {} for j in st.get("jobs") or []}
    # (a job with two leases counts once, a lease without a job is not known)
    all_ = [use.get(jid, {}).get(field) for jid in {l.get("job_id") or l["id"] for l in _held(st)}]
    known = [v for v in all_ if v is not None]
    if all_ and not known:
        return {}
    used = round(sum(known), 1)
    return {"used": used, "used_words": "at least %g" % used + (" GB" if field == "used_ram_gb" else "") if len(known) < len(all_) else None}


def amount(key, v):
    if key == "max_ram_gb" and v:
        return run_wait.ram_limit(v)
    return _number(v, UNIT[key]) if v or key == "ram_headroom_gb" else "off" if key == "start_below_pct" else "no limit"


def _source(st, key, otherwise):
    rule = st["limits"]["by"].get(key)
    if rule:
        mine = st["settings"][key]
        return "your rule `when %s`%s" % (rule, "; permanent cap %s" % amount(key, mine) if mine else "")
    return "set by you" if st["settings"][key] else otherwise


def _room(st, cap=None):
    """The amount shown by limits must itself fit when requested with --ram."""
    total, keep = st["mac"]["ram_total_gb"], st["settings"].get("ram_headroom_gb") or 0
    if cap and cap + keep <= total:          # a cap in MB can be more precise than the displayed room
        return cap
    room = round(total - keep, 2)
    return max(0, round(room - 0.01, 2) if room + keep > total else room)


def totals(st):
    """What all jobs together can get now. {setting: (how much, does a limit of the user bound it?, that limit or None)}
    A limit above what the machine has bounds nothing. (`loadcap top` shows the same; it also works with a coordinator that
    is too old for this command.)"""
    now_ = (st.get("limits") or {}).get("now") or st["settings"]
    there = {"max_cpu_cores": st["mac"]["cores"], "max_ram_gb": _room(st, now_.get("max_ram_gb"))}
    return {k: (min(now_.get(k) or v, v), 0 < (now_.get(k) or 0) <= v, now_.get(k) or None) for k, v in there.items()}


def _total(st, setting, field, all_words, change):
    most, mine, cap = totals(st)[setting]
    source = _source(st, setting, all_words) if mine or not cap else "%s; your limit is %s" % (all_words, amount(setting, cap))
    return row(field, QUEUE, WHAT[setting], most, UNIT[setting], source, change, asked=_asked(st, field), **_used(st, "used_" + field))


def _default_keep(st):
    return st["settings"]["ram_headroom_gb"] == st["limits"]["default_headroom_gb"]


def cores(st):
    return _total(st, "max_cpu_cores", "cpu_cores", "all this machine has", "loadcap limits --cpu N")


def memory(st):
    return _total(st, "max_ram_gb", "ram_gb", "all but the memory kept free", "loadcap limits --ram GB")


def jobs(st):
    return row("jobs", QUEUE, WHAT["max_mac_jobs"], st["limits"]["now"]["max_mac_jobs"] or None, "",
               _source(st, "max_mac_jobs", "not set"), "loadcap limits --jobs N", asked=len(_held(st)))


def kept_free(st):
    return row("keep_ram_gb", QUEUE, WHAT["ram_headroom_gb"], st["settings"]["ram_headroom_gb"], "GB",
               "default for this machine" if _default_keep(st) else "set by you", "loadcap limits --keep-ram GB",
               used_words="%.1f GB free" % st["mac"]["ram_available_gb"])


def _disk_free():
    from .core import disk
    try:
        return disk.measure(os.path.expanduser("~"))["free"]
    except (OSError, ValueError, KeyError):
        return None


def disk_kept_free(st):
    """(What is free: on the volume of the home folder, where it counts for every job. Measured here, not by the coordinator.)"""
    from .core import disk
    keep, free = st["settings"].get("keep_disk_gb") or None, _disk_free()
    return row("keep_disk_gb", QUEUE, WHAT["keep_disk_gb"], keep, "GB", "set by you" if keep else "not set", "loadcap limits --keep-disk GB",
               used_words="not known" if free is None else disk.size(free, down=True) + " free")


def start_below(st):
    most, use = st["settings"].get("start_below_pct") or None, st["cpu_cap"].get("others_pct")
    return row("start_below_pct", QUEUE, WHAT["start_below_pct"], most, "%", "set by you" if most else "not set", "loadcap limits --start-below PERCENT",
               used=None if use is None else round(use), used_words="not known" if use is None else None)


def gpu(st):
    slots = st["settings"]["mac_gpu_slots"]
    return row("gpu_jobs", QUEUE, "GPU jobs at once", slots, "", "default" if slots == 1 else "set by you",
               "mac_gpu_slots (docs/configuration.md)", asked=sum(1 for l in _held(st) if l.get("gpu")))


def speed(st):
    cap = st["limits"]["now"].get("cpu_cap_pct", st["cpu_cap"].get("limit_pct")) or None
    return row("cpu_pct", LIVE, "", cap, "%", _source(st, "cpu_cap_pct", "not set"), "loadcap cap 50", used=st["mac"].get("cpu_pct"))


def speed_of_jobs(st):
    cap = st["limits"]["now"].get("jobs_cap_pct") or None
    return row("jobs_cpu_pct", WHAT["jobs_cap_pct"], "", cap, "%", _source(st, "jobs_cap_pct", "not set"), "loadcap cap 50 --jobs-only",
               used=st["cpu_cap"]["jobs"]["used_pct"] if cap else None)


def fan(st):
    rpm, fans = st["heat"].get("limit_rpm") or None, st["mac"].get("fans") or []
    return row("fan_rpm", "Fan speed", "", rpm, "RPM",
               "not set" if not rpm else "set by you" if fans else "set by you; no effect without fan readings",
               "loadcap fan quiet", used=max(f["rpm"] for f in fans) if fans else None, used_words=None if fans else "not known")


def order(st):
    return row("order", "Next in the queue", "", None, "", TURNS[st["settings"]["take_turns"]], "loadcap limits --turns on|off")


def _each_run(key, what, unit, option):
    """(In config.json and not in the coordinator: `loadcap run` reads it.)"""
    most, source = None, "not set"
    try:
        most = run_memory.default(key, unit or "cores")
        source = "%s in config.json" % key if most else source
    except ValueError as e:
        source = "not readable: %s" % e
    return row(key, JOB, what, most, unit, source, "%s in config.json, or loadcap run %s" % (key, option))


ALWAYS = ("cpu_cores", "ram_gb", "jobs")      # (rows that the table has also when nobody has set a limit)
UNSET = ("not set", "default", "default for this machine", TURNS[True])
ROWS = [cores, memory, jobs, kept_free, disk_kept_free, start_below, gpu, order, speed,
        lambda st: speed_of_jobs(st) if st["limits"]["now"].get("jobs_cap_pct") else None, fan,
        lambda _st: _each_run(run_memory.CPU_KEY, "CPU cores of each run", "", "--max-cpu N"),
        lambda _st: _each_run(run_memory.KEY, "Memory of each run", "GB", "--max-ram GB"),
        lambda _st: _each_run(run_memory.TIME_KEY, "Time of each run", "min", "--max-time 40m")]
BY_SETTING = {"max_cpu_cores": cores, "max_ram_gb": memory, "max_mac_jobs": jobs, "ram_headroom_gb": kept_free,
              "keep_disk_gb": disk_kept_free, "start_below_pct": start_below, "cpu_cap_pct": speed, "jobs_cap_pct": speed_of_jobs}


def closed(st):
    """What keeps every new job waiting now, whatever its size."""
    out = []
    if not (st["settings"].get("backends") or {}).get("mac", True):
        out.append("local jobs are switched off in the settings")
    guard, heat = st.get("guard") or {}, st.get("heat") or {}
    if guard.get("status") == "tripped":
        out.append("the memory guard is active: %s" % guard.get("reason"))
    if heat.get("status") == "over":
        out.append("the fans are over your limit")
    return out


def free(st):
    """For `loadcap status`: what a new job can get now. (A coordinator that is too old for this command doesn't say it.)"""
    if not st.get("free"):
        return ""
    most = st["limits"]["now"]["max_mac_jobs"]
    return " | Free for jobs: " + ("nothing" if closed(st) else "nothing, at most %s at once" % count(most, "job") if 0 < most <= len(_held(st)) else
                                   "%s, %g GB" % (run_wait.cores(st["free"]["cpu_cores"]), st["free"]["ram_gb"]))


def _caps(caps):
    single = {("max_mac_jobs", 1): "1 job at once", ("max_cpu_cores", 1): "1 CPU core"}
    return ", ".join(single.get((k, caps[k])) or words % caps[k] for k, (_, _, _, words) in LIMITS.items() if words and caps.get(k))


def changed(before, after, keys):
    """For Activity: what these settings are now. A limit and a rule say it in words, any other setting is only named."""
    out = []
    for k in keys:
        if k == "limit_rules":
            was, now_ = (s.get(k) or {} for s in (before, after))
            rules = ["when %s: %s" % (n, _caps(now_.get(n) or {}) or "no rule") for n in list(now_) + [n for n in was if n not in now_]
                     if was.get(n) != now_.get(n)]
            out += rules or [k]
        else:
            out.append("%s: %s" % (WHAT[k], amount(k, after[k])) if k in WHAT else k)
    return "; ".join(out)


def by_rule(st):
    """For `loadcap status`: the queue totals that a rule sets now, or None. (`loadcap limits` shows the others.)"""
    limits = st.get("limits") or {}
    rules = {}
    for k, name in (limits.get("by") or {}).items():
        if name and k not in LIVE_CAPS:         # (those: live_lines)
            rules.setdefault(name, {})[k] = limits["now"][k]
    return "%s now: %s" % (QUEUE, "; ".join("%s (your rule `when %s`)" % (_caps(c), n) for n, c in rules.items())) if rules else None


def live_lines(st):
    """The live CPU targets, who set them and what they do now. (Also one that is off, while jobs are still slowed.)"""
    out, both = [], st.get("cpu_cap") or {}
    for key, cap, of in (("cpu_cap_pct", both, "of the whole computer"), ("jobs_cap_pct", both.get("jobs") or {}, "of the computer")):
        by, does = ((st.get("limits") or {}).get("by") or {}).get(key), cap.get("action")
        if cap.get("limit_pct"):
            out.append("%s: %g%% %s (%s)%s" % (WHAT[key], cap["limit_pct"], of, "your rule `when %s`" % by if by else "set by you",
                                               ". Now: %s" % does if does else ""))
        elif cap.get("active"):
            out.append("%s: off, but jobs are still slowed%s" % (WHAT[key], " (%s)" % does if does else ""))
    return out


def _force(r):
    return r["why"] if r["in_force"] is None else ("in force: " if r["in_force"] else "not now: ") + r["why"]


def _number(v, unit):
    return "-" if v is None else "%g%s%s" % (v, "" if unit in ("", "%") else " ", unit)


def _limit(r):
    if r["key"] == "ram_gb" and r["limit"] is not None:
        return run_wait.ram_limit(r["limit"])
    return {"keep_disk_gb": "off", "start_below_pct": "off", "order": "-"}.get(r["key"], "no limit") if r["limit"] is None else _number(r["limit"], r["unit"])


def _show_table(rows):
    lines, group = [("", "ASKED", "USED", "LIMIT", "WHERE THE LIMIT COMES FROM")], None
    for r in rows:
        if r["what"] and r["group"] != group:
            lines.append((r["group"], "", "", "", ""))
        group = r["group"]
        lines.append(("  " + r["what"] if r["what"] else group, _number(r["asked"], r["unit"]),
                      r["used_words"] or _number(r["used"], r["unit"]), _limit(r), r["source"]))
    wide = [max(len(line[i]) for line in lines) for i in range(4)]
    for line in lines:
        print("  ".join([line[i].ljust(wide[i]) for i in range(4)] + [line[4]]).rstrip())


def show(st, rows, everything=False):
    print("What limits loadcap's jobs now (this machine: %g CPU cores, %g GB of memory)" % (
        st["mac"]["cores"], round(st["mac"]["ram_total_gb"], 1)))
    for line in lock_lines(st):
        print(line)
    print()
    shown = [r for r in rows if everything or r["key"] in ALWAYS or r["source"] not in UNSET]
    _show_table(shown)
    print("\nQueue totals: what all jobs together may ask for. When full, new jobs wait.")
    if any(r["key"] in ("cpu_pct", "jobs_cpu_pct") for r in shown):
        print("Live CPU target: percent of the whole machine. Running jobs are slowed to stay\nunder it (loadcap cap).%s" % (
            " Jobs only: what they together get at most,\nwhatever other programs use." if st["limits"]["now"].get("jobs_cap_pct") else ""))
    for why in closed(st):
        print("\nNothing new starts now: %s" % run_wait.plain(why, 200))
    if (st.get("guard") or {}).get("status") == "tripped" or (st.get("heat") or {}).get("status") == "over":
        print("Jobs that wait start by themselves once that is over.")
    if everything or st["limits"]["rules"]:
        print("\nRules by situation:" + ("" if st["limits"]["rules"] else " none"))
    for r in st["limits"]["rules"]:
        print("  when %-12s %s  [%s]" % (r["when"], _caps(r["caps"]), _force(r)))
    n = _count(st)
    print("\nJobs: %s%s" % (job_words.count_line(n), " (why: loadcap status)" if n["waiting"] else ""))
    if any(l.get("job_id") in _paused(st) for l in _held(st)):
        print(job_words.KEPT)
    if not everything:
        print("Can also be set (live CPU use, free disk, rules, each run): loadcap limits --all")
    print("Change a limit: loadcap limits --help")


LOCKED = "Locked in config.json%s: they can be made stricter, not looser."


def lock_lines(st):
    from .core.config import LIMITS_LOCKED      # (what config.json says now; the coordinator read it when it started)
    locked, problem = st["limits"].get("locked"), st["limits"].get("lock_problem")
    out = [LOCKED % (" (%s)" % problem if problem else "")] if locked else []
    if bool(locked) != LIMITS_LOCKED:
        out.append("note: config.json %s; that counts after a restart: loadcap shutdown, then loadcap start" % (
            "no longer locks them" if locked else "says limits_locked"))
    return out


def show_short(n, ago, as_json):
    """The view from an agent's sandbox. n: the numbers of sandbox_status.LIMITS."""
    source = "not said in an agent's sandbox"
    rows = [row("cpu_cores", QUEUE, WHAT["max_cpu_cores"], n["cores_limit"], "", source, None, asked=n["cores_asked"]),
            row("ram_gb", QUEUE, WHAT["max_ram_gb"], n["ram_limit"], "GB", source, None, asked=n["ram_asked"]),
            row("jobs", QUEUE, WHAT["max_mac_jobs"], n["jobs_limit"] or None, "", source, None, asked=n["jobs"]),
            row("keep_ram_gb", QUEUE, WHAT["ram_headroom_gb"], n["keep_free_gb"], "GB", source, None)]
    if as_json:         # (null: not known in here)
        print(json.dumps({"schema": 1, "limits": rows, "rules": None, "nothing_starts": None, "running": n["jobs"], "waiting": None,
                          "locked": n["locked"]}, indent=2))
        return
    print("Short view from inside this agent's sandbox, written %s ago (`loadcap limits` in a terminal shows more)" % ago)
    print("This machine: %g CPU cores, %g GB of memory\n" % (n["cores"], n["ram_gb"]))
    print("  %-16s  %-8s  LIMIT NOW" % ("QUEUE TOTALS", "ASKED"))
    for r in rows:
        print("  %-16s  %-8s  %s" % (r["what"], _number(r["asked"], r["unit"]), _limit(r)))
    if n["locked"]:
        print("\n" + LOCKED % "")


# ----------------------------------------------------------------------------------------------------- changing it
def _label(st, l):
    j = next((j for j in st.get("jobs") or [] if j["id"] == l.get("job_id")), {})
    return "'%s'" % run_wait.plain(j.get("label") or "a job")


def _started(st, held):
    """`Running: 2 jobs`, `Running: 1 job, paused: 1 job`"""
    paused = sum(1 for l in held if l.get("job_id") in _paused(st))
    return ", ".join("%s: %s" % (what, count(n, "job")) for what, n in (("running", len(held) - paused), ("paused", paused)) if n).capitalize()


def _targets_off(st):
    """Include a target that would take over as soon as a stricter one is removed."""
    off = ["loadcap cap off"] if any(st["settings"].get(k) for k in LIVE_CAPS) else []
    return off + ["loadcap limits when %s --cap off" % r["when"] for r in st["limits"]["rules"]
                  if r["in_force"] and any(r["caps"].get(k) for k in LIVE_CAPS)]


def _live(st, name, given):
    """After a change of the live CPU target (of the situation `name`): what it does, and what to do when it holds the jobs back
    too much."""
    cap, others, out = st["cpu_cap"], st["cpu_cap"].get("others_pct") or 0, []
    if given.get("jobs_cap_pct"):
        out.append("%she jobs together get at most %g%% of the computer, whatever your other programs use. Jobs that run already are slowed too."
                   % ("While it lasts, t" if name else "T", given["jobs_cap_pct"]))
    if given.get("cpu_cap_pct"):
        out.append("While %sthe whole computer uses more than %g%%, loadcap slows its jobs, also those that run already." % (
            "it lasts and " if name else "", given["cpu_cap_pct"]))
    if any(r["when"] == name and not r["in_force"] for r in st["limits"]["rules"]):
        return out                              # (what happens now has nothing to do with it)
    out += ["Now: %s." % c["action"] for c in (cap, cap.get("jobs") or {}) if c.get("limit_pct") and c.get("action")]
    if not any(given.get(k) for k in LIVE_CAPS):
        off = _targets_off(st)
        if off:
            why = "A rule still holds one." if len(off) == 1 and off[0] != "loadcap cap off" else "A live CPU target is still set."
            out.append(why + " Take it off: " + ", ".join(off))
    if given.get("cpu_cap_pct") and others >= given["cpu_cap_pct"]:
        other = (name and st["settings"].get("cpu_cap_pct")) or any(
            r["in_force"] and r["when"] != name and r["caps"].get("cpu_cap_pct") for r in st["limits"]["rules"])
        tip = "To count only jobs for this target (another target still covers the whole computer)" if other else \
            "To give the jobs a share of their own, whatever your other programs use"
        out.append("%s: loadcap %s %g --jobs-only" % (tip, "limits when %s --cap" % name if name else "cap", given["cpu_cap_pct"]))
    return out


def effects(before, after, live=False):
    """The lines about the jobs that run and wait, once the limits have changed. live: the live CPU target has, which also
    counts for those that run."""
    held, was = _held(after), {l["id"] for l in _waiting(before)}
    now_, out = after["limits"]["now"], []
    old = [l for l in held if l["id"] not in was]
    over = {key: words for words, use, key in (
        ("%g CPU cores" % _asked(after, "cpu_cores"), _asked(after, "cpu_cores"), "max_cpu_cores"),
        ("%g GB" % _asked(after, "ram_gb"), _asked(after, "ram_gb"), "max_ram_gb"),
        (count(len(held), "job"), len(held), "max_mac_jobs")) if now_[key] and use > now_[key]}
    short = after["settings"]["ram_headroom_gb"] > after["mac"]["ram_available_gb"]      # (the memory guard may stop them: _notes)
    if over:
        until = "there is room" if any(after["limits"]["by"].get(k) for k in over) else "enough of them have ended"
        out.append("%s over the limit (%s). %s jobs wait until %s." % (
            _started(after, held), ", ".join(over.values()), "New" if short else "They go on; new", until))
    elif old:
        out.append(_started(after, old) + ("." if live or short else ", not affected."))
    started = [l for l in held if l["id"] in was]
    if started:
        out.append("Started now: %s." % ", ".join(_label(after, l) for l in started))
    for l in after.get("leases") or []:
        if l["id"] in was and l["status"] == "refused":
            out.append("Refused, as it can never start now: %s (%s)." % (_label(after, l), run_wait.plain(l["reason"], 200)))
    waiting = [l for l in _waiting(after) if l.get("job_id") not in _paused(after)]
    if waiting:
        out.append("Waiting: %s; the first, %s: %s" % (count(len(waiting), "job"), _label(after, waiting[0]), ", ".join(
            filter(None, (run_wait.said(waiting[0]["reason"]), run_wait.needs(waiting[0]))))))
    return out or ["No job runs or waits now; this counts for the next one."]


def ends(st, patch):
    """What a permanent change does to jobs that wait, said before it is made: those that ask for more than it leaves can never
    start, so they are ended. (A size that loadcap guessed is cut to the limit instead, and a rule by situation ends nothing.)"""
    new = dict(st["settings"], **patch)
    if new.get("ram_headroom_gb") is None:
        new["ram_headroom_gb"] = st["limits"]["default_headroom_gb"]
    room = {"cpu_cores": new["max_cpu_cores"] or float("inf"),
            "ram_gb": min(new["max_ram_gb"] or float("inf"), st["mac"]["ram_total_gb"] - new["ram_headroom_gb"])}
    lost = [l for l in _waiting(st) if any((l.get(k) or 0) > most and k not in (l.get("guessed") or "").split(",") for k, most in room.items())]
    if not lost:
        return []
    out = ["This ends %s that could never start then:" % ("a waiting job" if len(lost) == 1 else "%d waiting jobs" % len(lost))]
    out += ["  %s (%s%s and %g GB)" % (_label(st, l), "%s, " % l["job_id"] if l.get("job_id") else "", run_wait.cores(l["cpu_cores"] or 0),
                                       round(l["ram_gb"] or 0, 1)) for l in lost]
    flags = " ".join("%s %g" % (FLAG[k], patch[k]) for k in ("max_cpu_cores", "max_ram_gb", "max_mac_jobs") if patch.get(k))
    if flags:
        out.append("  For a limit that is over again by itself, so that such jobs only wait: loadcap limits when 09:00-18:00 %s" % flags)
    return out


def _notes(st, caps, name):
    """What a user may not expect from the values just given (name: the situation of a rule, or None)."""
    permanent, out, have = name is None, [], {"max_cpu_cores": st["mac"]["cores"], "max_ram_gb": _room(st)}
    for k, v in caps.items():
        if not v or k in KEEP or k == "take_turns":
            continue
        mine = 0 if permanent else st["settings"][k]
        if k == "jobs_cap_pct" and not permanent:       # (a target for the whole computer holds the jobs under it too)
            mine = min([v for v in (mine, st["settings"]["cpu_cap_pct"]) if v] or [0])
        if mine and v >= mine:
            out.append("note: %s %s limits nothing further: your limit at all times is %s, and the smallest one counts" % (
                FLAG[k], amount(k, v), amount(k, mine)))
        elif k == "max_ram_gb" and v + st["settings"]["ram_headroom_gb"] < st["mac"]["ram_total_gb"]:
            continue                        # compare the actual capacity before rounding it for the message
        elif v >= have.get(k, float("inf")):
            out.append("note: %s %s limits nothing: this machine has %s%s" % (
                FLAG[k], amount(k, v), amount(k, have[k]), " besides the memory kept free" if k == "max_ram_gb" else ""))
        else:
            continue
        if ":" in (name or ""):        # (hours. 18 cores at night: what counts is to have fewer by day)
            other = "-".join(reversed(name.split("-")))
            out.append("note: to allow more then than at other times, limit the other times%s: loadcap limits when %s %s N" % (
                " instead" if not mine else ", and take off the limit at all times (loadcap %s off)" % (
                    "cap" if k in LIVE_CAPS else "limits " + FLAG[k]), other, FLAG[k]))
    if (caps.get("ram_headroom_gb") or 0) > st["mac"]["ram_available_gb"]:
        out.append("note: only %.1f GB is free now, less than you want to keep free: %s" % (
            st["mac"]["ram_available_gb"], "the memory guard may stop running jobs" if _held(st) else "new jobs wait until more is free"))
    if caps.get("start_below_pct"):
        out.append("note: new jobs wait while other programs use more than %d%% of the CPU, on average over half a minute. If that lasts, one "
                   "job starts every 5 min" % caps["start_below_pct"])
    if caps.get("keep_disk_gb"):
        free = _disk_free()
        if free is not None and free < caps["keep_disk_gb"]:
            out.append("note: less than that is free now (%s): new jobs wait until more is free" % disk_kept_free(st)["used_words"])
        out.append("note: checked before a job starts, on its volume and on the one of your home folder; running jobs go on when the "
                   "disk fills up")
    return out


def _undo(before, name, settings):
    """Restore only the named limits: somebody may have added others to a new rule since."""
    old = before["settings"]["limit_rules"].get(name, {}) if name else before["settings"]
    flags = ["--turns " + _on_off(old) if k == "take_turns" else
             "%s %s" % (FLAG[k], "auto" if k == "ram_headroom_gb" and _default_keep(before) else
                        "%.10g" % old[k] if old.get(k) or k == "ram_headroom_gb" else "off") for k in settings if k not in LIVE_CAPS]
    if any(k in LIVE_CAPS for k in settings):       # (one option for the two)
        flags.append("--cap %s" % ("%d --jobs-only" % old["jobs_cap_pct"] if old.get("jobs_cap_pct") else old.get("cpu_cap_pct") or "off"))
    if not name and set(settings) <= set(LIVE_CAPS):
        return "loadcap " + " ".join(flags).lstrip("-")
    return "loadcap limits %s%s" % ("when %s " % name if name else "", " ".join(flags))


def _on_off(settings):
    return "on" if settings["take_turns"] else "off"


def _in_force(before, after, settings):
    """A line for each of these settings: what counts now, and what did before."""
    # (of the two live targets the one that there is or was, and the first of them when there is neither)
    there = [k for k in settings if k in LIVE_CAPS and any(BY_SETTING[k](st)["limit"] for st in (before, after))] or LIVE_CAPS[:1]
    out = []
    for k in settings:
        if k in LIVE_CAPS and k not in there:
            continue
        if k == "take_turns":
            now_, was = (_on_off(st["settings"]) for st in (after, before))
            line = "--turns %s (%s): now in force" % (now_, TURNS[now_ == "on"])
        else:
            old, new = BY_SETTING[k](before), BY_SETTING[k](after)
            now_, was = _limit(new), _limit(old)
            line = "%s: %s now in force (%s)" % (WHAT[k], now_, new["source"])
        out.append(line + ("" if now_ == was else ", was " + was))
    return out


def _part_words(caps, st):
    """What `loadcap limits 50%` has set, in one sentence."""
    has = {"max_cpu_cores": (st["mac"]["cores"], "cores"), "max_ram_gb": (st["mac"]["ram_total_gb"], "GB")}
    ask = " and ".join("%g of %g %s" % (caps[k], round(n, 1), unit) for k, (n, unit) in has.items() if caps.get(k))
    does = ["may ask for " + ask] if ask else []
    if caps.get("max_mac_jobs"):
        does.append("run at most %d at once" % caps["max_mac_jobs"])
    if caps.get("jobs_cap_pct"):
        does.append("are slowed when they use more than %g%% of the CPU" % caps["jobs_cap_pct"])
    if caps.get("cpu_cap_pct"):
        does.append("are slowed while the whole computer uses more than %g%% of the CPU" % caps["cpu_cap_pct"])
    return "loadcap's jobs together " + (", ".join(does[:-1]) + ", and " if does[1:] else "") + (does or ["have no limit from this setting"])[-1]


def _change(api, patch, name=None):
    """Sets it and reads it back. -> the new state, or None when the coordinator didn't take it."""
    api("PUT", "/settings", {"limit_rules": {name: patch}} if name else patch)
    after = api("GET", "/state")
    new = after["settings"]
    if name:
        rule = new["limit_rules"].get(name) or {}       # (somebody else may have added to it meanwhile)
        ok = all((rule.get(k) or 0) == (v or 0) for k, v in patch.items()) if patch else not rule
    else:
        ok = all(new.get(k) == v if v is not None else not new.get(k) if k == "limit_rules" else _default_keep(after)
                 for k, v in patch.items())
    if ok:
        return after
    print("loadcap limits: " + ("the coordinator didn't take this change; `loadcap limits` shows what counts" if name or all(k in new for k in patch) else
                                OLDER), file=sys.stderr)
    return None


def _part_answer(after, name, rule, patch):
    if name:
        out = ["when %s: %s" % (name, "%s\n%s" % (_part_words(rule["caps"], after), _force(rule).capitalize()) if rule else "no rule")]
        if not rule or not rule["in_force"]:
            return out
        patch = dict(patch, **rule["caps"])       # keep the options explicitly turned off, too
    else:
        out = ["From now on %s." % _part_words({k: after["settings"].get(k) for k in patch}, after)]
    now_ = after["limits"]["now"]
    lower = {k: now_[k] for k in patch if 0 < (now_.get(k) or 0) < (patch[k] or 0)}
    if lower:
        out.append("Now a lower limit counts: %s (`loadcap limits` shows where it comes from)" % _caps(lower))
    remaining = {k: now_[k] for k in patch if now_.get(k) and not patch[k]}
    if remaining:
        out.append("Still in force: %s (`loadcap limits` shows where it comes from)" % _caps(remaining))
        if any(k in remaining for k in LIVE_CAPS) and not any(patch.get(k) for k in LIVE_CAPS):
            out.append("Take it off: " + ", ".join(_targets_off(after)))
    return out


def _set(before, name, patch, api, said=None, part=False):
    """name: None for the limits that always count, else the situation of a rule. patch None: remove that rule. said: printed first,
    once it has been taken. part: it was `loadcap limits 50%`, so the answer is short."""
    settings = list(before["settings"]["limit_rules"].get(name) or {}) if patch is None else list(patch)
    for line in ends(before, patch) if name is None else ():
        print(line, flush=True)
    after = _change(api, patch, name)
    if after is None:
        return 1
    rule = next((r for r in after["limits"]["rules"] if r["when"] == name), None)
    live, notes = any(k in LIVE_CAPS for k in settings), _notes(after, patch or {}, name)
    if part:
        out = _part_answer(after, name, rule, patch) + notes + (effects(before, after, live) if _held(after) or _waiting(before) else [])
    else:
        out = [said] if said else []
        if name:
            out.append("when %s: %s" % (name, "%s  [%s]" % (_caps(rule["caps"]), _force(rule)) if rule else "no rule"))
        out += _in_force(before, after, settings) + (_live(after, name, patch or {}) if live else []) + notes + effects(before, after, live)
    print("\n".join(out))
    if after["limits"].get("locked") and settings != ["take_turns"]:       # (whose turn it is, is no limit)
        print(run_limits.NO_UNDO)
    elif settings and before["settings"] != after["settings"]:     # (nothing to undo, when it was so before)
        print("Undo: " + _undo(before, name, settings))
    return 0


def _target(pct, jobs_only):
    """There is one live target, of one of two kinds: setting it takes the other one away."""
    return {"cpu_cap_pct": 0 if jobs_only else pct, "jobs_cap_pct": pct if jobs_only else 0}


def cap(args, api, pct):
    """`loadcap cap`: the live CPU target. pct: the new one, 0 for off, None: show it."""
    st = api("GET", "/state")
    if "limits" not in st:          # (an older coordinator: it knows no rules and can't say more)
        if args.jobs_only:
            print("loadcap cap: " + OLDER, file=sys.stderr)
            return 1
        if pct is not None:
            st = {"cpu_cap": {"limit_pct": api("PUT", "/settings", {"cpu_cap_pct": pct}).get("cpu_cap_pct")}}
        print("\n".join(live_lines(st)) or LIVE + ": off")
        return 0
    if pct is not None:
        return _set(st, None, _target(pct, args.jobs_only), api)
    use = st["cpu_cap"].get("others_pct") if _held(st) else None        # (with no job it would be the same)
    print("\n".join(live_lines(st)) or "%s: not set, so jobs aren't slowed for it.\nNow the whole computer uses %.0f%%%s. Set one: loadcap cap N (10 to 95)" % (
        LIVE, st["mac"].get("cpu_pct") or 0, "" if use is None else ", other programs alone about %.0f%%" % use))
    for r in st["limits"]["rules"]:
        if any(r["caps"].get(k) for k in LIVE_CAPS):
            print("  when %-12s %s  [%s]" % (r["when"], _caps({k: r["caps"].get(k) for k in LIVE_CAPS}), _force(r)))
    off = _targets_off(st)
    if off:
        print("Take it off: " + ", ".join(off))
    return 0


def _reset(before, api):
    """Takes off whatever this command can set for all jobs. (Not `--job`: that is one job's, often from its own `loadcap run`.)"""
    was, turns = before["settings"], [] if before["settings"]["take_turns"] else ["take_turns"]
    limits = [k for k in FLAG if (not _default_keep(before) if k == "ram_headroom_gb" else was.get(k))]
    rules = was["limit_rules"]
    after = _change(api, dict({k: 0 for k in FLAG if k in was}, ram_headroom_gb=None, limit_rules=None, **{k: True for k in turns}))
    if after is None:
        return 1
    gone = ["%s: %s%s" % (WHAT[k], amount(k, was[k]), " (now the default, %s)" % amount(k, after["settings"][k]) if k == "ram_headroom_gb" else "")
            for k in limits] + ["--turns off (%s)" % TURNS[False]] * len(turns) + ["when %s: %s" % (n, _caps(c)) for n, c in rules.items()]
    print("Taken off:\n  " + "\n  ".join(gone) if gone else "Nothing to take off: no limit or rule of `loadcap limits` was set.")
    rpm = fan(after)
    if rpm["limit"]:
        print("Still on: %s %s (`loadcap fan full` removes it)" % (rpm["group"], _limit(rpm)))
    if gone:
        print("\n".join(effects(before, after, any(c.get(k) for c in [was, *rules.values()] for k in LIVE_CAPS))))
        undo = ([_undo(before, None, limits + turns)] if limits + turns else []) + [_undo(before, n, c) for n, c in rules.items()]
        print(run_limits.NO_UNDO if after["limits"].get("locked") else "Undo: " + "\n      ".join(undo))
    return 0


def _one_job(args, api):
    """--job <id>: the limits of one running job."""
    if args.words or args.json or args.all or _asked_for(args):
        args.wrong("--job takes only --max-cpu and --max-ram: the limits of that job")
    if not run_limits.JOB.match(args.job):
        args.wrong("--job: expected the id of a job, as `loadcap status` shows it")
    new = {k: None if v == "off" else v for k, v in (("max_cpu", args.max_cpu), ("max_ram", args.max_ram)) if v is not None}
    try:
        print(run_limits.change(api, job_words.full_job_id(api, args.job), **new))
    except run_limits.OlderCoordinator:
        print("loadcap limits: " + OLDER, file=sys.stderr)
        return 1
    return 0


def _part(args):
    """Takes `50%` (or `half`) out of the words. -> that percentage, or None"""
    words = args.words
    at = 0 if len(words) == 1 or words[1:2] == ["when"] else 2 if words[:1] == ["when"] and len(words) == 3 else None
    if at is None or len(words) not in (1, 3):
        return None
    text = words[at].strip().lower()
    rest = words[:at] + words[at + 1:]
    line = " ".join(["loadcap limits"] + rest)
    if text == "half":
        text = "50%"
    if rest[:1] != ["when"] and text == "off":
        args.wrong("to take off what `loadcap limits 50%` has set: loadcap limits --cpu off --ram off --cap off. Every limit and rule: loadcap limits reset")
    if re.match(r"[1-9]\d*$", text):
        pct = text if 10 <= int(text) <= 95 else "50"
        args.wrong("%s of what? For %s%% of this computer: %s %s%%. For %s: %s --cpu %s%s" % (
            text, pct, line, pct, run_wait.cores(int(text)), line, text, ". In a .cmd file: %s%%%%" % pct if os.name == "nt" else ""))
    if not re.match(r"-?[\d.,]+%?$", text):
        return None
    if not re.match(r"\d+%$", text) or not 10 <= int(text[:-1]) <= 95:
        args.wrong("expected a part of this computer from 10%% to 95%%, for example: %s 50%% (got %s). For no limit: %s" % (
            line, words[at], line + " off" if rest else "loadcap limits --cpu off --ram off --cap off"))
    args.words = rest
    return int(text[:-1])


def _asked_for(args, part=None):
    """{setting: its new value}, from the options and from a part such as 50%. (--keep-cpu becomes a number in _in_numbers.)"""
    patch = {} if part is None else dict({"max_cpu_cores": Share(part), "max_ram_gb": Share(part)}, **_target(part, True))
    for k, flag in FLAG.items():
        v = getattr(args, flag[2:].replace("-", "_"))
        if v is not None and k not in LIVE_CAPS:
            patch[k] = {"off": 0, "auto": None}.get(v, v)
    if args.turns:
        patch["take_turns"] = args.turns == "on"
    if args.cap is not None:
        patch.update(_target(args.cap, args.jobs_only))
    if args.keep_cpu is not None:
        patch["max_cpu_cores"] = 0
    return patch


_AMPM_END = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\s*$", re.IGNORECASE)


def _ampm_hours(name):
    """The command line may write hours as 9am-5pm (also 9AM-5PM or "9 am-5 pm"): turn them into 09:00-17:00. An end
    without am/pm is a 24-hour time only when its hour is 0 or past 12, so 9am-17:30 is clear while 5-9pm and 9am-5 could
    be morning or evening and are left unchanged for when.situation to refuse. Anything that is not one am/pm range comes
    back as it was; when.situation makes the final check (equal ends, hours past 23)."""
    ends = name.split("-")
    if len(ends) != 2:
        return name
    matched = [_AMPM_END.match(end) for end in ends]
    if any(m is None for m in matched) or not any(m.group(3) for m in matched):
        return name
    hours = []
    for m in matched:
        hour, minute, mark = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        if minute > 59:
            return name
        if mark:
            if not 1 <= hour <= 12:
                return name
            if mark == "am" and hour == 12:
                hour = 0
            elif mark == "pm" and hour != 12:
                hour += 12
        elif 1 <= hour <= 12:
            return name
        hours.append("%02d:%02d" % (hour, minute))
    return "-".join(hours)


def main(args, api):
    if args.job is not None:
        return _one_job(args, api)
    if args.max_cpu is not None or args.max_ram is not None:
        args.wrong("--max-cpu and --max-ram are for one job: add --job ID (`loadcap status` shows it). For all jobs together: --cpu, --ram")
    part = _part(args)
    patch, words, wrong = _asked_for(args, part), args.words, args.wrong
    name = words[1] if len(words) > 1 and words[0] == "when" else None
    if args.jobs_only and args.cap is None and part is None:
        wrong("--jobs-only goes with --cap: say how much, for example --cap 50 --jobs-only")
    if args.keep_cpu is not None and args.cpu is not None:
        wrong("--keep-cpu and --cpu set the same limit: give one of them")
    if words and words != ["reset"] and not (name and words[2:] in ([], ["off"])):
        wrong(USAGE)
    if (words == ["reset"] or words[2:]) and patch:
        wrong("`%s` takes no limits" % " ".join(words))
    if name and not words[2:] and not patch:
        wrong("when %s: say how much, for example 50%% or --cpu 6, or `off` to remove the rule" % name)
    if name and "ram_headroom_gb" in patch:
        wrong("--keep-ram has no rules by situation: the memory guard stops running jobs for it")
    if name and "keep_disk_gb" in patch:
        wrong("--keep-disk has no rules by situation: a full disk is full at any time")
    if name and "start_below_pct" in patch:
        wrong("--start-below has no rules by situation: it counts at all times")
    if name and args.turns:
        wrong("--turns has no rules by situation: it sets who is next, not a limit")
    if (args.json or args.all) and (words or patch):
        wrong("--json and --all only show the limits")
    if name:
        from .core import when
        given = name
        if "-" in name:
            name = "-".join(part + ":00" if part.isdigit() else part for part in name.split("-"))
        name = _ampm_hours(name)
        name = when.situation(name)
        if not name:
            wrong("when %s: expected active, battery, or hours such as 22:00-07:00" % given)
    try:
        st = api("GET", "/state")
    except OSError as e:
        if words or patch or not sandbox_status.applies(e):
            raise
        return sandbox_status.show_limits(args.json)
    if "limits" not in st:
        print("loadcap limits: " + OLDER, file=sys.stderr)
        return 1
    if (patch.get("ram_headroom_gb") or 0) >= st["mac"]["ram_total_gb"]:
        wrong("--keep-ram %g leaves nothing for jobs: this machine has %g GB" % (patch["ram_headroom_gb"], st["mac"]["ram_total_gb"]))
    said = _in_numbers(args, patch, st)
    if words == ["reset"]:
        return _reset(st, api)
    if name or patch:
        return _set(st, name, None if words[2:] else patch, api, said, part is not None)
    rows = [r for r in (f(st) for f in ROWS) if r]
    if args.json:
        print(json.dumps({"schema": 1, "limits": rows, "rules": st["limits"]["rules"], "take_turns": st["settings"]["take_turns"], "nothing_starts": closed(st),
                          **_count(st), "locked": bool(st["limits"].get("locked"))}, indent=2))
    else:
        show(st, rows, args.all)
    return 0


# --------------------------------------------------------------------------------------------------- the options
JOBS_ONLY = "count only loadcap's jobs: together they get at most this much of the computer, whatever other programs use"


def percent(text):
    """What `loadcap cap` and --cap take: 10 to 95, also "40%", or a word for off (0)."""
    val = text.strip().lower().rstrip("%")
    if val in ("off", "none", "full", "0"):
        return 0
    try:
        pct = int(val)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a percentage of the machine from 10 to 95, or off (got %r)" % text)
    if not 10 <= pct <= 95:
        cores = "" if "%" in text or not 0 < pct < 10 else \
            ". For a limit of %s for all jobs together: loadcap limits --cpu %d" % (run_wait.cores(pct), pct)
        raise argparse.ArgumentTypeError("expected a percentage of the machine from 10 to 95, or off (got %s)%s" % (text, cores))
    return pct


class Share(float):
    """--cpu 50% or --ram 50%: a part of what this machine has. It becomes a number once that is known."""


def _in_numbers(args, patch, st):
    """Puts the numbers of this machine in the place of the shares and of --keep-cpu. -> what to say about them"""
    said, there = [], st["mac"]["cores"]
    for key, has, unit in (("max_cpu_cores", there, "cores"), ("max_ram_gb", st["mac"]["ram_total_gb"], "GB")):
        pct = patch.get(key)
        if isinstance(pct, Share):
            patch[key] = max(1, int(has * pct / 100)) if key == "max_cpu_cores" else round(has * pct / 100, 1)
            said.append("%g%% of %g %s is %g" % (pct, has, unit, patch[key]))
    lines = ["This machine: " + ", ".join(said)] if said else []
    if args.keep_cpu not in (None, "off"):
        rest = patch["max_cpu_cores"] = int(there) - args.keep_cpu
        if rest < 1:
            args.wrong("--keep-cpu %d leaves nothing for jobs: this machine has %g CPU cores" % (args.keep_cpu, there))
        lines.append("%s for you: of the %g there are, all jobs together may ask for %d (--cpu %d)" % (run_wait.cores(args.keep_cpu), there, rest, rest))
    return "\n".join(lines)


def _value(read, whole=False, zero=False, off="off", least=0, share=False, amount="an amount in GB or MB, for example 8, 8GB or 512MB"):
    def parse(text):
        if text.strip().lower() == off:
            return off
        if share and text.strip().endswith("%"):
            try:
                pct = float(text.strip()[:-1])
            except ValueError:
                pct = 0
            if not 1 <= pct <= 100:
                raise argparse.ArgumentTypeError("expected a part of this machine from 1%% to 100%%, or %s (got %s)" % (off, text))
            return Share(pct)
        try:
            v = read(text)
            if not (0 <= v if zero else 0 < v) or v < least or v == float("inf") or (whole and v != int(v)):
                raise ValueError(text)
        except ValueError:
            raise argparse.ArgumentTypeError("expected %s, or %s (got %s)" % (
                "at least %g cores" % least if least else "a whole number above 0" if whole else amount, off, text))
        return int(v) if whole else v
    return parse


def add_parser(sub, memory_gb, disk_gb, api):
    """memory_gb: reads "4", "4GB" or "512MB" like --ram of `loadcap run`."""
    p = sub.add_parser("limits", help="everything that limits jobs now, and how to change it", epilog=EPILOG,
                       usage="loadcap limits [50%%] [--cpu N] [--ram GB] [--jobs N]\n"
                             "                      [--keep-cpu N] [--keep-ram GB] [--keep-disk GB]\n"
                             "                      [--start-below PERCENT] [--cap PERCENT [--jobs-only]]\n"
                             "                      [--turns on|off]\n"
                             "       loadcap limits when SITUATION [50%% | off] [--cpu N | --keep-cpu N]\n"
                             "                      [--ram GB] [--jobs N] [--cap PERCENT [--jobs-only]]\n"
                             "       loadcap limits --job ID [--max-cpu N] [--max-ram GB]\n"
                             "       loadcap limits reset | --all | --json",
                       formatter_class=argparse.RawDescriptionHelpFormatter,
                       description="Without options it shows what limits loadcap's jobs, how much of it is\n"
                                   "asked for and used, and where each limit comes from.")
    p.add_argument("words", nargs="*", metavar="50% | when SITUATION | reset",
                   help="50%%: that part of this computer for all jobs together, as --cpu 50%% --ram 50%% --cap 50 --jobs-only set it. when: a rule "
                        "for a situation. reset: take off all of them, with --cap and the rules, and keep the default memory free "
                        "(the fan limit and one job's --max-cpu and --max-ram stay)")
    p.add_argument("--cpu", type=_value(float, whole=True, share=True), metavar="N", help="CPU cores all jobs together may ask for, also as a part of this machine "
                                                                                                 "(50%%), or off")
    p.add_argument("--ram", type=_value(memory_gb, share=True), metavar="GB", help="memory all jobs together may ask for, also as a part of this machine "
                                                                                          "(50%%), or off")
    p.add_argument("--jobs", type=_value(float, whole=True), metavar="N", help="jobs at once, or off")
    p.add_argument("--keep-cpu", type=_value(float, whole=True), metavar="N",
                   help="CPU cores to leave for you: sets --cpu to all the others; or off")
    p.add_argument("--keep-ram", type=_value(memory_gb, zero=True, off="auto"), metavar="GB",
                   help="memory that stays free for everything else (auto: the default for this machine)")
    p.add_argument("--keep-disk", type=_value(disk_gb, amount="disk space, for example 8GB, 512MB or 1TB"), metavar="GB",
                   help="new jobs wait while less disk space than this is free, or off (the default)")
    p.add_argument("--start-below", type=percent, metavar="PERCENT",
                   help="new jobs wait while other programs use more than this much of the CPU (10 to 95), or off (the default)")
    p.add_argument("--cap", type=percent, metavar="PERCENT", help="live CPU target, as `loadcap cap` sets it: jobs that run are slowed "
                                                                   "while the whole computer uses more (10 to 95), or off")
    p.add_argument("--jobs-only", action="store_true", help=JOBS_ONLY)
    p.add_argument("--turns", choices=("on", "off"), help="on, the default: within a priority agents take turns, so ten builds of one don't hold up the "
                                                             "others. off: oldest first")
    p.add_argument("--job", metavar="ID", help="the limits of one running job (`loadcap status` shows its id)")
    p.add_argument("--max-cpu", type=_value(float, least=run_limits.LEAST), metavar="N", help="with --job: cores it may use on average, or off")
    p.add_argument("--max-ram", type=_value(memory_gb), metavar="GB", help="with --job: memory it may use before it is ended, or off")
    p.add_argument("--all", action="store_true", help="show also what is not set")
    p.add_argument("--json", action="store_true", help="print the limits as JSON, for other tools")
    p.set_defaults(fn=lambda args: main(args, api), wrong=p.error)
