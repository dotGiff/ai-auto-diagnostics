"""The ELM327/STN session: open the adapter, talk to it, close it. The only code that writes to the serial port.

Ported from the old repo's `obd_tool.py` (Elm, open_adapter, the reply checks). Every write goes through the guard:
`cmd` takes generic OBD-II (`guard.blocked`), `link_cmd` the adapter commands a module link may send for a profile
(`guard.link_blocked`), `link_request` a make profile's named read to the module the header points at
(`guard.module_blocked`), `probe_request` the Class 2 probe's reads (`guard.class2_probe_blocked`), and
`clear_codes` sends mode 04 only after it reads key on, engine off itself,
`guard.clear_permit` passes and a new scan of the car is saved. The session holds the port lock (`adapter/lock.py`)
from open to close.

Every command sends its first car request through `connect`: the adapter's automatic protocol search, then protocol 2
(GM Class 2) when the search finds nothing.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

import serial

from autodiag.adapter import guard
from autodiag.adapter.lock import PortLock
from autodiag.adapter.ports import find_ports, no_port_help, open_error_help
from autodiag.contract import AdapterError, GuardRefusal
from autodiag.home import replace_text
from autodiag.scan_data import ecu_messages

BAUDS = (115200, 38400, 9600, 230400, 500000, 57600)
INIT_CMDS = ("ATZ", "ATE0", "ATL0", "ATS1", "ATH0", "ATSP0")
WAKE_S = 0.2  # after the wake-up CRs, before ATI
# The first OBD request after the adapter opens can answer only `SEARCHING...` while the adapter finds the car's
# protocol. A session that needs the ECU sends 0100 with this long wait first.
SESSION_START_WAIT = 10.0
SESSION_START_REQUEST = "0100"
# The adapter's automatic search can miss a GM Class 2 (J1850 VPW) truck that answers fine once protocol 2 is set, so
# a search that ends in UNABLE TO CONNECT is followed by one try on protocol 2 (`connect`). ATSP saves the protocol as
# the adapter's own default, so automatic search is put back when that try fails and when the port closes.
AUTO_SEARCH, CLASS2_SELECT = "ATSP0", f"ATSP{guard.CLASS2_PROTOCOL}"
SELECT_WAIT = 2.0  # for the OK
CLASS2_WAIT = 3.0  # for 0100 on protocol 2: no search, so an answer or NO DATA comes in well under a second
LATE_WAIT = 5.0  # a search that outlasts its wait gets this long to say how it ended (nothing is sent)
PROTOCOL_FILE = ".protocol.json"  # in the data home: the last protocol that worked when the search didn't
SEARCH_NAME = "the adapter's automatic search"
CLASS2_NAME = "protocol 2 (GM Class 2, J1850 VPW)"
RESETS = ("ATZ", "ATWS", "ATD")  # put the adapter's header back to its default
EVERY_NODE = guard.norm(guard.class2_header(guard.CLASS2_ALL_NODES))  # 6CFEF1: the Class 2 probe's every-node header
# After a reply that never ended with the `>` prompt (a timeout), the adapter may still be answering: before the next
# command, wait this long for the prompt, then ask ATI and read to its banner (audit A-11).
DRAIN_WAIT = 1.0
SYNC_WAIT = 1.5
QUIET_WAIT = 0.3  # after a resync, no more bytes for this long, or an earlier reply is still in flight
# The poll opener (open_for_poll, audit A-4) puts the adapter back to defaults without ATZ, then re-selects the
# protocol it was on: ATD resets the header, receive filters, headers on/off and any bus switch.
POLL_DEFAULTS = ("ATE0", "ATL0", "ATS1", "ATH0")
# A wake-up ATI can come back as garbage after whatever the adapter had half-read; ask twice. (The old repo sent bare
# CRs first, but a bare CR makes an ELM repeat its last command, which could have been 04.)
WAKE_TRIES = 2
# The same two waits under a caller's deadline: stop a busy adapter at once rather than let it finish.
HURRY_DRAIN_WAIT = 0.2
HURRY_SYNC_WAIT = 0.5


def open_serial(port: str, baud: int):
    """Open the port exclusive: a second process gets "busy" instead of sharing the port (POSIX flock; Windows ports
    are always exclusive). Tests replace this with a fake adapter."""
    return serial.Serial(port, baud, timeout=0.2, exclusive=True)


class Elm:
    """One open adapter. Use as a context manager, or call close()."""

    # A caller's time limit (time.monotonic), None for none: no wait goes past it, and past it nothing is sent.
    deadline: float | None = None

    def __init__(self, s, port: str, baud: int, lock: PortLock | None = None) -> None:
        self.s, self.port, self.baud, self.lock = s, port, baud, lock
        self.header: str | None = None  # the ATSH the adapter confirmed; None = the adapter's default
        # True from the moment an every-node ATSH is written until the adapter confirms a later ATSH or a reset: the
        # header may be FE even when its OK was lost, so generic reads are refused (audit A-3).
        self.maybe_every_node = False
        # An ATSH that was written but neither confirmed nor refused: the adapter may be on this header instead.
        self.header_maybe: str | None = None
        self.sent = True  # the last command was written; False: the adapter wouldn't settle, so it was sent nothing
        self._settled = True  # the last reply ended with the prompt: nothing more is on its way
        self.trusted = True  # the last reply was read from a settled adapter, so it answers the command just sent
        # True from the moment `connect` selects protocol 2 until automatic search is confirmed back: closing the port
        # puts it back.
        self.class2 = False
        self.found = ""  # open_for_poll: the protocol the adapter was on (ATDPN)
        self.tried: tuple[str, ...] = ()  # the protocols the last failed `connect` tried, for the error text

    @property
    def out_of_time(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    def _within(self, wait: float) -> float:
        """`wait`, cut to what is left before the deadline."""
        return wait if self.deadline is None else max(0.0, min(wait, self.deadline - time.monotonic()))

    def _drop_input(self) -> None:
        """Drop what has arrived. An adapter that is gone is an OSError here too: pyserial lets termios.error out."""
        try:
            self.s.reset_input_buffer()
        except Exception as ex:
            if type(ex).__module__ != "termios":
                raise
            raise OSError(*ex.args) from ex

    def _recv(self) -> bytes:
        """What has arrived. A serial read for 256 bytes always takes its whole timeout (open_serial), so under a
        deadline only what is there, or the next byte, is asked for."""
        return self.s.read(256 if self.deadline is None else getattr(self.s, "in_waiting", 0) or 1)

    def _read(self, wait: float) -> tuple[bytes, bool]:
        """Read until the prompt or `wait` runs out -> (bytes, prompt seen)."""
        buf, end = b"", time.monotonic() + self._within(wait)
        while time.monotonic() < end:
            buf += self._recv()
            if buf.rstrip().endswith(b">"):
                return buf, True
        return buf, False

    def _sync(self) -> bool:
        """The last reply never ended with the prompt, so its late lines could land in the next read (audit A-11).
        Wait for the prompt; failing that, send one space and read to the prompt (a busy ELM327 stops on any
        character and answers STOPPED; an idle one ignores spaces), then ask ATI once (informational, in
        guard.ADAPTER_CMDS) and read up to its banner, which comes after anything late. ATI's CR never reaches a busy
        adapter, so it can't be taken as a bare CR (which repeats the last command). Either way the adapter must
        then stay quiet for QUIET_WAIT: bytes still arriving mean an earlier reply is in flight, so not settled.
        True when settled again."""
        hurry = self.deadline is not None
        if self._read(min(DRAIN_WAIT, HURRY_DRAIN_WAIT) if hurry else DRAIN_WAIT)[1] and self._quiet():
            return True
        if self.out_of_time:
            return False
        self.s.write(b" ")
        self._read(min(SYNC_WAIT, HURRY_SYNC_WAIT) if hurry else SYNC_WAIT)
        self._drop_input()
        self.s.write(b"ATI\r")
        buf, end = b"", time.monotonic() + self._within(SYNC_WAIT * WAKE_TRIES)
        while time.monotonic() < end:
            buf += self._recv()
            if _is_elm([buf.decode(errors="replace")]) and buf.rstrip().endswith(b">"):
                return self._quiet()
        return False

    def _quiet(self) -> bool:
        """True when nothing arrives for QUIET_WAIT (never when a deadline cuts that short)."""
        wait = self._within(QUIET_WAIT)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if self.s.read(256):
                return False
        return wait == QUIET_WAIT

    def _write(self, c: str, wait: float) -> list[str]:
        """Send one command and read its reply lines. Private: every caller checks the guard first. `trusted`
        afterwards: the reply ended with the prompt and nothing late from an earlier command can be in it. An
        adapter that won't settle (`_sync`) is sent nothing: the reply is [] and untrusted, and `sent` is False. The
        same past the deadline."""
        self.sent = False
        if self.out_of_time or not (self._settled or self._sync()) or self.out_of_time:
            self.trusted = False
            return []
        self._drop_input()
        self._settled = self.trusted = False  # until the read completes: an interrupt mid-read leaves it unsettled
        self.sent = True
        self.s.write((c + "\r").encode())
        buf, settled = self._read(wait)
        self._settled = self.trusted = settled
        txt = buf.decode(errors="replace").replace("\r", "\n").replace(">", "")
        return [ln.strip() for ln in txt.split("\n") if ln.strip() and ln.strip() != c]

    def _confirmed(self, c: str, reply: list[str]) -> bool:
        """Did the adapter answer `c` as having done it? ATZ / ATWS: its banner; anything else: OK. Only a trusted
        reply counts."""
        if not self.trusted:
            return False
        if guard.normalize(c) in ("ATZ", "ATWS"):
            return _is_elm(reply)
        return any(ln.strip().upper() == "OK" for ln in reply)

    def cmd(self, c: str, wait: float = 5.0) -> list[str]:
        """Send a generic OBD-II request or an informational adapter command. Anything else is refused unsent."""
        why = guard.blocked(c)
        n = guard.normalize(c)
        if why is None and (self.header == EVERY_NODE or self.maybe_every_node):
            if not n.startswith(("AT", "ST")):
                why = (
                    "the header points (or may point) at every Class 2 node (FE); only the probe's 3F goes there "
                    "until the adapter confirms a reset or another header"
                )
        if why:
            raise guard.Refused(f"Refused {c!r}: {why}. Nothing was sent.")
        reply = self._write(n, wait)
        if n in RESETS and self._confirmed(n, reply):  # an unconfirmed reset leaves what the session knew
            self.header, self.header_maybe, self.maybe_every_node = None, None, False
        return reply

    def link_cmd(self, c: str, profile: guard.MakeProfile | None, wait: float = 2.0, probe: bool = False) -> list[str]:
        """Send one module-link adapter command (header, receive filter, headers on/off, bus switch) exactly as
        given. ATSH and ATCRA may only name module IDs in `profile`. probe=True: the Class 2 probe's link, which may
        also set the every-node header (guard.probe_link_blocked)."""
        why = guard.probe_link_blocked(c, profile) if probe else guard.link_blocked(c, profile)
        if why:
            raise guard.Refused(f"Refused: {why}. Nothing was sent.")
        new = guard.norm(c.split(" ", 1)[1]) if c.startswith("ATSH ") else None
        if new == EVERY_NODE:  # before the write: a lost reply may still have set it
            self.maybe_every_node = True
        reply = None
        try:
            reply = self._write(c, wait)
        finally:  # an error or Ctrl-C while reading its answer leaves the header unsure too
            if new is not None and self.sent and not (self.trusted and reply and "?" in reply):
                self.header_maybe = new
        if new is not None and self._confirmed(c, reply):
            # Only an ATSH the adapter confirmed moves the header (7E0, or 6C28F1 on GM Class 2). One it refused or
            # never answered leaves the old header, so a failed restore off the every-node header keeps the FE
            # check in cmd() on.
            self.header, self.header_maybe = new, None
            self.maybe_every_node = new == EVERY_NODE
        return reply

    def link_request(
        self, profile: guard.MakeProfile | None, bus: str, request_id: str, request: str, wait: float = 2.0
    ) -> list[str]:
        """Send a make profile's named read to module `request_id` on `bus`. The header must already point at that
        module (link_cmd ATSH), so the read can't go anywhere else."""
        why = guard.module_blocked(profile, bus, request_id, request)
        if why is None and guard.LINK_CMDS.fullmatch(request) is None:
            why = f"request {request!r} is not written the way the module link sends it"
        if why is None and self.header != guard.module_header(profile, request_id):
            why = f"the header is {self.header or 'not set'}, not module {guard.norm(request_id)}"
        if why is None and self.maybe_every_node:
            why = "the header may still point at every Class 2 node (FE): an ATSH or reset wasn't confirmed"
        if why:
            raise guard.Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        return self._write(request, wait)

    def probe_request(
        self, profile: guard.MakeProfile | None, target: str, request: str, wait: float = 2.0
    ) -> list[str]:
        """Send one Class 2 probe read (guard.class2_probe_blocked) to `target`, a module address or FE (every node).
        The header must already point there (link_cmd ATSH 6C <target> F1)."""
        why = guard.class2_probe_blocked(profile, target, request)
        if why is None and guard.LINK_CMDS.fullmatch(request) is None:
            why = f"request {request!r} is not written the way the module link sends it"
        if why is None and self.header != guard.module_header(profile, target):
            why = f"the header is {self.header or 'not set'}, not {guard.norm(target)}"
        if why is None and self.maybe_every_node and self.header != EVERY_NODE:
            why = "the header may still point at every Class 2 node (FE): an ATSH or reset wasn't confirmed"
        if why:
            raise guard.Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        return self._write(request, wait)

    def active_request(
        self, profile: guard.MakeProfile | None, permit: guard.ActivePermit, request: str, wait: float = 1.0
    ) -> list[str]:
        """Send an active test's $AE bytes, or 20 (return to normal), to the permit's module (guard.active_permit,
        guard.active_blocked). The header must already point there (link_cmd ATSH 6C <target> F1). $AE needs that
        header confirmed. 20 also goes when the last ATSH written was the module's and only its OK was lost: handing
        control back matters more than that OK."""
        if not isinstance(permit, guard.ActivePermit):
            raise guard.Refused(f"Refused {request!r}: an active test needs its permit. Nothing was sent.")
        why = guard.active_blocked(profile, permit.target, permit.os_id, request)
        if why is None and guard.norm(request) not in (permit.request, guard.RETURN_TO_NORMAL):
            why = f"not the bytes the person confirmed ({permit.test.name})"
        if why is None and guard.LINK_CMDS.fullmatch(request) is None:
            why = f"request {request!r} is not written the way the module link sends it"
        if why is None:
            want, last = guard.module_header(profile, permit.target), self.header_maybe or self.header
            if last != want:
                why = f"the header is {last or 'not set'}, not {permit.target}"
            elif (self.header_maybe or self.header != want) and guard.norm(request) != guard.RETURN_TO_NORMAL:
                why = f"the adapter did not confirm the header for {permit.target}"
        if why is None and self.maybe_every_node:
            why = "the header may still point at every Class 2 node (FE): an ATSH or reset wasn't confirmed"
        if why:
            raise guard.Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        return self._write(request, wait)

    def car_state(self, wait: float = 3.0, left: Callable[[], float] | None = None) -> guard.CarState:
        """Speed, RPM and battery voltage now, for an active test. Needs headers on and no module header set. A
        reading that didn't come back whole is None; when several ECUs answer, the highest counts. `left()`: seconds
        until the readings must be done, so no wait runs past it."""
        if self.header not in (None, guard.norm(guard.CLASS2_DEFAULT_HEADER)) or self.maybe_every_node:
            raise guard.Refused("Refused the car's state: a module header is still set. Nothing was sent.")

        def limit() -> float:
            return wait if left is None else min(wait, max(0.1, left()))

        def obd(pid: int, size: int) -> list[int] | None:
            lines = self.cmd(f"01{pid:02X}", wait=limit())
            if not self.trusted:
                return None
            msgs = [m for ms in ecu_messages(lines).values() for m in ms]
            return max((m[2 : 2 + size] for m in msgs if m[:2] == [0x41, pid] and len(m) >= 2 + size), default=None)

        speed = obd(0x0D, 1)
        if not self.trusted:  # a lost reply rules the state out: don't wait for more
            return guard.CarState(None, None, None)
        rpm = obd(0x0C, 2)
        if not self.trusted:
            return guard.CarState(speed[0] if speed else None, None, None)
        volts = parse_volts(self.cmd("ATRV", wait=limit()))
        return guard.CarState(
            speed=speed[0] if speed else None,
            rpm=(256 * rpm[0] + rpm[1]) / 4 if rpm else None,
            volts=volts if self.trusted else None,
        )

    def clear_codes(
        self,
        confirmed: bool,
        save_scan: Callable[[Elm], object],
        wait: float = 15.0,
    ) -> tuple[guard.ClearPermit, object, list[str]]:
        """Clear codes (mode 04). In order: the owner's yes; no module header set; 0100, battery voltage and RPM
        read in this session and checked with guard.clear_permit; `save_scan(self)` saves a new scan of the car
        (what it returns, e.g. its paths, must be truthy); the readings again, right before 04 (the scan takes
        time); then 04, headers on. A scan that raises or returns nothing
        is refused (`clear_scan_not_saved`; a GuardRefusal from save_scan stands as raised) and 04 is never sent;
        Ctrl-C is not caught. Returns the permit (with
        the readings), what save_scan returned and the 04 reply."""
        guard.clear_precheck(confirmed)  # the yes, before any read
        self._clear_header_check()
        self._engine_off(confirmed)  # refuse before a scan is saved
        try:
            saved = save_scan(self)
        except GuardRefusal:  # the save step's own refusal (e.g. codes unknown) stands as it is; no 04
            raise
        except Exception as ex:  # noqa: BLE001  (any failure to save means no 04)
            raise guard.clear_scan_not_saved(str(ex) or type(ex).__name__) from ex
        if not saved:
            raise guard.clear_scan_not_saved("the ECU stopped answering during the scan")
        self._clear_header_check()
        permit = self._engine_off(confirmed)
        self.cmd("ATH1")  # the 04 reply per ECU, as the old clear read it; headers stay on for the caller's check
        return permit, saved, self._write(guard.CLEAR_REQUEST, wait)

    def _clear_header_check(self) -> None:
        if self.header is not None or self.maybe_every_node:  # 04 would reach one module (or every node), not the car
            raise GuardRefusal(
                "clear_header_set",
                f"This session still addresses module {self.header or 'FE (every node, maybe)'}, so a clear would "
                "not go to the engine ECU.",
                "Run clear in a fresh session (`autodiag clear` opens its own).",
            )

    def _engine_off(self, confirmed: bool) -> guard.ClearPermit:
        """Read key on, battery voltage and RPM now and check them (guard.clear_permit)."""
        self.cmd("ATH0")  # readings parse without headers
        ecu = bool(hexbytes(connect(self)))
        volts = parse_volts(self.cmd("ATRV"))
        rpm_b = hexbytes(self.cmd("010C", wait=3))
        rpm = (256 * rpm_b[2] + rpm_b[3]) / 4 if len(rpm_b) >= 4 and rpm_b[:2] == [0x41, 0x0C] else None
        try:
            return guard.clear_permit(confirmed, ecu, rpm, volts)
        except GuardRefusal as ex:
            if ex.error == "clear_no_ecu":  # the guard's refusal, saying what was tried
                raise GuardRefusal(ex.error, *no_ecu_text(self)) from None
            raise

    def more(self, wait: float = 1.0) -> list[str]:
        """Reply lines still arriving after cmd() returned (a module's late answer after 7F xx 78); [] if none."""
        buf, end = b"", time.monotonic() + self._within(wait)
        while time.monotonic() < end:
            buf += self._recv()
            if buf.rstrip().endswith(b">"):
                self._settled = True
                break
        else:
            if buf:  # late lines without their prompt: more may still come, so the next request syncs first
                self._settled = False
        txt = buf.decode(errors="replace").replace("\r", "\n").replace(">", "")
        return [ln.strip() for ln in txt.split("\n") if ln.strip()]

    def start_session(self) -> list[str]:
        """Ask 0100 with a long wait, so the adapter's protocol search finishes before the first real request."""
        return connect(self)

    def _close_port(self) -> None:
        """Close the port, first putting automatic search back if this session selected protocol 2. A Ctrl-C while that
        runs gets one more try, then goes on once the port is closed."""
        try:
            if self.class2:
                try:
                    auto_search(self)
                except KeyboardInterrupt:
                    auto_search(self)
                    raise
        except Exception:  # noqa: BLE001  (the device is already gone; the next session sends ATSP0 itself)
            pass
        finally:
            try:
                self.s.close()
            except Exception:  # noqa: BLE001  (the device is already gone)
                pass

    def close(self) -> None:
        try:
            self._close_port()
        finally:
            if self.lock is not None:
                self.lock.release()

    def __enter__(self) -> Elm:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def connect(
    e: Elm,
    request: str = SESSION_START_REQUEST,
    wait: float = SESSION_START_WAIT,
    vehicle_dir: Path | None = None,
    send: Callable[[str, float], list[str]] | None = None,
    tries: int = 2,
    class2_first: bool | None = None,
) -> list[str]:
    """Send a session's first car request and return its reply: the one place that deals with the adapter not finding
    the car's protocol.

    The request goes out on automatic search, as it always did; when that answers, nothing else is sent. Only when the
    search ends in UNABLE TO CONNECT is protocol 2 selected and 0100 asked once more. If that answers, the session
    stays on protocol 2, and the data home remembers it for this adapter (`hint_folder`). If not, automatic search
    is put back and the search's own reply is returned, so the caller sees key off as before.

    A remembered protocol 2 is tried first; when it doesn't answer, the search runs as usual, and a search that finds
    the car forgets the remembered value. `send(request, wait)`: how to ask the car (default e.cmd).
    `tries=1`: ask once at most, on protocol 2 when it is remembered or set and on the search otherwise.
    `class2_first`: which to start with, instead of what is remembered. `vehicle_dir` is ignored: the hint belongs to
    the adapter, not to a car."""
    home = hint_folder(e)
    read_late = send is None and hasattr(e, "more")  # a caller's own `send` does its own late reading
    send = send or (lambda n, w: e.cmd(n, wait=w))
    on_class2 = getattr(e, "class2", False)
    if on_class2 and request != SESSION_START_REQUEST:
        return send(request, wait)
    e.tried = (SEARCH_NAME,)
    if class2_first is None:
        class2_first = remembered_protocol(home) == guard.CLASS2_PROTOCOL
    first = on_class2 or class2_first
    if first:
        r = _try_class2(e, send, selected=on_class2)
        if r is not None:
            e.tried = (CLASS2_NAME,)
            remember_protocol(home)
            return r if request == SESSION_START_REQUEST else send(request, wait)
        if tries < 2:
            e.tried = (CLASS2_NAME,)
            return []
        e.tried = (CLASS2_NAME, SEARCH_NAME)
    r = send(request, wait)
    if read_late and searching_only(r):  # the search is still running: hear how it ends
        r = r + e.more(wait=LATE_WAIT)
    if first or tries < 2 or not any("UNABLE TO CONNECT" in ln.upper() for ln in r):
        if (first or remembered_protocol(home)) and hexbytes(r):
            forget_protocol(home)
        return r
    e.tried = (SEARCH_NAME, CLASS2_NAME)
    answer = _try_class2(e, send)
    if answer is None:
        return r
    remember_protocol(home)
    return answer if request == SESSION_START_REQUEST else send(request, wait)


def _try_class2(e: Elm, send: Callable[[str, float], list[str]], selected: bool = False) -> list[str] | None:
    """Ask 0100 on protocol 2 -> the reply when a computer answered it. Else None, with automatic search put back."""
    e.class2 = True  # before the write: a lost OK may still have set it
    if selected or _ok(e.cmd(CLASS2_SELECT, wait=SELECT_WAIT)):
        r = send(SESSION_START_REQUEST, CLASS2_WAIT)
        if re.search(r"41\s?00", " ".join(r)):
            return r
    auto_search(e)
    return None


def auto_search(e: Elm) -> None:
    """Put the adapter back on automatic search. Unless it says OK, `class2` stays set, so closing tries again."""
    if _ok(e.cmd(AUTO_SEARCH, wait=SELECT_WAIT)):
        e.class2 = False


def _ok(reply: list[str]) -> bool:
    return any(ln.strip().upper() == "OK" for ln in reply)


def tried_text(e: Elm) -> str:
    """The protocols the last `connect` tried, in order."""
    return ", then ".join(getattr(e, "tried", ()) or (SEARCH_NAME,))


def no_ecu_text(e: Elm) -> tuple[str, str]:
    """(cause, fix) for a first request nothing answered: what `connect` tried, and what can cause it."""
    return (
        f"The engine computer did not answer 0100. Tried: {tried_text(e)}.",
        "Turn the key fully to ON (engine off is fine) and push the adapter all the way into the OBD port, then retry. "
        "If the key is on, the adapter's search may have missed the car: unplug the adapter, plug it back in and "
        "retry.",
    )


# ----------------------------------------------------------------------------- the remembered protocol
# Only a hint about which protocol to try first, one for the adapter: it is plugged into one car at a time, and which
# car isn't known yet when the first request goes out. A missing, damaged or wrong file means the search runs as usual,
# and a folder that can't be written to never stops a session.
def hint_folder(e: Elm) -> Path | None:
    """Where this session's hint is kept: the data home, where its port lock is. None for a session with no lock."""
    lock = getattr(e, "lock", None)
    return Path(lock.path).parent if lock is not None else None


def remembered_protocol(home: Path | None) -> str | None:
    """The last protocol that worked when the search didn't. Only protocol 2 is ever remembered."""
    if home is None:
        return None
    try:
        saved = json.loads((Path(home) / PROTOCOL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    protocol = saved.get("protocol") if isinstance(saved, dict) else None
    return protocol if protocol == guard.CLASS2_PROTOCOL else None


def remember_protocol(home: Path | None) -> None:
    """Save protocol 2, after a car answered on it."""
    if home is None or remembered_protocol(home):
        return
    try:
        replace_text(Path(home) / PROTOCOL_FILE, json.dumps({"protocol": guard.CLASS2_PROTOCOL}) + "\n")
    except OSError:
        pass


def forget_protocol(home: Path | None) -> None:
    """Drop a remembered protocol the car no longer answers on."""
    if home is None:
        return
    try:
        (Path(home) / PROTOCOL_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def open_adapter(setting: str, lock_path: Path, start_ecu: bool = False) -> Elm:
    """Take the port lock, find the adapter and initialise it. Raises AdapterError with the fix if there is no port,
    the port won't open, another process holds the adapter, or nothing answers ATI. `start_ecu`: also send 0100
    with the long session-start wait."""
    ports = find_ports(setting)
    if not ports:
        raise AdapterError("no_port", "No OBD adapter port found.", no_port_help())
    lock = PortLock(lock_path).acquire()
    e = None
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
                    time.sleep(WAKE_S)
                    if any(_is_elm(_wake(e)) for _ in range(WAKE_TRIES)):
                        for c in INIT_CMDS:
                            _setup_step(e, c)
                        if start_ecu:
                            e.start_session()
                        return e
                except (OSError, serial.SerialException):  # unplugged / re-enumerated mid-probe
                    e._close_port()
                    e = None
                    break
                e._close_port()
                e = None
        if errors:
            cause, fix, can_wait = open_error_help(*errors[0])
            err = AdapterError("port_unavailable", cause, fix)
            err.can_wait = can_wait
            raise err
        raise AdapterError(
            "no_answer",
            f"Port(s) {', '.join(ports)} opened but nothing answered ATI at any baud rate.",
            "Check the adapter's plug is in the car's OBD port, or unplug and replug it, then retry.",
        )
    except BaseException:
        if e is not None:
            e._close_port()
        lock.release()
        raise


def _wake(e: Elm) -> list[str]:
    """One wake-up ATI while opening. A silent wrong baud rate is expected here, so no full resync before it: only a
    read that throws away a late banner from the try before."""
    if not e._settled:
        e._read(DRAIN_WAIT)
    e._settled = True
    return e.cmd("ATI", wait=1.5)


def _setup_step(e: Elm, c: str, wait: float = 3) -> list[str]:
    """Send one setup command; AdapterError naming the step unless the adapter confirms it (audit A-7)."""
    r = e.cmd(c, wait=wait)
    if not e._confirmed(c, r):
        got = " | ".join(r) if r else "no reply"
        raise AdapterError(
            "adapter_setup_failed",
            f"The adapter on {e.port} didn't accept {c} during setup (expected "
            f"{'its banner' if c in ('ATZ', 'ATWS') else 'OK'}, got {got}).",
            "Unplug the adapter, plug it back in and rerun. If the same step fails again, this adapter doesn't "
            "support it: use an ELM327 v1.4 or newer, or an OBDLink.",
        )
    return r


def known_state(e: Elm) -> None:
    """Put the adapter in the state the readers assume, keeping its protocol (audit A-4): ATDPN (the protocol it is
    on), ATD (defaults: header, receive filters, headers off, bus), ATE0, ATL0, ATS1, ATH0, then ATTP<n> or
    ATTPA<n> back to protocol n (1-9) when ATDPN named one (no ATTP when it named none). A step that isn't confirmed
    raises AdapterError adapter_setup_failed. An adapter found on fixed protocol 2 was left there by a session that
    never got to close: `class2` is set, so closing puts automatic search back. `found`: what ATDPN named."""
    dpn = " ".join(e.cmd("ATDPN", wait=1.5)).strip().upper()
    e.found = dpn if e.trusted else ""
    e.class2 = e.found == guard.CLASS2_PROTOCOL
    steps = ["ATD", *POLL_DEFAULTS]
    if e.trusted and re.fullmatch(r"A?[1-9]", dpn):
        steps.append(f"ATTP{dpn}")
    for c in steps:
        _setup_step(e, c, wait=1.5)


def open_for_poll(setting: str, lock_path: Path | None = None, prefer_baud: int | None = None) -> Elm | None:
    """Open the adapter for one short poll (the key-on watcher): the adapter lock, then the first port (exclusive), ATI,
    then the known state (`known_state`: ATD and the display settings, protocol re-selected, no ATZ, so the protocol
    the logger found stays). None if there is no port or nothing answers. An adapter that doesn't confirm the known
    state (a killed module link may have left a module or every-node header) raises AdapterError adapter_setup_failed. A
    held lock raises AdapterError port_busy; a port that won't open raises its OSError. The lock is held until close().
    `prefer_baud`: try this rate first (the one that answered last time)."""
    ports = find_ports(setting)
    if not ports:
        return None
    lock = PortLock(lock_path).acquire() if lock_path else None
    port = ports[0]
    try:
        for baud in ([prefer_baud] if prefer_baud else []) + [b for b in BAUDS if b != prefer_baud]:
            s = open_serial(port, baud)  # busy: SerialException (an OSError), released below
            e = Elm(s, port, baud, lock)
            try:
                if _is_elm(e.cmd("ATI", wait=1.5)):
                    known_state(e)
                    return e
            except AdapterError:  # it answered but won't confirm a known state: no poll this time
                e._close_port()
                raise
            except OSError:
                e.close()
                return None
            e._close_port()
    except BaseException:
        if lock is not None:
            lock.release()
        raise
    if lock is not None:
        lock.release()
    return None


WAIT_SAYS = {
    "no_port": "Waiting for the OBD adapter to be plugged in...",
    "no_answer": "The adapter's port is there but the adapter doesn't answer (its plug isn't in the car yet?); "
    "waiting...",
    "adapter_setup_failed": "The adapter answered but didn't accept its setup (still powering up?); waiting...",
}


def wait_for_adapter(setting: str, lock_path: Path, limit: float, poll: float = 2.0, opener=None) -> Elm:
    """open_adapter, retried for up to `limit` seconds: waits for the port to appear AND the adapter to answer (with
    the laptop's USB in first, the port exists while the adapter has no power until its plug goes into the car).
    A busy port or adapter lock is said once and waited out; a port this user may not open (permission denied)
    stops now, since waiting won't fix it. An adapter unplugged mid-probe just means keep waiting.
    opener(): open once (default open_adapter(setting, lock_path))."""
    opener = opener or (lambda: open_adapter(setting, lock_path))
    end = time.time() + limit
    said: set[str] = set()
    while True:
        try:
            return opener()
        except AdapterError as ex:
            if ex.error == "port_unavailable" and not getattr(ex, "can_wait", True):
                raise
            if ex.error not in WAIT_SAYS and ex.error not in ("port_unavailable", "port_busy"):
                raise
            if ex.error not in said:
                print(WAIT_SAYS.get(ex.error) or f"{ex.cause} {ex.fix} Waiting...", flush=True)
                said.add(ex.error)
            last = ex
        except (OSError, serial.SerialException) as ex:  # unplugged mid-probe
            last = AdapterError("port_unavailable", f"The adapter went away while opening it ({ex}).", "Replug it.")
        if time.time() >= end:
            raise AdapterError(
                "adapter_wait_timeout",
                f"No working adapter within {limit:.0f} s (last: {last.cause})",
                last.fix,
            )
        time.sleep(poll)


def _is_elm(reply: list[str]) -> bool:
    return any("ELM" in ln or "STN" in ln for ln in reply)


def hexbytes(lines: list[str]) -> list[int]:
    """Join ELM reply lines into a list of bytes, skipping status text. (Old repo's obd_tool.hexbytes.)"""
    out: list[int] = []
    for ln in lines:
        if any(w in ln for w in ("SEARCHING", "NO DATA", "ERROR", "STOPPED", "UNABLE", "?")):
            continue
        ln = ln.split(":", 1)[-1] if ":" in ln and len(ln.split(":")[0]) <= 2 else ln
        try:
            out += [int(x, 16) for x in ln.split()]
        except ValueError:
            pass
    return out


def parse_volts(lines: list[str]) -> float | None:
    """`12.4V` -> 12.4. (Old repo's obd_tool.parse_volts.)"""
    for ln in lines:
        try:
            return float(ln.upper().rstrip("V"))
        except ValueError:
            continue
    return None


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
