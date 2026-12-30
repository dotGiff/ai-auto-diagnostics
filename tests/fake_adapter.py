"""A fake ELM327 on a fake serial port, for tests. No real adapter or car is ever attached.

`FakeSerial` stands in for `serial.Serial`: each command written (ending in CR) queues its reply and a `>` prompt.
`install(monkeypatch)` makes `session.open_serial` open fakes for FAKE_PORT and fail for any other port.

Like a real ELM327 (audit A-5), it keeps the header an ATSH set (`header`, cleared by ATZ, ATWS and ATD), answers
ATZ and ATWS with its banner, echoes commands after a reset until ATE0, and answers in order: a reply still on its
way is stopped by the next character written (STOPPED; that character is dropped). Options:
- `strict=True`: `?` for an adapter command it doesn't know, `NO DATA` for an OBD request with no scripted reply
  (the loose default answers OK to anything unknown).
- `silent={cmd, ...}`: the adapter takes the command but its reply and prompt are lost (a timeout).
- `late={cmd: seconds}`: the reply and prompt arrive that long after the command was written.
"""

from __future__ import annotations

import re
import time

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
BANNER = ["ELM327 v1.4b"]
RESETS = ("ATZ", "ATWS", "ATD")
# Adapter commands a real ELM327 / STN accepts (strict mode answers ? to any other AT or ST command).
KNOWN = re.compile(
    r"ATZ|ATWS|ATD|ATI|AT@1|ATDPN?|ATRV|ATCS|ATIGN|ATKW|ATPPS|ATBD|ATE[01]|ATL[01]|ATS[01]|ATH[01]|ATCAF[01]"
    r"|ATAT[0-2]|ATST[0-9A-F]{2}|ATSPA?[0-9A-C]|ATTPA?[0-9A-C]"
    r"|ATSH ?([0-9A-F]{3}|[0-9A-F]{2} ?[0-9A-F]{2} ?[0-9A-F]{2})"
    r"|ATCRA( ?[0-9A-F]{3})?|ATC[FM] ?[0-9A-F]{3}|ATSR ?[0-9A-F]{2}|ATAR|ATAL|ATNL"
    r"|STI|STDI|STSN|STMFR|STDICPO|STP ?[0-9A-F]{2}|STPR"
)


def _can_frames(reply: str, header: str = "7E8") -> list[str]:
    """One ECU message as an ELM327 prints it with ATH1 on CAN 11-bit: a single frame up to 7 bytes, else an ISO-TP
    first frame (10 LL) and consecutive frames (21, 22 ...)."""
    b = reply.split()
    if len(b) <= 7:
        return [f"{header} {len(b):02X} {reply}"]
    lines = [f"{header} 10 {len(b):02X} " + " ".join(b[:6])]
    rest, seq = b[6:], 1
    while rest:
        lines.append(f"{header} {0x20 | (seq & 0xF):02X} " + " ".join(rest[:7]))
        rest, seq = rest[7:], seq + 1
    return lines


class FakeSerial:
    def __init__(self, replies=None, can_headers=False, strict=False, silent=(), late=None) -> None:
        self.replies = {"ATZ": BANNER, "ATWS": BANNER, **(REPLIES if replies is None else replies)}
        self.written: list[str] = []
        self._in = b""
        self._out = b""
        self._coming: list[tuple[float, bytes]] = []  # (arrival time, bytes) still on their way
        self.closed = False
        self.can_headers = can_headers  # with ATH1, OBD replies carry the ECU's CAN ID and length, like a CAN car
        self.headers = False
        self.header: str | None = None  # the ATSH the adapter holds (spaces removed); None = its default
        self.echo = False  # a reset turns echo back on, as on a real ELM327, until ATE0
        self.strict = strict
        self.silent = set(silent)
        self.late = dict(late or {})

    def _arrive(self) -> None:
        now = time.time()
        while self._coming and self._coming[0][0] <= now:
            self._out += self._coming.pop(0)[1]

    def reset_input_buffer(self) -> None:
        self._arrive()
        self._out = b""

    def _answer(self, c: str) -> list[str]:
        if c in self.replies:
            return self.replies[c]
        if not self.strict:
            return ["OK"]
        n = c.upper()
        if n.startswith(("AT", "ST")):
            return ["OK"] if KNOWN.fullmatch(n) else ["?"]
        return ["NO DATA"]

    def write(self, data: bytes) -> int:
        self._arrive()
        if self._coming:  # a real ELM327 stops a busy request on any character, and that character is dropped
            self._coming = [(time.time(), b"STOPPED\r\r>")]
            data = data[1:]
        self._in += data
        while b"\r" in self._in:
            line, self._in = self._in.split(b"\r", 1)
            c = line.decode().lstrip(" ")  # a real ELM327 ignores spaces
            self.written.append(c)  # an empty line too: a bare CR makes a real ELM repeat its last command
            if not c:
                continue
            reply = self._answer(c)
            echoed = self.echo  # a real ELM327 echoes the command before it acts on it
            if c in ("ATH0", "ATH1", "ATZ", "ATD"):
                self.headers = c == "ATH1"
            if reply != ["?"]:
                n = "".join(c.split()).upper()
                if n.startswith("ATSH"):
                    self.header = n[4:]
                elif n in RESETS:
                    self.header = None
                    self.echo = True
                elif n in ("ATE0", "ATE1"):
                    self.echo = n == "ATE1"
            if echoed:
                reply = [c, *reply]
            if self.can_headers and self.headers:
                reply = [ln for r in reply for ln in (_can_frames(r) if r[:1] == "4" else [r])]
            if c in self.silent:
                continue
            out = ("\r".join(reply) + "\r\r>").encode()
            at = time.time() + self.late.get(c, 0)
            if self._coming:  # the adapter answers in order: this waits behind a reply still on its way
                at = max(at, self._coming[-1][0])
            if at > time.time() or self._coming:
                self._coming.append((at, out))
            else:
                self._out += out
        return len(data)

    def read(self, n: int) -> bytes:
        self._arrive()
        out, self._out = self._out[:n], self._out[n:]
        return out

    def close(self) -> None:
        self.closed = True


def install(monkeypatch, replies=None, can_headers=False, **opts) -> list[FakeSerial]:
    """Route session.open_serial to fakes. Returns the list of fakes opened, newest last. can_headers: ATH1 makes
    OBD replies come back as `7E8 <len> <reply>`. opts: FakeSerial's strict, silent, late."""
    opened: list[FakeSerial] = []

    def fake_open(port, baud):
        if port != FAKE_PORT:
            raise serial.SerialException(f"[Errno 2] could not open port {port}: No such file or directory")
        s = FakeSerial(replies, can_headers, **opts)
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
    maybe_every_node = False
    trusted = True
    link_cmd = session.Elm.link_cmd
    link_request = session.Elm.link_request
    _confirmed = session.Elm._confirmed

    def _write(self, c, wait):
        return self.cmd(c, wait=wait)
