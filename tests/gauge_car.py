"""A made-up car's growing drive log and a gauge server to ask, for the `autodiag serve` tests.

Nothing here comes from a real car, and nothing waits: `Clock` is moved by hand.
"""

from __future__ import annotations

import contextlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from autodiag import home
from autodiag.drive import control, gauge_server, gauges

COLS = ("rpm", "speed_kph", "coolant_C", "iat_C", "module_V")


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def tick(self, s):
        self.now += s


class Drive:
    """One car's folder with a logger that "runs" (`.drive.json`) and a log written row by row. old=True: its state is
    where autodiag 0.6 kept it, in the car's logs/."""

    def __init__(
        self, h, name="2015-example-wagon", cols=COLS, marks=True, listing=False, log="2026-01-02_a.csv", old=False
    ):
        root = home.listings_dir(h) if listing else home.vehicles_dir(h)
        self.vdir, self.cols, self.marks = root / name, cols, marks
        self.state_file = control.old_path(self.vdir) if old else control.state_path(h)
        self.logs = self.vdir / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.log = self.logs / log
        self.state({"log": str(self.log), "log_pid": 1, "test_running": True})

    def state(self, st):
        self.state_file.write_text(st if isinstance(st, str) else json.dumps(st), encoding="utf-8")

    def stop(self):
        self.state({"log": str(self.log), "log_pid": 1, "test_running": False})

    def header(self):
        cols = ["t_s", "wall", *self.cols, *(["read"] if self.marks else [])]
        self.log.write_bytes((",".join(cols) + "\r\n").encode())

    def row(self, t, read=None, **vals):
        """`vals`: the cells. `read`: the columns really read (default: every cell given)."""
        if not self.log.exists():
            self.header()
        read = vals if read is None else read
        cells = [f"{t:.2f}", "08:00:00", *(str(vals.get(c, "")) for c in self.cols)]
        if self.marks:
            cells.append(f"x{sum(1 << i for i, c in enumerate(self.cols) if c in read):x}")
        self.raw(",".join(cells) + "\r\n")

    def raw(self, text):
        with open(self.log, "ab") as f:
            f.write(text.encode())


def follower(h, clock, wall=None, **kw):
    """A Follower whose "is it running" is the test's own flag, never a real process."""
    return gauges.Follower(h, clock=clock, wall=wall or clock, running=lambda st: bool(st.get("test_running")), **kw)


class Asker:
    def __init__(self, server):
        self.server = server

    def raw(self, path, method="GET"):
        """(status, headers, body bytes)."""
        req = urllib.request.Request(self.server.address + path, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as ex:
            with ex:
                return ex.code, dict(ex.headers), ex.read()

    def __call__(self, path):
        status, _, body = self.raw(path)
        assert status == 200, body
        return json.loads(body)


@contextlib.contextmanager
def serving(f, **kw):
    """The real server on a free port, stopped at the end. The test moves the clock and calls `f.tick()`."""
    server = gauge_server.GaugeServer(0, f, **kw)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield Asker(server)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()


def snapshot(folder: Path):
    """Every file and folder under `folder` with its size and change time."""
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(folder.rglob("*"))}
