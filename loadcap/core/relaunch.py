"""Relaunching jobs: admission, launching Mac jobs in their own process group, Kaggle re-pushes,
and adopting what still runs at startup."""
import json
import os
import re
import shlex
import subprocess

from .. import service, slots_cmd
from . import nested
from .config import (ALLOW_KAGGLE, ALLOW_RELAUNCH, DECLARE, HOME, INNER_RUNNING, LOG, LOG_DIR, OLD_RUNNING, ON_MAC, PORT,
    RELAUNCH_OFF, RUN_DIR, WAITING)
from .procs import (kaggle_cli, now, proc_started, proc_state, start_time)
from .validate import (fnum, lease_resources, lease_sized, new_id)


def _environ():
    """The environment for what is started for the user. `loadcap start` puts the packages of an installed loadcap into the
    coordinator's PYTHONPATH (service.server_env): a project with a Python of its own would import them instead of its own."""
    env, ours = dict(os.environ), service.package_parent()
    if "PYTHONPATH" in env and os.path.basename(ours) in ("site-packages", "dist-packages"):    # (`python -m loadcap` of a clone needs it)
        env["PYTHONPATH"] = os.pathsep.join(p for p in env["PYTHONPATH"].split(os.pathsep) if p != ours)
        if not env["PYTHONPATH"]:
            del env["PYTHONPATH"]
    return env


class RelaunchMixin(object):
    def relaunch_tick(self, only=None):
        """Start the Mac jobs whose relaunch waits for admission (Resume of an exited job, a crash
        relaunch, the 'paused, exited' path, a Resume that arrived after a SIGTERM), and queue the
        Kaggle re-pushes that wait for theirs. Called from request_resume and after every scheduling
        round."""
        if self._relaunching:
            return
        self._relaunching = True
        try:
            for j in self.db.q("SELECT * FROM jobs WHERE relaunch_wait=1" + (" AND id=?" if only else ""),
                               (only,) if only else ()):
                if j["backend"] not in ("mac", "kaggle") or j["state"] != "resuming" or j["desired"] != "running" or \
                        j["cancel_requested"] or not j["resume_cmd"]:
                    # paused, cancelled or running again meanwhile: out of the line, with the lease it queued for
                    self.db.update("jobs", "id", j["id"], {"relaunch_wait": 0, "relaunch_lease": None, "waiting_since": None})
                    self._relaunch_why.pop(j["id"], None)
                    l = self.db.one("SELECT status FROM leases WHERE id=?", (j.get("relaunch_lease"),)) if j.get("relaunch_lease") else None
                    if l and l["status"] == "queued":
                        self.release_lease(j["relaunch_lease"], why="relaunch called off")
                    continue
                self._relaunch(j)
        finally:
            self._relaunching = False

    def _relaunch(self, j):
        jid = j["id"]
        note = self._relaunch_why.setdefault(jid, {"actor": "", "src": "agent", "key": None})
        verdict, key, msg, hide = self._relaunch_admit(j)
        if verdict == "wait":
            if note["key"] != key:      # one event per reason, not one per tick
                note["key"] = key
                # What it waits for can quote a private capacity report or reservation, the fan limit or a
                # cap: then the line that follows the job's own visibility says only that it waits, and the
                # details go into a private line.
                head = "'%s' will be relaunched from its last checkpoint%s" % (j["label"], note["actor"])
                generic = hide and not note.get("private")      # (a line that is private anyway says it all)
                # (what it waits for is in the reason when it is something the user can see to: the old process,
                # or a resource declaration; the public snapshot shows only WAITING, see _public_reason)
                self._job_update(self.job(jid), {"reason": "%s: %s" % (WAITING, msg) if key in ("old", "inner", "declare") else WAITING},
                                 head + ("; waiting for resources" if generic else "; waiting: %s" % msg), source=note["src"],
                                 private=note.get("private"))
                if generic:
                    self.job_event(j, head + "; waiting: %s" % msg, source=note["src"], private=True)
            return
        if verdict == "go" and j["backend"] == "kaggle":
            # admitted: the push itself runs off the loop (app.kaggle_dispatch) and checks again right before it goes out
            self._relaunch_why.pop(jid, None)
            self._job_update(self.job(jid), {"state": "resuming", "reason": None, "relaunch_wait": 0},
                             "Re-pushing Kaggle notebook for '%s'%s" % (j["label"], note["actor"]), source=note["src"],
                             private=note.get("private"))
            self.pending_kaggle.add(jid)
            return
        if verdict == "go":
            ok, msg = self.launch_mac_job(self.job(jid))
            verdict = "go" if ok else "fail"
        self._relaunch_why.pop(jid, None)
        j = self.job(jid)
        if verdict == "go":
            self._job_update(j, {"state": "resuming", "reason": None, "relaunch_wait": 0},
                             "Relaunching '%s' from its last checkpoint%s" % (j["label"], note["actor"]), source=note["src"],
                             private=note.get("private"))
        else:
            # (the reason stays on the job, where the dashboard shows it, until the next Resume)
            shown = "its lease was refused" if hide else msg
            self._job_update(j, {"state": "needs_relaunch", "relaunch_wait": 0, "relaunch_lease": None,
                                 "reason": ("could not relaunch: %s" % shown)[:300]},
                             "Could not relaunch '%s': %s" % (j["label"], shown), level="warn", source=note["src"],
                             private=note.get("private"))
            if hide:
                self.job_event(j, "Could not relaunch '%s': %s" % (j["label"], msg), "warn", source=note["src"], private=True)
            self.release_job_leases(jid, "job stopped")

    def _relaunch_admit(self, j):
        """May this job be started again now? -> ("go" | "wait" | "fail", reason key, words, hide).
        hide: the words quote something that is not for the public site (see _relaunch).
        A Mac job: never while the Mac backend is off or the guard is tripped, never before the old
        process (or the group the coordinator started for it) has verifiably exited, nor before a
        `loadcap run` that it left in the background has (it works in the job's lease), and, if the job
        had a lease, only once a lease of the same sizes is granted again. A Kaggle job (its re-push):
        never while the Kaggle backend is off, and, if it had a GPU lease, only with a new one. The
        sizes come from the job itself (jobs.resources, written when its lease was requested), not
        from old lease rows, which housekeeping deletes."""
        jid, b = j["id"], j["backend"]
        st, caps = self.settings(), self.limits_now()       # (caps: with those of a rule by situation)
        if not st["backends"].get(b, True):
            return "wait", "off", "the %s backend is switched off" % {"mac": "Mac" if ON_MAC else "local", "kaggle": "Kaggle"}.get(b, b), False
        if b == "mac":
            if self.guard["status"] == "tripped":
                return "wait", "guard", "the swap/RAM guard is active", False
            if self.heat["status"] == "over":
                return "wait", "heat", "fans over your limit", True
            still = self._group_state(jid) in ("alive", "unknown") or self.may_start(j)
            if not still and j["pid"] and j.get("pid_started") is not None:
                still = proc_state(j["pid"], j["pid_started"]) != "dead"
            if still:
                return "wait", "old", OLD_RUNNING, False
            if any(nested.alive(l) for l in self.db.q("SELECT nested FROM leases WHERE job_id=? AND status='granted'", (jid,))):
                return "wait", "inner", INNER_RUNNING, False
        lid = j.get("relaunch_lease")
        if not lid:
            held = self.db.one("SELECT id FROM leases WHERE job_id=? AND status IN ('granted','queued') "
                               "ORDER BY created_at DESC, rowid DESC LIMIT 1", (jid,))
            res = j.get("resources") if isinstance(j.get("resources"), dict) else None
            if res is None and not held:
                # Sizes that were never kept on the job (a row from before they were): its last lease row that says
                # anything, whatever its status, if housekeeping has not deleted it; kept on the job from now on. (Not
                # the slot of 0 cores and 0 GB an earlier relaunch was given below: that declares nothing.)
                last = next((l for l in self.db.q("SELECT * FROM leases WHERE job_id=? ORDER BY created_at DESC, rowid DESC",
                                                  (jid,)) if lease_sized(l)), None)
                if last:
                    res = lease_resources(last)
                    self.db.update("jobs", "id", jid, {"resources": res})
            if held:
                lid = held["id"]
            elif b != "mac" and (res is None or not res.get("gpu")):
                return "go", "", "", False      # a Kaggle job that never held a GPU lease
            elif b == "mac" and res is None and (caps["max_ram_gb"] or caps["max_cpu_cores"] or int(st["mac_gpu_slots"]) <= 0):
                # Nothing says what it needs, and a cap is set: a lease of 0 cores and 0 GB would let it past the
                # RAM and core caps and, if it trains on the GPU, past a GPU cap of 0. It waits until its session
                # declares what it needs (POST /leases with its job_id), which it then waits for like any lease.
                # (A cap that is a matter of the user's settings: the line that may be published says only that it waits.)
                return "wait", "declare", DECLARE, True
            else:
                # Released when the job stopped: ask again, same sizes. A Mac job that never had a lease
                # (no resource record) gets one of 0 cores and 0 GB: every Mac job the coordinator starts
                # holds a slot that max_mac_jobs counts (with the cap at one, two such jobs would start side
                # by side, each seeing no granted lease). The slot goes when the job stops.
                r_ = res or {}
                lid = new_id("l")
                self.db.insert("leases", {
                    "id": lid, "session_id": j["session_id"] or r_.get("session_id"), "job_id": jid, "backend": b,
                    "cpu_cores": fnum(r_.get("cpu_cores"), 0), "ram_gb": fnum(r_.get("ram_gb"), 0), "gpu": bool(r_.get("gpu")),
                    "vram_gb": fnum(r_.get("vram_gb"), 0), "est_minutes": fnum(r_.get("est_minutes")),
                    "disk_gb": fnum(r_.get("disk_gb"), 0), "status": "queued",
                    "reason": "waiting", "private": bool(r_.get("private")) if res is not None else bool(j["private"]),
                    "guessed": r_.get("guessed"), "slots": r_.get("slots"), "created_at": now()})
            self.db.update("jobs", "id", jid, {"relaunch_lease": lid})
            self.schedule()
        l = self.db.one("SELECT status, reason, backend FROM leases WHERE id=?", (lid,))
        if l is None or l["status"] not in ("granted", "queued"):
            return "fail", "", "the lease it was waiting for was %s" % (
                "removed" if l is None else "%s (%s)" % (l["status"], l["reason"])), bool(self._lease_local.get(lid))
        if l["status"] == "queued":
            return "wait", "lease", "its lease is queued (%s)" % l["reason"], \
                bool(self._lease_local.get(lid)) or self._private_inputs(l["backend"], skip=lid)
        return "go", "", "", False

    def _private_inputs(self, backend, skip=None):
        """Does anything private count in the admission of a lease on this backend: a capacity report
        that is private (itself or through its session), or a granted lease that is? Then what admission
        says about it (a quota figure, RAM left to spare) is not quoted in a line that may be published."""
        cap = self.db.one("SELECT session_id, private FROM capacity WHERE backend=?", (backend,))
        if cap and (cap.get("private") or self._private_owner(session_id=cap["session_id"])):
            return True
        return any(g["id"] != skip and (g.get("private") or self._private_owner(session_id=g["session_id"], job_id=g["job_id"]))
                   for g in self.db.q("SELECT id, session_id, job_id, private FROM leases WHERE backend=? AND status='granted'",
                                      (backend,)))

    def launch_mac_job(self, j):
        """Start resume_cmd as the leader of a new session and process group. That group is the one
        thing besides client.py's own pid that the guard may signal for this job (see _authority)."""
        if not ALLOW_RELAUNCH:      # (request_resume never queues one then; this is the backstop)
            return False, RELAUNCH_OFF
        if self._group_state(j["id"]) in ("alive", "unknown"):
            return False, "the process group of its previous launch is still running"
        try:
            s = self.session(j["session_id"], must=False) if j["session_id"] else None
            # Where the job was started: the launch directory recorded for the job itself (client.py sends
            # it), else its session's folder. If neither is on record, or the one that is has gone,
            # nothing is started: from another folder a relative command finds no script, or a different one.
            cwd = (s or {}).get("cwd") if j.get("cwd") is None else j["cwd"]        # ("": it was too long to keep)
            if not cwd:
                return False, ("no working directory is on record for it; start it once more from its project folder "
                               "(a current client.py records the folder)")
            if not os.path.isdir(cwd):
                return False, "its working directory no longer exists (%s)" % cwd
            cmd, why = self.relaunch_cmd(j)
            if why:
                return False, why
            env = dict(_environ(), LOADCAP_JOB_ID=j["id"], LOADCAP_SESSION_ID=j["session_id"] or "",
                       LOADCAP_URL="http://127.0.0.1:%d" % PORT,
                       PATH="/opt/homebrew/bin:/usr/local/bin:%s/.local/bin:%s" % (HOME, os.environ.get("PATH", "/usr/bin:/bin")))
            held = self.db.one("SELECT slots FROM leases WHERE job_id=? AND status='granted'", (j["id"],)) or {}
            env = slots_cmd.environ(env, held.get("slots"))
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, "job_%s.log" % j["id"]), "ab") as log:    # (the child keeps its own copy)
                p = subprocess.Popen(cmd, shell=True, cwd=cwd, env=env, stdout=log, stderr=log,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
            started = proc_started(p.pid)
            self.children[p.pid] = p
            self._codes.pop(j["id"], None)
            self.groups[j["id"]] = self._group_of(p.pid, started, child=p)
            self._self_pids.pop(j["id"], None)
            self.db.update("jobs", "id", j["id"], {"pid": p.pid, "pid_started": started, "started_at": start_time(started), "pid_self": 0,
                                                   "launch_pgid": p.pid, "launch_started": started, "exited": 0, "ram_watch": None, "linger_since": None,
                                                   "released": 0, "last_progress_at": now(),
                                                   "relaunches": int(j.get("relaunches") or 0) + 1})
            return True, "pid %d" % p.pid
        except Exception as e:  # noqa
            return False, str(e)

    @staticmethod
    def kaggle_target(cmd):
        """What a Kaggle job's resume_cmd points at: ("folder", path) for a notebook folder (pushed
        as it is), ("slug", "user/notebook") for a notebook that is pulled first, or (None, why).
        Accepts the bare folder or slug and the full `kaggle kernels push -p <folder>` command."""
        cmd = (cmd or "").strip()
        if cmd and os.path.isdir(os.path.expanduser(cmd)):
            return "folder", os.path.expanduser(cmd)
        try:
            parts = shlex.split(cmd)
        except ValueError:
            parts = cmd.split()
        explicit = False        # -p / --path names a folder: if it is missing that is an error, never a slug
        if parts[:3] == ["kaggle", "kernels", "push"]:
            parts = parts[3:]
            if parts and parts[0] in ("-p", "--path"):
                parts, explicit = parts[1:], True
            elif parts and parts[0].startswith("--path="):
                parts, explicit = [parts[0][7:]], True
        if len(parts) == 1 and os.path.isdir(os.path.expanduser(parts[0])):
            return "folder", os.path.expanduser(parts[0])
        if explicit:
            return None, "the notebook folder given with -p does not exist"
        if len(parts) == 1 and re.match(r"^[\w.-]+/[\w.-]+$", parts[0]):
            return "slug", parts[0]
        return None, ("resume_cmd must be a notebook folder that exists, a user/notebook slug or "
                      "`kaggle kernels push -p <folder>`")

    def kaggle_push(self, jid, gen=None):
        """Blocking: run `kaggle kernels push` for launch generation `gen` of the job (default: the one
        it has now). Called from a worker thread. -> (True, output) pushed; (False, why) failed;
        ("wait", why) not admitted any more (the Kaggle backend was switched off or the job's lease is
        no longer granted): the job goes back to waiting (kaggle_wait); (None, why) called off: the job is read again immediately before the push, after the pull
        (which can take two minutes), and is pushed only if it still waits for exactly this launch:
        resuming, wanted running, not cancelled, same generation. A push that went out is recorded
        (dispatched_gen), so a restart does not push it again."""
        j = self.job(jid)
        gen = int(j.get("launch_gen") or 0) if gen is None else int(gen)
        if not ALLOW_KAGGLE:
            return False, ("this is a test instance: the kaggle CLI is not called "
                           "(set LOADCAP_ALLOW_KAGGLE=1 to really push)")
        kaggle = kaggle_cli()
        kind, target = self.kaggle_target(j["resume_cmd"])
        if kind is None:
            return False, target
        try:
            if kind == "slug":
                slug, target = target, os.path.join(RUN_DIR, "kaggle", jid)
                os.makedirs(target, exist_ok=True)
                r = subprocess.run([kaggle, "kernels", "pull", slug, "-p", target, "-m"],
                                   capture_output=True, text=True, timeout=120, env=_environ())
                if r.returncode != 0:
                    return False, (r.stderr or r.stdout).strip()[-300:]
            err = self.kaggle_own_output(target, slug if kind == "slug" else None)
            if err:
                return False, err
            j = self.job(jid, must=False)
            if j is None or j["state"] != "resuming" or j["desired"] != "running" or j["cancel_requested"] or \
                    int(j.get("launch_gen") or 0) != gen:
                return None, "called off: the job no longer waits for this push"
            why = self._kaggle_blocked(j)       # admission, once more: the pull can take two minutes
            if why:
                return "wait", why
            r = subprocess.run([kaggle, "kernels", "push", "-p", target], capture_output=True, text=True, timeout=180, env=_environ())
            if r.returncode == 0:
                # (last_progress_at: the launch is the notebook's first sign of life; check_silent counts from it)
                self.db.x("UPDATE jobs SET dispatched_gen=?, last_progress_at=?, relaunches=COALESCE(relaunches,0)+1 "
                          "WHERE id=? AND COALESCE(dispatched_gen,0) < ?", (gen, now(), jid, gen))
            return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]
        except FileNotFoundError:
            return False, "kaggle CLI not installed or not signed in"
        except Exception as e:  # noqa
            return False, str(e)

    @staticmethod
    def kaggle_own_output(folder, slug=None):
        """Before a re-push: list the notebook itself in `kernel_sources` of kernel-metadata.json, so
        Kaggle mounts the output of its previous version at /kaggle/input/<notebook>/ and client.py can
        restore the last checkpoint from there (the new run's /kaggle/working starts empty). -> None,
        or why the file could not be changed. A folder without the file is left to `kernels push`,
        which says so."""
        path = os.path.join(folder, "kernel-metadata.json")
        try:
            with open(path) as f:
                meta = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            return "kernel-metadata.json could not be read: %s" % e
        if not isinstance(meta, dict):
            return "kernel-metadata.json is not a JSON object"
        own = meta.get("id") or slug
        srcs = meta.get("kernel_sources") if isinstance(meta.get("kernel_sources"), list) else []
        if not isinstance(own, str) or not own or own in srcs:
            return None
        meta["kernel_sources"] = srcs + [own]
        try:
            tmp = path + ".loadcap.tmp"
            with open(tmp, "w") as f:
                json.dump(meta, f, indent=2)
            os.replace(tmp, path)
        except OSError as e:
            return "kernel-metadata.json could not be written: %s" % e
        return None

    def _kaggle_blocked(self, j):
        """Why a Kaggle re-push that was admitted may not go out after all, or None."""
        if not self.settings()["backends"].get("kaggle", True):
            return "the Kaggle backend is switched off"
        if j.get("relaunch_lease"):
            l = self.db.one("SELECT status FROM leases WHERE id=?", (j["relaunch_lease"],))
            if l is None or l["status"] != "granted":
                return "its lease is no longer granted"
        return None

    def kaggle_wait(self, jid, gen, why):
        """A push found, right before it went out, that the job is not admitted any more: back in the
        line (relaunch_tick admits it again, or says why it cannot)."""
        j = self.job(jid, must=False)
        if j is None or j["state"] != "resuming" or j["desired"] != "running" or int(j.get("launch_gen") or 0) != int(gen):
            return
        self._relaunch_why[jid] = {"actor": "", "src": "agent", "key": None}
        self._job_update(j, {"relaunch_wait": 1})
        LOG.info("kaggle push of %s held back: %s", jid, why)

    def on_startup(self):
        """What only lived in memory is rebuilt from the DB when the coordinator starts: every live
        cloud job's control doc is pushed again (a change made just before the restart may never have
        reached the relay), and Kaggle jobs that were waiting for their re-push are queued again."""
        self.take_endings()
        self._correct_old_ends()
        for j in self.db.q("SELECT id FROM jobs WHERE backend IN ('colab','kaggle') AND (state != 'finished' OR updated_at > ?)",
                           (now() - 86400,)):
            self.relay_dirty.add(j["id"])
        # Final drain: cloud jobs that finished in the last 7 days, before finished jobs were drained, may
        # have left what they sent last at the relay. Once, at the first start of this version, they get a final
        # drain too (a drain that finds their lists empty ends it).
        if not self.db.kv_get("final_drain_marked", False):
            self.db.x("UPDATE jobs SET final_drain=1 WHERE state='finished' AND backend IN ('colab','kaggle') AND "
                      "COALESCE(ended_at, updated_at, 0) > ?", (now() - 7 * 86400,))
            self.db.kv_set("final_drain_marked", True)
        # A lease without a session (rows from before a session was required, or whose session row is
        # gone) is invisible to the reaper, which goes session by session: it would hold its slot for good.
        # (not the slot of a job that is still there: a relaunch of a job without a session holds one, see
        # _relaunch_admit; reap lets it go when the job has stopped)
        orphans = [l for l in self.db.q("SELECT * FROM leases WHERE status IN ('granted','queued') AND "
                                        "(COALESCE(session_id,'')='' OR session_id NOT IN (SELECT id FROM sessions))")
                   if not (l["job_id"] and self._lease_job_alive(l))]
        for l in orphans:
            self.release_lease(l["id"], why="no session")
        if orphans:     # (no session, so nothing says whether they were private: the line stays local)
            self.event("Released %d lease(s) that belonged to no session" % len(orphans), level="warn", private=True)
        # (not the ones whose push already went out before the restart: dispatched_gen has caught up. A
        # row from before generations were counted has neither number: it is queued as launch 1.)
        self.db.x("UPDATE jobs SET launch_gen=1 WHERE backend='kaggle' AND state='resuming' AND released=1 "
                  "AND COALESCE(launch_gen,0)=0")
        # jobs from before sizes were kept on the job: taken once from their newest lease row (one that says
        # anything: not a 0/0 relaunch slot, see _relaunch_admit)
        for j in self.db.q("SELECT id FROM jobs WHERE state != 'finished' AND resources IS NULL"):
            last = next((l for l in self.db.q("SELECT * FROM leases WHERE job_id=? AND (status IN ('granted','queued') OR "
                                              "granted_at IS NOT NULL) ORDER BY created_at DESC, rowid DESC", (j["id"],))
                         if lease_sized(l)), None)
            if last:
                self.db.update("jobs", "id", j["id"], {"resources": lease_resources(last)})
        # They go through admission again (relaunch_tick), not straight into the queue: the backend
        # may be off now, or their GPU lease gone.
        for j in self.db.q("SELECT id FROM jobs WHERE backend='kaggle' AND state='resuming' AND released=1 "
                           "AND desired='running' AND resume_cmd IS NOT NULL "
                           "AND COALESCE(dispatched_gen,0) < COALESCE(launch_gen,0)"):
            self.db.x("UPDATE jobs SET relaunch_wait=1, waiting_since=COALESCE(waiting_since, ?) WHERE id=?", (now(), j["id"]))
            self.relaunch_tick(only=j["id"])
        # The word that the computer is awake went to the coordinator before this one, or to nobody: what sleep had paused goes on
        if self.db.one("SELECT 1 AS x FROM jobs WHERE state IN ('paused','pausing') AND reason='sleep'"):
            self.on_wake("loadcap was started again")
