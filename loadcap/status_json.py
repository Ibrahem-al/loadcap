"""The one JSON object that `loadcap status --json` prints, for tools that show the queue (docs/agent-integration.md).

Counts and jobs are only there when they are true now. Nobody may take a missing answer for an empty queue."""
import json
import time


def _say(status, at, **more):
    print(json.dumps(dict({
        "schema": 1, "snapshot_status": status,
        "observed_at": None if at is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
        "age_seconds": None if at is None else max(0, int(time.time() - at))}, **more), indent=2))


def answer(jobs, at=None, not_shown=0):
    """jobs: [(id or None, label, state, position or None, reason or None)], observed at `at` (default: now). -> exit code"""
    counts = {"running": 0, "queued": 0}
    for _id, _label, state, _position, _reason in jobs:
        counts[state] = counts.get(state, 0) + 1
    _say("fresh", time.time() if at is None else at, counts=counts,
         jobs=[dict(zip(("id", "label", "state", "position", "reason"), j)) for j in jobs], **({"not_shown": not_shown} if not_shown else {}))
    return 0


def no_answer(error, at=None):
    """at: when the last answer was written, if there is one that is too old to show. -> exit code"""
    _say("unavailable" if at is None else "stale", at, error=error)
    return 1
