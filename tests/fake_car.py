"""A fake car behind a fake ELM327, at the byte level: each ECU's answer to each OBD request, framed the way an
ELM327 prints it (headers on or off, CAN 11-bit with ISO-TP, CAN 29-bit, or ISO 9141-2 one message per line).

Unlike tests/fake_adapter.py (fixed reply lines), this answers with the framing the adapter's current state asks for,
so the same car can be read by `autodiag scan` (which turns headers on and off) and replayed for the golden
fixtures in tests/fixtures/obd_decode. Every command written is checked with `guard.blocked` first: a test fails
loudly if anything sends a command the read-only guard would refuse. No real adapter or car is ever attached.

A car is a dict:
  {"protocol": "6" | "7" | "9" | "3" | "2",  # ATDPN: 6 CAN 11/500, 7 / 9 CAN 29/500 / 250, 3 ISO 9141-2, 2 J1850 VPW
   "volts": "12.6V",
   "replies": {"0101": {"7E8": "41 01 83 07 65 04"}, "0102": "NO DATA", ...},
   "modules": {"28": {"19D2FF00": ["59 05 65 80", "59 00 00 FF"]}}}   # GM Class 2 only, see below
A reply is a status string ("NO DATA") or {ecu address: payload hex, or a list of payload hex for an ECU that
answers with several messages (non-CAN mode 03 / 09)}. CAN 11-bit ECUs are named by reply ID ("7E8"); CAN 29-bit
and ISO 9141-2 / J1850 VPW ECUs by their source address ("10"). Anything not listed answers NO DATA.

GM Class 2 (protocol "2", ticket 38): `FakeCar(car, profile)` also answers a module link. Every link command must
pass `guard.link_blocked` for that profile and every request sent while the header points at a module
(AT SH 6C <addr> F1) must pass `guard.module_blocked`; the module answers from car["modules"][addr][request]
(a payload or a list of payloads, one frame each) as `6C F1 <addr> <payload> <crc>`. A Class 2 probe read
(`guard.class2_probe_blocked`) passes too; with the header on every node (AT SH 6C FE F1) each module in
car["all_nodes"][request] ({address: payload}) answers with its own frame.

CAN modules (ticket 13): with a profile and a "modules" key, a module link works on a CAN car too. The header picks
the module (AT SH 7E0), which answers from car["modules"][request ID][request] with ISO-TP frames from its reply ID;
AT CRA hides every other sender. On 29-bit CAN the header is AT SH DA <target> F1, the request ID 18DA<target>F1 and
AT SH DB 33 F1 goes to every ECU; an 11-bit car given a 29-bit header or filter fails the test. 7DF, ATZ,
ATWS and ATD point the header back at every ECU ("replies").
"""

from __future__ import annotations

from autodiag.adapter import guard

PROTOCOL_NAMES = {
    "6": "ISO 15765-4 (CAN 11/500)",
    "7": "ISO 15765-4 (CAN 29/500)",
    "9": "ISO 15765-4 (CAN 29/250)",
    "3": "ISO 9141-2",
    "2": "SAE J1850 VPW",
}
CAN = ("6", "7", "9")
ADAPTER_REPLIES = {"ATI": "ELM327 v1.5", "ATZ": "ELM327 v1.5", "ATWS": "ELM327 v1.5", "STI": "?", "STDI": "?"}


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
    if protocol in CAN:
        frames = _iso_tp(payload)
        if headers:
            head = ecu if protocol == "6" else f"18 DA F1 {ecu[-2:]}"
            return [f"{head} {hx(f)}" for f in frames]
        if len(frames) == 1:
            return [hx(payload)]
        lines, rest, n = [f"{len(payload):03X}", f"0: {hx(payload[:6])}"], payload[6:], 1
        while rest:
            lines.append(f"{n & 0xF:X}: {hx(rest[:7])}")
            rest, n = rest[7:], n + 1
        return lines
    if protocol == "2":  # J1850 VPW: header, message, CRC-8
        b = [0x48, 0x6B, int(ecu, 16)] + payload
        return [hx(b + [j1850_crc(b)])] if headers else [hx(payload)]
    b = [0x48, 0x6B, int(ecu, 16)] + payload  # ISO 9141-2: header, message, sum checksum
    return [hx(b + [sum(b) & 0xFF])] if headers else [hx(payload)]


def j1850_crc(bs):
    """SAE J1850 CRC-8 (polynomial 1D, initial FF, inverted): the last byte of every J1850 frame."""
    crc = 0xFF
    for b in bs:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


class FakeCar:
    """Serial port stand-in for `session.Elm` and for any reader that writes CR-ended commands and reads to `>`."""

    def __init__(self, car, profile=None):
        self.car, self.profile = car, profile
        # the module the header points at: a Class 2 address (AT SH 6C <addr> F1) or a CAN request ID, else None
        self.target = None
        self.filter = None  # CAN: the only reply ID let through (AT CRA <id>), None for all
        self.written: list[str] = []
        self._in = b""
        self._out = b""
        self.headers = False
        self.closed = False
        self.silent: set[str] = set()  # commands the adapter takes but whose reply and prompt are lost
        # CAN modules answer only when the test's car lists them (older fixtures have "replies" alone)
        self.can_modules = profile is not None and car["protocol"] in CAN and "modules" in car
        self.baudrate, self.timeout, self.port, self.portstr = 38400, 1, "/dev/autodiag-fake-obd", "fake"

    # -- what the car says
    def answer(self, c):
        n = guard.normalize(c)
        if n.startswith(("AT", "ST")):
            if n in ("ATH0", "ATH1", "ATZ", "ATWS", "ATD"):
                self.headers = n == "ATH1"
            if n in ("ATZ", "ATWS", "ATD", "ATSH686AF1"):
                self.target = self.filter = None
            elif n.startswith("ATCRA"):
                self.filter = n[5:] or None
            elif self.can_modules and n.startswith("ATSH"):
                h = n[4:]
                self.target = None if h in (guard.DEFAULT_HEADER, "DB33F1") else f"18{h}" if len(h) == 6 else h
            elif n.startswith("ATSH6C") and n.endswith("F1"):
                self.target = n[6:8]
            if n == "ATRV":
                return [self.car.get("volts", "12.6V")]
            if n == "ATDPN":
                return ["A" + self.car["protocol"]]
            if n == "ATDP":
                return ["AUTO, " + PROTOCOL_NAMES[self.car["protocol"]]]
            return [ADAPTER_REPLIES.get(n, "OK")]
        if self.target == guard.CLASS2_ALL_NODES:  # every node: each sender's answer, one frame each
            senders = self.car.get("all_nodes", {}).get(n)
            if not senders:
                return ["NO DATA"]
            lines = []
            for addr, msgs in senders.items():
                for m in [msgs] if isinstance(msgs, str) else msgs:
                    b = [0x6C, 0xF1, int(addr, 16)] + _bytes(m)
                    lines.append(hx(b + [j1850_crc(b)]) if self.headers else m)
            return lines
        if self.can_modules and self.target is not None:
            mod = next(m for m in self.profile.modules if m.request_id == self.target)
            msgs = self.car["modules"].get(self.target, {}).get(n)
            if msgs is None or self.filter not in (None, mod.response_id):
                return ["NO DATA"]
            return [
                ln
                for m in ([msgs] if isinstance(msgs, str) else msgs)
                for ln in render(self.car["protocol"], mod.response_id, _bytes(m), self.headers)
            ]
        if self.target is not None:
            msgs = self.car.get("modules", {}).get(self.target, {}).get(n)
            if msgs is None:
                return ["NO DATA"]
            lines = []
            for m in [msgs] if isinstance(msgs, str) else msgs:
                b = [0x6C, 0xF1, int(self.target, 16)] + _bytes(m)
                lines.append(hx(b + [j1850_crc(b)]) if self.headers else m)
            return lines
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
                self.written.append(c)  # a bare CR: a real ELM327 repeats its last command, so a test can see it
                continue
            why = self._refused(c)
            if why:
                raise AssertionError(f"fake car got {c!r}, which the guard refuses: {why}")
            self.written.append(c)
            reply = self.answer(c)
            if c not in self.silent:
                self._out += ("\r".join(reply) + "\r\r>").encode()
        return len(data)

    def _refused(self, c):
        """Why the guard would refuse this write, else None: generic OBD-II, or (with a profile) a module link
        command, or a named read to the module the header points at."""
        if self.profile is not None:
            if guard.LINK_CMDS.fullmatch(c) and c.startswith(("AT", "ST")):
                if guard.CLASS2_LINK_ONLY.fullmatch(c) and self.car.get("protocol") != guard.CLASS2_PROTOCOL:
                    return f"{c} is a Class 2 command, but this car is on protocol {self.car.get('protocol')}"
                if guard.CAN29_LINK_ONLY.fullmatch(c) and self.car.get("protocol") not in guard.CAN29_PROTOCOLS:
                    return f"{c} is a 29-bit CAN command, but this car is on protocol {self.car.get('protocol')}"
                return guard.probe_link_blocked(c, self.profile)  # link guard, plus the probe's every-node header
            if self.target is not None and not c.startswith(("AT", "ST")):
                bus = self.profile.default_bus().name
                why = guard.module_blocked(self.profile, bus, self.target, c)
                if why and self.profile.class2 and guard.class2_probe_blocked(self.profile, self.target, c) is None:
                    return None  # the Class 2 probe's own read (ticket 40)
                if why and self.profile.active_tests:  # an active test's own bytes (ticket 41), for this OS ID
                    os_id = self.car["modules"].get(self.target, {}).get("3C0A", "")
                    return guard.active_blocked(self.profile, self.target, hx(_bytes(os_id)[2:]), c)
                return why
        return guard.blocked(c)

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
