"""With a proxy in the environment, the coordinator on this machine is asked directly, and other hosts are
still asked through the proxy."""
import http.server
import json
import os
import socket
import subprocess
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ASK = """
import json, sys
from loadcap import cli, client, service
local, remote = sys.argv[1:]
out = {"healthy": service.healthy(base=local), "cli": cli.api("GET", "/state")}
with service.urlopen(remote + "/x", timeout=5) as r:
    out["remote"] = json.loads(r.read())
for name in ("client", "client_urllib"):
    out[name] = [client._http("GET", local + "/state"), client._http("POST", remote + "/x", {})]
    client._rq = None           # the second time without `requests`
print(json.dumps(out))
"""


def _serve(answer):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = b"ok" if self.path == "/health" else json.dumps({"from": answer}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_POST = do_GET

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def test_only_requests_to_other_hosts_use_the_proxy(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "getfqdn", lambda name="": name)     # (HTTPServer asks for it: 35 s on a Mac CI runner)
    coordinator, url = _serve("coordinator")
    proxy, proxy_url = _serve("proxy")
    try:
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "https_proxy")}
        env.update(http_proxy=proxy_url, all_proxy=proxy_url, LOADCAP_URL=url, LOADCAP_HOME=str(tmp_path))
        p = subprocess.run([sys.executable, "-c", ASK, url, "http://relay.invalid"], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        here, there = {"from": "coordinator"}, {"from": "proxy"}
        assert json.loads(p.stdout) == {"healthy": True, "cli": here, "remote": there,
                                        "client": [here, there], "client_urllib": [here, there]}
    finally:
        for srv in (coordinator, proxy):
            srv.shutdown()
            srv.server_close()
