"""Named slots: things that only so many jobs may use at once, such as a simulator, a port or a test database.

`loadcap run --slot NAME` (the client's side) and `loadcap slots`. Who gets a slot is decided in core/slots.py: a slot is
part of the lease, given together with its cores and memory, and it ends with it."""
import argparse
import json
import re
import sys
import time
import urllib.error

from . import run_wait, system

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
MOST = 4                # slots of one job
ENV = "LOADCAP_SLOT_"
WAITS = "waiting for the slot "     # how the reason of a lease that lacks one begins
RESTART = "restart it (`loadcap shutdown`, then `loadcap start`)"
OLDER = "loadcap slots: the coordinator is older than this command: " + RESTART


def is_name(v):
    return isinstance(v, str) and NAME.match(v) is not None


def name(text):
    if not is_name(text):
        raise argparse.ArgumentTypeError("a slot's name has up to 32 small letters, digits and -, for example simulator "
                                         "or port-3000 (got %s)" % text)
    return text


def words(names):
    return "the slot%s %s" % ("" if len(names) == 1 else "s", " and ".join(names))


def held(given):
    """The same with the value that it got of each, such as "the slot gpu=1"."""
    return words([n if v is None else "%s=%s" % (n, v) for n, v in given.items()])


def without_holder(reason):
    """A reason without the label of the job that holds the slot (for the short status in a sandbox)."""
    m = re.match(WAITS + r"[a-z0-9-]+", reason)
    return m.group(0) if m else reason


# ----------------------------------------------------------------------------------------------- loadcap run
def add_option(parser):
    parser.add_argument("--slot", type=name, action="append", default=[], metavar="NAME",
                        help="something only one job at a time may use, such as simulator or port-3000: wait until it is free "
                             "(can be given up to %d times; more places or values: `loadcap slots set`)" % MOST)


def taken(given, asked):
    """The slots of a lease, from the coordinator's answer. While that is off, another user's program can answer on its port: only names that
    were asked for, and values as the coordinator allows them (core/slots.py)."""
    return {n: v if isinstance(v, str) and v.isprintable() else None for n, v in given.items() if n in asked} if isinstance(given, dict) else {}


def environ(env, given):
    """env for the command of a lease with these slots: what is left of another job's goes."""
    env = {k: v for k, v in env.items() if not k.startswith(ENV)}
    env.update({ENV + n.upper().replace("-", "_"): v for n, v in (given or {}).items() if v is not None})
    return env


def not_held(names, outer, word=lambda n: "--slot " + n):
    """For a run inside another job, (options, where, what to do instead) if it can't have these slots, else None: it may use
    those of the job around it, but it must not wait for one, since that job holds its cores, memory and slots meanwhile (two
    such jobs could wait for each other)."""
    has = list(outer.get("slots") or {})
    missing = [n for n in names if n not in has]
    return ([word(n) for n in missing], "inside a loadcap job that doesn't hold %s: waiting in here could block both" % words(missing),
            "Give the outer command the slot: loadcap run %s -- ..." % " ".join("--slot " + n for n in has + missing)) if missing else None


def line(given):
    """Which of several it got, or None."""
    got = ["%s=%s" % (n, v) for n, v in (given or {}).items() if v is not None]
    return "loadcap run: got %s" % ", ".join(got) if got else None


# --------------------------------------------------------------------------------------------- loadcap slots
def add_parser(sub, fn):
    p = sub.add_parser("slots", help="who has a simulator, a port and the like (run --slot)",
                       description="Shows who holds the slots of `loadcap run --slot NAME` and who waits. Queue positions can change "
                                   "when another job starts. A name that nobody has set up has one place.",
                       epilog="Examples: loadcap slots set simulator 2; loadcap slots set simulator --values UDID1,UDID2 (each "
                              "job gets one of them, in LOADCAP_SLOT_SIMULATOR); loadcap slots remove simulator")
    p.add_argument("--json", action="store_true", help="show the slot list as JSON")
    acts = p.add_subparsers(dest="action", metavar="set | remove")
    s = acts.add_parser("set", help="how many jobs may hold it at once, or the values to hand out")
    s.add_argument("name", type=name)
    how = s.add_mutually_exclusive_group(required=True)
    how.add_argument("places", type=int, nargs="?", help="how many jobs may hold it at once")
    how.add_argument("--values", metavar="A,B", help="one place for each of these; a job sees its own in LOADCAP_SLOT_<NAME>")
    acts.add_parser("remove", help="forget what was set: one place again").add_argument("name", type=name)
    p.set_defaults(fn=fn)


def places(conf):
    """How many jobs may hold a slot with these settings at once."""
    return len(conf.get("values") or ()) or conf.get("places") or 1


def places_word(n):
    return "%d place%s" % (n, "" if n == 1 else "s")


def _show(s, now):
    out = ["%s: %d of %s taken" % (s["name"], len(s["held_by"]), places_word(s["places"]))
           + (" (values: %s)" % ", ".join(s["values"]) if s["values"] else "")]
    for h in s["held_by"]:
        out.append("  held by '%s'%s  %s, %s, for %s" % (
            run_wait.plain(h["label"], 60) or "a job", " with " + h["value"] if h["value"] else "", h["job_id"] or "-",
            h["state"] or "running", run_wait.ago(now - (h["since"] or now))))
    for w in s["waiting"]:
        out.append("  waiting: '%s'  %s, %snumber %s in the queue" % (
            run_wait.plain(w["label"], 60) or "a job", w["job_id"] or "-", "paused, " if w["state"] == "paused" else "", w["position"]))
    return out


def _undo(name, old):
    """The command that puts slot `name` back to its previous setting."""
    if not old:
        return system.command_line(["loadcap", "slots", "remove", name])
    if old.get("values"):
        values = ",".join(old["values"])        # (one that begins with - would be taken for an option)
        return system.command_line(["loadcap", "slots", "set", name] + (["--values=" + values] if values.startswith("-") else ["--values", values]))
    return system.command_line(["loadcap", "slots", "set", name, str(places(old))])


def main(args, api):
    if args.action:
        conf = None
        if args.action == "set":
            conf = {"places": args.places} if args.values is None else {"values": [v.strip() for v in args.values.split(",")]}
        was = api("GET", "/settings").get("slots")
        if conf is None and was is not None and args.name not in was:
            print("no settings for the slot %s: nothing changed. %s" % (args.name, "Set up: " + ", ".join(sorted(was)) if was else
                                                                        "No slot is set up"), file=sys.stderr)
            return 1
        now_ = api("PUT", "/settings", {"slots": {args.name: conf}}).get("slots")
        if now_ is None:
            print(OLDER, file=sys.stderr)
            return 1
        c = now_.get(args.name) or {}
        print("%s has %s%s" % (args.name, places_word(places(c)),
                               ": " + ", ".join(c["values"]) if c.get("values") else "" if c else " again"))
        if was is not None and was.get(args.name) != now_.get(args.name):
            print("Undo: " + _undo(args.name, was.get(args.name)))
        return 0
    try:
        rows = api("GET", "/slots")["slots"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        print(OLDER, file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"schema": 1, "slots": rows}))
        return 0
    if not rows:
        print("no slots are set up or in use; `loadcap run --slot NAME -- <command>` needs no setup")
    for s in rows:
        print("\n".join(_show(s, time.time())))
    return 0
