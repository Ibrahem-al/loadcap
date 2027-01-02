"""Running jobs that nobody waits for any more (core/unwaited.py): when it is said, and above all when not."""
import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from loadcap import cli, leftovers, process_id, run_wait, system, top
from loadcap.core import Core, unwaited
from loadcap.db import DB
from quick_queue import FrequentChecks
from real_runs import ask, until


RUN, AGENT, SHELL, OUTER = 501, 502, 503, 504       # made-up pids: `loadcap run`, an agent, its shell, an agent around that one
ZSH = ["/bin/zsh", "-c", "eval 'loadcap run -- make'"]


class Processes(object):
    """A made-up process table: pid -> argv, the nearest first. Who is in `gone` has ended."""

    def __init__(self, monkeypatch):
        self.chain, self.gone, self.tty = {SHELL: ZSH, AGENT: ["claude"]}, set(), None
        real = process_id.is_gone
        for where, name in ((process_id, "is_gone"), (unwaited, "waiter_gone")):
            monkeypatch.setattr(where, name, lambda pid, born: pid in self.gone if 500 < pid < 600 else real(pid, born))
        monkeypatch.setattr(process_id, "ancestors", lambda pid: list(self.chain))
        monkeypatch.setattr(process_id, "birth", lambda pid: float(pid))
        monkeypatch.setattr("psutil.Process", lambda pid: type("P", (), {
            "cmdline": lambda _s: self.chain[pid], "terminal": lambda _s: self.tty})())


@pytest.fixture
def table(monkeypatch):
    # Only the process table is simulated. The database needs the real platform.
    monkeypatch.setattr(unwaited, "system", SimpleNamespace(WINDOWS=False))
    return Processes(monkeypatch)


@pytest.fixture
def core(tmp_path, table):
    c = Core(DB(str(tmp_path / "u.db")))
    c.sid = c.register_session({"name": "agent"})["session_id"]
    c.jid = c.create_job({"session_id": c.sid, "backend": "mac", "label": "orphan"})["job_id"]
    c.db.update("jobs", "id", c.jid, {"waiter_pid": RUN, "waiter_birth": float(RUN), "pid": 599})
    return c


def says(c, looks=2):
    for _ in range(looks):
        c.unwaited_tick()
    return c.job_view(c.job(c.jid))["unwaited"]


def test_its_loadcap_run_is_gone(core, table):
    assert says(core) is None
    table.gone.add(RUN)
    assert says(core, looks=1) is None              # (it may be about to say how its command ended)
    assert says(core, looks=1) == run_wait.RUN
    core.db.update("jobs", "id", core.jid, {"state": "finished"})
    assert says(core) is None and core.unwaited == {}


def test_the_agent_has_ended_and_its_shell_still_waits(core, table):
    assert says(core) is None
    table.gone.add(AGENT)
    assert says(core) == run_wait.AGENT


@pytest.mark.parametrize("what", ["background", "nohup", "terminal", "script", "no agent", "outer agent", "windows", "late"])
def test_when_it_may_be_meant_so_nothing_is_said(core, table, monkeypatch, what):
    if what == "nohup":
        table.chain[SHELL] = ["/bin/sh", "-c", "nohup loadcap run -- make"]
    elif what == "terminal":
        table.tty = "/dev/ttys001"
    elif what == "script":                          # (an editor, tmux or a program of its own is between them)
        table.chain = {SHELL: ZSH, 505: ["node", "server.js"], AGENT: ["claude"]}
    elif what == "no agent":                        # (cron, launchd, a closed terminal)
        table.chain = {SHELL: ZSH}
    elif what == "outer agent":
        table.chain[OUTER] = ["codex"]
    elif what == "windows":
        monkeypatch.setattr(unwaited.system, "WINDOWS", True)
    if what != "late":                              # (the coordinator was restarted after the agent had ended)
        says(core)
    else:
        table.chain = {SHELL: ZSH}
    table.gone.update({AGENT, SHELL} if what == "background" else {AGENT})
    assert says(core) is None


def test_not_for_a_training_that_reports_by_itself_nor_for_one_started_again(core, table):
    table.gone.add(RUN)
    core.db.update("jobs", "id", core.jid, {"checkpoint_dir": "/w/ckpt"})
    assert says(core) is None
    core.db.update("jobs", "id", core.jid, {"checkpoint_dir": None, "relaunches": 1})
    assert says(core) is None


def test_the_state_asks_no_process(core, table, monkeypatch):
    table.gone.add(RUN)
    says(core)
    monkeypatch.setattr(unwaited, "waiter_gone", lambda *a: pytest.fail("asked for a process"))
    assert next(j for j in core.build_state()["jobs"] if j["id"] == core.jid)["unwaited"] == run_wait.RUN


def test_the_waiting_command_names_it():
    lease = {"reason": "waiting for CPU cores", "held_by": [{"job_id": "j_1", "label": "orphan", "since": 100, "unwaited": run_wait.RUN}]}
    assert run_wait.describe(lease, 121).endswith(
        "held by 'orphan' (running 21 s); its loadcap run is gone, so nobody gets its result; `loadcap cancel j_1` ends it")
    paused = {"since": 100, "by": "user", "cpu_cores": 3, "ram_gb": 1, "slots": [], "waiting": 1}
    both = run_wait.describe(dict(lease, held_by=[dict(lease["held_by"][0], paused=paused)]), 121)
    assert "1 job waits for it" in both and "nobody gets its result" in both and "nobody waits" not in both
    lease["held_by"].insert(0, {"job_id": "j_2", "label": "build", "since": 100, "unwaited": None})
    assert run_wait.describe(lease, 121).endswith("and 1 more; 'orphan': its loadcap run is gone, so nobody gets its result; `loadcap cancel j_1` ends it")
    lease["held_by"].pop(0)
    lease["reason"] = "waiting for the slot db, held by 'orphan'"
    assert "`loadcap cancel j_1` ends it" in run_wait.describe(lease, 121)
    lease["held_by"][0]["unwaited"] = None          # (an older coordinator doesn't send it at all)
    assert "cancel" not in run_wait.describe(lease, 121)


def test_top_and_leftovers_say_it(monkeypatch, capsys):
    job = {"id": "j_1", "label": "orphan", "state": "running", "pid": 5, "unwaited": run_wait.AGENT, "use": None}
    st = {"mac": {"cores": 8, "ram_total_gb": 16}, "settings": {}, "jobs": [job], "leases": []}
    said = "the agent that started it has ended; if nobody needs it, `loadcap cancel j_1` ends it"
    row = top.view(st, cli._active_jobs(st), type("A", (), {"of": lambda _s, _j: None})(), 0)["running"][0]
    assert said in row["notes"]
    monkeypatch.setattr(leftovers, "processes", dict)
    args = type("Args", (), {"stop": None, "json": False})
    leftovers.main(args, unwaited=lambda: [job])
    assert "loadcap job j_1 'orphan': " + said in capsys.readouterr().out


@pytest.mark.skipif(system.WINDOWS, reason="there the command ends with its loadcap run")
def test_a_real_killed_loadcap_run(tmp_path):
    """After nohup, where its command goes on (run_guard.py)."""
    with FrequentChecks() as inst:
        env = inst.env()
        p = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--label", "orphan", "--", "sleep", "300"], env=env,
                             stderr=subprocess.DEVNULL, start_new_session=True, preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))

        def look(*words):
            return subprocess.run([sys.executable, "-m", "loadcap"] + list(words), env=env, stdout=subprocess.PIPE).stdout.decode()

        def job():
            return next((j for j in ask(inst, "GET", "/state")["jobs"] if j["label"] == "orphan"), {})
        until(lambda: job().get("state") == "running" and job()["pid"], "its command")
        assert "nobody gets its result" not in look("status")
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        until(lambda: job()["unwaited"], "the coordinator to miss its loadcap run")
        out = look("status")
        assert "nobody gets its result" in out
        look("cancel", out.split("`loadcap cancel ")[1].split("`")[0])
        until(lambda: job()["state"] == "finished", "the end of the command")
        assert "Active jobs: none" in look("status")
