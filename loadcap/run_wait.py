"""What `loadcap run` prints while its lease is queued: one line at once, one about every 30 seconds, and one when
the reason changes, so that neither a person nor an agent takes the wait for a hang."""
import re
import sys
import time

EVERY_S = 30.0
CHANGE_S = 5.0          # a changed reason is shown at most this often


def ago(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return "%d s" % s
    if s < 3600:
        return "%d min" % (s // 60)
    return "%d h %d min" % (s // 3600, s % 3600 // 60)


def plain(text, limit=40):
    """A job's label as part of one line: no control characters (another program chose it), and short."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


def cores(n):
    return "%g core%s" % (n, "" if n == 1 else "s")


def describe(lease, now):
    """One line about a queued lease as GET /leases shows it. An older coordinator sends fewer fields: they are left out."""
    reason = lease.get("reason") or "machine busy"
    if reason == "waiting":
        reason = "waiting for the jobs ahead of it"
    head = "queued"
    if lease.get("waiting_since"):
        waited = now - lease["waiting_since"]
        head += " for %s" % ago(waited) if waited >= 1 else ""
    if lease.get("position"):
        head += ", number %d in the queue" % lease["position"]
    parts = ["%s (%s)" % (head, plain(reason, 200))]
    if lease.get("cpu_cores") is not None and lease.get("ram_gb") is not None:
        need = "needs %s and %g GB" % (cores(lease["cpu_cores"]), round(lease["ram_gb"], 1))
        free = lease.get("free")
        if free:
            need += ", free for jobs: %s and %g GB" % (cores(free["cpu_cores"]), free["ram_gb"])
        parts.append(need)
    held = lease.get("held_by")
    if held:
        first = held[0]
        more = " and %d more" % (len(held) - 1) if len(held) > 1 else ""
        parts.append("held by '%s' (running %s)%s" % (plain(first.get("label")) or "a job", ago(now - (first.get("since") or now)), more))
    elif held is not None:
        parts.append("no loadcap job is running")
    return "loadcap run: %s" % "; ".join(parts)


def alone(lease):
    """The line for a job that starts below the RAM headroom (lease: with "alone", the GB expected to stay free), or None."""
    if (lease or {}).get("alone") is None:
        return None
    return "loadcap run: runs below the RAM headroom, as no other loadcap job is running: about %.1f GB will stay free, and " \
           "nothing else is started next to it until there is more" % lease["alone"]


class Waiting(object):
    """Decides when the next line is due."""

    def __init__(self, quiet=False, out=None, clock=time.monotonic):
        self.quiet, self.out, self.clock = quiet, out, clock
        self.at = self.last = None

    def update(self, lease):
        if self.quiet:
            return
        # (the numbers in a reason move all the time: a change is another kind of reason, another place in the queue or
        # another job that holds the machine)
        held = lease.get("held_by") or [{}]
        key = (re.sub(r"[\d.]+", "#", lease.get("reason") or ""), lease.get("position"), held[0].get("job_id"))
        t = self.clock()
        if self.at is not None and t - self.at < (EVERY_S if key == self.last else CHANGE_S):
            return
        self.at, self.last = t, key
        print(describe(lease, time.time()), file=self.out or sys.stderr, flush=True)
