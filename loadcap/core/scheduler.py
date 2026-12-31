"""Leases and the scheduler: admission against RAM headroom and caps, the queue, reaping, housekeeping."""
import math
import time
from decimal import Decimal

import psutil

from ..run_wait import DISK, ram_limit
from .config import (FLAG_COOLDOWN_MAX_S, FLAG_KEEP_DAYS, GB, HEARTBEAT_TIMEOUT_S, HOUSEKEEPING_EVERY_S, JOB_ALIVE_S,
    KAGGLE_FIRST_REPORT_S, LEASE_KEEP_DAYS, LOG, ONE_AT_A_TIME, OUTBOX_KEEP_DAYS, QUARANTINE_KEEP_DAYS, SILENT_S, SIZE_KEEP_DAYS, LOCAL, THE_MACHINE)
from . import nested, slots as named_slots
from .disk import LOOKS
from .learned import _down, _under
from .procs import (group_members, group_others, now, one_look, proc_footprint)
from . import when
from .validate import (ApiError, _Local, _Short, fnum, lease_resources, new_id)

MOST = 10 ** 9          # GB, cores or minutes that a lease may ask for: far above any computer, and still a number to calculate with
RSS_SHARE = 0.02        # measuring a job's memory takes no more than this share of the time


class SchedulerMixin(object):
    # ------------------------------------------------------------------ asking for a lease, and giving it back
    def request_lease(self, b):
        sid = b.get("session_id")
        if not sid:     # a lease lives on its session's heartbeats: without one nothing would ever release it
            raise ApiError(400, "session_id is required")
        if self.session(sid)["status"] == "ended":
            raise ApiError(409, "session %s has ended" % sid)
        backend = b.get("backend") or "mac"
        if backend not in ("mac", "colab", "kaggle"):
            raise ApiError(400, "backend must be mac, colab or kaggle")
        if b.get("job_id"):
            j = self.job(b["job_id"])
            if j["session_id"] != sid:
                raise ApiError(400, "job %s does not belong to session %s" % (b["job_id"], sid))
            if j["state"] == "finished":        # nothing runs any more: the lease would be held for good
                raise ApiError(400, "job %s has finished" % b["job_id"])
            if j["backend"] != backend:
                raise ApiError(400, "job %s runs on %s, not on %s" % (b["job_id"], j["backend"], backend))
            if j["waiter_pid"]:
                # A `loadcap run` from before 0.6.0 asks again when it was refused. Its user has been told that the command would
                # not start: it must not run as soon as the cap is raised.
                last = self.db.one("SELECT * FROM leases WHERE job_id=? ORDER BY rowid DESC LIMIT 1", (j["id"],))
                if last and last["status"] == "refused":
                    return dict({k: last[k] for k in ("status", "reason", "cpu_cores", "ram_gb", "alone")}, lease_id=last["id"])
        row = dict(self._lease_size(b), id=new_id("l"), session_id=sid, job_id=b.get("job_id"), backend=backend, gpu=bool(b.get("gpu")),
                   status="queued", reason="waiting", private=bool(b.get("private")), created_at=now(),
                   guessed=self.guessed_names(b.get("guessed")), slots=named_slots.asked(b.get("slots"), backend))
        row["agent"] = self._agent(b, row)
        lid = row["id"]
        why = self._refusal(self._cut(row))     # (kept as asked: the cap may be another one when it starts)
        if why:
            row.update(status="refused", reason=str(why))
            if isinstance(why, _Local):
                self._lease_local[lid] = True       # (it quotes a cap: its line stays on the Mac)
        kept = None if why else self.take_place(b.get("place"), row["job_id"])
        asked_at = kept and kept["asked_at"]
        if asked_at:
            row.update(created_at=asked_at, passed=kept.get("passed"))      # (the queue is sorted by created_at)

        def store():
            self.db.insert("leases", row)
            if row["job_id"] and row["status"] != "refused":
                # kept on the job: a relaunch asks for the same again, also after housekeeping has deleted this row
                self.db.update("jobs", "id", row["job_id"], {"resources": lease_resources(row)})
        self.db.whole(store)
        if row["status"] == "refused":
            self.event("Lease refused: %s" % row["reason"], level="warn", session_id=sid,
                       private=row["private"] or bool(self._lease_local.get(lid)), job_id=row["job_id"])
        else:
            self.schedule()
        l = self.db.one("SELECT * FROM leases WHERE id=?", (lid,))
        if l["status"] != "granted":
            l = self._cut(l)
        out = {"lease_id": lid, "status": l["status"], "reason": l["reason"], "cpu_cores": l["cpu_cores"], "ram_gb": l["ram_gb"],
               "alone": l["alone"], "slots": l["slots"], "disk_gb": l["disk_gb"]}   # (`loadcap run` starts nothing without these two)
        if l["status"] == "queued":
            out.update(next(({k: q[k] for k in ("position", "reason")} for q in self.queue() if q["id"] == lid), {"position": None}))
        if asked_at:
            out["asked_at"] = asked_at
        return out

    @staticmethod
    def _lease_size(b):
        size = {}
        for k in ("cpu_cores", "ram_gb", "vram_gb", "est_minutes", "disk_gb"):
            v = b.get(k)
            if v is None:
                size[k] = None if k == "est_minutes" else 0
                continue
            try:
                size[k] = float(v) if isinstance(v, (int, float, str)) and not isinstance(v, bool) else float("nan")
            except ValueError:
                size[k] = float("nan")
            # (a negative size would make room for others, and near 1e308 the sums become infinite: the queue would stand still)
            if not 0 <= size[k] <= MOST:
                raise ApiError(400, "%s must be a number from 0 to %d" % (k, MOST))
        return size

    def _most_ram(self, cap=None):
        """The most GB that a job can ask for on this machine, as somebody would type it. cap: the user's, if it is lower."""
        total, headroom = self.mac["ram_total_gb"], self.settings()["ram_headroom_gb"]
        most = math.floor(max(0.0, cap or total - headroom) * 10) / 10.0
        return round(most - 0.1, 1) if most > 0 and most + headroom > total else most

    def _refusal(self, row):
        """Why a lease of this size can never be granted (_Local if it quotes a cap), or None."""
        st = self.settings()
        if not st["backends"].get(row["backend"], True):
            return "%s is switched off in settings" % row["backend"]
        if row["backend"] != "mac":
            return None
        total = self.mac["ram_total_gb"]
        if row["ram_gb"] + st["ram_headroom_gb"] > total:
            most = total - st["ram_headroom_gb"]
            capped = 0 < st["max_ram_gb"] < most
            shown = self._most_ram(st["max_ram_gb"] if capped else None)
            tail = "; ask for at most %g GB" % shown if shown > 0 else ""
            why = "needs %.1f GB + %g GB headroom but %s has %.0f GB%s" % (row["ram_gb"], st["ram_headroom_gb"], THE_MACHINE, total, tail)
            return _Local(why) if capped else why
        if row["cpu_cores"] > self.mac["cores"]:
            return "asks for more cores (%g) than %s has (%g)" % (row["cpu_cores"], THE_MACHINE, self.mac["cores"])
        if st["max_cpu_cores"] and row["cpu_cores"] > st["max_cpu_cores"]:
            return _Local("asks for %g CPU cores, more than your cap of %d" % (row["cpu_cores"], st["max_cpu_cores"]))
        if st["max_ram_gb"] and row["ram_gb"] > st["max_ram_gb"]:
            asked, cap = row["ram_gb"], st["max_ram_gb"]
            # Rounding can make the request look no larger than the cap.
            shown = "%.1f GB" % asked if round(asked, 1) > cap else ram_limit(asked)
            return _Local("asks for %s RAM, more than your cap of %s" % (shown, ram_limit(cap)))
        if row["gpu"] and int(st["mac_gpu_slots"]) <= 0:
            return _Local("%sGPU jobs are switched off (your cap is 0)" % LOCAL)
        return None

    def check_lease(self, b):
        """Would a Mac lease of this size be granted if it were asked for now, at normal priority? A dry run
        for GET /leases/check: nothing is stored, queued or logged."""
        size = self._lease_size(b)
        row = {"id": None, "backend": "mac", "cpu_cores": size["cpu_cores"], "ram_gb": size["ram_gb"], "priority": 2,
               "gpu": str(b.get("gpu") or "").lower() in ("1", "true", "yes"),
               "slots": named_slots.asked([n for n in (b.get("slots") or "").split(",") if n])}
        status, why = self._would_get(row)
        return dict({"status": status, "reason": str(why)}, **{"slots": list(row["slots"])} if row["slots"] else {})

    def stands_before(self, q, granted):
        """Is queued lease q one that a new Mac lease of normal priority waits behind? (LOOKS: as in `schedule`)"""
        return q["backend"] == "mac" and q["priority"] <= 2 and self.held_back(q, granted) in (None, LOOKS)

    def _would_get(self, row):
        """-> (granted, queued or refused, why)"""
        why = self._refusal(row)
        if why:
            return "refused", why
        granted, line = self.db.q("SELECT * FROM leases WHERE status='granted'"), []
        for q in self.queue():
            if self.stands_before(q, granted) and (line or not self.only_a_rule(q, granted)):
                line.append(q)
        if line:       # (it would wait behind these even if it fits by itself)
            self.fit_guess(line[0], granted)
            agents = [q["agent"] for q in line if q["agent"]]       # (two jobs of one: another agent's may go between them)
            turns = "; agents take turns" if self.settings()["take_turns"] and len(set(agents)) < len(agents) else ""
            return "queued", "%d lease(s) are already waiting ahead of it%s" % (len(line), turns)
        ok, why = self._admit(row, granted)
        return "granted" if ok else "queued", why if ok else self._alone_case(row, granted, why)[1]

    def give_back_lease(self, lid):
        """DELETE /leases/{id}. Not while the command of its `loadcap run` still runs, or is about to: its place would go to
        another job, and more would run than the limits allow."""
        l = self.db.one("SELECT job_id, nested FROM leases WHERE id=? AND status='granted' AND backend='mac'", (lid,))
        if l and nested.alive(l):
            raise ApiError(409, "a `loadcap run` inside the job of this lease still runs: the lease is released when that ends")
        j = self.job(l["job_id"], must=False) if l else None
        if j and (self.may_start(j) or (j["state"] != "finished" and not self.runs_directly(j) and self._group_state(j["id"]) == "alive")):
            raise ApiError(409, "the job of this lease still runs: its lease is released when it ends (POST /jobs/%s/stop ends it)" % j["id"])
        return self.release_lease(lid)

    def release_lease(self, lid, why="released"):
        l = self.db.one("SELECT * FROM leases WHERE id=?", (lid,))
        if l is None:
            raise ApiError(404, "unknown lease")
        if l["status"] in ("granted", "queued"):
            self._lease_local.pop(lid, None)
            if l["status"] == "queued":
                self.note_waited(l)
            else:
                self._waits.pop(lid, None)
            self.db.update("leases", "id", lid, {"status": "released", "released_at": now(), "reason": why})
            self.outbox(l["session_id"], "lease_change", {"lease_id": lid, "status": "released", "reason": why, "at": now()})
            if l["status"] == "granted" and l["backend"] == "mac" and l["disk_gb"]:
                self.disk_released(l)
            self.schedule()
            self.changed()
        return {"ok": True}

    def _waiting(self, db=None):
        """The queued leases by priority, then age."""
        return (db or self.db).q("""SELECT l.*, COALESCE(s.priority, 2) AS priority, s.name AS session_name
                            FROM leases l LEFT JOIN sessions s ON s.id = l.session_id
                            WHERE l.status='queued' ORDER BY COALESCE(s.priority, 2), l.created_at, l.rowid""")

    def queue(self, db=None):
        """The queued leases in the order in which they are served, as the last round of `schedule` found it."""
        rows = [r for r, _ in self.in_turns(self._waiting(db), db or self.db)]
        self.place_words(rows)
        for i, r in enumerate(rows):
            self.fit_guess(r)
            r["position"] = i + 1
            r["held_back"] = r["id"] in self._held      # (those behind it are looked at as if it weren't there)
            r["waiting_since"] = r["created_at"]        # (a queued lease has waited since it was asked for)
        return rows

    def _promised_gb(self, g, inspect=True):
        """RAM a granted Mac lease still stands for beyond what the Mac's free memory already shows: what its job has not
        allocated yet. That is its ram_gb minus what is surely the job's own now (_held_once), for as long as the lease is held;
        all of it when the job can't be measured, however long that lasts and whatever the job reports: that says that it is
        alive, not that it has allocated what it asked for. Nor does the promise shrink to what earlier runs of the command used
        (command_sizes): readings miss short peaks and what a daemon holds, another input needs more, and a job let in too early
        gets one stopped."""
        ram = g["ram_gb"] or 0
        if ram <= 0:
            return 0.0
        held = self._lease_held_gb(g) if inspect else None
        return ram if held is None else max(0.0, ram - held)

    def _lease_held_gb(self, g, most=False):
        """What the job of a granted lease holds, in GB, or None when that can't be measured: surely, or at most
        (_held_once). A job with several leases fills one after the other, and what is too much counts with the last one:
        together they stand for it once."""
        j = self.job(g.get("job_id"), must=False)
        held = self._held_once(j) if j else None
        if held is None:
            return None
        left = held[1 if most else 0]
        of = self._leases_of(g)
        for x in of[:-1]:
            here = min(left, x["ram_gb"] or 0)
            if x["id"] == g["id"]:
                return here
            left -= here
        return left

    def _job_rss_gb(self, j):
        """Memory that is the job's own, in GB, summed over its processes (_job_procs): each one's private memory footprint
        (proc_footprint, what Activity Monitor shows), or its unique set size where that cannot be read (never on a Mac, which
        lets no process read another one's USS). The footprint has what forked workers share in each of them: _held_range.
        Not RSS: three workers that map one 8 GB dataset show 24 GB of it for 8 GB of pages, and that RAM would be promised
        twice. None when there is no process to measure, or one can't be read: then nothing is credited. Measured at most every
        5 s per job (this runs for every queued lease on every scheduling round), and less often when that is slow (RSS_SHARE)."""
        hit = self._rss.get(j["id"])
        if hit and 0 <= now() - hit[0] < hit[3]:        # (below 0: the clock was set back)
            return hit[1]
        gb, parts, t0 = None, {}, time.perf_counter()
        try:
            procs = self._job_procs(j)
            if procs is not None:
                for p in procs:
                    own = proc_footprint(p.pid)
                    if own is None:
                        try:
                            own = p.memory_full_info().uss
                        except psutil.NoSuchProcess:
                            continue            # exited meanwhile: it holds nothing any more
                    parts[p.pid] = own
                gb = sum(parts.values()) / GB
        except (psutil.Error, OSError, AttributeError):     # (AccessDenied, or no USS on this system: nothing credited)
            gb = None
        self._rss[j["id"]] = (now(), gb, parts, max(5.0, (time.perf_counter() - t0) / RSS_SHARE))
        return gb

    def _job_procs(self, j):
        """The process group the coordinator started for the job, with what that has started in other groups, or else its verified
        process with all its children. None when they can't be told: a group that is there but can't be listed doesn't use 0 GB."""
        g = self.groups.get(j["id"])
        if g is not None and self._group_state(j["id"]) == "alive":
            procs = []
            members = group_members(g["pgid"])
            for p in members + [pid for pid, _started in group_others(g["pgid"])] if members else ():
                try:
                    procs.append(psutil.Process(p))
                except psutil.NoSuchProcess:        # (exited meanwhile, as compilers do all the time)
                    pass
            return procs or None
        if j["backend"] == "mac" and j["pid"] and self._alive(j) is True:
            p = psutil.Process(j["pid"])
            return [p] + p.children(recursive=True)
        return None

    @one_look()
    def _held_gb(self, mine):
        """What the jobs of these leases hold now, in GB, at most (_held_once), as far as it can be measured."""
        jobs = [self.job(jid, must=False) for jid in {g.get("job_id") for g in mine}]
        return sum((self._held_once(j) or (0, 0))[1] for j in jobs if j)

    def _ram_free(self, mine):
        """RAM in GB that a new job could get now, next to the jobs of the granted Mac leases `mine`.

        Linux says it itself (MemAvailable). On macOS "available" is free + inactive memory, and macOS keeps about half
        of all memory inactive, that of running jobs included: with two jobs that held 3 GB it was 1.7 GB lower than
        without them, and a third one was let in. The file cache can always be given back, the jobs' own memory cannot,
        and of what other programs hold about half can (it is idle, and is compressed). Never more than "available",
        never less than that without all the jobs hold, and with no job there it is "available" as it is."""
        m = self.mac
        held = self._held_gb(mine) if m.get("ram_app_gb") is not None else 0
        if not held:
            return m["ram_available_gb"]
        others = max(0.0, m["ram_app_gb"] - held)
        return max(m["ram_available_gb"] - held, min(m["ram_available_gb"], m["ram_free_gb"] + m["ram_file_gb"] + others / 2))

    def _free_after(self, l, mine, inspect=True):
        """Free RAM in GB with lease l granted too, once every granted lease `mine` uses all it asked for. (Rounded, so that a job
        that asks for just what is free doesn't lack 0.000000000000001 GB.)"""
        free = self._ram_free(mine) if inspect else self.mac["ram_available_gb"]
        return round(free - sum(self._promised_gb(g, inspect) for g in mine) - (l["ram_gb"] or 0), 6)

    @one_look()
    def _look_again(self, mine):
        """Read the free RAM and what the jobs use now. (Both or neither: they belong together.)"""
        for g in mine:
            self._rss.pop(g["job_id"], None)
        if self.ram_now is not None:
            self.mac = dict(self.mac, **self.ram_now())
        for j in [self.job(g["job_id"], must=False) for g in mine]:
            if j:
                self._held_once(j, starts=True)

    # ------------------------------------------------------------------ would it fit now?
    def _admit(self, l, granted, caps=None, rules=True):
        """-> (fits, why). why is _Local when it quotes the fan limit or one of the user's caps. rules=False: would it fit now if
        there were no rules by situation, and nothing else that holds it back (when.only_a_rule)?
        caps: for the public snapshot, which words a reason from publishable inputs only: the capacity reports to judge by,
        {backend: data or None}, instead of the stored ones. Then no process is inspected, and local matters are left out."""
        b = l["backend"]
        if not self.settings()["backends"].get(b, True):
            return False, "%s is switched off" % b
        mine = [g for g in granted if g["backend"] == b]
        if b == "mac":
            return self._admit_mac(l, mine, granted, caps is not None, rules)
        if not l["gpu"]:
            return True, "granted"
        if caps is None:
            caps = {b: (self.db.one("SELECT data FROM capacity WHERE backend=?", (b,)) or {}).get("data")}
        return self._admit_cloud_gpu(l, [g for g in mine if g["gpu"]], caps.get(b) or {})

    def _admit_mac(self, l, mine, granted, public, rules):
        st = self.settings()
        if self.guard["status"] == "tripped":
            return False, "swap/RAM guard is active: %s" % self.guard["reason"]
        cores = sum(g["cpu_cores"] or 0 for g in mine)
        why = None if public else (self.held_back(l, granted) if rules else None) or self._limits_hold(l, mine, cores, rules)
        if why:
            return False, why
        if self._over_limit(l, mine, "cpu_cores", cores, self.mac["cores"]):
            return False, "waiting for CPU cores (%g of %d asked for)" % (cores, self.mac["cores"])
        # RAM that granted leases stand for and their jobs have not allocated yet
        free_after = self._free_after(l, mine, not public)
        if not _under(free_after, st["ram_headroom_gb"]) and not public and rules and self.ram_now is not None:
            # It would be granted: looked at once more with numbers of this moment. The sample is up to 2 s old and what the jobs
            # use up to 5 s: memory a job took (or gave back) in between shows in one and not in the other.
            self._look_again(mine)
            free_after = self._free_after(l, mine)
        if _under(free_after, st["ram_headroom_gb"]):
            return False, _Short("would leave %.1f GB free, under the %g GB headroom" % (_down(free_after), st["ram_headroom_gb"]))
        if l["gpu"] and sum(1 for g in mine if g["gpu"]) >= int(st["mac_gpu_slots"]):
            return False, "%sGPU is in use by another session" % (LOCAL or "the ")
        return True, "fits with %.1f GB to spare" % free_after

    @staticmethod
    def _over_limit(l, mine, field, held, limit):
        """Near a limit, add the decimal requests again. In floats 2.1 + 2.2 + 1.7 exceeds 6."""
        asked = l[field] or 0
        if not mine or not math.isclose(held + asked, limit):
            return held + asked > limit
        return sum((Decimal(str(g[field] or 0)) for g in mine), Decimal(str(asked))) > Decimal(str(limit))

    @staticmethod
    def _mac_jobs_words(n):
        return ONE_AT_A_TIME if n == 1 else "at most %d %sjobs at a time (your setting)" % (n, LOCAL)

    def _limits_hold(self, l, mine, cores, rules):
        """Which limit of the user's keeps Mac lease l waiting next to the granted ones `mine`, which asked for so many cores, or None."""
        st = self.settings()
        if self.heat["status"] == "over":
            return _Local("fans over your limit")
        rule = when.why_not(self, l, mine) if rules else None
        if rule:
            return rule
        n = int(st["max_mac_jobs"])
        if n and len(mine) >= n:        # granted Mac leases, whatever their size
            return _Local(self._mac_jobs_words(n))
        if st["max_cpu_cores"] and self._over_limit(l, mine, "cpu_cores", cores, st["max_cpu_cores"]):
            return _Local("waiting for CPU cores (%g of your cap of %d asked for)" % (cores, st["max_cpu_cores"]))
        ram = sum(g["ram_gb"] or 0 for g in mine)
        if st["max_ram_gb"] and self._over_limit(l, mine, "ram_gb", ram, st["max_ram_gb"]):
            return _Local("waiting for RAM (%.1f of your cap of %g GB asked for)" % (ram, st["max_ram_gb"]))
        return None

    @staticmethod
    def _admit_cloud_gpu(l, gpus, cap):
        """gpus: the granted GPU leases there. cap: what was reported about it."""
        name = {"kaggle": "Kaggle", "colab": "Colab"}[l["backend"]]
        left_h = fnum(cap.get("weekly_quota_left_h"))    # reported by sessions: may be a string
        if l["backend"] == "kaggle" and left_h is not None:
            need_h = (l["est_minutes"] or 60) / 60.0
            # What the granted leases still expect to use is spoken for. One that was already running when the quota was
            # reported has used part of its estimate; that part is off the reported number already.
            seen = fnum(cap.get("reported_at"), 0) or 0
            reserved = sum(max(0.0, (g["est_minutes"] or 60) / 60.0 - max(0.0, seen - (g["granted_at"] or seen)) / 3600.0)
                           for g in gpus)
            if left_h - reserved < need_h:
                return False, "Kaggle weekly GPU quota too low (%.1f h left%s)" % (
                    left_h, ", %.1f h of it reserved by granted leases" % reserved if reserved else "")
        slots = fnum(cap.get("gpu_count"))      # None: not reported = unknown, no limit. 0: there is no GPU.
        if slots is not None and slots <= 0:
            return False, "no %s GPU is reported (gpu_count 0)" % name
        if slots is not None and len(gpus) >= int(slots):
            return False, "all reported %s GPUs are leased" % name
        return True, "granted"

    def schedule(self):
        granted = self.db.q("SELECT * FROM leases WHERE status='granted'")
        on = self.settings()["backends"]
        rows, starts = [], {}
        for l in self._waiting():
            never = self._refusal(self._cut(l)) if on.get(l["backend"], True) else None
            if never:
                self._refuse(l, never)
            else:
                rows.append(l)
        # Admit all that fit in the advertised order. Only then can a start move another
        # job across an unknown caller, or change who is first for a slot. Try the remaining
        # requests again in their original age order, without reading the queue again.
        while True:
            was_held = self._held
            self._held, self._aside, self._by_age = set(), set(), set()
            self._before, self._slot_line = {}, {}
            before = len(granted)
            guesses = self._schedule_round(rows, granted, starts, was_held) if rows else set()
            if len(granted) == before:
                break
            started = set()
            for l in granted[before:]:
                started.add(l["id"])
                who = l["priority"], l["backend"], l["agent"]
                if who in starts:
                    starts[who] = max(starts[who], l["granted_at"])
            rows = [l for l in rows if l["id"] not in started]
        # Only the settled queue tells us whose patience should start anew.
        self._guess_first = {l["id"]: self._guess_first[l["id"]] for l in rows if l["id"] in guesses}
        self.look_at_paused()
        self.relaunch_tick()            # a Mac relaunch that was waiting for this

    def _schedule_round(self, rows, granted, starts, was_held):
        """Take turns as of the start of the batch, check room and slots as each job comes up.
        Return the ids of guesses whose patience is running."""
        blocked = set()                 # backends where one waits for room: all behind it wait too
        guesses = set()                 # those with a guessed size that were looked at
        ruled = []                      # those that only a rule keeps waiting and nobody has passed yet
        advertised = {}                 # a start can change which of an agent's jobs is held back
        for l, check_only in self.in_turns(rows, self.db, granted[:], starts, advertised):
            names = named_slots.needs(l)
            if names:
                self._before[l["id"]] = {n: self._slot_line[n] for n in names if n in self._slot_line}
            held = self.held_back(l, granted)       # (such a job holds up nobody: order.py)
            if check_only and (held == LOOKS or (not held and l["backend"] in blocked)):
                continue
            if held == LOOKS:           # (known by the next round. Until then nobody takes the room that may be for this one)
                blocked.add(l["backend"])
                guesses.update(self._guess_first)       # (nor does anybody's patience start anew for that moment)
                self._keeps_waiting(l, held)
                continue
            if l["backend"] in blocked and not held:        # no overtaking
                self._keeps_waiting(l, "waiting")       # (its reason may be from when nobody was in front of it)
                continue
            if not held:
                held = self.only_a_rule(l, granted)
                if check_only and not held:         # it will be checked again when it can take a turn
                    continue
                if l.get("guessed") and l["backend"] == "mac":
                    guesses.add(l["id"])
                    self._guess_first.setdefault(l["id"], now())        # (only here: who just looks at the queue changes nothing)
                if held and not l["passed"]:
                    ruled.append(l)
            if held:
                self._held.add(l["id"])
                if self._alone_since[0] == l["id"]:
                    self._alone_since = (None, 0)
                if check_only and isinstance(held, named_slots.Lacks):
                    # Keep the displayed place, but reserve the other slots only at the real turn.
                    continue
                if not isinstance(held, named_slots.Lacks):
                    self._aside.add(l["id"])
                if held.startswith(DISK):
                    self.disk_warn(l, held)
                self._keeps_waiting(l, held)
                continue
            if l["job_id"] in self._waiters_gone and self.nobody_waits(l):      # (it keeps no place in front of the others)
                self._held.add(l["id"])
                self._aside.add(l["id"])
                continue
            fits = self._cut(l)         # fit a copy: another round needs the original request
            asked = fits["ram_gb"]
            self.fit_guess(fits, granted)
            ok, why = self._admit(fits, granted)
            if ok and (fits["ram_gb"] or 0) < (asked or 0):
                # Cut to the memory of the last sample, up to 2 s old. What a job that has just ended held looks there like that of
                # another program. `_admit` has read it again: the cut is worked out with what is true now.
                fits["ram_gb"] = asked
                self.fit_guess(fits, granted)
                ok, why = self._admit(fits, granted)
            if l["backend"] == "mac":
                ok, why = self._alone(fits, granted, ok, why, asked or 0)
            if ok and self.nobody_waits(l):         # (only now: it asks the system about a process)
                self._held.add(l["id"])
                self._aside.add(l["id"])
            elif ok:
                self._grant(fits, granted, why)
                advertised[l["backend"]] = was_held
                if l["backend"] == "mac":
                    for q in ruled:     # patience begins with the first job that passes it
                        q["passed"] = int(fits["granted_at"])
                        self.db.update("leases", "id", q["id"], {"passed": q["passed"]})
                    ruled.clear()
            else:
                blocked.add(l["backend"])
                self._keeps_waiting(l, why)
        return guesses

    def _refuse(self, l, why):
        """A cap was lowered or the headroom raised while lease l waited: it can never be granted now, wherever it stands in the
        queue, and would hold up everything behind it."""
        local = isinstance(why, _Local)
        if local:
            self._lease_local[l["id"]] = True
        self.note_waited(l)
        self.db.update("leases", "id", l["id"], {"status": "refused", "reason": str(why), "released_at": now()})
        self.outbox(l["session_id"], "lease_change", {"lease_id": l["id"], "status": "refused", "reason": why, "at": now()})
        self.event("Lease refused: %s" % why, level="warn", session_id=l["session_id"],
                   private=local or bool(l.get("private")), job_id=l["job_id"])

    def _keeps_waiting(self, l, why):
        """`schedule` has looked at lease l, and it stays in the queue."""
        self.note_wait(l)
        if l["id"] not in self._aside:      # (one that may wait until tonight keeps no slot from others)
            named_slots.wait_in(self._slot_line, l)
        if isinstance(why, _Local):
            self._lease_local[l["id"]] = True
        else:
            self._lease_local.pop(l["id"], None)
        if l["reason"] != why:
            l["reason"] = str(why)
            self.db.update("leases", "id", l["id"], {"reason": l["reason"]})
            self.changed()

    def _grant(self, l, granted, why):
        self._lease_local.pop(l["id"], None)
        self.note_waited(l, granted=True)
        # (how much room is left says something about every lease that counted: not quoted in a line that may be published when one
        # of them, or the capacity report, is private)
        shown = "" if self._private_inputs(l["backend"], skip=l["id"]) else " (%s)" % why
        l.update(status="granted", granted_at=now(), slots=named_slots.given(self, l, granted))
        fields = {k: l[k] for k in ("status", "granted_at", "cpu_cores", "ram_gb", "alone", "slots")}
        self.db.update("leases", "id", l["id"], dict(fields, reason=why, grant_priority=l["priority"]))
        granted.append(l)
        self.outbox(l["session_id"], "lease_change", {"lease_id": l["id"], "status": "granted",
                                                      "backend": l["backend"], "at": now()})
        self.event("Lease granted to %s on %s%s" % (l.get("session_name") or l["session_id"] or "a relaunched job",
                                                    l["backend"], shown),
                   session_id=l["session_id"], private=bool(l.get("private")), job_id=l["job_id"])

    def _lease_job_alive(self, l):
        """A granted lease is kept while its job is alive, whatever its session's heartbeats say: the
        job reported progress within the last 2 minutes, or its process (verified by pid and creation
        time) exists; a job paused in memory does not report, but still holds what was leased. The lease
        goes when the job finishes, exits, crashes, is stopped or cancelled (release_job_leases)."""
        if not l["job_id"]:
            return False
        if nested.alive(l):
            return True         # a `loadcap run` that the job left in the background works in it
        j = self.job(l["job_id"], must=False)
        if j is None:
            return False
        relaunched = j["state"] == "resuming" and j["relaunch_lease"] == l["id"]
        if relaunched and j["relaunch_wait"]:
            return True         # asked for by the coordinator for a relaunch that waits for exactly this lease
        if l["status"] != "granted":
            return False
        if self.may_start(j):
            return True         # (until its `loadcap run` says something or is gone: _reap_waiters)
        if relaunched and j["backend"] == "kaggle" and j["desired"] == "running" and (
                int(j["dispatched_gen"] or 0) < int(j["launch_gen"] or 0) or now() - (j["last_progress_at"] or 0) < KAGGLE_FIRST_REPORT_S):
            return True         # its re-push is queued or under way, or went out and the notebook is starting
        if self._lingering(j):
            return True         # it said it exited, but its process still holds the memory (a notebook kernel)
        if j["state"] in ("finished", "needs_relaunch") or j["exited"] or j["released"]:
            return False
        if j["backend"] != "mac":
            # A cloud runtime has no process the Mac could look at: its grant goes only when the same per-job relay
            # evidence that check_silent uses says that it is gone (two complete drains that covered it since its
            # last report, and 10 minutes of silence), never because its session went stale or a drain failed.
            quiet = self._silent_for(j)
            return not j.get("presumed_gone") and not (self._expected(j) and quiet is not None and quiet >= SILENT_S)
        if now() - (j["last_progress_at"] or 0) < JOB_ALIVE_S:
            return True
        if self._group_state(j["id"]) in ("alive", "unknown"):
            return True
        # a process that cannot be inspected (unknown) is not dead: its lease is not released on that
        return j.get("pid_started") is not None and self._liveness(j) in ("alive", "unknown")

    def reap(self):
        """Release leases of sessions that missed heartbeats for 2 min (not right after wake), except
        granted leases whose job is still alive (see _lease_job_alive)."""
        if not self.mac_awake or now() - self.last_wake_at < self.settings()["wake_grace_s"]:
            return
        cutoff = now() - HEARTBEAT_TIMEOUT_S
        # the slot a relaunched job without a session holds (_relaunch_admit) goes when that job has stopped
        for l in self.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') AND COALESCE(job_id,'') != '' AND "
                           "(COALESCE(session_id,'')='' OR session_id NOT IN (SELECT id FROM sessions))"):
            if not self._lease_job_alive(l):
                self.release_lease(l["id"], why="its job has stopped")
        # an ended session's leases that stayed with a running job (end_session) go when that job has
        # stopped or gone quiet
        for l in self.db.q("SELECT l.* FROM leases l JOIN sessions s ON s.id = l.session_id "
                           "WHERE s.status='ended' AND l.status IN ('granted','queued')"):
            if not self._lease_job_alive(l):
                self.release_lease(l["id"], why="session ended and its job has stopped")
        # stale sessions too: one can ask for a lease without ever sending a heartbeat again
        for s in self.db.q("SELECT * FROM sessions WHERE status IN ('active','stale') AND last_heartbeat < ?", (cutoff,)):
            held = self.db.q("SELECT id, status, job_id, private, nested FROM leases WHERE session_id=? AND status IN ('granted','queued')",
                             (s["id"],))
            due = [l for l in held if not self._lease_job_alive(l)]
            if s["status"] == "stale" and not due:
                continue                    # nothing new to say: no event every 10 s while a job keeps its lease
            self.db.update("sessions", "id", s["id"], {"status": "stale"})
            for l in due:
                self.release_lease(l["id"], why="no heartbeat for 2 min")
            # the line that may be published counts publishable leases only; the rest get a private line
            hid = {l["id"] for l in held if l.get("private") or self._private_owner(job_id=l["job_id"])}
            words = lambda rel, kept: "released %d lease(s)%s" % (  # noqa
                rel, "; kept %d held by a job that is still running" % kept if kept else "")
            n_due, n_kept = len([l for l in due if l["id"] not in hid]), len([l for l in held if l not in due and l["id"] not in hid])
            self.event("Session '%s' missed heartbeats for 2 min; %s" % (s["name"], words(n_due, n_kept)),
                       level="warn", session_id=s["id"])
            if hid:
                self.event("Session '%s' missed heartbeats for 2 min; private leases: %s" % (
                    s["name"], words(len(due) - n_due, len(held) - len(due) - n_kept)), level="warn", session_id=s["id"], private=True)

    # ------------------------------------------------------------------ housekeeping
    def housekeeping(self, force=False):
        """Retention, at most once per HOUSEKEEPING_EVERY_S (called at startup and from the slow loop):
        delivered outbox rows, released/refused leases and resolved flags older than their limits are
        deleted, and so are in-memory flag cooldown entries that have run out. Events and metrics are
        never deleted. Returns the rows deleted per table, or None when it is not due yet."""
        t = now()
        if not force and t - self._housekept_at < HOUSEKEEPING_EVERY_S:
            return None
        self._housekept_at = t
        day = 86400.0
        n = {}
        for table, where, keep_days in (
                ("outbox", "delivered_at IS NOT NULL AND delivered_at < ?", OUTBOX_KEEP_DAYS),
                ("leases", "status IN ('released','refused') AND COALESCE(released_at, created_at) < ?", LEASE_KEEP_DAYS),
                ("flags", "resolved_at IS NOT NULL AND resolved_at < ?", FLAG_KEEP_DAYS),
                ("command_sizes", "updated_at < ?", SIZE_KEEP_DAYS),
                ("sandbox_sizes", "updated_at < ?", SIZE_KEEP_DAYS),
                ("quarantine", "created_at < ?", QUARANTINE_KEEP_DAYS)):
            with self.db.lock:
                self.db.x("DELETE FROM %s WHERE %s" % (table, where), (t - keep_days * day,))
                n[table] = self.db.one("SELECT changes() AS n")["n"]
        # ...and what was never fetched, once nobody is left to fetch it: the session ended or stopped
        # sending heartbeats more than OUTBOX_KEEP_DAYS ago
        cut = t - OUTBOX_KEEP_DAYS * day
        with self.db.lock:
            self.db.x("DELETE FROM outbox WHERE delivered_at IS NULL AND created_at < ? AND "
                      "session_id IN (SELECT id FROM sessions WHERE "
                      "(status='ended' AND COALESCE(ended_at, last_heartbeat, 0) < ?) OR "
                      "(status='stale' AND COALESCE(last_heartbeat, 0) < ?))", (cut, cut, cut))
            n["outbox"] += self.db.one("SELECT changes() AS n")["n"]
        self._lease_local = {k: v for k, v in self._lease_local.items()
                             if self.db.one("SELECT 1 AS x FROM leases WHERE id=? AND status IN ('queued','refused')", (k,))}
        for key in [k for k, hit in list(self._doc_step.items()) if t - hit[1] > day]:
            self._doc_step.pop(key, None)
        for key in [k for k, at in list(self._flag_last.items()) if t - at > FLAG_COOLDOWN_MAX_S]:
            self._flag_last.pop(key, None)
        for key in [k for k, hit in list(self._rss.items()) if t - hit[0] > 60]:
            self._rss.pop(key, None)
        if any(n.values()):
            LOG.info("housekeeping deleted %s", n)
            self.changed()
        return n
