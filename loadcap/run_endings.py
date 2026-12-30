"""How a `loadcap run` command ended, when the coordinator could not be told (it is restarting, or away for hours).

`loadcap run` then leaves a small file per job in LOADCAP_HOME/run/endings-<port>/, and the coordinator reads and removes it
when it is back (Core.take_endings). In an agent's sandbox the loadcap home cannot be written to: no file, and the
coordinator says that it does not know how the command ended."""
import json
import math
import os
import re
import stat
import time
import urllib.error

from . import service

NAME_RE = re.compile(r"(j_[0-9a-f]{1,32})\.json$")
ENDS = ("done", "failed", "cancelled", "refused", "not_started")
MAX_BYTES = 4096
# The reason of a running job whose command runs outside the queue (Core.runs_directly): it holds no lease, and nothing
# pauses, stops or slows it. It ends when its `loadcap run` says so, or has gone.
DIRECT_REASON = "runs directly, outside the queue, because loadcap did not answer"
DIRECT_ORPHAN = "runs directly, outside the queue; its loadcap run is gone, so how it ends will not be known"
DIRECT_UNKNOWN = "ran directly, outside the queue; how it ended is not known"
AT_ONCE = 200                   # files read in one look
KEEP_S = 30 * 86400.0           # a file for a job this database does not know (another LOADCAP_DB) is kept this long


def folder(run_dir, port):
    return os.path.join(run_dir, "endings-%d" % port)


# ------------------------------------------------------------------------------------------------ `loadcap run`
def tell(api, jid, body, pid=None, session=None):
    """Report the end of a job; leave it in a file if nobody could be told. pid: the command's process, if it was
    started for this job. session: the session that ends with it."""
    ended = time.time() - body.get("ended_s_ago", 0)        # (before the request: it can take long to fail)
    try:
        api("POST", "/jobs/%s/state" % jid, body)
    except urllib.error.HTTPError as e:
        if e.code >= 500:
            leave(jid, body, pid, session, ended)   # (below that it has answered: it does not know the job)
    except Exception:
        leave(jid, body, pid, session, ended)


def leave(jid, body, pid=None, session=None, ended=None):
    """-> written. Only for the coordinator of this loadcap home: another one would never look here."""
    given = os.environ.get("LOADCAP_URL", "").rstrip("/")
    if given not in ("", "http://127.0.0.1:%d" % service.port(), "http://localhost:%d" % service.port()) or \
            not os.path.isdir(service.home()):
        return False
    note = {k: body[k] for k in ("end_reason", "reason", "run_s", "cpu_s", "memory_limit_gb") if body.get(k) is not None}
    note.update(pid=pid, session=session, ended_at=ended or time.time())
    path = folder(os.path.join(service.home(), "run"), service.port())
    tmp = os.path.join(path, ".%s-%d" % (jid, os.getpid()))
    try:
        os.makedirs(path, 0o700, exist_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(note, f)
        os.replace(tmp, os.path.join(path, jid + ".json"))      # (whole or not there at all)
        return True
    except (OSError, ValueError):
        return False


# ------------------------------------------------------------------------------------------------ the coordinator
def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def read(path, jid):
    """The ending left for a job, or None. Never follows a link, never waits for a FIFO, believes only what fits."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(os.path.join(path, jid + ".json"), flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            note = json.loads(f.read(MAX_BYTES + 1)[:MAX_BYTES].decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
    if not isinstance(note, dict) or note.get("end_reason") not in ENDS or not _number(note.get("ended_at")):
        return None
    out = {"end_reason": note["end_reason"], "ended_at": float(note["ended_at"])}
    out.update({k: note[k] for k in ("run_s", "cpu_s", "memory_limit_gb") if _number(note.get(k))})
    out.update({k: note[k][:300] for k in ("reason", "session") if isinstance(note.get(k), str) and note[k]})
    out["pid"] = note["pid"] if isinstance(note.get("pid"), int) and note["pid"] > 1 else None
    return out


def waiting(path, after=""):
    """The ids of the jobs an ending was left for, at most AT_ONCE: those behind `after` first, then from the beginning."""
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return []
    ids = [m.group(1) for m in map(NAME_RE.match, names) if m]
    return ([i for i in ids if i > after] + [i for i in ids if i <= after])[:AT_ONCE]


def remove(path, jid, older_than=0.0):
    path = os.path.join(path, jid + ".json")
    try:
        if not older_than or time.time() - os.lstat(path).st_mtime > older_than:
            os.unlink(path)
    except OSError:
        pass
