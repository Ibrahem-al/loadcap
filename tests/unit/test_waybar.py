"""packaging/integrations/linux-bars/loadcap-waybar: what Waybar gets."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    "packaging", "integrations", "linux-bars", "loadcap-waybar")


@pytest.fixture
def bar():
    loader = importlib.machinery.SourceFileLoader("loadcap_waybar", PATH)
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("loadcap_waybar", loader))
    m.__loader__ = loader
    code = compile(open(PATH, encoding="utf-8").read(), PATH, "exec")       # (not exec_module: it would leave a __pycache__ there)
    exec(code, m.__dict__)
    return m


def test_counts_class_and_names_that_are_no_markup(bar):
    m = bar.module({"running": 2, "waiting": 1, "paused": 0}, ["running: a <b> & c"])
    assert m == {"text": "loadcap 2 running, 1 waiting", "class": "waiting", "alt": "waiting",
                 "tooltip": "loadcap 2 running, 1 waiting\nrunning: a &lt;b&gt; &amp; c"}


def test_quiet_hides_no_jobs_but_not_a_missing_answer(bar):
    idle = {"running": 0, "waiting": 0, "paused": 0}
    assert [bar.module(now, [], quiet=True)["text"] for now in (idle, "off", "unknown")] == ["", "", "loadcap doesn't answer"]
    assert [bar.module(now, [])["text"] for now in (idle, "off")] == ["loadcap idle", "loadcap off"]


def test_running_and_next_jobs_are_not_the_ones_left_out(bar, monkeypatch):
    jobs = [{"label": "job %d" % n, "state": "queued", "position": n, "reason": None} for n in range(14, 0, -1)]      # newest first
    jobs.append({"label": "build", "state": "running", "position": None, "reason": None})
    answer = json.dumps({"snapshot_status": "fresh", "jobs": jobs}).encode()
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=answer))
    lines = bar.names("loadcap")
    assert lines[:2] + lines[-2:] == ["running: build", "waiting (1): job 1", "waiting (11): job 11", "and 3 more"]


def test_paused_job_reasons_are_words(bar, monkeypatch):
    from loadcap import run_wait

    jobs = [{"label": "web build", "state": "paused", "position": None, "reason": reason}
            for reason in ("user", "guard", "heat", "sleep", "other", None)]
    jobs.append({"label": "queued build", "state": "queued", "position": 1, "reason": "guard"})
    jobs.append({"label": "running build", "state": "running", "position": None, "reason": "user"})
    answer = json.dumps({"snapshot_status": "fresh", "jobs": jobs}).encode()
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=answer))
    assert bar.names("loadcap") == [
        "running: running build",
        "paused: web build \u00b7 by hand",
        "paused: web build \u00b7 by the memory guard",
        "paused: web build \u00b7 by the fan limit",
        "paused: web build \u00b7 for the computer's sleep",
        "paused: web build \u00b7 other",
        "paused: web build",
        "waiting (1): queued build \u00b7 guard",
    ]
    assert bar.PAUSED_BY == {reason: words.lstrip() for reason, words in run_wait.PAUSED_BY.items()}


def test_a_coordinator_from_before_the_update(bar, monkeypatch):
    answer = SimpleNamespace(request=lambda *a: None, close=lambda: None, getresponse=lambda: SimpleNamespace(status=404))
    monkeypatch.setattr(bar.http.client, "HTTPConnection", lambda *a, **kw: answer)
    m = bar.module(bar.numbers(bar.urlsplit("http://127.0.0.1:1")), [], quiet=True)
    assert (m["text"], m["class"]) == ("loadcap needs a restart", "unknown")


def test_the_names_come_from_status_json(bar, monkeypatch):
    def answer(d):
        monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps(d).encode()))
        return bar.names("loadcap")
    job = {"id": "j_1", "label": "ui tests", "state": "running", "position": None, "reason": None,
           "asked": {"cpu_cores": 6.0, "ram_gb": 8.0}}
    queued = {"id": "j_2", "label": "lint", "state": "queued", "position": 1, "reason": "waits for 2 cores"}
    assert answer({"snapshot_status": "fresh", "jobs": [job, queued]}) == [
        "running: ui tests \u00b7 6 cores, 8 GB", "waiting (1): lint \u00b7 waits for 2 cores"]
    assert answer({"snapshot_status": "fresh", "jobs": [job] * 15})[-1] == "and 3 more"
    assert answer({"snapshot_status": "fresh", "jobs": [dict(job, asked={"cpu_cores": 1.0, "ram_gb": 1.0})]}) == ["running: ui tests \u00b7 1 core, 1 GB"]
    assert "not known" in answer({"snapshot_status": "unavailable", "error": "x"})[0]
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("loadcap", 20)))
    assert "not known" in bar.names("loadcap")[0]


def test_same_job_name_in_different_folders(bar, monkeypatch):
    jobs = [
        {"label": "go build", "cwd": "/w/main", "state": "queued", "position": 1, "reason": "waits for 2 cores"},
        {"label": "go build", "cwd": "/w/fix-login", "state": "running", "position": None, "reason": None},
    ]
    answer = json.dumps({"snapshot_status": "fresh", "jobs": jobs}).encode()
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=answer))
    assert bar.names("loadcap") == ["running: go build in fix-login", "waiting (1): go build in main · waits for 2 cores"]


def test_folder_names_only_where_they_help(bar, monkeypatch):
    jobs = [{"label": label, "cwd": cwd, "state": "running", "position": None, "reason": None}
            for label, cwd in [("test", "/w/a&b/web"), ("test", "/w/<draft>/web"), ("test", None),
                               ("build", "/w/main"), ("build", "/w/main"), ("lint", "/w/other")]]
    answer = json.dumps({"snapshot_status": "fresh", "jobs": jobs}).encode()
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=answer))
    lines = bar.names("loadcap")
    assert lines == ["running: test in a&b/web", "running: test in <draft>/web", "running: test",
                     "running: build", "running: build", "running: lint"]
    tooltip = bar.module({"running": 6, "waiting": 0, "paused": 0}, lines)["tooltip"]
    assert "a&amp;b/web" in tooltip and "&lt;draft&gt;/web" in tooltip


def test_build_folder_keeps_its_project_name(bar, monkeypatch):
    jobs = [{"label": "ninja", "cwd": cwd, "state": "running", "position": None, "reason": None}
            for cwd in ("/w/editor/build", "/w/preview/out")]
    answer = json.dumps({"snapshot_status": "fresh", "jobs": jobs}).encode()
    monkeypatch.setattr(bar.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=answer))
    assert bar.names("loadcap") == ["running: ninja in editor/build", "running: ninja in preview/out"]
