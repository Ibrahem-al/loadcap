"""The commands of `loadcap`: what they are called with (build_parser) and the small ones themselves. `loadcap --help` lists them.
What a larger one does is in a module of its own; `loadcap run` is class Run, with run_*.py for its special cases."""
import argparse
import http.client
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from . import (__version__, job_words, limits_cmd, project_file, run_limits, run_max_time, run_max_wait, run_memory, run_nested, run_retry,
               run_sizes, run_wait, run_workers, sandbox_status, service, shims, slots_cmd, status_json, system)


# What 0.5.0 doesn't know. Once `brew upgrade` has removed its folder it answers that with 500 instead of 404, and `loadcap run`
# would take it for broken and start the command without the queue.
_NEW_IN_0_6 = re.compile(r"/(disk|report|slots)\b|/(jobs|leases)/[^/]+/(claim|limits|memory-watch|nested)$")


def api(method, path, body=None, timeout=10):
    # (replace: a file name that isn't UTF-8 has "?" there. It is only shown; the command itself keeps it)
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
    req = urllib.request.Request(
        service.url() + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with service.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        if e.code == 500 and _NEW_IN_0_6.match(path):
            from . import doctor
            if doctor._server_version() not in (None, __version__):
                e.code = 404
        raise


# --------------------------------------------------------------------------------------------- status
def _active_jobs(st):
    """-> [(job, its state in a word, its place in the queue, what it waits for)] from GET /state, in the order for people."""
    waiting = {lease.get("job_id") for lease in (st.get("leases") or []) if lease.get("status") == "queued"}
    queue = {row.get("job_id"): row for row in (st.get("queue") or []) if row.get("job_id")}
    out = []
    for j in st.get("jobs") or []:
        if j.get("state") != "finished":
            row = queue.get(j["id"]) or {}
            reason = row.get("reason") if row.get("reason") != "waiting" else None
            queued = j["id"] in waiting and not j.get("pid") and j["state"] != "paused"
            out.append((j, "queued" if queued else j["state"], row.get("position") or None,
                        run_wait.said(reason) if reason else None))
    # (what runs first, then the queue in its order. A job that hasn't asked for its place yet comes last)
    return sorted(out, key=lambda a: a[2] or (float("inf") if a[1] == "queued" else 0))


def _use_words(j, total=None):
    """What a running job asked for and uses, for its line in `loadcap status`, or None. total: the GB of the machine"""
    use = j.get("use") or {}
    over = []
    if use.get("over_cpu_cores"):
        over.append("asked for %s, uses %g: next time run it with --cpu %g, or hold it to %g with --max-cpu %g" % (
            (run_wait.cores(use["asked_cpu_cores"]),) + (use["over_cpu_cores"],) * 2 + (max(use["asked_cpu_cores"], run_limits.LEAST),) * 2))
    if use.get("over_ram_gb"):
        over.append("asked for %s, uses %g GB: next time run it with --ram %g" % (run_wait.memory(use["asked_ram_gb"]), use["used_ram_gb"], use["over_ram_gb"]))
    if over:
        can = run_limits.over_now(j, use["used_ram_gb"] if use.get("over_ram_gb") else None, use["asked_cpu_cores"] if use.get("over_cpu_cores") else None,
                                  total)
        return "; ".join(over + ["now: " + ", ".join(can)] * bool(can))
    if use.get("used_cpu_cores") is None:
        return None
    words = "asked for %s and %s, uses %s" % (run_wait.cores(use["asked_cpu_cores"]), run_wait.memory(use["asked_ram_gb"]), run_wait.cores(use["used_cpu_cores"]))
    if use.get("used_ram_gb") is not None:
        words += " and %g GB" % use["used_ram_gb"]
    if use["used_cpu_cores"] < 0.5 and run_sizes.by_daemon(j.get("resume_cmd") or j.get("label") or "", run_sizes.AWAY):
        words += " (a daemon that ran before isn't counted)"      # (else a build at full speed seems to do nothing)
    return words


def _use_json(j):
    """asked and used for `loadcap status --json` (a value that isn't measured: null), or {} for a job without a local lease."""
    use = j.get("use")
    return {which: {k: use.get("%s_%s" % (which, k)) for k in ("cpu_cores", "ram_gb")} for which in ("asked", "used")} if use else {}


def _since(j, state, lease):
    """When a running or queued job entered that state, as in `loadcap top`, or None."""
    if state == "running":
        at = max(j["started_at"], j.get("running_since") or 0) if j.get("started_at") else None
    elif state == "queued":
        at = lease.get("waiting_since") or lease.get("created_at") or j.get("created_at")
    else:
        at = None
    return status_json.utc(at)


def _status_json():
    try:
        st = api("GET", "/state")
        if not isinstance(st, dict) or not isinstance(st.get("jobs"), list):
            raise ValueError("what answers at %s is not loadcap" % service.url())
    except (OSError, http.client.HTTPException, ValueError) as e:       # (ValueError: no JSON)
        if isinstance(e, OSError) and sandbox_status.applies(e):
            return sandbox_status.show(as_json=True)
        return status_json.no_answer(connection_error_text(e))
    waiting = {l["job_id"]: l for l in st.get("leases") or [] if l.get("status") == "queued" and l.get("job_id")}
    return status_json.answer([
        (j["id"], run_wait.plain(j["label"], 200), state, position,
         reason or run_wait.plain(j.get("reason") or "", 200) or "; ".join(run_limits.not_held(j)) or None,
         dict(_use_json(j), cwd=j.get("cwd"), max_cpu=j.get("max_cpu"), max_ram=j.get("max_ram"), unwaited=j.get("unwaited"),
              since=_since(j, state, waiting.get(j["id"]) or {}),
              **({"paused": j["paused"]} if j.get("paused") else {})))
        for j, state, position, reason in _active_jobs(st)], ended=_ended_json(st["jobs"]))


def _ended_json(jobs):
    """The newest that ended, for a tool that started one: its exit code alone can't tell a build that failed from one that never started."""
    ended = sorted((j for j in jobs if j["state"] == "finished"), key=lambda j: j.get("ended_at") or j.get("updated_at") or 0, reverse=True)
    return [{"id": j["id"], "label": run_wait.plain(j["label"], 200), "cwd": j.get("cwd"), "result": j.get("end_reason"),
             # (unknown: its `loadcap run` was killed before anybody heard of a start, which is no proof that there was none)
             "started": None if j.get("waiter_pid") is None or j.get("end_reason") == "unknown" and job_words.never_started(j)
             else not job_words.never_started(j),
             "reason": run_wait.plain(j.get("reason") or "", 200) or None, "ended_at": status_json.utc(j.get("ended_at"))} for j in ended[:status_json.ENDED]]


FANS = {"ok": "jobs aren't slowed for it", "over": "the fans are over it, so jobs are slowed and new ones wait",
        "cooling": "the fans are under it again, and the jobs get faster step by step",
        "no_readings": "no fan readings, so it does nothing"}


def _fan_line(st):
    """The fan limit and what it does now."""
    heat, name = st.get("heat") or {}, (st.get("settings") or {}).get("fan_limit")
    rpm, status = heat.get("limit_rpm"), heat.get("status")
    if not rpm and status in (None, "ok"):
        return "Fan limit: off"
    if status == "ok" and not (st.get("mac") or {}).get("fans"):
        status = "no_readings"
    return "Fan limit: %s. Now: %s%s" % (
        "off" if not rpm else "%s (%s RPM)" % (name, rpm) if name in ("quiet", "balanced") else "%s RPM" % rpm,
        FANS.get(status) or run_wait.plain(status), " (%s)" % run_wait.plain(heat["action"], 200) if heat.get("action") and status != "ok" else "")


def _about(j, state, position, reason, st):
    """What `loadcap status` says about a job behind its label."""
    gone, paused = bool(j.get("exited")), j.get("paused")
    out = [job_words.after_stop(j) or (gone and "exited"), run_wait.unwaited(j.get("unwaited"), j["id"]),
           run_wait.paused(paused, j["id"], time.time()) if paused else j.get("frozen") and "frozen",      # (paused: it keeps what it asked for)
           j.get("throttle") and job_words.slowed(j, st)]
    if not gone and (not paused or (j.get("use") or {}).get("over_ram_gb")):
        out.append(_use_words(j, (st.get("mac") or {}).get("ram_total_gb")))
    if j.get("reason") not in (None, "", "user") and not paused and not (state == "paused" and reason):      # (already said)
        out.append(run_wait.held_by(j["reason"]))
    out += [run_limits.words_of(j), position and "number %s in the queue" % position, reason]
    if reason and state == "queued":
        out.append(run_wait.ends(reason))
        out += [run_wait.needs(dict(l, reason=reason)) for l in st.get("leases") or [] if l.get("job_id") == j["id"]]
    slots = next((l["slots"] for l in st.get("leases") or [] if l.get("job_id") == j["id"] and l.get("status") == "granted" and l.get("slots")), None)
    if slots and not paused:
        out.append("holds %s" % slots_cmd.held(slots))
    return [x for x in out if x]


def cmd_status(args):
    if getattr(args, "line", False):
        from . import status_line       # (usually __main__.py has already gone there)
        return status_line.main()
    if getattr(args, "json", False):
        return _status_json()
    try:
        st = api("GET", "/state")
    except OSError as e:
        if not sandbox_status.applies(e):
            raise
        return sandbox_status.show()
    mac = st.get("mac") or {}
    fans = mac.get("fans") or []
    fan_str = ", ".join("%s RPM" % f["rpm"] for f in fans) if fans else "n/a"
    print("Machine: CPU %s%% (%s cores) | RAM %s/%s GB free | Swap %s MB | Fans: %s%s" % (
        mac.get("cpu_pct", "?"), mac.get("cores", "?"), mac.get("ram_available_gb", "?"),
        mac.get("ram_total_gb", "?"), mac.get("swap_used_mb", "?"), fan_str, limits_cmd.free(st)))
    if run_wait.disk_full(st):
        print("Disk full: " + run_wait.disk_full(st))
    locked = (st.get("server") or {}).get("database_locked")
    if locked:
        print("Locked: " + run_wait.locked(locked, service.locked_by()))
    version = (st.get("server") or {}).get("version")
    if version and version != __version__ and not os.environ.get("LOADCAP_URL"):        # (that one may be on another computer)
        from . import check
        print("Version: " + check.other_version(version))
    for line in limits_cmd.live_lines(st):
        print(line)
    heat = st.get("heat") or {}
    if heat.get("limit_rpm") or heat.get("level") or heat.get("status") not in (None, "ok"):       # (also: it still holds jobs, though it is off)
        print(_fan_line(st))
    if limits_cmd.by_rule(st):
        print(limits_cmd.by_rule(st))
    if (st.get("guard") or {}).get("status") == "tripped":
        print("Memory guard active: " + ", ".join(run_wait.guard_words(st["guard"])))
    from . import report, top
    active = _active_jobs(st)
    where = top.apart([a[0] for a in active])
    print("Active jobs (%d):" % len(active) if active else "Active jobs: none")
    for j, state, position, reason in active:
        about = _about(j, state, position, reason, st)
        pid = "-" if j.get("exited") else str(j.get("pid") or "-")      # (an exited job's last pid may belong to someone else now)
        jid, shown = run_wait.plain(j["id"]), run_wait.plain(job_words.shown(j, state))
        print("  %s  %-14s  pid=%-6s  %s%s%s" % (jid, shown, pid, run_wait.plain(j["label"], 200),
                                                 where[j["id"]], " [%s]" % ", ".join(about) if about else ""))
    for line in run_nested.status_lines(st):
        print(line)
    if active or st.get("leases"):
        n = job_words.counts(st["jobs"], st.get("leases") or [])
        if any(n.values()):
            print("Jobs: " + job_words.count_line(n))
    for tip in sorted({run_wait.disk_tip(reason) for _, _, _, reason in active} - {None}):
        print("Disk: " + tip)
    for line in run_max_wait.status_lines(st):
        print(line)
    week = report.last_days(api, st)
    if week:
        print(week)
    elif not active and not st.get("jobs_left_out") and all(map(report.of_doctor, st.get("jobs") or [])):
        print(report.NO_JOB)
    return 0


def cmd_top(args):
    from . import top
    return top.main(args, api, _active_jobs, connection_error_text)


def cmd_report(args):
    from . import report
    return report.main(args, api)


def cmd_overlaps(args):
    from . import overlaps
    return overlaps.main(args)


class UsageError(Exception):
    """A bad argument: printed as `loadcap <cmd>: <message>`, exit code 2."""


def cmd_cap(args):
    try:
        pct = None if args.value is None else limits_cmd.percent(args.value)
    except argparse.ArgumentTypeError as e:
        raise UsageError("cap: %s" % e)
    if args.jobs_only and pct is None:
        raise UsageError("cap: --jobs-only: say how much, for example loadcap cap 50 --jobs-only")
    return limits_cmd.cap(args, api, pct)


def _fan_set(settings):
    """What `loadcap fan` takes for the limit in these settings."""
    return "%d" % settings["fan_max_rpm"] if settings["fan_limit"] == "custom" else settings["fan_limit"]


def cmd_fan(args):
    val = (args.value or "").strip().lower()
    patch = {"fan_limit": "full" if val == "off" else val}
    if val not in ("", "quiet", "balanced", "full", "off"):
        try:
            rpm = int(val[:-3].strip() if val.endswith("rpm") else val)
        except ValueError:
            rpm = 0
        if not 1500 <= rpm <= 7000:         # (as in core/settings_table.py, which would answer with the name of the setting)
            raise UsageError("fan: expected quiet, balanced, full or a speed from 1500 to 7000 RPM (got %r)" % args.value)
        patch = {"fan_limit": "custom", "fan_max_rpm": rpm}
    if val:
        before = _fan_set(api("GET", "/state")["settings"])
        api("PUT", "/settings", patch)
    st = api("GET", "/state")
    print(_fan_line(st))
    if val not in ("full", "off") and not (st.get("mac") or {}).get("fans"):
        print("A fan limit needs fan readings, and there are none now. Without them, this makes it quieter: loadcap cap 30 --jobs-only")
        if sys.platform.startswith("linux"):
            print("Many desktop boards need a driver first. `sudo sensors-detect` from lm-sensors can help find it.")
    if val and before != _fan_set(st["settings"]):
        print(run_limits.NO_UNDO if (st.get("limits") or {}).get("locked") else "Undo: loadcap fan " + before)
    return 0


def cmd_job_action(action, jids, as_json=False):
    ids = list(dict.fromkeys([jids] if isinstance(jids, str) else jids))
    if as_json and len(ids) > 1:
        raise UsageError("%s: --json takes one job id" % action)
    failed = []

    def each(do, jobs):
        done = []
        for jid in jobs:
            try:
                done.append(do(jid))
            except (urllib.error.HTTPError, ValueError) as e:       # (this job only: the others are done all the same)
                print("loadcap: %s" % connection_error_text(e), file=sys.stderr)
                failed.append(jid)
        return done

    def act(jid):
        print(json.dumps(api("POST", "/jobs/%s/%s" % (jid, action), {}), indent=2) if as_json else job_words.act(api, action, jid))
    try:
        # (all ids first: once one job has ended, a beginning that fitted two of them would mean the other)
        each(act, dict.fromkeys(each(lambda jid: job_words.full_job_id(api, jid), ids)))
    except urllib.error.URLError as e:
        print("loadcap: %s" % connection_error_text(e), file=sys.stderr)
        return 1
    return 1 if failed else 0


def cmd_job_all(action, as_json=False):
    try:
        ans = api("POST", "/%s-all" % action, {})
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as e:
        print("loadcap: %s" % connection_error_text(e), file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(ans, indent=2))
        return 0
    jobs = ans.get("jobs", 0)
    print("%s requested for %s" % (action, job_words.count(jobs, "job")) if jobs else "no job to %s" % action)
    direct = ans.get("direct", 0)
    if direct:
        print("%s running without the queue: not %sd" % (job_words.count(direct, "job"), action))
    return 0


def cmd_priority(args):
    text, code = job_words.priority(api, job_words.full_job_id(api, args.job_id), args.priority)
    print(text, file=sys.stderr if code else sys.stdout)
    return code


# ------------------------------------------------------------------------------------------------ run
class _Extras(object):
    """sys.stderr of `loadcap run`: what loadcap says is an extra. If it can't be written (a log on a full disk, a pipe that nobody
    reads any more), the command runs all the same and keeps its exit code."""

    def __init__(self, stream):
        self._stream = stream           # (None: it was closed from the start)

    def write(self, text):
        try:
            return self._stream.write(text)
        except (OSError, ValueError, AttributeError):
            return len(text)

    def flush(self):                    # (Python calls it at the end too: an error there would be exit code 120)
        try:
            self._stream.flush()
        except (OSError, ValueError, AttributeError):
            pass

    def __getattr__(self, name):
        return getattr(self._stream, name)


def cmd_run(args):
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        print("loadcap run: missing command after --, for example: loadcap run -- npm run build", file=sys.stderr)
        return 2
    if cmd[0] == "cd":          # (macOS has a program of that name: it succeeds, and `&& npm run build` would run where it shouldn't, unqueued)
        raise UsageError("run: cd belongs in front, as it can't change the folder for what follows: cd %s && loadcap run -- <command>" % (
            system.command_line(cmd[1:]) or "<folder>"))
    for what, size, most, words in (("ram", args.ram, args.max_ram, run_wait.memory), ("cpu", args.cpu, args.max_cpu, "{:g}".format)):
        if most and size and size > most:
            raise UsageError("run: --%s %s asks for more than --max-%s %s lets the command use" % (what, words(size), what, words(most)))
    for locked in (run_memory.past_lock("--max-ram", args.max_ram, run_memory.KEY, "GB", args.ram),
                   run_memory.past_lock("--max-cpu", args.max_cpu, run_memory.CPU_KEY, "cores", args.cpu),
                   run_max_time.past_lock(args.max_time)):
        if locked:
            raise UsageError("run: " + locked)
    from . import run_cmd
    run = run_cmd.Run(args, cmd, api)
    if len(run.limit.slots) > slots_cmd.MOST:
        raise UsageError("run: at most %d different --slot" % slots_cmd.MOST)
    code = run.main()
    if run.memory.rc == -signal.SIGINT:
        raise KeyboardInterrupt
    return code


def cmd_sizes(args):
    if args.action == "forget":
        print("forgot the learned sizes of %d command(s)" % api("DELETE", "/sizes")["forgotten"])
        return 0
    if args.action in ("on", "off"):
        api("PUT", "/settings", {"learn_sizes": args.action == "on"})
        if args.action == "on" and not args.json:
            print("learning is on: `loadcap run` without --cpu/--ram asks for what the command used before")
    from . import top
    st = api("GET", "/sizes")
    folders = top.folders([{"id": i, "cwd": s.get("cwd")} for i, s in enumerate(st["sizes"])])
    rows = [dict({k: v for k, v in s.items() if k != "cwd"}, folder=folders[i],         # (as much of the folder as `loadcap top` shows)
                 label=run_wait.plain(s["label"], 200) if s.get("label") else None) for i, s in enumerate(st["sizes"])]
    if args.json:
        print(json.dumps({"schema": 1, "on": st["on"], "sizes": rows}, indent=2))
        return 0
    if not st["on"]:
        print("learning is off: `loadcap run` without --cpu/--ram asks for the usual size of a well-known command, or 2 cores and 2 GB "
              "(`loadcap sizes on` turns it on)")
    elif not st["sizes"]:
        print("nothing learned yet")
    else:
        shown, before = [], None
        for s in rows:
            # (a test command is remembered twice: as it is, and for the same with another filter. Both were written just now)
            same = dict(s, updated_at=None, similar=None)
            if before == same and abs(shown[-1]["updated_at"] - s["updated_at"]) < 1:
                before, shown[-1] = None, dict(s, similar=bool(s.get("similar") and shown[-1].get("similar")))
            else:
                before = same
                shown.append(s)
        for s in shown:
            print("%-12s %3g %-5s  %5g GB  %-16s %s%s  (%d run%s, last %s ago%s)" % (
                s["name"] or "?", s["cpu_cores"], "core" if s["cpu_cores"] == 1 else "cores", s["ram_gb"], s["folder"] or "-",
                run_wait.plain(s["label"], 60) or "-", ", with any filter" if s.get("similar") else "", s["runs"], "" if s["runs"] == 1 else "s",
                run_wait.ago(time.time() - s["updated_at"]), ", in an agent's sandbox" if s.get("sandbox") else ""))
    return 0


# ------------------------------------------------------------------------------------------ keep awake
def _awake_state():
    return os.path.join(service.home(), "run", "awake.json")


def _holder():
    """What keep_awake wrote down, if that holder still runs, else {}."""
    try:
        with open(_awake_state()) as f:
            st = json.load(f)
        return st if _holds(st) else {}
    except Exception:
        return {}


def _holds(st):
    """Is that process still the holder, and not another program that has got its number?"""
    try:
        import psutil
        return st.get("cmd", "caffeinate") in " ".join(psutil.Process(int(st["pid"])).cmdline())
    except Exception:
        return False


def _end_holder(st):
    """-> False: it still holds, and may not be ended from here"""
    if _holds(st):
        try:
            os.kill(int(st["pid"]), signal.SIGTERM)
        except PermissionError:
            return not _holds(st)       # (Windows says this of one that has just ended, too)
        except OSError:
            pass
    return True


def _inhibitor(seconds=None, pid=None):
    """The command that keeps the machine awake: caffeinate on macOS, systemd-inhibit on Linux, awake.py on Windows (only for a time)."""
    if system.WINDOWS:
        from . import awake
        return [sys.executable, "-I", "-S", "-X", "utf8", awake.__file__, str(seconds)]
    if os.path.exists("/usr/bin/caffeinate"):
        return ["/usr/bin/caffeinate", "-i"] + (["-w", str(pid)] if pid else ["-t", str(int(seconds))])
    if shutil.which("systemd-inhibit"):
        hold = ["sh", "-c", "while kill -0 %d 2>/dev/null; do sleep 5; done" % pid] if pid else ["sleep", str(int(seconds))]
        return ["systemd-inhibit", "--what=idle:sleep", "--who=loadcap", "--why=loadcap awake"] + hold
    return None


def _hold(argv, **kw):
    """Start the inhibitor. -> (process, the file with its error output). That is an unnamed temporary file, not a pipe: a holder
    that stays keeps it after loadcap has ended, so a later message can't block it or end it with SIGPIPE."""
    err = tempfile.TemporaryFile()
    try:
        if system.WINDOWS:
            return system.spawn_detached(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err), err
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err, **kw), err
    except OSError as e:
        err.close()
        raise RuntimeError("the machine is not kept awake: %s" % e)


def _awake_failed(holder, err):
    """Why the inhibitor has ended at once, or None. systemd-inhibit can be refused: over SSH it wants an administrator's
    password by default. (An exit code of 0 is no error: a very short hold may simply be over already.)"""
    with err:
        try:
            if system.WINDOWS:          # (awake.py says when it holds)
                with holder.stdout as said:
                    if said.readline():
                        return None
            rc = holder.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            return None
        except KeyboardInterrupt:
            holder.terminate()          # no hold is recorded for it, so none is left running unnamed
            raise
        if not rc:
            return None
        err.seek(0)
        name = os.path.basename(holder.args[0])
        return err.read(8192).decode("utf-8", "replace").strip() or (
            "%s was ended by signal %d" % (name, -rc) if rc < 0 else "%s exited with code %d" % (name, rc))


def keep_awake(minutes):
    """One shared holder; a longer request replaces it, a shorter one is a no-op. -> the older hold, when that one stays"""
    path, old, until = _awake_state(), _holder(), time.time() + minutes * 60.0
    if old and float(old.get("until", 0)) >= until - 5:
        return old
    argv = _inhibitor(seconds=max(1, minutes * 60))    # caffeinate takes 0 seconds as "no limit"
    if argv is None:
        raise RuntimeError("no way to keep this machine awake (needs caffeinate or systemd-inhibit)")
    # (nothing is written, and an older holder is not ended, until the new one is known to have started)
    p, err = _hold(argv, start_new_session=True)
    why = _awake_failed(p, err)
    if why:
        raise RuntimeError("the machine is not kept awake: %s" % why)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:         # (cmd: _holder() knows it by that. On Windows it is a Python, as many others are)
        cmd = next((a for a in argv if os.path.basename(a) == "awake.py"), os.path.basename(argv[0]))
        json.dump({"pid": p.pid, "until": until, "since": time.time(), "cmd": cmd}, f)
    os.replace(path + ".tmp", path)
    _end_holder(old)
    if getattr(p, "tied", False):
        print("loadcap awake: this may end earlier, together with the agent, CI job or `loadcap run` that it was started in", file=sys.stderr)


def _awake_beside(p):
    """Windows: this process itself keeps the machine awake until the command has ended. -> the exit code"""
    from . import awake
    try:
        awake.hold("loadcap awake")
    except OSError as e:
        print("loadcap awake: the machine is not kept awake: %s" % e, file=sys.stderr, flush=True)
    try:
        return system.exit_code(p.wait())
    except KeyboardInterrupt:           # (the command has got it too: whoever shares the console does)
        return system.exit_code(p.wait())


def cmd_awake(args):
    if system.refuse("awake"):
        raise UsageError("awake: " + system.refuse("awake"))
    cmd = args.cmd
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
        if not cmd:
            raise UsageError("awake: missing command after --")
    elif len(cmd) == 1:
        try:
            minutes = float(cmd[0])
        except ValueError:
            minutes = 0.0
        if 0 < minutes < float("inf"):
            raise UsageError("awake: to keep the machine awake for %s minutes: loadcap awake -m %s" % (cmd[0], cmd[0]))
    if cmd:
        try:
            line, program = system.popen_args(cmd) if system.WINDOWS else (cmd, None)       # (npm is npm.cmd there)
            p = subprocess.Popen(line, executable=program)
        except OSError as e:
            from .run_cmd import why_not_started
            print("loadcap awake: %s" % why_not_started(cmd, e), file=sys.stderr)
            return 127 if isinstance(e, FileNotFoundError) else 126
        if system.WINDOWS:
            return _awake_beside(p)
        argv = _inhibitor(pid=p.pid)
        held = _hold(argv) if argv else None
        try:
            try:
                return system.exit_code(p.wait(0.5))
            except subprocess.TimeoutExpired:
                pass
            why = _awake_failed(*held) if held else "needs caffeinate or systemd-inhibit"
            if why:
                print("loadcap awake: the machine is not kept awake: %s" % why, file=sys.stderr, flush=True)
            return system.exit_code(p.wait())
        except KeyboardInterrupt:
            p.send_signal(signal.SIGINT)
            return system.exit_code(p.wait())
    if args.off:
        holder = _holder()
        if not _end_holder(holder):
            print("loadcap awake: the computer is still kept awake: that was started as administrator, and only an administrator can end it",
                  file=sys.stderr)
            return 1
        try:
            os.remove(_awake_state())
        except OSError:
            pass
        print("keep-awake released" if holder else "keep-awake was off already")
        return 0
    if args.status:
        left = max(0.0, float(_holder().get("until", 0)) - time.time())
        print("keep-awake: %s" % ("%.0f min left" % (left / 60) if left else "off"))
        return 0
    hold = keep_awake(args.minutes)
    if hold:
        left = float(hold["until"]) - time.time()
        # Use the same five-second tolerance as keep_awake for repeated requests.
        if left > args.minutes * 60 + 5:
            print("already kept awake for longer: %.0f min left (loadcap awake --off ends that)" % (left / 60))
            return 0
    print("kept awake for %g min (the display may still sleep; closing a laptop lid still sleeps it%s)" % (
        args.minutes, ", and on battery Windows may sleep all the same" if system.WINDOWS else ""))
    return 0


# ------------------------------------------------------------------------------------------ leftovers
def _open_jobs():
    """loadcap's jobs that are not over, if a coordinator runs. (It is not needed, and not started for this.)"""
    try:
        if not service.healthy(timeout=1):
            return []
        return [j for j in (api("GET", "/state", timeout=3).get("jobs") or []) if j.get("state") != "finished"]
    except (OSError, http.client.HTTPException, ValueError):
        return []


def _job_pids():
    """The processes of loadcap's running jobs."""
    pids = {j[k] for j in _open_jobs() for k in ("pid", "launch_pgid") if j.get(k)}
    return pids | {m for p in pids for m in system.group_members(p) or ()} if system.WINDOWS else pids      # (all of a job, also those whose parent can't be told)


def cmd_disk(args):
    from . import disk_cmd
    return disk_cmd.main(args, api)


def cmd_leftovers(args):
    if system.refuse("leftovers"):
        raise UsageError("leftovers: " + system.refuse("leftovers"))
    if args.yes and args.stop is None:
        raise UsageError("leftovers: --yes goes with --stop")
    from . import leftovers
    return leftovers.main(args, _job_pids, lambda: [j for j in _open_jobs() if j.get("unwaited")])


# -------------------------------------------------------------------------------- service and install
def cmd_mcp(_args):
    from . import mcp_server
    return mcp_server.main()


def cmd_hook(args):
    """For the agents whose hook file calls loadcap; Codex, Claude Code and Gemini CLI start theirs themselves."""
    if system.refuse("hook_command"):
        raise UsageError("hook: " + system.refuse("hook_command"))
    other_agents = shims.other_agents()
    if args.file or args.write:
        if args.write:
            return other_agents.write(args.agent)
        sys.stdout.write(other_agents.text(args.agent))
        return 0
    if sys.stdin is not None and sys.stdin.isatty():
        raise UsageError("hook %s: %s starts this by itself. To set it up: loadcap hook %s --write" % ((args.agent,) * 3))
    return other_agents.main(args.agent)


def cmd_serve(_args):
    from . import server
    server.main()
    return 0


def cmd_start(_args):
    return 0 if service.start(wait=30) else 1


def cmd_shutdown(_args):
    return 0 if service.stay_off() else 1


def cmd_install(args):
    from . import install
    return 0 if install.install(load=not args.no_load, helpers=not args.no_helpers) else 1


def cmd_uninstall(args):
    from . import install
    holder = _holder()
    if holder and _end_holder(holder):
        print("keep-awake released")
    ok = install.uninstall(purge=args.purge)
    from . import init_asks, report
    if ok and init_asks.person_reads():
        print("If loadcap wasn't for you, the reason helps: %s (public)" % report.TELL)
    return 0 if ok else 1


def cmd_doctor(args):
    from . import doctor
    return doctor.run(quick=args.quick, as_json=args.json)


def _status_line(backup):
    from . import agent_hooks, claude_line
    try:
        claude_line.add(backup=backup)
    except agent_hooks.HookFileError as e:
        print("claude: status line not changed: %s" % e, file=sys.stderr)
        return 1
    return 0


def cmd_agents(args):
    from . import agent_hooks, agents, claude_line
    if args.action == "show":
        print(agents.block())
        return 0
    names = [n for n in agents.TARGETS if args.all or getattr(args, n)]
    if args.status_line and "claude" not in names:
        raise UsageError("agents: --status-line is for Claude Code: add --claude")
    if not names and not args.cursor:
        print("pick at least one: --codex --claude --gemini --cursor DIR, or --all", file=sys.stderr)
        found = agents.detected()
        print("detected on this machine: %s" % (", ".join(found) or "none"), file=sys.stderr)
        if found:
            print("for %s: loadcap agents %s %s" % ("that one" if len(found) == 1 else "those", args.action,
                                                    " ".join("--" + n for n in found)), file=sys.stderr)
        return 2
    if args.action == "install":
        if _impossible(names, args.hooks):
            return 1
        agents.install(names, skill=not args.no_skill, cursor_dir=args.cursor)
        before = agents._raw(agent_hooks.hook_path("claude"))
        rc = _agent_hooks(names, "install") if args.hooks else 0
        # (one copy is enough: the hook's, of the file as it was)
        return _status_line(before == agents._raw(agent_hooks.hook_path("claude"))) or rc if args.status_line else rc
    if "claude" in names and (args.status_line or not args.hooks):
        claude_line.remove()
        if args.status_line and not args.hooks:     # only this one goes
            return 0
    if not args.hooks:          # with --hooks: only the hooks go, the rules stay
        agents.uninstall(names, cursor_dir=args.cursor)
    if args.all:
        for path in shims.other_agents().remove():
            print("removed %s (saved by `loadcap hook`)" % path)
    if not args.hooks:
        for line in filter(None, (shims.left(), args.all and shims.other_agents().left())):
            print(line)
    return _agent_hooks(names, "uninstall", quiet=not args.hooks)


ALLOW_DOC = "https://github.com/Ibrahem-al/loadcap/blob/main/docs/agent-integration.md#a-rule-that-keeps-a-command-out"


def _agent_hooks(names, action, quiet=False, asked=False):
    """asked: after the question of `loadcap init`, which has named the files, and whose check at the end says what is left to do."""
    from . import agent_hooks, init_asks
    rc, done = 0, []
    for n in names:
        if n not in agent_hooks.AGENTS:
            if not quiet:
                print("%s: the hook is part of loadcap's Gemini CLI extension, which has the rules too (use one or the other):\n"
                      "  gemini extensions %s" % (n, "install https://github.com/Ibrahem-al/loadcap" if action == "install"
                                                  else "uninstall loadcap"))
            continue
        try:
            if action == "install":
                agent_hooks.install(n, say=init_asks.after_yes if asked else print)
                done.append(n)
            else:
                agent_hooks.uninstall(n, quiet=quiet)
        except agent_hooks.HookFileError as e:
            print("%s: hook not changed: %s" % (n, e), file=sys.stderr)
            rc = 1
    if "claude" in done:        # (seen with 2.1.358: its second answer writes the rule Bash(.../loadcap run *))
        print("claude: when it asks about a command behind `loadcap run --`, don't choose \"don't ask again for: loadcap run *\":\n"
              "  that allows every command. What to allow instead: %s" % ALLOW_DOC)
    if asked and service.has_service():
        return rc
    if "codex" in done and not asked:
        from . import check
        trust = check.codex_trust_now()
        if trust == "off":
            print("codex: the hook is switched off in Codex (/hooks, or [features] in its config.toml)")
        elif trust != "trusted":        # (a hook that has not changed is still trusted)
            print("codex: the next time you start Codex it asks to review the hook: choose \"Review hooks\", open PreToolUse\n"
                  "  and press t on the hook whose command names loadcap (also under /hooks, or in the desktop app: Settings > Hooks).\n"
                  "  Until then Codex skips it.")
    if "codex" in done and system.WINDOWS:
        print("codex: in the sandbox that Codex sets up as its default (\"elevated\"), commands without network access can't reach the queue.\n"
              "  `loadcap doctor` says whether that is so here: %s" % service.SANDBOX_DOC)
    elif "codex" in done:
        print("codex: in Codex's default sandbox, commands queue only while the coordinator runs: loadcap start (after an upgrade, first\n"
              "  loadcap shutdown)")
    if "claude" in done and not asked:
        print("claude: the hook works in new sessions; /hooks lists it")
    return rc


def _impossible(names, hooks):
    """Says so when the rules or the hook can't be added to one of the files. Asked before anything is written: half a
    setup would be hard to repair."""
    from . import agent_hooks, agents
    stuck = [agents.obstacle(n) for n in names]
    if hooks:
        stuck += [agent_hooks.obstacle(n) for n in names if n in agent_hooks.AGENTS]
    stuck = [why for why in stuck if why]
    if stuck:
        print("The agents were not set up, and none of their files was changed: %s.\nRepair that, then run: "
              "loadcap agents install %s%s" % ("; ".join(stuck), " ".join("--" + n for n in names), " --hooks" if hooks else ""),
              file=sys.stderr)
    return bool(stuck)


def cmd_init(args):
    from . import agent_hooks, agents, claude_line, install
    if args.hooks and not args.agents:
        raise UsageError("init: --hooks needs --agents, for example: loadcap init --agents codex,claude --hooks")
    names, hooks = [], args.hooks
    if args.agents:
        names = [n.strip() for n in args.agents.split(",") if n.strip()]
        if names == ["all"]:
            names = list(agents.TARGETS)
        bad = [n for n in names if n not in agents.TARGETS]
        if bad:
            message = "init: unknown agent(s): %s (choose from %s)" % (", ".join(bad), ", ".join(agents.TARGETS))
            hook_agents = [name for name in dict.fromkeys(bad) if name in HOOK_AGENTS]
            if hook_agents:
                refusal = system.refuse("hook_command")
                if refusal:
                    message += "\n" + refusal
                else:
                    for name in hook_agents:
                        message += f"\n{name} has a command of its own: loadcap hook {name} --write"
            raise UsageError(message)
    t0 = time.time()
    print("loadcap %s: setting up (no root needed)\n" % __version__)
    ok = install.install(load=not args.no_load, helpers=not args.no_helpers)
    agent_hooks.renew()
    claude_line.renew()
    print("")
    from . import init_asks
    found = init_asks.new_agents()
    if args.agents:
        if _impossible(names, hooks):
            return 1
    elif ok and not args.no_load:
        asked = time.time()
        names = init_asks.ask()
        hooks, t0 = bool(names), t0 + time.time() - asked       # (the time to think is not ours)
    if names:
        said_yes = not args.agents
        shows = said_yes and init_asks.shows_line(names)        # (asked before the hook is in the same file)
        agents.install(names, say=init_asks.after_yes if said_yes else print)
        if hooks and _agent_hooks(names, "install", asked=said_yes):
            print("\nThe agents' hook is not set up: see above. loadcap itself is.", file=sys.stderr)
            return 1
        if shows:
            claude_line.add(say=init_asks.after_yes, backup=False)
        if said_yes:
            print("%s: set up" % init_asks.called(names))
    elif ok and (found or not agents.detected()):       # (else all that are here have it)
        with_hook = not found or {"codex", "claude"} & set(found)
        print("Not set up for loadcap yet: %s. This adds a short block of rules%s (a file that is there is backed up first):" % (
            init_asks.called(found) or "your agents", ", and a hook that queues the commands an agent forgets" if with_hook else ""))
        print("  loadcap agents install %s%s" % (" ".join("--" + n for n in found) or "--codex --claude", " --hooks" if with_hook else ""))
        print("Cursor (per project): loadcap agents install --cursor .")
    if args.no_load:
        print("\nNot restarted (--no-load): it is running already." if service.healthy() else
              "\nNot started (--no-load). Start it with: loadcap start")
        return 0 if ok else 1
    if not ok:
        sys.stdout.flush()          # (so that "above" is above when both go to one pipe)
        print("\nSetup is not finished: see above, then run `loadcap init` again. Until then `loadcap run` runs "
              "commands directly.", file=sys.stderr)
        return 1
    from . import check
    print("\nDoes it work? (`loadcap doctor` shows this again, and more)")
    check.show()
    print("\nDashboard: %s   (jobs are listed there, and in `loadcap status`)" % service.url())
    print("Try it with a build or test of your own: loadcap run -- npm run build")
    print("Done in %.1f s." % (time.time() - t0))
    if install.new_terminal():
        print(install.new_terminal())
    return 0


# ----------------------------------------------------------------------------------------------- main
def _parse_memory_gb(text):
    """4, 4G and 4GB are GB; 512M and 512MB are MB. ValueError for anything else."""
    m = re.fullmatch(r"(.*?)\s*(gb?|mb?)?", text.strip().lower(), re.S)
    value = float(m.group(1)) / (1024 if (m.group(2) or "g")[0] == "m" else 1)
    if not 0 <= value < math.inf:
        raise ValueError("not finite non-negative")
    return value


def _parse_disk_gb(text):
    size = text.strip().lower()
    if size.endswith(("t", "tb")):
        return float(size.removesuffix("b")[:-1]) * 1024
    return _parse_memory_gb(text)


def _parse_minutes(text):
    """For awake and --est, a plain number is minutes, just as with an explicit m."""
    m = re.fullmatch(r"(?:([0-9]+)h)?(?:([0-9]+)m)?", text) if text else None
    if m and any(m.groups()):
        h, mins = (float(g or 0) for g in m.groups())
        return h * 60 + mins
    if text.endswith("h"):
        return float(text[:-1]) * 60
    return float(text.removesuffix("m"))


def _number(expected, parse=float, zero=True):
    """An argparse type: a finite number from 0 on, or above 0. expected: what is said about anything else."""
    def of(text):
        try:
            value = parse(text)
        except ValueError:
            value = -1.0
        if not 0 <= value < math.inf or not (value or zero):
            raise argparse.ArgumentTypeError("%s (got %s)" % (expected, text))
        return value
    return of


_seconds = _number("expected a number of seconds above 0", zero=False)


def _amount(option):
    return _number("expected a number of cores for %s, for example 4" % option)


# A plain number is minutes, as for awake. (For --max-time and --max-wait it is seconds.)
_minutes = _number("expected a time for --est, for example 90, 90m, 1.5h or 1h30m", _parse_minutes)


def _cores(text):
    return run_workers.AllCores() if text.lower() == "all" else _number("expected a number of cores for --cpu, for example 4, or all")(text)


def _gigabytes(option):
    return _number("expected a number of GB for %s, for example 4 or 512M" % option, _parse_memory_gb)


def _max_cpu(text):
    cores = _amount("--max-cpu")(text)
    if 0 < cores < run_limits.LEAST:
        raise argparse.ArgumentTypeError("expected at least %g cores, or 0 for no limit (got %s)" % (run_limits.LEAST, text))
    return cores


def _report_days(text):
    from .report import MOST_DAYS
    try:
        days = int(text)
    except ValueError:
        days = 0
    if not 1 <= days <= MOST_DAYS:
        raise argparse.ArgumentTypeError("expected a number of days from 1 to %d (got %s)" % (MOST_DAYS, text))
    return days


def _priority(text):
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value not in (1, 2, 3):
        raise argparse.ArgumentTypeError("expected 1 (first), 2 (normal) or 3 (background) (got %s)" % text)
    return value


NEED_A_JOB = ("pause", "resume", "stop", "cancel", "stop-after-save", "priority")


def _job_id(text):
    if not run_limits.JOB.match(text.strip()):
        raise argparse.ArgumentTypeError("expected the id of a job, as `loadcap status` shows it (got %r)" % text)
    return text.strip()


HOOK_AGENTS = ("antigravity", "cline", "copilot", "crush", "cursor", "kilo", "opencode", "pi", "qwen")
HOOK_ELSEWHERE = {
    "claude": "loadcap agents install --claude --hooks",
    "codex": "loadcap agents install --codex --hooks",
    "gemini": "gemini extensions install https://github.com/Ibrahem-al/loadcap",
}


def _hook_agent(text):
    name = text.strip().lower()
    if name in HOOK_ELSEWHERE:
        raise argparse.ArgumentTypeError("%s is not set up with `loadcap hook`. To set it up: %s" % (name, HOOK_ELSEWHERE[name]))
    return text


# `loadcap --help`: (heading, its commands); the others stand under "More", between the second and the third
GROUPS = [("Every day", ("run", "status", "top", "limits", "pause", "resume", "stop", "cancel", "doctor")),
          ("Set up", ("init", "agents", "hook", "shims", "start", "shutdown", "uninstall")),
          ("Started by programs", ("mcp", "serve"))]


def _help(p, words):
    """words: {command: what it does}, in the order of the parser."""
    named = {c for _, cs in GROUPS for c in cs}
    groups = GROUPS[:2] + [("More", [c for c in words if c not in named])] + GROUPS[2:]
    wide = max(len(c) for c in words)
    return "\n".join([p.format_usage(), p.description] + ["\n%s:\n%s" % (
        title, "\n".join("  %-*s  %s" % (wide, c, words[c]) for c in cs)) for title, cs in groups]
        + ["\nThe options of a command: loadcap <command> --help\n"])


class _Parser(argparse.ArgumentParser):
    def _get_option_tuples(self, option_string):
        """What an option may be short for. Python up to 3.11 ends with "ambiguous option" for two, even where it is the command's own:
        `loadcap run cmake --a=b` (--approx-cpu, --approx-ram)."""
        found = super()._get_option_tuples(option_string)
        return found if len(found) < 2 else []


def build_parser(only_run=False):
    """only_run: `loadcap run` stands in front of every command of an agent, which doesn't need the options of the other commands."""
    p = argparse.ArgumentParser(prog="loadcap", description="Share a local queue for builds and tests across "
                                "coding agents and terminals.")
    p.add_argument("--version", action="version", version="loadcap " + __version__)
    sub = p.add_subparsers(dest="sub", metavar="<command>", parser_class=_Parser)
    sub.required = True

    r = sub.add_parser("run", help="wait for CPU and RAM, then run a command",
                       usage="loadcap run [--cpu CORES] [--ram GB] [--max-cpu CORES] [--max-ram GB]\n"
                             "                   [--max-time TIME] [--slot NAME] [--max-wait TIME]\n"
                             "                   [--priority 1|2|3] [--label TEXT] [...] -- <command>",
                       description="Queue a command using estimated CPU and RAM. The command can exceed these "
                                   "estimates (--max-cpu and --max-ram are limits). If the coordinator is unavailable, the "
                                   "command runs directly. It does not start at all with --strict, --slot or --disk, or with a "
                                   "--max-cpu that only the coordinator can hold.",
                       epilog="0 means none. --cpu 0 and --ram 0 ask for nothing: leave them out to let loadcap choose. --max-cpu 0, "
                              "--max-ram 0, --max-time 0 and --max-wait 0 set no limit. --disk 0 needs no free space. "
                              "Example: loadcap run --cpu 2 --ram 4 -- npm run build")
    rare = r.add_argument_group("rarely needed")
    r.add_argument("--cpu", type=_cores, default=None, metavar="CORES",
                   help="estimated CPU cores, or all: no other job runs beside it, for a benchmark "
                        "(default: the project's .loadcap.json, else past runs, else usual for the command, else 2)")
    r.add_argument("--ram", type=_gigabytes("--ram"), default=None, metavar="GB",
                   help="estimated peak RAM in GB (default: as for --cpu)")
    r.add_argument("--max-cpu", type=_max_cpu, default=None, metavar="CORES",
                   help="hold the command and everything it started to this average CPU use, by pausing it for moments; exact only "
                        "where the system does it (Linux with systemd, Windows) (default: %s in config.json, "
                        "else none)" % run_limits.KEY)
    r.add_argument("--max-ram", type=_number("expected a number of GB, for example 4 or 512M, or 0 for no limit", _parse_memory_gb),
                   default=None, metavar="GB",
                   help="end the command and everything it started when they use more than this, with exit code %d "
                        "(default: %s in config.json, else none)" % (run_memory.EXIT, run_memory.KEY))
    # estimates (the agents' hook up to 0.5.0): a size learned from earlier runs is better, and they are cut to fit
    rare.add_argument("--approx-cpu", type=_amount("--approx-cpu"), default=None, help=argparse.SUPPRESS)
    rare.add_argument("--approx-ram", type=_gigabytes("--approx-ram"), default=None, metavar="GB",
                      help="like --ram, for a guess: past runs count more, and it is cut to what fits")
    rare.add_argument("--no-worker-limits", action="store_true",
                      help="don't tell cargo, go, cmake, pytest-xdist and others to start about --cpu workers "
                           "(always off: LOADCAP_WORKER_LIMITS=0)")
    run_max_time.add_option(r)
    slots_cmd.add_option(r)
    run_max_wait.add_options(r, rare)
    rare.add_argument("--gpu", action="store_true", help="the command uses the GPU: by default one such job at a time")
    rare.add_argument("--vram", type=_gigabytes("--vram"), default=0.0, metavar="GB", help="GPU memory it needs (only shown, nothing waits for it)")
    rare.add_argument("--disk", type=_number("expected disk space, for example 4, 512MB or 1TB", _parse_disk_gb), default=None, metavar="GB",
                      help="wait until this much disk space is free on the volume of this folder, next to what running jobs asked "
                           "for. A check before the command starts, not a limit on what it writes. Can't be checked: exit code %d"
                           % run_max_wait.EX_NO_QUEUE)
    rare.add_argument("--est", type=_minutes, metavar="TIME",
                      help="how long it will take, for whoever looks at the queue (90 or 90m, 1.5h, 1h30m)")

    r.add_argument("--priority", type=_priority, default=2, metavar="1|2|3",
                   help="1 = someone is waiting, 2 = normal, 3 = background")
    r.add_argument("--label", default="", metavar="TEXT", help="what this is, shown on the dashboard")
    rare.add_argument("--name", default="", help="session name, when no session is given")
    rare.add_argument("--session", default="", help="existing session id (default: $LOADCAP_SESSION_ID)")
    rare.add_argument("--tab", default=None, help=argparse.SUPPRESS)
    rare.add_argument("-q", "--quiet", action="store_true", help="don't say which sizes were chosen, or why the job waits")
    r.add_argument("cmd", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    r.set_defaults(fn=cmd_run)
    p.commands = sub.choices
    if only_run:
        return p

    s = sub.add_parser("status", help="the machine, and the jobs that run and wait")
    how = s.add_mutually_exclusive_group()
    how.add_argument("--json", action="store_true", help="print the jobs and their places in the queue as JSON, for other tools")
    how.add_argument("--line", action="store_true", help="print one short line, for a status bar or a shell prompt")
    s.set_defaults(fn=cmd_status)

    tp = sub.add_parser("top", help="the same live, with keys to pause, stop and reorder",
                        description="Shows the machine, the running and the waiting jobs, live. Keys: arrows choose a job. p pauses or "
                                    "resumes one that runs. s stops a job (a training can go on later from its last save), c cancels it "
                                    "for good; both ask first. + raises its priority, - lowers it. q quits. "
                                    "Without a terminal it prints once.")
    tp.add_argument("--once", action="store_true", help="print it once, without colours, for agents and scripts")
    tp.set_defaults(fn=cmd_top)

    rp = sub.add_parser("report", help="the last days: did it help, long waits, bad ends",
                        description="Covers what was asked for through loadcap in the last 7 days (--days). What a command used comes from its "
                                    "remembered runs, which can be older.")
    rp.add_argument("--days", type=_report_days, default=7, metavar="N", help="how many days back, 1 to 60 (default 7)")
    form = rp.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true", help="print JSON, for scripts")
    form.add_argument("--share", action="store_true", help="only a few sums to show to others, without names, commands, folders and dates")
    rp.set_defaults(fn=cmd_report)

    ov = sub.add_parser("overlaps", help="before you use it: did your agents build at the same time?",
                        description="Reads the logs that Claude Code and Codex keep of their sessions on this computer, and says how often "
                                    "their builds and tests ran at the same time, and whether they fitted by the usual sizes. It needs no "
                                    "running loadcap, changes nothing and sends nothing.")
    ov.add_argument("--days", type=_report_days, default=7, metavar="N", help="how many days back, 1 to 60 (default 7)")
    ov.set_defaults(fn=cmd_overlaps)

    sz = sub.add_parser("sizes", help="sizes learned from earlier runs: show or forget them",
                        description="Sizes learned from earlier runs: show or forget them, switch learning off or on.")
    sz.add_argument("action", nargs="?", default="show", choices=("show", "forget", "off", "on"))
    sz.add_argument("--json", action="store_true", help="print what was learned as JSON, for other tools")
    sz.set_defaults(fn=cmd_sizes)

    slots_cmd.add_parser(sub, lambda a: slots_cmd.main(a, api))

    pr = sub.add_parser("project", help="what the commands of this project need (.loadcap.json)",
                        usage=project_file.USAGE,
                        description="check: is .loadcap.json right, and how do its numbers compare with what was measured here. init: "
                                    "write a first one from what was measured. trust: agree to its limits and \"never\". "
                                    "-- <command>: which sizes this command would get and where they are from; it is not run.")
    pr.add_argument("words", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    def cmd_project(a):
        code = project_file.main(api, a.words)
        if code is None:
            pr.print_help()
            raise SystemExit(0)
        return code

    pr.set_defaults(fn=cmd_project)

    c = sub.add_parser("cap", help="live CPU target: slow the jobs that run (10-95, or off)")
    c.add_argument("value", nargs="?", help="percent of the whole computer from 10 to 95, or off; without it: what is set, and what it does now")
    c.add_argument("--jobs-only", action="store_true", help=limits_cmd.JOBS_ONLY)
    c.set_defaults(fn=cmd_cap)

    limits_cmd.add_parser(sub, _parse_memory_gb, _parse_disk_gb, lambda *a: api(*a))

    f = sub.add_parser("fan", help="slow the jobs until the fans are quieter",
                       description="Slows the jobs until the fans are quieter. Needs fan readings.")
    f.add_argument("value", nargs="?", help="quiet, balanced, a speed in RPM (3000 or 3000rpm), or full for no limit; without it: what is set, and what it does now")
    f.set_defaults(fn=cmd_fan)

    for act, helptext, more in (("pause", "pause jobs", "Pauses one or more jobs. --all takes every job that runs or waits now, whoever started it; "
                                                          "one that is started later isn't paused."),
                                ("resume", "resume jobs", "Lets one or more jobs go on. --all takes every paused job, whoever paused it."),
                                ("stop", "end jobs; a training can go on later from its last save",
                                 "Ends one or more jobs and frees their memory. A training can go on later from its last save."),
                                ("cancel", "end jobs and drop them from the list",
                                 "Drops one or more jobs from the list, and stops each first if it still runs."),
                                ("stop-after-save", "stop trainings right after their next checkpoint", None)):
        sp = sub.add_parser(act, help=helptext, description=more)
        if act in ("pause", "resume"):
            target = sp.add_mutually_exclusive_group(required=True)
            target.add_argument("job_id", nargs="*", default=[], type=_job_id,
                                help="as `loadcap status` shows it; several are possible")
            target.add_argument("--all", action="store_true", help="every job in the queue")
            sp.add_argument("--json", action="store_true", help="print the coordinator's raw answer (one job, or --all)")
            sp.set_defaults(fn=lambda a, _act=act: cmd_job_all(_act, a.json) if a.all else cmd_job_action(_act, a.job_id, a.json))
        else:
            sp.add_argument("job_id", nargs="+", type=_job_id, help="as `loadcap status` shows it; several are possible")
            sp.add_argument("--json", action="store_true", help="print the coordinator's raw answer (one job)")
            sp.set_defaults(fn=lambda a, _act=act: cmd_job_action(_act, a.job_id, a.json))

    py = sub.add_parser("priority", help="who is next in the queue: 1 (first), 2 or 3 (last)",
                        description="Changes the priority of a job, and of the jobs started with the same --session. A running job keeps running.")
    py.add_argument("job_id", type=_job_id, help="as `loadcap status` shows it")
    py.add_argument("priority", type=_priority, help="1 (first), 2 (normal) or 3 (background)")
    py.set_defaults(fn=cmd_priority)

    dk = sub.add_parser("disk", help="free disk space, and the build folders that take most",
                        description="Shows the free space, and what takes most where loadcap jobs ran lately: worktrees, temporary "
                                    "copies and build folders (target, node_modules, .next, ...). It deletes nothing.")
    dk.add_argument("--seconds", type=_seconds, default=20.0, metavar="N", help="look for at most this long (default 20)")
    dk.add_argument("--json", action="store_true", help="print JSON, for scripts")
    dk.set_defaults(fn=cmd_disk)

    lo = sub.add_parser("leftovers", help="what coding agents left running, and end it",
                        description="Lists dev servers, headless browsers, test runs, type checkers, MCP servers and build helpers "
                                    "whose parent has ended, with the evidence, and test runs that something starts again. "
                                    "Listing changes nothing. It works without the coordinator.")
    lo.add_argument("--stop", nargs="*", metavar="ID", default=None,
                    help="end these; without an id, all that are certainly left over (never a \"maybe\"). Asks first")
    lo.add_argument("--yes", "-y", action="store_true", help="with --stop: don't ask")
    lo.add_argument("--json", action="store_true", help="print JSON, for scripts")
    lo.set_defaults(fn=cmd_leftovers)

    aw = sub.add_parser("awake", help="keep the computer from going to sleep by itself")
    aw.add_argument("--minutes", "-m", type=_number("expected a positive time such as 90, 90m, 1.5h or 1h30m", _parse_minutes, zero=False),
                    default=60.0, help="how long in minutes or hours, e.g. 90, 90m, 1.5h or 1h30m (default 60 minutes)")
    aw.add_argument("--off", action="store_true", help="release the hold now")
    aw.add_argument("--status", action="store_true", help="show minutes left")
    aw.add_argument("cmd", nargs=argparse.REMAINDER, help="optional: -- <command> keeps awake while it runs")
    aw.set_defaults(fn=cmd_awake)

    i = sub.add_parser("init", help="start loadcap at login, and set up your agents")
    i.add_argument("--agents", default="", help="comma list (codex,claude,gemini or all) to install rules for")
    i.add_argument("--hooks", action="store_true", help="with --agents: also install the Codex / Claude Code hook")
    i.add_argument("--no-load", action="store_true", help="set up the start at login (on Linux without turning it on), but don't start loadcap now")
    i.add_argument("--no-helpers", action="store_true", help="don't compile the macOS helpers")
    i.set_defaults(fn=cmd_init)

    ins = sub.add_parser("install", help="only the first part of init: folder, helpers, service",
                         description="Creates ~/.loadcap, builds the macOS helpers and installs the service.")
    ins.add_argument("--no-load", action="store_true", help="set up the start at login (on Linux without turning it on), but don't start loadcap now")
    ins.add_argument("--no-helpers", action="store_true", help="don't compile the macOS helpers")
    ins.set_defaults(fn=cmd_install)

    un = sub.add_parser("uninstall", help="remove the service; your data stays without --purge")
    un.add_argument("--purge", action="store_true", help="also delete the loadcap home folder")
    un.set_defaults(fn=cmd_uninstall)

    d = sub.add_parser("doctor", help="does everything work, and what is left to do",
                       description="Looks at the installation, tries each agent's hook, and shows with two tiny jobs that the queue "
                                   "works. Changes no settings. Exit code 1: something is left to do.")
    d.add_argument("--quick", action="store_true", help="without the two test jobs (for scripts and bug reports)")
    d.add_argument("--json", action="store_true", help="print JSON, for scripts")
    d.set_defaults(fn=cmd_doctor)

    ag = sub.add_parser("agents", help="rules and hooks for Codex, Claude Code, Gemini, Cursor")
    ag.add_argument("action", choices=("install", "uninstall", "show"))
    for n, what in (("codex", "~/.codex/AGENTS.md"), ("claude", "~/.claude/CLAUDE.md and the skill"),
                    ("gemini", "~/.gemini/GEMINI.md")):
        ag.add_argument("--" + n, action="store_true", help=what)
    ag.add_argument("--cursor", metavar="DIR", default=None, help="add or remove DIR/.cursor/rules/loadcap.mdc")
    ag.add_argument("--all", action="store_true", help="Codex, Claude Code and Gemini only (use --cursor DIR for Cursor)")
    ag.add_argument("--hooks", action="store_true",
                    help="install: also add the hook that wraps heavy commands (codex, claude); uninstall: remove only the hook")
    ag.add_argument("--status-line", action="store_true",
                    help="with --claude: also show the queue in Claude Code's status line, if there is none yet; uninstall: remove only that")
    ag.add_argument("--no-skill", action="store_true", help="with --claude: don't install the skill folder")
    ag.set_defaults(fn=cmd_agents)

    h = sub.add_parser("hook", help="the hook for other agents, such as Cline and opencode",
                       description="For other agents (Cline, opencode, ...): put heavy commands behind `loadcap run`. See docs/works-with.md")
    h.add_argument("agent", type=_hook_agent, choices=HOOK_AGENTS)
    what = h.add_mutually_exclusive_group()
    what.add_argument("--write", action="store_true", help="save the file that the agent needs in its place; never over another file")
    what.add_argument("--file", action="store_true", help="print that file; installs nothing")
    h.set_defaults(fn=cmd_hook)

    shims.add_parser(sub)

    sub.add_parser("mcp", help="MCP server with tools for agents (stdio)").set_defaults(fn=cmd_mcp)
    sub.add_parser("start", help="start loadcap now, without a service").set_defaults(fn=cmd_start)
    sub.add_parser("shutdown", help="stop loadcap; the next `loadcap run` starts it again").set_defaults(fn=cmd_shutdown)
    sub.add_parser("serve", help="the coordinator itself, in the foreground").set_defaults(fn=cmd_serve)
    for a in sub._get_subactions():
        c = sub.choices[a.dest]
        c.description = c.description or a.help[0].upper() + a.help[1:] + "."
    p.format_help = lambda: _help(p, {a.dest: a.help for a in sub._get_subactions()})
    return p


def connection_error_text(e):
    """What to do about a request that failed. (Other OSErrors, such as a file's, keep their own words.)"""
    if (isinstance(e, (urllib.error.URLError, http.client.HTTPException, ValueError, ConnectionError, socket.timeout))
            and service.port_busy() and not service.healthy()):
        return service.no_answer()
    if isinstance(e, urllib.error.HTTPError):
        return run_retry.http_error_text(e)
    if isinstance(e, urllib.error.URLError):
        if service.sandboxed():
            return "cannot reach the coordinator at %s from inside this agent's sandbox, which blocks 127.0.0.1: %s" % (
                service.url(), service.works_in_a_sandbox())
        # (what to do comes first: `loadcap top` has one line for it)
        return "cannot reach the coordinator: start it with `loadcap start` (%s: %s)" % (service.url(), e.reason)
    return str(e)



def _one_typo_away(typed, command):
    """True when one insertion, deletion, substitution or swapped pair turns typed into command."""
    if abs(len(typed) - len(command)) > 1:
        return False
    if len(typed) == len(command):
        wrong = [i for i, (a, b) in enumerate(zip(typed, command)) if a != b]
        return len(wrong) == 1 or (len(wrong) == 2 and wrong[1] == wrong[0] + 1
                                   and typed[wrong[0]] == command[wrong[1]] and typed[wrong[1]] == command[wrong[0]])
    short, long = (typed, command) if len(typed) < len(command) else (command, typed)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1:]


def _near_command(typed, commands):
    """The command a typo most likely meant, or None. A forgotten `run --` (`loadcap docker`, `loadcap bun`)
    must not be answered with a guess, so only a single typo in a word of 4+ letters counts, and a short
    word must also start with the right letter: `statsu` and `sotp` are typos, `bun` (one letter from
    `run`), `tox` (one from `top`) and `docker` (two from `doctor`) are programs. Whether such a program
    is installed makes no difference. An ambiguous typo gets no guess either."""
    near = [c for c in commands if typed + "s" == c or typed == c + "s"]       # (`loadcap limit 50%`)
    if near:
        return near[0]
    if len(typed) < 4:
        return None
    near = [c for c in commands if _one_typo_away(typed, c) and (typed[0] == c[0] or len(typed) >= 6)]
    return near[0] if len(near) == 1 else None


def _other_name(word):
    """What somebody wants who types this word alone, as other tools have it, or None. (No name of a program that could follow `run --`.)"""
    for words, answer in (
            ("list ls ps jobs queue", "did you mean `loadcap status`?"), ("log logs history", "did you mean `loadcap report`?"),
            ("config settings", "did you mean `loadcap limits`?"), ("setup enable on", "did you mean `loadcap init`?"),
            ("version", "did you mean `loadcap --version`?"), ("disable off quit exit", "did you mean `loadcap shutdown`?"),
            ("restart", "`loadcap shutdown`, then `loadcap start`."),
            ("update upgrade", "Windows replaces no program in use: wait until `loadcap status` shows no job, then `loadcap shutdown`. Upgrade it the way you installed "
                               "it: `uv tool upgrade loadcap`, `pipx upgrade loadcap`, or `scoop update` and `scoop update loadcap`. Then `loadcap start`." if system.WINDOWS else
             "upgrade it the way you installed it: `brew upgrade loadcap`, `pipx upgrade loadcap` or `uv tool upgrade loadcap`. Then `loadcap doctor`.")):
        if word in words.split():
            return answer
    return "the dashboard is at %s while loadcap runs." % service.url() if word in ("dashboard", "ui", "web") else None


_OTHER_JOB_NAMES = {
    "kill": "stop", "end": "stop", "terminate": "stop",
    "rm": "cancel", "remove": "cancel", "delete": "cancel",
    "unpause": "resume", "continue": "resume",
    "suspend": "pause",
}


def main(argv=None):
    try:
        _main(argv)
    except SystemExit as e:
        if argv is None and sys.argv[1:2] == ["run"]:       # (as the program, not called by another one)
            system.leave(e.code)
        raise


def _main(argv):
    system.prepare_output()
    given = sys.argv[1:] if argv is None else argv
    parser = build_parser(only_run=given[:1] == ["run"])
    if not given:
        parser.print_help(sys.stderr)
        sys.exit(2)
    if given[0] == "help":          # (`loadcap help run`, as with git and brew)
        argv = given = [c for c in given[1:2] if c in parser.commands] + ["--help"]
    if len(given) == 1 and given[0] in NEED_A_JOB:
        suffix = {"stop": ". To stop loadcap itself: loadcap shutdown", "priority": " 1 (first), 2 or 3 (last)",
                  "pause": ", or all of them: loadcap pause --all", "resume": ", or all of them: loadcap resume --all"}.get(given[0], "")
        print("loadcap %s: which job? `loadcap status` shows them with their ids, then: loadcap %s ID%s" % (
            given[0], given[0], suffix), file=sys.stderr)
        sys.exit(2)
    if not given[0].startswith("-") and given[0] not in parser.commands:       # (`loadcap npm test`: `run` is easily forgotten)
        other = (_other_name(given[0]) if len(given) == 1
                 else "did you mean `loadcap %s %s`?" % (_OTHER_JOB_NAMES[given[0]], " ".join(given[1:]))
                 if given[0] in _OTHER_JOB_NAMES and all(run_limits.JOB.fullmatch(a) for a in given[1:])
                 else None)
        if other:
            print("loadcap: %s is not one of its commands: %s" % (given[0], other), file=sys.stderr)
            sys.exit(2)
        near = _near_command(given[0], parser.commands)
        print("loadcap: %s is not one of its commands: %sloadcap --help lists them. To put a command into the queue: loadcap run -- %s" % (
            run_wait.plain(given[0], 100), "did you mean `loadcap %s`? " % near if near else "", run_wait.plain(system.command_line(given), 300)), file=sys.stderr)
        sys.exit(2)
    args, unknown = parser.parse_known_args(argv)
    if unknown:             # (parse_args would show the usage of `loadcap` alone, without the options of the command)
        parser.commands[args.sub].error("unrecognized arguments: %s" % " ".join(unknown))
    try:
        if args.fn is cmd_run:
            sys.stderr = _Extras(sys.stderr)
        service.port()          # (a bad LOADCAP_PORT is said before anything is done)
        service.url()
        sys.exit(args.fn(args))
    except UsageError as e:
        print("loadcap %s" % e, file=sys.stderr)
        sys.exit(2)
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:     # (OSError: urllib's errors too)
        if isinstance(e, BrokenPipeError) and args.fn is not cmd_run:       # (one from a request comes as a URLError)
            system.reader_gone()
            sys.exit(141)           # (128 + SIGPIPE, as a shell says it of other programs)
        gone = isinstance(e, FileNotFoundError) and e.filename is None     # (from os.getcwd())
        print("loadcap: %s" % ("the current folder has been deleted: cd to another one" if gone else connection_error_text(e)), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        system.end_by_ctrl_c()
        sys.exit(130)
    except Exception as e:
        print("loadcap: %s" % e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
