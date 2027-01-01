"""`loadcap run` and a coordinator that goes away: try again for about a minute (a restart after an upgrade, or by
launchd or systemd, takes seconds), then give up, so that the command can run without it."""
import http.client
import itertools
import json
import os
import signal
import sys
import threading
import time
import urllib.error

from . import process_id, run_endings, run_sizes, system

GIVE_UP_S = 60.0
PAUSE_S = 2.0


def _readable(text):
    """No control characters: while the coordinator is off, another user's program can answer on its port."""
    return "".join(c if c.isprintable() or c == "\n" else " " for c in text)


def http_error_text(e):
    """The coordinator's own words for an HTTP error ({"error": ...}), else the status and body."""
    raw = e.read().decode("utf-8", "replace")
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if isinstance(doc, dict):
        msg = doc.get("error") or doc.get("detail")
        if isinstance(msg, str) and msg:
            return _readable(msg)
    return "HTTP %s: %s" % (e.code, _readable(raw.strip()[:300]) or e.reason)


class Gone(Exception):
    """The coordinator cannot be used; str() says why. The command has not been started."""


def is_trouble(e, method="GET"):
    """The coordinator could not be asked, as opposed to: it answered that the request is wrong."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500 or method == "GET"        # (a poll that worked before: something else has its port)
    return isinstance(e, (OSError, http.client.HTTPException, ValueError))


class Patient(object):
    """api() that puts up with an outage. Never starts a coordinator, and leaves Ctrl-C and SIGTERM alone."""

    def __init__(self, api, quiet=False, limit=None):
        """limit: run_max_wait.Limit (--max-wait, --strict)."""
        self.api, self.quiet, self.limit = api, quiet, limit
        self.failing = False
        self.on_hold = False        # the job is paused: it is not given up after a minute (Run.look)

    def __call__(self, method, path, body=None, already=None, expect=dict, missing_ok=False):
        """already: asked before a request is repeated, whether the one that got no answer went through after all.
        missing_ok: a 404 is an answer (None), and so is the 405 of a coordinator that doesn't know the request."""
        since, failures = None, 0
        while True:
            t0 = time.monotonic()
            try:
                done = already() if failures and already else None
                r = done or self.api(method, path, body)
                if not isinstance(r, expect):
                    raise ValueError("not an answer of the coordinator")
                self.failing = False
                return r
            except Gone:            # (the way out of an agent's sandbox has done its own waiting: sandbox_queue.py)
                self.failing = True
                raise
            except Exception as e:
                if missing_ok and isinstance(e, urllib.error.HTTPError) and e.code in (404, 405):
                    self.failing = False
                    return None
                if not is_trouble(e, method):
                    raise
                if isinstance(e, urllib.error.HTTPError) and method != "GET":
                    # it is there but cannot store anything (a full disk): waiting does not help
                    self.failing = True
                    raise Gone("it answers with an error")
            self.failing = True
            since, failures = t0 if since is None else since, failures + 1
            if self.limit:
                self.limit.check()      # (may exit: --max-wait)
            if time.monotonic() - since >= GIVE_UP_S:
                raise Gone("no answer for a minute")
            if failures == 2:        # (one slow answer is nothing to talk about)
                self.say_away()
            time.sleep(PAUSE_S)

    def say_away(self):
        if self.quiet:
            return
        then = "loadcap gives up (%s)" % self.limit.why_strict() if self.limit and self.limit.strict else "the command runs directly"
        print("loadcap run: the coordinator does not answer; trying again %s"
              % ("until it does, as the job is paused" if self.on_hold else "for up to a minute, then " + then),
              file=sys.stderr, flush=True)


def lease_of(api, jid):
    """The lease of a job, in the form of the answer to POST /leases, if it has one."""
    for l in api("GET", "/leases"):
        if l.get("job_id") == jid:
            return dict(l, lease_id=l["id"])
    return None


def refused(ask, lid):
    """The lease `lid`, which GET /leases doesn't show any more, if it was refused while it waited (a cap was lowered). That is
    final: a request that is sent again could be granted. (GET /state shows it for an hour, also with an older coordinator;
    a newer one gives the same answer to a second request.)"""
    return next((l for l in ask("GET", "/state").get("leases") or [] if l.get("id") == lid and l.get("status") == "refused"), None)


def ended_by_user(job):
    return job.get("state") == "finished" or (job.get("desired") == "paused" and job.get("reason") == "user")


def on_hold(job):
    """Paused while it waited: it keeps its place, and Resume lets it go on. (Not a stopped one: that has given up its
    place, so it is `exited`.)"""
    return job.get("state") == "paused" and job.get("desired") == "paused" and not job.get("exited", True)


def still_on_hold(api, jid, known):
    """Asked when the polls have failed for too long. known: it was paused at the last answer. Without a coordinator nobody can
    have resumed it since."""
    try:
        return on_hold(api("GET", "/jobs/%s" % jid, timeout=3))
    except Exception:
        return known


def last_look(ask, api, jid):
    """The job, right before its command starts. `claimed`: the coordinator knows that it starts now, and keeps its lease for it.
    An older coordinator can only be asked how the job is (no answer: {}), and gives the lease back at a Cancel."""
    r = ask("POST", "/jobs/%s/claim" % jid, {}, missing_ok=True)
    return job_now(api, jid) if r is None else r


def job_now(api, jid):
    try:
        r = api("GET", "/jobs/%s" % jid, timeout=2)
        return {k: r[k] for k in ("state", "desired", "reason", "exited") if k in r}
    except urllib.error.HTTPError as e:
        return {"claimed": False} if e.code == 404 else {}      # (it has forgotten the job)
    except Exception:
        return {}


def is_over(job):
    """It was cancelled or stopped before its command started."""
    return ended_by_user(job) or bool(job.get("over"))


def not_yet(job):
    """It was paused after its lease was granted, or its lease has gone back into the queue since."""
    return on_hold(job) or (job.get("claimed") is False and not is_over(job))


def until_heard(ask, over):
    """ask() again and again until the coordinator has answered, or `over` (an Event) is set. -> the answer, or None"""
    while True:
        try:
            return ask()
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return None
        except Exception:
            pass
        if over.wait(PAUSE_S):
            return None


class Tidy(object):
    """What `loadcap run` leaves behind in a coordinator that does not answer now: a job, a lease, a session. When it
    is back they must not hold the machine for a command that runs without them. runs: the command does run (directly),
    so its job and its session go on without a lease, and end once it has ended (ran). reason: why it did not run."""
    SOON_S, EVERY_S = (1.0, 2.0, 5.0), 10.0         # (what the coordinator says about the job is wrong until it knows)

    def __init__(self, api, jid, lid, sid, runs=False, reason=None):
        self.api, self.lock, self.stop = api, threading.Lock(), threading.Event()
        self.jid, self.sid, self.usage, self.ended = jid, sid, run_sizes.Usage(), None
        self.end = {"state": "finished", "exited": True, "end_reason": "cancelled", "reason": reason}
        self.direct = {"state": "running", "direct": True}
        self.left = [r for on, r in (
            (jid, ("POST", "/jobs/%s/state" % jid, self.direct if runs else self.end)),
            (lid, ("DELETE", "/leases/%s" % lid, None)),
            (sid and not runs, ("DELETE", "/sessions/%s" % sid, None))) if on]

    def ended_meanwhile(self):
        """Asked once, right before the command is started without the queue: has the user cancelled or stopped its job? No
        answer is a no. Otherwise the job runs directly from here on, and can't be cancelled any more."""
        try:
            return bool(self.jid) and ended_by_user(self.api("POST", "/jobs/%s/state" % self.jid, self.direct, timeout=3))
        except Exception:
            return False

    def started(self, proc):
        """The command runs. From now on this is said until it is heard, also if the job was cancelled in between."""
        self.usage = run_sizes.Usage()
        self.direct["child"] = process_id.myself(proc.pid) or {"pid": proc.pid}
        self.in_background()

    def once(self):
        """True when nothing is left to do."""
        with self.lock:
            while self.left:
                method, path, body = self.left[0]
                if body and self.ended:
                    body = dict(body, ended_s_ago=round(time.time() - self.ended, 2))
                try:
                    self.api(method, path, body, timeout=3)
                except urllib.error.HTTPError as e:
                    if e.code >= 500:
                        return False
                except Exception:
                    return False
                self.left.pop(0)
            return True

    def in_background(self):
        def loop():
            for pause in itertools.chain(self.SOON_S, itertools.repeat(self.EVERY_S)):
                if self.once() or self.stop.wait(pause):
                    return
        threading.Thread(target=loop, daemon=True).start()

    def ran(self, rc, report):
        """The command has ended with this exit code, which is returned. report: run_memory.Limit.report()."""
        ended, run_s = time.time(), self.usage.fields()["run_s"]        # (before the lock: a slow request may hold it)
        with self.lock:
            self.ended = ended
            if self.jid:
                self.end = {**self.direct, "state": "finished", "exited": True, "wrapper": True, "end_reason": "failed" if rc else "done",
                            "run_s": run_s, **({"reason": run_endings.why_failed(rc)} if rc > 0 else {}), **report}
                if self.end["end_reason"] == "not_started":
                    del self.end["run_s"]
                self.left = [("POST", "/jobs/%s/state" % self.jid, self.end)] + [r for r in self.left if r[0] != "POST"]
            if self.sid:
                self.left.append(("DELETE", "/sessions/%s" % self.sid, None))
        return rc

    def finish(self):
        self.stop.set()
        self.once()
        with self.lock:
            if self.left and self.left[0][0] == "POST":     # still away: it reads how the job ended when it is back
                run_endings.leave(self.jid, self.end, None, self.sid, self.ended)


def _terminal_signals_us():
    """Is this process in the foreground of a terminal? Then Ctrl-C reaches the command too, without our help."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except (OSError, AttributeError):       # (Windows has no /dev/tty: system.pass_on knows what a console does)
        return False
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(fd)


def call(cmd, popen=system.start, started=None):
    """subprocess.call, but SIGINT, SIGTERM, SIGHUP and SIGQUIT are passed on to the command, and its own exit code is kept
    (subprocess.call kills it at once when a handler raises). started: is told its Popen."""
    child, early = [], []

    def forward(signum, _frame):
        if not child:
            early.append(signum)        # (raising now could leave a command behind that has just been started)
        elif signum not in (signal.SIGINT, system.QUIT) or not _terminal_signals_us():
            system.pass_on(child[0], signum, group=False)
    before = {s: signal.getsignal(s) for s in system.END_SIGNALS + ((system.QUIT,) if system.QUIT else ())}
    before = {s: h for s, h in before.items() if h != signal.SIG_IGN}       # (nohup)
    for s in before:
        signal.signal(s, forward)
    try:
        child.append(popen(cmd, own_group=False))
        for s in early:
            system.pass_on(child[0], s, group=False, missed=True)
        if started:
            started(child[0])
        return system.wait(child[0])
    finally:
        if child:
            system.ended(child[0])
        for s, h in before.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)
