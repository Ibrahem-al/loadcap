"""For `loadcap leftovers` on Windows (imported there only): what neither Python nor psutil tells about a process, and how one is ended.

Windows keeps the number of the process that started another one, but not whether that is still the same process: leftovers.py compares
their births. There is no nohup whose trace could be read and no session that a terminal leads, so this looks at the console instead."""
import ctypes
import threading
from ctypes import wintypes as w

LOOK_S = 1.0                # so long it waits for an answer about an open file (_within)
CONSOLE_HOSTS = {"conhost.exe", "openconsole.exe"}      # one runs beside each console and ends with its last program

CONSOLE_WINDOWS = {"ConsoleWindowClass", "PseudoConsoleWindow"}     # (Windows says that these belong to a program in the console)

_k, _a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
_nt, _u = ctypes.WinDLL("ntdll"), ctypes.WinDLL("user32")
_TERMINATE, _VM_READ, _DUP_HANDLE, _QUERY, _QUERY_LIMITED, _SYNCHRONIZE = 0x1, 0x10, 0x40, 0x400, 0x1000, 0x100000
_BASIC, _WOW64, _CONSOLE_HOST = 0, 26, 49           # PROCESSINFOCLASS
_PIPE, _NULL, _CONSOLE, _DISK = 0x11, 0x15, 0x50, 0x7           # the device types
_BROKEN_PIPE = 109


def _api(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, args
    return f


_OpenProcess = _api(_k, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_CloseHandle = _api(_k, "CloseHandle", w.BOOL, w.HANDLE)
_CurrentProcess = _api(_k, "GetCurrentProcess", w.HANDLE)
_Terminate = _api(_k, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
_Wait = _api(_k, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
_Duplicate = _api(_k, "DuplicateHandle", w.BOOL, w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD)
_ReadMemory = _api(_k, "ReadProcessMemory", w.BOOL, w.HANDLE, w.LPCVOID, w.LPVOID, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
_PeekPipe = _api(_k, "PeekNamedPipe", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, w.LPDWORD, w.LPDWORD, w.LPDWORD)
_PathOf = _api(_k, "GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
_OpenToken = _api(_a, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
_TokenInfo = _api(_a, "GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPDWORD)
_SidLength = _api(_a, "GetLengthSid", w.DWORD, w.LPVOID)
_ProcessInfo = _api(_nt, "NtQueryInformationProcess", ctypes.c_long, w.HANDLE, ctypes.c_int, w.LPVOID, w.ULONG, w.LPVOID)
_VolumeInfo = _api(_nt, "NtQueryVolumeInformationFile", ctypes.c_long, w.HANDLE, w.LPVOID, w.LPVOID, w.ULONG, ctypes.c_int)

_EACH = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
_EnumWindows = _api(_u, "EnumWindows", w.BOOL, _EACH, w.LPARAM)
_IsVisible = _api(_u, "IsWindowVisible", w.BOOL, w.HWND)
_ClassName = _api(_u, "GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
_PidOfWindow = _api(_u, "GetWindowThreadProcessId", w.DWORD, w.HWND, w.LPDWORD)


class _Open(object):
    """with _Open(pid, access) as h: the open process, or None."""

    def __init__(self, pid, access):
        self.h = _OpenProcess(access, False, pid)

    def __enter__(self):
        return self.h

    def __exit__(self, *_exc):
        if self.h:
            _CloseHandle(self.h)


# ------------------------------------------------------------------------------------------------ whose it is
def _user(process):
    """The SID of the user a process runs as, or None. (Not by name: a name can take seconds to look up in a company's network.)"""
    token, size = w.HANDLE(), w.DWORD()
    if not _OpenToken(process, 0x8, ctypes.byref(token)):           # TOKEN_QUERY
        return None
    try:
        buf = ctypes.create_string_buffer(256)
        if not _TokenInfo(token, 1, buf, len(buf), ctypes.byref(size)):             # TokenUser
            return None
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        return ctypes.string_at(sid, _SidLength(sid))
    finally:
        _CloseHandle(token)


_me = []


def is_mine(pid):
    """Does it run as this user? None: that can't be read, as with a program that was started as administrator."""
    if not _me:
        _me.append(_user(_CurrentProcess()))
    with _Open(pid, _QUERY_LIMITED) as h:
        user = _user(h) if h else None
    return user == _me[0] if user and _me[0] else None


# --------------------------------------------------------------------------------------- consoles and windows
def console(pid):
    """Which console it has: a number that all programs of one console share. 0: none, or it can't be told."""
    host = ctypes.c_size_t()
    with _Open(pid, _QUERY_LIMITED) as h:
        if not h or _ProcessInfo(h, _CONSOLE_HOST, ctypes.byref(host), ctypes.sizeof(host), None) < 0:
            return 0
    return host.value & ~3              # (the lowest bits are flags)


def with_window():
    """The pids of the programs that have a window of their own on this desktop, also a minimised one. A console doesn't count."""
    out = set()

    def look(window, _):
        pid, name = w.DWORD(), ctypes.create_unicode_buffer(256)
        if _IsVisible(window) and _ClassName(window, name, len(name)) and name.value not in CONSOLE_WINDOWS:
            _PidOfWindow(window, ctypes.byref(pid))
            out.add(pid.value)
        return True
    _EnumWindows(_EACH(look), 0)
    return out


# ------------------------------------------------------------------------------------------- standard input and output
def streams(pid):
    """As Proc.streams(). Only for a 64-bit program, read by a 64-bit Python: for others it can't be told."""
    out = {}
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return out
    with _Open(pid, _QUERY | _VM_READ | _DUP_HANDLE) as h:
        for fd, number in enumerate(_standard_handles(h) if h else ()):
            copy = w.HANDLE()
            if number and _Duplicate(h, number, _CurrentProcess(), ctypes.byref(copy), 0, False, 2):        # DUPLICATE_SAME_ACCESS
                what = _within(lambda c=copy: _what(c))
                if what is _Busy:
                    what = "pipe" if fd == 0 else None
                if what:
                    out[fd] = what
    return out


def _standard_handles(h):
    """Its handles for input and output, as they are in its own memory (PEB, ProcessParameters), or ()."""
    basic, wow64, params, both = (ctypes.c_size_t * 6)(), ctypes.c_size_t(), ctypes.c_size_t(), (ctypes.c_size_t * 2)()
    if _ProcessInfo(h, _WOW64, ctypes.byref(wow64), 8, None) < 0 or wow64.value or _ProcessInfo(h, _BASIC, basic, 48, None) < 0:
        return ()
    if not (_ReadMemory(h, basic[1] + 0x20, ctypes.byref(params), 8, None) and _ReadMemory(h, params.value + 0x20, both, 16, None)):
        return ()
    return tuple(both)


class _Busy(object):
    """No answer: Windows lets nobody ask about a pipe or console while its program waits in a read. When the other end is closed that
    read is over, so for a pipe this means that somebody still holds it."""


def _within(ask):
    """What ask() says, or _Busy. (The thread that still waits ends with this process.)"""
    got = [_Busy]

    def run():
        got[0] = ask()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(LOOK_S)
    return got[0]


def _what(handle):
    try:
        device, status = (w.ULONG * 2)(), (ctypes.c_size_t * 2)()
        if _VolumeInfo(handle, status, device, 8, 4) < 0:            # FileFsDeviceInformation
            return None
        if device[0] == _PIPE:
            broken = not _PeekPipe(handle, None, 0, None, None, None) and ctypes.get_last_error() == _BROKEN_PIPE
            return "closed pipe" if broken else "pipe"
        if device[0] == _DISK:
            path = ctypes.create_unicode_buffer(32768)
            return path.value.replace("\\\\?\\", "", 1) if 0 < _PathOf(handle, path, len(path), 0) < len(path) else None
        return {_NULL: "null", _CONSOLE: "terminal"}.get(device[0])
    finally:
        _CloseHandle(handle)


# ---------------------------------------------------------------------------------------------------- ending
def hold(pid):
    """A handle to end this process with, or None. While it is open, Windows gives the number to no other process."""
    return _OpenProcess(_TERMINATE | _QUERY_LIMITED | _SYNCHRONIZE, False, pid)


def has_ended(handle):
    return _Wait(handle, 0) == 0


def end(handle):
    _Terminate(handle, 1)


def let_go(handle):
    _CloseHandle(handle)
