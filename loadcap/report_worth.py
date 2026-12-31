"""`loadcap report`: were the waits worth it? It compares what the jobs that wanted to run at the same moment are known to use with
what the computer has. Whether something was faster because of the queue isn't known, so nothing here says so.

A wait is
- "needed" when, without it, the jobs would have wanted more at once than the computer has. Counted as low as possible: each job from the moment
  it asked, for no longer than it ran, with the least that its command used in a measured run, and with nothing if none was measured.
- "in_the_way" when everything would have fitted. Counted as high as possible: all jobs that ran or waited during that wait, with
  the most that their commands used. It can't be said if one of them was never measured, if something else had a lease (a training
  client, for example), or if one waited for memory: that is judged by what is free, and other programs may have held it.
- "other" when it was for a slot, a pause, disk space or a limit of the user's: sizes say nothing about those.
- "unknown" otherwise.

The lines have no names, commands, folders or dates, so that they can be shown to others (`loadcap report --share`)."""
import bisect

from .job_words import count
from .top import short

SIZES = ("CPU cores", "memory", "the jobs ahead of it")         # (of run_wait.KINDS: waits that are about sizes)
OTHERS = (("which was paused", "a paused job"), ("the slot ", "a slot"), ("its own Resume", "a paused job"), ("disk space", "disk space"),
          ("the memory guard", "the memory guard"), ("a less busy computer", "a less busy computer"), ("the fans", "the fans"),
          ("the GPU", "the GPU"), ("your limit", "a limit of yours"))
KINDS = ("needed", "in_the_way", "other", "unknown")
RESUMED_S = 3.0             # `running_since` this much after the start: it was paused, and its run time has the pause in it


class Load(object):
    """How much of something there was at each moment. spans: [(from, until, (amount, ...)), ...]"""

    def __init__(self, spans, width):
        changes = {}
        for a, b, amounts in spans:
            if b > a:
                for t, sign in ((a, 1), (b, -1)):
                    at = changes.setdefault(t, [0.0] * width)
                    for i, n in enumerate(amounts):
                        at[i] += sign * n
        self.times, self.sums, now = sorted(changes), [], [0.0] * width
        for t in self.times:
            now = [x + y for x, y in zip(now, changes[t])]
            self.sums.append(now)

    def during(self, a, b):
        """The sums of each moment from a until b, at least of a itself"""
        i = max(0, bisect.bisect_right(self.times, a) - 1)
        return self.sums[i:max(i + 1, bisect.bisect_left(self.times, b))]


def _used(data, by_daemon):
    """-> (the least, the most) that a command used, as (cores, GB). (0, 0) and None: not known"""
    try:
        full = [(float(r[1]), float(r[0])) for r in (data or {}).get("full") or [] if r[1] is not None]
        low = (data or {}).get("low")
        most = full + ([(float(low[1] or 0), float(low[0]))] if low else [])
        whole = all(r[1] is not None for r in (data or {}).get("full") or []) and (not low or low[1])
    except (TypeError, ValueError, LookupError):        # (a row that can't be read must not end the report)
        full = []
    if not full or by_daemon:           # (what the daemon used was not measured)
        return (0.0, 0.0), None
    # (a run whose cores are not known: it may have used more than the others)
    return tuple(map(min, zip(*full))), tuple(map(max, zip(*most))) if whole else None


def other(waited_for):
    """What a wait was for if not for room, in words without a name (a slot or a paused job has one), or None"""
    if not waited_for or waited_for in SIZES:
        return None
    return next((words for part, words in OTHERS if part in waited_for), "something else")


def judge(jobs, at, machine, most, at_once_s, others=()):
    """jobs: [(job, seconds it waited or None, the data of its command's learned size or None, is its work done by a daemon?)]
    machine, most: {cpu_cores, ram_gb} of the computer, and what jobs may have of it (the headroom and the user's caps are off).
    others: [(from, until or None), ...] when something that isn't among the jobs had a lease."""
    out = {k: {"jobs": 0, "wait_s": 0.0} for k in KINDS}
    waits = [(j, w) for j, w, _data, _daemon in jobs if w is not None and w >= at_once_s]
    least, wanted, for_what = [], [(a, b or at, (0.0, 0.0, 1)) for a, b in others], set()
    for j, w, data, daemon in (jobs if waits and machine else ()):
        low, high = _used(data, daemon)
        paused = j["running_since"] and j["started_at"] and j["running_since"] > j["started_at"] + RESUMED_S
        if j["run_s"] and not paused:
            least.append((j["created_at"], j["created_at"] + j["run_s"], low))
        wanted.append((j["created_at"], j["ended_at"] or at, (high or (0.0, 0.0)) + (0 if high else 1,)))
        if j["waited_for"] == "memory":
            wanted.append((j["created_at"], j["created_at"] + (w or 0), (0.0, 0.0, 1)))
    least, wanted, peak = Load(least, 2), Load(wanted, 3), [0.0, 0.0]
    for j, w in waits:
        kind, a, has = "unknown", j["created_at"], machine and (machine["cpu_cores"], machine["ram_gb"])
        what = other(j["waited_for"])
        if what:
            kind = "other"
            for_what.add(what)
        elif has:
            # (one that never started, or was paused: only the moment when it asked is certain)
            tops = [round(max(x), 1) for x in zip(*least.during(a, a + min(w, j["run_s"] or 0)))] or [0, 0]
            if any(top > n for top, n in zip(tops, has)):
                kind, peak = "needed", [max(x) for x in zip(peak, tops)]
            elif j["waited_for"] and all(not unknown and cpu <= most["cpu_cores"] + 1e-6 and ram <= most["ram_gb"] + 1e-6
                                         for cpu, ram, unknown in wanted.during(a, a + w)):
                kind = "in_the_way"
        out[kind]["jobs"] += 1
        out[kind]["wait_s"] = round(out[kind]["wait_s"] + w, 1)
    out["needed"].update(cpu_cores=peak[0], ram_gb=peak[1])
    out["other"]["waited_for"] = sorted(for_what)
    return dict(out, machine=machine, waited=len(waits), wait_s=round(sum(w for _j, w in waits), 1),
                longest_s=round(max([w for _j, w in waits], default=0), 1))


def lines(r):
    """r: report.summary(). Nothing in these lines may name a job, a folder or a command."""
    w, started = r["worth"], r["started"]
    if not w["waited"]:
        if not started:
            return []
        still, none = r["waiting"]["still"], "the only job that started didn't have to wait" if started == 1 else \
            "none of the %d jobs that started had to wait" % started
        if still:
            return ["  Not known yet: %s, but %d still wait%s." % (none, still, "s" if still == 1 else "")]
        return ["  The queue made no difference: %s." % none]
    out = ["  %d of %s waited, %s altogether, the longest %s:" % (w["waited"], count(r["jobs"], "job"), short(w["wait_s"]), short(w["longest_s"]))]
    has, top = w["machine"] or {}, w["needed"]
    over = [words % (top[k], has[k]) for k, words in (("cpu_cores", "%g cores of %g"), ("ram_gb", "%g GB of memory of %g"))
            if top["jobs"] and top[k] > has[k]]
    for kind, words in (
            ("needed", "without the wait, the jobs would have wanted more at once than this computer has: up to " + " and ".join(over)),
            ("in_the_way", "for nothing: all would have fitted at once, by what these commands used (other programs not counted)"),
            ("other", "not for room, but for " + ", ".join(w["other"]["waited_for"])),
            ("unknown", "not known if that was needed: too little was measured, it was near the limits, or other programs may have held the memory")):
        if w[kind]["jobs"]:
            out.append("  - %d (%s): %s" % (w[kind]["jobs"], short(w[kind]["wait_s"]), words))
    return out + ["  Nobody measured whether the queue made anything faster."]
