"""The fan limit and the live CPU cap: readings, levels, and pausing / resuming jobs for heat."""
import json
import os

import psutil

from .. import system
from .config import (CPU_DUTY_FLOOR, CPU_RECOVER_S, CPU_RECOVER_STEP, FAN_PRESETS, HEAT_ATLIMIT_S, HEAT_COOL_STEP_S,
    HEAT_DUTY, HEAT_MARGIN_RPM, HEAT_MIN_MARGIN_RPM, HEAT_NODATA_S, HEAT_OVER_S, HEAT_PAUSE_S, HEAT_RESUME_S,
    HEAT_STALE_S, HEAT_STEP_S, LOG)
from .procs import (group_members, now)
from .validate import (ApiError, fnum)


class FansMixin(object):
    """The fan limit and the live CPU cap: readings, levels, and pausing / resuming jobs for heat."""

    # ------------------------------------------------------------------ fan limit ("heat")
    # The user sets how fast the fans may spin (settings: fan_limit). While any fan is over that for
    # HEAT_OVER_S, the Mac jobs the coordinator may signal (_authority: the process groups it started
    # itself, and processes client.py reported as its own) are slowed: straight to level 3 (background
    # priority, taskpolicy -b, and 50 % duty), then one level per HEAT_STEP_S up to 5. Level 1 is background
    # priority alone; levels 2-5 also stop and continue them in slices of HEAT_SLICE_S so that they run
    # 75/50/35/20 % of the time. Still over after HEAT_PAUSE_S at level 5: the least important, newest Mac
    # job is paused with reason "heat" (also one that can only be asked). It unwinds slowly: one level down
    # per HEAT_COOL_STEP_S below the release threshold (HEAT_MARGIN_RPM under the limit), or per
    # HEAT_ATLIMIT_S at or under the limit. Nothing is ever left stopped: see _throttle_release,
    # throttle_cycle and _watchdog_spawn. None of this is published.
    def fan_limit_rpm(self):
        """The limit in RPM, or None when there is none ("full")."""
        st = self.settings()
        if st["fan_limit"] == "custom":
            return int(st["fan_max_rpm"])
        return FAN_PRESETS.get(st["fan_limit"])

    def fan_sample(self, s, t=None):
        """One reading from the fan monitor (fanwatch prints a JSON line every 5 s:
        {"ts", "fans": [{"rpm", "min", "max"}], "thermal", "ok", "fans_known"}). A line that is not that
        is ignored. Cheap on purpose: it stores the reading and nothing else (heat_tick acts on it).
        "ok": false (the monitor could not read the fans), or no fans at all from a Mac that has some
        ("fans_known" above 0, or fans seen before), is not a reading of 0 RPM: the sensor is
        unavailable, and the reading is stored as such. A Mac without fans ("fans_known": 0) reads 0."""
        if isinstance(s, (bytes, str)):
            try:
                s = json.loads(s)
            except ValueError:
                return False
        if not isinstance(s, dict) or not isinstance(s.get("fans"), list):
            return False
        fans, mins = [], []
        for f in s["fans"][:16]:
            rpm = fnum(f.get("rpm")) if isinstance(f, dict) else None
            if rpm is None or rpm < 0:
                continue
            mx, mn = fnum(f.get("max")), fnum(f.get("min"))
            fans.append({"rpm": int(round(rpm)), "max": int(round(mx)) if mx is not None and mx > 0 else None})
            if mn is not None and mn > 0:
                mins.append(mn)
        if s["fans"] and not fans:
            return False
        if mins and int(round(max(mins))) != self.fan_min:
            # the slowest the fans ever spin: the highest of their minimums (the limit looks at the fastest fan)
            self.fan_min = int(round(max(mins)))
            self.db.kv_set("fan_min_rpm", self.fan_min)
        known = fnum(s.get("fans_known"))
        has_fans = known > 0 if known is not None else self.fan_min is not None
        ok = s.get("ok") is not False and (bool(fans) or not has_fans)
        thermal = s.get("thermal") if s.get("thermal") in ("nominal", "fair", "serious", "critical") else None
        self.fans = {"at": now() if t is None else t, "fans": fans, "thermal": thermal, "ok": ok}
        return True

    def mac_view(self, t=None):
        """The Mac's numbers as the local state shows them: the last sample plus the fans and the
        thermal state (None while there is no current reading; the fans also while the monitor says
        that it cannot read them)."""
        f = self.fans
        fresh = f is not None and (now() if t is None else t) - f["at"] <= HEAT_STALE_S
        return dict(self.mac, fans=f["fans"] if fresh and f.get("ok", True) else None, thermal=f["thermal"] if fresh else None)

    def fan_release_rpm(self, limit):
        """Below this the fans count as quiet again: HEAT_MARGIN_RPM under the limit, but never less than
        HEAT_MIN_MARGIN_RPM above the fans' own minimum speed (a threshold under the speed they idle at
        would never be reached, and nothing would ever be let go), and never above the limit itself."""
        r = limit - HEAT_MARGIN_RPM
        if self.fan_min:
            r = max(r, self.fan_min + HEAT_MIN_MARGIN_RPM)
        return min(r, limit)

    def throttle_active(self):
        """True while the CPU cap or fan limit is armed/active (app.py runs loop_fast at 1 s cadence)."""
        return (int(self.settings().get("cpu_cap_pct") or 0) > 0 or bool(self.heat["level"])
                or self.cpu_cap["active"] or bool(self._throttled) or bool(self._tier3))

    def _effective_throttle(self):
        """Combine fan limit and CPU-% cap into (bg_on, effective_duty, equiv_level)."""
        if system.limit_cpu is not None:
            return False, 1.0, 0                # (_cap_by_rate does it, and there is no fan limit)
        h_lvl = int(self.heat["level"] or 0)
        fan_duty = HEAT_DUTY[h_lvl] if h_lvl >= 2 else 1.0
        cpu_active = bool(self.cpu_cap["active"])
        cpu_duty = float(self.cpu_cap["duty"]) if cpu_active else 1.0
        eff_duty = min(fan_duty, cpu_duty)
        c_lim = int(self.cpu_cap["limit_pct"] or 0)
        early_bg = c_lim > 0 and self.mac_awake and float(self.cpu_cap.get("total_pct") or 0.0) >= c_lim * 0.85
        bg_on = h_lvl >= 1 or cpu_active or early_bg
        if not bg_on:
            return False, 1.0, 0
        if eff_duty <= 0.25:
            el = 5
        elif eff_duty <= 0.40:
            el = 4
        elif eff_duty <= 0.60:
            el = 3
        elif eff_duty < 0.99:
            el = 2
        else:
            el = 1
        return True, eff_duty, max(h_lvl, el)

    def _controlled_pids(self):
        """Live PIDs currently controlled by Tier 1 jobs (and opt-in Tier 3 slicing) for CPU-% accounting."""
        pids = set()
        for j in self.active_jobs(cloud=False):
            if not self._throttle_ok(j):
                continue
            kind, pid, started = self._authority(j)
            if kind is None or started is None:
                continue
            if self._guarded(kind, pid) is True:
                continue
            if kind == "group":
                for m in group_members(pid) or []:
                    pids.add(m)
            else:
                pids.add(int(pid))
                rec = self._throttled.get(j["id"])
                if rec:
                    for cp, _cs in rec.get("kids", ()):
                        pids.add(int(cp))
        for (pid, _st), info in self._tier3.items():
            if info.get("duty"):
                pids.add(int(pid))
        return pids

    def cpu_cap_tick(self, t=None):
        """1-second direct CPU-% cap feedback loop acting on controllable CPU:
        allowed_for_controlled = max(floor, target - uncontrolled_cpu). Cuts fast, recovers slowly."""
        t = now() if t is None else t
        c, m = self.cpu_cap, self._cpu_cap
        limit = c["limit_pct"] = int(self.settings().get("cpu_cap_pct") or 0)
        if system.limit_cpu is not None:
            self._cap_by_rate(t, limit if self.mac_awake else 0)
            return
        if limit <= 0 or not self.mac_awake:
            if c["active"] or c["duty"] < 1.0 or c["unreachable"] or c["action"]:
                c.update(active=False, duty=1.0, controlled_pct=0.0, uncontrolled_pct=0.0,
                         unreachable=False, action="")
                self.changed()
            return
        total = float(self.mac.get("cpu_pct") or 0.0)
        cores = max(1, int(self.mac.get("cores") or os.cpu_count() or 1))
        ctrl_pids = self._controlled_pids()
        # prune stale Process objects
        for p in list(self._proc_cpu):
            if p not in ctrl_pids:
                self._proc_cpu.pop(p, None)
        raw_ctrl = 0.0
        for p in ctrl_pids:
            pr = self._proc_cpu.get(p)
            try:
                if pr is None:
                    pr = self._proc_cpu[p] = psutil.Process(p)
                    pr.cpu_percent(None)    # prime on first sight
                else:
                    raw_ctrl += float(pr.cpu_percent(None) or 0.0)
            except (psutil.Error, OSError):
                self._proc_cpu.pop(p, None)
        ctrl_pct = min(total, raw_ctrl / cores)
        unctrl_pct = max(0.0, total - ctrl_pct)
        allowed = limit - unctrl_pct
        unreachable = unctrl_pct >= limit
        prev_duty, prev_active, prev_unreach = c["duty"], c["active"], c["unreachable"]
        if total > limit:
            m["last_over"] = t
            cur = float(c["duty"])
            if allowed <= 0:
                new_duty = CPU_DUTY_FLOOR
            elif ctrl_pct > 1.0:
                # Cut immediately to the duty ratio needed to hit the budget (at least a 10% cut if still over)
                needed = cur * (allowed / ctrl_pct)
                new_duty = min(needed, cur - 0.10 if cur > CPU_DUTY_FLOOR else cur)
                new_duty = max(CPU_DUTY_FLOOR, min(1.0, new_duty))
            else:
                # Newly-primed processes or untracked load: drop promptly while we wait for per-pid delta
                new_duty = max(CPU_DUTY_FLOOR, cur - 0.25) if ctrl_pids else CPU_DUTY_FLOOR
            c["duty"] = round(new_duty, 3)
            c["active"] = True
        else:
            if c["active"] and t - m["last_over"] >= 3.0 and t - m["last_up"] >= CPU_RECOVER_S:
                m["last_up"] = t
                new_duty = min(1.0, round(float(c["duty"]) + CPU_RECOVER_STEP, 3))
                c["duty"] = new_duty
                if new_duty >= 1.0:
                    c["active"] = False
        c["total_pct"] = round(total, 1)
        c["controlled_pct"] = round(ctrl_pct, 1)
        c["uncontrolled_pct"] = round(unctrl_pct, 1)
        c["unreachable"] = unreachable
        if unreachable and total > limit:
            c["action"] = "cap not reachable: %.0f%% comes from untracked processes (jobs at %.0f%% duty floor)" % (
                unctrl_pct, c["duty"] * 100)
        elif c["active"]:
            c["action"] = "holding CPU under %d%% (jobs at %d%% duty)" % (limit, round(c["duty"] * 100))
        else:
            c["action"] = "CPU cap %d%% (under limit: %.0f%%)" % (limit, total)
        if c["duty"] != prev_duty or c["active"] != prev_active or c["unreachable"] != prev_unreach:
            LOG.info("cpu_cap: limit=%d%% total=%.1f%% ctrl=%.1f%% unctrl=%.1f%% duty=%.2f active=%s",
                     limit, total, ctrl_pct, unctrl_pct, c["duty"], c["active"])
            self.changed()

    def _cap_by_rate(self, t, limit):
        """The CPU cap on Windows: no slices, no background priority. Windows itself can hold a job to a share of the
        machine (system.limit_cpu). Whatever other programs leave of the cap is divided among the jobs, every second:
        one that uses less than an equal share gets what it uses and some room, the others divide the rest. So
        together they cannot go over the cap, also when one of them suddenly wants more."""
        c, m = self.cpu_cap, self._cpu_cap
        jobs = {}
        for j in self.active_jobs(cloud=False) if limit > 0 else ():
            kind, pid, _started = self._authority(j) if self._throttle_ok(j) else (None, 0, None)
            cpu_s = system.cpu_seconds(pid) if kind == "group" else None
            if cpu_s is not None:
                jobs[pid] = cpu_s
        stuck = self._rates_lift([g for g in self._rates if g not in jobs])
        if limit <= 0:
            m.pop("last", None)
            if stuck:
                if c["action"] != stuck:
                    c.update(active=True, duty=1.0, controlled_pct=0.0, uncontrolled_pct=0.0, unreachable=False, action=stuck)
                    self.changed()
                return
            if c["action"] or c["active"]:
                c.update(active=False, duty=1.0, controlled_pct=0.0, uncontrolled_pct=0.0, unreachable=False, action="")
                self.changed()
            return
        # The machine and the jobs are read at the same moment: a reading of one second against one of another would
        # count the jobs' own load as that of other programs.
        cores = max(1, int(self.mac.get("cores") or os.cpu_count() or 1))
        busy_s, last, new = system.machine_cpu_seconds(), m.get("last"), [g for g in jobs if self._rates.get(g, {}).get("cpu_s") is None]
        for g in new:
            self._rates.setdefault(g, {"pct": None})["cpu_s"] = jobs[g]
        used, total, others = {}, float(self.mac.get("cpu_pct") or 0.0), last[2] if last else 0.0
        if last and t - last[0] >= 0.2:
            full_s = (t - last[0]) * cores / 100.0          # CPU seconds in one percent of the machine
            total = min(100.0, (busy_s - last[1]) / full_s)
            used = {g: min(100.0, (jobs[g] - self._rates[g]["cpu_s"]) / full_s) for g in jobs if g not in new}
            if not new:                         # (what a new one has used so far is not known)
                others = max(total - sum(used.values()), 0.7 * others)      # (up at once, down slowly)
        elif last:
            return
        m["last"] = (t, busy_s, others)
        for g in jobs:
            self._rates[g]["cpu_s"] = jobs[g]
        ctrl = min(total, sum(used.values()))
        budget = max(limit - others, limit * CPU_DUTY_FLOOR)
        held = {g for g in used if self._rates[g]["pct"] is not None and used[g] >= 0.85 * self._rates[g]["pct"]}
        wants = {g: 100.0 if g in held or g not in used else used[g] * 1.3 + 2 for g in jobs}
        rest, shares = budget, {}
        for n, g in enumerate(sorted(jobs, key=lambda g: wants[g])):
            shares[g] = min(wants[g], rest / (len(jobs) - n))
            rest -= shares[g]
        failed = ""
        if jobs and self._watchdog_sync():      # (first who lifts them if this process goes)
            for g, share in shares.items():
                share += rest / len(jobs)
                # (up only from half a percent on; down always: together they must not go over the cap)
                if self._rates[g]["pct"] is None or not 0 <= share - self._rates[g]["pct"] <= 0.5:
                    try:
                        system.limit_cpu(g, share)
                        self._rates[g]["pct"] = share
                    except OSError as e:
                        failed = str(e)
        elif jobs:
            failed = "the process that would lift the limits again does not start"
        if held:
            m["last_over"] = t
        active = bool(jobs) and t - m["last_over"] < 3.0        # (what a held job gets varies from second to second)
        before = (c["active"], c["unreachable"])
        c.update(active=active, duty=round(min(1.0, budget / 100.0), 3) if active else 1.0, total_pct=round(total, 1),
                 controlled_pct=round(ctrl, 1), uncontrolled_pct=round(total - ctrl, 1), unreachable=total - ctrl >= limit)
        if stuck:
            c["action"] = stuck
        elif failed:
            c["action"] = "Windows does not let loadcap limit a job's CPU: " + failed
        elif c["unreachable"]:
            c["action"] = "cap not reachable: %.0f%% comes from other programs (jobs get %.0f%% of the CPU)" % (total - ctrl, budget)
        elif active:
            c["action"] = "holding CPU under %d%% (jobs get up to %.0f%% of the CPU)" % (limit, budget)
        else:
            c["action"] = "CPU cap %d%% (under limit: %.0f%%)" % (limit, total)
        if (c["active"], c["unreachable"]) != before:
            self.changed()

    def _rates_lift(self, groups=None):
        """Windows: these jobs (None: all) get their CPU limit lifted. One that Windows refuses stays in the list, for the
        next tick. -> "", or what to say about those"""
        failed = ""
        for g in list(self._rates) if groups is None else groups:
            if self._rates[g]["pct"] is not None:
                try:
                    system.limit_cpu(g, None)       # (nothing to do for a job that has gone)
                except OSError as e:
                    if not failed:
                        failed = "Windows has not lifted the CPU limit of every job yet (%s); trying again" % (e.strerror or e)
                    if self._rates[g]["cpu_s"] is not None:         # (once, not with every tick)
                        LOG.warning("CPU limit of group %d: %s", g, e)
                    self._rates[g]["cpu_s"] = None
                    continue
            del self._rates[g]
        return failed

    def heat_tick(self, t=None):
        """Called every 1-2 s (and by tests with a time of their own). Drives both the fast fan limit
        and the direct CPU-% cap through one unified throttle sync."""
        t = now() if t is None else t
        self._continue_leftovers()
        self.cpu_cap_tick(t)
        h, m = self.heat, self._heat
        limit = h["limit_rpm"] = self.fan_limit_rpm()
        cpu_on = self.cpu_cap["limit_pct"] > 0 or self.cpu_cap["active"]
        if limit is None and not cpu_on and m["paused"] is False and h["status"] == "ok" and \
                not h["level"] and not self._throttled and not self._tier3:
            return
        if m["paused"] is None:                 # after a start: jobs paused for heat are found in the database
            m["paused"] = bool(self._heat_paused())
        f = self.fans
        usable = f is not None and t - f["at"] <= HEAT_STALE_S and f.get("ok", True)
        rpm = max([x["rpm"] for x in f["fans"]] or [0]) if usable else None
        if limit is None or not self.mac_awake:
            # no fan limit, or asleep: fan level goes to 0 (CPU cap still syncs below when awake)
            m.update(above=None, below=None, atlimit=None, nodata=None, suspended=False)
            if h["level"]:
                self._heat_level(0, t, "the fan limit is off" if limit is None else "the Mac is asleep")
            if limit is None:
                self._heat_resume(t, "the fan limit was switched off", everything=True)
            self._heat_status("cooling" if m["paused"] else "ok", t)
            self._throttle_sync(t)
            return
        if rpm is None:
            # No usable reading: the monitor is not running, has sent nothing for HEAT_STALE_S, or says that it
            # cannot read the fans. That is neither "over" nor "quiet": the level stays where it is and no
            # clock runs. After HEAT_NODATA_S it is suspended, visibly, until readings return.
            m.update(above=None, below=None, atlimit=None)
            m["nodata"] = m["nodata"] or t
            if not m["suspended"] and t - m["nodata"] >= HEAT_NODATA_S:
                m["suspended"] = True
                if h["level"]:
                    self._heat_level(0, t, "no fan readings for %d min" % (HEAT_NODATA_S / 60))
                self._heat_resume(t, "fan readings unavailable for %d min" % (HEAT_NODATA_S / 60), everything=True)
                self.event("Fan readings unavailable for %d min; limit suspended: Mac jobs run at full speed, and jobs "
                           "paused for the fans are resumed, until readings return" % (HEAT_NODATA_S / 60),
                           level="warn", private=True)
            self._heat_status("no_readings", t)
            self._throttle_sync(t)
            return
        m.update(nodata=None, suspended=False)
        m["above"] = (m["above"] or t) if rpm > limit else None
        m["below"] = (m["below"] or t) if rpm < self.fan_release_rpm(limit) else None
        m["atlimit"] = (m["atlimit"] or t) if rpm <= limit else None
        if m["above"] is not None and t - m["above"] >= HEAT_OVER_S:
            if h["status"] != "over" and not h["level"]:
                self.event("Fans over your limit (%d RPM, limit %d): slowing the Mac jobs that can be slowed" % (rpm, limit),
                           level="warn", private=True)
            self._heat_status("over", t)
            if h["level"] == 0:
                # Cut fast: jump immediately to level 3 (background priority + 50% duty)
                self._heat_level(3, t)
            elif h["level"] < 5 and t - m["stepped"] >= HEAT_STEP_S:
                self._heat_level(h["level"] + 1, t)
            elif h["level"] == 5 and t - max(m["level5"] or t, m["paused_at"]) >= HEAT_PAUSE_S:
                self._heat_pause_one(t)
        else:
            # Recover slowly: one level down per HEAT_COOL_STEP_S under release threshold, or HEAT_ATLIMIT_S at limit
            if h["level"]:
                if m["below"] is not None and t - max(m["below"], m["stepped"]) >= HEAT_COOL_STEP_S:
                    self._heat_level(h["level"] - 1, t)
                elif m["atlimit"] is not None and t - max(m["atlimit"], m["stepped"]) >= HEAT_ATLIMIT_S:
                    self._heat_level(h["level"] - 1, t)
            if m["paused"]:
                if m["below"] is not None and t - max(m["below"], m["resumed"]) >= HEAT_RESUME_S:
                    self._heat_resume(t, "the fans are under your limit again")
                elif not h["level"] and m["atlimit"] is not None and \
                        t - max(m["atlimit"], m["resumed"], m["stepped"]) >= HEAT_RESUME_S:
                    self._heat_resume(t, "the fans have stayed at or under your limit")
            status = "cooling" if (h["level"] or m["paused"]) else "ok"
            if status == "ok" and h["status"] in ("over", "cooling"):
                self.event("Fans are back under your limit: Mac jobs run at full speed", private=True)
            self._heat_status(status, t)
        self._throttle_sync(t)

    def _heat_status(self, status, t):
        if self.heat["status"] != status:
            self.heat.update(status=status, since=t)
            self.changed()

    def _heat_level(self, level, t, why=""):
        h, m = self.heat, self._heat
        level = max(0, min(5, level))
        if level == h["level"]:
            return
        h["level"] = level
        m["stepped"], m["level5"] = t, (t if level == 5 else None)
        h["action"] = ("Mac jobs run at full speed" if level == 0 else "Mac jobs moved to background priority" if level == 1
                       else "Mac jobs run %d%% of the time, at background priority" % round(HEAT_DUTY[level] * 100)) + (
                           " (%s)" % why if why else "")
        self.changed()

    def _heat_paused(self):
        """Jobs held for the fan limit, the most important first."""
        return self.db.q("SELECT j.id, j.label FROM jobs j LEFT JOIN sessions s ON s.id = j.session_id "
                         "WHERE j.reason='heat' AND j.desired='paused' AND j.state IN ('paused','pausing','needs_relaunch') "
                         "ORDER BY COALESCE(s.priority, 2), j.created_at")

    def _heat_pause_one(self, t):
        """Slowing everything was not enough: pause one Mac job, the least important and, among those,
        the newest. A user pause is never touched."""
        h, m = self.heat, self._heat
        m["paused_at"] = t
        pri = {s["id"]: s["priority"] for s in self.db.q("SELECT id, priority FROM sessions")}
        cands = [j for j in self.active_jobs(cloud=False)
                 if j["state"] in ("running", "resuming") and j["desired"] == "running" and not j["exited"]
                 and not j.get("relaunch_wait") and not j["cancel_requested"]
                 and (j["pid"] or not self._lease_queued(j))]       # (one that is still queued makes no heat)
        if not cands:
            h["action"] = "every Mac job is slowed or paused; nothing more can be done"
            return
        cands.sort(key=lambda j: (-(pri.get(j["session_id"]) or 2), -(j["created_at"] or 0)))
        j = cands[0]
        ask = self._authority(j)[0] is None     # not a process client.py reported: its session has to pause it
        self.request_pause(j["id"], "heat")
        m["paused"] = True
        h["action"] = "paused '%s'" % j["label"]
        self.event("Paused '%s': the fans are still over your limit with every job slowed%s. It resumes when they are quiet"
                   % (j["label"], "; its session was asked to pause it" if ask else ""), level="warn",
                   session_id=j["session_id"], tab_id=j["tab_id"], private=True, job_id=j["id"])
        if ask:
            self.outbox(j["session_id"], "command", {
                "kind": "stop_job", "job_id": j["id"], "label": j["label"], "reason": "heat",
                "text": "The fans have been over the user's limit for minutes although every job was slowed. Please pause "
                        "'%s' now (save first) and report POST /jobs/%s/state {\"state\": \"paused\", \"reason\": \"heat\"}. "
                        "It is resumed (a job_change with desired running) when the fans are quiet." % (j["label"], j["id"]),
                "at": now()})
        self.changed()

    def _heat_resume(self, t, why, everything=False):
        """Resume what was paused for heat: one job per HEAT_RESUME_S of quiet fans (all of them at once
        would bring the heat straight back), or everything when the limit no longer applies."""
        m = self._heat
        rows = self._heat_paused()
        for j in rows if everything else rows[:1]:
            try:
                self.request_resume(j["id"], actor=why)
            except ApiError:
                pass
        m["resumed"] = t
        m["paused"] = bool(self._heat_paused())
