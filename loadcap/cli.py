"""loadcap: command-line interface.

  loadcap init                       install the background service, then ask about your agents
  loadcap run [--cpu N] [--ram G] [--max-ram G] [--gpu] [--label TEXT] -- <cmd...>
                                     lease CPU/RAM (waits while the machine is full), run <cmd> in its own
                                     process group, release the lease when it ends; keeps <cmd>'s exit code
  loadcap status [--json]            the machine, the CPU cap, the fan limit and every active job
  loadcap cap <pct|off>              live CPU cap for jobs started through loadcap (10-95 %)
  loadcap fan <quiet|balanced|full|RPM>   fan limit (needs fan readings)
  loadcap pause|resume|stop|cancel <job_id> [--json]   control one job (cancel: end it and drop it from the list)
  loadcap sizes [forget|off|on]      the sizes learned from earlier runs; forget them, or stop learning
  loadcap leftovers [--stop [ID ...]]  what coding agents left running (dev servers, browsers, tests), and end it
  loadcap awake [-m MIN | --off | -- cmd]   keep the machine from idle-sleeping
  loadcap agents install|uninstall|show [--codex] [--claude] [--gemini] [--cursor DIR] [--all] [--hooks]
  loadcap mcp                        stdio MCP server, for agents that speak the Model Context Protocol
  loadcap install | uninstall [--purge]
  loadcap doctor [--quick]           does everything work, and what is left to do (--quick: without the two test jobs)
  loadcap start | shutdown | serve   start in the background / stop / run in the foreground
"""
import argparse
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import (__version__, process_id, run_endings, run_max_wait, run_memory, run_nested, run_retry, run_sizes, run_wait,
               run_workers, sandbox_queue, sandbox_status, service, status_json, system, usual_sizes)


def base_url():
    return service.url()


_box = None     # in an agent's sandbox: the way around the network (sandbox_queue.Client), set by cmd_run


def api(method, path, body=None, timeout=10):
    if _box is not None:
        return _box.api(method, path, body)
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        base_url() + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    with service.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else {}


def ensure_up():
    if service.healthy(timeout=1.5):
        return True
    given = os.environ.get("LOADCAP_URL", "").rstrip("/")
    if given and given not in ("http://127.0.0.1:%d" % service.port(), "http://localhost:%d" % service.port()):
        service.problem = "nothing answers at LOADCAP_URL=%s" % given
        return False        # someone else's coordinator: never start one for it
    if os.environ.get("LOADCAP_NO_START"):
        service.problem = "it has stopped"
        return False        # (`loadcap doctor` tries the coordinator that is there, and starts none: check.py)
    if service.sandboxed():
        service.problem = "it cannot be started from inside this agent's sandbox"
        return False        # (it may well run: sandbox_queue.connect finds out)
    return service.start(quiet=True, wait=20)


# --------------------------------------------------------------------------------------------- status
def _active_jobs(st):
    """-> [(job, its state in a word, its place in the queue, what it waits for)] from GET /state."""
    waiting = {lease.get("job_id") for lease in (st.get("leases") or []) if lease.get("status") == "queued"}
    queue = {row.get("job_id"): row for row in (st.get("queue") or []) if row.get("job_id")}
    out = []
    for j in st.get("jobs") or []:
        if j.get("state") != "finished":
            row = queue.get(j["id"]) or {}
            reason = row.get("reason") if row.get("reason") != "waiting" else None
            out.append((j, "queued" if j["id"] in waiting and not j.get("pid") else j["state"], row.get("position") or None,
                        run_wait.plain(reason, 200) if reason else None))
    return out


def _status_json():
    try:
        st = api("GET", "/state")
        if not isinstance(st, dict) or not isinstance(st.get("jobs"), list):
            raise ValueError("what answers at %s is not loadcap" % base_url())
    except (OSError, http.client.HTTPException, ValueError) as e:       # (ValueError: no JSON)
        if isinstance(e, OSError) and sandbox_status.applies(e):
            return sandbox_status.show(as_json=True)
        return status_json.no_answer(connection_error_text(e))
    return status_json.answer([
        (j["id"], run_wait.plain(j["label"], 200), state, position, reason or run_wait.plain(j.get("reason") or "", 200) or None)
        for j, state, position, reason in _active_jobs(st)])


def cmd_status(args):
    if getattr(args, "json", False):
        return _status_json()
    try:
        st = api("GET", "/state")
    except OSError as e:
        if not sandbox_status.applies(e):
            raise
        return sandbox_status.show()
    mac = st.get("mac") or {}
    heat = st.get("heat") or {}
    cap = st.get("cpu_cap") or {}
    fans = mac.get("fans") or []
    fan_str = ", ".join("%s RPM" % f["rpm"] for f in fans) if fans else "n/a"
    print("Machine: CPU %s%% (%s cores) | RAM %s/%s GB free | Swap %s MB | Fans: %s" % (
        mac.get("cpu_pct", "?"), mac.get("cores", "?"), mac.get("ram_available_gb", "?"),
        mac.get("ram_total_gb", "?"), mac.get("swap_used_mb", "?"), fan_str))
    limit = cap.get("limit_pct")
    print("CPU cap: %s | active=%s | duty=%.0f%% %s" % ("%s%%" % limit if limit else "off", cap.get("active"),
                                                       100 * (cap.get("duty") or 1.0),
                                                       "| " + cap["action"] if cap.get("action") else ""))
    print("Fan limit: %s | status=%s | level=%s %s" % (heat.get("limit_rpm") or "full", heat.get("status"),
                                                      heat.get("level", 0),
                                                      "| " + heat["action"] if heat.get("action") else ""))
    active = _active_jobs(st)
    if not active:
        print("Active jobs: none")
    else:
        print("Active jobs (%d):" % len(active))
        for j, state, position, reason in active:
            extra = []
            gone = bool(j.get("exited"))
            if gone:
                extra.append("exited")
            if j.get("frozen"):
                extra.append("frozen")
            if j.get("throttle"):
                extra.append("throttle L%s" % j["throttle"])
            if j.get("reason"):
                extra.append(run_wait.plain(j["reason"], 200))
            if position:
                extra.append("number %s in the queue" % position)
            if reason:
                extra.append(reason)
            tag = " [%s]" % ", ".join(extra) if extra else ""
            pid = "-" if gone else str(j.get("pid") or "-")     # (an exited job's last pid may belong to someone else now)
            label = run_wait.plain(j["label"], 200)
            print("  %s  %-14s  pid=%-6s  %s%s" % (j["id"], state, pid, label, tag))
    queued = [lease for lease in (st.get("leases") or []) if lease.get("status") == "queued"]
    if queued:
        print("Queued leases: %d" % len(queued))
    for line in run_max_wait.status_lines(st):
        print(line)
    return 0


class UsageError(Exception):
    """A bad argument: printed as `loadcap <cmd>: <message>`, exit code 2."""


def cmd_cap(args):
    val = args.value.strip().lower().rstrip("%")
    if val in ("off", "none", "full", "0"):
        pct = 0
    else:
        try:
            pct = int(val)
        except ValueError:
            raise UsageError("cap: expected a whole number from 10 to 95, or off (got %r)" % args.value)
    res = api("PUT", "/settings", {"cpu_cap_pct": pct})
    print("cpu_cap_pct = %s%%" % res.get("cpu_cap_pct") if res.get("cpu_cap_pct") else "cpu_cap_pct = off")
    return 0


def cmd_fan(args):
    val = args.value.strip().lower()
    if val in ("quiet", "balanced", "full"):
        res = api("PUT", "/settings", {"fan_limit": val})
        print("fan_limit = %s" % res.get("fan_limit"))
    else:
        try:
            rpm = int(val)
        except ValueError:
            raise UsageError("fan: expected quiet, balanced, full or a speed in RPM (got %r)" % args.value)
        res = api("PUT", "/settings", {"fan_limit": "custom", "fan_max_rpm": rpm})
        print("fan_limit = custom (%s RPM)" % res.get("fan_max_rpm"))
    if not (api("GET", "/state").get("mac") or {}).get("fans"):
        print("note: there are no fan readings now; without them the fan limit has no effect")
    return 0


DONE = {"pause": "pause requested", "resume": "resume requested", "stop": "stop requested",
        "cancel": "cancelled", "stop-after-save": "will stop after its next save"}


def job_line(action, jid, res):
    """One line for a person: what was asked, and the state the job is in now."""
    state, desired = res.get("state"), res.get("desired")
    words = DONE.get(action, action)
    if action == "cancel" and state != "finished":
        words = "cancel requested"
    now_ = state or "?"
    if state == "pausing" and desired == "paused":
        now_ = "pausing"
    line = "%s: %s (now %s%s)" % (res.get("job_id") or jid, words, now_,
                                  ", " + res["reason"] if res.get("reason") and res["reason"] != "user" and state != "finished" else "")
    tips = []
    if action == "stop" and state != "finished":
        tips.append("it stays listed until it is resumed or cancelled: `loadcap cancel %s` drops it" % (res.get("job_id") or jid))
    if state == "needs_relaunch":
        tips.append("nothing restarts it by itself: start the command again yourself, or let its agent do it")
    return line + "".join("\n  " + t for t in tips)


def cmd_job_action(action, jid, as_json=False):
    res = api("POST", "/jobs/%s/%s" % (jid, action), {})
    print(json.dumps(res, indent=2) if as_json else job_line(action, jid, res))
    return 0


# ------------------------------------------------------------------------------------------------ run
def _keep_awake_while(pid):
    """macOS: no idle sleep while pid runs (the display may still sleep; closing the lid still sleeps)."""
    if os.path.exists("/usr/bin/caffeinate"):
        try:
            subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(pid)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass


def shell_rc(rc):
    """A child's return code as a shell reports it: killed by signal N -> 128 + N (SIGTERM -> 143)."""
    return system.exit_code(rc)


def _run_directly(cmd, why, limit, memory, started=None):
    """Without the coordinator, but never not at all (unless --strict says so)."""
    why = " (%s)" % why.split("\n")[0] if why else ""
    if limit.strict:
        return limit.refuse(why)
    print("loadcap run: coordinator unavailable%s, running the command directly" % why, file=sys.stderr, flush=True)
    return _call(cmd, memory, started)


def _call(cmd, memory, started=None):
    try:
        return memory.ended(run_retry.call(cmd, memory.popen, started))
    except (OSError, run_memory.CannotLimit) as e:
        memory.not_started = _why_not_started(cmd, e)
        return _not_started(cmd, e)


def _why_not_started(cmd, e):
    if isinstance(e, run_memory.CannotLimit):
        return "%s: %s" % (run_memory.CANNOT, e)
    if isinstance(e, FileNotFoundError):
        return "command not found: %s" % cmd[0]
    return "cannot run %s: %s" % (cmd[0], e.strerror or e)


def _not_started(cmd, e):
    """The command itself could not be started: say so, with a shell's exit codes."""
    if isinstance(e, run_memory.CannotLimit):
        print("loadcap run: %s, so the command was not run: %s" % (run_memory.CANNOT, e), file=sys.stderr)
        return run_max_wait.EX_NO_QUEUE
    missing = isinstance(e, FileNotFoundError)
    print("loadcap run: %s%s" % (_why_not_started(cmd, e), " (for a shell builtin, alias or several commands: "
                                 "loadcap run -- %s)" % system.SHELL_HINT if missing else ""), file=sys.stderr)
    return 127 if missing else 126


CANCELLED = "loadcap run: the job was cancelled before its command had started; the command was not run"


def cmd_run(args):
    global _box
    cmd = args.cmd
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("loadcap run: missing command after --", file=sys.stderr)
        return 2
    if args.max_ram and args.ram and args.ram > args.max_ram:
        raise UsageError("run: --ram %g reserves more than --max-ram %g lets the command use" % (args.ram, args.max_ram))
    memory = run_memory.Limit(args.max_ram, args.ram, cmd)
    limit = run_max_wait.Limit(args, cmd)
    up = ensure_up()
    _box = None if up else sandbox_queue.connect()
    if _box is not None:
        _box.strict = limit.strict
        _box.named = bool(args.label)
    if not up and _box is None:
        return _run_directly(cmd, service.problem, limit, memory)

    ask = run_retry.Patient(api, args.quiet, limit)    # from here on nothing starts a coordinator: it is waited for
    try:
        outer = run_nested.outer_lease(ask) if _box is None else _box.outer
    except run_retry.Gone as e:
        return _run_directly(cmd, str(e), limit, memory)
    if outer is not None:
        if not args.quiet:
            print(run_nested.line(outer, args.cpu, args.ram, args.gpu), file=sys.stderr, flush=True)
        memory.nested()
        return _call(cmd, memory)
    cwd = os.getcwd()
    label = args.label or " ".join(cmd)[:120]
    sid = args.session or os.environ.get("LOADCAP_SESSION_ID")
    own_session = False

    def open_session():
        nonlocal sid, own_session
        r = ask("POST", "/sessions", {
            "name": args.name or os.path.basename(cwd) or "loadcap-run",
            "task": label,
            "priority": args.priority,
            "cwd": cwd,
        })
        sid = r["session_id"]
        own_session = True

    if not sid:
        try:
            open_session()
        except run_retry.Gone as e:
            return _run_directly(cmd, str(e), limit, memory)

    jid = None
    lid = None
    proc = None
    launched = False
    never_ran = {"end_reason": "cancelled"}     # how a job whose command never started has ended
    tidy = None
    stop_hb = threading.Event()

    def hb_loop():
        while not stop_hb.wait(20.0):
            try:
                api("POST", "/sessions/%s/heartbeat" % sid, {"keepalive": True, "holding": label}, timeout=5)
            except Exception:
                pass

    hb_thread = threading.Thread(target=hb_loop, daemon=True)
    hb_thread.start()

    def open_job():
        nonlocal jid
        r = ask("POST", "/jobs", {
            **about,
            "session_id": sid,
            "tab_id": args.tab,
            "backend": "mac",
            "label": label,
            "resume_cmd": system.command_line(memory.again(cmd)),
            "cwd": cwd,
            "waiter": process_id.myself(),
        })
        jid = r["job_id"]
        return r

    def open_lease():
        nonlocal lid
        r = ask("POST", "/leases", {
            "session_id": sid,
            "job_id": jid,
            "backend": "mac",
            "cpu_cores": sizes.cpu,
            "ram_gb": sizes.ram,
            "guessed": sizes.guessed,
            "gpu": bool(args.gpu),
            "vram_gb": args.vram,
            "est_minutes": args.est,
            "place": limit.place(),
        }, already=lambda: run_retry.lease_of(api, jid))
        lid = r.get("lease_id")
        return r

    def open_lease_again():
        """The lease is not there any more. None: because someone ended the job or the session."""
        job = ask("GET", "/jobs/%s" % jid, missing_ok=True)
        try:
            if job is None:         # it came back with another database
                open_session()
                open_job()
            elif run_retry.ended_by_user(job):
                return None
            return open_lease()
        except urllib.error.HTTPError as e:
            if job is None:
                raise run_retry.Gone("it answers with HTTP %d" % e.code)
            return None

    try:
        early = None            # a list while the command is being started: the signals that arrive meanwhile

        def on_signal(signum, _frame):
            if proc is not None:
                if proc.poll() is None:
                    try:
                        system.pass_on(proc, signum, missed=_frame is None)
                    except OSError:
                        pass
            elif early is not None:
                early.append(signum)            # (quitting now would leave the command running without its lease)
            else:
                raise SystemExit(128 + signum)  # unwinds through `finally`: the queued job and lease are cleaned up
        for s in (signal.SIGTERM, system.SIGHUP):
            if s != system.SIGHUP or signal.getsignal(s) != signal.SIG_IGN:     # (nohup: ignored here, and so by the command too)
                signal.signal(s, on_signal)
        workers = run_workers.Workers(args.cpu, cmd, cwd, off=args.no_worker_limits)
        about = run_sizes.job_fields(cmd, cwd, workers.size_word())
        jr = open_job()
        if jr.get("state") == "finished":       # (the first answer got lost, and somebody cancelled the job meanwhile)
            print(CANCELLED, file=sys.stderr)
            return 1
        sizes = run_sizes.choose(args.cpu, args.ram, jr.get("learned"),
                                 {"cpu_cores": args.approx_cpu, "ram_gb": args.approx_ram}, about.get("size_name", ""),
                                 usual_sizes.usual(cmd))
        if memory.gb and sizes.ram > memory.gb:       # (a size loadcap chose: it cannot use more)
            sizes.ram = memory.gb
        lr = open_lease()
        status = lr.get("status")
        if status == "refused":
            print("loadcap run: lease refused: %s" % lr.get("reason", "unknown"), file=sys.stderr)
            never_ran = {"end_reason": "refused"}
            return 1
        if sizes.line(lr) and not args.quiet:
            print(sizes.line(lr), file=sys.stderr, flush=True)
        if run_max_wait.back(lr) and not args.quiet:
            print(run_max_wait.back(lr), file=sys.stderr, flush=True)
        waiting, cur = run_wait.Waiting(args.quiet), lr
        while status == "queued":
            leases = ask("GET", "/leases", expect=list)
            cur = next((x for x in leases if x.get("id") == lid), None)
            if cur is not None and cur.get("status") == "queued":
                if limit.left() > 0:
                    waiting.update(cur)
                    time.sleep(limit.nap())
                    continue
                cur = limit.leave(ask, cur)     # (exits, unless it is not queued any more)
                if cur["status"] != "granted":
                    continue
            if cur is None:
                cur = open_lease_again()
                if cur is None:
                    print("loadcap run: the job was ended while it waited; the command was not run", file=sys.stderr)
                    return 1
                if cur.get("status") == "queued":
                    time.sleep(2.0)
                    continue
            status = cur.get("status")
            if status == "refused":
                print("loadcap run: lease refused: %s" % cur.get("reason", "unknown"), file=sys.stderr)
                never_ran = {"end_reason": "refused"}
                return 1

        limit.check()           # (exits: the answers took so long that the time is well over)
        if run_retry.cancelled(api, jid):
            print(CANCELLED, file=sys.stderr)
            return 1
        if not args.quiet and run_wait.alone(cur):
            print(run_wait.alone(cur), file=sys.stderr, flush=True)
        if workers.line() and not args.quiet:
            print(workers.line(), file=sys.stderr, flush=True)
        env = workers.apply(dict(os.environ, LOADCAP_SESSION_ID=sid, LOADCAP_JOB_ID=jid, LOADCAP_URL=base_url()))
        usage = run_sizes.Usage()
        early = []              # from here on a signal is for the command
        signal.signal(signal.SIGINT, on_signal)
        try:
            proc = memory.popen(cmd, env)
        except (OSError, run_memory.CannotLimit) as e:
            never_ran = {"end_reason": "not_started", "reason": _why_not_started(cmd, e)}
            return _not_started(cmd, e)
        launched = True
        for s in early:
            on_signal(s, None)
        _keep_awake_while(os.getpid())
        # the child is its own process group: the coordinator may throttle / freeze / stop exactly that group
        its = {"pid": proc.pid, "self_pid": True, "self_pgid": system.in_own_group(proc), "step": 0}

        def say_it_runs():
            try:
                api("POST", "/jobs/%s/progress" % jid, its)
            except Exception:
                pass
        said = threading.Thread(target=say_it_runs, daemon=True)        # (a slow answer is no time the command took)
        said.start()
        if _box is not None:
            said.join()         # (no waiting there, and only the heartbeat may come from another thread)

        rc = system.wait(proc)
        system.ended(proc)      # (Windows counts the CPU time there)
        used, ended = usage.fields(), time.monotonic()
        said.join()
        code = memory.ended(rc)     # a command killed by a signal exits as in a shell: 128 + the signal
        run_endings.tell(api, jid, {        # (kept in a file if the coordinator is away)
            "state": "finished",
            "exited": True,
            "wrapper": True,
            "end_reason": "done" if rc == 0 else "failed",
            "ended_s_ago": round(time.monotonic() - ended, 2),
            **memory.report(),
            **used,
        }, proc.pid, sid if own_session else None)
        return code
    except run_retry.Gone as e:     # (only requests before the start of the command raise it)
        if limit.strict:            # (it does not run, so it did not fail)
            tidy = run_retry.Tidy(api, jid, lid, sid if own_session else None, reason=run_max_wait.NOT_WITHOUT)
            return _run_directly(cmd, str(e), limit, memory)
        direct = run_retry.Tidy(api, jid, lid, sid if own_session else None, runs=True)
        if direct.ended_meanwhile():
            print("loadcap run: the job was ended while it waited; the command was not run", file=sys.stderr)
            return 1
        tidy = direct
        return tidy.ran(_run_directly(cmd, str(e), limit, memory, tidy.started), memory.report())
    finally:
        stop_hb.set()
        if ask.failing:     # interrupted while it did not answer, or run without it: one short try
            (tidy or run_retry.Tidy(api, jid, lid, sid if own_session else None, reason=limit.reason)).finish()
            jid = lid = sid = None
        if jid and not launched:    # refused, or interrupted while queued: the job never ran
            if limit.reason:
                never_ran["reason"] = limit.reason
            run_endings.tell(api, jid, {"state": "finished", "exited": True, **never_ran}, None, sid if own_session else None)
        if lid:
            try:
                api("DELETE", "/leases/%s" % lid)
            except Exception:
                pass
        if own_session and sid:
            try:
                api("DELETE", "/sessions/%s" % sid)
            except Exception:
                pass


def cmd_sizes(args):
    if args.action == "forget":
        print("forgot the learned sizes of %d command(s)" % api("DELETE", "/sizes")["forgotten"])
        return 0
    if args.action in ("on", "off"):
        api("PUT", "/settings", {"learn_sizes": args.action == "on"})
    st = api("GET", "/sizes")
    if not st["on"]:
        print("learning is off: `loadcap run` without --cpu/--ram asks for the usual size of a well-known command, or 2 cores and 2 GB "
              "(`loadcap sizes on` turns it on)")
    elif not st["sizes"]:
        print("nothing learned yet")
    else:
        for s in st["sizes"]:
            print("%-20s %3g cores  %5g GB  from %d run%s, last %s ago" % (
                s["name"] or "?", s["cpu_cores"], s["ram_gb"], s["runs"], "" if s["runs"] == 1 else "s",
                run_wait.ago(time.time() - s["updated_at"])))
    return 0


# ------------------------------------------------------------------------------------------ keep awake
def _awake_state():
    return os.path.join(service.home(), "run", "awake.json")


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _pid_is(pid, name):
    try:
        import psutil
        return name in " ".join(psutil.Process(int(pid)).cmdline())
    except Exception:
        return False


def _inhibitor(seconds=None, pid=None):
    """The command that keeps the machine awake: caffeinate on macOS, systemd-inhibit on Linux."""
    if os.path.exists("/usr/bin/caffeinate"):
        return ["/usr/bin/caffeinate", "-i"] + (["-w", str(pid)] if pid else ["-t", str(int(seconds))])
    if shutil.which("systemd-inhibit"):
        hold = ["sh", "-c", "while kill -0 %d 2>/dev/null; do sleep 5; done" % pid] if pid else ["sleep", str(int(seconds))]
        return ["systemd-inhibit", "--what=idle:sleep", "--who=loadcap", "--why=loadcap awake"] + hold
    return None


def keep_awake(minutes):
    """One shared holder; a longer request replaces it, a shorter one is a no-op."""
    path = _awake_state()
    until = time.time() + minutes * 60.0
    st = _read_json(path)
    old = st.get("pid")
    if old and _pid_is(old, st.get("cmd", "caffeinate")) and float(st.get("until", 0)) >= until - 5:
        return st
    argv = _inhibitor(seconds=max(1, minutes * 60))    # caffeinate takes 0 seconds as "no limit"
    if argv is None:
        raise RuntimeError("no way to keep this machine awake (needs caffeinate or systemd-inhibit)")
    # systemd-inhibit can be refused (over SSH it wants an administrator's password by default) and then
    # ends at once with an error: look for half a second, so that is said instead of "kept awake". Its
    # error output goes to an unnamed temporary file, not a pipe: a holder that stays keeps that file
    # descriptor after loadcap ends, so a later message cannot block it or end it with SIGPIPE. An exit
    # code of 0 is no error: a very short hold may simply be over already. Nothing is written and an
    # older holder is not ended until the new one is known to have started.
    err = tempfile.TemporaryFile()
    try:
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                 start_new_session=True)
        except OSError as e:
            raise RuntimeError("the machine is not kept awake: %s" % e)
        try:
            rc = p.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            rc = None
        except KeyboardInterrupt:
            p.terminate()       # no hold is recorded for it, so none is left running unnamed
            raise
        if rc:
            err.seek(0)
            detail = err.read(8192).decode("utf-8", "replace").strip()
            if not detail:
                detail = ("%s was ended by signal %d" % (os.path.basename(argv[0]), -rc) if rc < 0
                          else "%s exited with code %d" % (os.path.basename(argv[0]), rc))
            raise RuntimeError("the machine is not kept awake: %s" % detail)
    finally:
        err.close()
    st = {"pid": p.pid, "until": until, "since": time.time(), "cmd": os.path.basename(argv[0])}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(path + ".tmp", path)
    if old and _pid_is(old, "caffeinate") or (old and _pid_is(old, "systemd-inhibit")):
        try:
            os.kill(int(old), signal.SIGTERM)
        except OSError:
            pass
    return st


def awake_left():
    st = _read_json(_awake_state())
    if st.get("pid") and _pid_is(st["pid"], st.get("cmd", "caffeinate")):
        return max(0.0, float(st.get("until", 0)) - time.time())
    return 0.0


def awake_release():
    st = _read_json(_awake_state())
    if st.get("pid") and _pid_is(st["pid"], st.get("cmd", "caffeinate")):
        try:
            os.kill(int(st["pid"]), signal.SIGTERM)
        except OSError:
            pass
    try:
        os.remove(_awake_state())
    except OSError:
        pass


def cmd_awake(args):
    if system.refuse("awake"):
        raise UsageError("awake: " + system.refuse("awake"))
    cmd = args.cmd
    has_sep = bool(cmd and cmd[0] == "--")
    if has_sep:
        cmd = cmd[1:]
        if not cmd:
            raise UsageError("awake: missing command after --")
    elif len(cmd) == 1:
        try:
            minutes = float(cmd[0])
        except ValueError:
            minutes = 0.0
        if 0 < minutes < float("inf"):
            raise UsageError(
                "awake: to keep the machine awake for %s minutes: loadcap awake -m %s" % (cmd[0], cmd[0])
            )
    if cmd:
        p = subprocess.Popen(cmd)
        argv = _inhibitor(pid=p.pid)
        if argv:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            return shell_rc(p.wait())
        except KeyboardInterrupt:
            p.send_signal(signal.SIGINT)
            return shell_rc(p.wait())
    if args.off:
        awake_release()
        print("keep-awake released")
        return 0
    if args.status:
        left = awake_left()
        print("keep-awake: %s" % ("%.0f min left" % (left / 60) if left else "off"))
        return 0
    keep_awake(args.minutes)
    print("kept awake for %g min (the display may still sleep; closing a laptop lid still sleeps it)" % args.minutes)
    return 0


# ------------------------------------------------------------------------------------------ leftovers
def _job_pids():
    """The processes of loadcap's running jobs, if a coordinator runs. (It is not needed, and not started for this.)"""
    try:
        if not service.healthy(timeout=1):
            return set()
        jobs = [j for j in (api("GET", "/state", timeout=3).get("jobs") or []) if j.get("state") != "finished"]
    except (OSError, http.client.HTTPException, ValueError):
        return set()
    return {j[k] for j in jobs for k in ("pid", "launch_pgid") if j.get(k)}


def cmd_leftovers(args):
    if system.refuse("leftovers"):
        raise UsageError("leftovers: " + system.refuse("leftovers"))
    if args.yes and args.stop is None:
        raise UsageError("leftovers: --yes goes with --stop")
    from . import leftovers
    return leftovers.main(args, _job_pids)


# -------------------------------------------------------------------------------- service and install
def cmd_mcp(_args):
    from . import mcp_server
    return mcp_server.main()


def cmd_serve(_args):
    from . import server
    server.main()
    return 0


def cmd_start(_args):
    if not service.start(wait=30):
        return 1
    from . import doctor
    old = doctor._server_version()
    if old and old != __version__:      # (it was running already: an upgrade does not replace it)
        print("  But loadcap %s is still running, and %s is installed. To switch: %s" % (old, __version__, service.how_to_restart()))
    return 0


def cmd_shutdown(_args):
    return 0 if service.stop() else 1


def cmd_install(args):
    from . import install
    return 0 if install.install(load=not args.no_load, helpers=not args.no_helpers) else 1


def cmd_uninstall(args):
    from . import install
    return 0 if install.uninstall(purge=args.purge) else 1


def cmd_doctor(args):
    from . import doctor
    return doctor.run(quick=args.quick)


def _agent_names(args, default_all=False):
    from . import agents
    names = [n for n in agents.TARGETS if getattr(args, n, False)]
    if args.all or (default_all and not names):
        names = list(agents.TARGETS)
    return names


def cmd_agents(args):
    from . import agents
    if args.action == "show":
        print(agents.block())
        return 0
    names = _agent_names(args)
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
        return _agent_hooks(names, "install") if args.hooks else 0
    if not args.hooks:          # with --hooks: only the hooks go, the rules stay
        agents.uninstall(names, cursor_dir=args.cursor)
    return _agent_hooks(names, "uninstall", quiet=not args.hooks)


def _agent_hooks(names, action, quiet=False):
    from . import agent_hooks
    if action == "install" and system.refuse("hooks"):
        print("hooks not installed: " + system.refuse("hooks"), file=sys.stderr)
        return 1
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
                agent_hooks.install(n)
                done.append(n)
            else:
                agent_hooks.uninstall(n, quiet=quiet)
        except agent_hooks.HookFileError as e:
            print("%s: hook not changed: %s" % (n, e), file=sys.stderr)
            rc = 1
    if "codex" in done:
        print("codex: the next time you start Codex it asks to review the hook: trust it (also under /hooks). Until then Codex skips it.\n"
              "  In Codex's default sandbox, commands queue only while the coordinator runs: loadcap start (after an upgrade, first\n"
              "  loadcap shutdown)")
    if "claude" in done:
        print("claude: the hook works in new sessions; /hooks lists it")
    return rc


def _impossible(names, hooks):
    """Says so when the rules or the hook can't be added to one of the files. Asked before anything is written: half a
    setup would be hard to repair."""
    from . import agent_hooks, agents
    stuck = [agents.obstacle(n) for n in names]
    if hooks and not system.refuse("hooks"):        # (_agent_hooks says that)
        stuck += [agent_hooks.obstacle(n) for n in names if n in agent_hooks.AGENTS]
    stuck = [why for why in stuck if why]
    if stuck:
        print("The agents were not set up, and none of their files was changed: %s.\nRepair that, then run: "
              "loadcap agents install %s%s" % ("; ".join(stuck), " ".join("--" + n for n in names), " --hooks" if hooks else ""),
              file=sys.stderr)
    return bool(stuck)


def cmd_init(args):
    from . import agents, install
    if args.hooks and not args.agents:
        raise UsageError("init: --hooks needs --agents, for example: loadcap init --agents codex,claude --hooks")
    t0 = time.time()
    print("loadcap %s: setting up (no root needed)\n" % __version__)
    ok = install.install(load=not args.no_load, helpers=not args.no_helpers)
    print("")
    found, names, hooks = agents.detected(), [], args.hooks
    if args.agents:
        names = [n.strip() for n in args.agents.split(",") if n.strip()]
        if names == ["all"]:
            names = list(agents.TARGETS)
        bad = [n for n in names if n not in agents.TARGETS]
        if bad:
            print("unknown agent(s): %s (choose from %s)" % (", ".join(bad), ", ".join(agents.TARGETS)),
                  file=sys.stderr)
            return 2
        if _impossible(names, hooks):
            return 1
    elif ok and not args.no_load:
        from . import init_asks
        asked = time.time()
        names = init_asks.ask()
        hooks, t0 = bool(names), t0 + time.time() - asked       # (the time to think is not ours)
    if names:
        agents.install(names)
        if hooks and _agent_hooks(names, "install"):
            print("\nThe agents' hook is not set up: see above. loadcap itself is.", file=sys.stderr)
            return 1
    elif ok:
        print("Agents use loadcap when their instructions say so. To add a short block of rules (`loadcap agents show`")
        print("prints it; a backup of each file is written first):")
        print("  loadcap agents install " + (" ".join("--" + n for n in found) or "--codex   # or --claude, --gemini"))
        if not system.refuse("hooks") and (not found or {"codex", "claude"} & set(found)):
            print("Add --hooks to also wrap heavy commands automatically (Codex CLI, Claude Code).")
            print("Or all in one step: loadcap init --agents %s --hooks" % (",".join(found) or "codex"))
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
    print("Done in %.1f s." % (time.time() - t0))
    return 0


# ----------------------------------------------------------------------------------------------- main
_MEMORY_UNITS = (("gb", 1.0), ("mb", 1.0 / 1024), ("g", 1.0), ("m", 1.0 / 1024))
_MEMORY_OPTIONS = ("--ram", "--vram")


def _parse_memory_gb(text):
    raw = text.strip().lower()
    scale = 1.0
    for suffix, factor in _MEMORY_UNITS:
        if raw.endswith(suffix):
            raw = raw[:-len(suffix)].strip()
            scale = factor
            break
    value = float(raw) * scale
    if not 0 <= value < float("inf"):
        raise ValueError("not finite non-negative")
    return value


def _gigabytes(text):
    try:
        return _parse_memory_gb(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected a number of GB, for example 4 or 512M, or 0 for no limit (got %s)" % text)


def _non_negative_finite(option):
    """Return an argparse type for a finite, non-negative resource value."""
    is_memory = option in _MEMORY_OPTIONS

    def parse(text):
        if is_memory:
            try:
                return _parse_memory_gb(text)
            except ValueError:
                raise argparse.ArgumentTypeError(
                    "expected a number of GB for %s, for example 4 or 512M (got %s)" % (option, text))
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(
                "expected a finite non-negative number for %s (got %s)" % (option, text))
        if value < 0 or value != value or value == float("inf"):
            raise argparse.ArgumentTypeError(
                "expected a finite non-negative number for %s (got %s)" % (option, text))
        return value
    return parse


def _minutes(text):
    try:
        minutes = float(text)
    except ValueError:
        minutes = 0.0
    if not 0 < minutes < float("inf"):
        raise argparse.ArgumentTypeError("expected a number of minutes above 0 (got %s)" % text)
    return minutes


def build_parser():
    p = argparse.ArgumentParser(prog="loadcap", description="Share a local queue for builds and tests across "
                                "coding agents and terminals.")
    p.add_argument("--version", action="version", version="loadcap " + __version__)
    sub = p.add_subparsers(dest="sub", metavar="<command>")
    sub.required = True

    r = sub.add_parser("run", help="wait for CPU and RAM, then run a command",
                       description="Queue a command using estimated CPU and RAM. The command can exceed these "
                                   "estimates (--max-ram ends it then). If the coordinator is unavailable, the "
                                   "command runs directly (with --strict, not at all).",
                       epilog="Example: loadcap run --cpu 2 --ram 4 -- npm run build")
    r.add_argument("--cpu", type=_non_negative_finite("--cpu"), default=None,
                   help="estimated CPU cores (default: past runs, else usual for the command, else 2)")
    r.add_argument("--ram", type=_non_negative_finite("--ram"), default=None,
                   help="estimated peak RAM in GB (default: past runs, else usual for the command, else 2)")
    r.add_argument("--max-ram", type=_gigabytes, default=None, metavar="GB",
                   help="end the command and everything it started when they use more than this, with exit code %d "
                        "(0: no limit; default: %s in config.json, else none)" % (run_memory.EXIT, run_memory.KEY))
    # estimates (the agents' hook): a size learned from earlier runs is better, and they are cut to fit
    r.add_argument("--approx-cpu", type=float, default=None, help=argparse.SUPPRESS)
    r.add_argument("--approx-ram", type=float, default=None, metavar="GB",
                   help="like --ram, for a guess: past runs count more, and it is cut to what fits")
    r.add_argument("--no-worker-limits", action="store_true",
                   help="don't tell cargo, go, cmake and pytest-xdist to start about --cpu workers "
                        "(always off: LOADCAP_WORKER_LIMITS=0)")
    run_max_wait.add_options(r)
    r.add_argument("--gpu", action="store_true", help="the command uses the GPU")
    r.add_argument("--vram", type=_non_negative_finite("--vram"), default=0.0, help="GPU memory in GB")
    r.add_argument("--est", type=_non_negative_finite("--est"), default=10.0, help="expected minutes (default 10)")
    r.add_argument("--priority", type=int, default=2, choices=(1, 2, 3),
                   help="1 = someone is waiting, 2 = normal, 3 = background")
    r.add_argument("--label", default="", help="what this is, shown on the dashboard")
    r.add_argument("--name", default="", help="session name, when no session is given")
    r.add_argument("--session", default="", help="existing session id (default: $LOADCAP_SESSION_ID)")
    r.add_argument("--tab", default=None, help=argparse.SUPPRESS)
    r.add_argument("-q", "--quiet", action="store_true", help="don't say which sizes were chosen, or why the job waits")
    r.add_argument("cmd", nargs=argparse.REMAINDER, help="the command, after --")
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("status", help="machine, caps and active jobs")
    s.add_argument("--json", action="store_true", help="print the jobs and their places in the queue as JSON, for other tools")
    s.set_defaults(fn=cmd_status)

    sz = sub.add_parser("sizes", help="sizes learned from earlier runs: show or forget them, switch learning off or on")
    sz.add_argument("action", nargs="?", default="show", choices=("show", "forget", "off", "on"))
    sz.set_defaults(fn=cmd_sizes)

    c = sub.add_parser("cap", help="live CPU cap for loadcap jobs (10-95, or off)")
    c.add_argument("value")
    c.set_defaults(fn=cmd_cap)

    f = sub.add_parser("fan", help="fan limit: quiet | balanced | full | RPM (needs fan readings)")
    f.add_argument("value")
    f.set_defaults(fn=cmd_fan)

    for act, helptext in (("pause", "pause a job"), ("resume", "resume a job"),
                          ("stop", "stop a job and free its memory"),
                          ("cancel", "end a job and drop it from the list (stops it first if it still runs)"),
                          ("stop-after-save", "stop a training job right after its next checkpoint")):
        sp = sub.add_parser(act, help=helptext)
        sp.add_argument("job_id")
        sp.add_argument("--json", action="store_true", help="print the coordinator's raw answer")
        sp.set_defaults(fn=lambda a, _act=act: cmd_job_action(_act, a.job_id, a.json))

    lo = sub.add_parser("leftovers", help="what coding agents left running (dev servers, browsers, test runs), and end it",
                        description="Lists dev servers, headless browsers, test runs, type checkers and MCP servers whose parent has "
                                    "ended, with the evidence. Listing changes nothing. It works without the coordinator.")
    lo.add_argument("--stop", nargs="*", metavar="ID", default=None,
                    help="end these; without an id, all that are certainly left over (never a \"maybe\"). Asks first")
    lo.add_argument("--yes", "-y", action="store_true", help="with --stop: don't ask")
    lo.add_argument("--json", action="store_true", help="print JSON, for scripts")
    lo.set_defaults(fn=cmd_leftovers)

    aw = sub.add_parser("awake", help="keep the machine from idle-sleeping")
    aw.add_argument("--minutes", "-m", type=_minutes, default=60.0, help="how long (default 60)")
    aw.add_argument("--off", action="store_true", help="release the hold now")
    aw.add_argument("--status", action="store_true", help="show minutes left")
    aw.add_argument("cmd", nargs=argparse.REMAINDER, help="optional: -- <command> keeps awake while it runs")
    aw.set_defaults(fn=cmd_awake)

    i = sub.add_parser("init", help="install the login service and optionally add agent rules")
    i.add_argument("--agents", default="", help="comma list (codex,claude,gemini or all) to install rules for")
    i.add_argument("--hooks", action="store_true", help="with --agents: also install the Codex / Claude Code hook")
    i.add_argument("--no-load", action="store_true", help="write the service file but don't start it")
    i.add_argument("--no-helpers", action="store_true", help="don't compile the macOS helpers")
    i.set_defaults(fn=cmd_init)

    ins = sub.add_parser("install", help="create ~/.loadcap, build the macOS helpers, install the service")
    ins.add_argument("--no-load", action="store_true", help="write the service file but don't start it")
    ins.add_argument("--no-helpers", action="store_true", help="don't compile the macOS helpers")
    ins.set_defaults(fn=cmd_install)

    un = sub.add_parser("uninstall", help="remove the service (keeps data unless --purge)")
    un.add_argument("--purge", action="store_true", help="also delete the loadcap home folder")
    un.set_defaults(fn=cmd_uninstall)

    d = sub.add_parser("doctor", help="does everything work, and what is left to do",
                       description="Looks at the installation, tries each agent's hook, and shows with two tiny jobs that the queue "
                                   "works. Changes no settings. Exit code 1: something is left to do.")
    d.add_argument("--quick", action="store_true", help="without the two test jobs (for scripts and bug reports)")
    d.set_defaults(fn=cmd_doctor)

    ag = sub.add_parser("agents", help="add/remove loadcap rules in agent instruction files")
    ag.add_argument("action", choices=("install", "uninstall", "show"))
    for n, what in (("codex", "~/.codex/AGENTS.md"), ("claude", "~/.claude/CLAUDE.md and the skill"),
                    ("gemini", "~/.gemini/GEMINI.md")):
        ag.add_argument("--" + n, action="store_true", help=what)
    ag.add_argument("--cursor", metavar="DIR", default=None, help="add or remove DIR/.cursor/rules/loadcap.mdc")
    ag.add_argument("--all", action="store_true", help="Codex, Claude Code and Gemini only (use --cursor DIR for Cursor)")
    ag.add_argument("--hooks", action="store_true",
                    help="install: also add the hook that wraps heavy commands (codex, claude); uninstall: remove only the hook")
    ag.add_argument("--no-skill", action="store_true", help="with --claude: don't install the skill folder")
    ag.set_defaults(fn=cmd_agents)

    sub.add_parser("mcp", help="stdio MCP server (tools for agents; see docs/agent-integration.md)").set_defaults(fn=cmd_mcp)
    sub.add_parser("start", help="start the coordinator without installing a service").set_defaults(fn=cmd_start)
    sub.add_parser("shutdown", help="stop the coordinator").set_defaults(fn=cmd_shutdown)
    sub.add_parser("serve", help="run the coordinator in the foreground").set_defaults(fn=cmd_serve)
    return p


def http_error_text(e):
    """The coordinator's own words for an HTTP error ({"error": ...}), else the status and body."""
    raw = e.read().decode("utf-8", "replace")
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if isinstance(doc, dict):
        msg = doc.get("error") or doc.get("detail")
        if isinstance(msg, str) and msg:
            return msg
    return "HTTP %s: %s" % (e.code, raw.strip()[:300] or e.reason)


def connection_error_text(e):
    """What to do about a request that failed. (Other OSErrors, such as a file's, keep their own words.)"""
    if (isinstance(e, (urllib.error.URLError, http.client.HTTPException, ValueError, ConnectionError, socket.timeout))
            and service.port_busy() and not service.healthy()):
        return service.port_taken()
    if isinstance(e, urllib.error.HTTPError):
        return http_error_text(e)
    if isinstance(e, urllib.error.URLError):
        if service.sandboxed():
            return ("cannot reach the coordinator at %s from inside this agent's sandbox, which blocks 127.0.0.1: only "
                    "`loadcap run` and `loadcap status` work in here: %s" % (base_url(), service.SANDBOX_DOC))
        return "cannot reach the coordinator at %s (%s); start it with `loadcap start`" % (base_url(), e.reason)
    return str(e)


def main(argv=None):
    system.prepare_output()
    parser = build_parser()
    if not (sys.argv[1:] if argv is None else argv):
        parser.print_help(sys.stderr)
        sys.exit(2)
    args = parser.parse_args(argv)
    try:
        service.port()          # (a bad LOADCAP_PORT is said before anything is done)
        sys.exit(args.fn(args))
    except UsageError as e:
        print("loadcap %s" % e, file=sys.stderr)
        sys.exit(2)
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:     # (OSError: urllib's errors too)
        print("loadcap: %s" % connection_error_text(e), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        print("loadcap: %s" % e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
