"""`.loadcap.json`, what the commands of a project need: used by `loadcap run`, and `loadcap project`.

The file is read in agents/hooks/project_commands.py, which the agents' hook uses too.
"""
import importlib.util
import json
import os
import re
import sys

from . import limits_cmd, run_limits, run_memory, run_sizes, run_wait, run_workers, service, system, usual_sizes
from .leftover_kinds import MARKERS


def hook_part(name):
    """A file of the agents' hook as a module. (They are no package: the hook runs from that folder without loadcap.)"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agents", "hooks", name + ".py")
    spec = importlib.util.spec_from_file_location("loadcap_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


commands = hook_part("project_commands")
NAME = commands.NAME


# ------------------------------------------------------------------------------------------------- loadcap run
class Wanted(object):
    """What the project file says about one command: its entry, or None. sources: for run_sizes.choose(). The others: None if it doesn't
    say. (An entry "never" is for the hook: here somebody asked for the queue.)"""

    def __init__(self, entry=None, agreed=True):
        sizes = entry if isinstance(entry, dict) else {}
        self.max_ram, self.max_cpu = (sizes.get("max_ram"), sizes.get("max_cpu")) if agreed else (None, None)
        self.slot, self.disk = sizes.get("slot"), sizes.get("disk")
        self.sources = [({k: sizes[n] for k, n in (("cpu_cores", "cpu"), ("ram_gb", "ram")) if n in sizes}, "from " + NAME)]


def _entry(file, path, cmd, cwd):
    """(name, what it says) of the entry for a command, or (None, None)."""
    name = commands.match(file.commands, cmd, os.path.dirname(path), cwd, run_sizes.unwrap)
    return name, file.commands.get(name)


def _named(hook, cmd):
    """The command with the name of its program as the hook knows it. (Windows: `Cargo.exe`, `vitest.cmd`)"""
    if not system.WINDOWS:
        return cmd
    first = system.program_name(os.path.basename(cmd[0])).lower()
    return [next((n for n in hook.HEAVY if n.lower() == first), first)] + cmd[1:]


def heavy(cmd, cwd):
    """What the agents' hook knows of a command: (label, cores, GB) if it is a heavy one, with "short" behind it for one that may take
    only seconds, else None. So the hook only has to put `loadcap run --` in front of it. Cores and GB are None for a command that is only
    listed in .loadcap.json: the hook's 2 and 2 are no better guess than the table of usual sizes."""
    try:
        hook = hook_part("pre_tool_use")
        entry, label = hook.listed(cmd, cwd)
        argv = _named(hook, cmd)
        hit = hook.to_queue(argv, cwd, None if entry == commands.NEVER else entry, label)
        return (hit[0], None, None) + hit[3:] if hit and label and not _heavy_anyway(hook, argv, cwd) else hit
    except Exception:                       # (a package.json that can't be read, say. A guess is never a reason not to run the command)
        return None


def _heavy_anyway(hook, argv, cwd):
    try:
        return hook.heavy(argv, cwd)
    except hook.UNREADABLE:
        return None


WATCH_OFF = re.compile(r"^[^/\n]*\bwatch\s*:\s*false\b", re.M)


def watches(cmd, cwd):
    """Will this command wait for changes when it is done? (Vitest without `run`, in a terminal, and before 3.2 also without one. Vitest 5
    doesn't when an agent runs it, and `watch: false` in its configuration turns it off.)"""
    hook, programs = hook_part("pre_tool_use"), sys.modules["heavy_programs"]
    before = programs.TERMINAL, programs.OLD_VITEST
    try:
        cmd = _named(hook, cmd)
        programs.OLD_VITEST = False
        if not hook.heavy(cmd, cwd):        # (only listed in .loadcap.json: nothing is known of it)
            return False
        programs.TERMINAL = system.typed_in() and not any(os.environ.get(m) for m in MARKERS)
        programs.OLD_VITEST = True
        return not hook.heavy(cmd, cwd) and not _watch_off(cwd)
    except Exception:
        return False
    finally:
        programs.TERMINAL, programs.OLD_VITEST = before


def _watch_off(cwd):
    for name in os.listdir(cwd):
        if re.match(r"(vitest|vite)\.config\.[cm]?[jt]s$", name):
            if WATCH_OFF.search(system.start_of(os.path.join(cwd, name))):
                return True
    return False


def wanted(cmd, quiet=False):
    """A file that can't be used is never a reason not to run the command: one line, and it counts as not there."""
    path = None
    try:
        cwd = os.getcwd()
        path = commands.find(cwd)
        if path is None:
            return Wanted()
        file = commands.read(path)
        if file.problems:
            more = len(file.problems) - 1
            raise commands.Ignored(file.problems[0] + (" (and %d more: loadcap project check)" % more if more else ""))
        agreed = not file.needs_a_yes() or commands.agreed(file)
        if not agreed and not quiet and _first_time(file):
            print("loadcap run: %s also has %s. Ignored until you agree: loadcap project trust" % (NAME, _takes(file)),
                  file=sys.stderr, flush=True)
        return Wanted(_entry(file, path, cmd, cwd)[1], agreed)
    except Exception as e:
        if path and not quiet:
            why = str(e) if isinstance(e, commands.Ignored) else type(e).__name__
            print("loadcap run: ignored %s: %s" % (run_wait.plain(path, 300), why), file=sys.stderr, flush=True)
        return Wanted()


def _takes(file):
    """`1 limit and 2 commands to keep out of the queue`"""
    never = sum(1 for _, k, _v in file.needs_a_yes() if k == commands.NEVER)
    limits = len(file.needs_a_yes()) - never
    return " and ".join("%d %s%s%s" % (n, what, "" if n == 1 else "s", rest) for n, what, rest in (
        (limits, "limit", ""), (never, "command", " to keep out of the queue")) if n)


def _note(name):
    system.private_folder(commands.agreements())
    os.close(os.open(os.path.join(commands.agreements(), name), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def _first_time(file):
    """Is this text new here? (Where the home can't be written, as in an agent's sandbox, it is new every time.)"""
    try:
        _note(file.digest + ".said")
    except FileExistsError:
        return False
    except OSError:
        pass
    return True


# --------------------------------------------------------------------------------------------- loadcap project
USAGE = "loadcap project [check | init | trust | -- <command>]"


def main(api, words):
    first, more = (words or ["check"])[0], words[1:]
    action = {"check": check, "init": init, "trust": trust}.get(first)
    if action and more in (["--help"], ["-h"]):
        return None
    if action and not more:
        return action(api, os.getcwd())
    if first == "--" and more:
        return explain(api, more, os.getcwd())
    wrong = "missing command after --" if first == "--" else "%s; for a command: loadcap project -- npm run build\nusage: %s" % (
        "%s takes nothing else" % first if action else "%s is not known" % commands.shown(first), USAGE)
    print("loadcap project: " + wrong, file=sys.stderr)
    return 2                # (a mistyped `check` in a CI job must not pass)


def total_cores(api):
    """`loadcap limits --cpu`, or None: a run held to it is remembered apart (run_workers.py)."""
    return limits_cmd.totals(api("GET", "/state"))["max_cpu_cores"][2]


def _held_to(total, max_cpu=None):
    """The cores a run without options is held to, as Run.register() works them out. max_cpu: what the file says, if agreed to."""
    limit = run_limits.Cpu(None, None, max_cpu)
    return run_workers.named(None, limit.cores, limit.source, total)[0]


def _learned(api, words, folder, cores=None):
    """What loadcap has learned about this command, run in this folder: {cpu_cores, ram_gb, runs}, or None.
    cores: those the user named for it (run_workers.named)."""
    keys = run_sizes.job_fields(words, folder, run_workers.Workers(cores, words, folder).size_word()).get("size_keys")
    return api("GET", "/sizes?keys=" + ",".join(keys)).get("learned") if keys else None


def _ways(name, managers=True):
    """The commands that an entry is for as they are typed, as lists of words: each is measured on its own. managers:
    `pnpm build` for `npm run build` too."""
    words = name.split()
    program = {".sh": "bash", ".py": "python"}.get(os.path.splitext(words[0])[1]) if words[0][:2] == "./" else None
    if program:
        return [words] + [[program, script] + words[1:] for script in (words[0][2:], words[0])]
    form = commands.spellings(words, "/", "/")[0]
    if managers and form[0] == "npm run":
        return [words] + [w for w in [[pm, "run"] + form[1:] for pm in ("npm", "pnpm", "yarn", "bun")] + [
            [pm] + form[1:] for pm in ("pnpm", "yarn")] if w != words]
    return [words]


def _measured(api, ways, folders, cores=None):
    """The largest of what loadcap has learned about an entry in these folders, as _learned(): of similar runs only if there are no others."""
    seen = [s for s in (_learned(api, words, d, cores) for d in dict.fromkeys(folders) for words in ways) if s]
    seen = [s for s in seen if not s.get("similar")] or seen
    return dict({k: max(s[k] for s in seen) for k in ("cpu_cores", "ram_gb")}, runs=sum(s["runs"] for s in seen),
                similar=seen[0].get("similar"), minimum=all(s.get("minimum") for s in seen)) if seen else None


NOT_AGREED = "ignored until you agree: loadcap project trust"


def _away():
    """Why nothing is known about earlier runs."""
    return "that needs a terminal outside this agent's sandbox" if service.sandboxed() else "the coordinator doesn't answer (`loadcap start`)"


def _open(cwd):
    """(path, File), said on stdout. File is None when there is nothing to use."""
    path = commands.find(cwd)
    if path is None:
        print("no %s from here up to the top of a Git repository (`loadcap project init` writes one)" % NAME)
        return None, None
    print(run_wait.plain(path, 300))
    try:
        file = commands.read(path)
    except commands.Ignored as e:
        print("  not used: %s" % e)
        return path, None
    for p in file.problems:
        print("  wrong: %s" % p)
    if file.problems:
        print("  the whole file is not used until this is repaired")
    return path, file


def _most(key, v):
    return run_wait.cores(v) if key == "max_cpu" else run_wait.memory(v)


def explain(api, cmd, cwd):
    """Which size `loadcap run -- <command>` would ask for, and where each one is from. Runs nothing."""
    path, file = _open(cwd)
    name, says, agreed = None, None, False
    if file and not file.problems:
        (name, says), agreed = _entry(file, path, cmd, cwd), commands.agreed(file)
        print("  entry: %s" % (commands.shown(name) if name else "none for this command"))
    project, learned, room = Wanted(says, agreed), None, None
    limit, most = run_memory.Limit(None, None, cmd, project=project.max_ram), run_limits.Cpu(None, None, project.max_cpu)
    try:
        totals = limits_cmd.totals(api("GET", "/state"))
        learned = _learned(api, cmd, cwd, _held_to(totals["max_cpu_cores"][2], project.max_cpu))
        room = {k: v[0] for k, v in totals.items()}
    except OSError:
        pass
    program = run_workers.sizing_program(run_sizes.job_fields(cmd, cwd).get("size_name", ""), cwd)
    sizes = run_sizes.choose(None, None, learned, None, program, usual_sizes.usual(cmd, heavy(cmd, cwd), cwd), project.sources, run_sizes.whole_suite(cmd))
    for what, size, source, unit, top, total in (("cores: ", sizes.cpu, sizes.won["cpu_cores"], "", most.cores, "max_cpu_cores"),
                                                 ("memory:", sizes.ram, sizes.won["ram_gb"], " GB", limit.gb, "max_ram_gb")):
        got, why = (top, "cut to the limit") if top and size > top else (size, source)
        if room and got > room[total]:                  # (as the coordinator does: fit_guess)
            got, why = room[total], "%s: %g%s; cut to your queue totals (loadcap limits)" % (source, size, unit)
        print("  %s   %g%s (%s)" % (what, got, unit, why))
    limits = (["%s (%s)" % (run_wait.cores(most.cores), most.source)] if most.cores else []) + (
        ["%s (%s)" % (run_wait.memory(limit.gb), limit.source)] if limit.gb else [])
    print("  limit:    %s" % (" and ".join(limits) or "none"))
    if project.slot:
        print("  slot:     %s (from %s): one at a time, unless `loadcap slots` gives it more places" % (project.slot, NAME))
    if project.disk:
        print("  disk:     waits until %g GB are free (from %s)" % (project.disk, NAME))
    for _, key, v in [y for y in file.needs_a_yes() if y[0] == name and y[2]] if name and not agreed else ():
        print("  %s in %s: %s, %s" % (key, NAME, _most(key, v), NOT_AGREED))
    if says == commands.NEVER:
        print("  \"never\": the agents' hook leaves it alone%s" % ("" if agreed else "; " + NOT_AGREED))
    print("  Options on the command line count more. " + (
        "With little free memory at the start, `loadcap run` asks for less and says so." if room else
        "Cores and memory are cut to this machine and your queue totals.\n  without what was learned from earlier runs: " + _away()))
    return 0


def trust(_, cwd):
    """Only a person at a terminal can agree: an agent that a repository talks into it can't."""
    path, file = _open(cwd)
    if file is None or file.problems:
        return 1
    if not file.needs_a_yes() or commands.agreed(file):
        print("  " + ("you have agreed to it already" if file.needs_a_yes() else "nothing to agree to: sizes count at once"))
        return 0
    for name, key, v in file.needs_a_yes():
        print("  %s: %s" % (commands.shown(name), "the agents' hook won't queue it" if key == commands.NEVER else
                            ("held to %s on average" if key == "max_cpu" else "ended when it uses more than %s") % _most(key, v)))
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("loadcap project trust: this needs a yes in a terminal; nothing changed", file=sys.stderr)
        return 1
    try:
        yes = input("Follow this until the file changes? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        yes = False
    if yes:
        try:
            _note(file.digest)
        except FileExistsError:
            pass
    print("agreed" if yes else "nothing changed")
    return 0 if yes else 1


def _not_queued(hook, name, folders):
    """What to say when the agents' hook doesn't queue an entry's command by itself in any of these folders, else ""."""
    words = name.split()
    form = commands.spellings(words, folders[0], folders[0])[0]
    if form[0][:2] == "./" and not os.path.exists(os.path.join(folders[0], form[0])):
        return "; there is no such file"
    for folder in folders:
        entry, label = hook.listed(words, folder)
        try:
            if hook.to_queue(words, folder, entry, label):
                return ""
        except (hook.Unsure, ValueError, IndexError):
            pass
    if len(words) == 1 and hook._program(words[0]) in hook.HEAVY:
        return ""               # (a whole program, such as docker: the hook queues its heavy commands)
    return "; the agents' hook doesn't queue it: %s" % (
        "no such script in the package.json here" if form[0] == "npm run" else "write `loadcap run` in front")


def check(api, cwd):
    path, file = _open(cwd)
    if file is None or file.problems:       # (a file with a mistake counts for nobody)
        return 1
    hook = hook_part("pre_tool_use")
    folders = list(dict.fromkeys([os.path.dirname(path), os.path.realpath(cwd)]))
    away, agreed, total = False, commands.agreed(file), None
    try:
        total = total_cores(api)
    except OSError:
        away = True
    for name, entry in file.commands.items():
        if entry == commands.NEVER:
            print("  %s: never queued by the agents' hook%s" % (commands.shown(name), "" if agreed else " (%s)" % NOT_AGREED))
            continue
        limits = " and ".join(text % _most(k, entry[k]) for k, text in (("max_cpu", "held to %s"), ("max_ram", "ended above %s")) if k in entry)
        says = ", ".join(t for t in (
            run_wait.size(entry.get("cpu"), entry.get("ram")), limits + ("" if agreed or not limits else " (%s)" % NOT_AGREED),
            "waits for %g GB of free disk" % entry["disk"] if "disk" in entry else "",
            "slot %s" % entry["slot"] if "slot" in entry else "") if t) or "sizes as loadcap knows them"
        seen = None
        if not away:
            try:
                # (a script of a package is measured in the package's folder; `./x.sh` is another file there)
                seen = _measured(api, _ways(name), folders[:1] if name[:2] == "./" else folders,
                                 _held_to(total, Wanted(entry, agreed).max_cpu))
            except OSError:
                away = True
        print("  %s: %s%s%s" % (commands.shown(name), says, "" if away else "; " + _compared(entry, seen),
                                _not_queued(hook, name, folders)))
    if away:
        print("  not compared with earlier runs: %s" % _away())
    return 0


def _compared(entry, seen):
    if not seen:
        return "not measured here yet"
    out = "learned here from %d %srun%s: %s" % (seen["runs"], "similar " if seen.get("similar") else "", "" if seen["runs"] == 1 else "s",
                                                 run_wait.size(seen["cpu_cores"], seen["ram_gb"]))
    # (up to 2 cores and 2 GB it may be the least that is learned from few runs, so it doesn't say that less is too little)
    low = [w for w, k, s in (("cores", "cpu", "cpu_cores"), ("memory", "ram", "ram_gb"), ("max_cpu", "max_cpu", "cpu_cores"), ("max_ram", "max_ram", "ram_gb"))
           if entry.get(k, seen[s]) < seen[s] > run_sizes.PLAIN[s]]
    return out + (" <- too low: %s" % ", ".join(low) if low else "")


# A file at the top of a repository -> a command that somebody there may want to list
EXAMPLES = (("package.json", "npm run build"), ("Cargo.toml", "cargo build --release"), ("go.mod", "go test ./..."), ("tox.ini", "tox"),
            ("CMakeLists.txt", "cmake --build build"), ("pyproject.toml", "pytest"))


def _example(folder):
    name = next((command for file, command in EXAMPLES if os.path.exists(os.path.join(folder, file))), EXAMPLES[0][1])
    return {name: {"cpu": 4, "ram": "6GB"}}


def candidates(folder):
    """Commands that this repository may have been built with. (What was learned is stored under hashes, so it can only be
    asked about a command, not listed.)"""
    out, scripts = [], []
    try:
        scripts = json.loads(system.start_of(os.path.join(folder, "package.json")))["scripts"]
        scripts = [s for s in scripts if len(s.split()) == 1 and len(s) < 60 and s.isprintable()][:50]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    for s in scripts:
        out += ["%s run %s" % (pm, s) for pm in ("npm", "pnpm", "yarn", "bun")] + ["%s %s" % (pm, s) for pm in ("pnpm", "yarn")]
        out += ["npm test"] if s == "test" else []
    for d in ("", "scripts", "bin", "script"):
        try:
            out += ["./" + (d + "/" if d else "") + n for n in sorted(os.listdir(os.path.join(folder, d)))
                    if n.endswith((".sh", ".py")) and " " not in n and n.isprintable()][:50]
        except OSError:
            pass
    out += ["make test", "make build", "make all", "make check", "./gradlew build", "./gradlew test", "just test", "just build", "just check", "just ci", "tox"]
    if os.path.exists(os.path.join(folder, "pom.xml")):
        out += ["%s %s" % (m, goal) for m in ("mvn", "./mvnw") for goal in (
            "verify", "clean verify", "install", "clean install", "test", "clean test", "package", "clean package")]
    if os.path.exists(os.path.join(folder, "go.mod")):
        out += ["go test ./...", "go build ./..."]
    return out + [" ".join(k) for k in usual_sizes.COMMAND_DEFAULTS]


def init(api, cwd):
    """At the top of the repository. Shown, then written; an existing file is never touched."""
    folder = run_sizes.project(cwd)[1]
    if not os.path.lexists(os.path.join(folder, ".git")) or os.path.realpath(os.path.expanduser("~")) == folder:
        print("loadcap project init: not in a Git repository", file=sys.stderr)
        return 1
    path = os.path.join(folder, NAME)
    if os.path.lexists(path):
        print("%s is there already (`loadcap project check` looks at it)" % run_wait.plain(path, 300), file=sys.stderr)
        return 1
    found, cores = {}, _held_to(total_cores(api))
    for name in candidates(folder):
        # one entry for all spellings of a command, so the first of `npm run build` and `pnpm build` that was run
        if len(name) <= commands.MAX_NAME and commands.match(found, name.split(), folder, folder, run_sizes.unwrap) is None:
            seen = _measured(api, _ways(name, managers=False), [folder], cores)      # (init tries those one by one)
            if seen and not seen.get("minimum") and not seen.get("similar"):       # (a failed run or a few tests are no size for everybody)
                argv = name.split()         # (as `loadcap run` would: what a daemon did for gradle was not measured)
                program = run_workers.sizing_program(run_sizes.program(argv[0]), folder)
                s = run_sizes.choose(None, None, seen, None, program, usual_sizes.usual(argv, cwd=folder))
                found[name] = {"cpu": int(s.cpu), "ram": "%gGB" % s.ram}
    if not found:
        print("loadcap has not learned a size for this repository's usual commands yet. That takes a run of 10 s or more that ends well:\n"
              "`loadcap run -- <command>` in %s. Or write the file by hand:\n%s" % (run_wait.plain(folder, 300), _dump(_example(folder))))
        return 1
    text = _dump(found)
    print(text)
    with open(path, "x", encoding="utf-8") as f:
        f.write(text + "\n")
    print("written to %s, from what loadcap measured on this computer. Check it, then commit it." % run_wait.plain(path, 300))
    tests = next((name for name in found if run_sizes.normalise(name.split())[1]), None)
    if tests:
        print("With `%s` in it, agents also wait for their turn when they test a single file that way." % tests)
    return 0


def _dump(entries):
    """One line for each command."""
    return '{\n  "commands": {\n%s\n  }\n}' % ",\n".join("    %s: %s" % (json.dumps(k), json.dumps(v)) for k, v in entries.items())
