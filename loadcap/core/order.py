"""The order of the queue: priority, then the agents take turns, then age. One kind of waiting never holds up others.

Held back (HOLDS). A job that waits for something other than cores, memory or the number of jobs keeps its age and its
place, and those behind it are looked at as if it weren't there: they can't take what it waits for by using the machine.
So does one that lacks memory while no job of ours runs: other programs hold it (alone.py).

Taking turns (take_turns). Within one priority the agent that has waited longest since its last start is next, with its
oldest job. So one that asks for ten builds has one job in front of a newcomer, not ten. A job that is held back is
nobody's turn. When only one agent waits, this is the order by age. Nobody can be starved: an agent's next job is only
ever behind agents that have waited longer, each of them once. A program that poses as a new agent for every job gets more
turns than one, but never all of them. A job whose agent is not known stays exactly where its age puts it. With take_turns
off, age alone decides within a priority.

tests/order_sim.py shows it with numbers.
"""
import heapq
import re

from .. import leftover_kinds, process_id
from . import alone, calm, disk, held, slots, when
from .procs import PROC_ERRORS
from .validate import _Local

# functions why_not(core, lease, granted) -> a sentence, or None: it doesn't hold this lease back
HOLDS = [held.why_not, when.too_big, disk.why_not, calm.why_not, alone.why_not]       # (the first one also for a lease in the cloud)


class OrderMixin(object):
    def _hold_before_slots(self, l, granted):
        holds = HOLDS if l["backend"] == "mac" else HOLDS[:1]
        why = next(filter(None, (why_not(self, l, granted) for why_not in holds)), None)
        return why if why is None or isinstance(why, _Local) else _Local(why)

    def held_back(self, l, granted):
        """Why a lease waits for something other than cores, memory or the number of jobs, or None. Never published."""
        why = self._hold_before_slots(l, granted)
        return why if why or l["backend"] != "mac" else slots.why_not(self, l, granted)

    def _agent(self, b, row):
        """Whose turn a new lease takes, or None: not known. (leases.agent)"""
        if isinstance(b.get("agent"), str) and re.match(r"[0-9a-f]{32}\Z", b["agent"]):
            return b["agent"]           # `loadcap run`: a hash of the conversation's id (run_max_wait.Limit.agent)
        j = self.job(row["job_id"], must=False)
        if j is None or not j.get("waiter_pid"):
            return row["session_id"]    # a client that keeps its session: an agent that uses the API, a training
        # A `loadcap run` that can't say it opens a session per command, so that tells nothing. Its processes may.
        return self._agent_process(j["waiter_pid"]) if self.settings()["take_turns"] else None

    @staticmethod
    def _agent_process(pid):
        """The nearest coding agent that process `pid` descends from, or None."""
        import psutil
        for a in process_id.ancestors(pid):
            try:
                if leftover_kinds.agent(psutil.Process(a).cmdline()):
                    return "pid %d %s" % (a, process_id.birth(a))
            except PROC_ERRORS:
                continue
        return None

    # ------------------------------------------------------------------ taking turns
    def in_turns(self, rows, db, granted=None, starts=None, advertised=None):
        """Yield (row, check_only) in turn order. A check alone can hold a job back but never start it.
        After the first grant on a backend, advertised gives its holds before this batch. Readers use the last round's result."""
        if not self.settings()["take_turns"] or len({r["agent"] for r in rows if r["agent"]}) < 2:
            for r in rows:
                yield r, False
            return
        jobs, lines, turn = {}, {}, {}      # an agent in one priority and backend -> its jobs; the next one of each there; the turns it had
        held = self._held
        if advertised is None:
            advertised = {}
        if starts is None:
            starts = {}

        def stands_in_line(who):
            i, r = next(jobs[who], (0, None))
            if r is None:
                return
            shown, _, since = turn.get(who, (0, 0, None))
            if not shown:       # tie by the age of the first advertised turn, even if an earlier held job started
                # Count the agent's most recent start. A newer command can start while this one waits
                # for a slot, even after it has come back with its old age from --max-wait.
                # A later priority change must not move an earlier turn. Older leases have only the session priority.
                if who not in starts:
                    starts[who] = db.one("SELECT MAX(l.granted_at) AS at FROM leases l LEFT JOIN sessions s ON s.id = l.session_id WHERE "
                                         "l.agent=? AND l.backend=? AND COALESCE(l.grant_priority, s.priority, 2)=?",
                                         (r["agent"], r["backend"], r["priority"]))["at"] or 0
                # Only a hold independent of the line ahead gives a job its old age.
                # Whether a rule alone keeps it waiting is known only when its turn comes.
                if granted is not None and starts[who] > r["created_at"]:
                    why = self._hold_before_slots(r, granted)
                    if why and why != disk.LOOKS:
                        self._by_age.add(r["id"])
                since = r["created_at"] if r["id"] in self._by_age else max(r["created_at"], starts[who])
            heapq.heappush(lines.setdefault(who[:2], []), ((shown, since, i), who, r))

        def overtaken(line, key):
            # The heap is in displayed order. A rival may also have just had a start,
            # so compare both at their live turns before giving up a queue position.
            if not line or line[0][0] >= key:
                return False
            return any((max(rank, turn.get(who, (0, 0, None))[1]), since, i) < key
                       for (rank, since, i), who, _ in line)

        for i, r in enumerate(rows):
            if r["agent"]:
                jobs.setdefault((r["priority"], r["backend"], r["agent"]), []).append((i, r))
        jobs = {who: iter(its) for who, its in jobs.items()}
        for who in jobs:
            stands_in_line(who)
        for r in rows:
            if not r["agent"]:
                yield r, False
                continue
            line = lines[r["priority"], r["backend"]]
            while True:
                (rank, since, i), who, r = heapq.heappop(line)
                shown, live, _ = turn.get(who, (0, 0, None))
                # A newly eligible start counts before another real turn. But moving
                # a held job back could pull somebody else ahead of an unknown caller.
                # Check it at its displayed place before giving that place away.
                check_only = rank < live and overtaken(line, (live, since, i))
                yield r, check_only
                deferred = check_only and r["id"] not in held
                if deferred:
                    heapq.heappush(line, ((live, since, i), who, r))
                else:
                    if check_only and r["id"] not in self._aside:
                        heapq.heappush(line, ((live, since, i), None, r))
                    before = advertised.get(r["backend"], held)
                    turn[who] = (shown + (r["id"] not in before), live + (r["id"] not in held), since)
                    stands_in_line(who)
                # A reservation takes effect at the live turn, without using another queue position.
                while line and line[0][1] is None:
                    _, _, waiting = heapq.heappop(line)
                    slots.wait_in(self._slot_line, waiting)
                if not deferred:
                    break

    def place_words(self, rows):
        """Says so in the reason of a job that is behind a later one because agents take turns. rows: the queue in its order."""
        newest = {}
        for r in rows:
            if r["backend"] == "mac" and r["id"] not in self._held:
                before = newest.get(r["priority"], 0)
                if r["reason"] == "waiting" and before > r["created_at"]:
                    r["reason"] = "waiting for the jobs ahead of it; agents take turns"
                newest[r["priority"]] = max(before, r["created_at"])
