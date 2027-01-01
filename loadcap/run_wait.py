"""What `loadcap run` prints while its lease is queued: one line at once, one about every 30 seconds, and one when
the reason changes, so that neither a person nor an agent takes the wait for a hang. One more says that the
wait is over."""
import math
import re
import sys
import time

EVERY_S = 30.0
DISK = "waiting for disk space"        # how such a reason begins (core/disk.py); GET /leases has no other mark for it
DISK_TIP = "free some space: it may not come back by itself. `loadcap disk` shows what takes most"
BUSY = "waiting for a less busy computer"        # ...and one for core/calm.py
NEVER = "waiting can't help"        # ...and how it ends when the whole volume is too small
ASK_LESS, KEEP_LESS = "ask for less with --disk", "keep less free with `loadcap limits --keep-disk`"
CLOSE_SOME = "Close some of them (an agent asks its user first), or ask for less RAM if the command needs less"
CHANGE_S = 5.0          # a changed reason is shown at most this often
HINT_S = 600.0          # so long somebody waits for a paused job before it is said that nothing moves by itself


def ago(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return "%d s" % s
    if s < 3600:
        return "%d min" % (s // 60)
    if s < 86400:
        return "%d h %d min" % (s // 3600, s % 3600 // 60)
    return "%d d %d h" % (s // 86400, s % 86400 // 3600)


def took(h, now):
    """What follows how long this job runs already: how long its command took before, so that a person or an agent can tell a wait of a
    minute from one of half an hour. "" when that isn't known. Not when the wait ends: more than one job may have to end first."""
    before = h.get("took_s")
    if not before:
        return ""
    if now - (h.get("since") or now) > before:
        return ", longer than before"
    s = math.ceil(before)           # (rounded up: "up to 1 min" for 100 s would be wrong)
    return "; before, it took up to %s" % ago(s if s < 60 else math.ceil(s / 60.0) * 60)


def plain(text, limit=40):
    """A job's label as part of one line: no control characters (another program chose it), and short."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


# Why nobody waits for a running job (core/unwaited.py)
RUN, AGENT = "run_gone", "agent_gone"


def unwaited(why, jid):
    """What people are told about such a job, or None. why: `unwaited` of a job or of a holder in GET /leases. (Not "nobody waits for
    it": other jobs may, for its cores, and the same line says so when it is paused.)"""
    if not jid:
        return None
    return {RUN: "its loadcap run is gone, so nobody gets its result; `loadcap cancel %s` ends it" % jid,
            AGENT: "the agent that started it has ended; if nobody needs it, `loadcap cancel %s` ends it" % jid}.get(why)


def holder(h):
    """The job that has what another one waits for, by its name: `'npm run build' in agent-b`, with the folder when both have that name."""
    return "'%s'%s" % (plain(h.get("label")) or "a job", " in " + plain(h["folder"], 60) if h.get("folder") else "")


def _alone(held):
    """The same for the first of these holders that has something to say, with its name if there are several. -> a list"""
    h = next((h for h in held or [] if unwaited(h.get("unwaited"), h.get("job_id"))), None)
    return [] if h is None else [("'%s': " % plain(h.get("label")) if len(held) > 1 else "") + unwaited(h["unwaited"], h["job_id"])]


def disk_tip(reason):
    """What to do about a wait for disk space; None for another reason."""
    reason = reason or ""
    if not reason.startswith(DISK) or not reason.endswith(NEVER):
        return DISK_TIP if reason.startswith(DISK) else None
    # (it names only what is too much: core/disk.py)
    ways = [ASK_LESS] * ("asked for" in reason) + [KEEP_LESS] * ("kept free" in reason)
    return ways[0] if ways == [ASK_LESS] else ", ".join(ways) + ", or run it on a larger volume"


def locked(path, by=None):
    """by: who has locked the file, service.locked_by()"""
    if by:
        return "%s has locked %s, so loadcap goes on in memory. End that program, or what changes now is lost when loadcap stops" % (by, plain(path, 300))
    return ("another program has locked %s, or had until a moment ago, so loadcap goes on in memory. It tries the file again every few seconds; "
            "until then, what changes is lost when loadcap stops" % plain(path, 300))


def disk_full(st):
    """What to say when the coordinator can't write to its folder, from GET /state; None: it can."""
    folder = (st.get("server") or {}).get("disk_full")
    return folder and "loadcap can't write to %s, so it goes on in memory. Free some space, or what changes now is lost when it stops" % folder


def cores(n):
    return "%g core%s" % (n, "" if n == 1 else "s")


def ram_limit(gb):
    """A value to copy to --ram. Six significant digits can round an exact MB cap up past itself."""
    short = "%g" % gb
    if float(short) == gb:
        return short + " GB"
    mb = gb * 1024
    return "%d MB" % mb if mb == int(mb) else "%s GB" % gb


def memory(gb):
    """As somebody would type it: `8 GB`, `0.5 GB`, and `100 MB` for what is no round part of a GB."""
    return "%g GB" % gb if abs(gb - round(gb, 2)) < 1e-6 else "%d MB" % max(1, round(gb * 1024))


def size(cpu, ram):
    """`4 cores and 8 GB`, `8 GB`, or "" (None and 0: not said)."""
    return " and ".join(([cores(cpu)] if cpu else []) + ([memory(ram)] if ram else []))


PAUSED_BY = {"user": " by hand", "heat": " by the fan limit", "sleep": " for the computer's sleep", "guard": " by the memory guard"}
BY_ITSELF = ("heat", "sleep")       # (the coordinator lets these go on)
ASK = "an agent asks its user before it does that"      # (the paused job is usually somebody else's)


def forgotten(p, waiting_since, now):
    """Has somebody waited for so long for this paused job that it should be said once? p: jobs[].paused of GET /state."""
    return bool(waiting_since) and p["by"] not in BY_ITSELF and now - max(p["since"] or 0, waiting_since) >= HINT_S


def paused_parts(p, jid, now):
    """A paused job that keeps what it asked for: who paused it, since when, what it keeps, who waits, and what to type.
    -> parts, none longer than half a line"""
    keeps = [cores(p["cpu_cores"])] * bool(p["cpu_cores"]) + ["%g GB" % round(p["ram_gb"], 1)] * bool(p["ram_gb"]) + [
        "the slot%s %s" % ("" if len(p["slots"]) == 1 else "s", plain(", ".join(p["slots"]), 100))] * bool(p["slots"])
    out = ["paused%s%s%s" % (PAUSED_BY.get(p["by"], ""), " %s ago" % ago(now - p["since"]) if p["since"] else "",
                             ", keeps " + (", ".join(keeps[:-1]) + " and " + keeps[-1] if keeps[1:] else keeps[0]) if keeps else "")]
    if p["by"] in BY_ITSELF:
        out[0] += ", goes on by itself"
    wait = "%d job%s for it" % (p["waiting"], " waits" if p["waiting"] == 1 else "s wait") if p["waiting"] else ""
    if wait and p["by"] not in BY_ITSELF:
        return out + ["%s: `loadcap resume %s`" % (wait, jid), "or `loadcap stop %s`" % jid]
    return out + [wait] * bool(wait)


def paused(p, jid, now):
    """paused_parts() as one text"""
    parts = paused_parts(p, jid, now)
    return "; ".join([parts[0]] + [" ".join(parts[1:])] * bool(parts[1:]))


def held_by(reason):
    """A job's reason in words: "by the memory guard" for `guard`."""
    return PAUSED_BY.get(reason, "").strip() or plain(reason, 200)


def guard_words(guard):
    """The tripped memory guard, from GET /state: why it is active, whom it asked to stop, and why that job."""
    asked = guard.get("asked") or {}
    return [plain(guard.get("reason"), 80)] + (["asked '%s' to stop" % plain(asked.get("label"))] if asked else []) + (
        [plain(asked["why"], 100)] if asked.get("why") else [])


def said(reason):
    """The scheduler's reason with the name that everything else has for the guard, and without "-5.5 GB free". (Its own words stay:
    relays and dashboards know them.)"""
    m = re.match(r"would leave (-[\d.]+) GB free, under the ([\d.]+) GB headroom", reason)
    if m:       # (what the running jobs asked for and don't use yet is counted too)
        reason = "waiting for %.1f GB more free memory, next to the %s GB headroom%s" % (
            float(m.group(2)) - float(m.group(1)), m.group(2), reason[m.end():])
    m = MOST_AT_ONCE.match(reason)
    if m and m.group(3):       # (as `loadcap limits` calls it)
        reason = "waiting for a running job to end: your limit is %s at once%s" % (
            "1 job" if m.group(1) else m.group(2) + " jobs", reason[m.end():])
    return plain(reason.replace("swap/RAM guard is active", "the memory guard is active", 1), 250)


def why(lease):
    """What a queued lease waits for."""
    reason = lease.get("reason") or "machine busy"
    return said("waiting for the jobs ahead of it" if reason == "waiting" else reason)


def needs(lease):
    """`needs 8 cores and 12 GB`, for a queued lease that waits for cores or memory: its reason says only what the others hold."""
    asked = size(lease.get("cpu_cores"), lease.get("ram_gb"))
    return "needs " + asked if asked and re.match(r"waiting for (CPU cores|RAM|[\d.]+ GB more) |would leave ", lease.get("reason") or "") else ""


MOST_AT_ONCE = re.compile(r"(?:(one)|at most (\d+)) (?:Mac )?jobs? at a time( \(your setting\))?")      # (core/scheduler.py; a rule by the clock goes on with its hours)
# (how a reason begins, or what is in it, and what the wait was for, for `loadcap report`)
KINDS = ((r"waiting$", "the jobs ahead of it"), (r"paused; ", "its own Resume: it was paused"), (DISK + "|looking how much disk", "disk space"),
         (BUSY, "a less busy computer"),
         (r"waiting for the (slot [\w-]+)", "the \\1"), (r"waiting for CPU cores", "CPU cores"), (r"waiting for RAM|would leave |needs .* leave ", "memory"),
         (r"swap/RAM guard", "the memory guard, which was active"), (r"fans over", "the fans, which were over your limit"), (r".*GPU is (?:in use|kept)", "the GPU"),
         (r"[\w ]+ at a time \(your setting", "a running job to end, at your limit of jobs at once"))
RULE = re.compile(r"your limit (?:is [\d.]+ )?((?:from|while|on) .*?)(?:\)|: |$)")


def what_for(reason):
    """The reason of a queued lease without what changes from moment to moment."""
    rule = RULE.search(reason or "")
    if rule:
        return "your limit %s" % rule.group(1)
    for begins, words in KINDS:
        m = re.match(begins, reason or "")
        if m:
            return m.expand(words)
    return plain(reason, 100)


def short_of(reason):
    """What else has to become free, in GB, when only other programs are in the way (core/alone.py), or None. The wait has no
    end that anybody knows, so the line says what ends it."""
    m = re.match(r"needs ([\d.]+) GB, and other programs leave ([\d.]+) GB for a job", reason or "")
    return max(0.1, float(m.group(1)) - float(m.group(2))) if m else None


def ends(reason):
    """What ends a wait for memory whose end nobody knows, or None: "waiting is unlikely to help" and "the memory guard is active"
    alone sound as if somebody had to start the job again."""
    more_gb = short_of(reason)
    if more_gb is not None:
        return "it starts by itself once about %.1f GB more is free" % more_gb
    # (in strict mode, swap that is in use counts too: more free memory doesn't end that)
    return "it starts by itself once enough memory is free" if "guard is active" in (reason or "") and "swap in use" not in reason else None


def _others_hold(lease):
    """It waits for memory, and the end of the jobs that run won't be enough. (core/waiting.py, _holders)"""
    return lease.get("held_by", ()) is None and (lease.get("reason") or "").startswith("would leave ")


def describe(lease, now):
    """One line about a queued lease as GET /leases shows it. An older coordinator sends fewer fields: they are left out."""
    reason = why(lease)
    head = "queued"
    if lease.get("waiting_since"):
        waited = now - lease["waiting_since"]
        head += " for %s" % ago(waited) if waited >= 1 else ""
    if lease.get("position"):
        head += ", number %d in the queue" % lease["position"]
    parts = ["%s (%s)" % (head, reason)]
    if reason.startswith("waiting for the slot "):      # (slots_cmd.WAITS; the sizes don't matter then, and it names the holder)
        first = (lease.get("held_by") or [{}])[0]
        if first.get("paused"):
            parts.append("%s is %s" % (holder(first), paused(first["paused"], first["job_id"], now)))
            parts += [ASK] * (first["paused"]["by"] not in BY_ITSELF)
        elif first.get("since"):
            parts.append("%s has held it for %s" % (holder(first), ago(now - first["since"])) + took(first, now))
        parts += _alone(lease.get("held_by"))
        return "loadcap run: %s" % "; ".join(parts)
    if disk_tip(reason):
        return "loadcap run: %s; %s" % (parts[0], disk_tip(reason))
    if reason.startswith(BUSY):
        return "loadcap run: %s" % parts[0]
    if short_of(reason) is not None:        # (the reason names the sizes)
        parts.append(ends(reason) + ". Ctrl-C ends the wait")
        return "loadcap run: %s" % "; ".join(parts)
    if lease.get("cpu_cores") is not None and lease.get("ram_gb") is not None and not MOST_AT_ONCE.match(lease.get("reason") or ""):
        cpu, ram, free = lease["cpu_cores"], lease["ram_gb"], lease.get("free")
        asked, memory_needed = cores(cpu), "%g GB" % round(ram, 1)
        if free:
            # Don't show a shortage as two equal amounts.
            available = cores(free["cpu_cores"])
            if cpu > free["cpu_cores"] and "%g" % cpu == "%g" % free["cpu_cores"]:
                rounded = float("%g" % cpu)
                asked = available = cores(rounded)
                if cpu > rounded:
                    asked = "more than " + asked
                else:
                    available = "less than " + available
            if ram > free["ram_gb"] and memory_needed == "%g GB" % free["ram_gb"]:
                memory_needed = "more than " + memory_needed if float("%g" % ram) == free["ram_gb"] else ram_limit(ram)
        need = "needs %s and %s" % (asked, memory_needed)
        parts.append(need + (", free for jobs: %s and %g GB" % (available, free["ram_gb"]) if free else ""))
    if _others_hold(lease):
        parts.append("the end of the running loadcap jobs won't be enough, as other programs hold the memory. " + CLOSE_SOME)
    held = lease.get("held_by")
    if held:
        first = held[0]
        more = " and %d more" % (len(held) - 1) if len(held) > 1 else ""
        does = "running %s" % ago(now - (first.get("since") or now)) + took(first, now)
        if first.get("paused"):                 # (nothing moves on by itself)
            does = paused(first["paused"], first["job_id"], now)
        elif first.get("state") == "paused":    # (this one doesn't wait for its end, or the coordinator is older)
            does = "paused: it keeps them until it is resumed or stopped"
        parts.append("held by %s (%s)%s" % (holder(first), does, more))
        parts += _alone(held)
        parts += [ASK] * bool(first.get("paused") and first["paused"]["by"] not in BY_ITSELF)
    elif held is not None:
        parts.append("no loadcap job is running")
    parts += filter(None, [ends(reason)])
    return "loadcap run: %s" % "; ".join(parts)


def first_waits(lease, leases):
    """What the job that holds up this one waits for, for the line of a job behind it while no loadcap job runs, or "". leases: GET /leases.
    (Such a job "waits for the jobs ahead of it", and none of them runs: that alone looks like a queue that is stuck.)"""
    if lease.get("held_by") != [] or not why(lease).startswith("waiting for the jobs ahead of it"):
        return ""
    # (one that is held back lets the others pass: this one doesn't wait for it. An older coordinator doesn't say so)
    ahead = [l for l in leases if l.get("status") == "queued" and l.get("backend") == lease.get("backend") and not l.get("held_back") and
             0 < (l.get("position") or 0) < (lease.get("position") or 0)]
    first = min(ahead, key=lambda l: l["position"], default=None)
    if not first or first.get("reason") in (None, "", "waiting"):
        return ""
    return "; %s in the queue waits too (%s); this one starts by itself when it is its turn" % (
        "the first" if first["position"] == 1 else "number %d" % first["position"], why(first))


def alone(lease):
    """The line for a job that starts below the RAM headroom (lease: with "alone", the least GB expected to stay free), or None."""
    if (lease or {}).get("alone") is None:
        return None
    return "loadcap run: runs below the RAM headroom (the memory that loadcap keeps free), as no other loadcap job is running: as little as %.1f GB may stay free, and " \
           "nothing else is started next to it until there is more" % lease["alone"]


class Waiting(object):
    """Decides when the next line is due."""

    def __init__(self, quiet=False, out=None, clock=time.monotonic):
        self.quiet, self.out, self.clock = quiet, out, clock
        self.first = self.at = self.last = None
        self.hinted = False

    def update(self, lease, leases=()):
        """leases: all of GET /leases"""
        if self.quiet:
            return
        # (the numbers in a reason move all the time: a change is another kind of reason, to be the first in the queue, or another job
        # that holds the machine, or that one is paused. Behind others in a long queue the place and the holder change every few
        # seconds too, and an agent reads each line)
        held, first = lease.get("held_by") or [{}], lease.get("position") in (None, 1)
        self._hint(held[0], lease.get("waiting_since"))
        behind = not first and why(lease).startswith("waiting for the jobs ahead of it")
        # (while other programs hold its memory, small jobs pass it one after the other, and its reason changes with each: it is the same wait)
        key = ("other programs", first) if short_of(lease.get("reason")) is not None or _others_hold(lease) else (
            "" if behind else re.sub(r"[\d.]+", "#", lease.get("reason") or ""), first, None if behind else held[0].get("job_id"),
            held[0].get("state") == "paused", _alone(held))
        t = self.clock()
        if self.at is not None and t - self.at < (EVERY_S if key == self.last else CHANGE_S):
            return
        if self.first is None:
            self.first = t
        self.at, self.last = t, key
        print(describe(lease, time.time()) + first_waits(lease, leases), file=self.out or sys.stderr, flush=True)

    def _hint(self, first, since):
        """Once, after ten minutes in which it waited for a paused job."""
        if self.hinted or not first.get("paused") or not forgotten(first["paused"], since, time.time()):
            return
        self.hinted = True
        print("loadcap run: this won't move by itself: '%s' was paused %s ago, and somebody has to let it go on (`loadcap resume %s`) or "
              "end it (`loadcap stop %s`). An agent that didn't pause it asks its user first" % (
                  plain(first.get("label")) or "a job", ago(time.time() - (first["paused"]["since"] or since)), first["job_id"], first["job_id"]),
              file=self.out or sys.stderr, flush=True)

    def over(self):
        if self.first is not None:
            elapsed = ago(self.clock() - self.first)
            print("loadcap run: starting now, after %s in the queue" % elapsed, file=self.out or sys.stderr, flush=True)
