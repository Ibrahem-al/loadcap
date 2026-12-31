"""The one JSON object that `loadcap status --json` prints, for tools that show the queue (docs/look.md).

Counts and jobs are only there when they are true now. Nobody may take a missing answer for an empty queue."""
import json
import time

ENDED = 20          # how many of the jobs that ended are in it, the newest first


def utc(at):
    return None if at is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def _say(status, at, **more):
    print(json.dumps(dict({
        "schema": 1, "snapshot_status": status, "observed_at": utc(at),
        "age_seconds": None if at is None else max(0, int(time.time() - at))}, **more), indent=2))


def answer(jobs, at=None, not_shown=0, ended=None):
    """jobs: [(id or None, label, state, position or None, reason or None[, {more fields}])],
    observed at `at` (default: now). ended: the jobs that did, or None where that isn't known. -> exit code"""
    counts = {"running": 0, "queued": 0}
    for state in (j[2] for j in jobs):
        counts[state] = counts.get(state, 0) + 1
    _say("fresh", time.time() if at is None else at, counts=counts,
         jobs=[dict(zip(("id", "label", "state", "position", "reason"), j), **(j[5] if j[5:] else {})) for j in jobs],
         **({} if ended is None else {"ended": ended}), **({"not_shown": not_shown} if not_shown else {}))
    return 0


def no_answer(error, at=None):
    """at: when the last answer was written, if there is one that is too old to show. -> exit code"""
    _say("unavailable" if at is None else "stale", at, error=error)
    return 1
