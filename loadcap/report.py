"""`loadcap report`: what the last days show about the queue. How long jobs waited, what was ended, and which commands asked
for much more or much less than they used.

It is made of what loadcap keeps anyway: the jobs of the history and the learned sizes (core/learned.py). Those are kept per
command, not per job, under a hash of project and command, which is worked out here again from the job. What neither of
them knows is left out. Nothing here says how much time the queue saved, because nobody measured that (report_worth.py)."""
import collections
import json
import math
import os
import time
import urllib.error

from . import job_words, report_worth, run_endings, run_max_wait, run_sizes, run_wait, run_workers, service, system
from .job_words import count
from .top import folders, short

MOST_DAYS = 60              # learned sizes are not kept longer (core/config.py, SIZE_KEEP_DAYS)
STATUS_DAYS = 7             # `loadcap status` looks back this far
AT_ONCE_S = 3.0             # `loadcap run` itself needs a moment: a shorter wait is none
ENOUGH_RUNS = 3             # a hint needs this many measured runs (at most 8 are kept, core/learned.py)
MARGIN = 1.2                # what a hint tells to write, above the highest use (as for learned sizes)
LEAST = 2.0                 # nothing smaller is suggested: `loadcap run` asks for 2 cores and 2 GB by itself
MEMORY_LIMIT = "ended at its memory limit"      # how the reason of such a job begins (run_memory.Limit.report)
SHOWN = 15                  # commands in the table
TELL = "https://github.com/Ibrahem-al/loadcap/discussions/103"
TELL_DAYS = 3               # after jobs on so many days, a person at a terminal is shown that link, once
NO_JOB = "Did your agents build something? `loadcap doctor` says why it wasn't queued. By hand: loadcap run -- npm run build"
LONGEST = 5                 # waits in the list
WORST = 10                  # jobs in the list of those that ended badly


# ----------------------------------------------------------------------------------------------- coordinator
FIELDS = ("id", "label", "state", "reason", "end_reason", "exited", "created_at", "ended_at", "wait_s", "run_s", "resources",
          "resume_cmd", "cwd", "paused_at", "updated_at", "waited_for", "relaunches", "started_at", "running_since")


# What build() reads of a job: for the counts of the short one, and what the other needs beside that
COUNTS = ("id", "label", "resume_cmd", "state", "reason", "end_reason", "exited", "released", "relaunch_wait", "relaunches", "pid", "waiter_pid",
          "created_at", "updated_at", "started_at", "pid_started", "ended_at", "run_s")
MORE = ("resources", "cwd", "paused_at", "running_since", "waited_for", "unnamed", "max_ram", "resume_run")


def build(core, days, short=False):
    """The answer to GET /report: the jobs of `loadcap run` in these days, and what the learned sizes hold. short: only how many
    there were, how many of them waited, and how long (for `loadcap status`, when GET /state doesn't list them all)."""
    from .core.validate import ApiError
    if not 1 <= days <= MOST_DAYS:
        raise ApiError(400, "days must be from 1 to %d: learned sizes are not kept longer" % MOST_DAYS)
    t = time.time()
    # (only what it needs: `loadcap status` asks for the short one, there may be thousands of jobs, and each has over 60 columns)
    which = "SELECT %s FROM jobs WHERE backend='mac' AND waiter_pid IS NOT NULL AND created_at > ? ORDER BY created_at"
    with core.rdb.read_tx() as db:
        rows = db.q(which % ", ".join(COUNTS + (() if short else MORE)), (t - days * 86400.0,))
        sizes = [] if short else db.q("SELECT key, data FROM command_sizes")
    jobs, unread = each(lambda j: None if of_doctor(j) else core.times_view(j), rows)
    if short:
        return waits([j for j in jobs if j])
    names = {}          # (the same few commands, over and over)

    def look(j):
        j["resume_cmd"] = core.relaunch_cmd(j)[0] or j["resume_cmd"]        # (as in core.job_view)
        what = tuple(j.get(k) for k in ("resume_cmd", "cwd", "label", "unnamed"))
        if what not in names:
            names[what] = command_of(j), label_of(j)
        return dict({k: j.get(k) for k in FIELDS}, command=names[what][0], label=names[what][1])
    jobs, more = each(look, [j for j in jobs if j])
    st, mac, known = core.settings(), core.mac, {j["id"] for j in jobs}
    # (what else had a lease here: a training client, a program that uses the API, a job from before these days)
    with core.rdb.read_tx() as db:
        others = [[l["granted_at"], l["released_at"]] for l in db.q(
            "SELECT job_id, granted_at, released_at FROM leases WHERE backend='mac' AND granted_at IS NOT NULL AND "
            "(released_at > ? OR status='granted')", (t - days * 86400.0,)) if l["job_id"] not in known]
    return {"at": t, "days": days, "learning": bool(st["learn_sizes"]),
            # (what one job may ask for: more is refused, scheduler._refusal)
            "most": {"cpu_cores": min(mac["cores"], st["max_cpu_cores"] or mac["cores"]),
                     "ram_gb": min(mac["ram_total_gb"] - st["ram_headroom_gb"], st["max_ram_gb"] or mac["ram_total_gb"])},
            "machine": {"cpu_cores": mac["cores"], "ram_gb": mac["ram_total_gb"]},
            "others": others, "jobs": jobs, "unread": unread + more,
            "sizes": {s["key"]: s["data"] for s in sizes if isinstance(s["data"], dict)}}


# ------------------------------------------------------------------------------------------------ the numbers
def each(look, rows):
    """-> ([look(row), ...], [what was wrong with a row that can't be read, ...]). One such row must not end the report."""
    out, unread = [], []
    for row in rows:
        try:
            out.append(look(row))
        except Exception as e:
            unread.append("%s: %s" % (type(e).__name__, run_wait.plain(str(e), 120)))
    return out, unread


def of_doctor(j):
    """One of the two test jobs of `loadcap doctor`: nobody's work."""
    return j.get("label") in job_words.TEST_LABELS and tuple(argv_of(j)) in system.TEST_JOBS


def ending(j):
    """How a job ended, in one of the words of ENDINGS, or None: it still runs, waits or is paused."""
    reason = j.get("reason") or ""
    if j["reason"] == "guard" and j["exited"] and j["end_reason"] != "done":      # (done: it was over before the guard ended it)
        return "guard"          # (also a job that a `loadcap run` reported as failed, because the guard had stopped it)
    if j["state"] != "finished":
        return None if job_words.kind(j, False) != "stopped" else "stopped" if started(j) else "never_started"
    if reason.startswith(MEMORY_LIMIT):
        return "memory_limit"
    if reason == run_max_wait.GAVE_UP:
        return "gave_up"
    if j["end_reason"] == "stopped" and not started(j):
        return "never_started"
    return "unknown" if reason == run_endings.DIRECT_UNKNOWN else j["end_reason"] or "unknown"


def bad_words(j, how):
    """Why a job ended badly, in one line, or None: it didn't. how: ending(j)"""
    why = run_wait.plain(j["reason"], 200)
    return {"memory_limit": why, "guard": "stopped by the memory guard, as memory ran short",
            "gave_up": why + (" for %s" % run_wait.plain(j["waited_for"], 100) if j.get("waited_for") else ""),
            "refused": "refused: " + why if why else "refused", "not_started": "could not be started" + (": " + why if why else ""),
            "failed": why or "with an error of its own"}.get(how)


def waited(j):
    """Seconds a job was in the queue, or None: not over yet, or not known."""
    if j["wait_s"] is not None:
        return j["wait_s"]
    if j["state"] == "finished" and not started(j) and j["end_reason"] in ("cancelled", "stopped", "refused", "not_started"):
        return max(0.0, j["ended_at"] - j["created_at"])        # it never started: lost time, but no start (started())
    return None


def started(j):
    """Did its command ever run? A request that was refused, or that gave up, is over as fast as one that starts at once."""
    return j["wait_s"] is not None or j["run_s"] is not None or bool(j.get("relaunches"))      # (Resume started it again: no times are known then)


def still_waits(j):
    return ending(j) is None and not started(j) and j["state"] != "paused" and \
        j["reason"] not in (run_endings.DIRECT_REASON, run_endings.DIRECT_ORPHAN)       # (it runs outside the queue)


def waits(jobs):
    seen, _ = each(lambda j: (waited(j) or 0, still_waits(j)), jobs)
    long = [w for w, _still in seen if w >= AT_ONCE_S]
    return {"jobs": len(seen), "waited": len(long), "wait_s": round(sum(long), 1), "still": sum(still for _w, still in seen)}


def last_days(api, state):
    """The last line of `loadcap status`: how many jobs, how many of them waited, and how long. It counts the jobs that
    `loadcap report` counts. From GET /state (state), if that has them all. None: there were none, or it can't be known now."""
    since = time.time() - STATUS_DAYS * 86400.0
    jobs = [dict(dict.fromkeys(FIELDS), **j) for j in state.get("jobs") or []       # (an older coordinator sends fewer fields)
            if j.get("backend") == "mac" and j.get("waiter_pid") is not None and (j.get("created_at") or 0) > since and not of_doctor(j)]
    if state.get("jobs_left_out"):
        try:
            n = api("GET", "/report?days=%d&short=true" % STATUS_DAYS)
        except OSError:
            return None
    else:
        n = waits(jobs)
    still = n.get("still") or 0
    none = "none waited %g s or more" % AT_ONCE_S + (" except the %d still waiting" % still if still else "")
    if still and still == n["jobs"]:
        none = "%d still wait%s" % (still, "s" if still == 1 else "")
    if still and not n["waited"] and state.get("leases") is not None:
        # The report waits for the command to start. It may have a grant already, or need no lease at all.
        queued = {l.get("job_id") for l in state["leases"] if l.get("status") == "queued"}
        if any(j["state"] == "running" and j.get("id") and j["id"] not in queued and still_waits(j) for j in jobs):
            none = "%d yet to start" % still + (", none of the others waited %g s or more" % AT_ONCE_S if still < n["jobs"] else "")
    return "Last %d days: %s, %s" % (STATUS_DAYS, count(n["jobs"], "job"), "%d waited, %s in all (was that needed? `loadcap report`)" % (
        n["waited"], run_wait.ago(n["wait_s"])) if n["waited"] else none) if n["jobs"] else None


def argv_of(j):
    """The command of a job, without the `loadcap run --max-ram` in front of it (from before 0.6.0: run_memory.Limit.resume)."""
    try:
        argv = system.split_line(j["resume_cmd"] or "")
    except ValueError:
        return []
    return run_sizes.behind_run(argv)


def words_of(j):
    return run_sizes.normalise(argv_of(j))[0]


def command_of(j):
    """The command as the report shows it: no credentials, and paths from the job's folder, so that two scripts can be told apart.
    (The report is for the user of this machine: core.scrub, for what is published, would leave only [path].)"""
    from . import leftovers
    folder = os.path.join(j["cwd"] or "", "")
    argv = [w.replace(folder, "") if len(folder) > 1 else w for w in argv_of(j)]
    return run_wait.plain(leftovers.without_credentials(run_sizes.normalise(argv)[0] or (j["label"] or "").split()), 80)


def label_of(j):
    """The label that was given, or the command: `loadcap run` takes the start of the command line for one (run_cmd.Run)."""
    from . import leftovers
    label = j["label"] or ""
    return command_of(j) if j.get("unnamed") and argv_of(j) or label == " ".join(argv_of(j))[:120] else leftovers.without_credentials(label.split())


def asked_of(j):
    """-> ({cpu_cores, ram_gb}, the names of those that loadcap chose itself)"""
    ask = j["resources"] if isinstance(j["resources"], dict) else {}
    return {k: ask[k] if isinstance(ask.get(k), (int, float)) else None for k in ("cpu_cores", "ram_gb")}, [k for k in (ask.get("guessed") or "").split(",") if k]


def key_of(j, sizes):
    """Under which key this job's command is in the learned sizes, or None. As run_cmd.Run makes it: a worker limit that
    loadcap set because of --cpu or a limit is a part of the command. Which limit was in force then isn't stored, but a size
    that loadcap chose was never above it."""
    argv, cwd = argv_of(j), j["cwd"]
    if not argv or not cwd or not os.path.isdir(cwd):       # (a removed folder no longer says which project it was)
        return None
    asked, chosen = asked_of(j)
    workers = run_workers.Workers(asked["cpu_cores"], argv, cwd)
    words = [workers.size_word()]
    if workers.tool and "cpu_cores" in chosen:
        words = ["%s=%s" % (workers.tool, run_workers.value(workers.tool, n))
                 for n in range(run_workers.limit(asked["cpu_cores"]), run_workers._cores())]
    for limited in words + [None]:
        key = (run_sizes.job_fields(argv, cwd, limited).get("size_keys") or [None])[0]
        if key in sizes:
            return key
    return None


def summary(doc):
    """doc: the answer of build()."""
    # (of some commands only the last run times are known, "took": that says nothing about their size)
    sizes = {k: d for k, d in doc["sizes"].items() if d.get("full") or d.get("low")}
    keys, groups = {}, {}

    def look(j):
        j = dict(dict.fromkeys(FIELDS), **j)        # (an older coordinator sends fewer fields)
        how, (asked, chosen) = ending(j), asked_of(j)
        why = bad_words(j, how) and {"id": j["id"], "job": run_wait.plain(j["label"], 60), "folder": None, "how": how,
                                     "why": bad_words(j, how), "ended_at": j["ended_at"] or j["paused_at"] or j["updated_at"] or j["created_at"]}
        what = (j["resume_cmd"], j["cwd"], asked["cpu_cores"], "cpu_cores" in chosen)
        if what not in keys:
            keys[what] = key_of(j, sizes)
        return j, how, why, waited(j), keys[what]
    seen, unread = each(look, doc["jobs"])
    one = {x[0]["cwd"]: x[0] for x in seen if x[0]["cwd"]}      # (a job for each folder: there may be thousands of jobs)
    named = folders(one.values())
    names = {cwd: named[j["id"]] for cwd, j in one.items()}
    places = {}         # (`npm test` alone doesn't say which project or worktree failed, also when it went well in the others)
    for j, _how, why, _waited, key in seen:
        j["folder"] = names.get(j["cwd"])
        places.setdefault(run_wait.plain(j["label"], 60), set()).add(j["cwd"])
        if why:
            why["folder"] = j["folder"]
        if key:
            groups.setdefault(key, []).append(j)
    jobs, commands = [x[0] for x in seen], _commands(groups, sizes)
    worth, _ = each(lambda x: (x[0], x[3], sizes.get(x[4]), run_sizes.by_daemon(x[0]["resume_cmd"] or "")), seen)
    ended = collections.Counter(how for _j, how, _why, _waited, _key in seen if how)
    return {"schema": 1, "days": doc["days"], "at": doc["at"], "learning": doc["learning"], "jobs": len(jobs),
            "in_several_folders": sorted(job for job, cwds in places.items() if len(cwds) > 1),
            "unread": (doc.get("unread") or []) + unread, "started": sum(map(started, jobs)),
            "open": len(jobs) - sum(ended.values()), "ended": ended,
            # (first what loadcap ended or never started, then what failed by itself, which tests do all day)
            "ended_badly": sorted((x[2] for x in seen if x[2]), key=lambda b: (b["how"] == "failed", -b["ended_at"])),
            "worth": report_worth.judge(worth, doc["at"], doc.get("machine"), doc.get("most"), AT_ONCE_S, doc.get("others") or ()),
            "waiting": _waiting(jobs, [(x[3], x[0]) for x in seen if x[3] is not None]),
            "not_measured": len(jobs) - sum(c["jobs"] for c in commands), "commands": commands,
            # (what matters most first: too little, and the furthest from what was used)
            "hints": sorted((h for c in commands for h in hints(c, doc.get("most") or {})), key=lambda h: (
                h["kind"] != "too_little", -max(h["asked"], h["used"]) / max(0.1, min(h["asked"], h["used"]))))}


def _waiting(jobs, known):
    """known: [(how long it waited, job)] for those of the jobs whose wait is over"""
    longest = sorted((x for x in known if x[0] >= AT_ONCE_S), key=lambda x: -x[0])[:LONGEST]
    total = sum(w for w, _j in known)
    return {"still": sum(map(still_waits, jobs)), "jobs": len(known), "total_s": round(total, 1),
            "longest_s": round(max([w for w, _j in known], default=0), 1), "average_s": round(total / len(known), 1) if known else None,
            "at_once": sum(1 for w, j in known if started(j) and w < AT_ONCE_S), "at_once_below_s": AT_ONCE_S,
            "longest": [{"job": run_wait.plain(j["label"], 60), "folder": j["folder"], "waited_s": round(w, 1), "asked_at": j["created_at"],
                         "waited_for": j["waited_for"] and run_wait.plain(j["waited_for"], 100), "ended": ending(j)} for w, j in longest]}


def _commands(groups, sizes):
    """The table: a row for each command whose size was learned, the one with most jobs first. groups: {its key in sizes: its jobs}"""
    commands, _ = each(lambda key: _command(groups[key], sizes[key]), groups)        # (without it they count as not measured)
    commands.sort(key=lambda c: (-c["jobs"], c["command"]))
    names = [c["command"] for c in commands]
    for c in commands:          # (the same command in two projects: the folder tells them apart)
        if names.count(c["command"]) == 1:
            c["folder"] = None
    return commands


def _command(jobs, data):
    """jobs: those with this command, oldest first. data: its learned sizes, {"full": [[GB, cores], ...], "low": ...}"""
    last, full = jobs[-1], data.get("full") or []
    seen = full + ([data["low"]] if data.get("low") else [])        # (low: what runs that failed or were slowed needed)
    asked, chosen = asked_of(last)          # (the last request: an earlier one may have been corrected since)
    return {"command": last["command"], "folder": last["folder"], "program": words_of(last)[0], "jobs": len(jobs),
            "by_daemon": run_sizes.by_daemon(last["resume_cmd"] or ""),
            "asked": asked, "chosen_by_loadcap": chosen, "measured_runs": len(full),
            "used": {"cpu_cores": max([float(s[1]) for s in seen if s[1] is not None], default=None),
                     "ram_gb": max([float(s[0]) for s in seen], default=None)}}


def hints(c, most):
    """Where what was asked for and what was used are far apart. Never about a size that loadcap chose: it corrects those.
    most: what one job may ask for now. A size above it is not suggested (write: None)."""
    out, runs = [], c["measured_runs"]
    name = "`%s`%s" % (c["command"], " in %s" % c["folder"] if c["folder"] else "")
    for key, flag, amount in (("ram_gb", "--ram", lambda n: "%g GB" % n), ("cpu_cores", "--cpu", run_wait.cores)):
        asked, used = c["asked"][key], c["used"][key]
        if not asked or used is None or runs < ENOUGH_RUNS or key in c["chosen_by_loadcap"]:
            continue
        write = max(LEAST, math.ceil(used * MARGIN * 2) / 2.0 if key == "ram_gb" else float(math.ceil(used - 0.1)))
        if asked >= 1.5 * write and asked - write >= 1:
            if c["by_daemon"]:      # (it was not measured)
                continue
            kind = "too_much"
            what = "never used more than %.1f GB" if key == "ram_gb" else "used at most %.1f on average"
        elif used >= 1.25 * asked and used - asked >= 0.5:
            kind = "too_little"
            what = "used up to %.1f GB" if key == "ram_gb" else "used up to %.1f on average"
        else:
            continue
        tip = "leave out `%s` or write `%s %g`" % (flag, flag, write)
        if write > most.get(key, write):
            write, tip = None, "leave out `%s` (a job here may ask for %s at most)" % (flag, amount(math.floor(most[key] * 10) / 10.0))
        out.append({"command": c["command"], "folder": c["folder"], "size": key, "kind": kind, "asked": asked, "used": used,
                    "runs": runs, "write": write,
                    "text": "%s asks for %s and %s in its last %d runs: %s" % (name, amount(asked), what % used, runs, tip)})
    return out


# ------------------------------------------------------------------------------------------------ the command
ENDINGS = (("done", "without an error"), ("failed", "with an error of their own"), ("cancelled", "cancelled"),
           ("stopped", "stopped"), ("never_started", "stopped before the start"), ("unknown", "nobody knows how"))
BAD = (("memory_limit", "ended at their memory limit"), ("guard", "stopped by the memory guard"),
       ("gave_up", "gave up waiting (--max-wait)"), ("refused", "refused: too big for this machine or your caps"),
       ("not_started", "could not be started"))


def _more(rows, shown):
    return ["  and %d more (--json shows all)" % (len(rows) - shown)] if len(rows) > shown else []


def lines(r):
    """The report as text: first what somebody can act on, then the numbers."""
    when = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))  # noqa: E731
    out = ["%s to %s (%s): %s asked for through loadcap%s%s%s" % (
        when(r["at"] - r["days"] * 86400.0), when(r["at"]), count(r["days"], "day"), count(r["jobs"], "job"),
        ", %d started" % r["started"] if r["jobs"] else "", ", %d not over yet" % r["open"] if r["open"] else "",
        " (%d still waiting)" % r["waiting"]["still"] if r["waiting"]["still"] else "")]
    if r["unread"]:
        out.append("Not counted: %s that can't be read (%s)" % (count(len(r["unread"]), "job"), r["unread"][0]))
    if not r["jobs"]:
        return out + ["", NO_JOB]
    name = lambda x: x["job"] + (" in " + x["folder"] if x["job"] in r["in_several_folders"] and x["folder"] else "")  # noqa: E731
    w, worth = r["waiting"], report_worth.lines(r)
    if worth:
        out += ["", "Did the queue help?"] + worth
        if not r["worth"]["waited"] and r["started"] > 1 and not w["still"]:
            out.append("  To keep more of the computer for yourself: loadcap limits 50%")
    if w["longest"]:
        out += ["", "Longest waits:"]
        for x in w["longest"]:
            how = {"gave_up": "then gave up", "cancelled": "cancelled"}.get(x["ended"], "")
            how = ("; " if x["waited_for"] else ", ") + how if how else ""
            out.append("  %-6s  %s (asked %s%s%s)" % (short(x["waited_s"]), name(x), when(x["asked_at"]),
                                                      ", waited for " + x["waited_for"] if x["waited_for"] else "", how))
    if r["ended_badly"]:
        same = {}       # (tests fail all day: one line for the same ending of the same job, with the time of the last)
        for b in r["ended_badly"]:
            same.setdefault((name(b), b["why"]), []).append(b)
        out += ["", "Ended badly:"] + ["  %s  %s: %s%s" % (when(bs[0]["ended_at"]), who, why, " (the last of %d times)" % len(bs) if bs[1:] else "")
                                       for (who, why), bs in list(same.items())[:WORST]]
        out += _more(same, WORST)
    if r["hints"]:
        out += ["", "Commands that used far more or less than they asked for:"] + ["- " + h["text"] for h in r["hints"]]
    out.append("")
    for title, words in (("Ended:    ", ENDINGS), ("Badly:    ", BAD)):
        parts = ["%d %s" % (r["ended"][k], text) for k, text in words if r["ended"].get(k)]
        if parts:
            out.append(title + ", ".join(parts))
    out.append("")
    if not r["commands"]:
        out.append("What the commands used: nothing is known (%s)." % (
            "it is learned from runs of 10 s and more, outside an agent's sandbox, and shown while their folder exists" if r["learning"] else
            "learning is off, `loadcap sizes on` turns it on"))
        return out
    out.append("What each command asked for last, and the most it used in the runs that are remembered (up to 8 per command, also older ones):")
    out.append("  JOBS   GB ASKED   USED   CORES ASKED   USED  COMMAND")
    for c in r["commands"][:SHOWN]:
        num = lambda v, f: "-" if v is None else f % v  # noqa: E731
        out.append("  %4d %10s %6s %13s %6s  %s%s" % (
            c["jobs"], num(c["asked"]["ram_gb"], "%g"), num(c["used"]["ram_gb"], "%.1f"), num(c["asked"]["cpu_cores"], "%g"),
            num(c["used"]["cpu_cores"], "%.1f"), c["command"], " (%s)" % c["folder"] if c["folder"] else ""))
    out += _more(r["commands"], SHOWN)
    if r["not_measured"]:
        out.append("  Not in the table: %s that nothing is known about (too short, failed, in an agent's sandbox, or in a folder that is gone)"
                   % count(r["not_measured"], "job"))
    out.append("  Memory is read every few seconds, so a short peak can be missed. Cores are the average of a whole run.")
    served = sorted({c["by_daemon"] for c in r["commands"][:SHOWN] if c["by_daemon"]})
    if served:
        out.append("  Not measured: what a daemon that ran before did for %s" % ", ".join(served))
    return out


def share_lines(r):
    """The part to show to others: only counts and times, no names, commands, folders or dates."""
    has = r["worth"]["machine"]
    out = ["loadcap, a queue for builds and tests: the last %s%s, %s" % (
        "day" if r["days"] == 1 else "%d days" % r["days"], " on a computer with %s and %g GB" % (
            run_wait.cores(has["cpu_cores"]), has["ram_gb"]) if has else "", count(r["jobs"], "job"))] + report_worth.lines(r)
    return out + ["  %d %s" % (r["ended"][k], text) for k, text in BAD if r["ended"].get(k)]


def tell(jobs):
    """The last line for a person who has used loadcap for some days, or None. Only text, and only once: an empty file in the
    loadcap home remembers it. Where that can't be written, nothing is shown, or it would come back in every report."""
    from . import init_asks
    if len({time.localtime(j["created_at"])[:3] for j in jobs}) < TELL_DAYS or not init_asks.person_reads():
        return None
    try:                        # (the coordinator has made that folder)
        os.close(os.open(os.path.join(service.home(), "run", "link-shown"), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except OSError:
        return None
    return "What do you run through loadcap? One sentence helps: %s (public)" % TELL


def main(args, api):
    try:
        doc = api("GET", "/report?days=%d" % args.days)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        raise RuntimeError("the coordinator is an older version that has no report: restart it (`loadcap shutdown`, then "
                           "`loadcap start`)")
    r = summary(doc)
    print(json.dumps(r, indent=2) if args.json else "\n".join((share_lines if args.share else lines)(r)))
    line = None if args.json or args.share else tell(doc["jobs"])
    if line:
        print("\n" + line)
    return 0
