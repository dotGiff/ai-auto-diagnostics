"""A fake car behind a fake ELM327, at the byte level: each ECU's answer to each OBD request, framed the way an
ELM327 prints it (headers on or off, CAN 11-bit with ISO-TP, CAN 29-bit, or ISO 9141-2 one message per line).

Unlike tests/fake_adapter.py (fixed reply lines), this answers with the framing the adapter's current state asks for,
so the same car can be read by `autodiag scan` (which turns headers on and off) and replayed for the golden
fixtures in tests/fixtures/obd_decode. Every command written is checked with `guard.blocked` first: a test fails
loudly if anything sends a command the read-only guard would refuse. No real adapter or car is ever attached.

A car is a dict:
  {"protocol": "6" | "7" | "3",            # ATDPN: 6 CAN 11/500, 7 CAN 29/500, 3 ISO 9141-2
   "volts": "12.6V",
   "replies": {"0101": {"7E8": "41 01 83 07 65 04"}, "0102": "NO DATA", ...}}
A reply is a status string ("NO DATA") or {ecu address: payload hex, or a list of payload hex for an ECU that
answers with several messages (non-CAN mode 03 / 09)}. CAN 11-bit ECUs are named by reply ID ("7E8"); CAN 29-bit
and ISO 9141-2 ECUs by their source address ("10"). Anything not listed answers NO DATA.
"""

from __future__ import annotations

from autodiag.adapter import guard

PROTOCOL_NAMES = {
    "6": "ISO 15765-4 (CAN 11/500)",
    "7": "ISO 15765-4 (CAN 29/500)",
    "3": "ISO 9141-2",
}
ADAPTER_REPLIES = {"ATI": "ELM327 v1.5", "ATZ": "ELM327 v1.5", "STI": "?", "STDI": "?"}


def hx(bs):
    return " ".join(f"{b:02X}" for b in bs)


def _bytes(text):
    return [int(t, 16) for t in text.split()]


def _iso_tp(payload):
    """ISO-TP frames (PCI byte first) for one CAN message."""
    if len(payload) <= 7:
        return [[len(payload)] + payload]
    frames = [[0x10 | (len(payload) >> 8), len(payload) & 0xFF] + payload[:6]]
    rest, seq = payload[6:], 1
    while rest:
        frames.append([0x20 | (seq & 0xF)] + rest[:7])
        rest, seq = rest[7:], seq + 1
    return frames


def render(protocol, ecu, payload, headers):
    """Reply lines for one ECU message, as an ELM327 prints them."""
    if protocol in ("6", "7"):
        frames = _iso_tp(payload)
        if headers:
            head = ecu if protocol == "6" else f"18 DA F1 {ecu}"
            return [f"{head} {hx(f)}" for f in frames]
        if len(frames) == 1:
            return [hx(payload)]
        lines, rest, n = [f"{len(payload):03X}", f"0: {hx(payload[:6])}"], payload[6:], 1
        while rest:
            lines.append(f"{n & 0xF:X}: {hx(rest[:7])}")
            rest, n = rest[7:], n + 1
        return lines
    b = [0x48, 0x6B, int(ecu, 16)] + payload  # ISO 9141-2: header, message, sum checksum
    return [hx(b + [sum(b) & 0xFF])] if headers else [hx(payload)]


class FakeCar:
    """Serial port stand-in for `session.Elm` and for any reader that writes CR-ended commands and reads to `>`."""

    def __init__(self, car):
        self.car = car
        self.written: list[str] = []
        self._in = b""
        self._out = b""
        self.headers = False
        self.closed = False
        self.baudrate, self.timeout, self.port, self.portstr = 38400, 1, "/dev/autodiag-fake-obd", "fake"

    # -- what the car says
    def answer(self, c):
        n = guard.normalize(c)
        if n.startswith(("AT", "ST")):
            if n in ("ATH0", "ATH1", "ATZ", "ATD"):
                self.headers = n == "ATH1"
            if n == "ATRV":
                return [self.car.get("volts", "12.6V")]
            if n == "ATDPN":
                return ["A" + self.car["protocol"]]
            if n == "ATDP":
                return ["AUTO, " + PROTOCOL_NAMES[self.car["protocol"]]]
            return [ADAPTER_REPLIES.get(n, "OK")]
        reply = self.car["replies"].get(n, "NO DATA")
        if isinstance(reply, str):
            return [reply]
        lines = []
        for ecu, msgs in reply.items():
            for m in [msgs] if isinstance(msgs, str) else msgs:
                lines += render(self.car["protocol"], ecu, _bytes(m), self.headers)
        return lines

    # -- serial.Serial surface
    def write(self, data: bytes) -> int:
        self._in += bytes(data)
        while b"\r" in self._in:
            line, self._in = self._in.split(b"\r", 1)
            c = line.decode().strip()
            if not c:
                continue
            why = guard.blocked(c)
            if why:
                raise AssertionError(f"fake car got {c!r}, which the guard refuses: {why}")
            self.written.append(c)
            self._out += ("\r".join(self.answer(c)) + "\r\r>").encode()
        return len(data)

    def read(self, n: int = 1) -> bytes:
        out, self._out = self._out[:n], self._out[n:]
        return out

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def reset_input_buffer(self) -> None:
        self._out = b""

    flushInput = reset_input_buffer

    def flushOutput(self) -> None:
        pass

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True
