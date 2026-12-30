"""What differs between Windows and the other systems: starting a command as a group of its own, reaching that group,
and a few facts about processes. macOS and Linux: the plain calls below. Windows: the same names from windows.py.

UNSUPPORTED says what this system cannot do yet, as {feature: message}. Whoever offers such a feature refuses with
that message instead of doing nothing. It is empty on macOS and Linux.

The coordinator (core/) works with process groups and signals. It imports `os` and `signal` from here: the standard
modules, and on Windows the same with the few names added that are missing there.
"""
import os
import signal
import subprocess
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
    NO_ACCESS = None                # what it means when a command's processes may not be looked at
    STOPS_AT_ONCE = False           # is a stopped group gone at once, or asked first (SIGTERM) and killed later?
    SWAP_GROWS_WHEN_SHORT = True    # does more swap in use mean that memory is short? (core/guard.py)
    SHELL_HINT = "sh -c '...'"      # how several commands become one
    TEST_JOBS = (("sleep", "2"), ("echo", "the second job runs"))       # of `loadcap doctor`
    group_members = footprint = pressure = None     # (core/procs.py and sysmon.py have their own)
    group_stopped = watchdog = limit_cpu = None     # (so has core/throttle.py)
    login_start = login_there = None                # (install.py, doctor.py: launchd, systemd)

    def own_group(_candidate=None):
        """The process group of this process."""
        return os.getpgrp()

    def start(cmd, env=None, own_group=True):
        """Start a command, by default as the leader of a new session and process group. -> its Popen"""
        return subprocess.Popen(cmd, env=env, start_new_session=True) if own_group else subprocess.Popen(cmd)

    def in_own_group(_proc):
        """Did start() manage to give it a group that the coordinator can reach?"""
        return True

    def pass_on(proc, signum, group=True, missed=False):
        """A signal that `loadcap run` got is for its command. missed: it came before the command had started."""
        if not group:
            proc.send_signal(signum)
            return
        os.killpg(proc.pid, signum)
        if signum == signal.SIGTERM:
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

    def exit_code(rc):
        """A child's return code as a shell reports it: killed by signal N -> 128 + N (SIGTERM -> 143)."""
        return 128 - rc if rc < 0 else rc

    def command_line(cmd):
        import shlex
        return shlex.join(cmd)

    def program_name(name):
        """A program's file name without what only this system adds to it."""
        return name

    def spawn_detached(argv, **kw):
        """Start a background process that outlives this one and its terminal."""
        return subprocess.Popen(argv, start_new_session=True, close_fds=True, **kw)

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

    def newline_of(_path):
        """The newline argument for writing a text file of the user again."""
        return None

    def prepare_output():
        pass


def refuse(feature):
    """The message when this system cannot do `feature`, else None."""
    return UNSUPPORTED.get(feature)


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
