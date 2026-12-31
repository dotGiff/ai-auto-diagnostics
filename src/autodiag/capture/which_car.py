"""Which saved car is the adapter plugged into? autodiag never assumes: it reads the VIN and looks for the car that has
it (ticket 53).

`which_car(e, home)` asks an adapter that is already open, so a logger or the key-on watcher can use it. It sends the
car one request (Mode 09, `0902`) when that gives the VIN. Without one, an adapter on protocol 2 (SAE J1850 VPW) also
reads the three GM Class 2 VIN blocks, whatever make any folder names. A session's first request may cost more, as in
any command: `session.connect` finds the car's protocol. Every request goes through the guard, and nothing is saved.

Saved cars are known by the VINs their folders have on file (vin_check.saved_vins). Once a scan gave the car's own VIN,
an advertised one (from a listing, seller or title) no longer counts. A garbled VIN is no VIN, never
another car. A WhichCar holds only the last 6 characters of a VIN."""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from autodiag import home as homes
from autodiag import scan_data as sd
from autodiag import vin_check
from autodiag.adapter.session import auto_search, connect, key_off_reply, no_reply
from autodiag.capture import vin_read
from autodiag.capture.scan import late_lines, vin_text
from autodiag.makes import gm

# answers
MATCH = "match"  # one saved car: `car`
UNKNOWN = "unknown"  # a VIN no saved car has
NO_VIN = "no_vin"  # the car gave no VIN: `reason`
SEVERAL = "several"  # more than one saved car has this VIN: `cars`
DISAGREE = "disagree"  # it may be a car in `disagree`, whose own files give different VINs
# reasons for NO_VIN
NO_ANSWER = "no_answer"  # no answer to the request: the car doesn't have it, the key is off, or there is no car
REFUSED = "refused"  # the car said no to the plain request (Mode 09), and its VIN blocks gave none
GARBLED = "garbled"  # it answered the plain request, but not with a VIN
OUT_OF_TIME = "out_of_time"  # `seconds` ran out first

VIN_REQUEST = "0902"
NOT_NOW = (0x21, 0x22, sd.RESPONSE_PENDING)  # "busy" and "conditions not right": asking again later may work
RESTORE_S = 2.0  # of the time limit, kept for putting the adapter back: stopping a request it is still busy with


@dataclass(frozen=True)
class VinRead:
    """What the car said. `refused`: every computer that answered the plain request said no, so asking again won't
    help."""

    vin: str | None = field(repr=False)
    reason: str | None
    refused: bool
    restored: bool


@dataclass(frozen=True)
class SavedCar:
    """A saved car that has the VIN read. `sources`: (file, last 6 of the VIN in it) for each VIN its folder has on
    file; `left_out`: the file with an advertised VIN that a scan's outranks; `matched_by`: the files whose VIN fits;
    `whole`: a whole VIN was compared, not only the last 6."""

    folder: Path
    owned: bool  # under the vehicles folder; False: a listing
    sources: tuple[tuple[str, str], ...]
    matched_by: tuple[str, ...]
    whole: bool
    left_out: tuple[str, ...] = ()


@dataclass(frozen=True)
class WhichCar:
    """The answer. `car` is set only when the answer is MATCH. `cars`: every saved car that fits (for a match, the
    match first, then its own listing if it has one). `disagree`: folders with this VIN in one file and another VIN in
    a second file. `advertised`: folders whose advertised VIN this is, though a scan saved there read another car's: no
    match. `refused`: the car said no to the plain request, whether or not its VIN blocks then gave the VIN.
    `restored`: the adapter confirmed it is back as it was; when False, call session.known_state (or reopen the
    adapter) before anything else is asked."""

    answer: str
    vin_ending: str | None = None
    car: SavedCar | None = None
    cars: tuple[SavedCar, ...] = ()
    disagree: tuple[SavedCar, ...] = ()
    advertised: tuple[SavedCar, ...] = ()
    reason: str | None = None
    refused: bool = False
    restored: bool = True


def which_car(
    e, home: Path, *, seconds: float | None = None, running: bool = False, plain_only: bool = False
) -> WhichCar:
    """Read the VIN on the open adapter `e` (on its default OBD header) and say which car in the data home has it.

    `seconds`: the most the whole read may take, putting the adapter back included; None for no limit.
    `running`: a logger's session, already connected with headers on (ATH1). Headers stay on, and the protocol is
    neither searched for nor changed. Otherwise the session may be new, and headers are off afterwards.
    `plain_only`: only the plain request (Mode 09), never the Class 2 blocks.
    An adapter that goes away raises its OSError, as any read does. After a Class 2 block read the session holds the
    car's own header by name, so call session.known_state before a clear in the same session."""
    got = read_vin(e, seconds=seconds, running=running, plain_only=plain_only)
    found = find(home, got.vin) if got.vin else WhichCar(NO_VIN, reason=got.reason)
    return replace(found, refused=got.refused, restored=got.restored)


def read_vin(e, *, seconds: float | None = None, running: bool = False, plain_only: bool = False) -> VinRead:
    """The VIN from the car, whole: never print it. Arguments as which_car's."""
    end = None if seconds is None else time.monotonic() + seconds
    was_class2, was_deadline = e.class2, e.deadline
    vin, back, heard, ended, ran_out = None, None, False, False, False
    lines: list[str] = []

    def reads_over() -> None:
        nonlocal ran_out
        ran_out = ran_out or e.out_of_time
        e.deadline = end  # what is left is for putting the adapter back

    try:
        e.deadline = None if end is None else end - min(RESTORE_S, seconds / 2)
        if running:
            lines = e.cmd(VIN_REQUEST)
        else:
            e.cmd("ATH1")
            lines = connect(e, VIN_REQUEST)
        lines = late_lines(e, lines)
        ended = e._settled  # the whole reply is in: a computer that hasn't answered won't
        heard = not key_off_reply(lines) and not no_reply(lines)
        vin = vin_check.whole_vin(vin_text(lines))
        if vin is None and heard and not plain_only:
            vin, back = vin_read.read_blocks(e, gm.PROFILE, before_restore=reads_over, headers_on=running)
    finally:
        reads_over()
        try:
            # A block read that went through (back is True) put the headers back itself.
            restored = back or (_put_back(e, running, e.class2 and not was_class2 and not heard) and back is None)
        finally:
            e.deadline = was_deadline
    refused, garbled = _plain_reply(lines, ended)
    if vin:
        reason = None
    elif ran_out:
        reason = OUT_OF_TIME
    elif garbled:
        reason = GARBLED
    else:
        reason = REFUSED if refused else NO_ANSWER
    return VinRead(vin, reason, refused, restored)


def _plain_reply(lines: list[str], ended: bool) -> tuple[bool, bool]:
    """(did the car say no, did it answer with something that is not a no) for the reply to the plain request. It said
    no only when the whole reply came in undamaged and every computer in it ended on a refusal that will stand."""
    replies = sd.ecu_messages(lines)
    cut = sd._short_can(lines) or any("<" in ln for ln in lines)  # frames lost, or flagged <RX ERROR / <DATA ERROR
    garbled = cut or any(m[:1] != [0x7F] for ms in replies.values() for m in ms)
    whole = ended and not garbled and all(sd._data_line(ln) or sd._quiet_line(ln) for ln in lines)
    last = [(ms[-1][:2], sd._nrc(h, ms[-1])) for h, ms in replies.items()]
    return whole and bool(last) and all(m == [0x7F, 0x09] and c not in (None, *NOT_NOW) for m, c in last), garbled


def _put_back(e, headers_on: bool, search: bool) -> bool:
    """Headers as the caller had them, and automatic search when a try on protocol 2 was cut off by the time limit;
    whether the adapter confirmed it. An adapter that is gone is only "not confirmed" here: the VIN may already be
    read, and the caller's next command says what is wrong."""
    try:
        if search:
            auto_search(e)
        reply = e.cmd("ATH1" if headers_on else "ATH0")
    except OSError:
        return False
    return e.trusted and any(ln.strip().upper() == "OK" for ln in reply) and not (search and e.class2)


def find(home: Path, vin: str) -> WhichCar:
    """Which car in the data home has the whole VIN `vin`. Reads files only."""
    fits, unsure, advertised = [], [], []
    for folder, owned in homes.car_folders(home):
        try:
            saved = vin_check.saved_vins(folder)
        except OSError:  # a profile.md that can't be read
            continue
        deciding = vin_check.without_advertised(saved)
        left_out = [s for s in saved if s not in deciding]
        matched = [s for s in deciding if s.fits(vin)]
        conflict = vin_check.disagree(deciding)
        out = not matched or (len(matched) < len(deciding) and not conflict)  # not conflict: a whole VIN rules it out
        if out:
            matched = [s for s in left_out if s.fits(vin)]
            if not matched:
                continue
        car = SavedCar(
            folder,
            owned,
            sources=tuple((s.source, s.ending) for s in saved),
            matched_by=tuple(s.source for s in matched),
            whole=any(len(s.vin) == len(vin) for s in matched),
            left_out=tuple(s.source for s in left_out),
        )
        (advertised if out else unsure if conflict else fits).append(car)
    owned_fits = [c for c in fits if c.owned]
    one = len(fits) == 1 or (len(fits) == 2 and len(owned_fits) == 1)  # an owned car and its own listing: the owned one
    if unsure and not owned_fits and (not fits or any(c.owned for c in unsure)):
        answer = DISAGREE  # a listing never wins over a car you own that may be this one
    elif not fits:
        answer = UNKNOWN
    else:
        answer = MATCH if one else SEVERAL
    car = fits[0] if answer == MATCH else None
    return WhichCar(answer, vin[-6:], car, tuple(fits), tuple(unsure), tuple(advertised))
