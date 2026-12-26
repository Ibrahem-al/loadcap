"""What bench/oversubscribed.py reads and resets on macOS: the kernel's own counters (those of vm_stat and
`sysctl vm.swapusage`), without starting a process for each sample. There is no PSI and no OOM-kill counter on macOS;
docs/benchmark.md says what is measured instead."""
import ctypes
import glob
import os
import platform
import shutil
import subprocess
import sys
import time

import psutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from loadcap.sysmon import pressure_level, swap_usage_mb  # noqa: E402

GB = 1024.0 ** 3
libc = ctypes.CDLL(None)
libc.mach_host_self.restype = ctypes.c_uint32
HOST = libc.mach_host_self() if platform.system() == "Darwin" else 0
MIN_DISK_GB = 4             # swap files grow on the system disk: a run is given up before it is full


class VMStatistics64(ctypes.Structure):         # <mach/vm_statistics.h>
    _fields_ = ([(n, ctypes.c_uint32) for n in ("free", "active", "inactive", "wired")] +
                [(n, ctypes.c_uint64) for n in ("zero_fill", "reactivations", "pageins", "pageouts", "faults", "cow_faults",
                                                "lookups", "hits", "purges")] +
                [(n, ctypes.c_uint32) for n in ("purgeable", "speculative")] +
                [(n, ctypes.c_uint64) for n in ("decompressions", "compressions", "swapins", "swapouts")] +
                [(n, ctypes.c_uint32) for n in ("compressor", "throttled", "external", "internal")] +
                [("in_compressor", ctypes.c_uint64)])


def vm():
    s = VMStatistics64()
    n = ctypes.c_uint32(ctypes.sizeof(s) // 4)
    if libc.host_statistics64(HOST, 4, ctypes.byref(s), ctypes.byref(n)):       # 4 = HOST_VM_INFO64
        raise OSError("host_statistics64 failed")
    return s


PAGE = os.sysconf("SC_PAGE_SIZE")
COLUMNS = ["t_s", "ram_in_use_gb", "swap_gb", "compressor_gb", "in_compressor_gb", "pressure", "disk_free_gb", "jobs_running"]
LEVEL = {"normal": 1, "warn": 2, "critical": 4}


def disk_free_gb():
    return shutil.disk_usage("/").free / GB


def sample():
    """The columns between t_s and jobs_running. RAM in use is total minus available, as loadcap sees it."""
    m, s = psutil.virtual_memory(), vm()
    return ((m.total - m.available) / GB, swap_usage_mb()[1] / 1024.0, s.compressor * PAGE / GB,
            s.in_compressor * PAGE / GB, LEVEL[pressure_level()], disk_free_gb())


def counters():
    s = vm()
    return {k: getattr(s, k) for k in ("pageins", "pageouts", "swapins", "swapouts", "compressions", "decompressions")}


def sudo(*cmd, **kw):
    return subprocess.run(["sudo", "-n"] + list(cmd), capture_output=True, text=True, **kw)


def reset():
    """Empty the file cache and wait until memory has settled. Swap cannot be emptied by hand on macOS: what is
    left of it is recorded with every run (`before`)."""
    os.sync()
    sudo("purge").check_returncode()
    end = time.time() + 45
    time.sleep(5)
    while time.time() < end and pressure_level() != "normal":
        time.sleep(1)


def state():
    r = sample()
    return dict(zip(COLUMNS[1:-1], [round(x, 2) for x in r]), swap_files_gb=round(swap_usage_mb()[0] / 1024.0, 2),
                available_gb=round(psutil.virtual_memory().available / GB, 2))


def jetsam_reports():
    return set(glob.glob("/Library/Logs/DiagnosticReports/JetsamEvent*"))


def kernel_kills(since):
    """What the kernel logged about killing processes for memory; macOS has no counter for it. Without the idle
    daemons, which it stops as a matter of routine. (The results of 2026-12-26 have the first 60 lines with them.)"""
    try:
        text = sudo("log", "show", "--start", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since)), "--style", "compact",
                    "--predicate", 'process == "kernel" AND NOT eventMessage CONTAINS "idle" AND '
                    '(eventMessage CONTAINS "memorystatus: killing" OR '
                    'eventMessage CONTAINS[c] "swap space" OR eventMessage CONTAINS[c] "paging space")', timeout=60).stdout
    except subprocess.TimeoutExpired:
        return ["(log show took over 60 s)"]
    return [line[:300] for line in text.splitlines() if "memorystatus" in line or "space" in line][:60]


def summary(rows, before, after):
    """rows: (t, *sample(), jobs running)"""
    d = {k: after[k] - before[k] for k in after}
    out = {"peak_ram_in_use_gb": round(max(r[1] for r in rows), 2), "peak_swap_gb": round(max(r[2] for r in rows), 2),
           "swap_growth_gb": round(max(r[2] for r in rows) - rows[0][2], 2),
           "peak_compressor_gb": round(max(r[3] for r in rows), 2), "peak_in_compressor_gb": round(max(r[4] for r in rows), 2),
           "lowest_disk_free_gb": round(min(r[6] for r in rows), 1)}
    for k in ("swapouts", "swapins", "pageins", "decompressions"):
        out[k + "_gb"] = round(d[k] * PAGE / GB, 2)
    for name, level in (("warn", 2), ("critical", 4)):
        out["pressure_%s_s" % name] = round(sum(b[0] - a[0] for a, b in zip(rows, rows[1:]) if a[5] == level), 1)
    return out


def sysctl(name):
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def machine():
    return {"os": platform.platform(), "macos": platform.mac_ver()[0], "model": sysctl("hw.model"),
            "cpu": sysctl("machdep.cpu.brand_string"), "logical_cores": psutil.cpu_count(),
            "ram_total_gb": round(psutil.virtual_memory().total / GB, 2), "page_size": PAGE,
            "python": platform.python_version(), "runner_image": os.environ.get("ImageOS"),
            "runner_image_version": os.environ.get("ImageVersion"), "at_start": state()}
