"""`loadcap mcp`: real stdio sessions against an isolated coordinator, with the coordinator down, and from the
files of the release bundle. Every process here is given its coordinator's URL, port and home: none can fall
back to the default port 7777."""
import hashlib
import importlib.util
import json
import os
import queue
import shutil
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
from loadcap import __version__  # noqa: E402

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


@pytest.fixture
def session(coordinator):
    s = Session(isolated_env(coordinator.url, coordinator.home, proxy=True))
    yield s
    s.close()


def test_handshake_and_tool_list(session):
    res = session.initialize("2025-06-18")
    assert res["protocolVersion"] == "2025-06-18" and res["capabilities"] == {"tools": {}}
    assert res["serverInfo"]["version"] == __version__ and "loadcap run" in res["instructions"]
    assert session.send("ping")["result"] == {}
    tools = {t["name"]: t for t in session.send("tools/list")["result"]["tools"]}
    assert list(tools) == TOOL_NAMES
    read_only = [n for n, t in tools.items() if t["annotations"]["readOnlyHint"]]
    assert read_only == ["status", "would_fit", "list_jobs"]
    assert [n for n, t in tools.items() if t["annotations"].get("destructiveHint")] == ["stop_job"]
    assert tools["stop_job"]["description"].startswith("DESTRUCTIVE")
    assert tools["would_fit"]["inputSchema"]["required"] == ["cores", "ram_gb"]


def test_list_jobs_reports_only_known_positions_by_job_id(monkeypatch):
    from loadcap import mcp_server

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

    def api(method, path):
        calls.append((method, path))
        return state

    monkeypatch.setattr(mcp_server, "api", api)
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_jobs"}})
    result = reply["result"]
    assert not result["isError"]
    response = json.loads(result["content"][0]["text"])
    listed = {job["id"]: job for job in response["jobs"]}
    assert list(listed) == ["j_run", "j_first", "j_second", "j_unknown", "j_null"]
    assert listed["j_run"]["session"] == "tests"
    assert "waiting_for_resources" not in listed["j_run"]
    assert listed["j_first"]["waiting_for_resources"] == "CPU cores"
    assert listed["j_second"]["waiting_for_resources"] == "waiting"
    assert listed["j_first"]["queue_position"] == 1 and listed["j_second"]["queue_position"] == 2
    for job_id in ("j_run", "j_unknown", "j_null"):
        assert "queue_position" not in listed[job_id]
    for job_id in ("j_unknown", "j_null"):
        assert listed[job_id]["waiting_for_resources"] == "waiting"
    assert "resume_cmd" not in json.dumps(response) and "do not expose" not in json.dumps(response)
    assert calls == [("GET", "/state")]


def test_list_jobs_description_mentions_queue_position():
    from loadcap import mcp_server

    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tool = next(t for t in reply["result"]["tools"] if t["name"] == "list_jobs")
    assert "queue_position" in tool["description"]
    assert tool["annotations"]["readOnlyHint"]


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
    http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 1})
    try:
        assert session.ok("would_fit", cores=2, ram_gb=0.1)["status"] == "refused"       # more than the cap: never
    finally:
        http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 0})

    assert session.ok("set_cpu_cap", percent=50) == {"cpu_cap_pct": 50}
    try:
        assert http(coordinator.url + "/settings")["cpu_cap_pct"] == 50
    finally:
        assert session.ok("set_cpu_cap", percent=0) == {"cpu_cap_pct": 0}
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
        http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 1})
        try:
            busy = session.ok("would_fit", cores=1, ram_gb=0.1)
            assert busy["status"] == "queued" and "CPU cores" in busy["reason"], busy
        finally:
            http(coordinator.url + "/settings", "PUT", {"max_cpu_cores": 0})

        assert session.ok("pause_job", job_id=jid)["job_id"] == jid
        wait_for(lambda: job()["state"] == "paused" and job()["frozen"])
        assert session.ok("resume_job", job_id=jid)["desired"] == "running"
        wait_for(lambda: job()["state"] == "running" and not job()["frozen"])
        assert run.poll() is None
        assert session.ok("stop_job", job_id=jid)["desired"] == "paused"
        assert run.wait(timeout=45) != 0        # the command was ended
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
    assert session.send("resources/list")["error"]["code"] == -32601
    session.write(b"not json")
    assert session.read()["error"]["code"] == -32700
    session.write(b'[{"jsonrpc":"2.0","id":"a","method":"ping"},{"jsonrpc":"2.0","method":"notifications/cancelled"}]')
    assert session.read() == [{"jsonrpc": "2.0", "id": "a", "result": {}}]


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


def test_coordinator_not_running(tmp_path):
    url = "http://127.0.0.1:%d" % free_port()       # nothing listens there
    # Each tool makes a real request. On Windows a refused loopback connection can take two seconds.
    cmd = [sys.executable, "-c", "from loadcap import cli, mcp_server; mcp_server.TIMEOUT_S = 0.2; cli.main()", "mcp"]
    s = Session(isolated_env(url, tmp_path), argv=cmd)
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


def test_release_bundle_and_server_json(coordinator, tmp_path):
    spec = importlib.util.spec_from_file_location("build_mcpb", os.path.join(ROOT, "scripts", "mcpb.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    bundle = tmp_path / "bundle"
    build.stage(str(bundle))
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["version"] == __version__ and [t["name"] for t in manifest["tools"]] == TOOL_NAMES
    assert manifest["server"]["mcp_config"]["args"] == ["${__dirname}/" + manifest["server"]["entry_point"]]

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
    assert doc["packages"][0]["identifier"].endswith("/releases/download/v%s/%s" % (__version__, packed.name))
    assert doc["packages"][0]["fileSha256"] == hashlib.sha256(packed.read_bytes()).hexdigest()
