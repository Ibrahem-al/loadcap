"""The coordinator process: `loadcap serve` (or `python -m loadcap.server`).

Binds 127.0.0.1 only, on LOADCAP_PORT (default 7777), and keeps its state in LOADCAP_HOME (default
~/.loadcap). Normally started by the launchd agent / systemd user unit that `loadcap install` writes,
or on demand by `loadcap run` and `loadcap start`.
"""
import asyncio
import logging
import os
import socket

TICK_S = 1.0            # uvicorn's own look at the time (for the Date of an answer) and whether it should end


def listen(port):
    """The port, before anything else is touched. uvicorn takes it only after the app has started, and by then a second coordinator
    (launchd or systemd, which try again every 10 s, next to one that was started by hand) had gone over the database of the
    first: its sessions counted as heard of just now, so those that had died kept their leases, and its status for sandboxed
    agents was removed. Already listening: only then does the port belong to one process on Linux too. Who asks now is answered
    a moment later."""
    s = socket.socket()
    try:
        if os.name == "posix":          # (after a restart. On Windows it would share the port)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen(2048)
    except OSError as e:
        s.close()
        from loadcap import service
        why = "loadcap is running already" if service.healthy() else e.strerror or e
        raise SystemExit("port %d is taken, so this coordinator has done nothing: %s" % (port, why))
    return s


def main():
    from loadcap import coordinator_log
    coordinator_log.setup()

    import uvicorn

    from loadcap import run_memory, sandbox_queue, service, system
    from loadcap.core import LOG_DIR, PORT, RUN_DIR, check_instance

    check_instance()
    port = listen(PORT)
    service.make_home()
    system.private_folder(LOG_DIR, close=True)
    os.makedirs(RUN_DIR, exist_ok=True)
    taken = service.home_taken(keep=True)
    if taken:
        raise SystemExit(taken)
    try:
        service.name_myself()
        sandbox_queue.say_network()
    except OSError:             # (a full disk: it works without, see service._unnamed)
        pass
    if os.path.exists(service.stopped_mark()):
        os.remove(service.stopped_mark())
    logging.getLogger("loadcap").setLevel(logging.INFO)
    for problem in run_memory.config_problems():
        logging.getLogger("loadcap").warning("config.json: %s", problem)

    import loadcap.app as app_mod
    app_mod.init()

    class Server(uvicorn.Server):
        """SIGTERM / SIGINT: the app hears of it first (its SSE streams end and the fan limit lets go of
        everything, see app.request_shutdown), then uvicorn shuts down as usual."""

        async def startup(self, *a, **kw):
            if os.name == "nt":
                from loadcap import windows
                windows.keep_accepting(asyncio.get_running_loop())
            await uvicorn.Server.startup(self, *a, **kw)

        def handle_exit(self, sig, frame):
            try:
                app_mod.request_shutdown()
            finally:
                uvicorn.Server.handle_exit(self, sig, frame)
                self.wake()

        async def main_loop(self):
            """uvicorn's looks ten times a second. That was most of what woke the processor for an idle coordinator."""
            if not hasattr(self, "on_tick"):        # (not a public name: another uvicorn may not have it)
                return await uvicorn.Server.main_loop(self)
            loop, end = asyncio.get_running_loop(), asyncio.Event()
            self.wake = lambda: loop.call_soon_threadsafe(end.set)
            while not await self.on_tick(0):
                try:
                    await asyncio.wait_for(end.wait(), TICK_S)
                except asyncio.TimeoutError:
                    pass

        def wake(self):
            """The end doesn't wait for the next look. (Nothing to wake before main_loop: it looks first.)"""

    def leave():
        app_mod.request_shutdown()
        server.should_exit = True
        server.wake()

    # timeout_graceful_shutdown=3: whatever is still open 3 s after the signal is cancelled, so the process
    # always exits (it used to wait for a connected dashboard for good, with its port already closed)
    server = Server(uvicorn.Config(app_mod.app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False,
                                   log_config=coordinator_log.for_uvicorn(), loop="asyncio", http="h11", ws="none", lifespan="on",
                                   timeout_keep_alive=30, timeout_graceful_shutdown=3))
    app_mod._quit["v"] = leave
    server.run(sockets=[port])


if __name__ == "__main__":
    main()
