"""`loadcap mcp`: a stdio MCP server in front of the coordinator's local HTTP API.

Standard library only, and it must stay that way: the release's MCP bundle (scripts/mcpb.py) ships just
this file and the few modules it imports (MODULES there) and runs them with the system python3, 3.9 or newer. It never starts
a coordinator and never touches jobs except through the API.

It speaks both forms of the protocol over newline-delimited JSON-RPC: the `initialize` handshake (revisions
up to 2025-11-25) and the per-request `_meta` form with `server/discover` (2026-07-28).
"""
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, job_words, service, status_line

MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
VERSIONS = (MODERN_VERSION,) + LEGACY_VERSIONS
META = "io.modelcontextprotocol/"
TIMEOUT_S = 10

SERVER_INFO = {"name": "loadcap", "title": "loadcap", "version": __version__}
INSTRUCTIONS = ("loadcap schedules heavy work on this machine. Before a build, test run or other heavy command, "
                "would_fit says whether it could start now; run the command itself as "
                "`loadcap run -- <command>`, which finds out its size and waits for its turn. A guess of its memory goes into "
                "`--approx-ram GB`; `--ram` is fixed, only for a number that the user gave. pause_job, stop_job and "
                "set_cpu_cap affect work that other agents and the user may be waiting for: use them when the user asks.")

# Codex CLI can take the footer of its terminal from an MCP server (/statusline there). A tool names the resource, and Codex reads that
# once a second and sends the state of the thread along. Its guide: codex-rs/skills/src/assets/samples/create-statusline in openai/codex.
FOOTER = "ui://loadcap/footer"
CODEX_STATE = "com.openai/codex-statusline-state"

TOO_OLD = "The coordinator is older than this MCP server and knows no %s. Restart it (`loadcap shutdown`, then `loadcap start`)."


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
        # (whatever LOADCAP_URL says: a proxy from the environment must not see or swallow these requests)
        with service._direct.open(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error")
        except (ValueError, AttributeError):
            msg = None
        raise ToolError("The coordinator refused: %s" % (msg or "HTTP %s" % e.code))
    except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
        if isinstance(getattr(e, "reason", e), socket.timeout):     # it is there, and may do later what it was asked
            raise ToolError("The loadcap coordinator at %s did not answer within %g s.%s" % (
                base, TIMEOUT_S, "" if method == "GET" else " It may still carry this out: check with list_jobs or status."))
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
    limits = (st.get("limits") or {}).get("now") or st.get("settings")      # (now: with those of a rule by situation)
    return {
        "coordinator": service.url(),
        "machine": _pick(st.get("mac"), "cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "swap_used_mb",
                         "pressure", "thermal"),
        "guard": _pick(st.get("guard"), "status", "reason", "headroom_gb"),
        "cpu_cap": _pick(st.get("cpu_cap"), "limit_pct", "active"),
        "cpu_cap_jobs_only": _pick((st.get("cpu_cap") or {}).get("jobs"), "limit_pct", "active"),
        "fan_limit": _pick(st.get("heat"), "limit_rpm", "status"),
        "user_limits": {k: v or None for k, v in _pick(limits, "max_cpu_cores", "max_ram_gb", "max_mac_jobs").items()},
        "active_jobs_by_state": job_words.counts(st.get("jobs") or [], st.get("leases") or []),
        "queued_leases": len(st.get("queue") or []),
    }


def tool_would_fit(args):
    query = {"cpu_cores": _number(args, "cores"), "ram_gb": _number(args, "ram_gb")}
    names = args.get("slots") or []
    if not isinstance(names, list) or not all(isinstance(n, str) and re.match(SLOT, n) for n in names):
        raise ToolError("slots must be a list of names like simulator or port-3000 (small letters, digits and -)")
    if names:
        query["slots"] = ",".join(names)
    if "gpu" in args:
        if type(args["gpu"]) is not bool:       # 1 and "true" are not booleans, however JSON-ish they look
            raise ToolError("gpu must be true or false")
        query["gpu"] = "true" if args["gpu"] else "false"
    res = api("GET", "/leases/check?" + urllib.parse.urlencode(query))
    if names and "slots" not in res:
        raise ToolError(TOO_OLD % "slots")
    return {"fits_now": res.get("status") == "granted", "status": res.get("status"), "reason": res.get("reason")}


def _elapsed_s(start, now):
    """Whole seconds since a numeric timestamp, or None when unknown; never negative."""
    if not isinstance(start, (int, float)) or isinstance(start, bool):
        return None
    try:
        return max(0, int(now - start))
    except (OverflowError, ValueError):
        return None


def tool_list_jobs(_args):
    st = api("GET", "/state")
    sessions = {s["id"]: s.get("name") for s in st.get("sessions") or []}
    waiting = {q.get("job_id"): q for q in st.get("queue") or []}
    now = time.time()
    jobs = []
    for j in st.get("jobs") or []:
        if j.get("state") == "finished":
            continue
        row = _pick(j, "id", "label", "state", "reason", "backend", "step", "total_steps", "throttle", "frozen", "exited")
        queued = waiting.get(j.get("id"))
        kind = job_words.kind(j, queued is not None)
        if kind in ("waiting", "stopped"):      # (the coordinator calls them running, paused or needs_relaunch)
            row["state"] = kind
        elif j["state"] == "pausing":
            row["state"] = job_words.shown(j, j["state"])
        row["session"] = sessions.get(j.get("session_id"))
        if row["state"] == "running":
            starts = [t for t in (j.get("started_at"), j.get("running_since")) if isinstance(t, (int, float)) and not isinstance(t, bool)]
            row["running_for_s"] = _elapsed_s(max(starts), now) if starts else None
        elif row["state"] == "waiting":
            candidates = (queued or {}).get("waiting_since"), (queued or {}).get("created_at"), j.get("created_at")
            start = next((t for t in candidates if isinstance(t, (int, float)) and not isinstance(t, bool)), None)
            row["waiting_for_s"] = _elapsed_s(start, now)
        if queued is not None:
            row["waiting_for_resources"] = queued.get("reason")
            if type(queued.get("position")) is int and queued["position"] > 0:
                row["queue_position"] = queued["position"]
        jobs.append(row)
    return {"jobs": jobs}


def _job_action(action, args):
    jid = args.get("job_id")
    if not isinstance(jid, str) or not re.match(r"[A-Za-z0-9_-]{1,64}\Z", jid):    # it goes into the URL path
        raise ToolError("job_id must be a job id from list_jobs, like j_0123456789ab")
    res = api("POST", "/jobs/%s/%s" % (jid, action), {})
    out = _pick(res, "job_id", "state", "desired", "reason")
    if action == "resume" and out["state"] == "needs_relaunch":
        out["note"] = "Nothing was started, and nothing restarts it by itself: its command has to be run again."
    elif action == "stop" and out["state"] != "finished":
        if res.get("final"):                    # (the coordinator calls it pausing, and the model would say that it is paused)
            out.update(state="stopping", desired="finished")
        else:
            out["note"] = "It stays in the list: `loadcap cancel %s` removes it there." % jid
    elif action == "resume" and out["state"] == "running":
        try:                                    # (or still in the queue: the coordinator calls both running)
            row = next((j for j in tool_list_jobs({})["jobs"] if j["id"] == jid), {})
        except ToolError:                       # (it is resumed all the same)
            row = {}
        if row.get("state") == "waiting":
            out.update({k: row[k] for k in ("state", "waiting_for_resources", "queue_position") if k in row})
    return out


def tool_set_cpu_cap(args):
    pct = _number(args, "percent")
    if pct != int(pct) or not (pct == 0 or 10 <= pct <= 95):
        raise ToolError("percent must be 0 (no cap) or a whole number from 10 to 95")
    if not isinstance(args.get("jobs_only", False), bool):
        raise ToolError("jobs_only must be true or false")
    key = "jobs_cap_pct" if args.get("jobs_only") else "cpu_cap_pct"
    out = _pick(api("PUT", "/settings", {key: int(pct)}), key)
    if out[key] is None:
        raise ToolError(TOO_OLD % "jobs_only")
    return out


def _number(args, name):
    v = args.get(name)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1e9:
        raise ToolError("%s must be a number >= 0" % name)
    return v


def _tool(name, title, description, fn, params=None, optional=(), read_only=False, destructive=False):
    schema = {"type": "object", "properties": params or {}, "additionalProperties": False}
    if params:
        schema["required"] = [p for p in params if p not in optional]
    annotations = {"title": title, "readOnlyHint": read_only, "openWorldHint": False}
    if not read_only:
        annotations.update(destructiveHint=destructive, idempotentHint=True)
    return {"spec": {"name": name, "title": title, "description": description, "inputSchema": schema,
                     "annotations": annotations}, "fn": fn}


SLOT = r"[a-z0-9][a-z0-9-]{0,31}\Z"        # (as in slots_cmd.py, which the bundle does not have)
JOB_ID = {"job_id": {"type": "string", "description": "A job id from list_jobs, like j_0123456789ab"}}

TOOLS = [
    _tool("status", "Machine and coordinator status",
          "CPU, RAM and swap of this machine, the memory guard, the CPU cap and fan limit, the user's limits "
          "in force now (null: no limit), and how many jobs are running, waiting, paused or stopped. Changes nothing.",
          tool_status, read_only=True),
    _tool("would_fit", "Would a job fit now?",
          "Whether a local job needing this many CPU cores and this much RAM (and the GPU, if gpu is true) "
          "would start now, wait in the queue or be refused, and why. A dry run: it reserves nothing.",
          tool_would_fit,
          {"cores": {"type": "number", "minimum": 0, "description": "CPU cores the command keeps busy"},
           "ram_gb": {"type": "number", "minimum": 0, "description": "Peak RAM in GB"},
           "gpu": {"type": "boolean", "description": "The command needs the local GPU (default false)"},
           "slots": {"type": "array", "items": {"type": "string"}, "maxItems": 4,
                     "description": "Named slots it would ask for with --slot, such as simulator"}},
          optional=("gpu", "slots"), read_only=True),
    _tool("list_jobs", "List active jobs",
          "Every job loadcap knows that has not finished: id, label, state, session and why it waits or is paused. "
          "A stopped job's process is gone; only its entry is left. Waiting jobs also have queue_position when known. "
          "Running jobs have running_for_s (whole seconds since started_at or running_since, whichever is later); "
          "waiting jobs have waiting_for_s (whole seconds since waiting_since, else the queue entry's created_at, "
          "else the job's created_at). Either duration is null when no timestamp is known, never negative. "
          "Paused, pausing, stopping and stopped jobs have no duration field. Changes nothing.",
          tool_list_jobs, read_only=True),
    _tool("pause_job", "Pause a job",
          "Pause a job until it is resumed. This interrupts work that someone may be waiting for. A local command "
          "is frozen in place and keeps its memory; a training or cloud job is asked to save and pause.",
          lambda a: _job_action("pause", a), JOB_ID),
    _tool("resume_job", "Resume a job",
          "Resume a paused or stopped job. A job whose process has exited is started again only if the user has "
          "enabled relaunching; otherwise nothing starts, and its command has to be run again.",
          lambda a: _job_action("resume", a), JOB_ID),
    _tool("stop_job", "Stop a job (destructive)",
          "DESTRUCTIVE: ends the job's process to free its memory (SIGTERM, then SIGKILL after about 30 s). "
          "Work that the job has not saved is lost. Use only when the user asks to stop that job; to hold it "
          "without losing work, use pause_job.",
          lambda a: _job_action("stop", a), JOB_ID, destructive=True),
    _tool("set_cpu_cap", "Set the CPU cap",
          "Slow loadcap jobs, also running ones, so that the CPU use of the whole machine stays near a percentage; while other "
          "programs alone use more, the jobs run at about a fifth of their speed. With jobs_only the jobs together get at most "
          "that percentage of the machine, whatever other programs use: use that for \"keep my builds under half of the CPU\". 0 removes either limit. "
          "This is a machine-wide setting: it slows every agent's jobs until it is changed again, and on macOS "
          "it also lowers the priority of busy processes that agent CLIs start.",
          tool_set_cpu_cap,
          {"percent": {"type": "integer", "minimum": 0, "maximum": 95,
                       "description": "10 to 95, or 0 for no cap"},
           "jobs_only": {"type": "boolean", "description": "count only loadcap's jobs, not the user's other programs (default: false)"}},
          optional=("jobs_only",)),
]


# Gemini CLI offers its model this one with every tool, and sends it along to the server
CLIENTS_OWN = {"wait_for_previous"}

TOOLS[0]["spec"]["_meta"] = {"openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": FOOTER}]}}


# ------------------------------------------------------------------------------------------- Codex's footer
def _dict(v):
    return v if isinstance(v, dict) else {}


def footer(state):
    """What Codex shows by itself, the model and the folder, since this takes its place, and then the line of `loadcap status --line`."""
    thread = _dict(_dict(state).get("thread"))
    model, cwd = _dict(thread.get("model")), str(_dict(thread.get("workspace")).get("cwd") or "")
    name = " ".join(str(w) for w in (model.get("display_name"), model.get("reasoning_level")) if w)
    home = os.path.expanduser("~")
    folder = "~" + cwd[len(home):] if cwd and (cwd + os.sep).startswith(home + os.sep) else cwd
    parts = [("status-model", name), ("status-path", folder), ("status-state", status_line.line(cwd))]
    return {"type": "row", "props": {"gap": 2, "rowGap": 0, "wrap": "wrap"},
            "children": [{"type": "text", "props": {"color": color}, "children": [words]} for color, words in parts if words]}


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
    known = tool["spec"]["inputSchema"]["properties"]
    try:
        # (without this, a misspelt jobs_only would slow the whole machine. Some clients send a made-up one to a tool that takes none.)
        unknown = sorted(set(args) - set(known) - CLIENTS_OWN)
        if known and unknown:
            raise ToolError("%s does not know %s. It takes %s; nothing was done." % (params["name"], ", ".join(unknown), ", ".join(known)))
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

    client = _dict(meta.get(META + "clientInfo") if modern else params.get("clientInfo")).get("name")
    # (the footer is for Codex: other agents may give their model tools to read resources, for nothing)
    can = {"tools": {}, "resources": {}} if str(client).startswith("codex") else {"tools": {}}
    cache = {"ttlMs": 3600000, "cacheScope": "public"} if modern else {}
    if method == "initialize" and not modern:
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                  "capabilities": can, "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
    elif method == "server/discover":
        result = dict(cache, supportedVersions=list(VERSIONS), capabilities=can, instructions=INSTRUCTIONS)
    elif method == "ping" and not modern:
        result = {}
    elif method == "tools/list":
        result = dict(cache, tools=[t["spec"] for t in TOOLS])
    elif method == "tools/call":
        result = call_tool(params)
    elif method == "resources/list":
        result = dict(cache, resources=[{"uri": FOOTER, "name": "footer", "mimeType": "application/json"}])
    elif method == "resources/templates/list":
        result = dict(cache, resourceTemplates=[])
    elif method == "resources/read" and params.get("uri") == FOOTER:
        result = dict(cache and {"ttlMs": 0, "cacheScope": "private"}, contents=[
            {"uri": FOOTER, "mimeType": "application/json", "text": json.dumps(footer(meta.get(CODEX_STATE)))}])
    elif method == "resources/read":
        raise RpcError(-32002, "Resource not found", {"uri": params.get("uri")})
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
