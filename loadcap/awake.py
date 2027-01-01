"""Windows: what caffeinate is on macOS and systemd-inhibit on Linux. Nothing here keeps the screen on.

The computer doesn't go to sleep by itself while a process has a "power request". Windows takes that back when the process ends, however
it ends, so nothing has to be cleaned up. `powercfg /requests`, as administrator, names who has one, and why.

`loadcap run` and `loadcap awake -- command` keep it themselves. For `loadcap awake -m 90`, which returns at once, this file runs as a
program of its own, without the rest of loadcap:  python -I -S -X utf8 awake.py SECONDS"""
import ctypes
import sys
import time

_SYSTEM_REQUIRED, _SIMPLE_STRING = 1, 1     # POWER_REQUEST_TYPE, REASON_CONTEXT.Flags


class _Reason(ctypes.Structure):            # REASON_CONTEXT; the last two are only there for its size (its union has a longer form)
    _fields_ = [("version", ctypes.c_ulong), ("flags", ctypes.c_ulong), ("text", ctypes.c_wchar_p),
                ("more", ctypes.c_ulong * 2), ("strings", ctypes.c_void_p)]


def hold(why):
    """From now on, until this process ends. OSError: Windows refuses it."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.PowerCreateRequest.restype, k.PowerCreateRequest.argtypes = ctypes.c_void_p, [ctypes.POINTER(_Reason)]
    k.PowerSetRequest.argtypes = [ctypes.c_void_p, ctypes.c_int]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    request = k.PowerCreateRequest(ctypes.byref(_Reason(0, _SIMPLE_STRING, why)))
    if request in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k.PowerSetRequest(request, _SYSTEM_REQUIRED):
        e = ctypes.WinError(ctypes.get_last_error())
        k.CloseHandle(request)
        raise e


def main(seconds):
    end = time.monotonic() + seconds        # (on Windows this clock goes on while the computer sleeps, and one long sleep() would not)
    try:
        hold("loadcap awake")
    except OSError as e:
        sys.exit(str(e))
    print("held", flush=True)               # `loadcap awake` waits for this word
    while time.monotonic() < end:
        time.sleep(max(0.0, min(30.0, end - time.monotonic())))


if __name__ == "__main__":
    main(float(sys.argv[1]))
