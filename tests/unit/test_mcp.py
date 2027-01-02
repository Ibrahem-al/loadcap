"""`loadcap mcp`: real stdio sessions against an isolated coordinator, with the coordinator down, and from the
files of the release bundle. Every process here is given its coordinator's URL, port and home: none can fall
back to the default port 7777."""
import contextlib
import hashlib
import importlib.util
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from instance import LIVE_PORT, Instance, clean_env, free_port  # noqa: E402
from loadcap import __version__, mcp_server  # noqa: E402

TOOL_NAMES = ["status", "would_fit", "list_jobs", "pause_job", "resume_job", "stop_job", "set_cpu_cap"]


def isolated_env(url, home, proxy=False):
    port = urllib.parse.urlsplit(url).port
    assert port and port != LIVE_PORT, url
    env = clean_env(LOADCAP_URL=url, LOADCAP_PORT=str(port), LOADCAP_HOME=str(home))
    if proxy:       # a proxy from the environment must not get between the MCP server and the coordinator
        env["HTTP_PROXY"] = env["http_proxy"] = "http://127.0.0.1:9"
        env.pop("NO_PROXY", None)
        env.pop("no_proxy", None)
    return env


class Session(object):
    """The client end of a stdio MCP session."""

    def __init__(self, env, argv=None, cwd=ROOT):
        self.proc = subprocess.Popen(argv or [sys.executable, "-m", "loadcap", "mcp"], cwd=str(cwd), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.lines = queue.Queue()
        threading.Thread(target=lambda: [self.lines.put(x) for x in iter(self.proc.stdout.readline, b"")], daemon=True).start()
        self.ids = 0

    def write(self, raw):
        self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def read(self):
        return json.loads(self.lines.get(timeout=30).decode("utf-8"))

    def send(self, method, params=None):
        self.ids += 1
        msg = {"jsonrpc": "2.0", "id": self.ids, "method": method}
        if params is not None:
            msg["params"] = params
        self.write(json.dumps(msg).encode())
        reply = self.read()
        assert reply["id"] == self.ids, reply
        return reply

    def initialize(self, version="2025-11-25"):
        res = self.send("initialize", {"protocolVersion": version, "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "0"}})["result"]
        self.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')       # no answer to this one
        return res

    def tool(self, name, **arguments):
        """-> (isError, the decoded answer, or the error's words)"""
        res = self.send("tools/call", {"name": name, "arguments": arguments})["result"]
        text = res["content"][0]["text"]
        return res["isError"], text if res["isError"] else json.loads(text)

    def ok(self, name, **arguments):
        failed, out = self.tool(name, **arguments)
        assert not failed, out
        return out

    def close(self):
        """End of input is how a client ends the session: the server must exit by itself."""
        self.proc.stdin.close()
        try:
            assert self.proc.wait(timeout=10) == 0, self.proc.stderr.read().decode()
        finally:
            if self.proc.poll() is None:
                self.proc.kill()


def http(url, method="GET", body=None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as r:
        return json.loads(r.read())


def wait_for(check, seconds=45):
    end = time.time() + seconds
    while True:
        got = check()
        if got or time.time() > end:
            assert got, "timed out"
            return got
        time.sleep(0.25)


@pytest.fixture(scope="module")
def coordinator():
    with Instance() as inst:
        # a CPU cap would otherwise also lower the priority of busy agent processes on the machine running the
        # tests (loadcap/core/throttle.py, tier 3), test instance or not
        # ...and no RAM headroom: a small, busy CI runner must still grant the tiny lease the tests ask for
        http(inst.url + "/settings", "PUT", {"throttle_agent_children": False, "ram_headroom_gb": 0})
        yield inst


@contextlib.contextmanager
def one_core(coordinator):
    """All jobs together may ask for one core."""
    http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 1})
    try:
        yield
    finally:
        http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 0})


@pytest.fixture
def session(coordinator):
    s = Session(isolated_env(coordinator.url, coordinator.home, proxy=True))
    yield s
    s.close()


def test_handshake_and_tool_list(session):
    res = session.initialize("2025-06-18")
    assert res["protocolVersion"] == "2025-06-18" and res["capabilities"] == {"tools": {}}
    assert res["serverInfo"]["version"] == __version__ and "loadcap run -- " in res["instructions"]
    assert "--approx-ram" in res["instructions"]        # (as in agents/rules.md: a guess given as --ram can wait for ever)
    assert session.send("ping")["result"] == {}
    tools = {t["name"]: t for t in session.send("tools/list")["result"]["tools"]}
    assert list(tools) == TOOL_NAMES
    read_only = [n for n, t in tools.items() if t["annotations"]["readOnlyHint"]]
    assert read_only == ["status", "would_fit", "list_jobs"]
    assert [n for n, t in tools.items() if t["annotations"].get("destructiveHint")] == ["stop_job"]
    assert tools["stop_job"]["description"].startswith("DESTRUCTIVE") and "queue_position" in tools["list_jobs"]["description"]
    assert tools["would_fit"]["inputSchema"]["required"] == ["cores", "ram_gb"]
    assert tools["would_fit"]["inputSchema"]["properties"]["gpu"]["type"] == "boolean"


def test_list_jobs_reports_only_known_positions_by_job_id(monkeypatch):
    state = {
        "sessions": [{"id": "s_1", "name": "tests"}],
        "jobs": [{"id": "j_run", "state": "running", "label": "running", "session_id": "s_1"},
                 {"id": "j_first", "state": "queued", "label": "first"},
                 {"id": "j_second", "state": "queued", "label": "second"},
                 {"id": "j_unknown", "state": "queued", "label": "unknown"},
                 {"id": "j_null", "state": "queued", "label": "null"},
                 {"id": "j_finished", "state": "finished"}],
        "queue": [{"job_id": "j_second", "position": 2, "reason": "waiting", "resume_cmd": "do not expose"},
                  {"job_id": "j_unknown", "reason": "waiting"},
                  {"job_id": "j_first", "position": 1, "reason": "CPU cores"},
                  {"job_id": "j_null", "position": None, "reason": "waiting"}],
    }
    calls = []

    monkeypatch.setattr(mcp_server, "api", lambda method, path: calls.append((method, path)) or state)
    result = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_jobs"}})["result"]
    assert not result["isError"]
    response = json.loads(result["content"][0]["text"])
    listed = {job["id"]: job for job in response["jobs"]}
    assert list(listed) == ["j_run", "j_first", "j_second", "j_unknown", "j_null"]
    assert listed["j_run"]["session"] == "tests"
    assert {i: (j.get("waiting_for_resources", "-"), j.get("queue_position", "-")) for i, j in listed.items()} == {
        "j_run": ("-", "-"), "j_first": ("CPU cores", 1), "j_second": ("waiting", 2), "j_unknown": ("waiting", "-"), "j_null": ("waiting", "-")}
    assert "resume_cmd" not in json.dumps(response) and "do not expose" not in json.dumps(response)
    assert calls == [("GET", "/state")]


def test_a_waiting_job_is_not_called_running_nor_a_stopped_one_paused(monkeypatch):
    lease = {"id": "l_2", "job_id": "j_wait", "status": "queued", "position": 1, "reason": "CPU cores"}
    state = {"jobs": [{"id": "j_run", "state": "running", "pid": 7}, {"id": "j_wait", "state": "running", "pid": None},
                      {"id": "j_frozen", "state": "paused", "pid": 8, "frozen": True},
                      {"id": "j_gone", "state": "paused", "pid": 9, "exited": True},
                      {"id": "j_again", "state": "needs_relaunch", "exited": True}, {"id": "j_over", "state": "finished"}],
             "leases": [{"id": "l_1", "job_id": "j_run", "status": "granted"}, lease], "queue": [lease]}
    monkeypatch.setattr(mcp_server, "api", lambda method, path: state)
    assert {j["id"]: j["state"] for j in mcp_server.tool_list_jobs({})["jobs"]} == {
        "j_run": "running", "j_wait": "waiting", "j_frozen": "paused", "j_gone": "stopped", "j_again": "stopped"}
    assert mcp_server.tool_status({})["active_jobs_by_state"] == {"running": 1, "waiting": 1, "paused": 1, "stopped": 2}


def test_list_jobs_reports_whole_second_durations_for_running_and_waiting(monkeypatch):
    monkeypatch.setattr(mcp_server.time, "time", lambda: 1000.0)
    state = {
        "jobs": [
            {"id": "j_run_later", "state": "running", "pid": 1, "started_at": 970, "running_since": 980},
            {"id": "j_run_first", "state": "running", "pid": 2, "started_at": 960, "running_since": 950},
            {"id": "j_run_plain", "state": "running", "pid": 3, "started_at": 995},
            {"id": "j_run_unknown", "state": "running", "pid": 4},
            {"id": "j_run_future", "state": "running", "pid": 5, "started_at": 1005},
            {"id": "j_wait_since", "state": "running", "pid": None, "created_at": 900},
            {"id": "j_wait_created", "state": "running", "pid": None, "created_at": 900},
            {"id": "j_wait_job", "state": "queued", "pid": None, "created_at": 900},
            {"id": "j_wait_unknown", "state": "running", "pid": None},
            {"id": "j_paused", "state": "paused", "pid": 8, "frozen": True, "created_at": 800},
            {"id": "j_pausing", "state": "pausing", "exit_after_save": False, "started_at": 800},
            {"id": "j_stopping", "state": "pausing", "exit_after_save": True, "started_at": 800},
            {"id": "j_stopped", "state": "paused", "pid": 9, "exited": True, "started_at": 800},
        ],
        "queue": [
            {"job_id": "j_wait_since", "waiting_since": 990, "created_at": 980},
            {"job_id": "j_wait_created", "created_at": 940},
            {"job_id": "j_wait_job"},
            {"job_id": "j_wait_unknown"},
        ],
    }
    monkeypatch.setattr(mcp_server, "api", lambda method, path: state)
    rows = {j["id"]: j for j in mcp_server.tool_list_jobs({})["jobs"]}

    assert rows["j_run_later"]["state"] == "running"
    assert rows["j_run_later"]["running_for_s"] == 20
    assert rows["j_run_first"]["running_for_s"] == 40
    assert rows["j_run_plain"]["running_for_s"] == 5
    assert rows["j_run_unknown"]["running_for_s"] is None
    assert rows["j_run_future"]["running_for_s"] == 0
    assert "waiting_for_s" not in rows["j_run_later"]

    assert rows["j_wait_since"]["state"] == "waiting"
    assert rows["j_wait_since"]["waiting_for_s"] == 10
    assert rows["j_wait_created"]["waiting_for_s"] == 60
    assert rows["j_wait_job"]["waiting_for_s"] == 100
    assert rows["j_wait_unknown"]["waiting_for_s"] is None
    assert "running_for_s" not in rows["j_wait_since"]

    for jid in ("j_paused", "j_pausing", "j_stopping", "j_stopped"):
        assert "running_for_s" not in rows[jid]
        assert "waiting_for_s" not in rows[jid]

    description = next(t["spec"]["description"] for t in mcp_server.TOOLS if t["spec"]["name"] == "list_jobs")
    assert "running_for_s" in description and "waiting_for_s" in description

    state = {"jobs": [{"id": "j_save", "state": "pausing", "exit_after_save": False},
                      {"id": "j_cancel", "state": "pausing", "exit_after_save": True}]}
    monkeypatch.setattr(mcp_server, "api", lambda method, path: state)
    assert {j["id"]: j["state"] for j in mcp_server.tool_list_jobs({})["jobs"]} == {
        "j_save": "pausing", "j_cancel": "stopping"}
    assert mcp_server.tool_status({})["active_jobs_by_state"]["running"] == 2


def test_status_has_the_limits_in_force_now(monkeypatch):
    state = {"settings": {"max_cpu_cores": 0, "max_ram_gb": 0, "max_mac_jobs": 2},
             "limits": {"now": {"max_cpu_cores": 3, "max_ram_gb": 0, "max_mac_jobs": 1}}}
    monkeypatch.setattr(mcp_server, "api", lambda method, path: state)
    assert mcp_server.tool_status({})["user_limits"] == {"max_cpu_cores": 3, "max_ram_gb": None, "max_mac_jobs": 1}
    del state["limits"]         # an older coordinator
    assert mcp_server.tool_status({})["user_limits"] == {"max_cpu_cores": None, "max_ram_gb": None, "max_mac_jobs": 2}


def test_resume_says_when_nothing_was_started_and_stop_what_is_left(monkeypatch):
    answer = {"job_id": "j_1", "state": "needs_relaunch", "desired": "running", "reason": "relaunch is off"}
    monkeypatch.setattr(mcp_server, "api", lambda method, path, body: answer)
    assert "Nothing was started" in mcp_server._job_action("resume", {"job_id": "j_1"})["note"]
    assert "loadcap cancel j_1" in mcp_server._job_action("stop", {"job_id": "j_1"})["note"]
    answer.update(state="pausing", desired="paused", final=True)
    stopped = mcp_server._job_action("stop", {"job_id": "j_1"})
    assert "note" not in stopped and (stopped["state"], stopped["desired"]) == ("stopping", "finished")      # (not paused)


def test_resume_of_a_job_that_still_waits_does_not_say_that_it_runs(monkeypatch):
    lease = {"job_id": "j_1", "reason": "waiting for the slot db", "position": 2}
    state = {"jobs": [{"id": "j_1", "state": "running", "pid": None}], "queue": [lease]}

    def api(method, path, body=None):
        if method == "GET" and state is None:
            raise mcp_server.ToolError("did not answer")
        return state if method == "GET" else {"job_id": "j_1", "state": "running", "desired": "running", "reason": None}
    monkeypatch.setattr(mcp_server, "api", api)
    out = mcp_server._job_action("resume", {"job_id": "j_1"})
    assert out["state"] == "waiting" and out["queue_position"] == 2 and "slot db" in out["waiting_for_resources"]
    state["queue"], state["jobs"][0]["pid"] = [], 123
    assert mcp_server._job_action("resume", {"job_id": "j_1"})["state"] == "running"
    state = None                # it is resumed all the same
    assert mcp_server._job_action("resume", {"job_id": "j_1"})["state"] == "running"


def test_an_unknown_protocol_version_gets_one_the_server_has(session):
    assert session.initialize("1999-01-01")["protocolVersion"] == "2025-11-25"


def test_status_would_fit_and_cpu_cap(coordinator, session):
    session.initialize()
    st = session.ok("status")
    assert st["coordinator"] == coordinator.url and st["machine"]["cores"] > 0 and st["queued_leases"] == 0

    leases_before = http(coordinator.url + "/leases")
    events_before = len(http(coordinator.url + "/state")["events"])
    small = session.ok("would_fit", cores=0.5, ram_gb=0.1)
    assert small["status"] == "granted" and small["fits_now"] is True and small["reason"], small
    never = session.ok("would_fit", cores=1, ram_gb=100000)
    assert never["status"] == "refused" and "headroom" in never["reason"] and not never["fits_now"]
    assert session.ok("would_fit", cores=100000, ram_gb=0)["status"] == "refused"
    assert http(coordinator.url + "/leases") == leases_before                             # a dry run: nothing
    assert len(http(coordinator.url + "/state")["events"]) == events_before               # stored or logged
    assert session.ok("would_fit", cores=0.5, ram_gb=0.1, slots=["simulator"])["fits_now"] is True
    failed, why = session.tool("would_fit", cores=0.5, ram_gb=0.1, slots=["No Name"])
    assert failed and "slots must be" in why
    with one_core(coordinator):
        assert session.ok("would_fit", cores=2, ram_gb=0.1)["status"] == "refused"       # more than the cap: never
    http(coordinator.url + "/settings", "PUT", {"mac_gpu_slots": 0})
    try:
        gpu = session.ok("would_fit", cores=0.5, ram_gb=0.1, gpu=True)
        assert gpu["status"] == "refused" and "GPU" in gpu["reason"] and not gpu["fits_now"], gpu
        assert session.ok("would_fit", cores=0.5, ram_gb=0.1)["status"] == "granted"       # omitted: as before
        assert session.ok("would_fit", cores=0.5, ram_gb=0.1, gpu=False)["status"] == "granted"
    finally:
        http(coordinator.url + "/settings", "PUT", {"mac_gpu_slots": 1})
    assert session.ok("would_fit", cores=0.5, ram_gb=0.1, gpu=True)["status"] == "granted"
    for bad in (1, "true", None):
        failed, why = session.tool("would_fit", cores=0.5, ram_gb=0.1, gpu=bad)
        assert failed and "gpu" in why, (bad, why)

    assert session.ok("set_cpu_cap", percent=50) == {"cpu_cap_pct": 50}
    try:
        assert http(coordinator.url + "/settings")["cpu_cap_pct"] == 50
    finally:
        assert session.ok("set_cpu_cap", percent=40, jobs_only=True) == {"jobs_cap_pct": 40}
        st = session.ok("status")
        assert st["cpu_cap"]["limit_pct"] == 0 and st["cpu_cap_jobs_only"]["limit_pct"] == 40       # (one target at a time)
        assert session.ok("set_cpu_cap", percent=0) == {"cpu_cap_pct": 0}
        assert http(coordinator.url + "/settings")["jobs_cap_pct"] == 0
    assert "jobs_only" in session.tool("set_cpu_cap", percent=40, jobs_only="yes")[1]
    for bad in (5, 96, 50.5, "50", True, None):
        failed, why = session.tool("set_cpu_cap", percent=bad)
        assert failed and "percent" in why, (bad, why)


def test_pause_resume_and_stop_a_real_job(coordinator, session):
    session.initialize()
    env = isolated_env(coordinator.url, coordinator.home)
    run = subprocess.Popen([sys.executable, "-m", "loadcap", "run", "--cpu", "1", "--ram", "0.1", "--label",
                            "mcp test job", "--", sys.executable, "-c", "import time; time.sleep(120)"], cwd=ROOT, env=env)
    jid = None
    try:
        def job():
            return next((j for j in session.ok("list_jobs")["jobs"] if j["label"] == "mcp test job"), None)

        jid = wait_for(lambda: job() and job()["state"] == "running" and job())["id"]
        wait_for(lambda: http("%s/jobs/%s" % (coordinator.url, jid)).get("pid"))
        listed = session.ok("list_jobs")
        assert "resume_cmd" not in json.dumps(listed) and "time.sleep" not in json.dumps(listed)
        # the job holds its core: with a cap of one, another job has to wait
        with one_core(coordinator):
            busy = session.ok("would_fit", cores=1, ram_gb=0.1)
            assert busy["status"] == "queued" and "CPU cores" in busy["reason"], busy

        assert session.ok("pause_job", job_id=jid)["job_id"] == jid
        wait_for(lambda: job()["state"] == "paused" and job()["frozen"])
        assert session.ok("resume_job", job_id=jid)["desired"] == "running"
        wait_for(lambda: job()["state"] == "running" and not job()["frozen"])
        assert run.poll() is None
        assert session.ok("stop_job", job_id=jid)["desired"] == "finished"
        assert run.wait(timeout=45) != 0        # the command was ended
        wait_for(lambda: job() is None)         # (nothing is left to cancel)
        assert http("%s/jobs/%s" % (coordinator.url, jid))["end_reason"] == "stopped"
    finally:
        if run.poll() is None:
            run.terminate()     # `loadcap run` passes it on to the command, continuing it first if it is frozen
            run.wait(timeout=15)
        if jid:
            try:
                http("%s/jobs/%s/cancel" % (coordinator.url, jid), "POST", {})
            except OSError:
                pass            # it has finished already


def test_the_coordinators_refusals_and_bad_input(session):
    session.initialize()
    failed, why = session.tool("pause_job", job_id="j_000000000000")
    assert failed and "refused" in why and "unknown job" in why
    for bad in ("../settings", "j_1/cancel", "", None, 7):
        failed, why = session.tool("stop_job", job_id=bad)
        assert failed and "job_id" in why, (bad, why)
    failed, why = session.tool("would_fit", cores=-1, ram_gb=1)
    assert failed and "cores" in why
    assert session.send("tools/call", {"name": "cancel_job"})["error"]["code"] == -32602
    assert session.send("prompts/list")["error"]["code"] == -32601
    session.write(b"not json")
    assert session.read()["error"]["code"] == -32700
    session.write(b'[{"jsonrpc":"2.0","id":"a","method":"ping"},{"jsonrpc":"2.0","method":"notifications/cancelled"}]')
    assert session.read() == [{"jsonrpc": "2.0", "id": "a", "result": {}}]


def test_an_argument_that_a_tool_does_not_know_is_refused_and_nothing_is_done(monkeypatch):
    asked = []
    monkeypatch.setattr(mcp_server, "api", lambda method, path, body=None: asked.append(path) or {})

    def call(tool, **args):
        return mcp_server.call_tool({"name": tool, "arguments": args})
    for tool, args, wrong in (("set_cpu_cap", {"percent": 50, "only_jobs": True}, "only_jobs"),
                              ("would_fit", {"cores": 1, "ram_gb": 1, "slot": ["simulator"]}, "slot")):
        got = call(tool, **args)
        assert got["isError"] and "does not know %s." % wrong in got["content"][0]["text"] and not asked, got
    assert not call("list_jobs", random_string="")["isError"]
    assert not call("would_fit", cores=1, ram_gb=1, wait_for_previous=True)["isError"]       # (Gemini CLI adds it to every tool)


def test_requests_without_a_handshake(session):
    """Revision 2026-07-28: no initialize, the version and capabilities come with every request."""
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    found = session.send("server/discover", {"_meta": meta})["result"]
    assert "2026-07-28" in found["supportedVersions"] and found["capabilities"] == {"tools": {}}
    assert found["resultType"] == "complete" and found["ttlMs"] > 0 and found["cacheScope"] == "public"
    listed = session.send("tools/list", {"_meta": meta})["result"]
    assert [t["name"] for t in listed["tools"]] == TOOL_NAMES and listed["resultType"] == "complete"
    called = session.send("tools/call", {"_meta": meta, "name": "status", "arguments": {}})["result"]
    assert called["resultType"] == "complete" and not called["isError"]
    assert called["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "loadcap"
    error = session.send("tools/list", {"_meta": dict(meta, **{"io.modelcontextprotocol/protocolVersion": "1900-01-01"})})["error"]
    assert error["code"] == -32022 and "2026-07-28" in error["data"]["supported"]
    bare = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    assert session.send("tools/list", {"_meta": bare})["error"]["code"] == -32602


def test_codex_shows_the_line_in_its_footer(session):
    """What Codex CLI 0.180.0 sends: a tool names the resource, and each read brings the state of the thread along."""
    def meta(client):
        return {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": client, "version": "0"}}

    codex = meta("codex-mcp-client")
    assert session.send("server/discover", {"_meta": codex})["result"]["capabilities"] == {"tools": {}, "resources": {}}
    assert session.send("server/discover", {"_meta": meta("claude-code")})["result"]["capabilities"] == {"tools": {}}
    old = session.send("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "codex-mcp-client"}})["result"]
    assert old["capabilities"] == {"tools": {}, "resources": {}}

    entries = [(t["name"], e) for t in session.send("tools/list", {"_meta": codex})["result"]["tools"]
               for e in t.get("_meta", {}).get("openai/ui", {}).get("entrypoints", [])]
    assert [(name, e["type"]) for name, e in entries] == [("status", "statusline")]
    uri = entries[0][1]["resourceUri"]
    assert [r["uri"] for r in session.send("resources/list", {"_meta": codex})["result"]["resources"]] == [uri]

    def read(state):
        params = {"uri": uri, "_meta": dict(codex, **{"com.openai/codex-statusline-state": state})}
        content, = session.send("resources/read", params)["result"]["contents"]
        assert (content["uri"], content["mimeType"]) == (uri, "application/json")
        tree = json.loads(content["text"])
        assert tree["type"] == "row" and type(tree["props"]["gap"]) is int
        return [c["children"][0] for c in tree["children"]]

    thread = {"model": {"display_name": "GPT", "reasoning_level": "high"}, "workspace": {"cwd": "/srv/shop"}}
    assert read({"thread": thread}) == ["GPT high", "/srv/shop", "loadcap idle"]
    for nothing in (None, {}, {"thread": {"model": None}}):
        assert read(nothing) == ["loadcap idle"]
    assert session.send("resources/read", {"uri": "ui://other"})["error"]["code"] == -32002


def test_codex_footer_is_about_the_folder_of_the_thread(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    asked = []
    monkeypatch.setattr(mcp_server.status_line, "line", lambda cwd: asked.append(cwd) or "loadcap idle")
    for cwd, shown in ((tmp_path / "web", "~" + os.sep + "web"), (tmp_path, "~"), (str(tmp_path) + "2", str(tmp_path) + "2")):
        folder = mcp_server.footer({"thread": {"workspace": {"cwd": str(cwd)}}})["children"][0]["children"]
        assert folder == [shown] and asked.pop() == str(cwd)


def test_coordinator_not_running(tmp_path):
    url = "http://127.0.0.1:%d" % free_port()       # nothing listens there
    s = Session(isolated_env(url, tmp_path))
    try:
        s.initialize()
        assert [t["name"] for t in s.send("tools/list")["result"]["tools"]] == TOOL_NAMES
        for name, args in (("status", {}), ("would_fit", {"cores": 1, "ram_gb": 1}), ("list_jobs", {}),
                           ("stop_job", {"job_id": "j_000000000000"}), ("set_cpu_cap", {"percent": 0})):
            failed, why = s.tool(name, **args)
            assert failed and url in why and "loadcap start" in why, why
    finally:
        s.close()
    assert os.listdir(str(tmp_path)) == []          # it started nothing and wrote nothing


def test_a_coordinator_that_does_not_answer_in_time(monkeypatch):
    with socket.socket() as silent:         # it takes the connection and never answers
        silent.bind(("127.0.0.1", 0))
        silent.listen(5)
        monkeypatch.setattr(mcp_server.service, "url", lambda: "http://127.0.0.1:%d" % silent.getsockname()[1])
        monkeypatch.setattr(mcp_server, "TIMEOUT_S", 0.2)
        with pytest.raises(mcp_server.ToolError) as stop:
            mcp_server._job_action("stop", {"job_id": "j_1"})
        with pytest.raises(mcp_server.ToolError) as status:
            mcp_server.tool_status({})
    assert "did not answer within" in str(stop.value) and "may still carry this out" in str(stop.value)
    assert "loadcap start" not in str(stop.value) + str(status.value) and "carry" not in str(status.value)


def test_release_bundle_and_server_json(coordinator, tmp_path):
    spec = importlib.util.spec_from_file_location("build_mcpb", os.path.join(ROOT, "scripts", "mcpb.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    bundle = tmp_path / "bundle"
    build.stage(str(bundle))
    files = {p.name for p in (bundle / "server" / "loadcap").iterdir()}
    assert {"__init__.py", "mcp_server.py", "job_words.py", "run_sizes.py"} <= files and "cli.py" not in files
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["version"] == __version__ and [t["name"] for t in manifest["tools"]] == TOOL_NAMES
    assert manifest["server"]["mcp_config"]["args"] == ["${__dirname}/" + manifest["server"]["entry_point"]]
    assert (bundle / manifest["icon"]).read_bytes().startswith(b"\x89PNG")

    # -S -E: no site-packages and no PYTHONPATH, so only the standard library and the bundle's own files
    s = Session(isolated_env(coordinator.url, coordinator.home), cwd=tmp_path,
                argv=[sys.executable, "-S", "-E", str(bundle / "server" / "main.py")])
    try:
        s.initialize()
        assert s.ok("status")["machine"]["cores"] > 0
    finally:
        s.close()

    packed = tmp_path / ("loadcap-mcp-%s.mcpb" % __version__)
    packed.write_bytes(b"stand-in for the packed bundle")
    listing = tmp_path / "server.json"
    shutil.copyfile(os.path.join(ROOT, "server.json"), str(listing))
    build.server_json(str(packed), str(listing))
    doc = json.loads(listing.read_text())
    assert doc["name"] == "io.github.Ibrahem-al/loadcap" and doc["version"] == __version__
    assert len(doc["description"]) <= 100
    icon = doc["icons"][0]["src"].split("/Ibrahem-al/loadcap/main/", 1)[1]      # moved or renamed: a dead link in the registry
    assert os.path.isfile(os.path.join(ROOT, *icon.split("/")))
    assert doc["packages"][0]["identifier"].endswith("/releases/download/v%s/%s" % (__version__, packed.name))
    assert doc["packages"][0]["fileSha256"] == hashlib.sha256(packed.read_bytes()).hexdigest()
