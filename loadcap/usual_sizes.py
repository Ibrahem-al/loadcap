"""What well-known commands usually need: the sizes `loadcap run` asks for before it has measured a command itself.

One source for run_sizes.choose(), after what was learned and what the agents' hook estimates. These sizes are guesses,
so the coordinator cuts them to the machine and to the user's caps (core/learned.py, fit_guess): they are never the
reason that a command is refused.
"""
import json
import os

from . import run_sizes

# The table is a data file because the agents' hook, which can't import loadcap, reads it as well: so both ask for the same.
# A key is the command words to match: the basename of the program name plus its first non-flag word(s) (the subcommand,
# where a command has one); a one-word key matches that program whatever subcommand it was given. Values are (CPU cores,
# RAM GB). A parallelism flag inside the command itself (`pytest -n 4`, `make -j4`) wins over the table's cores. Anything
# not listed leases the plain defaults. Keep it small and honest: it exists so the everyday heavy commands are not
# squeezed into 2 cores and 2 GB.
SIZES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agents", "sizes.json")
with open(SIZES, encoding="utf-8") as f:
    COMMAND_DEFAULTS = {tuple(k.split()): tuple(v) for k, v in json.load(f)["sizes"].items()}
ALL = "all"             # the tool keeps every core busy
GB_PER_WORKER = 0.5     # many workers need more than the table says


def all_cores():
    """What a command that uses every core asks for: half of them, at least 4, as when it was measured (core/learned.py)."""
    n = os.cpu_count() or 1
    return float(min(n, max(4, n // 2)))


def table_key(words):
    """The key of COMMAND_DEFAULTS that a command matches, or None if the command is not listed.

    Matching is by program basename plus the first non-flag word(s) (the
    subcommand); the longest match wins, then a program-only entry. Flag
    values that look like words can occupy a subcommand slot (for example
    `make -C dir build`); the program-only entry still catches those.
    """
    if not words:
        return None
    subs = []
    for w in words[1:]:
        if w == "--":
            continue
        if w[:1] not in ("-", "+"):         # (`cargo +nightly build`)
            subs.append(w)
        if len(subs) == 2:
            break
    keys = []
    if len(subs) == 2:
        keys.append((words[0], subs[0], subs[1]))
    if subs:
        keys.append((words[0], subs[0]))
    keys.append((words[0],))
    for key in keys:
        if key in COMMAND_DEFAULTS:
            return key
    return None


def _jobs_from(text):
    """A parallelism count from an argument value, or None for `auto`, `0`, junk and friends."""
    try:
        n = float(int(text))
    except (TypeError, ValueError, OverflowError):
        return None
    return n if n > 0 else None


# Programs whose own parallelism flag says how many cores the command will use.
_JOBS_PROG_FLAGS = {"make": ("-j", "--jobs"), "gmake": ("-j", "--jobs"), "ninja": ("-j", "--jobs"),
                    "cargo": ("-j", "--jobs"), "cmake": ("-j", "--jobs"),
                    "pytest": ("-n", "--numprocesses")}


def _every_core(prog, value):
    """Do these workers without a number mean one for every core? (`pytest -n auto`, a bare `make -j`)"""
    if prog == "pytest":
        return value in ("auto", "logical")
    return prog in ("make", "gmake") and not (value or "").isdigit()


def _parallel_jobs(words):
    """The CPU count a command asks for itself (`pytest -n 4`, `make -j4`, `cargo build -j 2`), ALL or None.

    Accepts the separate (`-j 4`), attached (`-j4`, also inside a short-flag
    cluster like `-kj4`) and `--flag=value` spellings. The last one with a
    number wins. Without a number, a bare `-j` (make) and `-n auto` (pytest-xdist)
    mean every core: ALL.
    """
    if not words:
        return None
    prog = words[0]
    flags = _JOBS_PROG_FLAGS.get(prog)
    if not flags:
        return None
    short, long_ = flags
    jobs = None
    i = 1
    while i < len(words):
        w = words[i]
        if w == "--":           # what follows is for another program (`cargo run -- -j 9`)
            break
        nxt = words[i + 1] if i + 1 < len(words) else None
        if w == short or w == long_:
            n = _jobs_from(nxt)
            if n is not None:
                jobs = n
            elif jobs is None and _every_core(prog, nxt):
                jobs = ALL
            i += 2 if nxt is not None else 1
            continue
        if w.startswith(long_ + "="):
            n = _jobs_from(w[len(long_) + 1:])
            if n is not None:
                jobs = n
            elif jobs is None and _every_core(prog, w[len(long_) + 1:] or "0"):
                jobs = ALL
        elif w.startswith("-") and not w.startswith("--") and short[1] in w[1:]:
            suffix = w[w.index(short[1]) + 1:]
            if suffix.isdigit():
                jobs = _jobs_from(suffix) or jobs
            elif suffix == "":
                n = _jobs_from(nxt)
                if n is not None:
                    jobs = n
                elif jobs is None and prog == "pytest" and _every_core(prog, nxt):
                    jobs = ALL
                i += 1          # the next word was this flag's value (or its target): do not rescan it
            elif jobs is None and prog == "pytest" and _every_core(prog, suffix):       # (-nauto)
                jobs = ALL
        i += 1
    return jobs


def usual(cmd):
    """What run_sizes.choose() gets about a command: a list of (sizes, why), the better one first."""
    argv = run_sizes.unwrap(list(cmd))          # (`uv run pytest`, `npx next build`, `python -m pytest`, ...)
    if not argv:
        return []
    words = [run_sizes.program(argv[0])] + argv[1:]
    jobs, key, out = _parallel_jobs(words), table_key(words), []
    if jobs == ALL:
        out.append(({"cpu_cores": all_cores()}, "a worker for every core in the command"))
    elif jobs is not None:
        out.append(({"cpu_cores": jobs}, "%g worker%s in the command" % (jobs, "" if jobs == 1 else "s")))
    if key is not None:
        cpu, ram = COMMAND_DEFAULTS[key]
        if jobs not in (None, ALL):
            ram = max(ram, min(jobs, os.cpu_count() or 1) * GB_PER_WORKER)
        out.append(({"cpu_cores": all_cores() if cpu == ALL else float(cpu), "ram_gb": float(ram)}, "usual for %s" % " ".join(key)))
    return out
