"""`loadcap overlaps`: how often did the heavy commands of coding agents run at the same time on this computer?

For somebody who doesn't know yet whether loadcap is of any use to them. It reads the logs that Claude Code and Codex keep of
their own sessions, so it needs no coordinator, no settings and no day of waiting. It writes nothing, starts nothing and sends
nothing, and it prints no command line: only the hook's name for a command ("npm run build") and the name of its folder.

Three things it doesn't know, and says: how much a command really used (the logs don't have that; it takes the sizes that
`loadcap run` would ask for the first time), whether anything was slowed or killed, and what ran outside of the two agents.
Where a log leaves room for doubt, the command is left out or taken as shorter: better a run too few than one too many. How many were
left out is said too, and which of the others loadcap's hook would not have queued: it reads less than this does (past_line.py)."""
import calendar
import collections
import glob
import json
import os
import re
import time

from . import agent_hooks, agents, past_line, project_file, sysmon, system, usual_sizes
from .check import NAMES
from .job_words import count
from .run_wait import plain
from .top import short

LEAST_S = 10.0          # shorter ones don't hurt anybody (the hook leaves commands alone that were always shorter)
LONGEST_S = 6 * 3600.0  # what a log says to have run for longer was forgotten, or the computer slept
SHOWN = 5

# how: "hook" (loadcap's hook would have put it into the queue), "run" (it was started with `loadcap run`) or "". others: the call did
# other things too, and the log has only the time of all of it.
Ran = collections.namedtuple("Ran", "start end label cores gb folder agent exact how others")
# of the calls of LEAST_S or more, how many... doubtful: may have a heavy command that isn't in ran. light: ran some tests, say. endless: have
# or may have a heavy command, and the log doesn't say when it ended (of any length). scripts: ran a script, and what that did isn't in the log.
Found = collections.namedtuple("Found", "ran logs unread long doubtful light endless scripts")
# What a log says of one command. exact: is the start the real one? well: did the call end without an error? (False if that isn't known)
Asked = collections.namedtuple("Asked", "id start end line cwd exact well")


_STAMP = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(\.\d+)?Z$")


def _at(stamp):
    """2026-12-31T18:49:10.536Z -> seconds, or None"""
    m = _STAMP.match(stamp if isinstance(stamp, str) else "")
    return calendar.timegm(tuple(int(n) for n in m.groups()[:6])) + float(m.group(7) or 0) if m else None


# ------------------------------------------------------------------------------------------ which commands count
class Heavy(object):
    """What the agents' hook calls heavy. The answers are kept: an agent runs the same few commands again and again."""

    def __init__(self):
        self.hook, self.known = project_file.hook_part("pre_tool_use"), {}
        self.hook.find_loadcap = lambda: "/usr/local/bin/loadcap"       # (it may not be installed yet)

    def __call__(self, line, cwd, agent="claude", well=False, long=True):
        """(past_line.Seen, its largest heavy command as (label, cores, GB, folder, how) or None)"""
        key = line, cwd, agent, well, long
        if key not in self.known:
            seen = past_line.look(line, cwd, self.hook, well, long)
            self.known[key] = seen, self._largest(seen.hits, line, cwd, agent) if seen.hits else None
        return self.known[key]

    def _largest(self, hits, line, cwd, agent):
        """(`npm run lint && npm run build`: one after the other)"""
        hits = [(h[0], usual_sizes.all_cores() if h[1] == self.hook.ALL else min(h[1], os.cpu_count() or 1)) + h[2:] for h in hits]
        label, cores, gb, folder, queued = max(hits, key=lambda h: (h[2], h[1]))
        return label, cores, gb, folder or cwd, "run" if queued else "hook" if label in self._queues(line, cwd, agent) else ""

    def _queues(self, line, cwd, agent):
        """The labels of what the hook would put into the queue in this line: the hook itself says it, with the user's permission rules of today."""
        sizes, cores = [], os.cpu_count() or 1
        settings = {"max_cpu_cores": cores, "ram_total_gb": 1024.0, "ram_headroom_gb": 0.0, "finds_sizes": True}
        try:
            new = self.hook.rewrite(line, cwd, agent, env={}, settings=lambda: settings, sizes=sizes)
        except self.hook.UNREADABLE + (OSError, TypeError, AttributeError, KeyError):
            return []
        return [s[0] for s in sizes] if new else []


# -------------------------------------------------------------------------------------------- the agents' logs
def _rows(path, words):
    """The rows of a log that have one of these words in them. The rest, most of it, is not even parsed."""
    with open(path, "rb") as f:
        for raw in f:
            if any(w in raw for w in words):
                try:
                    row = json.loads(raw)
                except ValueError:          # (the agent is writing it just now)
                    continue
                if isinstance(row, dict):
                    yield row


_ENDED = re.compile(r"\s*<task-notification>.*?<tool-use-id>([^<]+)</tool-use-id>.*?<status>", re.S)
_ENDED_WELL = re.compile(r"<status>completed</status>(?!.*exit code [1-9])", re.S)
_BEHIND = "Command running in background with ID"
_NEVER_RAN = ("The user doesn't want to proceed with this tool use", "Permission to use ", "<tool_use_error>")      # (somebody said no, or a call beside it failed)
_LEFT = re.compile(r"(?<![&>|<])&(?![&>])")         # `npm run build &`: the call ends at once


def claude(path):
    """[Asked] from a log of Claude Code; end: None if it isn't known. Tried with 2.1.358 and 2.1.325."""
    asked, began, ended, behind, allowed, first, last = collections.OrderedDict(), {}, {}, set(), set(), None, 0.0
    well, never = set(), set()
    for row in _rows(path, (b'"tool_use"', b'"tool_result"', b'"call-started"', b"<task-notification>")):
        at, kind, said = _at(row.get("timestamp")), row.get("type"), row.get("message")
        if at is None:
            continue
        said = said.get("content") if isinstance(said, dict) else None
        if kind == "queue-operation":
            said = row.get("content")
        elif kind == "attachment":          # (how a subagent's log has it)
            said = (row.get("attachment") or {}).get("prompt")
        if kind == "call-started":          # when it began, after the person had allowed it and the calls before it were done
            first = at if first is None else first
            began[row.get("toolUseId")] = at
        elif isinstance(said, str):
            m = _ENDED.match(said)
            if m:                           # (a command in the background has ended)
                if m.group(1) not in ended and _ENDED_WELL.search(said):
                    well.add(m.group(1))
                ended.setdefault(m.group(1), at)
        else:
            for part in said or ():
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use" and part.get("name") == "Bash":
                    line = (part.get("input") or {}).get("command")
                    if isinstance(line, str) and part.get("id") not in asked:
                        asked[part.get("id")] = at, line, row.get("cwd") or "/"
                elif part.get("type") == "tool_result" and part.get("tool_use_id") in asked:
                    it, more, answer = part["tool_use_id"], row.get("toolUseResult"), (row.get("permissionDecision") or {}).get("decision")
                    if answer == "accept":
                        allowed.add(it)
                    if answer == "reject" or (part.get("is_error") and _text(part.get("content")).startswith(_NEVER_RAN)):
                        never.add(it)
                    elif (isinstance(more, dict) and more.get("backgroundTaskId")) or _text(part.get("content")).startswith(_BEHIND):
                        behind.add(it)      # (it runs on, and a notification says when it ended)
                    else:
                        ended.setdefault(it, at)
                        # (it calls it no error when a `grep` at the end of the line finds nothing)
                        if not part.get("is_error") and not (isinstance(more, dict) and more.get("returnCodeInterpretation")):
                            well.add(it)
    out = []
    for it, (at, line, cwd) in asked.items():
        # Older versions (2.1.325), and the logs of subagents, don't say when it began: the person may have been asked first. Of several calls
        # in one answer each waits for the one before. Where others have that row and this one doesn't, it never ran, unless it was allowed.
        exact = it in began
        if it in never or (not exact and first is not None and at >= first and it not in allowed):
            continue
        start, end = began[it] if exact else max(at, last), ended.get(it)
        last = last if it in behind or end is None else max(last, end)
        out.append(Asked("%s %s" % (it, at), start, end, line, cwd, exact, it in well))
    return out


def _text(content):
    """The beginning of what a tool answered: a text, or a list with texts."""
    if isinstance(content, list):
        content = content[0].get("text") if content and isinstance(content[0], dict) else None
    return content if isinstance(content, str) else ""


_WALL = re.compile(r'Wall time:? ([\d.]+) seconds|"duration_seconds": ?([\d.]+)')
_WELL = re.compile(r"Process exited with code 0\b|\"exit_code\": ?0\b")
_GOES_ON = re.compile(r"Process running with session ID (\d+)|Script running with cell ID (\w+)")
_SCRIPT = re.compile(r"""tools\.exec_command\(\s*\{(?:[^{}"'`]|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)*\}""")
_QUOTED = r"""["']?%s["']?\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)"""


def _quoted(name, text):
    """The value of a string in a piece of JavaScript, or None"""
    m = re.search(_QUOTED % name, text)
    if not m:
        return None
    try:
        return json.loads(m.group(1)) if m.group(1)[0] == '"' else re.sub(r"\\(.)", r"\1", m.group(1)[1:-1])
    except ValueError:
        return None


def _asked_of_codex(p):
    """[(command, folder or None)] that a call of Codex's shell tools starts"""
    if p.get("type") == "custom_tool_call":         # (a script: `await tools.exec_command({cmd: "npm test"})`)
        found = [(_quoted("cmd", s), _quoted("workdir", s)) for s in _SCRIPT.findall(str(p.get("input")))] if p.get("name") == "exec" else []
        more = str(p.get("input")).count("tools.exec_command(") - len(found) if p.get("name") == "exec" else 0
        return [f if f[0] else (None, None) for f in found] + [(None, None)] * max(0, more)         # (a command that the script puts together)
    try:
        given = json.loads(p.get("arguments") or "")
    except (TypeError, ValueError):
        return []
    line = given.get("cmd") or given.get("command") if isinstance(given, dict) else None
    if isinstance(line, list):                      # (["bash", "-lc", "npm test"])
        line = line[-1] if line else None
    return [(line, given.get("workdir"))] if isinstance(line, str) and p.get("name") in ("exec_command", "shell", "shell_command") else []


def codex(path):
    """The same from a log of Codex, with None for a command that can't be read. Tried with 0.180.0 and `exec_command`; its scripts and the two older tools only by their source."""
    out, open_calls, polls, going, folder = [], {}, {}, {}, "/"
    for row in _rows(path, (b"_call", b'"cwd"')):
        at, p = _at(row.get("timestamp")), row.get("payload")
        if at is None or not isinstance(p, dict):
            continue
        folder, kind, call = p.get("cwd") if isinstance(p.get("cwd"), str) else folder, str(p.get("type")), p.get("call_id")
        if kind in ("function_call", "custom_tool_call"):
            asked = _asked_of_codex(p)
            if asked:
                open_calls[call] = at, asked, folder
            elif p.get("name") in ("write_stdin", "wait"):
                m = re.search(r'"(?:session_id|cell_id)": ?"?(\w+)', str(p.get("arguments")))
                polls[call] = m and m.group(1)
        elif kind in ("function_call_output", "custom_tool_call_output"):
            text = p.get("output") if isinstance(p.get("output"), str) else json.dumps(p.get("output"))
            text = text[:2000]              # (what the tool itself says stands before the output of the command)
            goes_on, wall = _GOES_ON.search(text), _WALL.search(text)
            if call in open_calls:
                asked_at, asked, cwd = open_calls.pop(call)
                took = float(wall.group(1) or wall.group(2)) if wall else 0.0
                # Without the time of the question whether it may run. A forked session has the calls of the other one again, all
                # written at one moment: there the command would have begun before it was asked for.
                if not wall or at - took < asked_at - 1:
                    continue
                its = call, at - took, asked, cwd
                if goes_on:
                    going[goes_on.group(1) or goes_on.group(2)] = its
                    continue
            elif polls.get(call) in going and not goes_on:
                its = going.pop(polls[call])
            else:
                continue
            well = bool(_WELL.search(text)) and len(its[2]) == 1
            out += [Asked("%s %d" % (its[0], i), its[1], at, line, os.path.join(its[3], where or ""), True, well) for i, (line, where) in enumerate(its[2])]
    out += [Asked("%s %d" % (it, i), start, None, line, os.path.join(cwd, where or ""), True, False)
            for it, start, asked, cwd in going.values() for i, (line, where) in enumerate(asked)]
    return out


LOGS = {"claude": (claude, ("projects", "**", "*.jsonl")), "codex": (codex, ("sessions", "*", "*", "*", "rollout-*.jsonl"))}


def read(since):
    """-> Found: what the logs say since then"""
    ran, logs, unread, heavy, calls = {}, {}, 0, Heavy(), {}
    for name, (look, where) in LOGS.items():
        for path in sorted(glob.glob(os.path.join(glob.escape(agents.config_dir(name)), *where), recursive=True)):
            try:
                if os.path.getmtime(path) < since:
                    continue
                asked = look(path)
            except (OSError, ValueError, TypeError, AttributeError, KeyError):      # (another version may write something else)
                unread += 1
                continue
            logs[name] = logs.get(name, 0) + 1
            for it, start, end, line, cwd, exact, well in asked:
                long = end is not None and LEAST_S <= end - start <= LONGEST_S
                if start < since or (end is not None and not long and not (line and _LEFT.search(line))):
                    continue
                seen, hit = heavy(line, cwd, name, well, long) if line else (None, None)
                key = it.rpartition(" ")[0] if name == "codex" else it      # (several in one script of Codex count once)
                calls.setdefault(key, set()).add(
                    "endless" if (hit and seen.loose) or (end is None and seen and (hit or seen.hidden)) else "short" if not long else
                    "ran" if hit else "doubtful" if not seen or seen.hidden else "light" if seen.light else "script" if seen.script else "")
                # (the largest of them, as nobody knows if they ran side by side)
                if hit and long and not seen.loose and (key not in ran or ran[key].gb < hit[2]):
                    folder = os.path.basename(os.path.normpath(hit[3])) or hit[3]
                    ran[key] = Ran(start, end, hit[0], hit[1], hit[2], folder, name, exact, hit[4], seen.others)
    order = ("ran", "endless", "doubtful", "light", "script", "", "short")
    kinds = collections.Counter(min(k, key=order.index) for k in calls.values())
    return Found(sorted(ran.values()), logs, unread, sum(n for k, n in kinds.items() if k not in ("endless", "short")),
                 kinds["doubtful"], kinds["light"], kinds["endless"], kinds["script"])


# ---------------------------------------------------------------------------------------------------- the sums
def sums(ran, cores, gb):
    """How long several ran at once, and how long they would have asked for more than these cores and GB: by the usual sizes."""
    moments = sorted({t for r in ran for t in (r.start, r.end)})
    s = {"overlapped": set(), "together_s": 0.0, "over_s": 0.0, "over": set(), "most": 0, "worst": [], "worst_at": None, "wants": None}
    running, starts, nth, share = [], sorted(ran), 0, 0.0
    for t, after in zip(moments, moments[1:]):
        running = [r for r in running if r.end > t]
        while nth < len(starts) and starts[nth].start <= t:
            running.append(starts[nth])
            nth += 1
        if len(running) < 2:
            continue
        s["overlapped"].update(running)
        s["together_s"] += after - t
        s["most"] = max(s["most"], len(running))
        wants = sum(r.cores for r in running), sum(r.gb for r in running)
        if wants[0] > cores or wants[1] > gb:
            s["over_s"] += after - t
            s["over"].update(running)
        if max(wants[0] / cores, wants[1] / gb) > share:
            share, s["worst"], s["worst_at"], s["wants"] = max(wants[0] / cores, wants[1] / gb), list(running), t, wants
    return s


def left_out(found):
    """What isn't in the numbers, and what that means. All but the last mean that there may have been more."""
    out = []
    if found.doubtful:
        out += ["%s of %d s or more can't be judged. A build or test may have run there, but perhaps a command before it failed," % (
                    count(found.doubtful, "call"), LEAST_S),
                "or a program that loadcap doesn't know stood in front of it, or its folder is gone. Not in these numbers."]
    if found.endless:
        out += ["For %s that may have run a build or test the log doesn't say when that ended: it was left running with" % count(found.endless, "more call"),
                "`&`, for example. Not in these numbers."]
    if found.scripts:
        out += ["%s ran a script, such as `bash ci.sh`. The log doesn't say what that started, and loadcap's hook doesn't look into" % count(found.scripts, "more call"),
                "scripts either."]
    if found.light:
        out += ["%s ran a build or test tool in a way that loadcap takes for light, such as the tests of one file." % count(found.light, "more call"),
                "Its hook doesn't queue those, however long they take."]
    return out


def by_the_queue(ran, over_s, cores, gb):
    """What loadcap's hook would have done with these. It reads less than this command does, and what it can't read it leaves alone."""
    queued = [r for r in ran if r.how]
    already, others = sum(r.how == "run" for r in ran), len(ran) - len(queued)
    out = []
    if already:
        out += ["%d of the %d went through `loadcap run`, and may have waited there." % (already, len(ran))]
    if others:
        out += ["loadcap's hook would have queued %s of %s and left %d alone, so without a wait: it doesn't change lines" % (
                    len(queued) - already or "none", "the others" if already else "them", others),
                "with a heredoc, a loop, a script or a time limit, for example, and it keeps to your permission rules."]
    if not over_s:
        return out
    s = sums(queued, cores, gb)["over_s"] if others else over_s
    if not queued:
        out += ["So with its hook alone, loadcap would have changed nothing here."]
    elif s:
        out += ["%s loadcap lets some wait for their turn." % ("There" if not others else "Of those in the queue alone, some wanted too much together for %s. There" % short(s))]
    else:
        out += ["By these sizes, those in the queue alone always had room: with its hook alone, loadcap would have changed nothing here."]
    return out + (["What you or your agent start with `loadcap run -- <command>` is queued in any line."] if not s else [])


def lines(found, days, cores, gb):
    """What it prints."""
    ran, many = found.ran, "in the last %s" % count(days, "day")
    if not found.logs:
        return ["No logs of Claude Code or Codex from this user %s%s." % (many, " that loadcap can read" if found.unread else ""),
                "So this can't tell whether your agents get in each other's way. To see a job wait: loadcap start, then loadcap doctor."]
    read_ = " and ".join("%s of %s" % (count(n, "log"), NAMES[a]) for a, n in sorted(found.logs.items()))
    out = ["Read on this computer: %s, written %s. Nothing was changed or sent.%s" % (
        read_, many, " %s could not be read." % count(found.unread, "more log") if found.unread else ""), ""]
    more, sure = left_out(found), not (found.doubtful or found.endless or found.scripts or found.unread)
    more = [""] + more if more else []
    if not ran and sure:
        return out + ["No heavy command (builds, tests and the like) of %d s or more is in them. For these agents loadcap would have had nothing to do." % LEAST_S] + more
    if not ran:
        return out + ["No call of %d s or more is in them that ran a heavy command (builds, tests and the like) for sure. That doesn't mean" % LEAST_S,
                      "that you don't need loadcap: this command could not tell."] + more
    from .core.config import default_ram_headroom_gb
    keeps = default_ram_headroom_gb(gb)     # (what the queue leaves free: two builds of 4 GB take turns on 8 GB)
    s = sums(ran, cores, gb - keeps)
    out += ["In short: %s%s" % (
        "%d heavy commands wanted more at the same time than this computer has free, for %s." % (len(s["over"]), short(s["over_s"])) if s["over"] else
        "heavy commands ran at the same time, but there was room for them." if s["overlapped"] else "no two heavy commands ran at the same time.",
        "" if sure else " Not all calls could be judged."), ""]
    out += ["%s of %d s or more ran heavy commands (builds, tests and the like), %s in all." % (count(len(ran), "call"), LEAST_S, short(sum(r.end - r.start for r in ran)))]
    others = sum(r.others for r in ran)
    out += ["In %s of them other commands ran too, and the log has only the time of the whole call." % ("all" if others == len(ran) else others)] if others else []
    if not s["overlapped"]:
        return out + ["None ran at the same time as another. " + (
            "For these you don't need loadcap: none would have waited for another." if sure else "But not all could be judged, so this doesn't mean that you don't need loadcap.")] + more
    unsure = sum(not r.exact for r in s["overlapped"])
    out += ["%d of them ran while another one did, for %s in all; at most %d at once." % (len(s["overlapped"]), short(s["together_s"]), s["most"])]
    out += ["For %d the log doesn't say when the command itself began: if you were asked first, that time counts too." % unsure] if unsure else []
    out += ["",
            "The fullest moment, %s:" % time.strftime("%a %d %b, %H:%M", time.localtime(s["worst_at"]))]
    worst = sorted(s["worst"], key=lambda r: -r.gb)
    out += ["  %s in %s (%s)" % (r.label, plain(r.folder, 60), NAMES[r.agent]) for r in worst[:SHOWN]]
    out += ["  and %d more" % (len(worst) - SHOWN)] if len(worst) > SHOWN else []
    out += ["  Usual for these: %g cores and %g GB together. This computer has %s and %g GB," % (s["wants"] + (count(cores, "core"), round(gb, 1))),
            "  of which loadcap keeps %g GB free." % keeps, ""]
    if s["over"]:
        out += ["For %s, %s together wanted more than that leaves, by these sizes. Whether anything was slowed or" % (short(s["over_s"]), count(len(s["over"]), "call")),
                "killed is not in the logs, and the sizes are only the usual ones."]
    else:
        out += ["By these sizes there was room for all of them, unless other programs held it: loadcap would hardly have changed anything."]
    return out + by_the_queue(ran, s["over_s"], cores, gb - keeps) + more


def set_up():
    """The agents whose commands loadcap queues already. Their logs don't say which ones, and a wait looks like a slow build."""
    out = []
    for name in LOGS:
        try:
            if agent_hooks.installed(name):
                out.append(NAMES[name])
        except (agent_hooks.HookFileError, OSError, ValueError):
            pass
    return out


def main(args):
    found = read(time.time() - args.days * 86400.0)
    for line in lines(found, args.days, os.cpu_count() or 1, sysmon.total_gb()):
        print(line)
    if system.WINDOWS and found.logs:
        print("\nOn Windows this misses commands: what Claude Code runs in PowerShell is not looked at.")
    if set_up():
        print("\nloadcap's hook is set up for %s. The logs don't say which commands it has queued, and a wait counts as running here:\n"
              "what the queue did is in `loadcap report`." % " and ".join(set_up()))
    return 0
