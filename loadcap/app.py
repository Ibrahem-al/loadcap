"""FastAPI app: HTTP API, SSE, background loops, sleep watcher bridge, publisher + relay."""
import asyncio
import atexit
import contextlib
import json
import logging
import math
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect

from . import hwmon
from . import own_command
from . import report
from . import sandbox_server, sandbox_status
from . import service
from . import sleepwatch
from . import sysmon
from . import core as core_mod
from .core import settings_table
from .core import Core, ApiError, BASE, LOG_DIR, PORT, DB_PATH, ISOLATED, now
from .core import nested
from .db import DB

LOG = logging.getLogger("loadcap")
WEB_DIST = os.environ.get("LOADCAP_DASHBOARD_DIR") or os.path.join(BASE, "dashboard")   # built by `npm run build` in web/
# macOS helpers, compiled from loadcap/helpers/*.swift by `loadcap install` (skipped without swiftc)
SLEEPWATCH = os.path.join(core_mod.DATA, "bin", "sleepwatch")
FANWATCH = os.path.join(core_mod.DATA, "bin", "fanwatch")     # prints one JSON line of fan readings every 5 s
FANWATCH_RESTART_S = 60                                     # a fan monitor that dies is started again at most this often
PEER_REFRESH_S = 30                                           # the peer throttler is asked at most this often, and only while the fans are high
PEER_RETRY_S = 5                                              # ...or this often while a newly seen job waits for a fresh answer
ALLOWED_HOSTS = {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT}
ALLOWED_ORIGINS = {"http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT}
if os.environ.get("LOADCAP_DEV") == "1":   # Vite dev server for dashboard work only; 5173 is any project's default port
    ALLOWED_ORIGINS |= {"http://localhost:5173", "http://127.0.0.1:5173"}
# The optional relay (docs/relay.md) authenticates with a shared token: LOADCAP_RELAY_TOKEN, or the file
# relay.token in the loadcap home (mode 600). There is no relay unless you deploy one and set its URL.
RELAY_TOKEN_FILE = os.path.join(core_mod.DATA, "relay.token")
MAX_BODY = 2 * 1024 * 1024              # request bodies above this get 413
MAX_JSON_DEPTH = 64                     # arrays/objects nested deeper than this get 400
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024    # the public site does not take more: refuse before sending
# no page may frame the dashboard (clickjacking), and browsers must not guess content types
SECURITY_HEADERS = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
                    "X-Content-Type-Options": "nosniff"}
# what malformed input raises deep in the code (wrong JSON types, numbers SQLite cannot hold): a 400
BAD_INPUT = (TypeError, ValueError, OverflowError, sqlite3.InterfaceError)

# The database and the Core are made by init(), not at import: importing this module opens nothing. The
# server calls init() before it starts; anything else that reads app.db or app.core gets them made then.
db: "DB"
core: "Core"


def init():
    """Open the database and build the Core, once. A test instance refuses the live database first."""
    global db, core
    if "core" not in globals():
        core_mod.check_instance()
        db = DB(DB_PATH)
        core = Core(db)
    return core


def __getattr__(name):
    if name in ("db", "core"):
        init()
        return globals()[name]
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


@contextlib.asynccontextmanager
async def lifespan(_app):
    init()
    await startup()
    try:
        yield
    finally:
        await shutdown()


app = FastAPI(title="loadcap coordinator", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
clients = set()
_watched = {"event": None, "run": None}    # asyncio.Events: a dashboard connects, or a command starts
# On the way out (see request_shutdown): the SSE streams end, and nothing is slowed for the fan limit any more.
_stopping = {"v": False}
_loop = {"v": None}                 # the event loop (set at startup), for what an exit signal has to run on it


def _finite(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    return o


def dumps(o):
    try:
        return json.dumps(o, separators=(",", ":"), default=str, allow_nan=False)
    except ValueError:
        # a stored NaN/Infinity (e.g. in a panel spec) must not take /state, SSE and publish down
        return json.dumps(_finite(o), separators=(",", ":"), default=str, allow_nan=False)


def jresp(o, status=200):
    return JSONResponse(content=json.loads(dumps(o)), status_code=status)


async def jthread(fn, *args):
    """JSON response for something slow to build (the full state, the public snapshot): built and
    encoded in a worker thread, so heartbeats, progress reports and the guard are not held up."""
    return Response(await asyncio.to_thread(lambda: dumps(fn(*args))), media_type="application/json")


# --------------------------------------------------------------------------- security: local only
def cross_site(request):
    """Browsers say where a request comes from (curl and Python clients send no such header). A
    request made by another site is refused; only a plain top-level page load (a link to the
    dashboard clicked elsewhere) is let through: it reads nothing back and cannot be framed."""
    h = request.headers
    if h.get("sec-fetch-site") != "cross-site":
        return False
    if h.get("origin") in ALLOWED_ORIGINS:      # the Vite dev server (LOADCAP_DEV=1) is another site by this header
        return False
    return not (request.method == "GET" and h.get("sec-fetch-mode") == "navigate" and h.get("sec-fetch-dest") == "document")


def refused(request):
    """Not a local request: wrong Host (DNS rebinding), a foreign Origin, or made by another site."""
    origin = request.headers.get("origin")
    return (request.headers.get("host", "") not in ALLOWED_HOSTS or bool(origin and origin not in ALLOWED_ORIGINS)
            or cross_site(request))


def bad_input(request, e):
    LOG.warning("bad input on %s %s: %s: %s", request.method, request.url.path, type(e).__name__, e, exc_info=e)
    return jresp({"error": "bad input: %s" % (str(e)[:200] or type(e).__name__)}, 400)


@app.middleware("http")
async def local_only(request: Request, call_next):
    if refused(request):
        resp = PlainTextResponse("forbidden: the coordinator only accepts local requests", status_code=403)
    else:
        try:
            cl = request.headers.get("content-length", "")
            if cl.isdigit() and int(cl) > MAX_BODY and request.method in ("GET", "DELETE", "HEAD"):
                raise ApiError(413, "request body larger than 2 MB")
            resp = await call_next(request)
        except ApiError as e:
            resp = jresp({"error": e.msg}, e.status)
        except BAD_INPUT as e:
            resp = bad_input(request, e)
        except ClientDisconnect:        # (killed in the middle of its request: nothing was done, and nobody reads the answer)
            resp = PlainTextResponse("", status_code=400)
        except Exception:
            LOG.exception("%s %s", request.method, request.url.path)
            resp = jresp({"error": "internal error (see logs/coordinator.log)"}, 500)
    for k, v in SECURITY_HEADERS.items():
        resp.headers[k] = v
    return resp


class WholeRequest(object):
    """No answer before the whole request is there. Most clients send the body after the headers, and some requests are answered without
    a look at it (POST /jobs/{id}/claim). The connection was then closed while the body was still on its way, and Windows throws away
    an answer that the client hasn't read by then: `loadcap run` asked again 2 s later, `loadcap resume` failed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not any(k in (b"content-length", b"transfer-encoding") for k, _ in scope["headers"]):
            return await self.app(scope, receive, send)
        n, whole = 0, False

        async def hear():
            nonlocal n, whole
            m = await receive()
            n += len(m.get("body", b""))
            whole = not m.get("more_body")          # (also when the client has gone)
            return m

        async def answer(m):
            while m["type"] == "http.response.start" and not whole and n <= 16 * MAX_BODY:      # (as in body())
                await hear()
            await send(m)
        await self.app(scope, hear, answer)


app.add_middleware(WholeRequest)


@app.exception_handler(ApiError)
async def api_error(request, e):
    return jresp({"error": e.msg}, e.status)


for _exc in BAD_INPUT:
    app.add_exception_handler(_exc, lambda request, e: bad_input(request, e))


async def body(request, nan=None):
    """The request body as JSON; nan: what NaN and Infinity, which are not JSON, become (stored as null). More than 2 MB is
    refused with 413 (the rest is read and thrown away, up to a limit, so the client gets the answer instead of a reset
    connection)."""
    cl = request.headers.get("content-length", "")
    over = cl.isdigit() and int(cl) > MAX_BODY
    chunks, n = [], 0
    async for chunk in request.stream():
        n += len(chunk)
        over = over or n > MAX_BODY
        if over:
            chunks = []
            if n > 16 * MAX_BODY:
                break
        else:
            chunks.append(chunk)
    if over:
        raise ApiError(413, "request body larger than 2 MB")
    raw = b"".join(chunks)
    if not raw.strip():
        return {}
    try:
        b = json.loads(raw, parse_constant=lambda c: nan, parse_int=_whole)
    except RecursionError:      # thousands of levels: the parser itself gives up
        raise ApiError(400, "JSON nested too deeply (more than %d levels)" % MAX_JSON_DEPTH)
    except ValueError:
        return raw.decode("utf-8", "replace").strip().strip('"')
    # (a body with fewer brackets than the limit cannot be nested deeper than it: most are not walked at all)
    if isinstance(b, (dict, list)) and raw.count(b"[") + raw.count(b"{") > MAX_JSON_DEPTH and too_deep(b):
        raise ApiError(400, "JSON nested too deeply (more than %d levels)" % MAX_JSON_DEPTH)
    if b"\\ud" in raw or b"\\uD" in raw:
        # half an emoji, from a text that JavaScript has cut: UTF-8 has no such character, so neither the database nor an answer
        # could take it. It becomes "?", as in what `loadcap` sends (cli.api)
        b = json.loads(json.dumps(b, ensure_ascii=False).encode("utf-8", "replace"))
    return b


def _whole(digits):
    """int(), but not for a number with thousands of digits: for 2 MB of them, Python before 3.9.14 works for minutes, and nothing
    else is done meanwhile. Newer ones refuse it by themselves."""
    if len(digits) > 4300:
        raise ValueError("a number with %d digits" % len(digits))
    return int(digits)


def too_deep(o, limit=MAX_JSON_DEPTH):
    """Is a parsed JSON value nested deeper than `limit`? (Without recursion: what parses can still be
    hundreds of levels deep, and the code that stores, scrubs and encodes it does recurse.)"""
    stack = [(o, 1)]
    while stack:
        v, d = stack.pop()
        if d > limit:
            return True
        for x in (v.values() if isinstance(v, dict) else v):
            if isinstance(x, (dict, list)):
                stack.append((x, d + 1))
    return False


def obj(b):
    if not isinstance(b, dict):
        raise ApiError(400, "expected a JSON object")
    return b


# --------------------------------------------------------------------------- health / state / stream
@app.get("/health")
async def health():
    return PlainTextResponse("ok")


@app.get("/state")
async def state():
    free = core.free_view()             # (here and not in the thread: it measures the jobs)
    return await jthread(lambda: dict(core.build_state(), free=free))


@app.get("/line")
async def line():
    """What `loadcap status --line` shows: small, as prompts and status bars ask for it all the time."""
    return await jthread(core.line_view)


@app.get("/prometheus")
async def prometheus():
    """Machine, guard, cap and queue gauges for Prometheus (docs/API.md). /metrics is the training
    metrics; this one is text. Local-only like every route: scrape it with Host: 127.0.0.1:<port>."""
    return Response(await asyncio.to_thread(core.prometheus), media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/stream")
async def stream(request: Request):
    q = asyncio.Queue(maxsize=4)
    clients.add(q)
    if _watched["event"] is not None:
        _watched["event"].set()

    async def gen():
        try:
            yield "retry: 2000\nevent: state\ndata: %s\n\n" % await asyncio.to_thread(lambda: dumps(core.build_state()))
            while not _stopping["v"]:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    if msg is None:         # the coordinator is stopping (_on_stopping): the stream ends here
                        break
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            clients.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def request_shutdown():
    """The exit signal has arrived (loadcap/server.py calls this from the signal handler, before
    uvicorn starts waiting for open connections). A dashboard's SSE stream never ends by itself, so
    without this the server would close its port and then wait for the streams for good, still slowing
    jobs for the fan limit. Only a flag is set here (a signal handler must not take locks); the rest
    runs on the event loop."""
    _stopping["v"] = True
    loop = _loop["v"]
    if loop is not None:
        try:
            loop.call_soon_threadsafe(_on_stopping)
        except RuntimeError:        # the loop is closed already
            pass


_quit = {"v": None}                 # ends this process as an exit signal does (server.main sets it)


def quit_if_gone():
    """Somebody has deleted the loadcap home. Without its database every request fails, while the port looks taken: this
    coordinator ends, and the next one (of the next `loadcap run`, or of launchd / systemd) starts with a new folder. -> does it?"""
    if _quit["v"] is None or not db.gone():
        return False
    LOG.error("%s was deleted or replaced: this coordinator ends", DB_PATH)
    if service.has_service():           # (launchd and systemd open the log there before they start the next one)
        try:
            service.make_home()
            os.makedirs(LOG_DIR, exist_ok=True)
        except OSError:
            pass
    _quit["v"]()
    return True


def _on_stopping():
    """On the event loop: every SSE stream is told to end (also one whose queue is full), and whatever
    the fan limit slowed is continued and back at normal priority before the process goes."""
    for q in list(clients):
        while True:
            try:
                q.put_nowait(None)
                break
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
    try:
        core.heat_shutdown()
    except Exception:
        LOG.exception("fan limit: release on exit")


def broadcast(msg):
    if _stopping["v"]:
        return
    is_state = msg.startswith("event: state")
    for q in list(clients):
        if q.full():
            if not is_state:
                continue    # slow client: drop this 2 s sys sample rather than evict a state frame
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(msg)


# --------------------------------------------------------------------------- sessions
@app.post("/sessions")
async def r_sessions(request: Request):
    return jresp(core.register_session(obj(await body(request))))


@app.get("/sessions")
async def r_sessions_list():
    return await jthread(core.sessions_view)


@app.post("/sessions/{sid}/heartbeat")
async def r_hb(sid: str, request: Request):
    return jresp(core.heartbeat(sid, await body(request)))


@app.get("/sessions/{sid}/inbox")
async def r_inbox(sid: str, peek: int = 1):
    return jresp(core.inbox(sid, peek=bool(peek)))


@app.delete("/sessions/{sid}")
async def r_end(sid: str):
    return jresp(core.end_session(sid))


@app.post("/sessions/{sid}/priority")
async def r_prio(sid: str, request: Request):
    b = await body(request)
    return jresp(core.set_priority(sid, b.get("priority") if isinstance(b, dict) else b))


@app.post("/sessions/{sid}/notes")
async def r_note(sid: str, request: Request):
    b = await body(request)
    return jresp(core.add_note(sid, b.get("text") if isinstance(b, dict) else b))


@app.post("/sessions/{sid}/commands")
async def r_cmd(sid: str, request: Request):
    return jresp(core.add_command(sid, obj(await body(request))))


@app.post("/sessions/{sid}/pause")
async def r_spause(sid: str):
    return jresp(core.pause_session(sid))


@app.post("/sessions/{sid}/resume")
async def r_sresume(sid: str):
    return jresp(core.resume_session(sid))


@app.post("/capacity")
async def r_capacity(request: Request):
    return jresp(core.set_capacity(obj(await body(request))))


# --------------------------------------------------------------------------- tabs
@app.post("/tabs")
async def r_tabs(request: Request):
    return jresp(core.create_tab(obj(await body(request))))


@app.get("/tabs")
async def r_tabs_list():
    return await jthread(lambda: core.build_state()["tabs"])


@app.get("/tabs/{tid}")
async def r_tab(tid: str):
    core.tab(tid)
    return await jthread(lambda: next((t for t in core.build_state()["tabs"] if t["id"] == tid), None))


@app.delete("/tabs/{tid}")
async def r_tab_del(tid: str):
    core.tab(tid)
    for t in ("recaps", "decisions", "baselines", "panels"):
        db.x("DELETE FROM %s WHERE tab_id=?" % t, (tid,))
    db.x("DELETE FROM tabs WHERE id=?", (tid,))
    core.changed()
    return jresp({"ok": True})


@app.put("/tabs/{tid}/idea")
async def r_idea(tid: str, request: Request):
    return jresp(core.set_idea(tid, await body(request)))


@app.put("/tabs/{tid}/plan")
async def r_plan(tid: str, request: Request):
    return jresp(core.set_plan(tid, await body(request)))


@app.put("/tabs/{tid}/health")
async def r_health(tid: str, request: Request):
    return jresp(core.set_health(tid, await body(request)))


@app.put("/tabs/{tid}/facts")
async def r_facts(tid: str, request: Request):
    return jresp(core.set_facts(tid, await body(request)))


@app.post("/tabs/{tid}/recap")
async def r_recap(tid: str, request: Request):
    return jresp(core.add_recap(tid, await body(request)))


@app.post("/decisions")
async def r_decisions(request: Request):
    return jresp(core.add_decision(obj(await body(request))))


# --------------------------------------------------------------------------- jobs
@app.post("/jobs")
async def r_jobs(request: Request):
    return jresp(core.create_job(obj(await body(request))))


@app.get("/jobs")
async def r_jobs_list(state: str = None, before: float = None, limit: int = None, before_id: str = None):
    if state is None and before is None and limit is None and before_id is None:
        return await jthread(lambda: core.build_state(all_jobs=True)["jobs"])
    return jresp(core.jobs_page(state, before, limit, before_id))     # history, paged (see Core.jobs_page)


@app.get("/jobs/{jid}")
async def r_job(jid: str):
    # one row, same shape as in the state; no need to build the whole state for it
    return jresp(core.job_view(core.job(jid)))


@app.post("/jobs/{jid}/pause")
async def r_pause(jid: str, request: Request):
    b = await body(request)
    reason = b.get("reason", "user") if isinstance(b, dict) else "user"
    return jresp(core.request_pause(jid, reason))


@app.post("/jobs/{jid}/stop")
async def r_stop(jid: str, request: Request):
    b = await body(request)
    reason = b.get("reason", "user") if isinstance(b, dict) else "user"
    return jresp(core.request_stop(jid, reason))


@app.post("/jobs/{jid}/resume")
async def r_resume(jid: str):
    return jresp(core.request_resume(jid))


@app.post("/pause-all")
async def r_pause_all():
    return jresp(core.pause_all())


@app.post("/resume-all")
async def r_resume_all():
    return jresp(core.resume_all())


@app.post("/jobs/{jid}/state")
async def r_state(jid: str, request: Request):
    return jresp(core.report_state(jid, await body(request)))


@app.post("/jobs/{jid}/progress")
async def r_progress(jid: str, request: Request):
    b = obj(await body(request))
    r = core.progress(jid, b)
    if b.get("self_pgid") and _watched["run"] is not None:
        _watched["run"].set()
    if b.get("self_pid") and jid not in core._limited and core.job(jid).get("max_cpu"):
        limits_step()           # its command has just started: held to its limit at once
        r = dict(r, **core.limit_answer(jid))
    return jresp(r)


@app.put("/jobs/{jid}/limits")
async def r_limits(jid: str, request: Request):
    b = await body(request)
    r = core.limits_set(jid, await asyncio.to_thread(core.limits_check, jid, b))
    limits_step()
    return jresp(dict(r, **core.limit_answer(jid)))


@app.post("/jobs/{jid}/memory-watch")
async def r_memory_watch(jid: str, request: Request):
    return jresp(core.ram_watch(jid, await body(request)))


@app.get("/jobs/{jid}/control")
async def r_control(jid: str):
    return jresp(core.control(core.job(jid)))


@app.post("/jobs/{jid}/stop-after-epoch")       # (its old name)
@app.post("/jobs/{jid}/stop-after-save")
async def r_stop_after_save(jid: str):
    return jresp(core.stop_after_save(jid))


@app.post("/jobs/{jid}/claim")
async def r_claim(jid: str):
    return jresp(core.claim(jid))


@app.post("/jobs/{jid}/cancel")
async def r_cancel(jid: str):
    return jresp(core.cancel(jid))


# --------------------------------------------------------------------------- leases
async def disk_known(b):
    """Before a lease is asked for, or asked about: lets the look at its volume end, which the scheduler doesn't wait for."""
    while core.disk_looking(b):
        await asyncio.sleep(0.01)
    return b


LEASE_CHECK_FIELDS = {"cpu_cores", "ram_gb", "gpu", "slots"}
LEASE_FIELDS = LEASE_CHECK_FIELDS | {"session_id", "job_id", "backend", "vram_gb", "est_minutes", "disk_gb", "private", "guessed", "place", "agent"}


def with_ignored(answer, sent, known):
    """A misspelled size counts as 0, and such a lease is granted past every cap: the answer names what was not read."""
    unknown = sorted(k for k in sent if k not in known)
    return dict(answer, ignored=unknown) if unknown else answer


@app.post("/leases")
async def r_leases(request: Request):
    b = obj(await body(request))
    return jresp(with_ignored(core.request_lease(await disk_known(b)), b, LEASE_FIELDS))


@app.get("/leases")
async def r_leases_list():
    return Response(core.leases_answer(lambda rows: jresp(rows).body), media_type="application/json")


@app.get("/leases/check")
async def r_leases_check(request: Request):
    b = dict(request.query_params)
    return jresp(with_ignored(core.check_lease(await disk_known(b)), b, LEASE_CHECK_FIELDS))


@app.get("/slots")
async def r_slots():
    return jresp(core.slots_view())


@app.get("/leases/ahead")
async def r_leases_ahead(cpu_cores: str = None, ram_gb: str = None, guessed: str = None):
    return jresp(core.wait_ahead(await disk_known({"cpu_cores": cpu_cores, "ram_gb": ram_gb, "guessed": guessed == "1"})))


@app.get("/sizes")
async def r_sizes(keys: str = None):
    return jresp(core.learned_sizes() if keys is None else core.sizes_for(keys.split(",")))


@app.delete("/sizes")
async def r_sizes_forget():
    return jresp(core.forget_sizes())


@app.get("/report")
async def r_report(days: int = 7, short: bool = False):
    return await jthread(report.build, core, days, short)


@app.get("/disk")
async def r_disk():
    return jresp(core.disk_view())


@app.post("/leases/{lid}/leave")
async def r_lease_leave(lid: str, request: Request):
    return jresp(core.leave_queue(lid, obj(await body(request))))


@app.post("/leases/{lid}/nested")
async def r_lease_nested(lid: str, request: Request):
    return jresp(nested.join(core, lid, obj(await body(request))))


@app.delete("/leases/{lid}")
async def r_lease_del(lid: str):
    return jresp(core.give_back_lease(lid))


# --------------------------------------------------------------------------- records
@app.post("/events")
async def r_events(request: Request):
    return jresp(core.add_event(obj(await body(request))))


@app.get("/events")
async def r_events_list(limit: int = 100, tab_id: str = None):
    if tab_id:
        return jresp(db.q("SELECT * FROM events WHERE tab_id=? ORDER BY id DESC LIMIT ?", (tab_id, limit)))
    return jresp(db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)))


@app.post("/metrics")
async def r_metrics(request: Request):
    return jresp(core.add_metrics(await body(request)))


@app.get("/metrics")
async def r_metrics_list(run: str = None, name: str = None, tab_id: str = None, limit: int = 5000):
    sql, args = "SELECT * FROM metrics WHERE 1=1", []
    for col, v in (("run", run), ("name", name), ("tab_id", tab_id)):
        if v:
            sql += " AND %s=?" % col
            args.append(v)
    return jresp(db.q(sql + " ORDER BY step LIMIT ?", args + [limit]))


@app.post("/versions")
async def r_versions(request: Request):
    return jresp(core.add_version(obj(await body(request))))


@app.post("/baselines")
async def r_baselines(request: Request):
    return jresp(core.add_baseline(obj(await body(request))))


@app.post("/panels")
async def r_panels(request: Request):
    return jresp(core.upsert_panel(obj(await body(request))))


@app.delete("/panels/{pid:path}")       # (an id can be loss/val)
async def r_panel_del(pid: str):
    db.x("DELETE FROM panels WHERE panel_id=?", (pid,))
    core.changed()
    return jresp({"ok": True})


@app.get("/settings")
async def r_settings():
    # (for the agents' hook; about this installation, not a setting: never stored, published or taken from a PUT)
    return jresp(dict(core.settings(), ram_total_gb=core.mac["ram_total_gb"], **own_command.for_the_hook()))


@app.put("/settings")
async def r_settings_put(request: Request):
    patch = await body(request, nan=float("nan"))        # (null means something for some settings: the default)
    check_relay(patch)
    s, unknown = core.update_settings(patch), settings_table.ignored(patch)
    return jresp(dict(s, ignored=unknown) if unknown else s)


# --------------------------------------------------------------------------- sleep (watcher + test)
@app.post("/system/sleep")
async def r_sleep():
    waiting = core.on_sleep()
    deadline = time.time() + 20          # the OS gives the watcher ~30 s before it must allow sleep
    try:    # a slow network at lid-close must not eat the time Mac jobs get to checkpoint (watcher gives up at 22 s)
        await asyncio.wait_for(relay_push(force_mac=True), timeout=6)
    except Exception:
        pass
    while time.time() < deadline:
        # only a job with a process (client.py polls every 3 s) can confirm in time; a job its session runs
        # by hand has no pid and would hold every sleep for the full 20 s
        left = [j for j in waiting if (core.job(j, must=False) or {}).get("state") == "pausing"
                and (core.job(j, must=False) or {}).get("pid")]
        if not left:
            break
        await asyncio.sleep(0.25)
    core.finish_sleep(waiting)
    states = {j: (core.job(j, must=False) or {}).get("state") for j in waiting}
    return jresp({"ok": True, "jobs": states})


@app.post("/system/wake")
async def r_wake():
    n = core.on_wake("wake notification")
    asyncio.ensure_future(relay_push(force_mac=True))
    return jresp({"ok": True, "resumed": n})


# --------------------------------------------------------------------------- publishing (manual only)
def relay_token():
    if not core_mod.ALLOW_RELAY_TOKEN:  # test instance: never read the real relay token
        return None
    tok = os.environ.get("LOADCAP_RELAY_TOKEN", "").strip()
    if tok:
        return tok
    try:
        with open(RELAY_TOKEN_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


_token_cache = {"v": None, "t": 0}


def get_token():
    if _token_cache["v"] is None or time.time() - _token_cache["t"] > 600:
        _token_cache["v"], _token_cache["t"] = relay_token(), time.time()
        if _token_cache["v"]:
            core.secrets.add(_token_cache["v"])     # never published, wherever it may have been pasted
    return _token_cache["v"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Requests to the public site carry the publish token. urllib would re-send the Authorization
    header to wherever a redirect points, so no redirect is followed: a 3xx is an error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def http_json(method, url, payload=None, token=None, timeout=20):
    if token and not url.lower().startswith("https://"):
        raise ValueError("refusing to send the publish token to a non-https address")
    data = None if payload is None else dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "loadcap-coordinator")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with _opener.open(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def site():
    return core.settings()["public_site_url"]


def relay_moved(url):
    """Why the relay token may not go to this address, or None. Any program here can change public_site_url, so the token stays
    with the first address that it was used for, until the user names another one in config.json."""
    ours = core_mod.USER_CONFIG.get("relay_url") or db.kv_get("relay_url")
    if not ours or url == (ours.strip().rstrip("/") if isinstance(ours, str) else None):
        return None
    return ("public_site_url: your relay token belongs to another address (%s). Only the user may change that: set \"relay_url\" to the "
            "new address in %s, then run loadcap shutdown and loadcap start, and set public_site_url again" % (ours, core_mod.USER_CONFIG_PATH))


def relay_keep(url):
    """From now on the token belongs to this address."""
    if url and url != db.kv_get("relay_url"):
        db.kv_set("relay_url", url)


def token_for(url):
    """The relay token for a request to url, or None."""
    token = get_token()
    if not token or relay_moved(url):
        return None
    relay_keep(url)
    return token


def check_relay(patch):
    """Before a PUT /settings is carried out."""
    if isinstance(patch, dict) and "public_site_url" in patch:
        url = settings_table.clean("public_site_url", patch["public_site_url"], None)
        if relay_token() and not relay_moved(site()):
            relay_keep(site())          # (set, but not used yet)
        why = url and relay_moved(url)
        if why:
            raise core_mod.ApiError(403, why)
        if relay_token():
            relay_keep(url)             # (now, and not at the first use: relay_url may be taken out of config.json again before that)


_publish_lock = threading.Lock()    # one snapshot at a time, from building it to the relay's answer


def _next_rev(above=0):
    """The next snapshot revision: always higher than the last one (kept in kv, so a restart goes on
    from there) and than `above`, and never lower than the clock in ms, so that a database restored
    from a backup does not start below what the public site already holds."""
    rev = max(int(db.kv_get("publish_rev", 0) or 0), int(above or 0)) + 1
    rev = max(rev, int(time.time() * 1000))
    db.kv_set("publish_rev", rev)
    return rev


def _publish_blocking(url, token):
    """Worker thread. The lock is held from before the snapshot is built until the relay has answered:
    snapshots reach the public site one at a time and in the order they were built, each with a higher
    revision than the one before (the relay refuses a lower one), so an older snapshot can never
    replace a newer one, e.g. put a deleted tab back."""
    p = core.publish
    with _publish_lock:
        snap = core.public_snapshot()
        size = len(dumps(snap).encode())
        if size > MAX_SNAPSHOT_BYTES:
            res = {"ok": False, "status": 413,
                   "error": "the snapshot is %.1f MB, over the 4 MB the public site accepts; nothing was sent. "
                            "Shrink or mark private the largest panels, tables or tabs." % (size / 1048576.0)}
            p.update(last_ok=False, last_error=res["error"])
        else:
            try:
                rev = snap["rev"] = _next_rev()
                try:
                    http_json("POST", url + "/api/snapshot", {"snapshot": snap, "rev": rev}, token)
                except urllib.error.HTTPError as e:
                    if e.code != 409:
                        raise
                    # The site holds a higher revision than this database knows of (it was restored from
                    # a backup, or another coordinator published). This snapshot is the current state:
                    # go on from the site's number and try once more.
                    try:
                        theirs = int(json.loads(e.read() or b"{}").get("rev") or 0)
                    except Exception:
                        theirs = 0
                    LOG.warning("publish: the public site holds revision %s, ours was %s; publishing again above it", theirs, rev)
                    rev = snap["rev"] = _next_rev(above=max(rev, theirs))
                    http_json("POST", url + "/api/snapshot", {"snapshot": snap, "rev": rev}, token)
                p.update(last_at=now(), last_ok=True, last_error="")
                res = {"ok": True, "bytes": size, "rev": rev}
            except Exception as e:  # noqa
                p.update(last_ok=False, last_error=relay_error(e))
                res = {"ok": False, "error": p["last_error"], "status": 502}
        db.kv_set("publish_status", p)
        core.event("Published snapshot to the public site" if res["ok"] else "Publishing failed: %s" % res["error"],
                   level="info" if res["ok"] else "warn", source="user")
        return res


def relay_error(e):
    """A 401 from the public site means the publish token was rotated: forget the cached one, so the
    new token is read from LOADCAP_RELAY_TOKEN / relay.token on the next request instead of 10 minutes later."""
    why = ""
    if isinstance(e, urllib.error.HTTPError) and e.code == 401:
        _token_cache["v"] = None
        why = "the relay refused the token: relay.token and the relay's PUBLISH_TOKEN must be the same"
    elif isinstance(e, json.JSONDecodeError) or isinstance(e, urllib.error.HTTPError) and 300 <= e.code < 400:
        why = "what answers at this address is not the relay, or a login page is in front of it"
    return ("%s (%s)" % (why, e) if why else str(e))[:300]


async def publish_now():
    """-> {ok: True, bytes, rev} | {ok: False, error, status}. `status` is the HTTP
    status POST /publish answers with. Built and sent in a worker thread, one publish at a time."""
    url = site()
    token, p = await asyncio.to_thread(token_for, url), core.publish
    if url and relay_moved(url):
        p.update(last_ok=False, last_error=relay_moved(url))
        core.changed()
        return {"ok": False, "error": p["last_error"], "status": 403}
    if not url or not token:
        p.update(last_ok=False, last_error="not configured: set the relay URL (public_site_url) and the relay token (see docs/relay.md)")
        core.changed()
        return {"ok": False, "error": p["last_error"], "status": 400}
    return await asyncio.to_thread(_publish_blocking, url, token)


@app.post("/publish")
async def r_publish():
    res = await publish_now()
    return jresp({k: v for k, v in res.items() if k != "status"}, res.get("status", 200))


@app.get("/publish/preview")
async def r_preview():
    return await jthread(core.public_snapshot)


# --------------------------------------------------------------------------- control relay sync (cloud jobs)
_relay = {"last_mac_push": 0, "last_drain": 0, "last_full": time.time()}
_relay_lock = threading.Lock()      # one control push at a time (held in the worker thread)
RELAY_REFRESH_S = 12 * 3600         # control docs expire at the relay after 30 days: re-push them


FINAL_DRAIN_S = 7 * 86400          # the relay's lists expire after this (LIST_TTL): a final drain is not waited for longer


def cloud_jobs_live():
    """Cloud jobs whose progress we drain: not released, or released but being resumed (re-pushed), or
    only taken to be released because they were silent (Core.check_silent): for a day such a job is
    still listened for, so that one that was merely cut off is heard when it reports again. And finished
    ones (cancelled, done) whose lists at the relay may still hold what they sent before the end
    (jobs.final_drain): until a complete drain finds nothing for them (relay_drain, Core.final_drained),
    their late progress, metrics and events are applied (never a state change, see Core.progress)."""
    live = [j for j in core.active_jobs(cloud=True)
            if not j["released"] or j["desired"] == "running"
            or (j.get("presumed_gone") and (j["updated_at"] or 0) > time.time() - 86400)]
    return live + core.db.q("SELECT * FROM jobs WHERE state='finished' AND final_drain=1 AND backend IN ('colab','kaggle') "
                            "AND COALESCE(ended_at, updated_at, 0) > ? ORDER BY created_at", (time.time() - FINAL_DRAIN_S,))


def _relay_mac(force_mac):
    """-> (a live cloud job depends on the Mac being seen, the 'Mac seen' heartbeat is due now)."""
    live = [j for j in cloud_jobs_live() if j["state"] != "finished"]
    mac_needed = any(j["needs_mac"] for j in live) or bool(core.settings()["pause_cloud_on_sleep"] and live)
    return mac_needed, bool(mac_needed and (force_mac or abs(time.time() - _relay["last_mac_push"]) > 60))


def _relay_push_blocking(url, token, force_mac):
    """Worker thread. The lock is held for the whole HTTP call and the payload is built only after
    the lock is taken, from the state at that moment: pushes reach the relay one at a time, each
    carrying everything known when it starts, so an older control doc can never land after a newer
    one (not even when the caller stopped waiting for a slow push, as /system/sleep does)."""
    with _relay_lock:
        # Take the marks before reading the jobs, not after the request: a job that changes again
        # while the request is in flight is marked again and pushed next round.
        dirty = set(core.relay_dirty)
        core.relay_dirty.difference_update(dirty)
        mac_needed, beat = _relay_mac(force_mac)
        if not dirty and not beat:
            return True
        jobs = {}
        for jid in dirty:
            j = core.job(jid, must=False)
            if j and j["token_hash"]:
                jobs[j["token_hash"]] = core.relay_control_doc(j)
        payload = {"control": {"jobs": jobs}}
        if mac_needed or force_mac:
            payload["control"]["mac"] = {"last_seen": now(), "asleep": not core.mac_awake}
        try:
            http_json("POST", url + "/api/snapshot", payload, token)
            if "mac" in payload["control"]:
                _relay["last_mac_push"] = time.time()
            return True
        except Exception as e:  # noqa
            core.relay_dirty.update(dirty)      # push again later
            _relay["push_failed"] = time.monotonic()
            LOG.warning("relay push failed: %s", relay_error(e))
            return False


async def relay_push(force_mac=False):
    """Push control docs for changed cloud jobs. Writes only on change (plus a 60 s 'Mac seen'
    heartbeat while a cloud job depends on the Mac being awake, and a full refresh every 12 h).
    -> False when something was to be pushed and could not be (no relay, no publish token, the relay
    did not take it: it stays marked and is tried again), else True."""
    url = site()
    if not url:
        return not core.relay_dirty
    if time.time() - _relay["last_full"] > RELAY_REFRESH_S:
        _relay["last_full"] = time.time()
        core.relay_dirty.update(j["id"] for j in core.active_jobs(cloud=True))
    if not core.relay_dirty and not _relay_mac(force_mac)[1]:
        return True
    token = await asyncio.to_thread(token_for, url)
    if not token:
        _relay["push_failed"] = time.monotonic()
        return False
    return await asyncio.to_thread(_relay_push_blocking, url, token, force_mac) is not False


DRAIN_MAX_BYTES = 2 * 1000 * 1000      # asked for per drain request
DRAIN_MAX_PAGES = 100                  # per round; the next round goes on where this one stopped
DRAIN_MAX_S = 30                       # ...and so does a round that takes longer than this (a backlog after a long
                                       # sleep): control pushes and the 'Mac seen' heartbeat share this loop


async def relay_drain():
    """Fetch buffered cloud progress (only while a cloud job is live). The relay keeps what it hands out
    until it is acknowledged: a page of at most 2 MB is read (`start` says where in the job list to go
    on, so every job gets its turn however many there are), applied (each item once, see
    Core.apply_relay_items), and only then acknowledged, by the number of items read per list, so that
    items the job appended meanwhile stay. A response or an acknowledgement that gets lost costs
    nothing: the same items come again and are skipped. An older relay (no `read` in its answer) has
    already deleted what it returned: one request, everything applied, no acknowledgement."""
    url = site()
    live = cloud_jobs_live()
    if not live:
        return
    if not url:
        core.drain_pass(False)      # a drain that cannot run: what earlier drains showed says nothing about now
        return
    token = await asyncio.to_thread(token_for, url)
    if not token:
        core.drain_pass(False)
        return
    by_hash = {j["token_hash"]: j["id"] for j in live if j["token_hash"]}
    hashes = sorted(by_hash)
    k = _relay.get("drain_from", 0) % max(1, len(hashes))      # where the last round had to stop (0: it finished)
    hashes = hashes[k:] + hashes[:k]
    start, complete, t0 = 0, False, time.monotonic()
    whole = True        # no page of this round said that the relay could not read a job's buffer (`failed`)
    had = set()         # jobs for which this round fetched anything (a finished one is drained again next round)
    for _page in range(DRAIN_MAX_PAGES):
        if time.monotonic() - t0 > DRAIN_MAX_S:
            break
        try:
            res = await asyncio.to_thread(http_json, "POST", url + "/api/progress-drain",
                                          {"jobs": hashes, "max_bytes": DRAIN_MAX_BYTES, "start": start}, token)
        except Exception as e:  # noqa
            LOG.warning("relay drain failed: %s", relay_error(e))
            break
        if not isinstance(res, dict):
            break
        read = res.get("read") if isinstance(res.get("read"), dict) else None
        acks, clean = {}, True
        # A job whose buffer the relay could not read is not in `items`, and what it sent is still
        # there: such a round proves nothing about a job being silent, whatever else it fetched.
        nfail = res.get("failed")
        if isinstance(nfail, (int, float)) and not isinstance(nfail, bool) and nfail > 0:
            whole = False
        for h, items in (res.get("items") or {}).items():
            jid = by_hash.get(h)
            if not jid or not isinstance(items, list):
                continue
            if items:
                had.add(h)
            if await _apply_drained(jid, items):
                if read is not None and isinstance(read.get(h), dict):
                    acks[h] = read[h]
            else:
                clean = False       # (never acknowledged: its items are fetched again)
        if read is None:            # older relay
            complete = clean and whole
            break
        if acks:
            try:
                await asyncio.to_thread(http_json, "POST", url + "/api/progress-drain", {"ack": acks}, token)
            except Exception as e:  # noqa
                LOG.warning("relay drain: acknowledgement failed (the items come again and are skipped): %s", relay_error(e))
                break
        nxt = res.get("next")
        if nxt is None:
            complete = clean and whole
            break
        if not isinstance(nxt, int) or isinstance(nxt, bool) or not 0 <= nxt < len(hashes) or not clean or \
                (nxt <= start and not acks):
            break                   # an answer that makes no sense, a failed job, or no way forward
        start = nxt
    _relay["drain_from"] = 0 if complete else (k + start) % max(1, len(hashes))
    core.drain_pass(complete, jobs=list(by_hash.values()))      # (the jobs this pass asked the relay about)
    if complete:
        # a complete round that found nothing for a finished job: its lists are empty, its final drain is done
        core.final_drained([jid for h, jid in by_hash.items() if h not in had])


async def _apply_drained(jid, items):
    """One job's drained items. The metrics items (nearly all of the volume: ~90 us per metric row)
    are inserted in a worker thread, one transaction per item, so the event loop keeps answering.
    State, progress and event items change jobs, which the HTTP handlers do too: they are applied
    here on the loop, in line with them. -> False if something could not be applied (do not ack)."""
    items = [it for it in items if isinstance(it, dict)]
    mets = [it for it in items if it.get("kind") == "metrics"]
    ok = core.apply_relay_items(jid, [it for it in items if it.get("kind") != "metrics"], "p")
    await asyncio.sleep(0)
    if mets:
        ok = await asyncio.to_thread(core.apply_relay_items, jid, mets, "m") and ok
    return ok


# --------------------------------------------------------------------------- background loops
async def loop_fast():
    """Every 1 s while throttling/CPU-cap is active (else 2 s): sample Mac, run guard, throttle, schedule, push sys."""
    n = 0
    while True:
        await asyncio.sleep(1.0 if core.throttle_active() else 2.0)
        try:
            if quit_if_gone():
                return
            wall, mono = time.time(), time.monotonic()
            core.clock_tick(wall, mono)
            core.check_awake()
            sample = await asyncio.to_thread(sysmon.sample)
            core.guard_tick(sample)
            core.memory_tick(try_disk=n % 3 == 0)       # (often: on Windows `loadcap shutdown` gives no time to write anything)
            # the fan limit & CPU cap: refresh the peer throttler's list when active
            if peer_due(mono):
                _peer["at"] = mono
                await asyncio.to_thread(peer_refresh_blocking)
            heat_step()
            await asyncio.to_thread(core.situation.look, core.settings()["limit_rules"])
            core.schedule()
            core.use_tick()
            core.learn_tick()
            core._leases_answer = None
            n += 1
            if n % 3 == 0:
                core.check_jobs()
            if n % 5 == 0:
                core.reap()
                core.over_tick()
            if n % 30 == 0:
                core.periodic_checks()
            core.home_free = core.disk_free() if clients else None
            if clients:
                broadcast("event: sys\ndata: %s\n\n" % dumps(dict(core.live_view(), mac=core.mac_view(), guard=core.guard, heat=core.heat, ts=wall)))
        except Exception:
            LOG.exception("fast loop")


async def loop_killed():
    """The place of a command that ended with its `loadcap run` goes to the next one within about a second."""
    started = _watched["run"] = asyncio.Event()
    while True:
        try:
            if not core.killed_tick():       # also look once at startup for commands that are already running
                started.clear()
                await started.wait()
                continue
        except Exception:
            LOG.exception("killed runs")
        await asyncio.sleep(0.5)


async def loop_broadcast():
    seen = _watched["event"] = asyncio.Event()
    while True:
        if not clients:
            seen.clear()
            await seen.wait()
        await asyncio.sleep(0.25)
        if core.dirty and clients:
            core.dirty = False
            try:
                broadcast("event: state\ndata: %s\n\n" % await asyncio.to_thread(lambda: dumps(core.build_state())))
            except Exception:
                LOG.exception("broadcast")
        elif core.dirty and not clients:
            core.dirty = False


RELAY_PUSH_EVERY_S = 0.5     # how soon a changed control doc goes to the relay
RELAY_PUSH_RETRY_S = 5       # ...and how long to wait after a push that could not be made


async def loop_relay():
    """A change a cloud job has to hear about (Pause, Resume, Cancel, the keep-warm time) goes to the
    relay within half a second, whatever the slow loop is doing: its next round comes after 5 s, or
    after a drain round (up to DRAIN_MAX_S and more on a slow network). A notebook relaunched right after
    Resume would read "paused" from the old control doc until then, and hold (and, with a short keep-warm
    time, release its runtime again). Only marked jobs are pushed here; the 'Mac seen' heartbeat and the
    12 h refresh stay with the slow loop, and so does trying again after a push that could not be made (no
    token, relay unreachable)."""
    while True:
        await asyncio.sleep(RELAY_PUSH_EVERY_S)
        if not core.relay_dirty or time.monotonic() - _relay.get("push_failed", -1e9) < RELAY_PUSH_RETRY_S:
            continue
        try:
            ok = await relay_push()
        except Exception:
            LOG.exception("relay loop")
            ok = False
        if not ok:      # (no relay configured: nothing is ever pushed, and nothing needs looking at twice a second)
            await asyncio.sleep(RELAY_PUSH_RETRY_S)


async def loop_slow():
    """Relay 'Mac seen' heartbeat and refresh (control docs of changed jobs go out from loop_relay),
    progress drain (60 s, only with live cloud jobs), Kaggle relaunches, hourly housekeeping. Nothing
    here publishes a snapshot: that happens only when Publish is pressed (POST /publish)."""
    while True:
        await asyncio.sleep(5)
        try:
            core.housekeeping()         # retention; does nothing more than once an hour
        except Exception:
            LOG.exception("housekeeping")
        try:
            await relay_push()
            if abs(time.time() - _relay["last_drain"]) >= 60:       # (abs: the clock was set back)
                _relay["last_drain"] = time.time()
                await relay_drain()
            kaggle_dispatch()
        except Exception:
            LOG.exception("slow loop")


_kaggle_running = set()


def _kaggle_wanted(jid, gen=None):
    """The job still waits for its re-push: not paused, cancelled or finished since it was queued
    (and, with `gen`, not resumed again since: that is another launch)."""
    j = core.job(jid, must=False)
    if not (j and j["backend"] == "kaggle" and j["state"] == "resuming" and j["desired"] == "running"):
        return None
    return j if gen is None or int(j.get("launch_gen") or 0) == gen else None


async def kaggle_repush(jid):
    """Re-push one Kaggle notebook. The job is read again right before the push and right after it:
    a pause or cancel that arrived in between wins, and a failed push never touches a job that is no
    longer waiting for it (a cancelled, finished job would become needs_relaunch)."""
    j = _kaggle_wanted(jid)
    if jid in _kaggle_running or not j:
        return
    gen = int(j.get("launch_gen") or 0)     # this task pushes this launch and no other (see Core.kaggle_push)
    _kaggle_running.add(jid)
    try:
        ok, msg = await asyncio.to_thread(core.kaggle_push, jid, gen)     # up to 5 min: never on the slow loop
    except Exception as e:  # noqa
        ok, msg = False, str(e)
    finally:
        _kaggle_running.discard(jid)
    try:
        j = _kaggle_wanted(jid, gen)
        if j is None or ok is None:         # called off, or a newer Resume owns the job now
            return
        if ok == "wait":                    # not admitted any more (backend off, lease gone): back in the line
            core.kaggle_wait(jid, gen, msg)
            return
        if not ok:
            core._job_update(j, {"state": "needs_relaunch"}, "Kaggle re-push failed for '%s': %s" % (j["label"], msg), level="warn")
            core.release_job_leases(jid, "job stopped")
        else:
            core.job_event(j, "Kaggle notebook for '%s' re-pushed with its previous output attached; it reports the step "
                              "it resumes from when it starts" % j["label"])
    except Exception:
        LOG.exception("kaggle re-push of %s", jid)


def kaggle_dispatch():
    """Start a task per queued Kaggle re-push and return at once, so relay heartbeats, control pushes
    and drains keep their rhythm while `kaggle kernels pull/push` runs."""
    for jid in list(core.pending_kaggle):
        if jid in _kaggle_running:
            continue        # a newer Resume while a push is under way: it stays queued until that one is done
        core.pending_kaggle.discard(jid)
        asyncio.ensure_future(kaggle_repush(jid))


def sleep_watcher():
    """The command of the sleep watcher: the Swift helper on macOS, sleepwatch.py on Linux. None: sleep can't be watched here."""
    if os.path.exists(SLEEPWATCH):
        return [SLEEPWATCH]
    if sys.platform.startswith("linux") and sleepwatch.present():
        return [sys.executable, "-m", "loadcap.sleepwatch"]
    return None


async def loop_sleepwatch():
    """Run the sleep watcher; it calls /system/sleep and /system/wake itself."""
    while True:
        command = sleep_watcher()
        # a test instance never runs it: it would pause jobs whenever the machine sleeps
        if command is None or os.environ.get("LOADCAP_NO_SLEEPWATCH") or ISOLATED:
            await asyncio.sleep(60)
            continue
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, "sleepwatch.log"), "ab") as log:    # (the child keeps its own copy)
                proc = await asyncio.create_subprocess_exec(*command, str(os.getpid()), str(PORT),
                                                            stdout=log, stderr=asyncio.subprocess.STDOUT)
            await proc.wait()
        except Exception:
            LOG.exception("sleepwatch")
        await asyncio.sleep(5)


_peer = {"at": -1e9}
_throttler = {"thread": None}


def peer_due(mono):
    """Is it time to ask the peer throttler (LOADCAP_PEER_PIDS_CMD)? Never on a test instance."""
    if not core_mod.ALLOW_PEER:
        return False
    since = mono - _peer["at"]
    hot = core._heat["above"] is not None or bool(core.heat["level"]) or core.cap_on() or \
        bool(core._limited)
    return (core.peer_wanted and since > PEER_RETRY_S) or (hot and since > PEER_REFRESH_S)


def peer_refresh_blocking():
    """Worker thread: ask the peer throttler. No answer (an error, a timeout) leaves the list as it is:
    emptying it would make the fan limit stop groups the peer is throttling; and a job seen for the first
    time is not sliced before an answer has come."""
    try:
        got = core_mod.peer_pgids()
    except Exception:
        got = None
    core.peer_update(got)


def heat_step():
    """One tick of the fan limit. On its own: if it fails, everything it slowed is let go, and the rest of
    the 2 s loop (the scheduler, the job checks) carries on. -> it worked."""
    if _stopping["v"]:
        return True                 # on the way out: everything was let go (_on_stopping), nothing is slowed again
    try:
        core.heat_tick()
        throttle_kick()
        return True
    except Exception:
        LOG.exception("fan limit")
        try:
            core.heat_release_all("an error in the fan limit; see logs/coordinator.log")
        except Exception:
            LOG.exception("fan limit: release")
        return False


def limits_step():
    """The CPU limits of single jobs, between two ticks."""
    if _stopping["v"]:
        return
    try:
        core.limits_tick()
    except Exception:
        LOG.exception("job limits")     # (the next tick tries again)


def _throttle_run():
    """The fan limit's slices (levels 2-5): stop, wait, continue, in a thread of its own, so that a busy
    event loop can never leave a job stopped. It ends when there is nothing to slice."""
    try:
        while core.throttle_cycle():
            pass
    except Exception:
        LOG.exception("fan limit slices")


def throttle_kick():
    t = _throttler["thread"]
    if core.throttle_plan and (t is None or not t.is_alive()):
        t = _throttler["thread"] = threading.Thread(target=_throttle_run, name="loadcap-fan-limit", daemon=True)
        t.start()


def heat_stop():
    """On the way out: everything the fan limit slowed is continued and back at normal priority, and the
    slicing thread has finished its slice (it continues what it stopped) before the process goes."""
    if "core" not in globals():      # never initialised (an import only): nothing was slowed
        return
    try:
        core.heat_shutdown()
        t = _throttler["thread"]
        if t is not None and t.is_alive():
            t.join(timeout=core_mod.HEAT_SLICE_S + 3)
        core.heat_shutdown()
    except Exception:
        LOG.exception("fan limit shutdown")


def fan_monitor():
    """The command of the fan monitor: the Swift helper on macOS, hwmon.py on Linux. None: nothing here can be read."""
    if os.path.exists(FANWATCH):
        return [FANWATCH]
    if sys.platform.startswith("linux") and hwmon.present():
        return [sys.executable, "-m", "loadcap.hwmon"]
    return None


async def loop_fanwatch():
    """Run the fan monitor (one JSON line every 2 s, it exits when this process
    dies) and hand its lines to the core. The pipe is read by the event loop's own I/O, nothing blocks
    and nothing polls. If it dies it is started again, at most once a minute. A test instance does not
    start it (LOADCAP_ALLOW_FANWATCH=1 does)."""
    while True:
        t0 = time.monotonic()
        command = await asyncio.to_thread(fan_monitor) if core_mod.ALLOW_FANWATCH else None
        if command is None:
            await asyncio.sleep(FANWATCH_RESTART_S)
            continue
        try:
            proc = await asyncio.create_subprocess_exec(*command, str(os.getpid()), "--interval", "2",
                                                        stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError:      # a line longer than the reader's buffer: dropped, the next one is read
                    continue
                if not line:
                    break
                core.fan_sample(line)
            await proc.wait()
        except Exception:
            LOG.exception("fanwatch")
        await asyncio.sleep(max(1.0, FANWATCH_RESTART_S - (time.monotonic() - t0)))


async def shutdown():
    heat_stop()
    db.back_to_disk()
    sandbox_status.remove(core_mod.SANDBOX_DIR)


atexit.register(heat_stop)


async def startup():
    core.times_back()
    db.x("UPDATE sessions SET last_heartbeat=? WHERE status='active'", (now(),))  # restart grace
    core.on_startup()       # relay marks and queued Kaggle pushes only lived in memory
    try:
        core.housekeeping(force=True)   # retention: once at startup, then hourly from the slow loop
    except Exception:
        LOG.exception("housekeeping")
    core.event("Coordinator started (pid %d)" % os.getpid())
    core.ram_now = sysmon.ram
    core.heat_live = True       # the real thing: keep a watchdog for whatever the fan limit slows
    _loop["v"] = asyncio.get_running_loop()
    for coro in (loop_fast(), loop_killed(), loop_broadcast(), loop_slow(), loop_relay(), loop_sleepwatch(), loop_fanwatch()):
        asyncio.ensure_future(coro)
    if core_mod.SANDBOX_QUEUE:
        asyncio.ensure_future(sandbox_server.serve(core, core_mod.SANDBOX_DIR))
    else:
        sandbox_status.remove(core_mod.SANDBOX_DIR)


# --------------------------------------------------------------------------- website
class Dashboard(StaticFiles):
    def file_response(self, *args, **kwargs):
        # The browser asks each time whether the page is still the same: else it shows the old version for days after an upgrade
        r = super().file_response(*args, **kwargs)
        r.headers["Cache-Control"] = "no-cache"
        return r

    async def __call__(self, scope, receive, send):
        if os.path.isdir(WEB_DIST):
            return await super().__call__(scope, receive, send)
        # `brew upgrade` deletes the folder of the old version while its coordinator goes on
        await HTMLResponse("<body style='background:#0b0d10;color:#ddd;font-family:sans-serif'><h1>loadcap was upgraded</h1>"
                           "<p>The old version still runs, but its dashboard is gone. Run <code>loadcap doctor</code> in a terminal: "
                           "it says how to restart loadcap. Then load this page again.</p></body>",
                           status_code=404)(scope, receive, send)


if os.path.isdir(WEB_DIST):
    app.mount("/", Dashboard(directory=WEB_DIST, html=True), name="web")
else:
    @app.get("/")
    async def placeholder():
        return HTMLResponse("<body style='background:#0b0d10;color:#ddd;font-family:sans-serif'>"
                            "<h1>loadcap</h1><p>Coordinator running; dashboard not built yet "
                            "(cd web &amp;&amp; npm ci &amp;&amp; npm run build, in a source checkout).</p></body>")
