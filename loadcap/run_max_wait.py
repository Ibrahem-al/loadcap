"""`loadcap run --max-wait N` and `--strict`: the two cases in which it does not start the command and says so.

--max-wait: an agent's tool stops waiting for a command after a while, or kills it. So `loadcap run` gives up first, says
what to do, and the same command takes its place in the queue back if it is run again soon (core/places.py).
--strict: without a coordinator the command is not run outside the queue."""
import argparse
import hashlib
import json
import math
import os
import sys
import time
import urllib.error

from . import run_retry, run_wait, system

EX_GAVE_UP = 75         # sysexits.h EX_TEMPFAIL: try again later
EX_NO_QUEUE = 69        # sysexits.h EX_UNAVAILABLE (also for a --max-ram that can't be held)
# why such a job did not run, for the history
GAVE_UP = "gave up waiting (--max-wait)"
NOT_WITHOUT = "loadcap did not answer, so it was not started (--strict)"
GRACE_S = 5.0           # a coordinator that is just restarting gets this much longer, so that it can keep the place
# what the agents set for their commands, one per conversation
AGENT_IDS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID")


def seconds(text):
    """The value of --max-wait or LOADCAP_MAX_WAIT; 0 is no limit."""
    try:
        n = float(text)
    except ValueError:
        n = -1.0
    if not math.isfinite(n) or n < 0:
        raise argparse.ArgumentTypeError("%r (or LOADCAP_MAX_WAIT) is not a number of seconds" % text)
    return n


def add_options(parser):
    parser.add_argument("--max-wait", type=seconds, metavar="SECONDS", default=os.environ.get("LOADCAP_MAX_WAIT") or None,
                        help="give up when the command has not started after this time: exit code %d, and the same command "
                             "run again within 10 minutes keeps its place in the queue (default: $LOADCAP_MAX_WAIT, else "
                             "no limit; 0: no limit)" % EX_GAVE_UP)
    parser.add_argument("--strict", action="store_true",
                        help="when the coordinator can't be reached, don't run the command without it: exit code %d" % EX_NO_QUEUE)


def say(text):
    """Also with --quiet: the command was not run."""
    print("loadcap run: %s" % text, file=sys.stderr, flush=True)


class Limit(object):
    """The clock starts here: at the start of `loadcap run`, like that of the agent's tool."""

    def __init__(self, args, cmd):
        self.wait, self.strict = args.max_wait, args.strict
        self.cmd, self.session = cmd, args.session or os.environ.get("LOADCAP_SESSION_ID")
        self.end = time.monotonic() + self.wait if self.wait else None
        self.reason = None          # GAVE_UP once it has

    def left(self):
        return math.inf if self.end is None else self.end - time.monotonic()

    def nap(self):
        """How long to sleep until the next look at the queue."""
        return min(2.0, self.left()) if self.left() > 0 else 2.0

    def place(self):
        """Whose place in the queue it is: this command, in this folder, of this agent."""
        ids = ["%s=%s" % (k, os.environ[k]) for k in AGENT_IDS if os.environ.get(k)]
        ids += ["session=%s" % self.session] if self.session else []
        raw = json.dumps([self.cmd, os.path.realpath(os.getcwd()), ids])
        return {"key": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32], "agent": bool(ids)}

    def check(self):
        """The coordinator does not answer (run_retry.Patient): is it time to give up?"""
        if self.left() < -GRACE_S:
            self._give_up({})

    def leave(self, ask, lease):
        """The time is up and the lease was queued just now. Exits, unless it turns out not to be queued any more: then
        that is returned."""
        try:
            r = ask("POST", "/leases/%s/leave" % lease["id"], {"place": self.place()})
        except (run_retry.Gone, urllib.error.HTTPError):       # (HTTPError: a coordinator that does not know this yet)
            r = {}
        if r.get("status") in (None, "left"):
            self._give_up(dict(lease, **r))
        return r

    def _give_up(self, r):
        self.reason = GAVE_UP
        why = "it was number %d in the queue" % r["position"] if r.get("position") else ""
        if r.get("reason") and r["reason"] != "waiting":
            why += "%s%s" % (": " if why else "", run_wait.plain(r["reason"], 200))
        say("gave up after waiting %g s (--max-wait)%s" % (self.wait, "; " + why if why else ""))
        say("the command was NOT started; this is not a failure of the command")
        again = system.command_line(["loadcap"] + sys.argv[1:])
        again = ": " + again if len(again) <= 300 and again.isprintable() else ""
        if r.get("kept_s"):
            say("its place in the queue is kept for %s. Do something else meanwhile, then run the same command again from the "
                "same folder%s" % (run_wait.ago(r["kept_s"]), again))
        else:
            say("its place in the queue could not be kept. Run the same command again later%s" % again)
        raise SystemExit(EX_GAVE_UP)

    def refuse(self, why):
        """--strict, and there is no queue."""
        say("coordinator unavailable%s; the command was NOT started (--strict)" % why)
        say("start the coordinator with `loadcap start`, or leave out --strict to run the command without a lease")
        return EX_NO_QUEUE


def back(lease):
    """The line for a command that got its place back, or None."""
    if not lease.get("asked_at"):
        return None
    return "loadcap run: took its place in the queue back (first asked for %s ago)" % run_wait.ago(time.time() - lease["asked_at"])


def status_lines(state):
    """For `loadcap status`."""
    kept, t = state.get("places") or [], time.time()
    if not kept:
        return []
    return ["Kept places (gave up waiting, nothing is held for them): %d" % len(kept)] + [
        "  %s  asked for %s ago, kept for %s more" % (run_wait.plain(p.get("label"), 60), run_wait.ago(t - p["asked_at"]),
                                                      run_wait.ago(p["until"] - t)) for p in kept]
