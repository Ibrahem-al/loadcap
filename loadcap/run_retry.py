"""`loadcap run` and a coordinator that goes away: try again for about a minute (a restart after an upgrade, or by
launchd or systemd, takes seconds), then give up, so that the command can run without it."""
import http.client
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error

GIVE_UP_S = 60.0
PAUSE_S = 2.0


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

    def __call__(self, method, path, body=None, already=None, expect=dict, missing_ok=False):
        """already: asked before a request is repeated, whether the one that got no answer went through after all.
        missing_ok: a 404 is an answer (None)."""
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
                if missing_ok and isinstance(e, urllib.error.HTTPError) and e.code == 404:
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
            if failures == 2 and not self.quiet:        # (one slow answer is nothing to talk about)
                print("loadcap run: the coordinator does not answer; trying again for up to a minute, then %s"
                      % ("loadcap gives up (--strict)" if self.limit and self.limit.strict else "the command runs directly"),
                      file=sys.stderr, flush=True)
            time.sleep(PAUSE_S)


def lease_of(api, jid):
    """The lease of a job, in the form of the answer to POST /leases, if it has one."""
    for l in api("GET", "/leases"):
        if l.get("job_id") == jid:
            return dict(l, lease_id=l["id"])
    return None


def ended_by_user(job):
    return job.get("state") == "finished" or (job.get("desired") == "paused" and job.get("reason") == "user")


class Tidy(object):
    """What `loadcap run` leaves behind in a coordinator that does not answer now: a job, a lease, a session. When it
    is back they must not hold the machine for a command that runs without them."""
    EVERY_S = 10.0

    def __init__(self, api, jid, lid, sid):
        self.api, self.lock, self.stop = api, threading.Lock(), threading.Event()
        self.left = [r for on, r in (
            (jid, ("POST", "/jobs/%s/state" % jid, {"state": "finished", "exited": True, "end_reason": "cancelled"})),
            (lid, ("DELETE", "/leases/%s" % lid, None)),
            (sid, ("DELETE", "/sessions/%s" % sid, None))) if on]

    def once(self):
        """True when nothing is left to do."""
        with self.lock:
            while self.left:
                try:
                    self.api(*self.left[0], timeout=3)
                except urllib.error.HTTPError as e:
                    if e.code >= 500:
                        return False
                except Exception:
                    return False
                self.left.pop(0)
            return True

    def in_background(self):
        def loop():
            while not self.once() and not self.stop.wait(self.EVERY_S):
                pass
        threading.Thread(target=loop, daemon=True).start()

    def finish(self):
        self.stop.set()
        self.once()


def _terminal_signals_us():
    """Is this process in the foreground of a terminal? Then Ctrl-C reaches the command too, without our help."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(fd)


def call(cmd, popen=subprocess.Popen):
    """subprocess.call, but SIGINT, SIGTERM and SIGHUP are passed on to the command, and its own exit code is kept
    (subprocess.call kills it at once when a handler raises)."""
    child, early = [], []

    def forward(signum, _frame):
        if not child:
            early.append(signum)        # (raising now could leave a command behind that has just been started)
        elif signum != signal.SIGINT or not _terminal_signals_us():
            child[0].send_signal(signum)
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    before = {s: h for s, h in before.items() if h != signal.SIG_IGN}       # (nohup)
    for s in before:
        signal.signal(s, forward)
    try:
        child.append(popen(cmd))
        for s in early:
            child[0].send_signal(s)
        return child[0].wait()
    finally:
        for s, h in before.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)
