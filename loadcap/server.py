"""The coordinator process: `loadcap serve` (or `python -m loadcap.server`).

Binds 127.0.0.1 only, on LOADCAP_PORT (default 7777), and keeps its state in LOADCAP_HOME (default
~/.loadcap). Normally started by the launchd agent / systemd user unit that `loadcap install` writes,
or on demand by `loadcap run` and `loadcap start`.
"""
import logging
import os


def main():
    import uvicorn

    from loadcap.core import LOG_DIR, PORT, RUN_DIR, check_instance

    check_instance()
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(RUN_DIR, exist_ok=True)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("loadcap").setLevel(logging.INFO)

    import loadcap.app as app_mod
    app_mod.init()

    class Server(uvicorn.Server):
        """SIGTERM / SIGINT: the app hears of it first (its SSE streams end and the fan limit lets go of
        everything, see app.request_shutdown), then uvicorn shuts down as usual."""

        def handle_exit(self, sig, frame):
            try:
                app_mod.request_shutdown()
            finally:
                uvicorn.Server.handle_exit(self, sig, frame)

    # timeout_graceful_shutdown=3: whatever is still open 3 s after the signal is cancelled, so the process
    # always exits (it used to wait for a connected dashboard for good, with its port already closed)
    Server(uvicorn.Config(app_mod.app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False,
                          loop="asyncio", http="h11", ws="none", lifespan="on", timeout_keep_alive=30,
                          timeout_graceful_shutdown=3)).run()


if __name__ == "__main__":
    main()
