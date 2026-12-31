"""Start only while the computer isn't busy: the setting start_below_pct.

What counts is what programs outside the queue use, on average over the last half minute (others_pct, real_use.py). The system's
load average has loadcap's own jobs in it: with it, the first build would keep the second one waiting on an idle computer.

A load that stays may not hold jobs up for ever (a game, a training run, a daemon that a job of ours has left its work to). So a
job starts all the same once it has waited for CALM_WAIT_S and the last start is as long ago, or nothing of ours runs: one at a
time, and not all that wait at the same moment.

One of order.HOLDS: such a job holds up nobody. One that has waited long enough may be behind it (another priority, another
agent's turn), and would else wait for the younger one's five minutes too, again and again.
"""
from ..run_wait import BUSY
from .procs import now
from .validate import _Local

CALM_WAIT_S = 300
FULL = 0.95             # the share of the cores in use from which on programs take them from each other


def busy(core, most):
    """What other programs use, in words, when that is too much, or None (also when it isn't known: then nothing waits for it).
    On a full computer our jobs take cores from the others, which so use less than they want: half of the limit is enough there, or
    the first job that starts would open the door for the next."""
    at, others, whole = core._others_known or (0, 0, 0)
    if not 0 <= now() - at < CALM_WAIT_S:       # (jobs of a few seconds, one after the other, are never measured: the last reading counts on)
        return None
    others, whole = (x / max(1, core.mac["cores"]) for x in (others, whole))
    if others * 100 > most:
        return "other programs use %d%% of the CPU, your limit is %d%%" % (min(100, round(others * 100)), most)
    if whole >= FULL and others * 200 > most:
        return "all cores are in use, %d%% by other programs" % round(others * 100)
    return None


def why_not(core, l, granted):
    """Why the local lease `l` waits for a calmer computer, or None."""
    most = core.settings()["start_below_pct"]
    words = busy(core, most) if most else None
    if not words:
        return None
    t = now()
    since = max([l.get("created_at") or t] + [g["granted_at"] or 0 for g in granted if g["backend"] == "mac"])
    if not 0 <= t - since < CALM_WAIT_S:        # (below 0: the clock was set back)
        return None
    return _Local("%s: %s; if it stays so, one job starts every %d min" % (BUSY, words, CALM_WAIT_S // 60))
