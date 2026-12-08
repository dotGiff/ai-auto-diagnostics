"""The ELM327/STN session: open the adapter, talk to it, close it. The only code that writes to the serial port.

Ported from the old repo's `obd_tool.py` (Elm, open_adapter, the reply checks). Every write goes through the guard:
`cmd` takes generic OBD-II (`guard.blocked`), `link_cmd` takes what a module link may send (`guard.link_blocked`;
the link checks `guard.module_blocked` for each request first), and `clear_codes` sends mode 04 only with a
`guard.ClearPermit`. The session holds the port lock (`adapter/lock.py`) from open to close.
"""

from __future__ import annotations

import time
from pathlib import Path

import serial

from autodiag.adapter import guard
from autodiag.adapter.lock import PortLock
from autodiag.adapter.ports import find_ports, no_port_help, open_error_help
from autodiag.contract import AdapterError

BAUDS = (115200, 38400, 9600, 230400, 500000, 57600)
INIT_CMDS = ("ATZ", "ATE0", "ATL0", "ATS1", "ATH0", "ATSP0")
WAKE_S = 0.2  # after the wake-up CRs, before ATI
# The first OBD request after the adapter opens can answer only `SEARCHING...` while the adapter finds the car's
# protocol. A session that needs the ECU sends 0100 with this long wait first.
SESSION_START_WAIT = 10.0
SESSION_START_REQUEST = "0100"


def open_serial(port: str, baud: int):
    """Open the port exclusive: a second process gets "busy" instead of sharing the port (POSIX flock; Windows ports
    are always exclusive). Tests replace this with a fake adapter."""
    return serial.Serial(port, baud, timeout=0.2, exclusive=True)


class Elm:
    """One open adapter. Use as a context manager, or call close()."""

    def __init__(self, s, port: str, baud: int, lock: PortLock | None = None) -> None:
        self.s, self.port, self.baud, self.lock = s, port, baud, lock

    def _write(self, c: str, wait: float) -> list[str]:
        """Send one command and read its reply lines. Private: every caller checks the guard first."""
        self.s.reset_input_buffer()
        self.s.write((c + "\r").encode())
        buf, end = b"", time.time() + wait
        while time.time() < end:
            buf += self.s.read(256)
            if buf.rstrip().endswith(b">"):
                break
        txt = buf.decode(errors="replace").replace("\r", "\n").replace(">", "")
        return [ln.strip() for ln in txt.split("\n") if ln.strip() and ln.strip() != c]

    def cmd(self, c: str, wait: float = 5.0) -> list[str]:
        """Send a generic OBD-II request or an informational adapter command. Anything else is refused unsent."""
        why = guard.blocked(c)
        if why:
            raise guard.Refused(f"Refused {c!r}: {why}. Nothing was sent.")
        return self._write(guard.normalize(c), wait)

    def link_cmd(self, c: str, wait: float = 2.0) -> list[str]:
        """Send one module-link command exactly as given (LINK_CMDS). A request must pass guard.module_blocked
        first; the link that composes it does that check."""
        why = guard.link_blocked(c)
        if why:
            raise guard.Refused(f"Refused: {why}. Nothing was sent.")
        return self._write(c, wait)

    def clear_codes(self, permit: guard.ClearPermit, wait: float = 15.0) -> list[str]:
        """Send mode 04 (clear codes). Only with a permit from guard.clear_permit."""
        if not isinstance(permit, guard.ClearPermit) or not permit.valid():
            raise guard.Refused(
                "Refused mode 04: no clear permit. Nothing was sent.",
                "Clear codes only through the clear command, which runs its checks first.",
            )
        return self._write(guard.CLEAR_REQUEST, wait)

    def more(self, wait: float = 1.0) -> list[str]:
        """Reply lines still arriving after cmd() returned (a module's late answer after 7F xx 78); [] if none."""
        buf, end = b"", time.time() + wait
        while time.time() < end:
            buf += self.s.read(256)
            if buf.rstrip().endswith(b">"):
                break
        txt = buf.decode(errors="replace").replace("\r", "\n").replace(">", "")
        return [ln.strip() for ln in txt.split("\n") if ln.strip()]

    def start_session(self) -> list[str]:
        """Ask 0100 with a long wait, so the adapter's protocol search finishes before the first real request."""
        return self.cmd(SESSION_START_REQUEST, wait=SESSION_START_WAIT)

    def _close_port(self) -> None:
        try:
            self.s.close()
        except Exception:  # noqa: BLE001  (the device is already gone)
            pass

    def close(self) -> None:
        self._close_port()
        if self.lock is not None:
            self.lock.release()

    def __enter__(self) -> Elm:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_adapter(setting: str, lock_path: Path, start_ecu: bool = False) -> Elm:
    """Take the port lock, find the adapter and initialise it. Raises AdapterError with the fix if there is no port,
    the port won't open, another process holds the adapter, or nothing answers ATI. `start_ecu`: also send 0100
    with the long session-start wait."""
    ports = find_ports(setting)
    if not ports:
        raise AdapterError("no_port", "No OBD adapter port found.", no_port_help())
    lock = PortLock(lock_path).acquire()
    try:
        errors: list[tuple[str, Exception]] = []
        for port in ports:
            for baud in BAUDS:
                try:
                    s = open_serial(port, baud)
                except (OSError, serial.SerialException) as ex:
                    errors.append((port, ex))
                    break
                e = Elm(s, port, baud, lock)
                try:
                    s.write(b"\r\r")
                    time.sleep(WAKE_S)
                    r = e.cmd("ATI", wait=1.5)
                    if any("ELM" in ln or "STN" in ln for ln in r):
                        for c in INIT_CMDS:
                            e.cmd(c, wait=3)
                        if start_ecu:
                            e.start_session()
                        return e
                except (OSError, serial.SerialException):  # unplugged / re-enumerated mid-probe
                    e._close_port()
                    break
                e._close_port()
        if errors:
            cause, fix, _ = open_error_help(*errors[0])
            raise AdapterError("port_unavailable", cause, fix)
        raise AdapterError(
            "no_answer",
            f"Port(s) {', '.join(ports)} opened but nothing answered ATI at any baud rate.",
            "Check the adapter's plug is in the car's OBD port, or unplug and replug it, then retry.",
        )
    except BaseException:
        lock.release()
        raise


# ------------------------------------------------------------------------------------------- reply checks
def key_off_reply(lines: list[str] | None) -> bool:
    """True when the adapter says no ECU answered at all: CAN `UNABLE TO CONNECT`, or a non-CAN `BUS INIT: ...ERROR`
    (key off, or no ECU on the port). NO DATA is not key off: an ECU answered the bus but not that PID."""
    for ln in lines or []:
        u = ln.upper()
        if "UNABLE TO CONNECT" in u or ("BUS INIT" in u and "ERROR" in u):
            return True
    return False


def searching_only(lines: list[str] | None) -> bool:
    """True when the reply is non-empty and every line is `SEARCHING...`: the protocol search outlasted the wait,
    so the answer (data or UNABLE TO CONNECT) is still coming and the adapter is busy."""
    return bool(lines) and all("SEARCHING" in ln.upper() for ln in lines)


def no_reply(lines: list[str] | None) -> bool:
    """True when the reply carries nothing: empty, or only SEARCHING... / STOPPED lines (STOPPED = the adapter cut
    the request short). Never data, never key off by itself."""
    return all(("SEARCHING" in ln.upper() or ln.strip().upper() == "STOPPED") for ln in lines or [])


def ask(e: Elm, n: str, wait: float = 10) -> list[str]:
    """Send one request; a reply with nothing in it (no_reply: SEARCHING... only, STOPPED, empty) gets its late
    lines read (Elm.more), and if there are still none the request is asked once more, so a late UNABLE TO CONNECT
    isn't lost and the next request never goes to a busy adapter."""
    r = e.cmd(n, wait=wait)
    if no_reply(r):
        r = r + e.more(wait=wait)
        if no_reply(r):
            r = e.cmd(n, wait=wait)
    return r
