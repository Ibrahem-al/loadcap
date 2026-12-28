"""`loadcap mcp`: a stdio MCP server in front of the coordinator's local HTTP API.

Standard library only, and it must stay that way: the release's MCP bundle (scripts/mcpb.py) ships just
this file, service.py and __init__.py and runs them with the system python3, 3.9 or newer. It never starts
a coordinator and never touches jobs except through the API.

It speaks both forms of the protocol over newline-delimited JSON-RPC: the `initialize` handshake (revisions
up to 2025-11-25) and the per-request `_meta` form with `server/discover` (2026-07-28).
"""
import json
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, service

MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
VERSIONS = (MODERN_VERSION,) + LEGACY_VERSIONS
META = "io.modelcontextprotocol/"
TIMEOUT_S = 10

SERVER_INFO = {"name": "loadcap", "title": "loadcap", "version": __version__}
INSTRUCTIONS = ("loadcap schedules heavy work on this machine. Before a build, test run or other heavy command, "
                "would_fit says whether it could start now; run the command itself as "
                "`loadcap run --cpu N --ram GB -- <command>`, which waits for its turn. pause_job, stop_job and "
                "set_cpu_cap affect work that other agents and the user may be waiting for: use them when the user asks.")

# the coordinator is local: a proxy from the environment (http_proxy) must not see or swallow these requests
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ToolError(Exception):
    """Told to the model as a tool result with isError, in these words."""


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        Exception.__init__(self, message)
        self.code, self.message, self.data = code, message, data


# ------------------------------------------------------------------------------------------- coordinator
def api(method, path, body=None):
    base = service.url()
    data = None if body is None else json.dumps(body).encode("utf-8")
    try:
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data is not None else {})
        with _opener.open(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if path.startswith("/leases/check") and e.code in (404, 405):
            raise ToolError("The coordinator at %s is older than this MCP server and cannot answer would_fit. "
                            "Upgrade loadcap and restart it (`loadcap shutdown`, then `loadcap start`)." % base)
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error")
        except (ValueError, AttributeError):
            msg = None
        raise ToolError("The coordinator refused: %s" % (msg or "HTTP %s" % e.code))
    except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
        raise ToolError("The loadcap coordinator is not running or does not answer at %s (%s). Start it with "
                        "`loadcap start` (first time: `loadcap init`; loadcap is installed separately, see "
                        "https://github.com/Ibrahem-al/loadcap). If it uses another port, set LOADCAP_PORT in "
                        "this MCP server's environment." % (base, getattr(e, "reason", e)))
    except ValueError as e:     # not JSON, or LOADCAP_PORT / LOADCAP_URL is not usable
        raise ToolError("No usable answer from a loadcap coordinator at %s (%s)." % (base, e))


# ------------------------------------------------------------------------------------------------- tools
# Answers are built field by field: the coordinator's state also holds commands, folders and job tokens,
# which have no business in a model's context.
def _pick(d, *keys):
    d = d or {}
    return {k: d.get(k) for k in keys}


def tool_status(_args):
    st = api("GET", "/state")
    jobs = {}
    for j in st.get("jobs") or []:
        if j.get("state") != "finished":
            jobs[j["state"]] = jobs.get(j["state"], 0) + 1
    return {
        "coordinator": service.url(),
        "machine": _pick(st.get("mac"), "cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "swap_used_mb",
                         "pressure", "thermal"),
        "guard": _pick(st.get("guard"), "status", "reason", "headroom_gb"),
        "cpu_cap": _pick(st.get("cpu_cap"), "limit_pct", "active"),
        "fan_limit": _pick(st.get("heat"), "limit_rpm", "status"),
        "user_limits": _pick(st.get("settings"), "max_cpu_cores", "max_ram_gb", "max_mac_jobs"),
        "active_jobs_by_state": jobs,
        "queued_leases": len(st.get("queue") or []),
    }


def tool_would_fit(args):
    query = urllib.parse.urlencode({"cpu_cores": _number(args, "cores"), "ram_gb": _number(args, "ram_gb")})
    res = api("GET", "/leases/check?" + query)
    return {"fits_now": res.get("status") == "granted", "status": res.get("status"), "reason": res.get("reason")}


def tool_list_jobs(_args):
    st = api("GET", "/state")
    sessions = {s["id"]: s.get("name") for s in st.get("sessions") or []}
    waiting = {q.get("job_id"): q for q in st.get("queue") or []}
    jobs = []
    for j in st.get("jobs") or []:
        if j.get("state") == "finished":
            continue
        row = _pick(j, "id", "label", "state", "reason", "backend", "step", "total_steps", "throttle", "frozen", "exited")
        row["session"] = sessions.get(j.get("session_id"))
        if j.get("id") in waiting:
            queued = waiting[j["id"]]
            row["waiting_for_resources"] = queued.get("reason")
            position = queued.get("position")
            if type(position) is int and position > 0:
                row["queue_position"] = position
        jobs.append(row)
    return {"jobs": jobs}


def _job_action(action, args):
    jid = args.get("job_id")
    if not isinstance(jid, str) or not re.match(r"[A-Za-z0-9_-]{1,64}\Z", jid):    # it goes into the URL path
        raise ToolError("job_id must be a job id from list_jobs, like j_0123456789ab")
    return _pick(api("POST", "/jobs/%s/%s" % (jid, action), {}), "job_id", "state", "desired", "reason")


def tool_set_cpu_cap(args):
    pct = _number(args, "percent")
    if pct != int(pct) or not (pct == 0 or 10 <= pct <= 95):
        raise ToolError("percent must be 0 (no cap) or a whole number from 10 to 95")
    return _pick(api("PUT", "/settings", {"cpu_cap_pct": int(pct)}), "cpu_cap_pct")


def _number(args, name):
    v = args.get(name)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1e9:
        raise ToolError("%s must be a number >= 0" % name)
    return v


def _tool(name, title, description, fn, params=None, read_only=False, destructive=False, idempotent=True):
    schema = {"type": "object", "properties": params or {}, "additionalProperties": False}
    if params:
        schema["required"] = list(params)
    annotations = {"title": title, "readOnlyHint": read_only, "openWorldHint": False}
    if not read_only:
        annotations.update(destructiveHint=destructive, idempotentHint=idempotent)
    return {"spec": {"name": name, "title": title, "description": description, "inputSchema": schema,
                     "annotations": annotations}, "fn": fn}


JOB_ID = {"job_id": {"type": "string", "description": "A job id from list_jobs, like j_0123456789ab"}}

TOOLS = [
    _tool("status", "Machine and coordinator status",
          "CPU, RAM and swap of this machine, the memory guard, the CPU cap and fan limit, and how many jobs "
          "are running or waiting. Changes nothing.", tool_status, read_only=True),
    _tool("would_fit", "Would a job fit now?",
          "Whether a local job needing this many CPU cores and this much RAM would start now, wait in the queue "
          "or be refused, and why. A dry run: it reserves nothing.", tool_would_fit,
          {"cores": {"type": "number", "minimum": 0, "description": "CPU cores the command keeps busy"},
           "ram_gb": {"type": "number", "minimum": 0, "description": "Peak RAM in GB"}}, read_only=True),
    _tool("list_jobs", "List active jobs",
          "Every job loadcap knows that has not finished: id, label, state, session and why it waits or is paused. "
          "Waiting jobs also have queue_position when known. Changes nothing.", tool_list_jobs, read_only=True),
    _tool("pause_job", "Pause a job",
          "Pause a job until it is resumed. This interrupts work that someone may be waiting for. A local command "
          "is frozen in place and keeps its memory; a training or cloud job is asked to save and pause.",
          lambda a: _job_action("pause", a), JOB_ID),
    _tool("resume_job", "Resume a job",
          "Resume a paused or stopped job. A job whose process has exited is started again only if the user has "
          "enabled relaunching; otherwise its own session is asked to restart it.",
          lambda a: _job_action("resume", a), JOB_ID),
    _tool("stop_job", "Stop a job (destructive)",
          "DESTRUCTIVE: ends the job's process to free its memory (SIGTERM, then SIGKILL after about 30 s). "
          "Work that the job has not saved is lost. Use only when the user asks to stop that job; to hold it "
          "without losing work, use pause_job.",
          lambda a: _job_action("stop", a), JOB_ID, destructive=True),
    _tool("set_cpu_cap", "Set the CPU cap",
          "Limit the CPU used by loadcap jobs to a percentage of the whole machine, or remove the limit with 0. "
          "This is a machine-wide setting: it slows every agent's jobs until it is changed again, and on macOS "
          "it also lowers the priority of busy processes that agent CLIs start.",
          tool_set_cpu_cap,
          {"percent": {"type": "integer", "minimum": 0, "maximum": 95,
                       "description": "10 to 95, or 0 for no cap"}}),
]


# ---------------------------------------------------------------------------------------------- protocol
def call_tool(params):
    tool = next((t for t in TOOLS if t["spec"]["name"] == params.get("name")), None)
    if tool is None:
        raise RpcError(-32602, "Unknown tool: %s" % params.get("name"))
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise RpcError(-32602, "arguments must be an object")
    try:
        return {"content": [{"type": "text", "text": json.dumps(tool["fn"](args))}], "isError": False}
    except ToolError as e:
        text = str(e)
    except Exception as e:      # an answer of an unexpected shape must not end the server
        text = "loadcap mcp: %s: %s" % (type(e).__name__, e)
    return {"content": [{"type": "text", "text": text}], "isError": True}


def dispatch(method, params):
    """-> the result of one request. RpcError for a protocol error."""
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    version = meta.get(META + "protocolVersion")
    modern = version is not None or method == "server/discover"
    if version is not None and version not in VERSIONS:
        raise RpcError(-32022, "Unsupported protocol version", {"supported": list(VERSIONS), "requested": version})
    if version == MODERN_VERSION and not isinstance(meta.get(META + "clientCapabilities"), dict):
        raise RpcError(-32602, "_meta is missing %sclientCapabilities" % META)

    cache = {"ttlMs": 3600000, "cacheScope": "public"} if modern else {}
    if method == "initialize" and not modern:
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                  "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
    elif method == "server/discover":
        result = dict(cache, supportedVersions=list(VERSIONS), capabilities={"tools": {}}, instructions=INSTRUCTIONS)
    elif method == "ping" and not modern:
        result = {}
    elif method == "tools/list":
        result = dict(cache, tools=[t["spec"] for t in TOOLS])
    elif method == "tools/call":
        result = call_tool(params)
    else:
        raise RpcError(-32601, "Method not found: %s" % method)
    if modern:
        result.update(resultType="complete", _meta={META + "serverInfo": SERVER_INFO})
    return result


def handle(msg):
    """One JSON-RPC message -> the response, or None (notifications and responses get none)."""
    if not isinstance(msg, dict):
        return _error(None, -32600, "Invalid request")
    method, rid = msg.get("method"), msg.get("id")
    if not isinstance(method, str):
        if "result" in msg or "error" in msg:
            return None
        return _error(rid, -32600, "Invalid request")
    if "id" not in msg:
        return None
    params = msg.get("params")
    try:
        if params is not None and not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        return {"jsonrpc": "2.0", "id": rid, "result": dispatch(method, params or {})}
    except RpcError as e:
        return _error(rid, e.code, e.message, e.data)
    except Exception as e:
        return _error(rid, -32603, "Internal error: %s" % e)


def _error(rid, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def handle_line(line):
    """One line from the client -> what to write back (a dict, a list for a batch, or None)."""
    try:
        msg = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return _error(None, -32700, "Parse error")
    if isinstance(msg, list) and msg:       # a JSON-RPC batch: clients of revision 2025-03-26 may send one
        return [r for r in (handle(m) for m in msg) if r is not None] or None
    return handle(msg)


def main():
    if sys.stdin.isatty():
        print("loadcap mcp: waiting for an MCP client on stdin (register this command with your agent: "
              "docs/agent-integration.md). Ctrl-C quits.", file=sys.stderr)
    out = sys.stdout.buffer
    sys.stdout = sys.stderr     # stdout carries protocol messages only; a stray print goes to stderr
    try:
        for line in iter(sys.stdin.buffer.readline, b""):
            if not line.strip():
                continue
            reply = handle_line(line)
            if reply is not None:
                out.write(json.dumps(reply).encode("ascii") + b"\n")     # (ASCII escapes: no embedded newlines)
                out.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
