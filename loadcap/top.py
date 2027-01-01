"""`loadcap top`: who owns what and why something waits, live. The running jobs with what they asked for, use and may use, then
the waiting ones with their place and reason.

Plain ANSI, no curses: Python's curses can't be relied on for wide characters on macOS. view() turns GET /state into rows,
lines() turns rows into text; both are pure. Screen is all that touches the terminal, and it always puts it back.

The name of a job is the last column: a terminal that shows Arabic from right to left, or an emoji wider than we think, then
moves nothing else.
"""
import http.client
import os
import re
import select
import signal
import socket
import sys
import time
import unicodedata

from . import job_words, limits_cmd, run_limits, run_nested, run_wait

EVERY_S = 2.0               # between two looks at the coordinator
NAME = 16                   # columns that the name of a job always has: the others get narrower or go (layout)
HELP = "up/down choose  p pause/resume  s stop  c cancel  +/- priority  q quit"
SHORT_HELP = "p pause  s stop  c cancel  +/-  q quit"
COVERS = "only jobs started through loadcap, not the editor or the agents themselves"
SHORT_COVERS = "only jobs started through loadcap"
UNITS = "c = cores, G = GB"
OLDER = "USED is empty: the coordinator is older than this command. Restart it: loadcap shutdown, then loadcap start"


# ------------------------------------------------------------------------------------------- numbers of a job
class Agents(object):
    """Which coding agent started a job: GET /state doesn't say it."""

    def __init__(self):
        self.known = {}         # job id: its agent or None

    def of(self, job):
        """The coding agent that started this `loadcap run` ("claude", "codex"), or None: it is above it in the process tree."""
        if job["id"] not in self.known:
            try:
                self.known[job["id"]] = self._look(job)
            except Exception:       # (a name that is missing is no reason to show nothing)
                self.known[job["id"]] = None
        return self.known[job["id"]]

    @staticmethod
    def _look(job):
        import psutil
        from . import leftover_kinds, process_id
        if not job.get("waiter_pid") or process_id.is_gone(job["waiter_pid"], job.get("waiter_birth")):
            return None
        for p in psutil.Process(job["waiter_pid"]).parents():
            try:
                found = leftover_kinds.agent(p.cmdline(), p.exe())
            except psutil.Error:
                continue
            if found:
                return found
        return None


BUILD_FOLDER = re.compile(r"_?build$|cmake-build-|out$")      # `cd build && ninja`: in every project it has this name


def folders(jobs):
    """{job id: its folder's name}. With the folders above it that tell two of the same name apart: `agent-b/packages/web` in worktrees.
    A build folder always has the one above it, `app/build`."""
    paths = {j["id"]: tuple(w for w in re.split(r"[/\\]", j.get("cwd") or "") if w) for j in jobs}
    names, every = {}, set(paths.values())
    for p in every:
        same, n = [q for q in every if q != p and q[-1:] == p[-1:]], 2 if BUILD_FOLDER.match((p or ("",))[-1]) else 1
        while any(q[-n:] == p[-n:] for q in same):
            n += 1
        names[p] = run_wait.plain("/".join(p[-n:]), 60) or None
    return {i: names[p] for i, p in paths.items()}


def apart(jobs):
    """{job id: " in agent-b"} for jobs of one name in several folders, as when agents build in worktrees; "" for the others."""
    names = folders(jobs)
    return {j["id"]: " in %s" % names[j["id"]] if names[j["id"]] and any(
        k.get("label") == j.get("label") and names[k["id"]] != names[j["id"]] for k in jobs) else "" for j in jobs}


# --------------------------------------------------------------------------------------------- state -> rows
def _now(st):
    """The settings with the limits in force now (a rule by situation can make them lower)."""
    return dict(st.get("settings") or {}, **(st.get("limits") or {}).get("now") or {})


def _job_row(st, active, lease, session, agent, folder, by, now):
    """active: (job, state, position, reason) of cli._active_jobs. by: who holds what it waits for."""
    j, state, position, reason = active
    queued = state == "queued" or (lease.get("status") == "queued" and not j.get("pid"))        # (paused while it waits)
    use = j.get("use") or {}            # (null for a job that holds no local lease)
    name = run_wait.plain(session.get("name"), 60)
    row = _row(lease, session, now, queued, id=j["id"], name=run_wait.plain(j.get("label"), 200) or j["id"], state=state,
               # (a session that nobody named has the name of the folder)
               agent=agent, session_name=name if name != (folder or "").split("/")[-1] else None, folder=folder,
               limit=(j.get("max_cpu"), j.get("max_ram")), position=position, shown=job_words.shown(j, state))
    if not queued:
        # (all its leases together, as in `loadcap status`)
        row["asked"] = (use.get("asked_cpu_cores", row["asked"][0]), use.get("asked_ram_gb", row["asked"][1]))
        row["used"] = (use.get("used_cpu_cores"), use.get("used_ram_gb"))
        # (since a Resume, if there was one: running_since. Before the first start that is when it got in line)
        since = max(j["started_at"], j.get("running_since") or 0) if j.get("started_at") else lease.get("granted_at") or j.get("created_at") or now
        row["for_s"] = max(0.0, now - since)
    row["notes"] = _why_there(j, queued, state, position, reason, by, now) + _about_use(st, j, use, row["asked"][0])
    if lease.get("slots") and not queued and not j.get("paused"):
        row["notes"].append("holds %s" % run_wait.plain(", ".join(lease["slots"]), 100))
    return row, queued


def _why_there(j, queued, state, position, reason, by, now):
    """Notes: why it is paused, stopped or waiting."""
    left, notes = job_words.after_stop(j), []
    if j.get("paused"):
        notes = run_wait.paused_parts(j["paused"], j["id"], now)
    elif j.get("reason") not in (None, "", "user") and not (queued and state == "paused" and reason):
        notes = [run_wait.held_by(j["reason"])]
    ends = run_wait.ends(reason) if queued and state != "paused" else None
    notes = ([left] if left else []) + notes + [n for n in (run_wait.unwaited(j.get("unwaited"), j["id"]), reason, ends) if n]
    if reason and queued and by and "held by" not in reason:          # (one that waits for a slot says it already)
        notes.append("held by %s%s%s" % (run_wait.holder(by[0]), " (paused)" if by[0].get("state") == "paused" else "",
                                           " and %d more" % (len(by) - 1) if len(by) > 1 else ""))
    elif queued and not reason:
        notes.append("waiting for the jobs ahead of it" if (position or 1) > 1 else "waiting")
    return notes


def _about_use(st, j, use, asked_cores):
    """Notes: its own limits that nobody holds, and when it uses far more than it asked for."""
    notes = run_limits.not_held(j)
    over = ["%s %g" % (flag, use[k]) for flag, k in (("--cpu", "over_cpu_cores"), ("--ram", "over_ram_gb")) if use.get(k)]
    if over:
        notes.append("uses far more than it asked for: next time " + " ".join(over))
        can = run_limits.over_now(j, use.get("used_ram_gb") if use.get("over_ram_gb") else None,
                                  asked_cores if use.get("over_cpu_cores") else None, (st.get("mac") or {}).get("ram_total_gb"))
        notes += ["now: " + can[0]] + can[1:] if can else []
    return notes


def view(st, active, agents, now, held=None):
    """st: GET /state. active: cli._active_jobs(st), so that a job's state, place and reason are those of `loadcap status`.
    held: {lease id: held_by of GET /leases}, whose end lets the waiting leases start.
    -> {"head": [parts, ...], "running": [row], "waiting": [row]}"""
    sessions = {s["id"]: s for s in st.get("sessions") or []}
    leases = [l for l in st.get("leases") or [] if l.get("status") in ("granted", "queued")]
    of_job = {l["job_id"]: l for l in leases if l.get("job_id")}
    folder_of = folders([a[0] for a in active])
    running, waiting = [], []
    for a in active:
        l = of_job.get(a[0]["id"]) or {}
        row, queued = _job_row(st, a, l, sessions.get(a[0].get("session_id")) or {}, agents.of(a[0]), folder_of[a[0]["id"]],
                               (held or {}).get(l.get("id")), now)
        (waiting if queued else running).append(row)
    for l in run_nested.left(st):
        running.append(_row(l, sessions.get(l.get("session_id")) or {}, now, False, name="(left in the background by %s)" % l["job_id"],
                            state="running"))
    for l in leases:            # a lease that an agent holds or waits for without a job: it counts for the caps too
        if not l.get("job_id"):
            s, queued = sessions.get(l.get("session_id")) or {}, l["status"] == "queued"
            place = next((q["position"] for q in st.get("queue") or [] if q["id"] == l["id"]), None)
            (waiting if queued else running).append(_row(
                l, s, now, queued, name="(asked for without a job)", state="queued" if queued else "running",
                session_name=run_wait.plain(s.get("name"), 60), position=place, notes=[run_wait.said(l.get("reason") or "waiting")] if queued else []))
    waiting.sort(key=lambda r: r["position"] or 1e9)
    # (a coordinator from before the upgrade says nothing about use: a dash alone would look like a fault)
    old = [OLDER] if any("use" not in a[0] for a in active) else []
    guard = run_wait.guard_words(st.get("guard") or {})[1:]
    guard = [["memory guard: " + guard[0]] + guard[1:]] if guard else []
    n = job_words.counts([a[0] for a in active], leases)
    jobs = ["jobs: " + job_words.count_line(n) if any(n.values()) else "jobs: none"]
    return {"head": [_machine(st, leases), _caps(st)] + guard + [jobs, old], "running": running, "waiting": waiting}


def _row(lease, session, now, queued, **more):
    since = lease.get("waiting_since") or lease.get("created_at") if queued else lease.get("granted_at")
    return dict({"id": None, "session": session.get("id"), "agent": None, "session_name": None, "folder": None, "priority": session.get("priority"),
                 "asked": (lease.get("cpu_cores"), lease.get("ram_gb")), "used": (None, None), "limit": (None, None),
                 "for_s": max(0.0, now - (since or now)), "position": None, "notes": [], "shown": more.get("state")}, **more)


def _num(v, digits=1):
    return "?" if v is None else ("%.*f" % (digits, v)).rstrip("0").rstrip(".") if digits else "%.0f" % v


def _machine(st, leases):
    mac = st.get("mac") or {}
    held = [l for l in leases if l["status"] == "granted" and l.get("backend") == "mac"]
    return ["CPU %s%% of %s cores (%g asked for)" % (_num(mac.get("cpu_pct"), 0), mac.get("cores", "?"),
                                                    sum(l.get("cpu_cores") or 0 for l in held)),
            "%s of %s GB free (%g asked for)" % (_num(mac.get("ram_available_gb")), _num(mac.get("ram_total_gb"), 0),
                                                round(sum(l.get("ram_gb") or 0 for l in held), 1)),
            "swap %s MB" % _num(mac.get("swap_used_mb"), 0)]


def _caps(st):
    limits, s = st.get("limits") or {}, _now(st)
    cap, heat, guard = st.get("cpu_cap") or {}, st.get("heat") or {}, st.get("guard") or {}
    out = []
    for (k, (most, mine, _cap)), unit, rest in zip(limits_cmd.totals(st).items(), ("cores", "GB"), ("all there are", "the rest stays free")):
        out.append((run_wait.cores(most) if unit == "cores" else run_wait.ram_limit(most)) + ("" if mine else " (%s)" % rest))
    if s.get("max_mac_jobs"):
        out.append(job_words.count(s["max_mac_jobs"], "job") + " at once")
    out[0] = "queue totals: " + out[0]          # (parts of their own: a narrow terminal shows them below each other)
    rules = [r["when"] for r in limits.get("rules") or [] if r.get("in_force")]
    if rules:
        out.append("rules in force: when %s" % ", when ".join(rules))
    for k, c, only in (("cpu_cap_pct", cap, ""), ("jobs_cap_pct", cap.get("jobs") or {}, ", jobs only")):
        if c.get("limit_pct"):
            by = (limits.get("by") or {}).get(k)
            out.append("live CPU target %d%%%s%s" % (c["limit_pct"], only, " (when %s)" % by if by else ""))
    if heat.get("limit_rpm"):
        out.append("fans at most %d RPM" % heat["limit_rpm"])
    if s.get("ram_headroom_gb") is not None:
        out.append("%g GB stay free" % s["ram_headroom_gb"])
    if guard.get("status") == "tripped":
        out.append("memory guard active: %s" % run_wait.guard_words(guard)[0])
    return out


# --------------------------------------------------------------------------------------------- rows -> lines
def _wide(c):
    if unicodedata.combining(c) or unicodedata.category(c) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def width(text):
    """Columns that a text takes in a terminal."""
    return sum(map(_wide, text))


def cut(text, columns):
    """The text in at most so many columns, with ".." where something was left out."""
    if width(text) <= columns:
        return text
    out, n = "", 0
    for c in text:
        n += _wide(c)
        if n > max(0, columns - 2):
            break
        out += c
    return out.rstrip() + ".."[:max(0, columns)]


def pad(text, columns):
    text = cut(text, columns)
    return text + " " * (columns - width(text))


def short(seconds):
    """A duration in at most 6 columns."""
    s = max(0, int(seconds))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm%02ds" % (s // 60, s % 60)
    return "%dh%02dm" % (s // 3600, s % 3600 // 60) if s < 100 * 3600 else "%dd" % (s // 86400)


def fold(parts, columns, between=" | ", wrap=False):
    """The parts in as few lines as they fit in, never cut in the middle of one that would fit on a line."""
    out = []
    for p in parts:
        if out and width(out[-1]) + len(between) + width(p) <= columns:
            out[-1] += between + p
        elif wrap and width(p) > columns:
            # What a job waits for can be a long sentence, and a pause can name several slots. Keep each command together with its job id.
            out.extend(fold(re.findall(r"`[^`]+`|\S+", p), columns, " "))
        else:
            out.append(cut(p, columns))
    return out


def _size(pair, digits=None):
    """(cores, GB) in short. What is not known is left out, and never shown as zero."""
    one = (lambda v: "%g" % round(v, 1)) if digits is None else (lambda v: "%.*f" % (digits, v))  # noqa: E731
    return " ".join(one(v) + unit for v, unit in zip(pair, "cG") if v is not None)


def _who(r, columns=1000):
    """The agent and its session. Where there is no room for both: the agent."""
    both = " ".join(filter(None, (r["agent"], r["session_name"] and ("(%s)" if r["agent"] else "%s") % r["session_name"])))
    return both if columns > 8 or not r["agent"] else r["agent"]


def layout(v, columns, ids):
    """Which columns the two tables have, and how wide they are: {column: width}. What matters least gives way first, until
    the name of a job has its NAME columns."""
    rows = v["running"] + v["waiting"]
    out = {"place": 2, "agent": max([8] + [min(20, width(_who(r))) for r in rows]), "folder": 24 if columns >= 110 else 14,
           "asked": 9, "used": 10, "time": 6, "prio": 4}
    if ids:
        out["id"] = 14
    if any(_size(r["limit"]) for r in v["running"]):
        out["limit"] = max([5] + [len(_size(r["limit"])) for r in v["running"]])
    for k, width_ in (("folder", 8), ("agent", 8), ("folder", 0), ("agent", 0), ("limit", 0), ("prio", 0), ("used", 0), ("time", 0), ("asked", 0)):
        if all(2 + sum(out[c] + 1 for c in out if c in SHAPE[which]) + NAME <= columns for which in SHAPE):
            break
        out[k] = min(width_, out.get(k, 0))
        if not out[k]:
            del out[k]
    return out if rows else {}


TITLES = {"id": "ID", "place": "NO", "agent": "AGENT", "folder": "FOLDER", "asked": "ASKED", "used": "USED", "limit": "LIMIT",
          "time": "TIME", "prio": "PRIO", "name": "JOB"}
SHAPE = {"running": ("id", "agent", "folder", "asked", "used", "limit", "time"),
         "waiting": ("id", "place", "agent", "folder", "asked", "prio", "time")}


def lines(v, columns, ids=False):
    """ids: with the ids that `loadcap stop` and the others take.
    -> [(kind, text, row)]. kind: head, about, title, columns, row or note; row: which one of running + waiting it belongs to."""
    out = [("head", l, None) for parts in v["head"] for l in fold(parts, columns)]
    out += [("about", l, None) for l in fold([COVERS if columns >= width(COVERS) else SHORT_COVERS, UNITS], columns)]
    wide = layout(v, columns, ids)

    def table(which, cells):
        text = "".join(pad(cells.get(k) or "-", wide[k]) + " " for k in SHAPE[which] if k in wide)
        return cut("  " + text + cells["name"], columns).rstrip()

    number = 0
    for which, title in (("running", "Running, paused or stopped"), ("waiting", "In the queue")):
        out += [("title", "", None), ("title", cut(title + ("" if v[which] else ": nothing"), columns), None)]
        if v[which]:
            out.append(("columns", table(which, dict(TITLES, time="WAITED") if which == "waiting" else TITLES), None))
        for r in v[which]:
            state = None if r["shown"] in ("running", "queued") else r["shown"].replace("_", " ")
            # (in front of the name if that leaves it its room, else below)
            beside = state and columns - 2 - sum(wide[k] + 1 for k in SHAPE[which] if k in wide) - len(state) - 3 >= NAME
            out.append(("row", table(which, {
                "id": r["id"], "place": r["position"] and str(r["position"]), "agent": _who(r, wide.get("agent", 0)),
                "folder": r["folder"], "asked": _size(r["asked"]), "used": _size(r["used"], 1), "limit": _size(r["limit"]),
                "prio": r["priority"] and str(r["priority"]), "time": short(r["for_s"]),
                "name": "[%s] %s" % (state, r["name"]) if beside else r["name"]}), number))
            # (who holds what it waits for has a line of its own when the reason takes the whole width)
            notes = ([state] if state and not beside and not "".join(r["notes"][:1]).startswith(state) else []) + r["notes"]
            out += [("note", "      " + l, number) for l in fold(notes, columns - 6, ", ", wrap=True)]
            number += 1
    return out


def window(rows, height, chosen):
    """The part of lines() that fits: around the chosen job, which is always there, and above it the machine. In a small window
    first the lines that only explain go, then what doesn't fit in the upper half or crowds out the chosen job's notes."""
    top = [l for l in rows if l[0] in ("alert", "head", "about")]
    rest = rows[len(top):]
    if len(top) + len(rest) > height:
        top = [l for l in top if l[0] != "about"]
    if len(top) + len(rest) > height:
        top = top[:max(height // 2, height - len(rest))]
    rest, room = rest[1:] if not top else rest, height - len(top)
    if len(rest) <= room:
        return top + rest
    at = [i for i, l in enumerate(rest) if l[2] == chosen] or [0]
    if chosen is not None and len(at) > room:
        # Wrapped pause notes can put the commands below the screen. Keep at least the alert or first machine line.
        top = top[:max(1, height - len(at))]
        room = height - len(top)
    first = max(0, min(at[-1] + 2 - room, at[0], len(rest) - room))
    return top + rest[first:first + room]


# ------------------------------------------------------------------------------------------------ the terminal
STYLE = {"alert": "\x1b[1;7m", "title": "\x1b[1m", "columns": "\x1b[2m", "note": "\x1b[2m"}
KEYS = {"\x1b[A": "up", "\x1bOA": "up", "k": "up", "\x1b[B": "down", "\x1bOB": "down", "j": "down",
        "\x1b[H": "home", "\x1bOH": "home", "\x1b[1~": "home", "\x1b[7~": "home", "g": "home",
        "\x1b[F": "end", "\x1bOF": "end", "\x1b[4~": "end", "\x1b[8~": "end", "G": "end",
        "\x1b[5~": "page_up", "\x1b[6~": "page_down", "=": "+", "_": "-", "\x03": "q", "Q": "q"}
STEPS = {"up": -1, "down": 1, "page_up": -10, "page_down": 10}


def keys_in(text):
    """What was typed, as a list of keys. An escape sequence that means nothing here is dropped whole."""
    return [KEYS.get(k, k) for k in re.findall(r"\x1b[\[O][0-9;]*[A-Za-z~]|[^\x1b]", text)
            if k in KEYS or not k.startswith("\x1b")]


class Screen(object):
    """`with Screen() as s:` the terminal's second page, keys without Enter. However it is left, all of that is undone."""

    def __enter__(self):
        import termios
        import tty
        self.fd, self.signals = sys.stdin.fileno(), {}
        self.saved = termios.tcgetattr(self.fd)

        def leave(signum, _frame):
            raise SystemExit(128 + signum)
        try:
            for s in (signal.SIGTERM, signal.SIGHUP):
                self.signals[s] = signal.signal(s, leave)
            self.signals[signal.SIGTSTP] = signal.signal(signal.SIGTSTP, signal.SIG_IGN)    # (Ctrl-Z would leave it half done)
            tty.setcbreak(self.fd)
            self.write("\x1b[?1049h\x1b[?25l\x1b[?7l")          # second page, no cursor, no line wrap
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc):
        import termios
        try:
            self.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
        except (OSError, ValueError):       # (the terminal is gone)
            pass
        try:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        except (OSError, termios.error):
            pass
        for s, was in self.signals.items():
            signal.signal(s, was)

    @staticmethod
    def write(text):
        sys.stdout.write(text)
        sys.stdout.flush()

    @staticmethod
    def size():
        try:
            n = os.get_terminal_size(sys.stdout.fileno())
            return max(20, n.columns or 80), max(6, n.lines or 24)
        except (OSError, ValueError):       # (no terminal there; ValueError: Windows, or a stdout that is closed)
            return 80, 24

    def show(self, rows, chosen, foot):
        columns, height = self.size()
        out = []
        for kind, text, row in window(rows, height - 1, chosen):
            if kind == "row" and row == chosen:
                out.append("\x1b[7m%s\x1b[0m" % pad(">" + text[1:], columns))
            else:
                out.append("%s%s\x1b[0m" % (STYLE.get(kind, ""), text))
        out += [""] * (height - 1 - len(out))
        self.write("\x1b[H" + "".join(l + "\x1b[K\r\n" for l in out) + "\x1b[1m%s\x1b[0m\x1b[K" % cut(foot, columns - 1))

    def keys(self, seconds):
        if not select.select([self.fd], [], [], seconds)[0]:
            return []
        got = os.read(self.fd, 256)
        return keys_in(got.decode("utf-8", "replace")) if got else ["q"]        # (nothing to read: the terminal has gone)


# ------------------------------------------------------------------------------------------------ what it does
class Top(object):
    """Which job is chosen, the open question, and what a key does. api, active: cli.api, _active_jobs."""

    def __init__(self, api, active, error_text):
        self.api, self.active, self.error_text = api, active, error_text
        self.agents, self.v, self.at = Agents(), None, None
        self.id = self.name = None  # the chosen job: by its id, because the rows move
        self.gone = None            # the name of the one that was chosen and has ended, until the next key
        self.asking = None          # (action, job id, name) until y or n
        self.message = ""

    def look(self):
        st = self.api("GET", "/state", timeout=3)
        if not isinstance(st, dict) or not isinstance(st.get("jobs"), list):
            raise ValueError("what answers there is not loadcap")
        held = {}
        if st.get("queue"):         # (who holds them up is not in the state)
            try:
                held = {l["id"]: l.get("held_by") for l in self.api("GET", "/leases", timeout=3) if l.get("status") == "queued"}
            except socket.timeout:
                held = None         # the jobs, their places and reasons are still in the reply to /state
        self.v, self.at = view(st, self.active(st), self.agents, time.time(), held), time.monotonic()
        if held is None:
            self.v["head"].append(["timed out checking which jobs hold up the queue"])

    def rows(self):
        return self.v["running"] + self.v["waiting"]

    def chosen(self):
        """The number of the chosen row; the first one that is a job, if that has gone."""
        jobs = [i for i, r in enumerate(self.rows()) if r["id"]]
        at = next((i for i in jobs if self.rows()[i]["id"] == self.id), jobs[0] if jobs else None)
        now = None if at is None else self.rows()[at]["id"]
        if self.id and now != self.id:
            self.gone = self.name
        self.id, self.name = now, None if at is None else self.rows()[at]["name"]
        return at

    def key(self, k):
        """-> False to quit"""
        if self.asking:
            (action, jid, name), self.asking = self.asking, None
            self.message = ""
            if k in ("y", "Y"):
                self.do(action, jid, name)
            return True
        self.message = ""
        if k == "q":
            return False
        at = self.chosen()
        gone, self.gone = self.gone, None
        if at is None:
            return True
        row, jobs = self.rows()[at], [r["id"] for r in self.rows() if r["id"]]
        if k in ("home", "end"):
            self.id = jobs[0] if k == "home" else jobs[-1]
        elif k in STEPS:
            n = jobs.index(row["id"]) + STEPS[k]
            self.id = jobs[max(0, min(len(jobs) - 1, n))]
        elif gone and k in ("p", "+", "-"):      # (typed for that one, maybe. Stop and Cancel ask, with the name)
            self.message = "'%s' has ended; chosen now: '%s'" % (cut(gone, 25), cut(row["name"], 25))
        elif k == "p":
            self.do("resume" if row["state"] in ("paused", "pausing", "needs_relaunch") else "pause", row["id"], row["name"])
        elif k in ("s", "c"):
            self.asking = ("stop" if k == "s" else "cancel", row["id"], row["name"])
        elif k in ("+", "-"):
            self.priority(row, -1 if k == "+" else 1)
        return True

    def do(self, action, jid, name):
        # (by its name: the ids are not on this screen)
        self._try(lambda: "'%s': %s" % (cut(name, 30), job_words.act(self.api, action, jid).split("\n")[0].partition(": ")[2]))

    def priority(self, row, step):
        new = min(3, max(1, (row["priority"] or 2) + step))
        if not row["session"]:
            self.message = "this job has no session, so it has no priority"
            return

        def change():
            jobs = sum(1 for r in self.rows() if r["session"] == row["session"])
            name = row["name"] if jobs == 1 else row["session_name"] or row["folder"] or "?"
            return job_words.set_priority(self.api, row["session"], new, cut(name, 30), jobs)
        self._try(change)

    def _try(self, act):
        try:
            self.message = act()
        except (OSError, http.client.HTTPException, ValueError) as e:
            self.message = "that did not work: %s" % run_wait.plain(self.error_text(e), 200)

    def alert(self, problem, columns):
        """The first line while the coordinator doesn't answer: what is shown is never like an empty queue, or as if it were now."""
        words = "NO ANSWER for %s: what you see is old" % run_wait.ago(time.monotonic() - self.at)
        return [("alert", cut(words, columns), None)] if problem else []

    def foot(self, problem, columns):
        if self.asking:             # (the keys are there however long the name is)
            ask = self.asking[0].capitalize() + " '%s'? y / n"
            if columns - width(ask % "") < 4:  # leave room for a wide character and ".."
                ask = ask.replace("y / n", "y/n")
            return ask % cut(self.asking[2], min(40, columns - width(ask % "")))
        if problem or self.message:         # (what the last key did may be over by now: the problem isn't)
            return problem or self.message
        return HELP if columns >= len(HELP) else SHORT_HELP


def once(top):
    top.look()
    print("\n".join(text for _kind, text, _row in lines(top.v, 10 ** 6, ids=True)))
    return 0


def live(top):
    top.look()                  # (an error here is said as for any other command, on the ordinary page)
    problem, due = None, time.monotonic() + EVERY_S
    with Screen() as screen:
        while True:
            if time.monotonic() >= due:
                try:
                    top.look()
                    problem = None
                except (OSError, http.client.HTTPException, ValueError) as e:
                    problem = run_wait.plain(top.error_text(e), 200)
                due = time.monotonic() + EVERY_S
            columns = screen.size()[0]
            screen.show(top.alert(problem, columns) + lines(top.v, columns), top.chosen(), top.foot(problem, columns - 1))
            for k in screen.keys(max(0.05, min(0.5, due - time.monotonic()))):
                if not top.key(k):
                    return 0
                due = min(due, time.monotonic() + 0.1) if k in "psc+-yY" else due


def main(args, api, active, error_text):
    top = Top(api, active, error_text)
    if args.once or not (sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()):
        return once(top)
    if os.environ.get("TERM", "") in ("", "dumb"):
        print("loadcap top: one look only, because TERM is %s: the live view with its keys needs a terminal that can move the cursor"
              % (os.environ.get("TERM") or "not set"), file=sys.stderr)
        return once(top)
    try:
        import termios  # noqa: F401
    except ImportError:         # (Windows)
        print("loadcap top: one look only: the live view with its keys is for macOS and Linux", file=sys.stderr)
        return once(top)
    try:
        return live(top)
    except KeyboardInterrupt:
        return 0
