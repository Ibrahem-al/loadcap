"""loadcap looks after the machine, so it must cost little itself. These tests count calls; none depends on time."""
import asyncio
import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from collections import namedtuple

import psutil
import pytest

from loadcap import app, job_cgroup, sysmon, system
from loadcap.core import Core, procs
from loadcap.db import DB

HOOK = os.path.join(os.path.dirname(app.__file__), "agents", "hooks", "pre_tool_use.py")
on_a_mac = pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
RAM_KINDS, GPU_REGISTRY = sysmon._ram_kinds, sysmon._gpu_registry        # (conftest.py puts others in their place)


@pytest.fixture
def core(tmp_path):
    c = Core(DB(str(tmp_path / "own.db")))
    c.update_settings({"max_mac_jobs": 1, "ram_headroom_gb": 0, "swap_growth_mb": 1000000})
    return c


def lease(core):
    sid = core.register_session({"name": "a"})["session_id"]
    return core.request_lease({"session_id": sid, "backend": "mac", "cpu_cores": 1, "ram_gb": 0})["lease_id"]


def test_jobs_that_wait_share_one_answer(core, monkeypatch):
    first, second = lease(core), lease(core)
    built, real = [], core.explain_waits
    monkeypatch.setattr(core, "explain_waits", lambda rows: built.append(1) or real(rows))

    def ask():
        return {l["id"]: l["status"] for l in json.loads(core.leases_answer(json.dumps))}

    assert [ask() for _ in range(10)] == [{first: "granted", second: "queued"}] * 10 and len(built) == 1
    core.release_lease(first)                                   # something was written: seen at once
    assert ask() == {second: "granted"} and len(built) == 2
    core.mac = dict(core.mac)                                   # the machine was measured again
    ask()
    assert len(built) == 3


def test_a_round_of_the_fast_loop_ends_the_shared_answer(core, monkeypatch):
    class Stop(BaseException):
        pass
    rounds = []

    async def nap(_seconds):
        rounds.append(core._leases_answer)
        if len(rounds) == 2:
            raise Stop
        core.leases_answer(json.dumps)
    monkeypatch.setattr(app, "core", core, raising=False)
    monkeypatch.setattr(app.asyncio, "sleep", nap)
    with pytest.raises(Stop):
        asyncio.run(app.loop_fast())
    assert rounds == [None, None]


@pytest.mark.parametrize("windows, counted", [(True, 8 * 3600), (False, 0)])
def test_the_fast_loop_notices_that_the_computer_slept(core, monkeypatch, windows, counted):
    """Eight hours asleep. The monotonic clock of Windows counts them, those of macOS and Linux don't."""
    class Stop(BaseException):
        pass
    clock, woke, wakes = {"wall": 1.9e9, "mono": 5000.0}, [], []
    slept = iter([0, 8 * 3600, 0, None])

    async def nap(seconds):
        s = next(slept)
        if s is None:
            raise Stop
        wakes.append(len(woke))
        clock["wall"] += seconds + s
        clock["mono"] += seconds + (counted if s else 0)
    monkeypatch.setattr(app, "core", core, raising=False)
    monkeypatch.setattr(app.asyncio, "sleep", nap)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock["wall"], monotonic=lambda: clock["mono"]))
    monkeypatch.setattr(system, "WINDOWS", windows)
    monkeypatch.setattr(core, "on_wake", woke.append)
    with pytest.raises(Stop):
        asyncio.run(app.loop_fast())
    assert wakes == [0, 0, 1] and len(woke) == 1


@on_a_mac
def test_a_job_is_found_without_going_through_all_processes(monkeypatch):
    p = subprocess.Popen(["/bin/sh", "-c", "sleep 60 & echo; wait"], stdout=subprocess.PIPE, start_new_session=True)
    try:
        p.stdout.read(1)
        with monkeypatch.context() as m:
            m.setattr(procs, "_group_pids", lambda pgid: None)
            scanned = sorted(procs.group_members(p.pid))        # the way for systems that can't list a group
        monkeypatch.setattr(psutil, "pids", lambda: pytest.fail("went through all processes"))
        assert sorted(procs.group_members(p.pid)) == scanned and len(scanned) == 2
    finally:
        os.killpg(p.pid, 9)
        p.wait()
        p.stdout.close()
    end = time.monotonic() + 30
    while procs.group_members(p.pid):           # (launchd takes a moment to clear away the killed `sleep`)
        assert time.monotonic() < end
        time.sleep(0.02)


@on_a_mac
def test_a_group_larger_than_the_first_buffer(monkeypatch):
    class Lib(object):
        def proc_listpids(self, _kind, _pgid, buf, size):
            n = min(size // 4, 300)
            for i in range(n):
                buf[i] = i + 2
            return n * 4
    monkeypatch.setattr(procs, "_libproc", Lib())
    assert procs._group_pids(7) == list(range(2, 302))


@on_a_mac
def test_the_gpu_is_read_without_starting_a_program(monkeypatch):
    started = []
    monkeypatch.setattr(sysmon.subprocess, "run", lambda *a, **k: started.append(a) or subprocess.CompletedProcess(a, 0, b'"Device Utilization %"=7'))
    monkeypatch.setitem(sysmon._gpu_cache, "t", 0.0)
    assert sysmon.gpu_pct() == 7 and len(started) == 1          # ioreg is still there for a macOS that changes this
    monkeypatch.setattr(sysmon, "_gpu_registry", GPU_REGISTRY)
    monkeypatch.setitem(sysmon._gpu_cache, "t", 0.0)
    assert sysmon.gpu_pct() in [None] + list(range(101)) and len(started) == 1


def test_a_slow_answer_about_the_gpu_holds_nothing_up(monkeypatch):
    """The guard waits for sample(), and nvidia-smi can take seconds."""
    asked, answer, clock = threading.Event(), threading.Event(), [100.0]

    def nvidia_smi(*_a, **_k):
        asked.set()
        assert answer.wait(30)
        return subprocess.CompletedProcess([], 0, b"64\n")
    monkeypatch.setattr(sysmon, "MAC", False)
    monkeypatch.setattr(sysmon, "LINUX", True)
    monkeypatch.setattr(sysmon, "_linux_amd_gpu_pct", lambda: None)
    monkeypatch.setattr(sysmon, "_nvidia_asleep", lambda: False)
    monkeypatch.setattr(sysmon.subprocess, "run", nvidia_smi)
    monkeypatch.setattr(sysmon.time, "time", lambda: clock[0])
    monkeypatch.setattr(sysmon, "_gpu_cache", {"t": 0.0, "v": 31})
    monkeypatch.setattr(sysmon, "_gpu_asked", None)
    try:
        assert sysmon.sample()["gpu_pct"] == 31 and asked.wait(30)
        thread = sysmon._gpu_asked
        clock[0] = 107.0
        assert sysmon.sample()["gpu_pct"] == 31 and sysmon._gpu_asked is thread     # (it isn't asked twice at once)
        clock[0] = 116.0
        assert sysmon.sample()["gpu_pct"] is None           # no answer for that long: the old value says nothing any more
    finally:
        answer.set()
    thread.join(30)
    assert sysmon._gpu_cache["v"] == 64


def test_a_clock_that_is_set_back_stops_no_look_at_the_gpu_and_no_sign_of_life(monkeypatch):
    """A cloud notebook that needs this computer waits when it hears nothing of it for some minutes."""
    clock = [5000.0]
    monkeypatch.setattr(sysmon.time, "time", lambda: clock[0])
    monkeypatch.setattr(sysmon, "MAC", False)
    monkeypatch.setattr(sysmon, "LINUX", True)
    monkeypatch.setattr(sysmon, "_linux_nvidia_gpu_pct", lambda: None)
    monkeypatch.setattr(sysmon, "_linux_amd_gpu_pct", lambda: 64)
    monkeypatch.setattr(sysmon, "_gpu_cache", {"t": clock[0], "v": 31})
    monkeypatch.setattr(app, "cloud_jobs_live", lambda: [{"state": "running", "needs_mac": True}])
    monkeypatch.setitem(app._relay, "last_mac_push", clock[0])
    assert sysmon.gpu_pct() == 31 and app._relay_mac(False) == (True, False)
    clock[0] -= 3600
    assert sysmon.gpu_pct() == 64 and app._relay_mac(False) == (True, True)


def test_the_guard_gets_its_sample_when_no_thread_can_start(monkeypatch):
    """That happens when memory or the number of threads runs out."""
    def start(_thread):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(sysmon, "MAC", False)
    monkeypatch.setattr(sysmon, "LINUX", True)
    monkeypatch.setattr(sysmon, "_gpu_cache", {"t": 0.0, "v": 31})
    monkeypatch.setattr(sysmon, "_gpu_asked", None)
    monkeypatch.setattr(sysmon.threading.Thread, "start", start)
    s = sysmon.sample()
    assert s["gpu_pct"] is None and s["ram_available_gb"] > 0


def test_nothing_is_looked_at_for_a_dashboard_that_is_not_open(monkeypatch):
    naps, real = [], asyncio.sleep

    async def nap(seconds):
        naps.append(seconds)
        await real(0)
    monkeypatch.setattr(app.asyncio, "sleep", nap)
    monkeypatch.setattr(app, "core", type("Quiet", (), {"dirty": False}), raising=False)
    monkeypatch.setattr(app, "clients", set())

    async def look():
        loop = asyncio.ensure_future(app.loop_broadcast())
        for _ in range(20):
            await real(0)
        assert naps == []
        app.clients.add("a dashboard")
        app._watched["event"].set()                             # (what /stream does)
        for _ in range(20):
            await real(0)
        assert len(naps) > 1
        app.clients.clear()
        for _ in range(20):
            await real(0)
        seen = len(naps)
        for _ in range(20):
            await real(0)
        loop.cancel()
        assert len(naps) == seen
    try:
        asyncio.run(look())
    finally:
        app._watched["event"] = None


def test_the_check_for_killed_commands_sleeps_until_one_starts(core, monkeypatch):
    checks, naps, real = [], [], asyncio.sleep

    def tick():
        checks.append(1)
        return len(checks) == 2     # idle at startup, a command, idle again

    async def nap(seconds):
        naps.append(seconds)
        await real(0)

    monkeypatch.setattr(app, "core", core, raising=False)
    monkeypatch.setattr(core, "killed_tick", tick)
    monkeypatch.setattr(app.asyncio, "sleep", nap)
    monkeypatch.setitem(app._watched, "run", None)

    async def look():
        loop = asyncio.ensure_future(app.loop_killed())
        for _ in range(10):
            await real(0)
        assert len(checks) == 1 and not naps
        app._watched["run"].set()
        for _ in range(10):
            await real(0)
        loop.cancel()
        assert len(checks) == 3 and naps == [0.5]
    asyncio.run(look())


def test_the_command_line_does_not_load_what_only_the_coordinator_needs():
    code = "import sys, loadcap.cli; print([m for m in ('asyncio', 'fastapi', 'uvicorn', 'sqlite3', 'logging', 'platform', 'plistlib') if m in sys.modules])"
    assert subprocess.check_output([sys.executable, "-c", code], text=True).strip() == "[]"


def test_the_hook_compiles_no_pattern_of_heavy_programs_for_a_light_command():
    code = """if 1:
        import re, sys
        compiled, before = [], re.compile
        re.compile = lambda *a: compiled.append(sys._getframe(1).f_globals["__name__"]) or before(*a)
        matched, match = [], re.match
        re.match = lambda *a: matched.append(a[0]) or match(*a)
        sys.path.insert(0, sys.argv[1])
        import heavy_programs, pre_tool_use
        said = pre_tool_use.rewrite("cd web && git status", "/", "claude", env={})
        mine = [p.text for m in (heavy_programs, sys.modules["heavy_commands"]) for p in vars(m).values() if hasattr(p, "text")]
        print([m for m in compiled if m.startswith("heavy")], [p for p in matched if p in mine], len(mine) > 9, said)"""
    out = subprocess.check_output([sys.executable, "-c", code, os.path.dirname(HOOK)], text=True)
    assert out.strip() == "[] [] True None"


def test_the_hook_does_not_compile_the_standard_library_for_every_command(tmp_path):
    """Apple's Python with -E: without bytecode of its own, and told not to write any."""
    apple = [p for p in (sys.executable, "/usr/bin/python3") if sys.platform == "darwin" and shutil.which(p) and "/Python3.framework/" in
             subprocess.run([p, "-S", "-E", "-c", "import sys; print(sys.base_prefix + '/')"], capture_output=True, text=True).stdout]
    if not apple:
        pytest.skip("no Python from Apple here")
    event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(tmp_path)})

    def compiled():
        out = subprocess.run([apple[0], "-S", "-E", "-v", HOOK, "claude"], input=event, env={"HOME": str(tmp_path)},
                             capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout == ""
        return [l for l in out.stderr.splitlines() if l.startswith("# code object from") and "/json/" in l and l.endswith(".py")]
    assert compiled()
    assert not compiled()
    assert glob.glob(str(tmp_path / "Library" / "Caches" / "com.apple.python" / "**" / "decoder*.pyc"), recursive=True)


def test_a_long_history_does_not_slow_the_rounds(core):
    """Finished jobs are kept, so what a round of the background loops asks may not go through all of them."""
    asked = []
    core.db.conn.set_trace_callback(asked.append)
    try:
        lease(core)
        core.schedule()
        core.use_tick()
        core.learn_tick()
        core.check_jobs()
        core.killed_tick()
    finally:
        core.db.conn.set_trace_callback(None)
    tables = [q for q in asked if q.lstrip().startswith("SELECT") and (" jobs" in q or " leases" in q)]
    assert len(tables) > 5
    for q in tables:
        plan = [r["detail"] for r in core.db.q("EXPLAIN QUERY PLAN " + q)]
        assert not [p for p in plan if p.startswith("SCAN") and "INDEX" not in p], (q, plan)


def test_what_came_in_one_step_of_the_clock_stays_in_order(core, monkeypatch):
    """Windows' clock goes in steps of 16 ms."""
    lease(core)
    monkeypatch.setattr("loadcap.core.sessions.now", lambda: 1e9)
    monkeypatch.setattr("loadcap.core.jobs.now", lambda: 1e9)
    jobs = [core.create_job({"session_id": core.register_session({"name": "a"})["session_id"], "label": "x"})["job_id"] for _ in range(9)]
    st = core.build_state()
    assert [j["id"] for j in st["jobs"]] == jobs[::-1]


def test_the_state_goes_through_the_jobs_once(core):
    """...and not once per session: every `loadcap run` is a session of its own."""
    looks = []

    class Row(dict):
        def __getitem__(self, key):
            looks.append(key)
            return dict.__getitem__(self, key)

    for _ in range(30):
        sid = core.register_session({"name": "a"})["session_id"]
        core.create_job({"session_id": sid, "backend": "mac", "label": "x"})
    real = core.rdb.q
    core.rdb.q = lambda sql, args=(): [Row(r) for r in real(sql, args)] if "FROM jobs WHERE state" in sql else real(sql, args)
    st = core.build_state()
    assert [s["jobs"] for s in st["sessions"]] == [[j["id"]] for j in reversed(st["jobs"])]
    assert looks.count("session_id") < 5 * 30


@on_a_mac
def test_an_intel_python_on_an_apple_chip_sees_all_of_the_free_memory(monkeypatch):
    """It is told that a page has 4 KB, and the system counts pages of 16: only a quarter of the free memory was seen."""
    vm = namedtuple("vm", "total available")(64 << 30, 8 << 30)
    page, gb = 4 * os.sysconf("SC_PAGE_SIZE"), 1 << 30
    pages = sysmon._VMStatistics64(free=12 * gb // page, speculative=2 * gb // page, inactive=20 * gb // page,
                                   external=16 * gb // page, internal=24 * gb // page)
    monkeypatch.setattr(sysmon.psutil, "virtual_memory", lambda: vm)
    monkeypatch.setattr(sysmon.job_memory, "kernel_page", lambda: page)
    monkeypatch.setattr(sysmon, "_vm_pages", lambda: pages)
    monkeypatch.setattr(sysmon, "_ram_kinds", RAM_KINDS)
    assert sysmon.ram() == {"ram_available_gb": 32, "ram_free_gb": 10, "ram_file_gb": 16, "ram_app_gb": 24}


def test_the_memory_limit_of_a_container_counts(tmp_path, monkeypatch):
    """/proc/meminfo shows the whole host in there: jobs were let in by its free memory, and the kernel killed them."""
    vm = namedtuple("vm", "total available percent")(64 << 30, 50 << 30, 21.9)
    monkeypatch.setattr(sysmon.psutil, "virtual_memory", lambda: vm)
    monkeypatch.setattr(sysmon, "LINUX", True)
    monkeypatch.setattr(sysmon, "MAC", False)
    monkeypatch.setattr(job_cgroup, "ROOT", str(tmp_path))

    def seen():
        s = sysmon.sample()
        assert sysmon.ram()["ram_available_gb"] == s["ram_available_gb"]
        return s["ram_total_gb"], s["ram_available_gb"], s["ram_used_pct"]
    assert seen() == (64, 50, 21.9)                             # no container
    (tmp_path / "memory.current").write_text("%d\n" % (3 << 30))
    (tmp_path / "memory.stat").write_text("anon 1073741824\nactive_file 536870912\ninactive_file 1073741824\nslab_reclaimable 536870912\n")
    (tmp_path / "memory.max").write_text("max\n")
    assert seen() == (64, 50, 21.9)                             # one without a limit
    (tmp_path / "memory.max").write_text("%d\n" % (4 << 30))
    assert seen() == (4, 3, 25)                                 # (the file cache is no memory in use)
    vm = vm._replace(available=2 << 30)
    assert seen() == (4, 2, 50)                                 # the host itself has less left
