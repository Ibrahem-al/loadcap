"""`loadcap run` inside a command that `loadcap run` started. The outer command holds its cores and memory until it ends,
and it waits for the inner one: an inner one that queued would wait for ever. So it runs in the outer one's lease."""
import os
import urllib.error

from . import process_id, system


def _inside(job):
    """Does this process really descend from the job's? LOADCAP_JOB_ID alone does not say so: whatever the command left
    behind (a tmux server) keeps the variable."""
    return inside(job, process_id.ancestors(), system.own_group(job.get("launch_pgid")))


def inside(job, chain, own_group):
    """The same for a process with these ancestors and this process group."""
    group = job.get("launch_pgid")
    if (job.get("pid") or -1) in chain or (group and (group in chain or group == own_group)):
        return True
    # the `loadcap run` around it: its command may ask before it has told the coordinator that it started it
    waiter = job.get("waiter_pid")
    return bool(waiter) and waiter in chain and process_id.birth(waiter) == job.get("waiter_birth")


def outer_lease(ask):
    """The granted lease of the job this process runs in, or None. ask: run_retry.Patient."""
    jid = os.environ.get("LOADCAP_JOB_ID")
    if not jid or "/" in jid:
        return None
    try:
        job = ask("GET", "/jobs/%s" % jid, missing_ok=True)
        if not job or job.get("backend") != "mac" or job.get("state") == "finished" or job.get("exited") or not _inside(job):
            return None
        return next((l for l in ask("GET", "/leases", expect=list) if l.get("job_id") == jid and l.get("status") == "granted"
                     and l.get("backend") == "mac"), None)
    except urllib.error.HTTPError:
        return None


def _size(cpu, ram):
    return " and ".join((["%g core%s" % (cpu, "" if cpu == 1 else "s")] if cpu else []) + (["%g GB" % ram] if ram else []))


def line(lease, cpu, ram, gpu):
    """What the user is told. cpu, ram: only what was asked for explicitly."""
    held = lease.get("cpu_cores") or 0, lease.get("ram_gb") or 0
    more = [w for w in (_size(cpu if (cpu or 0) > held[0] else 0, ram if (ram or 0) > held[1] else 0),
                        "the GPU" if gpu and not lease.get("gpu") else "") if w]
    return "loadcap run: already inside a loadcap job, running in its %s%s" % (
        _size(*held) or "lease", " (less than the %s asked for)" % " and ".join(more) if more else "")
