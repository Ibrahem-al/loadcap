"""`loadcap run --max-time 40m`: a command that hangs is ended, so that it doesn't keep its place for ever. The clock starts when the
command does, not while it waits in the queue, and stands still while somebody has paused the job.

`loadcap run` counts by itself, so it needs no coordinator. If it is killed, the command ends with it (run_guard.py)."""
import argparse
import signal
import sys
import threading
import time

from . import job_memory, run_max_wait, run_memory, run_wait, service, system

EXIT = 124                      # `loadcap run`'s exit code when it ended the command for its time: that of `timeout`
KEY = run_memory.TIME_KEY       # in config.json: the limit of every run that does not say --max-time
OPTION = "--max-time"
LOOK_S, PAUSED_S = 1.0, 5.0     # how often it looks whether the job is paused, and whether it still is
GRACE_S = 10.0                  # from SIGTERM to SIGKILL: a test runner closes its browsers and databases


def seconds(text):
    """The value of --max-time, written like that of --max-wait."""
    try:
        return run_max_wait.seconds(text)
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError("%r is not a time such as 90, 40m, 1.5h or 1h30m" % text)


def add_option(parser):
    parser.add_argument(OPTION, type=seconds, default=None, metavar="TIME",
                        help="end the command and everything it started when it still runs after this time (90 or 90s, 40m, 1.5h, 1h30m), "
                             "with exit code %d. Waiting and pauses don't count (default: %s in config.json, else none)" % (EXIT, KEY))


def past_lock(flag):
    """With "limits_locked" in config.json: why --max-time may not be so much, or None. flag: in seconds, 0 for no limit."""
    return run_memory.past_lock(OPTION, None if flag is None else flag / 60.0, KEY, "minutes", None)


def words(s):
    """2400 -> "40 min". Exact, unlike run_wait.ago: somebody has set this number."""
    for unit, n in (("h", 3600), ("min", 60)):
        if s >= n and s % (n / 2) == 0:
            return "%g %s" % (s / n, unit)
    return "%g s" % s


def _coordinator():
    """Its pid: a `loadcap run` in the command may have started it, and it is everybody's."""
    try:
        with open(service.pid_file()) as f:
            return int(f.read())
    except (OSError, ValueError):
        return None


class Limit(object):
    """What one run does about its time. flag: --max-time in seconds, None when not given."""
    EXIT = EXIT

    def __init__(self, flag=None):
        self.asked, self.source = flag is not None, OPTION
        if flag is None:
            minutes = run_memory.default(KEY, "minutes")
            self.s, self.source = minutes and minutes * 60, "%s in %s" % (KEY, run_memory.config_path())
        else:
            self.s = flag or None
        self.paused = lambda: False     # has somebody paused the job? (asked only while its first process stands still)
        self.child = self.job = self.thread = None
        self.over, self.left = False, []
        self.stop, self.lock = threading.Event(), threading.Lock()

    def nested(self):
        """Inside another `loadcap run`, which has the default limit already."""
        if not self.asked:
            self.s = None

    def begin(self, child):
        """The command has just started."""
        if not self.s:
            return
        self.child, self.job = child, None if system.WINDOWS else job_memory.Job(job_memory.here(), child.pid, _coordinator)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        used, last, held = 0.0, time.monotonic(), False
        while used < self.s:
            if self.stop.wait(PAUSED_S if held else max(0.01, min(LOOK_S, self.s - used))):
                return
            if self.job:        # (at each look: what has a session of its own is known as the job's only while its parent is there)
                self.job.look()
            now = time.monotonic()
            before, held = held, self._stands_still() and self.paused()
            # (Inside another job a pause stops this process too: then one look takes hours. And rather some seconds too many than too few)
            used, last = used + (0 if before or held else min(now - last, PAUSED_S)), now
        with self.lock:
            if self.stop.is_set() or self.child.poll() is not None:     # (it has just ended by itself)
                return
            self.over = self._ask_to_end()
        if self.over and self.job:
            self._wait_for_end()

    def _stands_still(self):
        if self.job is not None:
            return self.job.system.stopped(self.child.pid)
        import psutil
        try:
            return psutil.Process(self.child.pid).status() == psutil.STATUS_STOPPED
        except psutil.Error:
            return False

    def _ask_to_end(self):
        """-> False when it is gone already"""
        if self.job is None:
            system.pass_on(self.child, signal.SIGTERM, missed=True)         # (Windows: all of it, at once)
            return True
        self.job.look()
        if self.job.root not in self.job.members:
            return False
        for sig in (signal.SIGTERM, signal.SIGCONT):        # (one that stands still gets the first only when it goes on)
            for pid in list(self.job.members):
                self.job.signal(pid, sig)
        return True

    def _wait_for_end(self):
        until = time.monotonic() + GRACE_S
        while time.monotonic() < until:
            time.sleep(0.05)
            self.job.look()
            if not any(self.job.system.info(p) for p in self.job.members):
                return
        self.left = self.job.end()

    def ended(self, name):
        """The command has ended. -> was it at its limit? Then nothing of it runs any more, and that has been said."""
        self.stop.set()
        with self.lock:             # (it may be about to end it at this moment)
            over = self.over
        if over:
            self.thread.join()
            print(self.said(name), file=sys.stderr, flush=True)
        return over

    def said(self, name):
        try:
            locked = past_lock(self.s + 60)
        except (OSError, ValueError):       # (config.json has been broken meanwhile)
            locked = None
        out = ["loadcap run: time limit: '%s' still ran after %s (%s), so it was ended with all its processes (exit code %d). The time in the "
               "queue doesn't count" % (run_wait.plain(name), words(self.s), self.source, EXIT)]
        if self.left:
            out.append("  still there: pid %s" % ", ".join("%d" % p for p in self.left))
        out.append("  If it hangs, it will do so again. Look what it waits for: a server, a question, changes to files (watch mode).\n  If it "
                   "needs longer, %s" % ("ask the user to allow more in %s" % run_memory.config_path() if locked else "allow more with " + OPTION))
        return "\n".join(out)

    def report(self):
        """For the coordinator, with the end of the job. (Some commands return 0 when they are ended.)"""
        return {"end_reason": "failed", "reason": "ended at its time limit of %s (%s)" % (
            words(self.s), OPTION if self.asked else KEY + " in config.json")} if self.over else {}
