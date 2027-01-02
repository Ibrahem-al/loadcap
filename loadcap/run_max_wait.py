"""`loadcap run --max-wait N` and `--strict`: the two cases in which it does not start the command and says so.

--max-wait: an agent's tool stops waiting for a command after a while, or kills it. So `loadcap run` gives up first, says
what to do, and the same command takes its place in the queue back if it is run again soon (core/places.py).
--strict: without a coordinator the command is not run outside the queue."""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error

from . import run_ci, run_retry, run_wait, service, system

EX_GAVE_UP = 75         # sysexits.h EX_TEMPFAIL: try again later
EX_NO_QUEUE = 69        # sysexits.h EX_UNAVAILABLE (also for a --max-ram that can't be held)
# why such a job did not run, for the history
GAVE_UP = "gave up waiting (--max-wait)"
NOT_WITHOUT = "loadcap did not answer, so it was not started (--strict)"
GRACE_S = 5.0           # a coordinator that is just restarting gets this much longer, so that it can keep the place
# what the agents set for their commands, one per conversation
AGENT_IDS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID")


_COMPOUND = re.compile(r"(?:([0-9]+)h)?(?:([0-9]+)m)?(?:([0-9]+)s)?")


def seconds(text):
    """The value of --max-wait or LOADCAP_MAX_WAIT, in seconds; 0 is no limit. A plain number is seconds, and
    90s, 5m, 1.5h and 1h30m say the unit."""
    m = _COMPOUND.fullmatch(text) if text else None
    if m and any(m.groups()):
        h, mins, secs = (float(g or 0) for g in m.groups())
        n = h * 3600 + mins * 60 + secs
    else:
        unit = text[-1:] if text[-1:] in ("s", "m", "h") else ""
        factor = {"": 1, "s": 1, "m": 60, "h": 3600}[unit]
        try:
            n = float(text[:-len(unit)] if unit else text) * factor
        except ValueError:
            n = -1.0
    if not math.isfinite(n) or n < 0:
        raise argparse.ArgumentTypeError("%r (or LOADCAP_MAX_WAIT) is not a time such as 90, 5m, 1h or 1h30m" % text)
    return n


def add_options(parser, rare):
    parser.add_argument("--max-wait", type=seconds, metavar="TIME", default=os.environ.get("LOADCAP_MAX_WAIT") or None,
                        help="give up when the command has not started after this time (90 or 90s, 5m, 1.5h, 1h30m): exit code %d, "
                             "and the same command run again within 10 minutes keeps its place in the queue "
                             "(default: $LOADCAP_MAX_WAIT, else no limit)" % EX_GAVE_UP)
    rare.add_argument("--strict", action="store_true",
                      help="when the coordinator can't be reached, don't run the command without it: exit code %d" % EX_NO_QUEUE)


def here():
    """The current folder; when it has been deleted (git worktree remove in another terminal) or can't be read, its old name. That
    is no reason not to run the command: it starts there as it would without loadcap."""
    try:
        return os.getcwd()
    except OSError:
        return os.environ.get("PWD") or os.path.expanduser("~")


def say(text):
    """Also with --quiet: the command was not run."""
    print("loadcap run: %s" % text, file=sys.stderr, flush=True)


def ended_waiting():
    """A SIGTERM in the queue: mostly an agent's time limit or `timeout`. Its user sees only "timed out", as if the command hung."""
    try:
        say("ended by SIGTERM while it waited; the command was NOT started; this is not a failure of the command")
        say("if that was a time limit: waiting counts towards it. With --max-wait TIME, less than the limit, it gives up in time and "
            "keeps its place in the queue")
    except OSError:         # (whoever read this may be gone too)
        pass


# where an option can't be confirmed, for unconfirmed()
GONE = "without the coordinator, which is unavailable"
OLD = "by the coordinator that runs, an older version (`loadcap shutdown`, then `loadcap start`)"


class NotConfirmed(Exception):
    """(options, where): these can't be confirmed there. The command must not start: whoever gives one relies on it."""


def unconfirmed(options, where, instead=None):
    """Never dropped silently, also with --quiet. -> exit code"""
    what = " and ".join(options)
    say("%s can't be confirmed %s: the command was NOT started. %s" % (what, where, instead or "Leave out %s to run it all the same" % what))
    return EX_NO_QUEUE


class Limit(object):
    """The clock starts here: at the start of `loadcap run`, like that of the agent's tool."""

    def __init__(self, args, cmd, cpu=None, slot=None, disk=None):
        """slot, disk: from the project's .loadcap.json, for what the command line doesn't say. The slot has to hold like one
        that was typed: two that use the same thing at once break each other. The disk space is only looked at where it can be."""
        self.slots, self.disk = list(dict.fromkeys(args.slot or ([slot] if slot else []))), (disk or 0) if args.disk is None else args.disk
        self.quiet = getattr(args, "quiet", False)
        self.file_slot, self.disk_asked = slot if not args.slot else None, bool(args.disk)
        self.told = False           # files_disk()
        # what only the queue can give: without it the command isn't started either (as with --strict)
        self.asked = [self.word(n) for n in self.slots] + (["--disk"] if self.disk_asked else []) + (
            ["--max-cpu"] if cpu and cpu.only_there() else [])
        self.wait, self.only_strict, self.strict = args.max_wait, args.strict, args.strict or bool(self.asked)
        self.cmd, self.session = cmd, args.session
        # (both clocks: the first stands still while a Mac or Linux sleeps, the second can be set back)
        self.end, self.end_at = (time.monotonic() + self.wait, time.time() + self.wait) if self.wait else (None, None)
        self.reason = None          # GAVE_UP once it has

    def word(self, slot):
        return "the slot %s in .loadcap.json" % slot if slot == self.file_slot else "--slot " + slot

    def no_disk(self, where):
        """The free space can't be checked there. -> exit code, or None: only the project asked for it, so the command runs."""
        if self.disk_asked:
            return self.unconfirmed(["--disk"], where)
        self.disk = 0
        if not self.quiet:
            say("the free disk space (disk in .loadcap.json) can't be checked %s" % where)
        return None

    def files_disk(self, lease):
        """Once, when it waits for disk space that only the project's file asks for: nobody typed that number here. Else None."""
        reason = lease.get("reason") or ""
        if self.told or not self.disk or self.disk_asked or not reason.startswith(run_wait.DISK) or not re.search("needs |asked for ", reason):
            return None
        self.told = True
        return "loadcap run: .loadcap.json asks for %s of free disk space; with --disk 0 this run doesn't wait for it" % run_wait.memory(self.disk)

    def left(self):
        return math.inf if self.end is None else min(self.end - time.monotonic(), self.end_at - time.time())

    def nap(self, lease=None):
        """How long to sleep until the next look at the queue. The first one in it looks more often: the machine may be free
        until it sees that it can start. Not while its job is paused: that can take days."""
        s = 0.5 if lease and lease.get("position") == 1 and not lease.get("on_hold") else 2.0
        return min(s, self.left()) if self.left() > 0 else s

    def place(self):
        """Whose place in the queue it is: this command, in this folder, of this agent."""
        ids = self._ids()
        raw = json.dumps([self.cmd, os.path.realpath(here()), ids])
        return {"key": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32], "agent": bool(ids)}

    def _ids(self):
        ids = ["%s=%s" % (k, os.environ[k]) for k in AGENT_IDS if os.environ.get(k)]
        session = self.session or os.environ.get("LOADCAP_SESSION_ID")      # (read late: run_nested.forget_job)
        return ids + (["session=%s" % session] if session else [])

    def agent(self):
        """Whose turn in the queue its lease takes (core/order.py): the same for all commands of one conversation. None: the
        coordinator works it out from the processes."""
        ids = self._ids()
        return hashlib.sha256(json.dumps(ids).encode("utf-8")).hexdigest()[:32] if ids else None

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
            why += "%s%s" % (": " if why else "", run_wait.said(r["reason"]))
        say("gave up after waiting %g s (--max-wait)%s" % (self.wait, "; " + why if why else ""))
        say("the command was NOT started; this is not a failure of the command")
        if run_wait.disk_tip(r.get("reason")):
            say(run_wait.disk_tip(r["reason"]))
        again = system.command_line(["loadcap"] + sys.argv[1:])
        what, again = "the same command", ": " + again if len(again) <= 300 and again.isprintable() else ""
        if "GIT_PREFIX" in os.environ:      # (a hook. This command by itself would use the place up, and nothing would be committed)
            what, again = "the same Git command", ": Git started this one, as it does for a hook"
        if r.get("kept_s"):
            say("its place in the queue is kept for %s. Do something else meanwhile, then run %s again from the same folder%s" % (
                run_wait.ago(r["kept_s"]), what, again))
        else:
            say("its place in the queue could not be kept. Run %s again later%s" % (what, again))
        raise SystemExit(EX_GAVE_UP)

    def refuse(self, why):
        """--strict, or an option that needs the queue, and there is no queue."""
        if not self.only_strict:
            what = " and ".join(self.asked)
            start = "" if run_ci.name() else "Run `loadcap start`%s, then the same command again. " % (        # (in CI, `why` says what to do)
                " in a terminal outside the sandbox" if service.sandboxed() else "")
            return self.unconfirmed(self.asked, GONE + why, start + (
                "Without `loadcap run` it runs all the same" if ".loadcap.json" in what else "Leave out %s to run it all the same" % what))
        say("coordinator unavailable%s; the command was NOT started (--strict)" % why)
        say("leave out --strict to run the command without a lease" if run_ci.name() else        # (elsewhere an agent might do just that)
            "start the coordinator with `loadcap start`" + (" in a terminal outside the sandbox" if service.sandboxed() else ""))
        return EX_NO_QUEUE

    def why_strict(self):
        """The options for which the command doesn't start without the queue."""
        return "--strict" if self.only_strict else " and ".join(self.asked)

    def confirmed(self, answer):
        """-> the answer to POST /leases, if it repeats what was asked for: an older coordinator ignores what it doesn't know."""
        if answer.get("status") != "refused":
            missing = [self.word(n) for n in self.slots if n not in (answer.get("slots") or ())] + \
                (["--disk"] if self.disk_asked and answer.get("disk_gb") != self.disk else [])
            if missing:
                raise NotConfirmed(missing, OLD)
            if self.disk and answer.get("disk_gb") != self.disk:
                self.no_disk(OLD)
        return answer

    def unconfirmed(self, options, where, instead=None):
        self.reason = "%s can't be confirmed" % " and ".join(options)
        if not instead and any(".loadcap.json" in o for o in options):
            instead = "Without `loadcap run` it runs all the same"
        return unconfirmed(options, where, instead)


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
        "  %s  asked for %s ago, kept for %s more%s" % (
            run_wait.plain(p.get("label"), 60), run_wait.ago(t - p["asked_at"]), run_wait.ago(p["until"] - t),
            ", paused (also when it comes back)" if p.get("held") else "") for p in kept]
