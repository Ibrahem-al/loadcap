"""Which `loadcap` command belongs to this very installation (GET /settings: `approx_command`).

The agents' hook may give its size estimates as --approx-cpu/--approx-ram only to a loadcap that knows these options:
to any other one they are a usage error, and the user's command would not run. Two installations can be on one
machine, so the coordinator names the one command that is certain to load the code on disk beside this file.
"""
import glob
import os
import site
import sys
import sysconfig

HERE = os.path.dirname(os.path.abspath(__file__))
OPTIONS = ("--approx-cpu", "--approx-ram")
_seen = {}


def _knows_options():
    """Does the cli.py on disk have the options now? This process may be older than it: another version can be
    installed over a running coordinator. The file is read again only when it has changed."""
    path = os.path.join(HERE, "cli.py")
    st = os.stat(path)
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    if _seen.get("key") != key:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        _seen.update(key=key, ok=all('"%s"' % o in text for o in OPTIONS))
    return _seen["ok"]


def _imports_us(lib, parent):
    """Does a program that has `lib` as its site-packages import loadcap from the folder `parent`?"""
    if os.path.realpath(lib) == parent:
        return True
    if os.path.exists(os.path.join(lib, "loadcap")):
        return False
    for pth in glob.glob(os.path.join(glob.escape(lib), "*loadcap*.pth")):      # an editable install
        with open(pth, encoding="utf-8") as f:
            if any(os.path.realpath(line.strip()) == parent for line in f if line.strip()):
                return True
    return False


def _runs_this_python(command):
    """Outside a virtual environment, several Pythons can share one folder of commands (/usr/local/bin, ~/.local/bin),
    and the last one to install loadcap owns the command there. Its first line names it."""
    if sys.prefix != sys.base_prefix:
        return True
    with open(command, encoding="utf-8", errors="replace") as f:
        first = f.readline().strip()
    return first.startswith("#!") and os.path.realpath(first[2:].strip()) == os.path.realpath(sys.executable)


def approx_command():
    """The real path of that command, or None when there is none (a clone run with `python -m`) or it is not certain."""
    try:
        if not _knows_options():
            return None
        parent = os.path.realpath(os.path.dirname(HERE))
        places = [(sysconfig.get_path("purelib"), sysconfig.get_path("scripts")),
                  (site.getusersitepackages(), os.path.join(site.getuserbase(), "bin"))]
        for lib, scripts in places:
            command = os.path.join(scripts, "loadcap")
            if os.path.isfile(command) and _imports_us(lib, parent) and _runs_this_python(command):
                return os.path.realpath(command)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None
