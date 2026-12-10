"""Stdlib HTTP wrapper for the intake routes. Binds loopback only (desk.md section 2); it makes no outbound call."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .errors import ConfigError

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def make_server(intake, host: str = "127.0.0.1", port: int = 8706) -> ThreadingHTTPServer:
    if host not in LOOPBACK:
        raise ConfigError("the intake daemon binds loopback only (the Proxy fronts it)")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "desk"

        def _go(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(n, 257)) if n else b""      # never read more than one byte past the cap
            status, out = intake.handle(self.command, self.path, dict(self.headers.items()), body)
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _go

        def log_message(self, *a):          # no request logs of symbols (R/P8 spirit)
            pass

    return ThreadingHTTPServer((host, port), H)
