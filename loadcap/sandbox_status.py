"""`loadcap status` from inside an agent's sandbox that blocks 127.0.0.1: the short view.

The coordinator keeps one small file next to the sandbox queue's (sandbox_queue.py), which the sandbox can read and not
write: LOADCAP_HOME/run/sandbox-<port>/status.json. It is written when something in it has changed, at most once a
second, and otherwise every REFRESH_S, so that its age says whether it is still true.

What is in it is all that a sandboxed command can learn here: view() is the list. See "The short status" in
docs/SECURITY_REVIEW.md. The reading side takes every value for untrusted text all the same.
"""
import json
import logging
import os
import sys
import time
import urllib.error

from . import run_endings, run_wait, sandbox_queue as sq, service, status_json, system

LOG = logging.getLogger("loadcap")
FILE = "status.json"
VERSION = 1
REFRESH_S = 20              # coordinator: written again after this time, also when nothing has changed
CHANGE_S = 1.0              # ...and at most this often when something has
STALE_S = 60                # reader: older than this is not shown
MAX_BYTES = 128 * 1024      # reader: a larger file is not ours
MOST = 50                   # jobs listed; the others are counted
LABEL, REASON = 120, 200    # characters
UNNAMED = "a job without a label"


# ----------------------------------------------------------------------------------------------- coordinator
def _known(words):
    """What a command is, in words of loadcap's own table ("cargo build"), or that it has no label. Never its text."""
    from . import run_sizes, usual_sizes
    argv = run_sizes.unwrap(list(words))
    key = usual_sizes.table_key([run_sizes.program(argv[0])] + argv[1:]) if argv else None
    return " ".join(key) if key else UNNAMED


def command_name(j):
    """What a job is called where its command is not shown, or None if its label was given: without --label `loadcap run`
    takes the command line for one."""
    label = j["label"] or ""
    try:
        words = system.split_line(j["resume_cmd"] or "")
    except ValueError:
        words = []
    inner = words[words.index("--") + 1:] if "--" in words else words       # (run_memory.Limit.again)
    if label in ("", j["id"]) or label in (" ".join(words)[:120], " ".join(inner)[:120]):
        return _known(inner if label == " ".join(inner)[:120] else words)
    return None


def _label(core, j, boxed):
    """boxed: None, or for a job of the sandbox queue whether its client says that the label was given."""
    label = j["label"] or ""
    name = command_name(j) if boxed is None else None if boxed else _known(label.split())
    return name or run_wait.plain(core.scrub(label), LABEL) or UNNAMED


def _job_reason(r):
    """Only words that loadcap itself has for it: a job can also report a text of its own, or a failure that names a file."""
    from .core.config import CONFIRM_STOPPED, DETACHED, DETACHED_REASON, NO_CHECKPOINT, PAUSE_REASONS, WAITING
    if not isinstance(r, str):
        return None
    if r in PAUSE_REASONS or r in (run_endings.DIRECT_REASON, run_endings.DIRECT_ORPHAN, CONFIRM_STOPPED, NO_CHECKPOINT):
        return r
    return DETACHED_REASON if r.startswith(DETACHED) else WAITING if r.startswith(WAITING) else None


def view(core, boxed):
    """boxed: {job id: was its label given} for the jobs of the sandbox queue. Those are all marked private, only to keep
    them out of the published snapshot. Of any other private job nothing is said but that it is there."""
    queue = {r["job_id"]: r for r in core.queue() if r["job_id"]}
    hidden = {r["job_id"] for r in core.db.q("SELECT job_id FROM leases WHERE private=1 AND status IN ('granted','queued')")}
    jobs, private = [], 0
    for j in core.db.q("SELECT * FROM jobs WHERE state != 'finished' ORDER BY created_at"):
        row = queue.get(j["id"])
        if j["id"] not in boxed and (j["id"] in hidden or core._private_owner(job_id=j["id"])):
            private += 1
            continue
        reasons = [_job_reason(j["reason"])]
        if row and row["backend"] == "mac" and row["reason"] != "waiting":      # (others quote what a session reported)
            reasons.append(run_wait.plain(row["reason"], REASON))
        jobs.append({"label": _label(core, j, boxed.get(j["id"])), "state": "queued" if row and not j["pid"] else j["state"],
                     "position": row["position"] if row else None, "reason": ", ".join(r for r in reasons if r) or None})
    jobs.sort(key=lambda j: j["position"] or 0)         # (what runs first, then the queue in its order)
    return {"jobs": jobs[:MOST], "more": len(jobs[MOST:]), "private": private}


class Writer(object):
    """Keeps the file of a sandbox_queue.Server up to date. tick() is called about twice a second."""

    def __init__(self, server):
        self.server, self.core = server, server.core
        self.opened = self.shown = self.changes = None
        self.looked = self.wrote = -1e9

    def tick(self):
        """Never fails: the queue does not depend on it."""
        try:
            self._tick()
        except Exception:
            LOG.exception("short status")
            self.wrote = time.monotonic()       # (tried again after REFRESH_S)

    def _tick(self):
        t = time.monotonic()
        due = t - self.wrote >= REFRESH_S or self.opened != self.server.opened      # (opening has removed the file)
        changes = self.core.db.conn.total_changes       # (sqlite's own count: no write to the database is missed)
        if not due and (t - self.looked < CHANGE_S or self.changes == changes):
            return
        self.looked, self.changes = t, changes
        v = view(self.core, {c["job_id"]: c.get("named") is True for c in self.server.clients.values() if c.get("job_id")})
        if due or v != self.shown:
            self.server.put(FILE, dict(v, v=VERSION, at=time.time()))
            self.shown, self.wrote, self.opened = v, t, self.server.opened


def remove(path):
    """When the coordinator stops, and when one starts with the sandbox queue switched off."""
    try:
        d = sq.private_dir(path)
    except (OSError, AttributeError):       # (AttributeError: Windows, which has no such folder)
        return
    try:
        os.unlink(FILE, dir_fd=d)
    except OSError:
        pass
    finally:
        os.close(d)


# ---------------------------------------------------------------------------------------------------- reader
class Unavailable(Exception):
    at = None       # when the last status was written, if it is only too old


def _count(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10 ** 6


def _checked(doc):
    """The file as it should be, or None."""
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), list) or len(doc["jobs"]) > MOST or \
            not _count(doc.get("more")) or not _count(doc.get("private")) or \
            not isinstance(doc.get("at"), (int, float)) or isinstance(doc["at"], bool) or not 0 < doc["at"] < 1e11:
        return None
    jobs = []
    for j in doc["jobs"]:
        if not isinstance(j, dict) or not isinstance(j.get("label"), str) or not isinstance(j.get("state"), str) or \
                not (j.get("position") is None or _count(j["position"])) or not isinstance(j.get("reason") or "", str):
            return None
        jobs.append({"label": run_wait.plain(j["label"], LABEL) or UNNAMED, "state": run_wait.plain(j["state"], 20),
                     "position": j.get("position"), "reason": run_wait.plain(j.get("reason"), 2 * REASON)})
    return dict(doc, jobs=jobs)


def _load():
    fds = []
    try:
        fds.append(sq.private_dir(sq.folder()))
        fds.append(sq.open_plain("box", os.O_RDONLY, fds[0]))
        if not sq.write_locked(fds[1]):
            raise Unavailable(sq.NOT_THERE)
        try:
            with os.fdopen(sq.open_plain(FILE, os.O_RDONLY, fds[0]), "rb") as f:
                raw = f.read(MAX_BYTES + 1)
        except FileNotFoundError:
            raise Unavailable("it runs, but has written no short status yet: try again in a few seconds. If it stays so, "
                              "restart it in a terminal (`loadcap shutdown`, `loadcap start`): it may be an older version")
    except FileNotFoundError:
        raise Unavailable(sq.NOT_THERE)
    except OSError as e:
        raise Unavailable(sq.why(e))
    finally:
        for fd in fds:
            os.close(fd)
    try:
        doc = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
    except (ValueError, RecursionError):
        doc = None
    if isinstance(doc, dict) and doc.get("v") != VERSION:
        raise Unavailable("another version of loadcap runs outside the sandbox: restart it")
    doc = _checked(doc)
    if doc is None:
        raise Unavailable("its short status cannot be read")
    age = time.time() - doc["at"]
    if age > STALE_S:
        old = Unavailable("its last short status is %s old, so it is not shown: it hangs, or the machine has just woken up"
                          % run_wait.ago(age))
        old.at = doc["at"]
        raise old
    if age < -5:
        raise Unavailable("its short status has a time in the future, so it is not shown")
    return doc, max(0, age)


def applies(error):
    """Is the short view the answer to this failed request?"""
    return not isinstance(error, urllib.error.HTTPError) and sq.usable()


def show(as_json=False):
    """-> exit code"""
    try:
        doc, age = _load()
    except Unavailable as e:
        if as_json:
            return status_json.no_answer(str(e), e.at)
        # (never like an empty queue: someone would start the same build again)
        print("loadcap: queue status unavailable in this agent's sandbox: %s\nThis does not mean that the queue is empty.\n%s"
              % (e, service.SANDBOX_DOC), file=sys.stderr)
        return 1
    if as_json:         # (the short view has no ids)
        return status_json.answer([(None, j["label"], j["state"], j["position"] or None, j["reason"] or None) for j in doc["jobs"]],
                                  doc["at"], doc["more"] + doc["private"])
    print("Short view from inside this agent's sandbox, written %s ago (`loadcap status` in a terminal shows more)"
          % run_wait.ago(age))
    total = len(doc["jobs"]) + doc["more"] + doc["private"]
    print("Active jobs (%d):" % total if total else "Active jobs: none")
    for j in doc["jobs"]:
        extra = ["number %d in the queue" % j["position"]] if j["position"] else []
        extra += [j["reason"]] if j["reason"] else []
        print("  %-14s  %s%s" % (j["state"], j["label"], " [%s]" % ", ".join(extra) if extra else ""))
    if doc["more"]:
        print("  and %d more" % doc["more"])
    if doc["private"]:
        print("  a private job" if doc["private"] == 1 else "  %d private jobs" % doc["private"])
    return 0
