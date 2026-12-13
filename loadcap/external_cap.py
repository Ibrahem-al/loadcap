"""Reference reader for the external cap file (Tier 2).

While a CPU cap or the fan limit is slowing jobs, the coordinator writes
`$LOADCAP_HOME/run/external_cap.json` every few seconds:

    {"duty": 0.35, "bg": true, "expires": 1797138628.9, "source": "loadcap"}

`duty` is the share of each time slice that throttled work may run (0.2 .. 1.0) and `bg` says whether
work should drop to background priority. The file is removed when nothing is throttled, and a reader
must ignore it once `expires` has passed (the coordinator may have died). A tool that runs its own
workers (a job queue, a battery guard, a build farm agent) can read it to slow down cooperatively.
This module has no dependencies so it can be copied into such a tool.
"""
import json
import os
import time

DEFAULT_PATH = os.path.join(os.path.expanduser(os.environ.get("LOADCAP_HOME") or "~/.loadcap"), "run",
                            "external_cap.json")


def read(path=None, now=None):
    """-> (duty, background): (1.0, False) when there is no current cap."""
    try:
        with open(path or DEFAULT_PATH) as f:
            d = json.load(f)
        if float(d.get("expires", 0)) < (time.time() if now is None else now):
            return 1.0, False
        return max(0.2, min(1.0, float(d.get("duty", 1.0)))), bool(d.get("bg"))
    except (OSError, ValueError, TypeError, AttributeError):
        return 1.0, False
