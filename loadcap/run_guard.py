"""A command ends when its `loadcap run` is killed (kill -9, an agent's hard time limit, a closed app). It has a process group of
its own, so nothing else would reach it: the build would go on with its cores and memory, and nobody would read it.

Guard starts a small process in a session of its own for every `loadcap run` whose command has a group of its own. That one is
/bin/sh, which reads from a pipe and takes 2 MB (a Python that waits: 13 MB and 60 ms). When the pipe closes without a word, `loadcap run`
was killed: then the shell becomes this file as a program (`python -I -S`, standard library only), which ends the group, tells the
coordinator why, so that the lease is free at once, and is gone.
The command names itself to that shell before it becomes the command (naming). `loadcap run` alone can come too late: on a busy CI runner
it was killed after its command had started and before it could say which one that was, and the build went on with nobody to end it.

What goes on:
- after `nohup` (SIGHUP is ignored): there somebody wants it to. Not in a CI step, where nothing is to outlive the job (run_ci.py).
- a job that reports by itself (client.py): it is followed on the dashboard, saves checkpoints and may be started again by the coordinator.
- a command in the group of its `loadcap run` (no coordinator, or inside another job): what is sent to that group reaches it anyway, and
  a group of its own that could be ended doesn't exist.
As long as `loadcap run` is there nothing happens, whether it is stopped (Ctrl-Z) or in the background, and whatever the coordinator does.
On Windows the command ends with its `loadcap run` without all this (windows.py, _new_job).
"""
import json
import os
import signal
import subprocess
import sys
import time

TERM_S = 5.0            # from SIGTERM to SIGKILL: a CI runner that killed its step starts the next job soon
ASK_S = 2.0
# The last line says what to end, or that it is over. (`read` fails when the pipe closes, also in the middle of a line.)
WAIT = 'what=; while IFS= read -r line; do [ "$line" = over ] && exit; what=$line; done; [ -n "$what" ] && exec "$@" "$what"'


# ------------------------------------------------------------------------------------------------ in `loadcap run`
class Guard(object):

    def __init__(self):
        from . import run_ci, service, system       # (not at the top: the program below runs without the package)
        self.proc, self.its, self.ci = None, None, run_ci.name() is not None
        if system.WINDOWS or (signal.getsignal(system.SIGHUP) == signal.SIG_IGN and not self.ci):
            return
        try:
            # its own folder and output too, and in CI only a few variables: a runner must neither find it nor wait for it.
            # (Elsewhere all: some Pythons need LD_LIBRARY_PATH. stable_path: `brew upgrade` removes the folder of the version that waits here)
            self.proc = subprocess.Popen(["/bin/sh", "-c", WAIT, "loadcap-guard", service.stable_path(sys.executable), "-I", "-S",
                                          service.stable_path(os.path.abspath(__file__))], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, cwd="/", env=run_ci.clean_env(os.environ) if self.ci else None,
                                         start_new_session=True)
        except OSError as e:
            print("loadcap run: if this `loadcap run` is killed, its command goes on: %s" % (e.strerror or e), file=sys.stderr, flush=True)

    def _tell(self, line):
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except (OSError, ValueError):       # (somebody has ended it)
            pass

    def naming(self, jid, url=None, session=None):
        """-> what the new process has to call before it becomes the command (preexec_fn of Popen), or None. url: the coordinator, if it
        can be reached from here. session: the one that ends with the job.
        That process has the pipe open until it is the command, so the shell can't see its end before it has read the name."""
        if self.proc is None:
            return None
        from . import run_endings
        self.its = {"always": self.ci, "job": jid, "session": session, "url": url, "folder": run_endings.place() if url else None,
                    "reason": run_endings.KILLED}
        pipe, rest = self.proc.stdin.fileno(), json.dumps(self.its).encode()[1:] + b"\n"

        def name():         # (between fork and exec, with other threads in the parent: as little as possible, and no import)
            signal.signal(signal.SIGPIPE, signal.SIG_IGN)
            try:
                os.write(pipe, b'{"pid": %d, ' % os.getpid() + rest)
            except OSError:         # (somebody has ended the shell: the command starts all the same)
                pass
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)       # (as Popen has set it)
        return name

    def begin(self, pid):
        """The command runs: now also with its start time. It is our child, so pid can't be anybody else yet."""
        if self.its is None:
            return
        from . import job_memory
        its = job_memory.here().info(pid)
        self._tell(json.dumps(dict(self.its, pid=pid, born=its[3] if its else None)).encode() + b"\n")

    def finish(self, pgid):
        """A runner has cancelled the step, and the command's first process has ended. In a step that `loadcap run` starts as its shell
        that is only the shell: a build in it that ignores the signal, or takes long to end, would go on without its place in the queue.
        (The runner may kill this process meanwhile: `over` hasn't been said yet, so the shell does the same.)"""
        if self.ci and self.its:
            from . import job_memory
            here = job_memory.here()
            if not _gone(here, pgid, TERM_S):
                _group(pgid, signal.SIGKILL)
                _gone(here, pgid, TERM_S)

    def end(self):
        """The command has ended, or was never started."""
        if self.proc is not None:
            if self.its:
                self._tell(b"over\n")
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.wait()
            self.proc = None


def put(folder, name, note):
    """A small file of JSON, whole or not there at all. (Here, as both sides need it.) -> written
    name: with the id that the coordinator gave the job. While that is off, another user's program may answer on its port: no path."""
    if os.path.basename(name) != name:
        return False
    tmp = os.path.join(folder, ".%s-%d" % (name, os.getpid()))
    try:
        os.makedirs(folder, 0o777 if os.name == "nt" else 0o700, exist_ok=True)      # (as private_folder() in system.py)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(note, f)
        os.replace(tmp, os.path.join(folder, name))
        return True
    except (OSError, ValueError):
        return False


# ------------------------------------------------------------------------------------------------ when it was killed
def _group(pgid, sig):
    """-> False when nobody is left in the group."""
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:         # (macOS says this of a group with nothing but zombies)
        return False


def _gone(system, pgid, seconds):
    """Nobody is left in the group, or only what has ended: in a container often nobody takes that away, now that `loadcap run` is gone."""
    until = time.monotonic() + seconds
    while _group(pgid, 0) and any(i and i[1] == pgid for i in map(system.info, system.pids())):
        if time.monotonic() > until:
            return False
        time.sleep(0.05)
    return True


def _ask(method, url, body=None):
    import urllib.request
    # (never through a proxy: service.urlopen)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(
            url, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"}, method=method), timeout=ASK_S) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def _reports_itself(its):
    try:
        job = _ask("GET", "%s/jobs/%s" % (its["url"], its["job"]))
        return any(job.get(k) for k in ("pid_self", "last_checkpoint_at", "checkpoint_dir"))        # (as in Core.plain_run)
    except Exception:       # (nobody answers: SIGTERM is what makes a training save)
        return False


def _say_why(its):
    import urllib.error
    ended, how = time.time(), {"end_reason": "stopped", "reason": its["reason"]}
    try:
        _ask("POST", "%s/jobs/%s/state" % (its["url"], its["job"]), dict(how, state="finished", exited=True, wrapper=True))
        if its["session"]:
            _ask("DELETE", "%s/sessions/%s" % (its["url"], its["session"]))
    except Exception as e:
        if its["folder"] and not (isinstance(e, urllib.error.HTTPError) and e.code < 500):      # (below that it has answered)
            put(its["folder"], its["job"] + ".json", dict(how, pid=its["pid"], session=its["session"], ended_at=ended))


def main(its):
    """its: what Guard.begin wrote. (An upgrade may have put a newer version of this file here since.)"""
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # (at the end: the standard library comes first)
    import job_memory
    pgid, system = its["pid"], job_memory.here()
    if pgid <= 1 or its["url"] and not its["always"] and _reports_itself(its):
        return
    # A group keeps its number as long as anybody is in it, so only a leader with another start time is somebody else, or one
    # where there was none any more when the command had just been started. (No start time: `loadcap run` was killed at that moment.)
    now = system.info(pgid)
    if now and now[3] != its.get("born", now[3]):
        return
    if not _group(pgid, signal.SIGTERM):
        return                  # (it had ended by itself, and nobody knows how)
    _group(pgid, signal.SIGCONT)        # (paused or slowed by the coordinator)
    if not _gone(system, pgid, TERM_S):
        _group(pgid, signal.SIGKILL)
        if not _gone(system, pgid, TERM_S):
            return              # (the coordinator keeps its place as long as it is there)
    if its["url"]:
        _say_why(its)


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
