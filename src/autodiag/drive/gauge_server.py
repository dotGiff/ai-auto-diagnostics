"""The small web server behind `autodiag serve`: two addresses, reading only, on this computer only (127.0.0.1).

GET /v1/live and GET /v1/gauges answer from a `gauges.Follower`; anything else gets `{agreement, error, cause, fix}`.
One background thread reads the log; a request only formats what it last read, so many requests or a slow phone can't
hold it up. No answer carries a time of day (Python's usual `Date` header is left out) or may be kept by anything in
between (`Cache-Control: no-store`).
"""

from __future__ import annotations

import contextlib
import errno
import json
import re
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from autodiag.contract import UsageError
from autodiag.drive.gauges import AGREEMENT, note

HOST = "127.0.0.1"
READ_EVERY_S = 0.25
READER = "autodiag-serve-reader"
PATHS = {"live": "/v1/live", "gauges": "/v1/gauges"}
FIX = "Ask for /v1/live or /v1/gauges."


class _Handler(BaseHTTPRequestHandler):
    timeout = 10  # a connection that sends nothing is dropped
    server: GaugeServer

    def version_string(self):
        return "autodiag"

    def log_message(self, format, *args):  # noqa: A002  (the base class's name)
        pass

    def _send(self, status, answer, **headers):
        body = json.dumps(answer, ensure_ascii=False, allow_nan=False).encode()
        self.close_connection = True
        if self.request_version == "HTTP/0.9":  # a request too broken to have a version still gets a status line
            self.request_version = "HTTP/1.0"
        self.send_response_only(status)  # not send_response: that adds the time of day
        self.send_header("Server", self.version_string())
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, error, cause, fix=FIX, **headers):
        self._send(status, {"agreement": AGREEMENT, "error": error, "cause": cause, "fix": fix}, **headers)

    def send_error(self, code, message=None, explain=None):
        """The base class's own refusals (a method with no do_*, a request it can't parse), in our shape."""
        if code == 501:
            self._error(405, "not_a_get", "This server only answers GET requests.", Allow="GET")
        else:
            self._error(400, "bad_request", "That request can't be read.")
        self._drain()

    def _drain(self):
        """Read and drop the rest of the request, 2 s at most. Closing with some of it unread would reset the
        connection, and the other side could lose the answer."""
        self.wfile.flush()
        until = time.monotonic() + 2
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_WR)
            while (left := until - time.monotonic()) > 0:
                self.connection.settimeout(left)
                if not self.connection.recv(65536):
                    return

    def do_GET(self):  # noqa: N802  (the base class's name)
        if self.server.muted():
            self.close_connection = True
            return
        path = self.path.partition("?")[0]
        try:
            if path == PATHS["live"]:
                answer = self.server.follower.live()
            elif path == PATHS["gauges"]:
                answer = self.server.follower.gauge_list()
            else:
                where = path if re.fullmatch(r"[\w/.-]{1,60}", path, re.ASCII) else "that address"
                self._error(404, "not_found", f"There is nothing at {where}.")
                return
        except Exception as ex:  # noqa: BLE001  the app gets a plain fault, never the exception's text
            note(f"Couldn't answer {path}: {type(ex).__name__}: {ex}")
            self._error(
                500,
                "server_fault",
                "The server hit a problem it didn't expect.",
                "Ask again. If it keeps happening, restart `autodiag serve`.",
            )
            return
        self._send(200, answer)


class GaugeServer(ThreadingHTTPServer):
    """Bound to 127.0.0.1:`port` (0: any free port) once made. muted: while it returns True, requests get no answer (the
    demo's "the phone can't reach it")."""

    daemon_threads = True
    request_queue_size = 64  # Python's 5 refuses a few phones asking in the same instant

    def __init__(self, port, follower, muted=lambda: False):
        self.follower, self.muted = follower, muted
        try:
            super().__init__((HOST, port), _Handler)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                cause = f"Port {port} is already in use, maybe by another `autodiag serve`."
            elif exc.errno in (errno.EACCES, errno.EPERM):
                cause = f"This user may not use port {port}."
            else:
                raise
            raise UsageError(
                "port_taken",
                cause,
                "Stop the other program, or pick another port: `autodiag serve --port 8788`, or `port` under [serve] "
                "in config.toml.",
            ) from exc

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # not HTTPServer's: it looks this computer's name up on the network
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        ex = sys.exc_info()[1]
        if not isinstance(ex, (ConnectionError, TimeoutError)):  # a phone that hung up is routine
            note(f"Request failed: {type(ex).__name__}: {ex}")

    @property
    def address(self):
        return f"http://{HOST}:{self.server_port}"


@contextlib.contextmanager
def reading(step):
    """Call `step()` now, then every READ_EVERY_S in the background until the block ends."""
    stop = threading.Event()

    def loop():
        while not stop.wait(READ_EVERY_S):
            try:
                step()
            except Exception as ex:  # noqa: BLE001  without this thread the server would repeat its last answer for good
                note(f"Reading failed: {type(ex).__name__}: {ex}")

    step()
    thread = threading.Thread(target=loop, name=READER, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(5)
