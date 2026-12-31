"""The module link: talk to one module through the adapter with a make profile, and always put the adapter back.

Ported from the old make_profile.py (issue #78). The profile interface, `validate` and the allow-lists live in
`autodiag.adapter.guard`; every byte this module writes goes through `Elm.link_cmd` (adapter commands) or
`Elm.link_request` (a profile's named read), which check the guard before anything is sent.

Replies: 7F <sid> 31 = "not supported on this car", 7F <sid> 78 = busy (keep listening), silence = "no answer",
a cut-short or mismatched reply = "unreadable". None of them is ever a value of zero.

#101: restore() sends ATCRA, then ATTP <protocol> on the default bus. A bare ATCRA leaves the OBDLink's CAN
filter open ("re-armed only when ATSP, ATTP or STP is issued", OBDLink FRPM rev. F p. 13), so every module's
broadcast frames flood the next request's reply and enhanced and drive logs lose rows.

Ticket 50: on a real CAN 11/500 car with an OBDLink EX the filter was still open after ATCRA and ATTP 6, both
answered OK. So the logger's restore (headers_on=True) then sets it itself, with guard.OBD_FILTER (ATCF, ATCM): only
the engine computers' reply IDs get in. A frame that doesn't match the CAN hardware filter is discarded before
anything else (FRPM rev. F p. 57). It comes after ATSH, because setting the filter ends the adapter's automatic
filtering, in which ATSH also updates the flow control filter (same page). ATCRA takes it off again (ELM327DSK
p. 15 and 48, FRPM p. 14).

29-bit CAN (ticket 13; ISO 15765-4 normal fixed addressing, sources at guard.CAN29_PROTOCOLS): ATDPN first, because on
an 11-bit bus the adapter would cut a 29-bit header down to some other CAN ID, then once per link ATH1 and AT CP 18,
then per module AT SH DA <target> F1 and AT CRA 18 DA F1 <target>. ISO-TP and the replies are the same as on 11-bit.
restore() sends ATCRA, ATTP 7 (or 9), AT CP 18, AT SH DB 33 F1 and ATH0.

GM Class 2 (SAE J1850 VPW, ticket 38): per module ATH1, AT AL and AT SR F1 once (only frames sent to the scan tool;
ELM327 datasheet ELM327DSJ p. 24: SR filters on the target byte, so the module's own frames are picked by their sender
byte here, from the 6C F1 <address> header), then AT SH 6C <address> F1. No ISO-TP: one frame per line, a code list is
several frames and ends on code 00 00, whatever its status byte; some modules leave that end frame out, and then the
list is "incomplete". A negative reply is 7F <sid> <request bytes> <code>, the code last. restore() sends AT AR
(automatic receive address back, p. 12), AT NL, AT SH 68 6A F1 and ATH0.
"""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from autodiag import home
from autodiag import scan_data as sd
from autodiag.adapter import guard
from autodiag.adapter.guard import BUS_CMDS, DEFAULT_HEADER, Module, Refused, module_blocked, norm

CLASS2_END = [0x00, 0x00]  # the code in the last frame of a Class 2 code list; its status byte varies by module

PENDING_WAIT = 5.0  # seconds to keep listening after 7F xx 78 (UDS P2* extended timing)
SUPPORT_FILE = "module_support.json"  # per vehicle: which identifiers answered, with the date checked
UNAVAILABLE = "not available on this adapter or firmware"

STATUS_TEXT = {
    "ok": "answered",
    "not_supported": "not supported on this car (7F 31)",
    "service_not_supported": "service not supported by this module (7F 11/12)",
    "refused": "refused by the module (negative reply)",
    "no_answer": "no answer",
    "unreadable": "reply unreadable (cut short or not what was asked)",
    "incomplete": "code list without its end frame (may be incomplete)",
}


class LinkError(RuntimeError):
    """An adapter setup step (ATH1, ATSH, ATCRA, a bus switch) didn't answer as expected: nothing was asked."""


class BusError(LinkError):
    """A bus switch the adapter didn't accept. unavailable: the enter command answered "?" (the adapter or its
    firmware doesn't have that bus); bus: the bus it tried to enter (None when leaving failed)."""

    def __init__(self, msg, bus=None, unavailable=False):
        super().__init__(msg)
        self.bus, self.unavailable = bus, unavailable


# ----------------------------------------------------------------------------------------------- replies
@dataclass
class Reply:
    # ok | not_supported | service_not_supported | refused | no_answer | unreadable | incomplete (Class 2 codes only)
    status: str
    data: list = field(
        default_factory=list
    )  # positive reply bytes after the service byte (21/22: after the identifier)
    nrc: int = None
    lines: list = field(default_factory=list)
    frames: list = field(default_factory=list)  # Class 2 code list: each positive frame's bytes after the 59


def is_class2_module(module):
    """A Class 2 module's response ID is its reply header key (6C F1 <address>, 6 hex), a CAN one is 3 or 8 hex."""
    return len(module.response_id) == 6


def _cut_can29(lines, module):
    """True when a line from this 29-bit module is too short (or damaged) to be a frame, e.g. "18 DA F1 10 05": it
    did answer, so that is an unreadable reply, never silence."""
    rid = module.response_id
    own = [ln for ln in lines if "".join(ln.split()).startswith(rid)] if len(rid) == 8 else []
    return any((sd.parse_frame(ln) or ("",))[0] != rid for ln in own)


def _pending(msg, class2=False):
    """7F <sid> ... 78: busy, an answer follows. CAN: the code is the third byte; Class 2: the last."""
    if len(msg) < 3 or msg[0] != 0x7F:
        return False
    return (msg[-1] if class2 else msg[2]) == 0x78


def classify_class2(lines, module, request):
    """Class 2 reply lines (ATH1) for one request -> Reply. Only frames from 6C F1 <the module's address> count.
    19: every frame must be 59 <code hi> <code lo> <status>; code 00 00 (any status) must come once, as the last
    frame, else unreadable. Codes with no 00 00 at all are "incomplete", with their frames: never ok. Other reads:
    exactly one positive frame that echoes the parameter or block."""
    c = norm(request)
    sid = int(c[:2], 16)
    msgs = sd.ecu_messages(lines).get(module.response_id, [])
    finals = [m for m in msgs if not _pending(m, True)]
    if not finals:
        return Reply("no_answer", lines=list(lines))
    neg = [m for m in finals if len(m) >= 3 and m[0] == 0x7F and m[1] == sid]
    if neg and len(neg) == len(finals):
        st = {0x31: "not_supported", 0x11: "service_not_supported", 0x12: "service_not_supported"}
        return Reply(st.get(neg[-1][-1], "refused"), nrc=neg[-1][-1], lines=list(lines))
    if any(not m or m[0] != sid + 0x40 for m in finals):
        return Reply("unreadable", lines=list(lines))
    if sid == 0x19:
        frames = [list(m[1:]) for m in finals]
        ends = [f[:2] == CLASS2_END for f in frames]
        if any(len(f) != 3 for f in frames) or any(ends[:-1]):
            return Reply("unreadable", lines=list(lines))
        if not ends[-1]:
            return Reply("incomplete", frames=frames, lines=list(lines))
        return Reply("ok", frames=frames[:-1], lines=list(lines))
    if len(finals) != 1:
        return Reply("unreadable", lines=list(lines))
    m = finals[0]
    echo = bytes.fromhex(c[2:6]) if c[:2] == "22" else bytes.fromhex(c[2:4]) if c[:2] == "3C" else b""
    if bytes(m[1 : 1 + len(echo)]) != echo:
        return Reply("unreadable", lines=list(lines))
    return Reply("ok", data=list(m[1 + len(echo) :]), lines=list(lines))


def classify(lines, module, request):
    """Reply lines (ATH1) for one request -> Reply. Only frames from the module's response ID count."""
    if is_class2_module(module):
        return classify_class2(lines, module, request)
    c = norm(request)
    sid = int(c[:2], 16)
    msgs = sd.ecu_messages(lines).get(module.response_id, [])
    if _cut_can29(lines, module):
        return Reply("unreadable", lines=list(lines))
    finals = [m for m in msgs if not _pending(m)]
    if not finals:
        return Reply("no_answer", lines=list(lines))
    own = [ln for ln in lines if ln.split()[:1] == [module.response_id]]
    if len(module.response_id) == 8:
        own = [ln for ln in lines if "".join(ln.split()).startswith(module.response_id)]
    if sd._short_can(own):
        return Reply("unreadable", lines=list(lines))
    m = finals[-1]
    if len(m) >= 3 and m[0] == 0x7F and m[1] == sid:
        st = {0x31: "not_supported", 0x11: "service_not_supported", 0x12: "service_not_supported"}
        return Reply(st.get(m[2], "refused"), nrc=m[2], lines=list(lines))
    if not m or m[0] != sid + 0x40:
        return Reply("unreadable", lines=list(lines))
    # The positive reply echoes what was asked: 22 -> the DID, 21 -> the local identifier (ISO 14230-3), 19 01/19 02
    # -> the sub-function, 3E 00 -> 00.
    # Anything else (e.g. 59 04 for a 19 02 request) is an answer to another question: unreadable, never ok.
    echo = bytes.fromhex(c[2:6]) if c[:2] == "22" else bytes.fromhex(c[2:4]) if c[:2] in ("19", "21", "3E") else b""
    if bytes(m[1 : 1 + len(echo)]) != echo:
        return Reply("unreadable", lines=list(lines))
    skip = (
        len(echo) if c[:2] in ("21", "22") else 0
    )  # data: 21/22 after the identifier; 19/3E after the service byte (as before)
    return Reply("ok", data=list(m[1 + skip :]), lines=list(lines))


# ----------------------------------------------------------------------------------------------- transport
class ModuleLink:
    """Talk to one module at a time through the adapter, and always put the adapter back.

        with ModuleLink(elm, profile) as link:
            reply = link.request(profile.module("ENG"), "22 ABCD")   # one DID from the profile

    elm: an adapter.session.Elm (or a fake with link_cmd and link_request), optionally more(wait) -> [lines] for a
    reply still coming after 7F xx 78. Per module it sends ATH1 (once), ATSH <request ID>, ATCRA <response ID>; the
    adapter's automatic ISO-TP flow control then goes to response ID - 8 (OBDLink FRPM section 12). On a module
    on another bus it first sends that bus's `enter` commands. On exit (normal, error, Ctrl-C) it sends ATCRA,
    ATSH 7DF, ATH0 (29-bit CAN and Class 2: see the module docstring) and, if it switched, the bus's `leave` +
    `confirm`. `restored` is True only when all of that went through (each restore command answered OK, the bus
    confirm answered as expected).

    A caller that shares the adapter with its own setup (`autodiag log` runs with ATH1 on) must re-send that setup
    after the link closes: restore leaves headers off, the receive filter reset and re-armed, and header 7DF."""

    def __init__(self, elm, profile, wait=2.0):
        self.elm, self.profile, self.wait = elm, guard.validate(profile), wait
        self.class2, self.can29 = profile.class2, profile.can29
        self._ready = False  # Class 2 and 29-bit CAN: the once-per-link setup went through (AT SR F1 / AT CP 18)
        self._auto_receive = False  # Class 2: car_state put AT AR on, so the next aim sends AT SR F1 again
        self._on = False  # the ATDPN check passed: that setup may have started, so restore undoes it
        self.unchecked = False  # 11-bit CAN: the caller's ATDPN check hasn't passed, so there is no setup to undo
        self.left = None  # an active test's state check: a function giving the seconds left for the next commands
        self.default = profile.default_bus()
        self._bus, self._target, self._h1 = self.default, None, False
        self._no_filter = False  # the adapter answered ? to a command of OBD_FILTER in this restore
        self.restored = None
        self.restore_problems = []
        self.entered = []  # extra buses this link switched to (restore then leaves and confirms the default)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.restore()
        return False

    def _send(self, cmd):
        """The one place this link writes an adapter command. The session checks it with guard.link_blocked
        (control characters, the LINK_CMDS allow-list, module IDs from this profile) before anything is written."""
        if self.class2 and cmd == f"ATSH {guard.class2_header(guard.CLASS2_ALL_NODES)}":  # the probe's only
            return self.elm.link_cmd(cmd, self.profile, wait=self.wait, probe=True)
        wait = self.wait if self.left is None else min(self.wait, max(0.1, self.left()))
        return self.elm.link_cmd(cmd, self.profile, wait=wait)

    @staticmethod
    def _core(cmd):
        """Core's own string for a profile's bus command (validated to be exactly one of BUS_CMDS)."""
        return BUS_CMDS[BUS_CMDS.index(cmd)]

    def _switch(self, bus):
        if bus.name == self._bus.name:
            return
        self._target = None
        if not self._bus.default:
            self._leave()
        if not bus.default:
            changed = False  # has any enter command taken effect (or might it have)?
            for c in bus.enter:
                cmd = self._core(c)
                try:
                    r = self._send(cmd)
                except BaseException:
                    self._mark(bus)  # sent, reply unknown: it may have switched, so restore must leave it
                    raise
                if any(ln.strip().upper() == "OK" for ln in r):
                    changed = True
                    self._mark(bus)
                    continue
                if any(ln.strip() == "?" for ln in r) and not changed:
                    # the adapter rejected the command: it never left the default bus, so there is nothing to
                    # leave (a plain ELM327 answers ? to STP 33 / STPR as well: sending them would be a false
                    # "not restored")
                    raise BusError(f"{bus.name} {UNAVAILABLE} ({cmd} answered ?)", bus=bus.name, unavailable=True)
                self._mark(bus)  # an unexpected reply: state unknown, leave it to be safe
                raise BusError(
                    f"{bus.name}: couldn't switch ({cmd}: expected OK, got {' | '.join(r) if r else 'no reply'})",
                    bus=bus.name,
                )
            if bus.enter_confirm:
                cmd, want = self._core(bus.enter_confirm[0]), str(bus.enter_confirm[1])
                why = self._step(cmd, want)
                if why:  # switched on paper only: nothing heard there would mean anything
                    raise BusError(
                        f"{bus.name} switch not confirmed ({why}): treated as not available, its modules unknown",
                        bus=bus.name,
                        unavailable=True,
                    )

    def _mark(self, bus):
        """From here on the adapter is (or may be) on `bus`: restore must leave it and confirm the default."""
        self._bus = bus
        if bus.name not in self.entered:
            self.entered.append(bus.name)

    def _leave_steps(self):
        steps = [(self._core(c), "OK") for c in self._bus.leave]
        if self._bus.confirm:
            steps.append((self._core(self._bus.confirm[0]), str(self._bus.confirm[1])))
        return steps

    def _step(self, cmd, want):
        """Send one adapter command; None when its reply has the expected line, else what went wrong. An adapter that
        doesn't know OBD_FILTER (?) is fine too: requests go to the same place, only its receive filter stays as it
        was. Then restore leaves out ATCM as well: that mask on some other pattern could keep every reply out."""
        r = self._send(cmd)
        if cmd in guard.OBD_FILTER and getattr(self.elm, "trusted", True) and r == ["?"]:
            self._no_filter = True
            return None
        if getattr(self.elm, "trusted", True) and any(ln.strip().upper() == want for ln in r):
            return None
        return f"{cmd}: expected {want}, got {' | '.join(r) if r else 'no reply'}"

    def _leave(self):
        for cmd, want in self._leave_steps():
            why = self._step(cmd, want)
            if why:
                raise BusError(f"couldn't get back to {self.default.name}: {why}")
        self._bus = self.default

    def request(self, module, request):
        """Send one guarded request to `module` (the profile's own Module, or its name) -> Reply. Every request is
        resolved through the profile by name; an unknown name or a Module that differs from the profile's entry
        (another response ID, bus or request ID) raises Refused before anything is written."""
        name = module.name if isinstance(module, Module) else module
        mod = self.profile.module(name) if isinstance(name, str) else None
        if mod is None:
            raise Refused(f"module {name} is not in the {self.profile.make} profile")
        if isinstance(module, Module) and module != mod:
            # Only the profile's own entry: a caller's copy with another response ID, bus or request ID
            # would steer ATCRA / flow control or the bus switch outside what validate() checked.
            raise Refused(
                f"module {name} doesn't match the {self.profile.make} profile's entry "
                "(pass the profile's own Module or its name)"
            )
        why = module_blocked(self.profile, mod.bus, mod.request_id, request)
        if why:
            raise Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        self.unchecked = False  # from here the adapter may be set up, so restore undoes it
        self._switch(self.profile.bus(mod.bus))
        if self._target != mod:  # keyed on the resolved entry, not just its name
            self._target = None  # until every setup step answered OK
            if self.class2:
                self._aim_class2(mod.request_id, mod.name)
            elif self.can29:
                self._aim_can29(mod)
            else:
                self._setup([(f"ATSH {mod.request_id}", "OK"), (f"ATCRA {mod.response_id}", "OK")], mod.name)
            self._target = mod
        c = norm(request)
        lines = self.elm.link_request(self.profile, mod.bus, mod.request_id, f"{c[:2]} {c[2:]}".strip(), wait=self.wait)
        return self._settle(lines, mod, c)

    def _setup(self, steps, what):
        """ATH1 (once per link), then `steps`; each must answer as expected, else LinkError and nothing is asked."""
        for cmd, want in ([] if self._h1 else [("ATH1", "OK")]) + steps:
            why = self._step(cmd, want)
            if why:
                raise LinkError(f"adapter setup for the {what} failed ({why}); nothing was asked")
            if cmd == "ATH1":
                self._h1 = True
            if cmd.startswith(("ATSR", "ATCP")):
                self._ready = True

    def _check_protocol(self, name):
        """ATDPN must say the car is on the profile's protocol before a header that only means something there."""
        dpn = " ".join(self._send("ATDPN")).strip().upper()
        if dpn.lstrip("A") != self.default.protocol:
            raise LinkError(
                f"the car reports protocol {dpn or '?'} (ATDPN), not {self.default.protocol} ({name}); "
                "nothing was asked"
            )
        self._on = True

    def _aim_can29(self, mod):
        """Point a 29-bit link at `mod`: the ATDPN check and AT CP 18 once, then its AT SH and AT CRA."""
        steps = []
        if not self._ready:
            self._check_protocol("ISO 15765-4 CAN 29-bit")
            steps.append((f"ATCP {guard.CAN29_PRIORITY}", "OK"))
        steps.append((f"ATSH {guard.can29_header(mod.request_id)}", "OK"))
        steps.append((f"ATCRA {' '.join(mod.response_id[i : i + 2] for i in range(0, 8, 2))}", "OK"))
        self._setup(steps, mod.name)

    def _aim_class2(self, addr, what):
        """Point a Class 2 link at `addr`: the ATDPN check and AT AL / AT SR F1 once, then AT SH 6C <addr> F1."""
        if not self._ready:  # ticket 38 item 2: the car must be on J1850 VPW before any Class 2 header
            self._check_protocol("SAE J1850 VPW, GM Class 2")
        steps = [] if self._ready else [("ATAL", "OK")]
        if self._auto_receive or not self._ready:
            steps.append((f"ATSR {guard.CLASS2_TESTER}", "OK"))
        self._setup(steps + [(f"ATSH {guard.class2_header(addr)}", "OK")], what)
        self._auto_receive = False

    def _settle(self, lines, mod, c):
        """Classify a reply; a busy answer (7F xx 78) keeps listening for up to PENDING_WAIT."""
        rep = classify(lines, mod, c)
        msgs = sd.ecu_messages(lines).get(mod.response_id, [])
        if rep.status == "no_answer" and msgs and all(_pending(m, self.class2) for m in msgs):  # busy: keep listening
            more = getattr(self.elm, "more", None)
            end = time.monotonic() + PENDING_WAIT
            while more and time.monotonic() < end and not getattr(self.elm, "out_of_time", False):
                extra = more(min(1.0, PENDING_WAIT))
                lines = lines + extra
                rep = classify(lines, mod, c)
                if rep.status != "no_answer":
                    break
                if not extra:
                    time.sleep(0.05)
        return rep

    def probe(self, target, request):
        """Class 2 probe (ticket 40): one read from guard.CLASS2_PROBE to `target`, a module address in the profile
        or FE (every node). Checked with guard.class2_probe_blocked before anything is written. -> Reply for a
        module; for FE a Reply whose `frames` is [(sender address, message bytes), ...] from every module that
        answered (status ok when any did, else no_answer)."""
        if not self.class2:
            raise Refused("the Class 2 probe needs a Class 2 (J1850 VPW) make profile")
        t, c = norm(target), norm(request)
        why = guard.class2_probe_blocked(self.profile, t, c)
        if why:
            raise Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        mod = None if t == guard.CLASS2_ALL_NODES else self.profile.module_at(self.default.name, t)
        if self._target != (mod or t):
            self._target = None
            self._aim_class2(t, mod.name if mod else "every node")
            self._target = mod or t
        lines = self.elm.probe_request(self.profile, t, f"{c[:2]} {c[2:]}".strip(), wait=self.wait)
        if mod is not None:
            return self._settle(lines, mod, c)
        frames = [
            (h[len(guard.CLASS2_REPLY_PREFIX) :], m)
            for h, ms in sd.ecu_messages(lines).items()
            if h.startswith(guard.CLASS2_REPLY_PREFIX)
            for m in ms
        ]
        return Reply("ok" if frames else "no_answer", lines=list(lines), frames=frames)

    def aim_active(self, permit):
        """Point the link at an active test's module."""
        mod = self.profile.module_at(self.default.name, permit.target)
        if self._target != mod:
            self._target = None
            self._aim_class2(permit.target, mod.name)
            self._target = mod
        return mod

    def active(self, permit, request, wait=None):
        """Active test (ticket 41): the permit's $AE request, or 20 (return to normal), to the permit's module.
        Checked with guard.active_blocked before anything is written. -> Reply; ok only for one whole answer that
        ended with the adapter's prompt. A busy answer is not waited out: the next $AE would be late."""
        c = norm(request)
        why = guard.active_blocked(self.profile, permit.target, permit.os_id, c)
        if why:
            raise Refused(f"Refused {request!r}: {why}. Nothing was sent.")
        mod = self.aim_active(permit)
        lines = self.elm.active_request(
            self.profile, permit, f"{c[:2]} {c[2:]}".strip(), wait=self.wait if wait is None else wait
        )
        return classify(lines, mod, c) if self.elm.trusted else Reply("no_answer", lines=list(lines))

    def return_to_normal(self, permit, again, wait):
        """Send 20 to an active test's module -> Reply. again: something went wrong before, so headers on, the header
        and the filter are sent first. One that fails doesn't stop the 20 (the session checks the header itself),
        but an adapter that has stopped answering ends this try at once, so the person hears about it soon."""
        mod = self.profile.module_at(self.default.name, permit.target)
        if again or self._target != mod:
            self._target, self._auto_receive = None, True
            for cmd in (
                f"ATSH {guard.class2_header(permit.target)}",
                "ATH1",
                f"ATSR {guard.CLASS2_TESTER}",
            ):
                with contextlib.suppress(Exception):
                    self._step(cmd, "OK")
                if not self.elm.sent:
                    return Reply("no_answer")
        lines = self.elm.active_request(self.profile, permit, guard.RETURN_TO_NORMAL, wait=wait)
        return classify(lines, mod, guard.RETURN_TO_NORMAL) if self.elm.trusted else Reply("no_answer", lines=lines)

    def car_state(self, wait):
        """The car's speed, RPM and voltage (Elm.car_state), read with the default OBD header. Class 2: the filter
        that keeps only replies to the tester would hide them, so it comes off until the next aim."""
        self._target = None
        steps = []
        if self._on:
            self._auto_receive = True
            steps = [("ATAR", "OK"), (f"ATSH {guard.CLASS2_DEFAULT_HEADER}", "OK")]
        self._setup(steps, "car's state")
        return self.elm.car_state(wait, self.left)

    def restore(self, headers_on=False, before_step=None):
        """Put the adapter back the way the other tools expect. Every step is sent even if an earlier one
        failed or a second Ctrl-C arrives; each failing step is named in restore_problems ("ATSH 7DF: expected
        OK, got ?"). A Ctrl-C during restore is re-raised after the last step.
        headers_on=True: back to a logger's running state instead (`autodiag log --enhanced` between batches): header
        7DF, on 11-bit CAN a receive filter for the engine computers' replies (OBD_FILTER), and ATH1 (sent, not
        assumed: an adapter that reset mid-batch comes back with headers off).
        before_step(): called before each step (the logger's heartbeat while it retries a silent adapter)."""
        self.restore_problems = []
        if self.class2:
            # Class 2 steps only once the car was confirmed on J1850 VPW: on a CAN car ATSH 68 6A F1 would leave a
            # non-diagnostic CAN ID for the rest of the scan. Before that, nothing but the header switch was sent.
            steps = []
            if self._on:
                steps = [("ATAR", "OK"), ("ATNL", "OK"), (f"ATSH {guard.CLASS2_DEFAULT_HEADER}", "OK")]
            steps.append(("ATH1" if headers_on else "ATH0", "OK"))
            return self._run_restore(steps, headers_on, before_step)
        if self.can29:  # same rule: before the ATDPN check passed, no 29-bit header or filter was sent
            steps = []
            if self._on:
                steps = [("ATCRA", "OK"), (f"ATTP {self.default.protocol}", "OK")]
                steps += [(f"ATCP {guard.CAN29_PRIORITY}", "OK"), (f"ATSH {guard.CAN29_DEFAULT_HEADER}", "OK")]
            steps.append(("ATH1" if headers_on else "ATH0", "OK"))
            return self._run_restore(steps, headers_on, before_step)
        if self.unchecked and not headers_on:  # same rule: the car may be on another protocol
            return self._run_restore([("ATH0", "OK")], headers_on, before_step)
        steps = [("ATCRA", "OK")]
        if self._bus.default:  # re-arm the hardware filter (REARM_PROTOCOLS); `leave` (STP 33) does it otherwise
            steps.append((f"ATTP {self.default.protocol}", "OK"))
        steps.append((f"ATSH {DEFAULT_HEADER}", "OK"))
        if headers_on and self._bus.default:
            steps += [(c, "OK") for c in guard.OBD_FILTER]
        steps.append(("ATH1" if headers_on else "ATH0", "OK"))
        if not self._bus.default:
            steps += self._leave_steps()
        return self._run_restore(steps, headers_on, before_step)

    def _run_restore(self, steps, headers_on, before_step):
        stop, self._no_filter = None, False
        for cmd, want in steps:
            if self._no_filter and cmd in guard.OBD_FILTER:
                continue
            try:
                if before_step:
                    before_step()
                why = self._step(cmd, want)
            except KeyboardInterrupt as ex:
                why, stop = f"{cmd}: interrupted during restore", stop or ex
            except BaseException as ex:  # noqa: BLE001  (report it; keep restoring)
                why = f"{cmd}: {ex or type(ex).__name__}"
            if why:
                self.restore_problems.append(why)
        fe = guard.norm(guard.class2_header(guard.CLASS2_ALL_NODES))
        if self.elm.header == fe or getattr(self.elm, "maybe_every_node", False):
            # Restore could not confirm the header is off every node (FE): an ATSH refused, or a reply lost. Warm-start
            # the adapter so nothing later sends to every node. Only a confirmed warm start clears it (audit A-3).
            try:
                self.elm.cmd("ATWS")
            except BaseException as ex:  # noqa: BLE001  (report it)
                self.restore_problems.append(f"ATWS: {ex or type(ex).__name__}")
            if self.elm.header == fe or getattr(self.elm, "maybe_every_node", False):
                self.restore_problems.append(
                    "header may still be on every node (FE) and the warm start (ATWS) was not confirmed: generic "
                    "reads stay refused; unplug and replug the adapter"
                )
            else:
                self.restore_problems.append(
                    "header was not confirmed off every node (FE); adapter warm-started (ATWS)"
                )
        self._bus, self._target, self._ready = self.default, None, False
        self._on = self._on and bool(self.restore_problems)  # a failed step: undo it again next time
        self._h1 = headers_on and not self.restore_problems
        self.restored = not self.restore_problems
        if stop:
            raise stop
        return self.restored


def read_did(link, did):
    """One DID through a ModuleLink -> {did, name, status, value, unit, raw, nrc}. value is None unless the
    module answered with exactly the bytes the table expects."""
    rep = link.request(did.module, guard.did_request(link.profile, did))
    status, value = rep.status, None
    if status == "ok":
        value = did.decode(rep.data)
        if value is None:
            status = "unreadable"
    # A number of an unexpected length keeps its bytes too (at most 8, too few to spell a VIN): they show what the
    # formula got wrong.
    keep = status == "ok" or (rep.status == "ok" and 0 < len(rep.data) <= 8 and not did.text)
    raw = " ".join(f"{b:02X}" for b in rep.data) if keep else None
    return {
        "did": did.did,
        "name": did.name,
        "module": did.module,
        "status": status,
        "value": value,
        "unit": did.unit,
        "raw": raw,
        "nrc": rep.nrc,
    }


# ----------------------------------------------------------------------------------------------- per-car support
def load_support(vehicle_dir):
    p = Path(vehicle_dir) / SUPPORT_FILE
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}


SUPPORT_STATUS = {"ok": "supported"}


def record_support(vehicle_dir, profile, results, checked):
    """Merge this run's answers into <vehicle>/module_support.json (status per DID with the date checked)."""
    data = load_support(vehicle_dir) or {"schema": 1}
    data["make"] = profile.make
    data["checked"] = checked
    mods = data.setdefault("modules", {})
    for r in results:
        m = profile.module(r["module"])
        entry = mods.setdefault(m.name, {})
        entry.update(request_id=m.request_id, response_id=m.response_id, bus=m.bus)
        entry.setdefault("dids", {})[r["did"]] = {
            "status": SUPPORT_STATUS.get(r["status"], r["status"]),
            "checked": checked,
        }
    p = Path(vehicle_dir) / SUPPORT_FILE
    home.replace_text(p, json.dumps(data, indent=1) + "\n")
    return p


def supported_dids(vehicle_dir, profile):
    """DIDs this car answered before (per module_support.json), in profile order; None if never probed."""
    sup = load_support(vehicle_dir)
    if not sup or sup.get("make") != profile.make:
        return None
    mods = sup.get("modules", {})
    return [
        d for d in profile.dids if mods.get(d.module, {}).get("dids", {}).get(d.did, {}).get("status") == "supported"
    ]
