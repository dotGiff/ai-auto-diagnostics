"""The Class 2 probe (ticket 40): what a real J1850 VPW truck answers. Run it as `autodiag module discover` on a car
whose make profile is Class 2 (car parked, key on, engine off; under a minute), and add `--sweep` for the opt-in
parameter sweep on the profile's sweep module.

Make-neutral: the module table, the sweep module and its parameter list come from the make profile; every read
goes through guard.class2_probe_blocked (via ModuleLink.probe and Elm.probe_request), which allows only:
  1. 3F (tester present) to every node (header 6C FE F1). Every module that answers is listed by its sender byte.
     A module that answers but is not in the profile is listed and never asked anything else.
  2. Per module in the profile: 3C 0A, 04, 08 (operating system ID, hardware number, calibration ID). A module that
     is silent to 3C 0A and did not answer 3F is not asked the other two. Never the VIN blocks (3C 01-03).
  3. With --sweep only: 22 <hi> <lo> 01 to the sweep module, the profile's named parameters first, then a range
     (the profile's, or --range). Read only and bounded: at most MAX_PIDS parameters, at most one request every
     MIN_INTERVAL seconds, at most MAX_SECONDS in all, and it stops after STORM answers in a row that are refusals
     other than "not supported" (7F 31), cut-short replies or adapter errors. Silence and 7F 31 are normal in a
     sweep and never count toward that (silence leaves the count as it is), but SILENT_STOP silent answers in a
     row stop it too: the module went quiet.

Before any header: 0100 must answer (key on) and ATDPN must be 2 (J1850 VPW); otherwise nothing goes to a module.
The link puts the adapter back on every exit (AT AR, AT NL, AT SH 68 6A F1, headers off).

Saves scans/class2_probe_<stamp>.json + .md (the probe file the owner may share after checking it) and merges the
profile modules' answers into module_inventory.json. The probe file never holds the VIN: the VIN blocks are never
read, and a reply whose bytes read as VIN text (part of this car's VIN, or 5 or more VIN characters in a row) is
kept as "redacted", not its bytes. Raw adapter lines are not saved.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

from autodiag import makes
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import connect, no_ecu_text
from autodiag.capture import discover as disc
from autodiag.capture.module_read import _answered_0100
from autodiag.contract import AdapterError, UsageError
from autodiag.home import open_new

STAMP = "%Y-%m-%d_%H%M"
DISCOVER_SECONDS = 60.0  # the module loop starts no new module after this
ID_BLOCKS = ("0A", "04", "08")  # 0A first: the one that says whether the module is there
BLOCK_NAMES = {"0A": "operating system ID", "04": "hardware number", "08": "calibration ID"}
MAX_PIDS = 512  # hard cap on parameters per sweep, named ones included
MAX_SECONDS = 180.0  # hard cap on a sweep's time
MIN_INTERVAL = 0.1  # seconds between sweep requests: 10 a second at most
STORM = 8  # refusals (other than 7F 31), cut-short replies or adapter errors in a row: stop the sweep
SILENT_STOP = 24  # plain silence (NO DATA) in a row: the module went quiet, stop the sweep
SHARE_NOTE = (
    "Check before sharing: this file has no VIN (the VIN blocks are never read, VIN-like replies are redacted), but "
    "read it first and remove anything that identifies the truck, such as a mileage you recognise."
)
_VIN_CHARS = re.compile(rb"[A-HJ-NPR-Z0-9]{5,}")  # a Class 2 VIN block holds 5 or 6 characters


class ProbeError(AdapterError):
    """The probe could not start (key off, not Class 2): nothing was sent to a module."""


def sweep_pids(profile, pid_range=None):
    """[(pid, name)] for a sweep: the profile's named parameters, then the range (profile default or pid_range),
    each once. Raises UsageError when the count is over MAX_PIDS or there is nothing to sweep."""
    rng = pid_range or profile.sweep_range
    if not profile.sweep_module or not (profile.sweep_pids or rng):
        raise UsageError(
            "no_sweep",
            f"The {profile.make} profile names no sweep module or parameters.",
            "Run `autodiag module discover` without --sweep.",
        )
    out = [(p, name) for p, name, _ in profile.sweep_pids]
    seen = {p for p, _ in out}
    if rng:
        lo, hi = int(rng[0], 16), int(rng[1], 16)
        extra = sum(1 for p in seen if lo <= int(p, 16) <= hi)  # named ones inside the range are asked once
        total = len(out) + (hi - lo + 1) - extra
        if total > MAX_PIDS:
            raise UsageError(
                "sweep_too_big",
                f"The sweep would ask {total} parameters; the cap is {MAX_PIDS}, named ones included.",
                f"Give a smaller --range (at most {MAX_PIDS - len(out)} parameters outside the named ones, e.g. "
                "1100-11FF).",
            )
        out += [(f"{i:04X}", "") for i in range(lo, hi + 1) if f"{i:04X}" not in seen]
    return out


def _vin_bits(vehicle_dir):
    """This car's VIN characters we know (masked ones dropped), upper case; '' when none."""
    vin = makes.vehicle_vin(vehicle_dir) or ""
    return "".join(ch for ch in vin.upper() if ch.isalnum())


def scrub(data, vin, unknown_text=True):
    """(raw hex, note): the bytes as hex, or (None, why) when they read as VIN text: a run of 4+ characters of
    this car's VIN, or (unknown_text, the sweep's replies) 5+ VIN characters in a row, a VIN piece of a car we
    don't know. ID blocks pass unknown_text=False: an ASCII part or calibration number is what the probe is for."""
    b = bytes(data or [])
    txt = b.decode("latin-1").upper()
    known = vin and any(vin[i : i + 4] in txt for i in range(len(vin) - 3))
    if known or (unknown_text and _VIN_CHARS.search(b.upper())):
        return None, "redacted: the reply reads as VIN text"
    return " ".join(f"{x:02X}" for x in b), ""


NO_ID = "no ID (only filler bytes)"


def filler(data):
    """True when an ID block holds no ID, only filler: every byte FF, or FFs with a last byte FE."""
    b = bytes(data or [])
    return b[:1] == b"\xff" and not b[:-1].strip(b"\xff") and b[-1] in (0xFE, 0xFF)


def other_headers(lines):
    """Header bytes (first 3) of reply frames to 3F that are not 6C F1 <sender>, e.g. a module answering with
    priority 8C. Headers only, never the payload. The one truck tried so far sent none."""
    out = set()
    for ln in lines or []:
        toks = ln.split()
        if len(toks) >= 4 and all(len(t) == 2 for t in toks) and re.fullmatch(r"[0-9A-Fa-f ]+", ln):
            head = " ".join(toks[:3]).upper()
            if not head.startswith("6C F1"):
                out.add(head)
    return sorted(out)


def _status_text(rep):
    if rep.status == "ok":
        return "answered"
    if rep.nrc is not None:
        return f"7F {rep.nrc:02X}"
    return ml.STATUS_TEXT.get(rep.status, rep.status)


def _module(link, mod, heard, vin):
    """Ask one profile module its ID blocks -> result dict (discover's shape, for the inventory, plus blocks)."""
    blocks, replies, refusal = {}, [], None
    for blk in ID_BLOCKS:
        rep = link.probe(mod.request_id, "3C" + blk)
        replies.append(rep.lines)
        raw, note = scrub(rep.data, vin, unknown_text=False) if rep.status == "ok" else (None, "")
        if rep.status == "ok" and filler(rep.data):
            raw, note = None, NO_ID
        blocks[blk] = {"name": BLOCK_NAMES[blk], "status": _status_text(rep), "raw": raw, "note": note}
        if rep.nrc is not None and refusal is None:
            refusal = rep.nrc
        if blk == ID_BLOCKS[0] and rep.status == "no_answer" and mod.request_id not in heard:
            break  # silent and not heard on 3F: don't ask it twice more
    ok = any(b["status"] == "answered" for b in blocks.values())
    if ok or mod.request_id in heard:
        status, by = "answered", "3C" if ok else "3F (every node)"
    elif refusal is not None:
        status, by = f"answered (refused: NRC {refusal:02X})", "negative reply (7F)"
    else:
        status, by = "no answer", None
    err = None if disc.answered(status) else next((e for e in map(disc.adapter_error, replies) if e), None)
    if err:
        status = f"no answer (adapter error: {err})"
    hw = blocks.get("04", {}).get("raw")
    return {
        "module": mod.name,
        "request_id": mod.request_id,
        "response_id": mod.response_id,
        "bus": mod.bus,
        "status": status,
        "answered_by": by,
        "part_number": f"hex {hw}" if hw else None,
        "no_id": blocks.get("04", {}).get("note") == NO_ID,  # so a filler number saved earlier is dropped
        "silent": not disc.answered(status) and mod.request_id not in heard and all(disc.quiet(x) for x in replies),
        "adapter_error": err,
        "detail": "; ".join(f"3C {k}: {v['status']}" for k, v in blocks.items()),
        "blocks": blocks,
    }


def new_sweep(profile, pids, max_seconds):
    """An empty sweep record; _sweep fills it in place, so a stop part-way keeps what was asked."""
    mod = profile.module(profile.sweep_module)
    return {
        "module": mod.name,
        "address": mod.request_id,
        "requested": len(pids),
        "asked": 0,
        "caps": {
            "count": MAX_PIDS,
            "seconds": max_seconds,
            "interval_s": MIN_INTERVAL,
            "storm": STORM,
            "silent": SILENT_STOP,
        },
        "stopped": None,
        "results": [],
        "answered": 0,
        "not_supported": 0,
        "no_answer": 0,
    }


def _count(rec):
    rec["answered"] = sum(1 for r in rec["results"] if r["status"] == "ok")
    rec["not_supported"] = sum(1 for r in rec["results"] if r["status"] == "not_supported")
    rec["no_answer"] = sum(1 for r in rec["results"] if r["status"] == "no_answer")


def _sweep(link, rec, pids, vin, now, sleep, max_seconds, report=None):
    """The parameter sweep through an open link, into `rec` (new_sweep). Stops at the time cap, a negative storm
    or SILENT_STOP silent answers in a row; Ctrl-C and errors propagate with rec counted so far."""
    try:
        _sweep_loop(link, rec, pids, vin, now, sleep, max_seconds, report)
    finally:
        _count(rec)
    return rec


def _sweep_loop(link, rec, pids, vin, now, sleep, max_seconds, report):
    start, last, streak, silent = now(), None, 0, 0
    for pid, name in pids:
        # the next read could take the link's wait plus a busy module's PENDING_WAIT: start it only if that fits
        if now() - start + getattr(link, "wait", 0) + ml.PENDING_WAIT > max_seconds:
            rec["stopped"] = f"time cap ({max_seconds:g} s)"
            break
        if last is not None:
            wait = MIN_INTERVAL - (now() - last)
            if wait > 0:
                sleep(wait)
        last = now()
        rep = link.probe(rec["address"], f"22{pid}01")
        rec["asked"] += 1
        err = disc.adapter_error(rep.lines) if rep.status == "no_answer" and not disc.quiet(rep.lines) else None
        raw, note = scrub(rep.data, vin) if rep.status == "ok" else (None, "")
        rec["results"].append(
            {"pid": pid, "name": name, "status": rep.status, "raw": raw, "nrc": rep.nrc, "note": note or err or ""}
        )
        if report and rep.status == "ok":
            report(pid, name, raw or note)
        if rep.status in ("ok", "not_supported"):
            streak = 0
        elif rep.status in ("refused", "service_not_supported", "unreadable") or err:
            streak += 1
        silent = silent + 1 if rep.status == "no_answer" and not err else 0
        if streak >= STORM:
            rec["stopped"] = f"negative-answer storm ({STORM} refusals or errors in a row)"
            break
        if silent >= SILENT_STOP:
            rec["stopped"] = f"the module went silent ({SILENT_STOP} answers in a row with no reply)"
            break


def _start(elm, profile, vehicle_dir=None):
    """0100 (key on) and ATDPN 2, headers on. Raises ProbeError (headers put back off) when either fails."""
    try:
        elm.cmd("ATH1")
        r = connect(elm, vehicle_dir=vehicle_dir)
        dpn = " ".join(elm.cmd("ATDPN")).strip().upper() if _answered_0100(r) else ""
    except BaseException:  # Ctrl-C or the adapter gone: headers back off, then stop as asked
        disc._headers_off(elm)
        raise
    why = None
    if not _answered_0100(r):
        why = ("probe_no_ecu", *no_ecu_text(elm))
    else:
        if dpn.lstrip("A") != guard.CLASS2_PROTOCOL:
            why = (
                "probe_not_class2",
                f"This car reports protocol {dpn or '?'} (ATDPN), not 2 (SAE J1850 VPW, GM Class 2).",
                "The Class 2 probe is for 2000-2005 GM trucks; on a CAN car use `autodiag module discover` with its "
                "own make profile.",
            )
        else:
            return dpn
    problems = disc._headers_off(elm)
    cause = (
        why[1]
        + " Nothing was sent to a module."
        + (f" Adapter not restored: {'; '.join(problems)}." if problems else "")
    )
    raise ProbeError(why[0], cause, why[2])


def run(
    elm,
    profile,
    vehicle_dir,
    today=None,
    stamp=None,
    chosen_by="",
    sweep=False,
    pid_range=None,
    max_seconds=MAX_SECONDS,
    now=time.monotonic,
    sleep=time.sleep,
):
    """The probe through an open adapter -> (markdown path, json path)."""
    vehicle_dir = Path(vehicle_dir)
    today = today or dt.date.today().isoformat()
    stamp = stamp or dt.datetime.now().strftime(STAMP)
    when = stamp.replace("_", "T")[:13] + ":" + stamp[-2:]
    pids = sweep_pids(profile, pid_range) if sweep else []  # refuse a too-big sweep before anything is sent
    max_seconds = min(float(max_seconds), MAX_SECONDS)
    vin = _vin_bits(vehicle_dir)
    link = ml.ModuleLink(elm, profile)  # validates the profile before any byte is sent
    dpn = _start(elm, profile, vehicle_dir)
    heard, other, unlisted, results, sweep_rec = [], [], [], [], None
    interrupted, error = False, None
    addresses = {m.request_id for m in profile.modules}
    try:
        with link:
            print("Every node (3F, tester present):")
            rep = link.probe(guard.CLASS2_ALL_NODES, "3F")
            heard = sorted({a for a, _ in rep.frames})
            other = other_headers(rep.lines)
            unlisted = [a for a in heard if a not in addresses]
            print("  answered: " + (", ".join(heard) or "none"))
            print(f"Modules in the {profile.make} profile (3C ID blocks):")
            began = now()
            for m in profile.modules:
                if now() - began > DISCOVER_SECONDS:
                    print(f"  time cap ({DISCOVER_SECONDS:g} s): the rest not asked")
                    break
                r = _module(link, m, heard, vin)
                results.append(r)
                print(f"  {m.name:8s} {m.request_id}  {r['status']}")
            if sweep:
                print(f"Parameter sweep on the {profile.sweep_module} ({len(pids)} parameters, read only):")
                sweep_rec = new_sweep(profile, pids, max_seconds)
                _sweep(link, sweep_rec, pids, vin, now, sleep, max_seconds, lambda p, n, v: print(f"  22 {p}: {v} {n}"))
                print(
                    f"  asked {sweep_rec['asked']} of {sweep_rec['requested']}: {sweep_rec['answered']} answered"
                    + (f"; stopped: {sweep_rec['stopped']}" if sweep_rec["stopped"] else "")
                )
    except KeyboardInterrupt:
        interrupted = True
    except (guard.Refused, ml.LinkError, OSError) as ex:
        error = str(ex)
    if sweep and sweep_rec is None:  # stopped before the sweep began
        sweep_rec = new_sweep(profile, pids, max_seconds)
    if sweep and (interrupted or error) and not sweep_rec["stopped"] and sweep_rec["asked"] < sweep_rec["requested"]:
        sweep_rec["stopped"] = "Ctrl-C" if interrupted else f"error: {error}"
    rec = {
        "schema": 1,
        "kind": "class2_probe",
        "file": None,
        "taken_at": when,
        "make": profile.make,
        "chosen_by": chosen_by,
        "protocol": dpn,
        "share_note": SHARE_NOTE,
        "all_nodes": {
            "request": "3F",
            "header": guard.class2_header(guard.CLASS2_ALL_NODES),
            "answered": heard,
            "other_headers": other,
        },
        "not_in_profile": unlisted,
        "modules": {
            r["module"]: {
                "address": r["request_id"],
                "status": r["status"],
                "answered_by": r["answered_by"],
                "blocks": r["blocks"],
                "source": profile.module(r["module"]).source,
            }
            for r in results
        },
        "not_asked": [m.name for m in profile.modules if m.name not in {r["module"] for r in results}],
        "sweep": sweep_rec,
        "interrupted": interrupted,
        "error": error,
        "adapter_restored": bool(link.restored),
        "restore_problems": list(link.restore_problems),
    }
    md, js = write(vehicle_dir, stamp, rec)
    print(f"\nSaved {md}\nSaved {js}")
    if results:
        inv_rows = [{k: v for k, v in r.items() if k != "blocks"} for r in results]
        print(f"Saved {disc.save_inventory(vehicle_dir, profile, inv_rows, today, (), when)}")
    if interrupted:
        print("Stopped (Ctrl-C).")
    if error:
        print(f"Stopped: {error}")
    print(disc.restored_line(rec["adapter_restored"], rec["restore_problems"]))
    print(SHARE_NOTE)
    return md, js


def write(vehicle_dir, stamp, rec):
    out = Path(vehicle_dir) / "scans"
    out.mkdir(parents=True, exist_ok=True)
    f, md = open_new(out / f"class2_probe_{stamp}.md")
    rec["file"] = md.stem
    lines = [
        f"# Class 2 probe {stamp}",
        f"Make profile: {rec['make']}"
        + (f" ({rec['chosen_by']})" if rec["chosen_by"] else "")
        + f". Protocol: ATDPN {rec['protocol']}.",
        "",
        f"**{SHARE_NOTE}**",
        "",
        f"Every node (3F to FE): {', '.join(rec['all_nodes']['answered']) or 'no answer'}."
        + (
            f" Not in the profile (never asked anything else): {', '.join(rec['not_in_profile'])}."
            if rec["not_in_profile"]
            else ""
        ),
        "",
        "| Module | Address | Answer | OS ID (3C 0A) | Hardware (3C 04) | Calibration (3C 08) |",
        "|---|---|---|---|---|---|",
    ]
    for name, m in rec["modules"].items():
        cells = [m["blocks"].get(b, {}) for b in ("0A", "04", "08")]
        vals = [c.get("raw") or c.get("note") or c.get("status") or "not asked" for c in cells]
        lines.append(f"| {name} | {m['address']} | {m['status']} | " + " | ".join(vals) + " |")
    for name in rec["not_asked"]:
        lines.append(f"| {name} | | not asked | | | |")
    s = rec["sweep"]
    if s:
        lines += [
            "",
            f"## Parameter sweep ({s.get('module', '')} {s.get('address', '')})",
            f"Asked {s['asked']} of {s['requested']}: {s.get('answered', 0)} answered, {s.get('not_supported', 0)} "
            f"not supported (7F 31), {s.get('no_answer', 0)} no answer."
            + (f" Stopped: {s['stopped']}." if s["stopped"] else ""),
            "",
            "| Parameter | Name | Bytes |",
            "|---|---|---|",
        ]
        lines += [
            f"| 22 {r['pid']} | {r['name'] or ''} | {r['raw'] or r['note']} |"
            for r in s["results"]
            if r["status"] == "ok"
        ]
    if rec["interrupted"]:
        lines.append("\n**Stopped early (Ctrl-C).**")
    if rec["error"]:
        lines.append(f"\n**Stopped:** {rec['error']}")
    lines += [
        "",
        disc.restored_line(rec["adapter_restored"], rec["restore_problems"]),
        "",
        "Read only: 3F to every node, ID blocks 3C 0A / 04 / 08 to the profile's modules, and with --sweep 22 reads to "
        "one module. Bytes are shown as sent by the module (hex): no scaling is known yet.",
    ]
    with f:
        f.write("\n".join(lines) + "\n")
    js = md.with_suffix(".json")
    with js.open("x", encoding="utf-8") as jf:
        jf.write(json.dumps(rec, indent=1, ensure_ascii=False) + "\n")
    return md, js
