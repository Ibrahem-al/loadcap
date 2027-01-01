"""`loadcap run --max-ram`: the rules with a made-up process table, and real throwaway processes that use a few hundred MB."""
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import psutil
import pytest

from loadcap import cli, job_cgroup, job_memory, run_limits, run_memory, run_sizes, system
from loadcap.job_memory import Job
from instance import clean_env, ROOT
from quick_queue import FrequentChecks
from real_runs import cmdline, ask, RUN, until

# hold(MB): touches them 4 MB at a time, and stops at 900 whatever happens. (Keep what it returns: else they are given
# back at once, and a watcher on a slow machine never sees them)
HOLD = "import mmap, os, sys, time\ndef hold(mb):\n  m = mmap.mmap(-1, min(mb, 900) << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANON)\n" \
       "  for at in range(0, len(m), 4 << 20): m[at:at + (4 << 20)] = b'1' * (4 << 20)\n  return m\n"
MB = 1 << 20
NO_BUS = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"}         # (on Linux with systemd the kernel holds the limit, else the watcher)
# (it looks for a new limit, and whether its watcher is there, more often than once a second)
QUICK_LOOKS = [sys.executable, "-c", "from loadcap import cli, run_limits; run_limits.LOOK_S = 0.1; cli.main()", "run"]


# ------------------------------------------------------------------------------------------------- which processes
class Table(object):
    """procs: {pid: [parent, group, session, start]}"""

    def __init__(self, **memory):
        self.procs = {1: [0, 1, 1, 0], 50: [1, 50, 50, 1], 100: [50, 100, 100, 5]}
        self.memory, self.exactly, self.counted = {}, [], []

    def pids(self):
        return set(self.procs)

    def info(self, pid):
        return tuple(self.procs[pid]) + ("p%d" % pid,) if pid in self.procs else None

    def own(self, pid):
        return self.memory.get(pid, 0)

    def parts(self, pid):
        return None

    def join(self, own, parts):
        self.counted.append(dict(own))
        return self.exactly.pop(0)


@pytest.fixture
def table(monkeypatch):
    t = Table()
    monkeypatch.setattr(job_memory, "group_exists", lambda g: any(p[1] == g for p in t.procs.values()), raising=False)
    return t


def who(job):
    job.look()
    return sorted(job.members)


def test_children_belong_to_the_job_and_stay_in_it_when_their_parent_ends(table):
    job = Job(table, 100)
    table.procs.update({101: [100, 100, 100, 6], 102: [101, 102, 102, 7], 60: [50, 60, 60, 7]})
    assert who(job) == [100, 101, 102]
    del table.procs[101]
    table.procs[102] = [1, 102, 102, 7]
    assert who(job) == [100, 102]


def test_an_orphan_is_known_by_the_group_or_session_a_process_of_the_job_began(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    who(job)
    # 101 called setsid, started two, and ended before anybody looked again
    del table.procs[101]
    table.procs.update({110: [1, 101, 101, 8], 111: [1, 111, 101, 8], 112: [1, 112, 100, 8], 113: [1, 113, 113, 8]})
    assert who(job) == [100, 110, 111, 112]             # (113 left nothing to know it by)


def test_a_pid_that_is_given_out_again_is_somebody_else(table):
    job = Job(table, 100)
    table.procs[101] = [100, 101, 101, 6]
    who(job)
    del table.procs[101]
    who(job)
    table.procs.update({101: [50, 101, 101, 90], 120: [101, 101, 101, 91]})
    assert who(job) == [100]


def test_a_group_nobody_of_the_job_is_in_any_more_is_not_the_jobs(table):
    """`a | b` in another terminal, long after: a got a pid the job once had, and ended before anybody looked."""
    job = Job(table, 100)
    table.procs[101] = [100, 101, 100, 6]
    who(job)
    del table.procs[101]
    who(job)
    table.procs[120] = [50, 101, 50, 91]
    assert who(job) == [100]


def test_the_coordinator_is_not_part_of_the_job_that_started_it(table):
    job = Job(table, 100, lambda: 105)
    table.procs.update({105: [100, 105, 105, 6], 106: [105, 106, 106, 7]})
    who(job)
    table.procs[107] = [105, 107, 107, 8]
    assert 105 not in who(job) and 107 not in job.members


def test_a_signal_goes_only_to_the_process_that_was_seen(table, monkeypatch):
    sent = []
    monkeypatch.setattr(job_memory.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    job = Job(table, 100)
    job.signal(100, signal.SIGKILL)
    table.procs[100][3] = 99                # another one has the pid now
    job.signal(100, signal.SIGKILL)
    assert sent == [(100, signal.SIGKILL)]


def test_the_message_names_a_program_by_what_it_is_now(table, monkeypatch):
    """`npm run x` and `#!/usr/bin/env node` begin as sh and env, and become node by exec, with the same pid."""
    monkeypatch.setattr(job_memory.os, "kill", lambda pid, sig: table.procs.clear() if sig == signal.SIGKILL else None)
    job = Job(table, 100)
    monkeypatch.setattr(table, "info", lambda pid, first=table.info: first(pid) and first(pid)[:4] + ("node",))
    table.memory = {100: 200}
    assert job_memory.watch(job, [100], lambda seconds: False)["top"] == [["node", 100, 200]]


# ---------------------------------------------------------------------------------------------- how much, how often
def test_shared_memory_is_looked_at_only_when_it_decides(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    job.look()
    table.memory = {100: 40, 101: 50}
    assert job.used(100)[0] == 90
    table.memory, table.exactly = {100: 80, 101: 80}, [85]
    assert job.used(100)[0] == 85
    table.memory = {100: 90, 101: 80}                   # (still under it with what the last count found)
    assert job.used(100)[0] == 95
    table.memory, table.exactly = {100: 95, 101: 90}, [101, 102]
    assert job.used(100)[0] == 102
    table.memory = {100: 120, 101: 5}                   # one alone is over
    assert job.used(100)[0] == 125


def test_only_what_a_second_count_finds_too_ends_a_job(table):
    job = Job(table, 100)
    table.procs[101] = [100, 100, 100, 6]
    job.look()
    table.memory, table.exactly = {100: 80, 101: 80}, [130, 85]
    assert job.used(100)[0] == 85 and not table.exactly


def test_what_is_gone_at_the_end_of_a_count_is_left_out(table):
    job = Job(table, 100)
    for pid in (101, 102, 103, 104):
        table.procs[pid] = [100, 100, 100, 6]
    job.look()
    table.memory, table.exactly = dict.fromkeys(range(100, 105), 90), [50]

    def parts(pid):                                     # while the processes are looked at one after another...
        if pid == 104:
            del table.procs[101]                        # one ends,
            table.procs[102] = [1, 102, 102, 99]        # another process gets the pid of one that has ended,
            table.memory[103] = 7                       # and one calls exec
    table.parts = parts
    assert job.used(100)[0] == 50
    assert table.counted == [{100: 90, 103: 7, 104: 90}]

# (pages: changed, compressed; references, mode; pages: own, shared; object, file)
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
@pytest.mark.parametrize("regions, pages", [
    ([[(0, 0, 3, 1, 0, 100, "a", 0)]] * 3, 100),                    # shared and in RAM
    ([[(0, 100, 3, 1, 0, 0, "a", 0)]] * 3, 100),                    # shared and all of it compressed
    ([[(0, 60, 3, 4, 0, 40, "a", 0)]] * 3, 100),                    # partly
    ([[(0, 50, 3, 1, 50, 0, "a", 0)]] * 3, 300),                    # each has written to its copy
    ([[(0, 40, 1, 2, 60, 0, n, 0)] for n in "abc"], 300),           # nothing shared
    ([[(0, 0, 3, 4, 0, 100, ("a", n), 0)] for n in range(3)], 300),  # three parts of one object
])
def test_shared_memory_counts_once_also_when_it_is_compressed(monkeypatch, regions, pages):
    mac = job_memory.Mac()
    monkeypatch.setattr(mac, "_regions", lambda pid: regions[pid])
    page = job_memory.kernel_page()
    assert mac.join({pid: 100 * page for pid in range(3)}, {pid: mac.parts(pid) for pid in range(3)}) == pages * page


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
@pytest.mark.parametrize("macos, cpu, seen", [
    ("22.6.0", 0x01000007, [1, 2, 3, 4]), ("22.6.0", 0x0100000C, [1, 3, 4, 5]),       # Intel, Apple chip
    ("23.4.0", 0x0100000C, [1, 4, 5]), ("25.4.0", 0x0100000C, [1, 4, 5]), ("27.2.0", 0x0100000C, [1, 5])])
def test_only_the_systems_own_libraries_are_left_out(monkeypatch, macos, cpu, seen):
    """On an Intel Mac, and before macOS 27, a program's own memory is where a newer system has its libraries on an Apple chip:
    what forked processes shared there counted once in each, and the job was ended below its limit."""
    monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(release=macos))
    maps = [(0x100000000, 1), (0x190000000, 2), (0x290000000, 3), (0x310000000, 4), (0x7FF900000000, 5)]

    class Lib(object):
        def proc_pidinfo(self, pid, what, at, buf, size):
            if what == 19:
                buf[0] = cpu
                return size
            for start, n in maps:
                if start >= at.value:
                    job_memory.Mac.REGION.pack_into(buf, 0, 0, n, 0, 1, 2, 0, 0, 0, start, 4096, 0)
                    return size
            return 0
    mac = job_memory.Mac()
    mac.lib = Lib()
    assert [r[0] for r in mac._regions(1)] == seen


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
def test_a_region_that_reaches_over_the_end_of_the_libraries_is_passed(monkeypatch):
    """A macOS with more room for its libraries than is known here: the same region was asked for again and again, for ever."""
    mac, asked = job_memory.Mac(), []

    class Lib(object):
        def proc_pidinfo(self, pid, what, at, buf, size):
            asked.append(at.value)
            assert len(asked) < 9
            for start, end, n in ((mac.apple[0], mac.apple[1] + 4096, 1), (mac.apple[1] + 4096, mac.apple[1] + 8192, 2)):
                if what == 8 and at.value < end:
                    job_memory.Mac.REGION.pack_into(buf, 0, 0, n, 0, 1, 2, 0, 0, 0, start, end - start, 0)
                    return size
            return 0
    mac.lib = Lib()
    assert [r[0] for r in mac._regions(1)] == [2]


def test_it_looks_more_often_near_the_limit():
    gb = 1 << 30
    assert job_memory.rest(0, 64 * gb, 0.0005) == job_memory.LATEST_S
    assert job_memory.rest(7 * gb, 8 * gb, 0.0005) == pytest.approx(1 / 40.0)
    assert job_memory.rest(8 * gb, 8 * gb, 0.0005) == job_memory.SOONEST_S
    assert job_memory.rest(8 * gb, 8 * gb, 0.1) == pytest.approx(0.8)


# ------------------------------------------------------------------------------------------------- option and default
@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path))
    return tmp_path / "config.json"


def test_the_default_limit_comes_from_config_json(config):
    limit = lambda flag=None, ram=None: run_memory.Limit(flag, ram, ["x"]).gb  # noqa: E731
    assert limit() is None                              # off unless asked for
    config.write_text('{"allow_relaunch": true}')
    assert limit() is None
    config.write_text('{"job_max_ram_gb": 8}')
    assert (limit(), limit(2.0), limit(0.0)) == (8, 2, None)
    assert (limit(ram=4), limit(ram=16)) == (8, 16)     # what was declared is not a runaway
    inner = run_memory.Limit(None, None, ["x"])
    inner.nested()
    assert inner.gb is None                             # the run around it has it


@pytest.mark.parametrize("text", ['{"job_max_ram_gb": "8GB"}', '{"job_max_ram_gb": -1}', '{"job_max_ram_gb": true}', '{"job_max_ram_gb": 8,}',
                                  '[{"job_max_ram_gb": 8}]'])
def test_a_default_that_makes_no_sense_is_said_and_not_ignored(config, text, capsys):
    config.write_text(text)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--", "true"])
    assert e.value.code == 1 and "job_max_ram_gb" in capsys.readouterr().err


def test_an_unknown_setting_is_warned_about_and_valid_keys_stay_quiet(config, capsys):
    config.write_text('{"job_max_ram": 8}')
    assert run_memory.default() is None
    err = capsys.readouterr().err
    lines = err.strip().splitlines()
    assert len(lines) == 1
    for part in (str(config), "job_max_ram", "job_max_ram_gb", "allow_relaunch", "sandbox_queue"):
        assert part in lines[0]

    config.write_text('{"job_max_ram_gb": 8, "allow_relaunch": true, "sandbox_queue": false}')
    assert run_memory.default() == 8.0
    assert capsys.readouterr().err == ""


def test_an_unknown_setting_is_named_once_also_when_the_job_ends_at_its_limit(config, capsys):
    config.write_text('{"job_max_ram": 8}')
    assert "allow more with --max-ram" in run_memory.Limit(None, None, ["x"], project=2.0).words({})
    assert capsys.readouterr().err.count("unknown setting") == 1


def test_job_nice_is_the_priority_of_every_command_and_of_what_it_starts(config, capfd):
    # (not os.nice(0): that also sets what it has just read, and macOS refuses it at 20, the lowest priority: `nice -n 15` around `nice -n 10`)
    says = [sys.executable, "-c", "import os, subprocess, sys; print(os.getpriority(0, 0), flush=True); "
            "subprocess.call([sys.executable, '-c', 'import os; print(os.getpriority(0, 0))'])"]
    if system.WINDOWS:
        pytest.skip("the priority class of this very process would stay")
    mine = os.getpriority(os.PRIO_PROCESS, 0)

    def nice(first=None):
        run_memory.Limit(None, None, says).popen(says, first=first).wait()
        return [int(x) for x in capfd.readouterr().out.split()]
    assert nice() == [mine] * 2
    config.write_text('{"job_nice": 12}')
    assert nice() == nice(first=lambda: None) == [max(12, mine)] * 2
    assert os.getpriority(os.PRIO_PROCESS, 0) == mine                           # not `loadcap run`, which passes on Ctrl-C and watches the memory
    config.write_text('{"job_nice": 0}')
    assert nice() == [mine] * 2                         # (`nice loadcap run ...` counts too)
    assert run_memory.config_problems() == []


@pytest.mark.parametrize("text", ['"10"', "-5", "20", "true", "2.5"])
def test_a_job_nice_that_makes_no_sense_is_said_and_the_command_runs(config, text, capsys):
    config.write_text('{"job_nice": %s}' % text)
    assert run_memory.nice() == 0 and "from 0 to 19" in capsys.readouterr().err
    assert ["job_nice" in x for x in run_memory.config_problems()] == [True]


@pytest.mark.skipif(not system.WINDOWS, reason="Windows has priority classes")
def test_job_nice_on_windows(config):
    """In a process of its own: the class stays with whoever asked for it."""
    config.write_text('{"job_nice": 10}')
    child = "import psutil; print(int(psutil.Process().nice()))"
    code = "import sys; from loadcap import run_memory; run_memory.Limit(None, None, ['x']).popen([sys.executable, '-c', %r]).wait()" % child
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, universal_newlines=True, timeout=60)
    assert int(p.stdout) == int(psutil.BELOW_NORMAL_PRIORITY_CLASS)


def test_broken_json_reports_location_and_ignores_files_without_the_key(config, capsys):
    config.write_text('{"job_max_ram_gb": 8,}')
    with pytest.raises(ValueError) as e:
        run_memory.default()
    msg = str(e.value)
    assert str(config) in msg and "not valid JSON" in msg and "line 1" in msg and "column" in msg
    assert "job_max_ram_gb" in msg

    config.write_text('{"allow_relaunch": true,}')
    assert run_memory.default() is None
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_the_file_counts_as_powershell_5_writes_it(config, capsys, encoding):
    config.write_bytes('{"job_max_ram_gb": 8, "limits_locked": true}'.encode(encoding))
    assert run_memory.default() == 8.0 and capsys.readouterr().err == ""
    assert "your limits are locked" in run_memory.past_lock("--max-ram", 0, run_memory.KEY, "GB", None)


def test_what_the_lock_refuses_is_not_advised(config):
    def words(flag, ram=None):
        return run_memory.Limit(flag, ram, ["x"]).words({})
    config.write_text('{"job_max_ram_gb": 8}')
    assert "or allow more with --max-ram if" in words(None)
    config.write_text('{"job_max_ram_gb": 8, "limits_locked": true}')
    for args in ((None,), (8.0,), (None, 12.0)):
        assert "--max-ram" not in words(*args).splitlines()[-1] and "or ask the user to allow more in %s if" % config in words(*args), args
    limit = run_memory.Limit(4.0, None, ["x"])
    assert "or allow more with --max-ram if" in limit.words({})         # (up to 8)
    config.write_text('{"job_max_ram_gb": 8, "limits_locked": tru')
    assert "it may use (--max-ram)" in limit.words({})


def test_a_file_that_is_no_text_is_said_when_it_names_the_limit(config):
    config.write_bytes('{"é": 1, "job_max_ram_gb": 8}'.encode("latin-1"))
    with pytest.raises(ValueError, match='not valid JSON .*"job_max_ram_gb" was not read'):
        run_memory.default()


def test_bad_options_are_usage_errors(config, capsys):
    for argv in (["--ram", "9", "--max-ram", "8"], ["--max-ram", "-1"], ["--max-ram", "nan"], ["--max-ram", "8TB"]):
        with pytest.raises(SystemExit) as e:
            cli.main(["run"] + argv + ["--", "true"])
        assert e.value.code == 2 and "max-ram" in capsys.readouterr().err


def test_resume_runs_the_command_with_the_limit_it_has_then(config, tmp_path, monkeypatch):
    """The job says how: what `loadcap run` started it with may have been changed while it ran."""
    import shlex
    from loadcap.core import Core, relaunch
    from loadcap.db import DB
    core, started = Core(DB(str(tmp_path / "r.db"))), []
    monkeypatch.setattr("loadcap.core.ALLOW_RELAUNCH", True)
    monkeypatch.setattr(relaunch.subprocess, "Popen", lambda cmd, **how: started.append(shlex.split(cmd)) or (_ for _ in ()).throw(OSError("enough")))

    def resumed(first, *later, **more):
        body = dict(run_memory.Limit(first, None, ["x"]).resume(["x", "a b"]), label="x", cwd=str(tmp_path), max_ram=first, **more)
        jid = core.create_job(body)["job_id"]
        for gb in later:
            core.db.update("jobs", "id", jid, {"max_ram": gb})
        del started[:]
        view = core.job_view(core.job(jid))
        assert "resume_run" not in view
        said = core.launch_mac_job(core.job(jid))[1]
        assert not started or shlex.split(view["resume_cmd"]) == started[0]     # (what the user reads before Resume)
        return started[0] if started else said
    assert resumed(None) == ["x", "a b"] == resumed(4.0, None)          # taken away while it ran
    for limits in ((1.5,), (None, 1.5), (4.0, 1.5)):                    # the same, a new one, a lower one
        argv = resumed(*limits)
        assert argv[-9:] == ["run", "-q", "--ram", "1.5", "--max-ram", "1.5", "--", "x", "a b"], limits
    # ...and with locked limits it is not taken for a run that wants more than the default
    config.write_text('{"job_max_ram_gb": 1, "limits_locked": true}')
    args = cli.build_parser().parse_args(argv[argv.index("run"):])
    assert run_memory.past_lock("--max-ram", args.max_ram, run_memory.KEY, "GB", args.ram) is None
    config.write_text("{}")
    # what an older coordinator does with it: the whole line, with the limit of the start
    assert shlex.split(run_memory.Limit(4.0, None, ["x"]).resume(["x", "a b"])["resume_cmd"])[-5:] == ["--max-ram", "4", "--", "x", "a b"]
    # a job of an older `loadcap run`: nothing says how to hold the new limit, so it is not started without it
    assert "memory limit of 2 GB can't be held" in resumed(None, 2.0, resume_parts=None)


# ------------------------------------------------------------------------------------------------------ for real
@pytest.fixture
def run(tmp_path):
    """run(args..., code=python code) -> the finished `loadcap run` without a coordinator; start=True: the running one."""
    procs = []

    def f(*args, **kw):
        code, start = kw.pop("code", None), kw.pop("start", False)
        cmd = RUN + list(args) + (["--", sys.executable, "-c", HOLD + code] if code else [])
        env = clean_env(LOADCAP_HOME=str(tmp_path / "home"), LOADCAP_URL="http://127.0.0.1:9", **kw)
        procs.append(subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if start else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                                      start_new_session=True))
        if start:
            return procs[-1]
        out, err = procs[-1].communicate(timeout=60)
        return procs[-1].returncode, out, err
    yield f
    for p in procs:
        if p.poll() is None:
            p.terminate()
            p.communicate(timeout=20)


def gone(pid, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    return False


def test_a_runaway_is_ended_with_everything_it_started_and_nothing_else(run, tmp_path):
    other = subprocess.Popen(["sleep", "60"])
    try:
        rc, out, err = run("--max-ram", "0.2", code="""
import subprocess
print(subprocess.Popen(["sleep", "60"], start_new_session=True).pid)
print(subprocess.Popen(["sleep", "60"], preexec_fn=lambda: os.setpgid(0, 0)).pid, flush=True)
time.sleep(1)
if os.fork(): time.sleep(60)
m = hold(900); time.sleep(60)""")
        assert rc == run_memory.EXIT == 122, err
        assert "memory limit" in err and "0.2 GB" in err and "exit code 122" in err and "--max-ram" in err
        assert all(gone(int(p)) for p in out.split()) and len(out.split()) == 2
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_several_processes_count_together(run):
    rc, _, err = run("--max-ram", "0.3", code="[os.fork() for _ in range(2)]\nm = hold(152)\ntime.sleep(30)")
    assert rc == 122, err


def test_memory_the_processes_share_counts_once(run):
    """Five processes that read the same 200 MB, forked and through a shared mapping, are no gigabyte."""
    rc, out, err = run("--max-ram", "0.7", code="""
both = hold(200), mmap.mmap(-1, 200 << 20)
for at in range(0, 200 << 20, 4 << 20): both[1][at:at + (4 << 20)] = b'1' * (4 << 20)
kids = []
for _ in range(4):
    pid = os.fork()
    if not pid:
        sum(m[at] for m in both for at in range(0, 200 << 20, 4096)); time.sleep(2); os._exit(0)
    kids.append(pid)
print([os.waitpid(k, 0)[1] for k in kids])""")
    assert (rc, out) == (0, "[0, 0, 0, 0]\n"), err

# 8 workers at a time that live for some milliseconds: each touches the 100 MB of its parent, and the 40 MB of a mapping that is
# made anew all the time. Then it ends, or becomes another program. Never more than about 220 MB together.
CHURN = """
block = hold(100)
def worker(shared, n):
    for m in (block, shared): sum(m[at] for at in range(0, len(m), 4096))
    if n % 3 == 0: os.execv("/bin/sh", ["sh", "-c", ":"])
    if n % 3 == 1: shared.close(); time.sleep(0.02)
    os._exit(0)
print("ready", flush=True)
kids, n, end = set(), 0, time.time() + 60
while time.time() < end:
    if n % 8 == 0:
        # Fault in every page without allocating and copying another 40 MB between batches.
        # Some workers keep the forked block long enough to overlap the next mapping.
        shared = mmap.mmap(-1, 40 << 20)
        for at in range(0, len(shared), mmap.PAGESIZE): shared[at] = 1
    n += 1
    pid = os.fork()
    if not pid: worker(shared, n)
    kids.add(pid)
    while len(kids) >= 8: kids.discard(os.wait()[0])
"""


def test_a_count_while_processes_come_and_go_is_never_too_high():
    """The job stays far below 400 MB; counted once per process it is about a gigabyte."""
    p = subprocess.Popen([sys.executable, "-c", HOLD + CHURN], stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert p.stdout.readline() == b"ready\n"
        job = Job(job_memory.Mac() if sys.platform == "darwin" else job_memory.Linux(), p.pid)
        rounds, wrong = 0, []
        start = time.time()
        while rounds < 400 and time.time() < start + (10 if rounds > 100 else 55):      # (a slow machine gets longer; the job lives 60 s)
            job.twice = job.again = 0               # count exactly each time the quick sum is over the limit
            job.look()
            used, own = job.used(400 * MB)
            rounds += sum(own.values()) > 400 * MB
            if used > 400 * MB:
                wrong.append(used // MB)
        assert not wrong, "%d of %d counts were wrong: %s MB" % (len(wrong), rounds, wrong)
        assert rounds > 30, "only %d rounds had something to count" % rounds
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()

SEE = "import json, os, signal, sys; print(json.dumps([dict(os.environ), os.getcwd(), os.getpid() == os.getsid(0), " \
      "[str(signal.getsignal(s)) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)], sys.stdin.isatty(), " \
      "sorted(int(f) for f in os.listdir('/dev/fd') if int(f) < 20)]))"


def test_a_command_within_its_limit_runs_as_without_one(run, tmp_path):
    script = tmp_path / "no-interpreter"
    script.write_text("echo hello\n")
    script.chmod(0o755)
    for cmd in (["sh", "-c", "echo out; echo err >&2; exit 7"], ["sh", "-c", "kill -TERM $$"], ["sh", "-c", "kill -KILL $$"],
                ["no-such-command"], [str(tmp_path)], [str(script)], [sys.executable, "-c", SEE],
                ["sh", "-c", "yes | head -1"]):
        assert run("--max-ram", "1", "--", *cmd) == run("--", *cmd), cmd


def test_signals_reach_the_command(run):
    p = run("--max-ram", "1", "--", "sh", "-c", "trap 'echo asked; exit 3' TERM; echo ready; while :; do sleep 0.1; done", start=True)
    assert p.stdout.readline() == "ready\n"
    p.terminate()
    assert p.communicate(timeout=20)[0] == "asked\n" and p.returncode == 3


def grow(p):
    """Tell GROW_LATER to do it."""
    p.stdin.write("\n")
    p.stdin.flush()


GROW_LATER = "print(os.getpid(), flush=True); sys.stdin.readline(); m = hold(900); time.sleep(60)"


def test_the_limit_outlives_loadcap_run(run):
    p = run("--max-ram", "0.2", code=GROW_LATER, start=True)
    pid = int(p.stdout.readline())
    # On a Mac the watcher hears of the command a moment after it has started; then a thread waits for the watcher's word.
    # (Killed before that, `loadcap run` leaves a command without a limit.)
    end = time.time() + 2
    while sys.platform == "darwin" and psutil.Process(p.pid).num_threads() < 2:
        assert time.time() < end, "the watcher was not told"
        time.sleep(0.01)
    p.kill()
    p.wait()
    assert not gone(pid, 0.5)
    grow(p)
    assert gone(pid)


def test_a_watcher_that_was_killed_is_replaced(run):
    p = run("--max-ram", "0.2", code=GROW_LATER, start=True, **NO_BUS)
    p.stdout.readline()
    watcher, = until(lambda: [c for c in psutil.Process(p.pid).children() if "job_memory.py" in " ".join(cmdline(c))], "the watcher")
    watcher.kill()
    grow(p)
    assert p.wait(timeout=30) == 122


# ------------------------------------------------------------------------------------------------ with a coordinator
@pytest.fixture(scope="module")
def coordinator():
    with FrequentChecks(allow_relaunch=True) as inst:
        inst.api = lambda path, method="GET", body=None: ask(inst, method, path, body)
        inst.api("/settings", "PUT", {"ram_headroom_gb": 0, "throttle_agent_children": False})
        yield inst


def in_queue(coordinator, *args, run=RUN, **kw):
    return subprocess.Popen(run + ["--cpu", "0.1"] + list(args), env=dict(coordinator.env(), **kw), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True, start_new_session=True)


def job(coordinator, label):
    return next((j for j in coordinator.api("/state")["jobs"] if j["label"] == label), None)


def test_the_job_says_that_it_was_ended_for_its_memory(coordinator):
    p = in_queue(coordinator, "--max-ram", "0.2", "--label", "runaway", "--", sys.executable, "-c", HOLD + "m = hold(900); time.sleep(60)")
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 122 and "asks the queue for 0.1 cores and 0.2 GB" in err, err       # (never more than it may use)
    j = job(coordinator, "runaway")
    assert (j["state"], j["end_reason"], j["reason"]) == ("finished", "failed", "ended at its memory limit of 0.2 GB (--max-ram)")
    assert not [l for l in coordinator.api("/leases") if l["job_id"] == j["id"] and l["status"] == "granted"]


def test_a_limit_whose_watcher_is_killed_again_and_again_is_not_called_held(coordinator):
    p = in_queue(coordinator, "--max-ram", "2", "--label", "unwatched", "--", "sleep", "60", run=QUICK_LOOKS, **NO_BUS)

    def problem():
        j = job(coordinator, "unwatched") or {}
        for c in psutil.Process(p.pid).children() if j.get("pid") else ():      # (before that, the command would not start)
            if "job_memory.py" in " ".join(cmdline(c)):
                c.kill()
        return j.get("max_ram_problem")
    try:
        # (one that was killed before it could say that it is ready counts as one that doesn't start)
        assert until(problem, "the problem") in (run_memory.TROUBLE["killed"], run_memory.TROUBLE["start"])
        j = job(coordinator, "unwatched")
        assert j["max_ram"] == 2 and "ram_watch" not in j
        status = subprocess.run([sys.executable, "-m", "loadcap", "status"], env=coordinator.env(), stdout=subprocess.PIPE, universal_newlines=True)
        assert "at most 2 GB; the memory limit is NOT held now: the process that watches" in status.stdout
        coordinator.api("/jobs/%s/limits" % j["id"], "PUT", {"max_ram": 3})         # (a new limit starts a new watcher at once)
        until(lambda: job(coordinator, "unwatched")["max_ram_problem"] is None, "the limit is held again")
    finally:
        p.terminate()
        err = p.communicate(timeout=20)[1]
    assert err.count("the memory limit is NOT held now") == 1 and err.count("the memory limit is held again") == 1, err


def test_a_watcher_that_does_not_start_is_tried_again_and_the_coordinator_told(monkeypatch, capsys):
    works, told = [], []

    class Watch(run_memory.Watch):
        def _start(self):
            if not works:
                raise run_memory.CannotLimit("no more processes")

        def begin(self, pid):
            self.pid = pid

        def _tell(self, word):
            pass

        def over(self, _rc):
            pass

    def tell(word):
        told.append(word)
        if len(told) == 1:
            raise OSError("away")
    monkeypatch.setattr(run_memory, "Watch", Watch)
    monkeypatch.setattr(run_limits.Follow, "_run", lambda self: None)
    memory = run_memory.Limit(None, None, ["x"], project=2.0)
    memory.how, memory.child = memory._watch(1), SimpleNamespace(pid=77, returncode=None)
    follow = run_limits.Follow(memory, "j_1", tell=tell)
    follow.watcher(100.0)
    follow.watcher(101.0)
    assert told == ["start"]
    follow.watcher(100.0 + run_limits.TELL_S)
    assert told == ["start"] * 2                        # (the first time nobody was there)
    follow.watcher(100.0 + run_limits.AGAIN_S)
    assert memory.trouble == "start"
    works.append(True)
    follow.watcher(101.0 + run_limits.AGAIN_S)          # (not yet)
    assert memory.trouble == "start"
    follow.watcher(100.0 + 2 * run_limits.AGAIN_S)
    follow.watcher(101.0 + 2 * run_limits.AGAIN_S)
    assert memory.trouble is None and memory.how.pid == 77 and told == ["start", "start", "ok"]
    err = capsys.readouterr().err
    assert err.count("NOT held now: the process that watches the job's memory does not start (no more processes)") == 1 and err.count("held again") == 1
    memory.how.lost, memory.child.returncode = "killed", 0      # the command has ended: its pid may be another program's
    memory.take(Watch(1))
    assert memory.trouble == "killed"


@pytest.mark.parametrize("code, times", [(503, 2), (404, 1)])
def test_only_an_answer_ends_the_telling(monkeypatch, code, times):
    """An error of the coordinator is over in a moment. An older one, or one that doesn't know the job, says the same again."""
    told = []

    def tell(word):
        told.append(word)
        if len(told) == 1:
            raise urllib.error.HTTPError("u", code, "", {}, None)
    monkeypatch.setattr(run_limits.Follow, "_run", lambda self: None)
    memory = SimpleNamespace(trouble="start", gb=2.0, another=lambda: None)
    follow = run_limits.Follow(memory, "j_1", tell=tell)
    for t in (10.0, 11.0, 10.0 + run_limits.TELL_S, 10.0 + 2 * run_limits.TELL_S):
        follow.watcher(t)
    assert told == ["start"] * times


def test_a_watcher_that_has_ended_first_leaves_no_traceback():
    """The last word to it stayed in the pipe, and Python 3.13 tried to write it once more when `loadcap run` ended."""
    watch = run_memory.Watch(run_memory.GB)
    watch.proc.kill()
    watch.proc.wait()
    watch._tell(b"x")
    assert watch.proc.stdin.closed
    watch._tell(b"x")


def test_an_inner_run_has_its_own_limit_inside_the_outer_one(coordinator):
    def nested(outer, inner):
        cmd = shlex.join(RUN + ["-q", "--max-ram", inner, "--", sys.executable, "-c", HOLD + "m = hold(900); time.sleep(30)"])
        p = in_queue(coordinator, "-q", "--max-ram", outer, "--", "sh", "-c", cmd + "; echo inner $?")
        return (p.communicate(timeout=60)[0], p.returncode)
    assert nested("2", "0.2") == ("inner 122\n", 0)          # (900 MB never reach the other limit, however slow a watcher is)
    assert nested("0.2", "2") == ("", 122)


def test_a_paused_job_keeps_its_limit_and_stop_ends_it(coordinator):
    p = in_queue(coordinator, "--max-ram", "0.2", "--label", "paused", "--", sys.executable, "-c", HOLD + GROW_LATER)
    pid = int(p.stdout.readline())
    jid = until(lambda: (job(coordinator, "paused") or {}).get("pid") and job(coordinator, "paused")["id"], "the job")
    coordinator.api("/jobs/%s/pause" % jid, "POST", {})
    until(lambda: psutil.Process(pid).status() == psutil.STATUS_STOPPED, "the command to stand still")
    grow(p)
    time.sleep(1)
    assert p.poll() is None
    coordinator.api("/jobs/%s/resume" % jid, "POST", {})
    assert p.wait(timeout=30) == 122
    q = in_queue(coordinator, "--max-ram", "0.2", "--label", "stopped", "--", "sleep", "60")
    jid = until(lambda: (job(coordinator, "stopped") or {}).get("pid") and job(coordinator, "stopped")["id"], "the job")
    coordinator.api("/jobs/%s/stop" % jid, "POST", {})
    assert q.wait(timeout=30) == 143 and job(coordinator, "stopped")["state"] == "paused"
    # Resume starts it again, with its limit: nested in its own lease
    coordinator.api("/jobs/%s/resume" % jid, "POST", {})
    pid = until(lambda: job(coordinator, "stopped")["state"] in ("resuming", "running") and job(coordinator, "stopped")["pid"], "the relaunch")

    def sleeping():
        return [words for words in map(cmdline, psutil.Process(pid).children(recursive=True)) if words[:1] == ["sleep"]]
    words = until(sleeping, "sleep")
    assert words == [["sleep", "60"]] and "--max-ram 0.2" in " ".join(psutil.Process(pid).cmdline())
    coordinator.api("/jobs/%s/cancel" % jid, "POST", {})
    until(lambda: gone(pid, 0.1), "the end of the relaunch")


@pytest.mark.parametrize("lang, seen", [({}, "none"), ({"LC_CTYPE": "C.UTF-8"}, "C.UTF-8")])
def test_the_gate_leaves_no_language_and_passes_open_files_on(tmp_path, lang, seen):
    """On Linux a command with a limit starts through a small Python, and that sets LC_CTYPE too where there is no language."""
    env = dict({k: v for k, v in os.environ.items() if k != "LANG" and not k.startswith("LC_")}, **lang)
    with open(tmp_path / "out", "w") as f:
        _held, p = run_memory.gated(["sh", "-c", 'echo "$0 ${LC_CTYPE-none}" > /dev/fd/%d' % f.fileno(), "a b"], None,
                                    {"env": env, "pass_fds": (f.fileno(),)}, None)
        assert p.wait(30) == 0
    assert (tmp_path / "out").read_text() == "a b %s\n" % seen


def test_brew_upgrade_while_the_command_waits(tmp_path, monkeypatch):
    """Homebrew removes the folder of the old version. A command that waited was then refused, or ran without its limit."""
    new = tmp_path / "opt" / "loadcap" / "libexec"
    new.mkdir(parents=True)
    shutil.copy(job_memory.__file__, str(new))
    monkeypatch.setattr(run_memory, "__file__", str(tmp_path / "Cellar" / "loadcap" / "0.6.0" / "libexec" / "run_memory.py"))
    watch = run_memory.Watch(MB)        # (CannotLimit)
    watch.proc.kill()
    watch.proc.communicate()


# -------------------------------------------------------------------------------------------------- Linux, systemd
BUS = "/run/user/%d/bus" % os.getuid()


@pytest.mark.skipif(not sys.platform.startswith("linux") or not os.path.exists(BUS), reason="needs a systemd user session")
def test_with_a_systemd_user_session_the_kernel_holds_the_limit(run):
    mine = job_cgroup.cgroup_of(os.getpid())
    if job_cgroup.limited(mine):              # pytest itself has a limit: the watcher must take over
        assert run("--max-ram", "0.2", code="m = hold(300); time.sleep(2)")[0] == 122
        return
    where = "/sys/fs/cgroup$(sed -n s/^0:://p /proc/self/cgroup)"
    show = "cd %s && pwd && cat memory.max memory.swap.max memory.oom.group ../pids.max" % where
    rc, out, err = run("--max-ram", "0.25", "--", "sh", "-c", show)
    folder, rest = out.split("\n", 1)
    assert rc == 0 and "/loadcap-run-" in folder and rest == "%d\n0\n1\nmax\n" % (256 * MB), (out, err)
    end = time.time() + 10
    while os.path.exists(folder) and time.time() < end:
        time.sleep(0.1)
    assert not os.path.exists(folder)               # nothing is left of it
    # without the session bus: the watcher
    rc, out, _ = run("--max-ram", "0.25", "--", "cat", "/proc/self/cgroup", **NO_BUS)
    assert rc == 0 and "loadcap-run" not in out
    assert run("--max-ram", "0.2", code="m = hold(900); time.sleep(60)", **NO_BUS)[0] == 122


@pytest.mark.skipif(not sys.platform.startswith("linux") or not os.path.exists(BUS), reason="needs a systemd user session")
def test_a_run_stays_in_the_scope_with_a_limit_that_somebody_put_around_it(run, monkeypatch):
    mine = job_cgroup.cgroup_of(os.getpid())
    if job_cgroup.limited(mine):
        expected = "0::" + mine
    else:
        name = "loadcap-test-%d.scope" % os.getpid()
        monkeypatch.setitem(globals(), "RUN", ["systemd-run", "-q", "--user", "--scope", "--unit", name, "-p", "MemoryMax=1G"] + RUN)
        expected = "/" + name
    rc, out, err = run("--max-ram", "0.25", "--", "cat", "/proc/self/cgroup")
    assert rc == 0 and out.rstrip().endswith(expected), (out, err)


@pytest.mark.parametrize("typed, shown", [("1M", "1 MB"), ("100M", "100 MB"), ("1500MB", "1500 MB"), ("512M", "0.5 GB"), ("0.1", "0.1 GB"), ("7.25", "7.25 GB"), ("8", "8 GB")])
def test_a_limit_is_shown_as_somebody_would_type_it(typed, shown, capsys):
    """`--max-ram 1M` came back as 0.000976562 GB."""
    limit = run_memory.Limit(cli._parse_memory_gb(typed), None, ["x"])
    limit.over = True
    assert "more than the %s it may use" % shown in limit.words({"used": 9 * run_memory.GB})
    assert "memory limit of %s (" % shown in limit.report()["reason"]
    assert "asks the queue for 1 core and %s (" % shown in run_sizes.Sizes(1, limit.gb, (), "the default").line({})
    with pytest.raises(SystemExit):
        cli.main(["run", "--ram", "9", "--max-ram", typed, "--", "x"])
    assert "--ram 9 GB asks for more than --max-ram %s lets" % shown in capsys.readouterr().err
