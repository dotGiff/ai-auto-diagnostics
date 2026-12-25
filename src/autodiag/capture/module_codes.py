"""Trouble codes from every module in the make profile's table (Ford: HS-CAN: ABS, airbag, cluster, steering,
seat-weight sensor, SYNC...; MS-CAN, #81: body module, audio, climate, front controls...), read-only.
Make-neutral: the read is UDS service 19 (ISO 14229-1, ReadDTCInformation); the status mask, the way codes are
printed and their source come from the make profile (dtc_mask / dtc_form / dtc_source). This file has no make's
IDs and no adapter protocol command. Run it as `autodiag scan --modules` (key ON): the
codes land in the scan's .md and .json next to the engine codes.

Buses: the default bus first, then each extra bus the profile names, once (the profile's enter command, e.g.
Ford STP 53; on every exit the leave + confirm, STP 33 then STPR = 33). "?" to the enter command = that bus's
modules "couldn't read: <bus> not available on this adapter or firmware", and the read carries on. A make with no
extra bus never switches. Read with the car parked, key on; drive logging never does this.

Per module in the profile's table, through make_profile's guard and one ModuleLink (ATSH / ATCRA, restored on
every exit): one request, 19 02 <mask> (DTCs by status mask; no length byte in front:
`03 19 02 8F` is refused with 7F 03 11). Modules discovery (#79) found silent on 2+ dates (module_states() ==
no_answer) are skipped; `--all` asks them too; unknown modules are asked.

Only a complete, fully decoded positive reply from the module's own response ID, 59 02 <availability mask> then 4-byte
records (3 DTC bytes + 1 status byte), counts as a code list; with no records it is "no codes". Anything else is
"couldn't read", never "no codes" and never a partial list (GM Class 2 below has one exception): silence / NO DATA, a
reply from another ID, a cut-short multi-frame (ISO-TP) reply, a length that isn't whole records, a negative reply (7F
19 xx), and adapter errors (CAN ERROR, BUS ERROR, BUFFER FULL, ?, an empty reply). 7F 19 11 / 12 / 31 = "this module
doesn't support the UDS code read": recorded, and no other service is tried.

DTC bytes: the first two are the usual letter + 4 digits (bits 7-6 of byte 1: 00 P, 01 C, 10 B, 11 U), the third
is the failure type (Ford prints `B1A89:13`). Status byte (ISO 14229-1 DTCStatusMask, explained at
https://dbcutility.com/blog/uds-dtc-0x19-status-byte/): bit 0 testFailed (failing now), bit 1 failed this
operation cycle, bit 2 pending, bit 3 confirmed (stored), bit 7 warning indicator (lamp) requested. Descriptions:
SAE generic codes only (P0/P2/P34-P39/B0/B3/C0/C3/U0/U3, autodiag.code_titles); manufacturer codes say
"description not looked up". Never clears: service 14 stays blocked in core.

Older modules (service 13, KWP2000): a module whose profile entry names a code_request is asked that instead, e.g.
13 B0. The reply is 53 <count> then 2 bytes per code, no failure type and no status, so pending and failing now stay
unknown. A count that doesn't match the bytes is "couldn't read".

GM Class 2 (J1850 VPW, ticket 39): the request is 19 <mask> FF 00 (the profile's dtc_mask, all groups). Each code
comes as its own frame, 59 <code hi> <code lo> <status>, and the list ends with code 00 00, any status: only a list
that reaches that end is a full code list (link.classify_class2). Codes with no end frame are asked for once more; if
that doesn't settle it the result is "incomplete": the codes are shown and the list may be missing some. A code seen
in either answer is always kept (read_class2). Status bits (research notes 2026-12-16): 80 lamp,
40 failed this key-on, 10 history, 08 failed since clear, 04 not run since clear, 02 failing now; 20 and 01 have no
known meaning, so only the raw byte shows them. Stored = history;
pending = failed this key-on or since clear but not yet in history (our reading of those bits, to be checked on a
real truck); failing now = 02. After the codes the same link reads the profile's named reads (22 / 3C), each
labelled with its source until a real truck confirms it.
"""

import re

from autodiag import code_titles, makes, vin_check
from autodiag import scan_data as sd
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.capture import discover as mdisc

STATUS_BITS_SOURCE = "https://dbcutility.com/blog/uds-dtc-0x19-status-byte/"
NOT_LOOKED_UP = "description not looked up"
STATUS_BITS = ((0, "failing_now"), (1, "failed_this_cycle"), (2, "pending"), (3, "stored"), (7, "lamp"))
UNSUPPORTED = {0x11, 0x12, 0x31}  # service / sub-function not supported, request out of range
READABLE = ("codes", "no_codes")  # a full list; "incomplete" is not one
TEXT = {
    "no_answer": "couldn't read: no answer",
    "unreadable": "couldn't read: reply cut short or malformed",
    "not_asked": "not asked",
}


# ----------------------------------------------------------------------------------------------- decode
def dtc_code(a, b):
    """First two DTC bytes -> letter + 4 hex digits (SAE J2012 / ISO 15031-6), e.g. 9A 89 -> B1A89."""
    return "PCBU"[a >> 6] + str((a >> 4) & 3) + f"{a & 0xF:X}{b:02X}"


def status_flags(st):
    return {name: bool(st >> bit & 1) for bit, name in STATUS_BITS}


def describe(code):
    """SAE title for a generic code (autodiag.code_titles, OBDex), else NOT_LOOKED_UP. Never a guess."""
    return code_titles.title(code) or NOT_LOOKED_UP


def decode_records(data, form="{code}:{ft}"):
    """Data of a 59 reply after the service byte: 02 <availability mask> <records> -> (mask, [record dicts]).
    ValueError unless it is exactly that with whole 4-byte records: never a partial list."""
    data = list(data or [])
    if len(data) < 2 or data[0] != 0x02:
        raise ValueError("not a 19 02 reply")
    recs = data[2:]
    if len(recs) % 4:
        raise ValueError(f"{len(recs)} record bytes is not whole 4-byte records")
    out = []
    for i in range(0, len(recs), 4):
        a, b, ft, st = recs[i : i + 4]
        dtc = dtc_code(a, b)
        out.append(
            {
                "code": form.format(code=dtc, ft=f"{ft:02X}"),
                "dtc": dtc,
                "failure_type": f"{ft:02X}",
                "status": f"{st:02X}",
                **status_flags(st),
                "description": describe(dtc),
            }
        )
    return data[1], out


def decode_13(data):
    """Data of a 53 reply after the service byte: <count> then 2 bytes per code, no status -> [record dicts]. The
    reply doesn't say whether a code is pending or failing now, so those are None (unknown). ValueError unless every
    counted code is there: never a partial list."""
    data = list(data or [])
    if not data:
        raise ValueError("not a 13 reply")
    end = 1 + 2 * data[0]
    if len(data) < end:
        raise ValueError(f"{data[0]} codes counted, {len(data) - 1} bytes sent")
    if any(data[end:]):
        raise ValueError(f"more bytes than the {data[0]} codes counted")
    pairs = list(zip(data[1:end:2], data[2:end:2], strict=True))
    if (0, 0) in pairs:
        raise ValueError(f"{data[0]} codes counted, but one is empty")
    unknown = dict.fromkeys([name for _, name in STATUS_BITS] + ["failure_type", "status"])
    return [
        unknown | {"code": c, "dtc": c, "stored": True, "description": describe(c)}
        for c in (dtc_code(a, b) for a, b in pairs)
    ]


def request_for(profile, module=None):
    return guard.dtc_request(profile, module)


def spaced(request):
    return " ".join(re.findall("..", request))


CLASS2_STATUS_BITS = (
    (7, "lamp"),
    (6, "failed_this_key_on"),
    (4, "history"),
    (3, "failed_since_clear"),
    (2, "not_run_since_clear"),
    (1, "failing_now"),
)


def decode_class2(frames, form="{code}"):
    """Class 2 code frames (each [code hi, code lo, status], end marker already dropped) -> [record dicts]."""
    out = []
    for a, b, st in frames:
        dtc = dtc_code(a, b)
        flags = {name: bool(st >> bit & 1) for bit, name in CLASS2_STATUS_BITS}
        out.append(
            {
                "code": form.format(code=dtc),
                "dtc": dtc,
                "failure_type": None,
                "status": f"{st:02X}",
                **flags,
                "stored": flags["history"],
                "pending": (flags["failed_this_key_on"] or flags["failed_since_clear"]) and not flags["history"],
                "description": describe(dtc),
            }
        )
    return out


def readable(result):
    return result.get("result") in READABLE


# ----------------------------------------------------------------------------------------------- read
def _blank(m, result, text=None):
    # only modules whose profile entry says more than "ask 19 02" carry these two
    extra = {"request": spaced(m.code_request)} if m.code_request else {}
    extra |= {"code_note": m.code_note} if m.code_note else {}
    return {
        "module": m.name,
        "request_id": m.request_id,
        "response_id": m.response_id,
        "bus": m.bus,
        "note": m.note,
        "result": result,
        "result_text": text or TEXT.get(result, result),
        "nrc": None,
        "availability_mask": None,
        "codes": [],
        "stored": None,
        "pending": None,
        "failing_now": None,
        "raw": [],
        **extra,
    }


def _class2_result(frames, form, short=None):
    """Result fields for a Class 2 code list. short: why the list may be incomplete, None for a full one. In a short
    list a kind with no code seen is None (unknown), never []. A code read with two statuses is one code."""
    recs = decode_class2(frames, form)
    n = len({c["code"] for c in recs})
    text = f"{n} code{'s' if n != 1 else ''}" if recs else "no codes"
    kinds = {k: list(dict.fromkeys(c["code"] for c in recs if c[k])) for k in ("stored", "pending", "failing_now")}
    if short:
        kinds = {k: v or None for k, v in kinds.items()}
        return {
            "result": "incomplete",
            "result_text": f"{text}, list may be incomplete ({short})",
            "codes": recs,
            **kinds,
        }
    return {"result": "codes" if recs else "no_codes", "result_text": text, "codes": recs, **kinds}


def read_class2(link, module, request, first, r, form, keep=None):
    """Fill r from a Class 2 list. With no end frame, r becomes "incomplete" (and goes to `keep`, so a stop loses
    nothing), then the module is asked once more. The codes are both answers together, whole code frames in an
    otherwise unreadable second answer included. The list counts as full only when the second answer has its end
    frame and every code of the first."""
    if first.status == "ok":
        r.update(_class2_result(first.frames, form))
        return
    r.update(_class2_result(first.frames, form, "the reply had no end marker"))
    if keep:
        keep(r)
    again = link.request(module, request)
    r["raw"] += again.lines
    bad = again.status == "unreadable" or bool(mdisc.adapter_error(again.lines))
    msgs = sd.ecu_messages(again.lines).get(module.response_id, []) if bad else []
    more = [list(x[1:]) for x in msgs if len(x) == 4 and x[0] == 0x59 and any(x[1:3])] if bad else again.frames
    frames = first.frames + [f for f in more if f not in first.frames]
    if bad:
        r.update(_class2_result(frames, form, "no end marker, and the second answer was unreadable"))
        return
    if again.status not in ("ok", "incomplete"):  # silence or a refusal: the first answer is all there is
        return
    seen, seen2 = ({tuple(f[:2]) for f in rep.frames} for rep in (first, again))
    if again.status == "ok" and seen <= seen2:
        r.update(_class2_result(frames, form))
    else:
        short = "no end marker, asked twice" if seen == seen2 else "two answers differ"
        r.update(_class2_result(frames, form, short))


def read_module(link, module, profile, keep=None):
    """One 19 02 <mask> (or the module's own 13 request) through the link -> result dict. result: codes | no_codes |
    incomplete (Class 2) | unsupported | refused | no_answer | unreadable | adapter_error. stored/pending/failing_now
    are None when unknown. keep(result) gets an incomplete list before the module is asked again."""
    request = request_for(profile, module)
    rep = link.request(module, request)
    sid = request[:2]
    kind = "Class 2" if profile.class2 else "older (service 13)" if sid == "13" else "UDS"
    r = _blank(module, rep.status)
    r["raw"] = list(rep.lines)
    err = mdisc.adapter_error(rep.lines)
    if err:
        r.update(result="adapter_error", result_text=f"couldn't read: adapter error ({err})")
        return r
    msgs = sd.ecu_messages(rep.lines).get(module.response_id, [])
    finals = [x for x in msgs if not (x[:1] == [0x7F] and x[2:3] == [0x78])]  # busy (7F xx 78) isn't an answer
    if rep.status in ("ok", "incomplete") and profile.class2:  # one frame per code, the end checked by the link
        read_class2(link, module, request, rep, r, profile.dtc_form, keep)
        return r
    if rep.status == "ok" and len(finals) != 1:  # two answers to one question: neither can be trusted as complete
        r.update(result="unreadable", result_text=f"couldn't read: {len(finals)} replies to one request")
        return r
    if rep.status == "ok":
        try:
            mask, recs = (None, decode_13(rep.data)) if sid == "13" else decode_records(rep.data, profile.dtc_form)
        except ValueError as ex:
            r.update(result="unreadable", result_text=f"couldn't read: {ex}")
            return r
        n = len(recs)
        r.update(
            result="codes" if recs else "no_codes",
            availability_mask=None if mask is None else f"{mask:02X}",
            codes=recs,
            result_text=f"{n} code{'s' if n != 1 else ''}" if recs else "no codes",
            stored=[c["code"] for c in recs if c["stored"]],
            pending=None if sid == "13" else [c["code"] for c in recs if c["pending"]],
            failing_now=None if sid == "13" else [c["code"] for c in recs if c["failing_now"]],
        )
        return r
    if rep.nrc is not None:
        r["nrc"] = f"{rep.nrc:02X}"
        if rep.nrc in UNSUPPORTED:
            r.update(
                result="unsupported",
                result_text=f"doesn't support the {kind} code read (7F {sid} {rep.nrc:02X})",
            )
        else:
            r.update(result="refused", result_text=f"couldn't read: refused (7F {sid} {rep.nrc:02X})")
        return r
    r["result"] = "no_answer" if rep.status == "no_answer" else "unreadable"
    r["result_text"] = TEXT[r["result"]]
    return r


def protocol_name(protocol):
    names = {
        "2": "SAE J1850 VPW, GM Class 2",
        "7": "ISO 15765-4 CAN 29-bit, 500k",
        "9": "ISO 15765-4 CAN 29-bit, 250k",
    }
    return names.get(protocol, "ISO 15765-4 CAN 11-bit")


def named_reads(link, profile, results, report=None, out=None):
    """Every named read in the profile (22 / 3C) from the modules that answered the code read, through the same
    link -> [read dicts], appended to `out` as each is read (so a stop keeps what was read). A module that gave no
    answer is not asked again: its reads say "not asked"."""
    out = [] if out is None else out
    for d in profile.dids:
        heard = heard_from(results.get(d.module) or {"result": "not_asked", "raw": [], "response_id": ""})
        if not heard:
            r = {"did": d.did, "name": d.name, "module": d.module, "status": "not_asked", "value": None}
            r.update(unit=d.unit, raw=None, nrc=None)
        else:
            r = ml.read_did(link, d)
        r.update(service=d.service, confidence=d.confidence, source=d.source)
        out.append(r)
        if report:
            report({"bus": "", "module": d.module, "result_text": f"{d.name}: {read_text(vin_check.masked_read(r))}"})
    return out


def read_text(r):
    if r["status"] == "ok":
        if r["unit"] == "raw":
            return f"{r['value']} (hex)"
        return f"{r['value']}" if r["unit"] == "text" else f"{sd.number(r['value'])} {r['unit']}"
    if r["status"] == "not_asked":
        return "not asked (the module didn't answer)"
    if r["status"] == "stopped":
        return "not read (the read stopped first)"
    return ml.STATUS_TEXT.get(r["status"], r["status"])


def targets(profile):
    """Modules asked: the profile's whole table, default bus first, then each extra bus (one switch per bus)."""
    return profile.modules_in_bus_order()


SILENT_BUS = "no module answered (the bus may not be wired or reachable here)"


def heard_from(r):
    """True when the module transmitted from its own response ID this run (a code list, a refusal or an
    unreadable reply from that ID). no_answer and adapter errors are not hearing from it."""
    if r["result"] in (*READABLE, "incomplete", "unsupported", "refused"):
        return True
    return r["result"] == "unreadable" and bool(sd.ecu_messages(r.get("raw") or []).get(r["response_id"]))


def read_all(elm, profile, vehicle_dir, all_=False, report=None, chosen_by=""):
    """Read codes from every target module through one ModuleLink -> result dict (see record()). The link is
    built (profile validated) before any byte is sent; ATDPN, the reads and the restore sit in one try/finally.
    Skips only modules module_states() calls no_answer, unless all_."""
    res = {
        "read": False,
        "make": profile.make,
        "chosen_by": chosen_by,
        "reason": None,
        "modules": {},
        "interrupted": False,
        "error": None,
        "restored": None,
        "restore_problems": [],
        "protocol": None,
        "buses": [],
        "bus_status": {},
        "skipped_buses": {},
        "switched": [],
        "silent_buses": [],
    }
    if not profile.dtc_mask or ("19" if profile.class2 else "1902") not in map(guard.norm, profile.services):
        res["reason"] = (
            f"the {profile.make} profile doesn't name a module code read "
            f"({'19' if profile.class2 else '19 02'} status mask)"
        )
        return res
    link = ml.ModuleLink(elm, profile)  # validates: a bad profile stops here, before any byte is sent
    bus = profile.default_bus()
    todo = targets(profile)
    states = mdisc.module_states(vehicle_dir, profile)
    res.update(
        read=True,
        bus=bus.name,
        request=spaced(request_for(profile)),
        class2=profile.class2,
        dtc_source=profile.dtc_source,
        codes_note=profile.codes_note,
        buses=[b.name for b in profile.bus_order() if any(m.bus == b.name for m in todo)],
    )
    for m in todo:
        res["modules"][m.name] = _blank(m, "not_asked")
    link.unchecked = True  # until ATDPN is OK: a car on another protocol must not get this bus's restore
    ask = None  # the modules this run means to ask (todo minus those discovery found silent), once ATDPN is OK
    try:
        try:
            dpn = " ".join(elm.cmd("ATDPN")).strip().upper()
            res["protocol"] = dpn
            if dpn.lstrip("A") != bus.protocol:
                res["error"] = (
                    f"module codes need protocol {bus.protocol} on {bus.name} ({protocol_name(bus.protocol)}); "
                    f"this car reports ATDPN {dpn or '?'}. Nothing was sent to a module."
                    + (
                        f" The {profile.make} profile covers older trucks on Class 2 only; a newer {profile.make} "
                        "on CAN has no module profile yet."
                        if profile.class2
                        else ""
                    )
                )
            else:
                link.unchecked = False
                ask = []
                for m in todo:
                    if not all_ and states.get(m.name) == "no_answer":
                        res["modules"][m.name]["result_text"] = (
                            f"not asked: no answer to `autodiag module discover` on {mdisc.SKIP_AFTER_DATES}+ dates "
                            "(`--all` asks anyway)"
                        )
                        continue
                    ask.append(m)

                def one(link_, m):
                    try:
                        r = read_module(link_, m, profile, keep=lambda part: res["modules"].update({m.name: part}))
                    except (KeyboardInterrupt, ml.LinkError, OSError):
                        if report and res["modules"][m.name]["result"] == "incomplete":
                            report(res["modules"][m.name])  # stopped while asking again: show the first answer
                        raise
                    res["modules"][m.name] = r
                    return r

                _, skipped = mdisc.each_module(link, ask, one, report=report)
                if profile.class2:
                    res["reads"] = []
                    named_reads(link, profile, res["modules"], report, out=res["reads"])
                for b, why in skipped.items():
                    res["skipped_buses"][b] = why
                    for m in ask:
                        if m.bus == b:
                            res["modules"][m.name]["result_text"] = f"couldn't read: {why}"
        except KeyboardInterrupt:
            res["interrupted"] = True
        except (guard.Refused, ml.LinkError, OSError) as ex:
            res["error"] = str(ex)
            if isinstance(ex, OSError):  # the adapter went away: a scan stops on it (kept out of record())
                res["adapter_error"] = ex
    finally:
        if "reads" in res:  # stopped partway: the reads not reached are "not read", never missing
            done = {(r["module"], r["did"]) for r in res["reads"]}
            for d in profile.dids:
                if (d.module, d.did) not in done:
                    res["reads"].append(
                        {"did": d.did, "name": d.name, "module": d.module, "status": "stopped", "value": None}
                        | {"unit": d.unit, "raw": None, "nrc": None, "service": d.service}
                        | {"confidence": d.confidence, "source": d.source}
                    )
        try:
            link.restore()
        except KeyboardInterrupt:
            res["interrupted"] = True
        res["restored"], res["restore_problems"] = bool(link.restored), list(link.restore_problems)
        res["switched"] = list(link.entered)
    asked = [{"module": n} for n, r in res["modules"].items() if r["result"] != "not_asked"]
    res["bus_status"] = mdisc.bus_status(
        profile,
        todo if ask is None else ask,
        asked,
        res["skipped_buses"],
        "Ctrl-C" if res["interrupted"] else ("error" if res["error"] else None),
    )
    # module_discover.silent_buses()'s rule: a bus read to the end where no module answered can't be told from
    # a bus that isn't wired or reachable here, so say so instead of a plain "read". The default bus counts as
    # heard: its protocol (ATDPN) was detected from the engine's answer, as discovery counts 0100.
    heard = {r["bus"] for r in res["modules"].values() if heard_from(r)} | {bus.name}
    asked_buses = {r["bus"] for r in res["modules"].values() if r["result"] != "not_asked"}
    for b in [b for b in res["buses"] if b in asked_buses - heard and res["bus_status"].get(b) == "read"]:
        res["bus_status"][b] = SILENT_BUS
        res["silent_buses"].append(b)
    if res["interrupted"] or res["error"]:
        why = "stopped (Ctrl-C)" if res["interrupted"] else "stopped on an error"
        for r in res["modules"].values():
            if r["result"] == "not_asked" and r["result_text"] == "not asked":
                r["result_text"] = f"not read ({why})"
    return res


# ----------------------------------------------------------------------------------------------- output
def _incomplete(res):
    return [n for n, r in res.get("modules", {}).items() if r["result"] == "incomplete"]


def _unread(res):
    return [n for n, r in res.get("modules", {}).items() if not readable(r) and r["result"] != "incomplete"]


def record(res):
    """The scan JSON's `module_codes` block: per module name its result, codes, and stored / pending /
    failing_now lists (None = unknown, never [] for a module that couldn't be read)."""
    if not res.get("read"):
        return {"read": False, "reason": res.get("reason")}
    mods = {n: {k: v for k, v in r.items() if k != "module"} for n, r in res["modules"].items()}
    return {
        "read": True,
        "make": res["make"],
        "chosen_by": res.get("chosen_by"),
        "bus": res["bus"],
        "buses": res.get("buses", [res["bus"]]),
        "bus_status": res.get("bus_status", {}),
        "silent_buses": res.get("silent_buses", []),
        "switched": res.get("switched", []),
        "request": res["request"],
        "class2": bool(res.get("class2")),
        "protocol": res["protocol"],
        "interrupted": res["interrupted"],
        "error": res["error"],
        "adapter_restored": res["restored"],
        "restore_problems": res["restore_problems"],
        "unread": _unread(res),
        "incomplete": _incomplete(res),
        "status_bits_source": STATUS_BITS_SOURCE,
        "dtc_source": res.get("dtc_source"),
        **({"codes_note": res["codes_note"]} if res.get("codes_note") else {}),
        "modules": mods,
        **({"reads": res.get("reads") or []} if "reads" in res else {}),
    }


def _cell(r, key):
    if r[key] is None:
        return "unknown"
    if r["result"] == "incomplete":
        return ", ".join(r[key]) + ", maybe more"
    return ", ".join(r[key]) or "—"


def markdown(res):
    """Lines for the scan's `## Module codes` section."""
    if not res.get("read"):
        return [
            "## Module codes",
            f"Module codes: not read ({res.get('reason') or 'unknown reason'}). "
            "Their codes are unknown, not “no codes”.",
        ]
    mods = list(res["modules"].values())
    buses = res.get("buses") or [res["bus"]]
    class2 = bool(res.get("class2"))
    older = [r for r in mods if r.get("request")]
    what = "GM Class 2 19 (codes by status, all groups)" if class2 else "UDS 19 02 (DTCs by status mask)"
    lines = [
        f"## Module codes ({res['request']} on {' + '.join(buses)}, {res['make']} profile)",
        f"Read-only: one {what} per module, default session, through the module guard"
        + (f"; one bus at a time, the adapter put back on {res['bus']} after" if len(buses) > 1 else "")
        + (f". {', '.join(r['module'] for r in older)}: the older code read, service 13, instead" if older else "")
        + ". Engine codes are above (Mode 03/07/0A).",
        "",
        "| Bus | Module | Request / response | Result | Stored | Pending | Failing now |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in mods:
        lines.append(
            f"| {r['bus']} | {r['module']} | {r['request_id']} / {r['response_id']} | {r['result_text']} | "
            f"{_cell(r, 'stored')} | {_cell(r, 'pending')} | {_cell(r, 'failing_now')} |"
        )
    codes = [(r["bus"], r["module"], c) for r in mods for c in r["codes"]]
    if codes:
        yn = {True: "yes", False: "no", None: "unknown"}
        lines += [
            "",
            "| Bus | Module | Code | Status | Stored | Pending | Failing now | Lamp | Description |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        lines += [
            f"| {b} | {m} | {c['code']} | {c['status'] or 'not given'} | {yn[c['stored']]} | {yn[c['pending']]} | "
            f"{yn[c['failing_now']]} | {yn[c['lamp']]} | {c['description']} |"
            for b, m, c in codes
        ]
    lines.append("")
    noted = [r for r in mods if r.get("code_note")]
    if noted:
        lines += ["How sure each module's code read is:", ""]
        for r in noted:
            said = "" if readable(r) or r["result"] == "incomplete" else "not read. "
            lines.append(f"- {r['module']} ({r.get('request') or res['request']}): {said}{r['code_note']}")
        lines.append("")
    if res.get("codes_note"):
        lines += [f"**{res['codes_note']}**", ""]
    short = _incomplete(res)
    if short:
        whose = "1 module's code list" if len(short) == 1 else f"{len(short)} modules' code lists"
        lines.append(
            f"**{whose} may be incomplete** "
            f"({', '.join(short)}): the codes shown were read, but there may be more. Not a clean result."
        )
    unread = _unread(res)
    if unread:
        lines.append(
            f"**Couldn't read {len(unread)} of {len(mods)} modules** ({', '.join(unread)}): their codes "
            "are unknown, not “no codes”. A module that didn't answer may be an option this car doesn't "
            "have, or asleep; it is not proof the system is OK."
        )
    for why in res.get("skipped_buses", {}).values():
        lines.append(f"**{why}:** its modules were not read; their codes are unknown.")
    for b in res.get("silent_buses", []):
        lines.append(
            f"**No module answered on {b} this run:** the bus may not be wired or reachable here, so its "
            "modules' codes are unknown (not “no codes”)."
        )
    if res["interrupted"]:
        lines.append("**Stopped early (Ctrl-C):** modules marked “not read” were not read.")
    if res["error"]:
        lines.append(f"**Stopped:** {res['error']}")
    lines.append(mdisc.restored_line(res["restored"], res["restore_problems"], res.get("switched"), res["bus"]))
    reads = res.get("reads") or []
    if reads:
        lines += [
            "",
            "### Module reads",
            "",
            "| Module | Read | Request | Result | Label |",
            "|---|---|---|---|---|",
        ]
        lines += [
            f"| {r['module']} | {r['name']} | {r['service']} {r['did']} | {read_text(vin_check.masked_read(r))} | "
            f"{r['confidence']}: {r['source']} |"
            for r in reads
        ]
    bits = (
        f"Status byte (GM Class 2, {res.get('dtc_source')}): 80 = lamp, 40 = failed this key-on, 10 = history "
        "(stored), 08 = failed since clear, 02 = failing now; pending = failed but not yet in history. "
        if class2
        else f"Status byte (ISO 14229-1, {STATUS_BITS_SOURCE}): bit 0 = failing now, bit 2 = pending, bit 3 = "
        "confirmed (stored), bit 7 = warning lamp requested. "
    )
    if older:
        bits += (
            "A service 13 reply has no status byte: stored means the module listed the code; pending and failing now "
            "are unknown. "
        )
    lines += [
        "",
        bits + "Code form and status mask: "
        f"{res.get('dtc_source') or res['make'] + ' profile'}. “no codes” only on a complete reply from the "
        "module's own ID. Codes in other modules can only be cleared with the owner's explicit approval in a "
        "later, separate change; this scan never clears anything.",
    ]
    return lines


def for_scan(elm, vehicle_dir, vin=None, all_=False):
    """`autodiag scan --modules`: pick the make profile (profile.md make, else a VIN WMI, including the VIN this scan
    just read), read every module, print progress -> result dict for markdown() / record()."""
    profile, how = makes.for_vehicle(vehicle_dir)
    if profile is None and not makes.vehicle_make(vehicle_dir) and vin:
        profile = makes.select(vin=vin)
        how = f"VIN WMI {vin[:3]} from this scan" if profile else how
    if profile is None:
        return {"read": False, "reason": f"no make profile for this car: {how}"}
    print(f"Module codes ({profile.make} profile, {how}):")
    res = read_all(
        elm,
        profile,
        vehicle_dir,
        all_=all_,
        chosen_by=how,
        report=lambda r: print(f"  {r['bus']:7s} {r['module']:8s} {r['result_text']}"),
    )
    if not res.get("read"):
        print(f"  not read: {res['reason']}")
        return res
    for why in res.get("skipped_buses", {}).values():
        print(f"  {why}: those modules were not read.")
    for b in res.get("silent_buses", []):
        print(f"  No module answered on {b}: the bus may not be wired or reachable here; its codes are unknown.")
    if res.get("codes_note"):
        print(f"  {res['codes_note']}")
    if not res["restored"]:
        print(
            f"WARNING: couldn't confirm the adapter was restored ({'; '.join(res['restore_problems'])}). "
            "Unplug and replug the adapter before the next tool."
        )
    return res
