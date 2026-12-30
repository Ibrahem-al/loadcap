"""Leases and the scheduler: admission against RAM headroom and caps, the queue, reaping, housekeeping."""
import math

import psutil

from .config import (FLAG_COOLDOWN_MAX_S, FLAG_KEEP_DAYS, HEARTBEAT_TIMEOUT_S, HOUSEKEEPING_EVERY_S, JOB_ALIVE_S,
    KAGGLE_FIRST_REPORT_S, LEASE_KEEP_DAYS, LOG, OUTBOX_KEEP_DAYS, QUARANTINE_KEEP_DAYS, SILENT_S, SIZE_KEEP_DAYS, LOCAL, THE_MACHINE)
from .procs import (group_members, now, proc_footprint)
from .validate import (ApiError, _Local, _Short, fnum, new_id)


class SchedulerMixin(object):
    """Leases and the scheduler: admission against RAM headroom and caps, the queue, reaping, housekeeping."""

    # ------------------------------------------------------------------ leases + scheduler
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
        size = self._lease_size(b)
        lid = new_id("l")
        row = {"id": lid, "session_id": sid, "job_id": b.get("job_id"), "backend": backend,
               "cpu_cores": size["cpu_cores"], "ram_gb": size["ram_gb"],
               "gpu": bool(b.get("gpu")), "vram_gb": size["vram_gb"],
               "est_minutes": size["est_minutes"], "status": "queued", "reason": "waiting",
               "private": bool(b.get("private")), "created_at": now(),
               "guessed": self.guessed_names(b.get("guessed"))}
        self.fit_guess(row)
        why, local = self._refusal(row)
        if why:
            row.update(status="refused", reason=why)
            if local:
                self._lease_local[lid] = True       # (it quotes a cap: its line stays on the Mac)
        asked_at = None if why else self.take_place(b.get("place"), row["job_id"])
        if asked_at:
            row["created_at"] = asked_at        # (the queue is sorted by this)
        self.db.insert("leases", row)
        if row["job_id"] and row["status"] != "refused":
            # kept on the job: a relaunch asks for the same again, also after housekeeping has deleted this row
            self.db.update("jobs", "id", row["job_id"], {"resources": dict(
                {k: row[k] for k in ("cpu_cores", "ram_gb", "gpu", "vram_gb", "est_minutes", "private", "guessed")}, session_id=sid)})
        if row["status"] == "refused":
            self.event("Lease refused: %s" % row["reason"], level="warn", session_id=sid,
                       private=row["private"] or bool(self._lease_local.get(lid)), job_id=row["job_id"])
        else:
            self.schedule()
        l = self.db.one("SELECT * FROM leases WHERE id=?", (lid,))
        out = {"lease_id": lid, "status": l["status"], "reason": l["reason"], "cpu_cores": l["cpu_cores"], "ram_gb": l["ram_gb"],
               "alone": l["alone"]}
        if l["status"] == "queued":
            out["position"] = next((q["position"] for q in self.queue() if q["id"] == lid), None)
        if asked_at:
            out["asked_at"] = asked_at
        return out

    @staticmethod
    def _lease_size(b):
        size = {}
        for k in ("cpu_cores", "ram_gb", "vram_gb", "est_minutes"):
            v = b.get(k)
            if v is None:
                size[k] = None if k == "est_minutes" else 0
                continue
            try:
                size[k] = float(v) if isinstance(v, (int, float, str)) and not isinstance(v, bool) else float("nan")
            except ValueError:
                size[k] = float("nan")
            if not math.isfinite(size[k]) or size[k] < 0:    # a negative size would make room for others
                raise ApiError(400, "%s must be a finite number >= 0" % k)
        return size

    def _refusal(self, row):
        """Why a lease of this size can never be granted, or None. -> (why, local: it quotes a cap)."""
        st = self.settings()
        if not st["backends"].get(row["backend"], True):
            return "%s is switched off in settings" % row["backend"], False
        if row["backend"] != "mac":
            return None, False
        total = self.mac["ram_total_gb"]
        if row["ram_gb"] + st["ram_headroom_gb"] > total:
            most = total - st["ram_headroom_gb"]
            capped = 0 < st["max_ram_gb"] < most
            shown = math.floor(max(0.0, st["max_ram_gb"] if capped else most) * 10) / 10.0
            if shown > 0 and shown + st["ram_headroom_gb"] > total:
                shown = round(shown - 0.1, 1)
            tail = "; ask for at most %g GB" % shown if shown > 0 else ""
            return ("needs %.1f GB + %g GB headroom but %s has %.0f GB%s"
                    % (row["ram_gb"], st["ram_headroom_gb"], THE_MACHINE, total, tail)), capped
        if row["cpu_cores"] > self.mac["cores"]:
            return ("asks for more cores (%g) than %s has (%g)"
                    % (row["cpu_cores"], THE_MACHINE, self.mac["cores"])), False
        never = self._never_fits(row)
        return (never, True) if never else (None, False)

    def check_lease(self, b):
        """Would a Mac lease of this size be granted if it were asked for now, at normal priority? A dry run
        for GET /leases/check: nothing is stored, queued or logged."""
        size = self._lease_size(b)
        row = {"backend": "mac", "cpu_cores": size["cpu_cores"], "ram_gb": size["ram_gb"],
               "gpu": str(b.get("gpu") or "").lower() in ("1", "true", "yes")}
        why, _ = self._refusal(row)
        if why:
            return {"status": "refused", "reason": why}
        ahead = sum(1 for q in self.queue() if q["backend"] == "mac" and q["priority"] <= 2)
        if ahead:      # no overtaking (see schedule): it would wait behind these even if it fits by itself
            return {"status": "queued", "reason": "%d lease(s) are already waiting ahead of it" % ahead}
        granted = self.db.q("SELECT * FROM leases WHERE status='granted'")
        ok, why, _ = self._admit(row, granted)
        return {"status": "granted" if ok else "queued", "reason": str(why if ok else self._alone_case(row, granted, why)[1])}

    def release_lease(self, lid, why="released"):
        l = self.db.one("SELECT * FROM leases WHERE id=?", (lid,))
        if l is None:
            raise ApiError(404, "unknown lease")
        if l["status"] in ("granted", "queued"):
            self._lease_local.pop(lid, None)
            self.db.update("leases", "id", lid, {"status": "released", "released_at": now(), "reason": why})
            self.outbox(l["session_id"], "lease_change", {"lease_id": lid, "status": "released", "reason": why, "at": now()})
            self.schedule()
            self.changed()
        return {"ok": True}

    def queue(self, db=None):
        rows = (db or self.db).q("""SELECT l.*, COALESCE(s.priority, 2) AS priority, s.name AS session_name
                            FROM leases l LEFT JOIN sessions s ON s.id = l.session_id
                            WHERE l.status='queued' ORDER BY COALESCE(s.priority, 2), l.created_at""")
        for i, r in enumerate(rows):
            r["position"] = i + 1
            r["waiting_since"] = r["created_at"]        # (a queued lease has waited since it was asked for)
        return rows

    def _promised_gb(self, g, inspect=True):
        """RAM a granted Mac lease still stands for beyond what the Mac's free memory already shows:
        what its job has not allocated yet. With a process that can be measured, the lease's ram_gb
        minus the RSS of the job's process tree, for as long as the lease is held. Without one, all of
        it until the lease is released: a report from the job says that it is alive, not that it has
        allocated what it asked for. (There used to be a cap of 30 minutes, and then a rule "10 minutes
        after the job's first report"; after either, the same RAM was promised to a second lease while
        the first job could still allocate its own.) What is measured is the private memory footprint of the
        job's processes (USS where that cannot be read), not their RSS: pages several workers share (a dataset
        they all map) count once in free memory but would be credited once per worker (_job_rss_gb)."""
        ram = g["ram_gb"] or 0
        if ram <= 0:
            return 0.0
        j = self.job(g["job_id"], must=False) if inspect and g.get("job_id") else None
        if j is not None:
            rss = self._job_rss_gb(j)
            if rss is not None:
                return max(0.0, ram - rss)
        return ram

    def _job_rss_gb(self, j):
        """Memory that is the job's own, in GB, summed over the process group the coordinator started for it,
        or over its verified process with all its children: each process's private memory footprint
        (proc_footprint, what Activity Monitor shows), or, where that cannot be read and USS can, its unique
        set size. RSS is not used: three workers that map one 8 GB dataset show 24 GB of RSS for 8 GB of
        pages, and crediting that against the reservation promised the same RAM twice. (macOS lets no process
        read another one's USS, so the footprint is what is measured on a Mac.) None when there is no process
        to measure, or when neither can be read for any one of them: then nothing is credited (the whole
        reservation stays charged). Measured at most every 5 s per job (this runs for every queued lease on
        every scheduling round)."""
        hit = self._rss.get(j["id"])
        if hit and now() - hit[0] < 5:
            return hit[1]
        gb = top = None         # (top: its biggest process, over_use.py)
        try:
            g = self.groups.get(j["id"])
            if g is not None and self._group_state(j["id"]) == "alive":
                procs = [psutil.Process(p) for p in group_members(g["pgid"]) or []]
            elif j["backend"] == "mac" and j["pid"] and self._alive(j) is True:
                p = psutil.Process(j["pid"])
                procs = [p] + p.children(recursive=True)
            else:
                procs = None
            if procs is not None:
                total = top = 0
                for p in procs:
                    own = proc_footprint(p.pid)
                    if own is None:
                        try:
                            own = p.memory_full_info().uss
                        except psutil.NoSuchProcess:
                            continue            # exited meanwhile: it holds nothing any more
                    total, top = total + own, max(top, own)
                gb, top = total / 1073741824.0, top / 1073741824.0
        except (psutil.Error, OSError, AttributeError):     # (AccessDenied, or no USS on this system: nothing credited)
            gb = None
        self._rss[j["id"]] = (now(), gb, top)
        return gb

    def _held_gb(self, mine):
        """What the jobs of these leases hold now, in GB, as far as it can be measured."""
        jobs = [self.job(g["job_id"], must=False) for g in mine if g.get("job_id")]
        return sum(self._job_rss_gb(j) or 0 for j in jobs if j)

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
        """Free RAM in GB with lease l granted too, once every granted lease `mine` uses all it asked for."""
        free = self._ram_free(mine) if inspect else self.mac["ram_available_gb"]
        return free - sum(self._promised_gb(g, inspect) for g in mine) - (l["ram_gb"] or 0)

    def _look_again(self, mine):
        """Read the free RAM and what the jobs use now. (Both or neither: they belong together.)"""
        for g in mine:
            self._rss.pop(g["job_id"], None)
        if self.ram_now is not None:
            self.mac = dict(self.mac, **self.ram_now())

    def _can_grant(self, l, granted, caps=None):
        """caps: capacity reports to judge by, {backend: data or None}, instead of the stored ones (the
        public snapshot words a queued lease's reason from publishable inputs only; then no process is
        inspected either, and the fan limit and the caps, which are local matters, are left out)."""
        return self._admit(l, granted, caps)[:2]

    def _admit(self, l, granted, caps=None):
        """-> (fits, why, local). local: `why` quotes the fan limit or one of the user's caps."""
        ok, why = self._admit_(l, granted, caps)
        return ok, why, isinstance(why, _Local)

    def _admit_(self, l, granted, caps=None):
        st = self.settings()
        b = l["backend"]
        if not st["backends"].get(b, True):
            return False, "%s is switched off" % b
        mine = [g for g in granted if g["backend"] == b]
        if b == "mac":
            if self.guard["status"] == "tripped":
                return False, "swap/RAM guard is active: %s" % self.guard["reason"]
            cores = sum(g["cpu_cores"] or 0 for g in mine)
            if caps is None:
                if self.heat["status"] == "over":
                    return False, _Local("fans over your limit")
                n = int(st["max_mac_jobs"])
                if n and len(mine) >= n:        # granted Mac leases, whatever their size
                    return False, _Local(self._mac_jobs_words(n))
                if st["max_cpu_cores"] and cores + (l["cpu_cores"] or 0) > st["max_cpu_cores"]:
                    return False, _Local("waiting for CPU cores (%g of your cap of %d in use)" % (cores, st["max_cpu_cores"]))
                held = sum(g["ram_gb"] or 0 for g in mine)
                if st["max_ram_gb"] and held + (l["ram_gb"] or 0) > st["max_ram_gb"]:
                    return False, _Local("waiting for RAM (%.1f of your cap of %g GB leased)" % (held, st["max_ram_gb"]))
            if cores + (l["cpu_cores"] or 0) > self.mac["cores"]:
                return False, "waiting for CPU cores (%g of %d in use)" % (cores, self.mac["cores"])
            # RAM that granted leases stand for and their jobs have not allocated yet
            free_after = self._free_after(l, mine, caps is None)
            if free_after >= st["ram_headroom_gb"] and caps is None and self.ram_now is not None:
                # It would be granted: looked at once more with numbers of this moment. The sample is up to 2 s
                # old and what the jobs use up to 5 s: memory a job took (or gave back) in between showed in one
                # and not in the other, and was given to a second lease.
                self._look_again(mine)
                free_after = self._free_after(l, mine)
            if free_after < st["ram_headroom_gb"]:
                return False, _Short("would leave %.1f GB free, under the %g GB headroom" % (free_after, st["ram_headroom_gb"]))
            if l["gpu"] and sum(1 for g in mine if g["gpu"]) >= int(st["mac_gpu_slots"]):
                return False, "%sGPU is in use by another session" % (LOCAL or "the ")
            return True, "fits with %.1f GB to spare" % free_after
        if not l["gpu"]:
            return True, "granted"
        if caps is None:
            cap = (self.db.one("SELECT data FROM capacity WHERE backend=?", (b,)) or {}).get("data") or {}
        else:
            cap = caps.get(b) or {}
        name = {"kaggle": "Kaggle", "colab": "Colab"}.get(b, b)
        gpus = [g for g in mine if g["gpu"]]
        left_h = fnum(cap.get("weekly_quota_left_h"))    # reported by sessions: may be a string
        if b == "kaggle" and left_h is not None:
            need_h = (l["est_minutes"] or 60) / 60.0
            # What the granted GPU leases still expect to use is spoken for. A lease that was already
            # running when the quota was reported has used part of its estimate; that part is off the
            # reported number already.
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
        blocked = set()
        for l in self.queue():
            if l["backend"] in blocked:   # strict priority-then-age per backend: no overtaking
                continue
            asked = l["ram_gb"]
            self.fit_guess(l, granted)          # (first: a guess is cut to what the machine allows, never refused for it)
            never, local = self._refusal(l) if on.get(l["backend"], True) else (None, False)
            if never:
                # a cap was lowered or the headroom raised while it waited: it can never be granted now, and
                # would hold up everything behind it (no overtaking)
                if local:
                    self._lease_local[l["id"]] = True
                self.db.update("leases", "id", l["id"], {"status": "refused", "reason": never, "released_at": now()})
                self.outbox(l["session_id"], "lease_change", {"lease_id": l["id"], "status": "refused", "reason": never, "at": now()})
                self.event("Lease refused: %s" % never, level="warn", session_id=l["session_id"],
                           private=local or bool(l.get("private")), job_id=l["job_id"])
                continue
            ok, why, local = self._admit(l, granted)
            if l["backend"] == "mac":
                ok, why = self._alone(l, granted, ok, why, asked or 0)
            if ok:
                self._lease_local.pop(l["id"], None)
                # (how much room is left says something about every lease that counted: not quoted in a
                # line that may be published when one of them, or the capacity report, is private)
                shown = "" if self._private_inputs(l["backend"], skip=l["id"]) else " (%s)" % why
                self.db.update("leases", "id", l["id"], {"status": "granted", "granted_at": now(), "reason": why,
                                                           "cpu_cores": l["cpu_cores"], "ram_gb": l["ram_gb"],
                                                           "alone": l["alone"]})
                l.update(status="granted", granted_at=now())
                granted.append(l)
                self.outbox(l["session_id"], "lease_change", {"lease_id": l["id"], "status": "granted",
                                                              "backend": l["backend"], "at": now()})
                self.event("Lease granted to %s on %s%s" % (l.get("session_name") or l["session_id"] or "a relaunched job",
                                                            l["backend"], shown),
                           session_id=l["session_id"], private=bool(l.get("private")), job_id=l["job_id"])
            else:
                blocked.add(l["backend"])
                if local:
                    self._lease_local[l["id"]] = True
                else:
                    self._lease_local.pop(l["id"], None)
                if l["reason"] != why:
                    self.db.update("leases", "id", l["id"], {"reason": str(why)})
                    self.changed()
        self.relaunch_tick()            # a Mac relaunch that was waiting for this

    def _lease_job_alive(self, l):
        """A granted lease is kept while its job is alive, whatever its session's heartbeats say: the
        job reported progress within the last 2 minutes, or its process (verified by pid and creation
        time) exists; a job paused in memory does not report, but still holds what was leased. The lease
        goes when the job finishes, exits, crashes, is stopped or cancelled (release_job_leases)."""
        if not l["job_id"]:
            return False
        j = self.job(l["job_id"], must=False)
        if j is not None and j.get("relaunch_wait") and j.get("relaunch_lease") == l["id"] and j["state"] == "resuming":
            return True         # asked for by the coordinator for a relaunch that waits for exactly this lease
        if l["status"] != "granted":
            return False
        if j is not None and j["backend"] == "kaggle" and j["state"] == "resuming" and j["desired"] == "running" and \
                j.get("relaunch_lease") == l["id"] and (int(j.get("dispatched_gen") or 0) < int(j.get("launch_gen") or 0)
                                                        or now() - (j["last_progress_at"] or 0) < KAGGLE_FIRST_REPORT_S):
            return True         # its re-push is queued or under way, or went out and the notebook is starting
        if j is not None and self._lingering(j):
            return True         # it said it exited, but its process still holds the memory (a notebook kernel)
        if j is None or j["state"] in ("finished", "needs_relaunch") or j["exited"] or j["released"]:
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
            held = self.db.q("SELECT id, status, job_id, private FROM leases WHERE session_id=? AND status IN ('granted','queued')",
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
