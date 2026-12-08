"""A fake ELM327 on a fake serial port, for tests. No real adapter or car is ever attached.

`FakeSerial` stands in for `serial.Serial`: each command written (ending in CR) queues its reply and a `>` prompt.
`install(monkeypatch)` makes `session.open_serial` open fakes for FAKE_PORT and fail for any other port.
"""

from __future__ import annotations

import serial

from autodiag.adapter import session

FAKE_PORT = "/dev/autodiag-fake-obd"

REPLIES = {
    "ATI": ["ELM327 v1.4b"],
    "STI": ["STN2232 v5.10.3"],
    "STDI": ["OBDLink EX r1.0"],
    "ATRV": ["12.4V"],
    "0100": ["41 00 BE 3F A8 13"],
}


class FakeSerial:
    def __init__(self, replies=None) -> None:
        self.replies = dict(REPLIES if replies is None else replies)
        self.written: list[str] = []
        self._in = b""
        self._out = b""
        self.closed = False

    def reset_input_buffer(self) -> None:
        self._out = b""

    def write(self, data: bytes) -> int:
        self._in += data
        while b"\r" in self._in:
            line, self._in = self._in.split(b"\r", 1)
            c = line.decode()
            self.written.append(c)  # an empty line too: a bare CR makes a real ELM repeat its last command
            if not c:
                continue
            reply = self.replies.get(c, ["OK"])
            self._out += ("\r".join(reply) + "\r\r>").encode()
        return len(data)

    def read(self, n: int) -> bytes:
        out, self._out = self._out[:n], self._out[n:]
        return out

    def close(self) -> None:
        self.closed = True


def install(monkeypatch, replies=None) -> list[FakeSerial]:
    """Route session.open_serial to fakes. Returns the list of fakes opened, newest last."""
    opened: list[FakeSerial] = []

    def fake_open(port, baud):
        if port != FAKE_PORT:
            raise serial.SerialException(f"[Errno 2] could not open port {port}: No such file or directory")
        s = FakeSerial(replies)
        opened.append(s)
        return s

    monkeypatch.setattr(session, "open_serial", fake_open)
    monkeypatch.setattr(session, "WAKE_S", 0)
    monkeypatch.setenv("AUTODIAG_PORT", FAKE_PORT)
    return opened


class LinkFake:
    """Mixin for a scripted fake with `cmd(c, wait)`: gives it the real session's `link_cmd` and `link_request`, so
    every module-link write in a test goes through the same guard checks as on the car, then lands in `cmd`."""

    header = None
    link_cmd = session.Elm.link_cmd
    link_request = session.Elm.link_request

    def _write(self, c, wait):
        return self.cmd(c, wait=wait)
