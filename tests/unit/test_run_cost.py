"""`loadcap run` stands in front of every command, and the agents' hook runs before light ones too. What both do is counted here (requests,
modules, parsers): seconds would say more about the machine that runs the tests."""
import json
import os
import re
import subprocess
import sys
import urllib.request

import pytest
from instance import Instance, clean_env
from real_runs import ROOT, ask

from loadcap import cli, service

COUNT = """
import argparse, atexit, http.client, json, os, sys, urllib.request
sys.path.insert(0, %r)
parsers, certificates, requests = [], [], []
made, opened = argparse.ArgumentParser.__init__, urllib.request.OpenerDirector.open
argparse.ArgumentParser.__init__ = lambda self, *a, **k: (parsers.append(1), made(self, *a, **k))[1]
if hasattr(http.client, "_create_https_context"):
    context = http.client._create_https_context
    http.client._create_https_context = lambda *a: (certificates.append(1), context(*a))[1]
def ask(self, r, *a, **k):
    method, url = ("GET", r) if isinstance(r, str) else (r.get_method(), r.full_url)
    requests.append(method + " /" + url.split("/", 3)[-1])
    return opened(self, r, *a, **k)
urllib.request.OpenerDirector.open = ask
from loadcap.__main__ import main
def tell():
    with open(os.environ["COUNTED"], "w") as f:
        json.dump({"parsers": len(parsers), "certificates": len(certificates), "requests": requests, "modules": sorted(sys.modules)}, f)
atexit.register(tell)
main()
""" % ROOT
# What only other commands need, or the coordinator
NOT_FOR_A_RUN = {"asyncio", "fastapi", "requests", "sqlite3", "uvicorn", "loadcap.app", "loadcap.check", "loadcap.core", "loadcap.db",
                 "loadcap.leftovers", "loadcap.report", "loadcap.top"}


@pytest.fixture
def inst():
    with Instance() as i:
        yield i


def counted(inst, tmp_path, *words, **env):
    """(--ram: the 2 GB of a command that nobody knows aren't always free on a small computer that runs other tests too, and a wait asks more)"""
    out = tmp_path / "counted.json"
    p = subprocess.run([sys.executable, "-c", COUNT, "run", "--ram", "0.1", *words, "--", sys.executable, "-c", "pass"], cwd=str(tmp_path), text=True, capture_output=True,
                       timeout=60, env=clean_env(LOADCAP_HOME=inst.home, LOADCAP_PORT=str(inst.port), COUNTED=str(out), **env))
    assert p.returncode == 0, p.stderr
    got = json.loads(out.read_text())
    return dict(got, requests=[re.sub(r"\b[jls]_[0-9a-f]+", "ID", r) for r in got["requests"]])


def test_a_command_that_fits_at_once_costs_nine_requests(inst, tmp_path):
    got = counted(inst, tmp_path)
    assert got["requests"] == ["GET /health", "GET /leases", "POST /sessions", "POST /jobs", "POST /leases", "POST /jobs/ID/claim",
                               "POST /jobs/ID/progress", "POST /jobs/ID/state", "DELETE /sessions/ID"]
    st = ask(inst, "GET", "/state")         # and nothing of it holds the machine any more
    assert [j["end_reason"] for j in st["jobs"]] == ["done"] and not [l for l in st["leases"] if l["status"] in ("granted", "queued")]
    # (`pass` could be a password: also the rules for credentials in the label come without the coordinator. They took 12 ms)
    assert "loadcap.credentials" in got["modules"] and sorted(NOT_FOR_A_RUN & set(got["modules"])) == []
    assert (got["parsers"], got["certificates"]) == (2, 0)      # (`loadcap` and `loadcap run`)


def test_in_a_session_that_goes_on_the_place_is_given_back_too(inst, tmp_path):
    sid = ask(inst, "POST", "/sessions", {"name": "agent"})["session_id"]
    assert counted(inst, tmp_path, "--session", sid)["requests"][-2:] == ["POST /jobs/ID/state", "DELETE /leases/ID"]
    assert not [l for l in ask(inst, "GET", "/state")["leases"] if l["status"] in ("granted", "queued")]


def test_only_run_leaves_the_other_commands_out(capsys):
    full, short = cli.build_parser(), cli.build_parser(only_run=True)
    assert set(short.commands) == {"run"} and "status" in full.commands
    words = ["run", "--cpu", "2", "--slot", "db", "-q", "--", "make", "--help"]
    assert short.parse_args(words) == full.parse_args(words)
    assert short.commands["run"].format_help() == full.commands["run"].format_help()
    for argv in (["status", "--help"], ["run", "--help"], ["--help"]):          # (main() picks the right one)
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 0 and capsys.readouterr().out


@pytest.mark.skipif(not hasattr(urllib.request, "HTTPSHandler"), reason="a Python without ssl")
def test_an_https_address_on_this_machine_still_gets_its_handler(monkeypatch):
    seen = []

    class Handler(object):
        def https_open(self, req):
            seen.append(req.full_url)
            raise OSError("enough")
    monkeypatch.setattr(urllib.request, "HTTPSHandler", Handler)
    with pytest.raises(OSError, match="enough"):
        service.urlopen("https://127.0.0.1:1/health", timeout=1)
    assert seen == ["https://127.0.0.1:1/health"]


def test_the_hook_loads_little_for_a_light_command(tmp_path):
    """Also in an app, where a heavy command makes it read how Claude Code was started. Only what each platform's own part needs is more."""
    folder = os.path.join(ROOT, "loadcap", "agents", "hooks")
    code = "import json, sys; sys.path.insert(0, %r); import pre_tool_use as h; h.main(['x', 'claude']); print(json.dumps([sorted(sys.modules), h.started_by._known]))" % folder
    event = {"cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": "git status && ls -la | head"}}
    env = clean_env(CLAUDE_CODE_SESSION_ATTENDED="0", CLAUDE_CODE_ENTRYPOINT="sdk-ts", HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    out = subprocess.run([sys.executable, "-S", "-E", "-c", code], input=json.dumps(event), text=True, capture_output=True, timeout=60, env=env)
    modules, known = json.loads(out.stdout)
    assert known == []                      # nobody has looked at the programs above it
    assert not {"argparse", "glob", "hashlib", "shlex", "socket", "subprocess", "urllib.request", "powershell_line", "project_commands"} & set(modules)
    assert "ctypes" not in modules or os.name == "nt"
