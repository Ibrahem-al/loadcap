"""What differs between Windows and the other systems: starting a command as a group of its own, reaching that group,
and a few facts about processes. macOS and Linux: the plain calls below. Windows: the same names from windows.py.

UNSUPPORTED says what this system cannot do yet, as {feature: message}. Whoever offers such a feature refuses with
that message instead of doing nothing. It is empty on macOS and Linux.

The coordinator (core/) works with process groups and signals. It imports `os` and `signal` from here: the standard
modules, and on Windows the same with the few names added that are missing there.
"""
import atexit
import glob
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading

WINDOWS = os.name == "nt"

if WINDOWS:
    from .windows import *  # noqa: F401,F403
    from .windows import core_os as os, core_signal as signal  # noqa: F811
else:
    import resource

    UNSUPPORTED = {}
    SIGHUP = signal.SIGHUP
    END_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)        # what tells `loadcap run` to end
    CMD_EXE = None                  # (Windows: the full path of cmd.exe)
    QUIT = signal.SIGQUIT           # Ctrl-\: it ends most commands, and Java and Go programs show their threads
    RESIZED = signal.SIGWINCH       # the terminal's window has another size now
    NO_ACCESS = None                # what it means when a command's processes may not be looked at
    STOPS_AT_ONCE = False           # is a stopped group gone at once, or asked first (SIGTERM) and killed later?
    SWAP_GROWS_WHEN_SHORT = True    # does more swap in use mean that memory is short? (core/guard.py)
    SHELL_HINT = "sh -c '...'"      # how several commands become one
    ENV_HINT = "put {0}= in front of `loadcap run`"
    TEST_JOBS = (("sleep", "2"), ("echo", "the second job runs"))       # of `loadcap doctor`
    group_members = footprint = pressure = None     # (core/procs.py and sysmon.py have their own)
    idle_seconds = None             # (core/when.py)
    group_stopped = watchdog = limit_cpu = None     # (so has core/throttle.py)
    login_start = login_there = None                # (install.py, doctor.py: launchd, systemd)

    def tool(cmd):
        """cmd, for a program that loadcap itself starts by its name, such as git. (Windows would look in the current folder first.)"""
        return cmd

    def in_no_folder(name):
        """Is there surely no such program? Only for a bare name, which start() looks up in the PATH."""
        return "/" not in name and not any(os.path.lexists(os.path.join(folder, name)) for folder in os.get_exec_path())

    def own_group(_candidate=None):
        """The process group of this process."""
        return os.getpgrp()

    def keyboard(own_group=True):
        """The stdin of a new command, for Popen. In the background (`loadcap run ... &`) the system would stop it when it reads
        from the terminal, but not in a session of its own: there it would take what is typed into the shell."""
        try:
            return subprocess.DEVNULL if own_group and os.tcgetpgrp(0) != os.getpgrp() else None
        except OSError:         # (no terminal, or not ours)
            return None

    def inherited():
        """The files above 2 that whoever started this process left open for it: `diff <(a) <(b)`, `3>log`, the places of `make -j`.
        They are the command's. (What Python opens itself is closed when a program starts.)"""
        out = []
        try:
            for fd in sorted(int(n) for n in os.listdir("/dev/fd")):
                try:
                    out += [fd] * (fd > 2 and os.get_inheritable(fd))
                except OSError:         # (the one that listed them)
                    pass
        except (OSError, ValueError):   # (a container without /proc)
            pass
        return tuple(out)

    def start(cmd, env=None, own_group=True, fds=(), first=None):
        """Start a command, by default as the leader of a new session and process group. fds: open files it gets too. first: called in
        the new process before it is the command. -> its Popen"""
        return subprocess.Popen(cmd, env=env, start_new_session=own_group, pass_fds=fds, stdin=keyboard(own_group), preexec_fn=first)

    def in_own_group(_proc):
        """Did start() manage to give it a group that the coordinator can reach?"""
        return True

    def pass_on(proc, signum, group=True, missed=False):
        """A signal that `loadcap run` got is for its command. missed: it came before the command had started."""
        if not group:
            proc.send_signal(signum)
            return
        os.killpg(proc.pid, signum)
        if signum in (signal.SIGINT, signal.SIGTERM):       # (a paused command gets them only when it goes on)
            os.killpg(proc.pid, signal.SIGCONT)

    def wait(proc):
        """proc.wait(), in which a signal is handled at once. macOS hands one now and then to another thread than the main one, which runs
        the handlers: in waitpid() it would not wake up before the command ends, and Ctrl-C or SIGTERM would come too late."""
        if threading.current_thread() is not threading.main_thread():
            return proc.wait()
        woken, wake = os.pipe()
        os.set_blocking(wake, False)
        mine, over = os.dup(wake), []

        def reap():
            try:
                proc.wait()
            finally:
                over.append(True)
                try:
                    os.write(mine, b".")
                except OSError:         # (a handler has ended the waiting)
                    pass
                os.close(mine)
        before = signal.set_wakeup_fd(wake, warn_on_full_buffer=False)      # (Python writes to it whichever thread gets a signal)
        try:
            threading.Thread(target=reap, daemon=True).start()
            while not over:
                os.read(woken, 64)
        finally:
            signal.set_wakeup_fd(before)
            os.close(wake)
            os.close(woken)
        return proc.wait()

    def ended(_proc):
        """The command has exited. (What it left running goes on.)"""

    def children_cpu():
        """CPU seconds of the commands this process started and waited for, with everything below them."""
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime + r.ru_stime

    def end_by_ctrl_c():
        """End as Ctrl-C ends a program, not with exit code 130: after that bash and sh go on with the next line of a script."""
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        atexit._run_exitfuncs()         # (a signal leaves them out)
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        os.kill(os.getpid(), signal.SIGINT)

    def exit_code(rc):
        """A child's return code as a shell reports it: killed by signal N -> 128 + N (SIGTERM -> 143)."""
        return 128 - rc if rc < 0 else rc

    def command_line(cmd):
        import shlex
        return shlex.join(cmd)

    def program_name(name):
        """A program's file name without what only this system adds to it."""
        return name

    class _Orphan:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            """None while it runs. (It isn't our child, so its exit code is unknown.)"""
            return None if pid_exists(self.pid) else 0

    def spawn_detached(argv, **kw):
        """Start a background process that outlives this one and its terminal. A helper starts it and exits, so that it isn't
        a child of this process: some apps end everything below a terminal they close, whatever session it is in."""
        code = "import os, subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True); " \
               "os.write(int(sys.argv[1]), b'%d' % p.pid); os._exit(0)"
        r, w = os.pipe()
        with open(r, "rb") as answer:
            try:
                subprocess.run([sys.executable, "-I", "-S", "-c", code, str(w)] + argv, pass_fds=(w,), check=True, **kw)
            finally:
                os.close(w)
            return _Orphan(int(answer.read()))

    def still_held(_pgid):
        """Did a stop or continue get only half way? (A signal reaches the whole group.)"""
        return False

    def when_ended(_pid):
        """-> a function that waits for what ends a moment after this process."""
        return lambda: None

    def pid_exists(pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def is_anothers(pid):
        """Is this number that of another user's process? (Also of one that /proc hides.)"""
        try:
            os.kill(pid, 0)
        except PermissionError:
            return True
        except (OSError, OverflowError):
            pass
        return False

    def is_mine(p):
        """Does psutil.Process p belong to this user?"""
        return p.uids().real == os.getuid()

    def port_help(port, other):
        """What to do about a port that another program has."""
        return ("  Stop that program (`lsof -nP -iTCP:%d -sTCP:LISTEN` names it), or give loadcap another port and data "
                "folder.\n  Put this in your shell profile, so that your agents get it too:\n"
                "  export LOADCAP_PORT=%d LOADCAP_HOME=~/.loadcap-%d" % (port, other, other))

    def set_both_help(port):
        return "  export LOADCAP_PORT=%d LOADCAP_HOME=~/.loadcap-%d" % (port, port)

    def typed_in():
        """Is our stdin a terminal?"""
        return bool(sys.stdin and sys.stdin.isatty())

    def prepare_output():
        """With LC_ALL=de_DE.ISO8859-1, say: a character that it does not know (in a label or a path) is shown as \\u...., never an error."""
        if getattr(sys.stdout, "errors", None) == "strict" and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")


def reader_gone():
    """Does nobody read our output any more, as after `loadcap agents show | head -1`? Then the rest goes nowhere, also what Python
    itself writes at its end: it would complain about a broken pipe."""
    try:
        sys.stdout.flush()
    except BrokenPipeError:
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, sys.stdout.fileno())
        os.close(nowhere)
        return True
    except (AttributeError, OSError, ValueError):       # (no stdout, or a full disk: Python says that itself)
        pass
    return False


def leave(code):
    """sys.exit(code) for a program whose threads may still be there: a request that waits for its answer, a wait that is just over.
    When Python before 3.14 ends, it frees what such a thread goes on with, and one that comes back at that moment crashes the whole
    process (python/cpython#124878): SIGSEGV, and not the exit code of a build that had passed. So: what is left to write, and gone."""
    if not (code is None or isinstance(code, int)):
        return                  # (words to print: sys.exit does that)
    atexit._run_exitfuncs()
    reader_gone()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except AttributeError:          # (it was closed from the start)
            pass
        except (OSError, ValueError):       # (a full disk: Python says that itself)
            return
    os._exit(code or 0)


def private_folder(path, close=False):
    """Make a folder for this user alone. close: and close one of ours that is there already. Not with 0o700 on Windows: there Python 3.12.4 and newer then lets in only the owner and
    administrators, and what a program makes that runs as administrator belongs to the administrators. After that the same user could
    not open it from an ordinary terminal. (A folder in the user's own is private there anyway.)"""
    os.makedirs(path, 0o777 if WINDOWS else 0o700, exist_ok=True)
    if close and not WINDOWS:
        st = os.stat(path)
        if st.st_mode & 0o077 and st.st_uid == os.getuid():
            try:
                os.chmod(path, st.st_mode & 0o700)
            except OSError:         # (not every file system can)
                pass


def private_file(path):
    """Make an empty file for this user alone before SQLite does, and close one that is there already: the folder around it may be open to
    others (make_home in service.py), and SQLite gives the files beside it the same rights. Never opened when it is there: closing it
    would drop the locks that this process has on it. What can't be changed stays as it is."""
    if WINDOWS:
        return
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        for p in [path + end for end in ("", "-wal", "-shm", "-journal")] + glob.glob(glob.escape(path) + ".damaged-*"):
            try:
                st = os.stat(p)
                if st.st_mode & 0o077 and st.st_uid == os.getuid() and stat.S_ISREG(st.st_mode):
                    os.chmod(p, st.st_mode & 0o700)
            except OSError:
                pass


def start_of(path, most=1 << 20):
    """The text at the beginning of a file that comes with a project, "" for anything but a file: a link to /dev/zero has no end, and
    nobody may ever write to a pipe. OSError when it isn't there."""
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), encoding="utf-8", errors="replace") as f:
        return f.read(most) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else ""


def newline_of(path):
    """Text files of the user keep the line ends they have; a new one gets those of Unix, as agents write them."""
    try:
        with open(path, "rb") as f:
            return "\r\n" if b"\r\n" in f.read() else "\n"
    except OSError:
        return "\n"


def write_whole(path, text, mode=0o666, like=None, **how):
    """The file has its old content or the new one, never half of it: not on a full disk, and not when two write it at once (each
    has a file of its own beside it, which goes when this fails). like: the file whose permissions it gets. how: for open()."""
    tmp = os.path.join(os.path.dirname(path), ".%s.loadcap-%d" % (os.path.basename(path), os.getpid()))
    if os.path.lexists(tmp):            # (a link too: written through, it would empty the file behind it)
        os.unlink(tmp)
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8", **how) as f:
            f.write(text)
        if like:
            shutil.copymode(like, tmp)
        os.replace(tmp, path)
    except BaseException as e:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        if isinstance(e, OSError) and e.filename in (None, tmp) and not e.filename2:    # (nobody knows the name of tmp)
            e.filename = path
        raise


def split_line(line):
    """The words that command_line() put together. ValueError when they can't be told."""
    import shlex
    return _windows_words(line) if WINDOWS else shlex.split(line)


def _windows_words(line):
    """By Windows' rules: a backslash means something only in front of a double quote. (Here, so that it is tested everywhere.)"""
    import re
    out, word, quoted = [], None, False
    for slashes, c in re.findall(r"(\\*)([^\\]|$)", line):
        if c == '"':
            word = (word or "") + slashes[:len(slashes) // 2] + (c if len(slashes) % 2 else "")
            quoted ^= not len(slashes) % 2
            continue
        if slashes:
            word = (word or "") + slashes
        if c and (quoted or c not in " \t"):
            word = (word or "") + c
        elif c and word is not None:
            out, word = out + [word], None
    return out if word is None else out + [word]


def refuse(feature):
    """The message when this system cannot do `feature`, else None."""
    return UNSUPPORTED.get(feature)
