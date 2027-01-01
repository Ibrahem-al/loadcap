"""How the Claude Code that runs this hook was started: its options, and the program above it.

Nothing that Claude Code tells a hook says whether somebody answers its questions: a chat in an app and a `claude -p` that the agent
of this chat starts give their hooks the same variables. The options tell them apart: an app that takes the questions passes
`--permission-prompt-tool stdio` (Claude Code's Agent SDK does it for the app), and a plain `claude -p` has nobody to ask.
They come from the system. What can't be read is unknown, and then the hook acts as it does without them."""
import json
import os
import re
import sys

# Where a person answers in the app's window, by what the app gives Claude Code (docs/works-with.md): CLAUDE_CODE_ENTRYPOINT, a variable of
# its own, or the adapter for Claude Code that Zed and others start. Not sdk-ts, sdk-py and sdk-cli, which are everybody's: there a program may answer,
# and one that only knows `npm test` would refuse `loadcap run -- npm test`. (Claude Desktop and VS Code count as attended anyway.)
APPS = {"orca", "t3-code"}
VARIABLES = ("PASEO_AGENT_ID", "VK_WORKSPACE_ID")
ADAPTER = re.compile(r"[/\\]claude-(agent|code)-acp([/\\]|$)|[/\\]adapters[/\\]claude-acp\.m?js$")         # (the second: Emdash's copy)
CLAUDE = re.compile(r"(^|[/\\])claude((?i:\.exe)|[/\\]versions[/\\][^/\\]+)?$|[/\\]claude-code[/\\]")
PROC = "/proc"
SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "ash", "busybox", "cmd", "powershell", "pwsh"}
RULE = re.compile(r"(?:^|(?<=[\s,]))(?:Bash|PowerShell)\((?:\\.|[^\\])*?\)(?=[\s,]|$)", re.S)
LISTS = {"--allowedTools": "allow", "--allowed-tools": "allow", "--disallowedTools": "deny", "--disallowed-tools": "deny"}


def linux(pid):
    """-> (the words of its command line, its parent)"""
    with open("%s/%d/stat" % (PROC, pid), "rb") as f:
        ppid = int(f.read().rpartition(b")")[2].split()[1])         # (the name in the brackets can have any character)
    with open("%s/%d/cmdline" % (PROC, pid), "rb") as f:
        return f.read().rstrip(b"\0").decode("utf-8", "replace").split("\0"), ppid


def mac(pid):
    """The same. (Not from ps: macOS starts no setuid program in a sandbox, and ps doesn't show where a word ends.)"""
    import ctypes
    import struct
    lib = ctypes.CDLL(None, use_errno=True)
    info = ctypes.create_string_buffer(64)
    if lib.proc_pidinfo(pid, 13, ctypes.c_uint64(0), info, 64) != 64:           # PROC_PIDT_SHORTBSDINFO
        raise OSError(ctypes.get_errno(), "proc_pidinfo")
    ppid, uid = struct.unpack_from("I", info, 4)[0], struct.unpack_from("I", info, 36)[0]
    if uid != os.getuid():
        return [], ppid                 # (login, say: its command line can't be read, and it is not the agent)
    size = ctypes.c_size_t(1 << 20)                                             # (ARG_MAX)
    args = ctypes.create_string_buffer(size.value)
    if lib.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, args, ctypes.byref(size), None, ctypes.c_size_t(0)):         # KERN_PROCARGS2
        raise OSError(ctypes.get_errno(), "sysctl")
    # the number of arguments, the program's path, zeros, the arguments, the environment
    rest = ctypes.string_at(args, size.value)[4:].partition(b"\0")[2].lstrip(b"\0")
    return [w.decode("utf-8", "replace") for w in rest.split(b"\0")[:struct.unpack_from("i", args)[0]]], ppid


def windows(pid):
    """The same, and when it was started."""
    import ctypes
    from ctypes import wintypes as w
    k, nt, shell = (ctypes.WinDLL(n, use_last_error=True) for n in ("kernel32", "ntdll", "shell32"))
    k.OpenProcess.restype, k.OpenProcess.argtypes = w.HANDLE, (w.DWORD, w.BOOL, w.DWORD)
    k.CloseHandle.argtypes = k.LocalFree.argtypes = (ctypes.c_void_p,)
    k.GetProcessTimes.argtypes = (w.HANDLE,) + (ctypes.POINTER(ctypes.c_uint64),) * 4
    nt.NtQueryInformationProcess.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.POINTER(w.ULONG))
    shell.CommandLineToArgvW.restype, shell.CommandLineToArgvW.argtypes = ctypes.POINTER(w.LPWSTR), (w.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    h = k.OpenProcess(0x1000, False, pid)                                       # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        born, times, size = ctypes.c_uint64(), [ctypes.c_uint64() for _ in range(3)], w.ULONG()
        basic, line = (ctypes.c_size_t * 6)(), ctypes.create_string_buffer(70000)       # (a command line has at most 32,767 characters)
        if not k.GetProcessTimes(h, ctypes.byref(born), *map(ctypes.byref, times)):
            raise ctypes.WinError(ctypes.get_last_error())
        for kind, into in ((0, basic), (60, line)):                             # ProcessBasicInformation, ProcessCommandLineInformation
            if nt.NtQueryInformationProcess(h, kind, into, ctypes.sizeof(into), ctypes.byref(size)):
                raise OSError("NtQueryInformationProcess")
    finally:
        k.CloseHandle(h)
    # a UNICODE_STRING: its length in bytes, and where the text is (in the same buffer)
    length, at = ctypes.c_ushort.from_buffer(line).value, ctypes.c_void_p.from_buffer(line, ctypes.sizeof(ctypes.c_void_p)).value
    text, n = ctypes.string_at(at, length).decode("utf-16-le", "replace") if at else "", ctypes.c_int()
    words = shell.CommandLineToArgvW(text, ctypes.byref(n)) if text.strip() else None       # (of an empty line it makes our own path)
    try:
        return words[:n.value] if words else [], basic[5], born.value           # (its parent: InheritedFromUniqueProcessId)
    finally:
        k.LocalFree(words)


def processes():
    """The words of each process above this one, the nearest first."""
    look = {"darwin": mac, "linux": linux, "win32": windows}.get(sys.platform)
    out, pid, born = [], os.getppid() if look else 0, None
    try:
        if look is windows:
            born = windows(os.getpid())[2]
        while pid > 1 and len(out) < 30:
            words, parent, *when = look(pid)
            if when and when[0] > born:     # (the parent has ended, and Windows has given its number to a younger process)
                break
            out.append(words)
            pid, born = parent, when and when[0]
    except (OSError, ValueError, IndexError):
        pass
    return out


def _options(words):
    """[(option, value), ...]: `--a=x`, `--a x y` and `--a` alone, whose value is ""."""
    out, name = [], None
    for w in words[1:]:
        if w.startswith("-"):
            name, _, value = w.partition("=")
            out.append((name, value))
        elif name:
            out.append((name, w))
    return out


def _name(program):
    """`-zsh` is zsh, and `C:\\Windows\\system32\\cmd.exe` cmd."""
    return re.sub(r"(?i)\.exe$", "", re.split(r"[/\\]", program)[-1].lstrip("-")).lower()


def _is_claude(words):
    return any(CLAUDE.search(w) for w in words[:2])


_known = []         # what session() found: a hook is a process of its own, and nothing above it changes


def session():
    """(options of Claude Code, the words of each process above it), or None."""
    if not _known:
        lines = processes()
        n = next((i for i, words in enumerate(lines) if _is_claude(words)), None)
        _known.append(None if n is None else (_options(lines[n]), lines[n + 1:]))
    return _known[0]


def who_answers(env=os.environ):
    """In a run without a terminal: "person", "nobody", or "app", where something answers and it isn't sure that a person does."""
    named = env.get("CLAUDE_CODE_ENTRYPOINT") in APPS or any(env.get(v) for v in VARIABLES)
    if session() is None:
        return "app" if named else "nobody"
    options, above = session()
    if ("--permission-prompt-tool", "stdio") not in options or ("--permission-prompts", "none") in options:
        return "nobody"
    if any(map(_is_claude, above)):         # (a program that an agent in the app has started: it has the app's variables too)
        return "app"
    starter = next((w for w in above if w and _name(w[0]) not in SHELLS), [])
    return "person" if named or any(ADAPTER.search(w) for w in starter[:3]) else "app"


def settings():
    """[(option, settings), ...]: the permission rules in Claude Code's options, in the form of a settings file."""
    out = []
    for name, value in (session() or ([],))[0]:
        if name in LISTS:
            out.append((name, {"permissions": {LISTS[name]: RULE.findall(value)}}))
        elif name in ("--settings", "--managed-settings") and value:       # (the second from an app: always JSON)
            if not value.lstrip().startswith("{"):
                with open(os.path.join(os.environ.get("CLAUDE_PROJECT_DIR") or "", os.path.expanduser(value)), encoding="utf-8") as f:
                    value = f.read()
            out.append((name, json.loads(value)))
    return out
