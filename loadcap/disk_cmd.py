"""`loadcap disk`: the free space, and what takes most of it where loadcap jobs ran lately: first the worktrees and temporary
copies that agents leave behind, then the build folders.

It deletes nothing and has no option that would. It looks at names and sizes only (and asks git for its worktrees), at
low priority and for a limited time; it follows no link and stays on the volume of the project. A build folder is
listed only when something beside or in it shows which tool made it: people also call folders of their own `build`."""
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import psutil

from . import run_wait, system
from .core import disk

DEPTH = 4               # how far below a project's folder build folders are looked for
SHOWN = 10              # in each of the two lists
MIN_FOLDER_S = 0.3      # with many folders each gets less, but no less than this
FOLDER_S = 8.0          # one folder may take this much of the time; its size is then "at least"
GRADLE = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
# build folder -> what beside it shows which tool made it, and how that is cleaned. advice() has those that need a closer look.
MADE_BY = {"target": (("Cargo.toml", "cargo clean"), ("pom.xml", "mvn clean")),
           ".next": (("package.json", "delete it; `next build` makes it again"),),
           ".build": (("Package.swift", "swift package clean"),),
           ".zig-cache": (("build.zig", "delete it; `zig build` makes it again"),),
           ".gradle": tuple((f, "delete it; Gradle makes it again") for f in ("gradlew",) + GRADLE),
           "_build": (("mix.exs", "delete it; `mix compile` makes it again"), ("dune-project", "dune clean")),
           ".dart_tool": (("pubspec.yaml", "delete it; `dart pub get` or `flutter pub get` makes it again"),),
           ".angular": (("angular.json", "ng cache clean"),),
           ".stack-work": (("stack.yaml", "stack purge"),),
           "dist-newstyle": (("cabal.project", "cabal clean"),)}
NAMES = set(MADE_BY) | {"node_modules", "build", ".venv", "venv", "DerivedData"}
INSTALLS = (("pnpm-lock.yaml", "pnpm install"), ("yarn.lock", "yarn install"), ("bun.lock", "bun install"), ("bun.lockb", "bun install"),
            ("package-lock.json", "npm ci"), ("package.json", "npm install"))
SETUPTOOLS = re.compile(r"(lib|((lib|bdist|temp)\.|scripts-).+)\Z")        # what it makes in `build`


def advice(name, beside, path, root):
    """How the folder `path` is cleaned, or None when it isn't certain what made it. beside: the names next to it.
    root: of the project, whose lock file or Gradle wrapper is often further up than its packages."""
    def has(*names):
        return any(n in beside for n in names)

    def inside(f):
        return os.path.lexists(os.path.join(path, f))

    def above(f):
        folder = os.path.dirname(path)
        while folder != root and folder != os.path.dirname(folder):
            folder = os.path.dirname(folder)
            if os.path.lexists(os.path.join(folder, f)):
                return os.path.relpath(os.path.join(folder, f), os.path.dirname(path))
        return None

    def by_setuptools():
        try:
            names = os.listdir(path)
        except OSError:
            return False
        return bool(names) and all(SETUPTOOLS.match(n) for n in names)

    def holds_its_source():
        """Was CMake run in a folder above the source (`cmake ./src`)? Then not all of it is made again."""
        try:
            m = re.search(r"^CMAKE_HOME_DIRECTORY:INTERNAL=(.+)", system.start_of(os.path.join(path, "CMakeCache.txt"), 1 << 24), re.M)
        except OSError:
            return False
        here, source = (os.path.normcase(os.path.realpath(p)) for p in (path, m.group(1).strip() if m else os.sep))
        return (source + os.sep).startswith(here + os.sep)
    if inside("CMakeCache.txt") and not inside("CMakeLists.txt") and not holds_its_source():
        return "cmake --build %s --target clean" % run_wait.plain(system.command_line([name]), 300)
    if name in MADE_BY:
        return next((how for f, how in MADE_BY[name] if f in beside), None)
    if name == "node_modules":
        cmd = next((cmd for f, cmd in INSTALLS if has(f)), None)
        if cmd == "npm install":        # (npm finds its workspace by itself)
            cmd = next((c for f, c in INSTALLS if c != "npm ci" and f != "package.json" and above(f)), cmd)
        return "delete it; `%s` brings it back" % cmd if cmd else None
    if name == "build":
        if inside("meson-private"):
            return "meson compile -C build --clean"
        if has(*GRADLE):
            return "./gradlew clean" if has("gradlew") else "%s clean" % (above("gradlew") or "gradle")
        return "flutter clean" if has("pubspec.yaml") else \
            "delete it; the next build makes it again" if has("pyproject.toml", "setup.py") and by_setuptools() else None
    if name in (".venv", "venv"):
        return ("delete it; `uv sync` brings it back" if has("uv.lock") else
                "delete it if you can install its packages again") if inside("pyvenv.cfg") else None
    if name == "DerivedData":
        return "delete it; Xcode makes it again" if inside("Build") or inside("Logs") or inside("info.plist") or \
            any(n.endswith((".xcodeproj", ".xcworkspace")) for n in beside) else None
    return None


def gently():
    """Low priority, for the disk too. What isn't allowed is left out."""
    try:
        if sys.platform == "darwin":
            os.setpriority(os.PRIO_PROCESS, 0, max(10, os.getpriority(os.PRIO_PROCESS, 0)))     # (not nice(10): GitHub's Macs start at -10)
            # Not PRIO_DARWIN_BG: on a busy Mac, which is when somebody looks here, it all but stopped (121 MB: 0.2 s, and with it
            # not done after 20 s).
            import ctypes
            ctypes.CDLL(None).setiopolicy_np(0, 0, 4)       # IOPOL_TYPE_DISK, IOPOL_SCOPE_PROCESS, IOPOL_UTILITY (sys/resource.h)
        else:
            me = psutil.Process()
            if os.name == "nt":
                me.nice(psutil.IDLE_PRIORITY_CLASS)
            else:
                me.nice(19)
                me.ionice(psutil.IOPRIO_CLASS_IDLE)
    except Exception:       # (psutil has errors of its own)
        pass


def _scan(path, closed=None):
    """-> [(entry, its stat)] without links; [] for a folder that can't be read. closed: a list that such a folder is added to."""
    out = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not e.is_symlink() and not getattr(st, "st_file_attributes", 0) & 0x400:     # (Windows: a junction)
                    out.append((e, st))
    except PermissionError:
        if closed is not None:
            closed.append(path)
    except OSError:
        pass
    return out


def _same_volume(st, dev):
    return os.name == "nt" or st.st_dev == dev      # (no st_dev in a listing on Windows; volumes are mounted by junctions there)


def project(path, home):
    """The folder of the project that a job ran in: the nearest one with .git, else the job's own. None: too wide to look at
    (the home folder or one above it), or gone."""
    path, home = os.path.realpath(path), os.path.realpath(home)

    def wide(p):
        return p == home or home.startswith(p.rstrip(os.sep) + os.sep)
    if wide(path) or not os.path.isdir(path):
        return None
    up = path
    while not wide(up) and up != os.path.dirname(up):
        if os.path.lexists(os.path.join(up, ".git")):
            return up
        up = os.path.dirname(up)
    return path


def find(root, until):
    """-> [(folder, advice)] below `root`; a build folder is not searched for others."""
    try:
        dev = os.lstat(root).st_dev
    except OSError:
        return []
    out, level = [], [root]
    for _ in range(DEPTH):
        below = []
        for folder in level:
            if time.monotonic() > until:
                return out
            entries = _scan(folder)
            beside = {e.name for e, _ in entries}
            for e, st in entries:
                if not e.is_dir(follow_symlinks=False) or not _same_volume(st, dev):
                    continue
                how = advice(e.name, beside, e.path, root) if (
                    e.name in NAMES or os.path.lexists(os.path.join(e.path, "CMakeCache.txt"))
                ) else None
                if how:
                    out.append((e.path, how))
                elif not e.name.startswith(".") and e.name != "node_modules":
                    below.append(e.path)
        level = below
    return out


def _names(path, st):
    """-> (how many names the file has, which file it is). Windows leaves both out of a listing: there the file itself is asked."""
    if not st.st_nlink:
        try:
            st = os.lstat(path)
        except OSError:
            pass
    return st.st_nlink, st.st_ino


def weigh(path, until, known=None):
    """-> {bytes: that deleting it would free, written: when something in it was last, whole: was all of it looked at,
    closed: was there a folder in it that this user may not read, such as one that a container made as root}.
    A file that also has a name elsewhere (pnpm and uv link to one store) frees nothing. (Clones on APFS can't be told.)
    known: {folder: such a result} for what has been looked at already."""
    total, linked, stack, whole, closed = 0, {}, [path], True, []
    try:
        st = os.lstat(path)
    except OSError:
        return {"bytes": 0, "written": 0, "whole": True, "closed": False}
    dev, newest = st.st_dev, st.st_mtime
    while stack:
        if time.monotonic() > until:
            break
        for e, st in _scan(stack.pop(), closed):
            if not _same_volume(st, dev):
                continue
            newest = max(newest, st.st_mtime)
            used = st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
            if known and e.path in known:
                inner = known[e.path]
                used, newest, whole = inner["bytes"], max(newest, inner["written"]), whole and inner["whole"]
                closed += [e.path] if inner["closed"] else []
            elif e.is_dir(follow_symlinks=False):
                stack.append(e.path)
            else:
                names, file = _names(e.path, st)
                if names > 1:
                    seen = linked.setdefault(file, [names, used])
                    seen[0] -= 1
                    continue
            total += used
    return {"bytes": total + sum(used for left, used in linked.values() if left <= 0), "written": newest,
            "whole": whole and not stack and not closed, "closed": bool(closed)}


REMOTE = {"nfs", "nfs4", "smbfs", "smb3", "cifs", "afpfs", "webdav", "9p", "ceph", "glusterfs", "afs", "macfuse", "osxfuse"}


def remote(path):
    """Is this on a network volume? (Asked before anything there is read: a dead one can hang.)"""
    try:
        mounts = [(m.mountpoint, m.fstype) for m in psutil.disk_partitions(all=True)]
    except (psutil.Error, OSError):
        return False
    under = [m for m in mounts if (path + os.sep).startswith(m[0].rstrip(os.sep) + os.sep)]
    kind = max(under, key=lambda m: len(m[0]), default=("", ""))[1].lower()
    return kind in REMOTE or kind.startswith("fuse.")


def worktrees(root):
    """The folders of the linked worktrees of the repository of `root`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        out = subprocess.run(system.tool(["git", "-C", root, "worktree", "list", "--porcelain"]), stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env, timeout=5).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    found = [x[len("worktree "):] for x in out.replace("\r\n", "\n").split("\n") if x.startswith("worktree ")]
    return [os.path.realpath(path) for path in found[1:]]       # (the first one is the repository's own folder)


def _temporary(path):
    return any(path.startswith(os.path.realpath(t).rstrip(os.sep) + os.sep) for t in {tempfile.gettempdir(), "/tmp", "/var/tmp"})


def gather(folders, home, until):
    """folders: from known_folders. -> {the folder of a project: {last_at, running, copy: is it a worktree or a temporary copy?}}"""
    roots, asked = {}, set()
    for f in folders:
        root = project(f["path"], home)
        if root:
            r = roots.setdefault(root, {"last_at": 0, "running": False, "copy": _temporary(root)})
            r["last_at"], r["running"] = max(r["last_at"], f["last_at"] or 0), r["running"] or f["running"]
    for root in list(roots):
        if root in asked or time.monotonic() > until:
            continue
        for path in worktrees(root):
            asked.add(path)         # (it would name the same ones)
            if not remote(path) and os.path.isdir(path):
                roots.setdefault(path, {"last_at": 0, "running": False})["copy"] = True
    return roots


def look(roots, home, until):
    """roots: from gather. -> (copies, builds, how many were not looked at); both lists [{path, bytes, whole, closed, written,
    last_at, running}], the largest first. copies: worktrees and projects in a temporary folder. builds: also `how` each is cleaned,
    and Xcode's folder is one of them."""
    copies, builds, sizes, skipped, left = [], [], {}, 0, len(roots)

    def measure(path, r, **more):
        t = time.monotonic()
        share = min(FOLDER_S, max(MIN_FOLDER_S, 3 * (until - t) / max(1, left)))     # (one big folder may not take it all)
        sizes[path] = weigh(path, min(until, t + share), sizes)
        return dict(r, path=path, **more, **sizes[path])
    # (what is left over comes first, and of that what has not been used for longest)
    for root, r in sorted(roots.items(), key=lambda x: (not x[1]["copy"], x[1]["running"], x[1]["last_at"] if x[1]["copy"] else -x[1]["last_at"])):
        for path, how in find(root, until):
            if path not in sizes and time.monotonic() <= until:
                builds.append(measure(path, r, how=how))
        if time.monotonic() > until:
            skipped += 1
        elif r["copy"]:
            copies.append(measure(root, r))
        left -= 1
    xcode = os.path.join(home, "Library", "Developer", "Xcode", "DerivedData")
    if sys.platform == "darwin" and os.path.isdir(xcode) and not os.path.islink(xcode) and time.monotonic() <= until:
        builds.append(dict(weigh(xcode, min(until, time.monotonic() + FOLDER_S)), path=xcode, last_at=0, running=False,
                           how="delete it while Xcode is closed; Xcode makes it again"))
    return sorted(copies, key=lambda f: -f["bytes"]), sorted(builds, key=lambda f: -f["bytes"]), skipped


def _tidy(path, home):
    path = "~" + path[len(home):] if path.startswith(home.rstrip(os.sep) + os.sep) else path
    return run_wait.plain(path, 300)


def volumes(paths, keep):
    """One line for each volume. keep: the setting keep_disk_gb."""
    seen = {}
    for p in paths:
        try:
            v = disk.measure(p)
        except (OSError, ValueError):
            continue
        if v:
            seen.setdefault(v["dev"], "Disk: %s free of %s on %s%s" % (
                disk.size(v["free"], down=True), disk.size(v["total"]), run_wait.plain(v["mount"], 200),
                " (new jobs wait below %s)" % disk.size(keep) if keep else ""))
    return list(seen.values())


def used(f, builds, days=0):
    """When, and how much of it the next build would make again: `last written 9 d ago, last job here 9 d ago, 5.9 GB of it in target`."""
    path, now = f["path"], time.time()
    out = ["last written %s ago" % run_wait.ago(now - f["written"])]
    if f["last_at"] and not f["running"]:
        out.append("last job here %s ago" % run_wait.ago(now - f["last_at"]))
    elif days and not f["running"] and not path.endswith("DerivedData"):
        out.append("no loadcap job in it in the last %d days" % days)
    big = sorted((b for b in builds if b["path"].startswith(path + os.sep)), key=lambda b: -b["bytes"])
    if big:
        out.append("%s of it in %s" % (disk.size(sum(b["bytes"] for b in big) / disk.GB), ", ".join(
            run_wait.plain(os.path.relpath(b["path"], path), 60) for b in big[:3]) + (", ..." if big[3:] else "")))
    return ", ".join(out)


CLOSED = "Some folders can't be read by this user, and their size isn't known: > means at least."


def show(title, found, home, about):
    """about(f): the lines below the size and the path of one; empty ones are left out."""
    if not found:
        return
    print("\n" + title)
    for f in found[:SHOWN]:
        print("%s%9s  %s" % (" " if f["whole"] else ">", disk.size(f["bytes"] / disk.GB), _tidy(f["path"], home)))
        for line in about(f):
            if line:
                print("            " + line)
    if found[SHOWN:]:
        print("  and %d more, together %s" % (len(found) - SHOWN, disk.size(sum(f["bytes"] for f in found[SHOWN:]) / disk.GB)))


def incomplete(found, skipped, until, notes=None):
    """Says why sizes or folders are missing. -> was it the time? notes (when given) collects the lines instead of printing."""
    lines = []
    if any(f["closed"] for f in found):
        lines.append(CLOSED)
    cut = any(not f["whole"] and not f["closed"] for f in found)
    up = bool(cut or skipped or time.monotonic() > until)
    if up:
        lines.append("The time was up%s%s. `--seconds 120` looks longer." % (
            "; > means at least" if cut else "",
            "; %d folder%s not looked at to the end" % (skipped, "" if skipped == 1 else "s") if skipped else ""))
    if notes is None:
        for line in lines:
            print("\n" + line)
    else:
        notes.extend(lines)
    return up


def known_folders(api):
    """-> (where jobs ran and that is on no network volume, in how many days, keep_disk_gb, what to say about it). Without a coordinator
    that knows: the current folder, and 0 days."""
    notes = []
    try:
        known = api("GET", "/disk")
        folders, days, keep = known["folders"], known["days"], known["keep_disk_gb"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as e:
        from .slots_cmd import RESTART
        folders, days, keep, old = [{"path": os.getcwd(), "last_at": 0, "running": False}], 0, 0, getattr(e, "code", 0) == 404
        notes.append("The coordinator %s, so it isn't known where jobs ran: only this project is looked at.%s" % (
            "is older than this command" if old else "doesn't answer", " To see all, " + RESTART + "." if old else ""))
    near = [f for f in folders if not remote(f["path"])]
    if len(near) < len(folders):
        n = len(folders) - len(near)
        notes.append("Not looked at: %d folder%s on a network volume." % (n, "" if n == 1 else "s"))
    return near, days, keep, notes


def main(args, api):
    home = os.path.realpath(os.path.expanduser("~"))
    folders, days, keep, notes = known_folders(api)
    as_json = getattr(args, "json", False)
    if not as_json:
        for line in volumes([home, os.getcwd()] + [f["path"] for f in folders], keep) + notes:
            print(line)
    sys.stdout.flush()
    until = time.monotonic() + args.seconds
    roots = gather(folders, home, until)
    gently()            # (not before: git gets only 5 s for its answer, and a worktree that it doesn't name is missing in the list)
    copies, builds, skipped = look(roots, home, until)
    where = "where loadcap jobs ran in the last %d days" % days if days else "here"

    def about(f):
        return used(f, builds, days), "a loadcap job is running in this project: leave it" if f["running"] else f.get("how")
    if as_json:
        rows = [dict(f, kind="copy", last_job=f["last_at"] or None, how=None) for f in copies]
        rows += [dict(f, kind="build", last_job=f["last_at"] or None) for f in builds]
        for f in rows:
            for key in ("closed", "last_at"):
                f.pop(key, None)
        up = incomplete(copies + builds, skipped, until, notes)
        print(json.dumps({"schema": 1, "complete": not up, "folders": rows, "notes": notes}, indent=2))
        return 0
    show("Worktrees and temporary copies %s (with their build folders):" % ("of the projects " + where if days else where), copies, home, about)
    if copies:
        print("  `git worktree remove` deletes ignored files such as .env without asking.")
    others = [b for b in builds if not any(b["path"].startswith(c["path"] + os.sep) for c in copies)]
    show("%s %s:" % ("Other build folders" if copies else "Build folders", where), others, home, about)
    up = incomplete(copies + builds, skipped, until)
    if system.WINDOWS and (copies or builds):
        print("\nWindows doesn't delete files that are in use: close the dev servers and editors of a project first.")
    if copies or builds or not up:
        print("\nNothing was deleted." if copies or builds else "\nNo worktrees, temporary copies or build folders found %s." % where)
    return 0
