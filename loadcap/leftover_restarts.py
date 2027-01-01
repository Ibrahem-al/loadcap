"""For `loadcap leftovers`: test runs and watchers that something else starts again, and what that is. Ending such a run
doesn't help, so it is only shown, with the process that has to end instead. Nothing here sends a signal."""
import os

from . import leftover_kinds as kinds
from . import leftovers

KINDS = {kinds.TEST, kinds.TEST_WATCH, kinds.WATCH, kinds.TYPES}
AGAIN_S = 2.0               # so long after --stop it is looked whether the same command runs again


class Restarted(object):
    """A run (proc, kind), the living process that starts it (by; None: a service manager), why we think so, and the agent
    (a process) that runs that one, if any."""

    def __init__(self, proc, kind, by, why, agent=None):
        self.proc, self.kind, self.by, self.why, self.agent = proc, kind, by, why, agent
        self.agent_name = kinds.agent(agent.argv, agent.exe) if agent else None


def find(table, items, jobs=(), own=()):
    """items: what leftovers.find has found (ending one of those ends what restarts it too)."""
    roots, listed, out = leftovers.adopters(table), {p.pid for i in items for p in i.tree}, []
    for p in table.values():
        kind = kinds.kind(p.argv, p.exe)
        if kind not in KINDS or p.pid in listed or p.pid in own:
            continue
        above = _above(p, table)
        if any(kinds.kind(q.argv, q.exe) in KINDS for q in above):
            continue                                    # a worker of a run that is looked at itself
        if _in_use(p, above, jobs):
            continue
        r = _restarter(p, kind, above, roots)
        if r:
            out.append(r)
    return sorted(out, key=lambda r: r.proc.pid)


def _above(p, table):
    out = []
    while leftovers.parent(p, table) and table[p.ppid] not in out:
        p = table[p.ppid]
        out.append(p)
    return out


def _in_use(p, above, jobs):
    """A job of loadcap's, or something in an open terminal: whoever started it there knows what it does."""
    if set(jobs) & ({q.pid for q in [p] + above} | {leftovers._try(lambda: os.getpgid(p.pid))}):
        return True
    if any(q.read_env().get("LOADCAP_JOB_ID") or kinds.is_loadcap(q.argv) for q in [p] + above):
        return True
    return p.in_open_terminal()


def _restarter(p, kind, above, roots):
    """What is certain by name: nodemon and the like, a loop in a shell, a service of launchd or systemd."""
    for n, q in enumerate(above):
        if kinds.agent(q.argv, q.exe) or kinds.is_multiplexer(q.argv, q.exe):
            return None
        if kinds.restarts(q.argv, [p.argv] + [x.argv for x in above[:n]]):
            agent = next((a for a in above[n + 1:] if kinds.agent(a.argv, a.exe)), None)
            return Restarted(p, kind, q, "it starts the run again when that ends", agent)
        if not (kinds.is_wrapper(q.argv) or kinds.shell_script(q.argv)):
            return None
    top = above[-1] if above else p
    service = _service(top) if top.ppid in roots else ""
    return Restarted(p, kind, None, "it is part of the service %s, which may start it again" % service) if service else None


def _service(top):
    """The name of the service that this process is the first one of, or ""."""
    if leftovers.MAC:
        return leftovers.service_label(top) or "" if top.session() == 1 else ""
    unit = leftovers._try(top.unit, "")
    return unit if unit != leftovers._own_unit() else ""


# ------------------------------------------------------------------------------------------------ after --stop
def again(argv, folder, before, table):
    """The process that runs this command in this folder and wasn't there before (another processes()), or None."""
    return next((p for p in table.values() if (p.pid not in before or before[p.pid].birth != p.birth)
                 and p.argv == argv and p.cwd() == folder), None)


def starter(p, table):
    """The living process that started p, past shells and `npm run`; None when that has ended too."""
    return next((q for q in _above(p, table) if kinds.restarts(q.argv) or not kinds.is_wrapper(q.argv)), None)


# ---------------------------------------------------------------------------------------------------- showing
def name(p):
    return "process %d (%s)" % (p.pid, leftovers._line(p.argv, p.cwd(), 80))


def record(r):
    return {"pid": r.proc.pid, "kind": r.kind, "command": leftovers.command(r.proc.argv), "folder": r.proc.cwd(),
            "started_by": {"pid": r.by.pid, "command": leftovers.command(r.by.argv)} if r.by else None, "why": r.why,
            "agent": r.agent_name, "agent_pid": r.agent.pid if r.agent else None}


def show(found):
    if not found:
        return
    print("\nNot left over, and ending them doesn't help: something that still runs starts them again")
    for r in found:
        print("  %d  %s\n      %s" % (r.proc.pid, r.kind, leftovers._line(r.proc.argv, r.proc.cwd())))
        if r.proc.cwd():
            print("      in " + leftovers._home(r.proc.cwd()))
        print("      " + reason(r))


def reason(r):
    if not r.by:
        return r.why
    who = ", which %s runs (process %d)" % (kinds.AGENT_NAMES.get(r.agent_name, r.agent_name), r.agent.pid) if r.agent else ""
    return "started by %s%s: %s. To end the run, end that process" % (name(r.by), who, r.why)
