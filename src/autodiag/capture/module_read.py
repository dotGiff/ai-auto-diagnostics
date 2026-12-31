"""Read manufacturer-enhanced values (Mode 22, read data by identifier, and service 21, its older one-byte form)
from a module, read-only, through the vehicle's make profile. `autodiag raw` stays as strict as before: this composes
its own adapter commands (ATSH / ATCRA), the user never types a header, and every request passes
guard.module_blocked().

`autodiag module` runs it (see commands/module.py for the actions). probe / read skip a module only when discovery
says no_answer (NO DATA on 2+ runs 20 h apart, never answered, not the module that answers 0100); --all asks every
module anyway.

probe and read write scans/enhanced_<stamp>.md plus a JSON twin (.json). Each value is labelled "checked on
this car" once it answered here, otherwise with the profile's source (e.g. "from OBDb, seen on a 2010").
"not supported on this car" (7F 22 31 or 7F 21 31), "no answer" and "unreadable" are never a value of zero.

The make comes from the vehicle's profile.md (`- Make: Ford`) or the VIN's WMI. No make profile: generic
OBD-II only, and the adapter is not opened. The car must be on the profile's default bus protocol (ATDPN).
Ctrl-C, errors and refusals all end with the adapter restored (adapter/link.py says how per protocol); if that can't be
confirmed the command says so: unplug and replug the adapter before the next tool.
"""

import datetime as dt
import json
import sys
from pathlib import Path

from autodiag import scan_data as sd
from autodiag import vin_check
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import connect, no_ecu_text
from autodiag.capture import discover as module_discover
from autodiag.capture import module_codes, vin_read
from autodiag.capture import parts as mp
from autodiag.home import open_new

STAMP = "%Y-%m-%d_%H%M"


def _answered_0100(lines):
    return any("41 00" in " ".join(ln.upper().split()) or "4100" in ln.upper().replace(" ", "") for ln in lines)


def pick_dids(profile, vehicle_dir, kind, dids, all_=False):
    """The DID objects to ask, in profile order for probe / default read."""
    if dids:
        out = []
        for d in dids:
            # every module that names it: one-byte service 21 identifiers repeat from module to module
            x = [p for p in profile.dids if p.did == guard.norm(d)]
            if not x:
                sys.exit(
                    f"Refused {d}: not in the {profile.make} profile's DID table (`autodiag module info` lists them)."
                )
            out.extend(x)
        return out, ""
    st = module_discover.module_states(vehicle_dir, profile)
    skip = set() if all_ else {d.module for d in profile.dids if st.get(d.module) == "no_answer"}
    skip_note = (
        f"Skipping {', '.join(sorted(skip))}: no answer to `autodiag module discover` on "
        f"{module_discover.SKIP_AFTER_DATES}+ dates and never answered (`--all` asks anyway)."
        if skip
        else ""
    )
    if kind == "probe":
        return [d for d in profile.dids if d.module not in skip], skip_note
    sup = ml.supported_dids(vehicle_dir, profile)
    if sup is None:
        return (
            [d for d in profile.dids if d.module not in skip],
            " ".join(
                x
                for x in (
                    "Never probed on this car: asking every DID once (run `autodiag module probe` to save "
                    "which answer).",
                    skip_note,
                )
                if x
            ),
        )
    if not sup:
        sys.exit(
            "The last probe found no supported DIDs (engine off? key off?). Run `autodiag module probe` again with "
            "the engine running."
        )
    return sup, ""


def show(value, unit):
    """A read value for the report: a number with its unit, or raw hex / text (Class 2 reads, ticket 39) as is."""
    if isinstance(value, str):
        return f"{value} (hex)" if unit == "raw" else value
    return f"{sd.number(value)} {unit}".rstrip()


def run(elm, profile, vehicle_dir, kind, dids=None, today=None, stamp=None, chosen_by="", all_=False, check=None):
    """Probe or read through an open adapter -> (markdown path, json path). Exits (SystemExit) before any
    header is set when the car isn't on the profile's default bus protocol or a DID isn't in the profile.
    check(vin): given the VIN when the reads themselves hold it, before anything is saved; may raise."""
    vehicle_dir = Path(vehicle_dir)
    today = today or dt.date.today().isoformat()
    stamp = stamp or dt.datetime.now().strftime(STAMP)
    todo, note = pick_dids(profile, vehicle_dir, kind, dids, all_=all_)
    bus = profile.default_bus()

    r = connect(elm)
    if not _answered_0100(r):
        sys.exit(f"{' '.join(no_ecu_text(elm))} Last reply: {r}.")
    dpn = " ".join(elm.cmd("ATDPN")).strip().upper()
    if dpn.lstrip("A") != bus.protocol:
        sys.exit(
            f"Enhanced reads need protocol {bus.protocol} on {bus.name} ({module_codes.protocol_name(bus.protocol)}); "
            "this car "
            f"reports ATDPN {dpn or '?'}. Nothing was sent to a module."
        )

    before = ml.load_support(vehicle_dir)
    results, interrupted, error = [], False, None
    if note:
        print(note)
    link = ml.ModuleLink(elm, profile)
    try:
        with link:
            for d in todo:
                res = ml.read_did(link, d)
                mp.hide_vin(res, d, vehicle_dir)
                results.append(res)
                shown = vin_check.masked_read(res)["value"]
                val = "" if shown is None else show(shown, d.unit)
                print(f"  {d.module} {d.did} {d.name:40s} {val or status_text(res)}")
    except KeyboardInterrupt:
        interrupted = True
        print("\nStopped (Ctrl-C).")
    except (guard.Refused, ml.LinkError, OSError) as ex:
        error = str(ex)
        print(f"\nStopped: {error}")

    if check and (vin := vin_read.in_reads(results)):
        check(vin)
    for (module, did), found in mp.decode(profile, results).items():
        print(f"  {module} {did}, decoded. Layout {profile.did(did, module).source}:")
        for x in found:
            print(f"    {module} {did} {x['name']}: {mp.show(x)}")

    if results:
        ml.record_support(vehicle_dir, profile, results, today)
    md, js = write_report(vehicle_dir, profile, kind, stamp, results, before, link, interrupted, error, chosen_by, dpn)
    print(f"\nSaved {md}\nSaved {js}")
    if results:
        print(f"Saved {vehicle_dir / ml.SUPPORT_FILE}")
    if link.restored:
        print(
            "Adapter restored (automatic receive, normal length, header 68 6A F1, headers off)."
            if profile.class2
            else "Adapter restored (receive filter reset and re-armed, header "
            f"{guard.default_header(profile)}, headers off)."
        )
    else:
        print(
            "WARNING: couldn't confirm the adapter was restored "
            f"({'; '.join(link.restore_problems) or 'unknown'}). Unplug and replug the adapter before "
            "`autodiag scan` or `autodiag log`."
        )
    return md, js


def status_text(res):
    return res.get("note") or ml.STATUS_TEXT[res["status"]]


def _source(res, did, before):
    # An answer doesn't prove what the bytes mean, or that a formula nobody has checked is right.
    if did.parts or did.confidence == "reported" or (not did.nbytes and did.service == "21"):
        what = "formula" if did.nbytes else "meaning"
        return (f"answered on this car; {what} " if res["status"] == "ok" else "") + did.source
    if res["status"] == "ok":
        return "checked on this car"
    prev = before.get("modules", {}).get(did.module, {}).get("dids", {}).get(did.did, {})
    if prev.get("status") == "supported":
        return f"checked on this car ({prev.get('checked')})"
    return did.source


def _services(profile):
    """(how the read was made, the "not supported" replies), for the report: 21 is named when the make uses it."""
    if not any(d.service == "21" for d in profile.dids):
        return "Mode 22", "7F 22 31"
    if all(d.service == "21" for d in profile.dids):
        return "service 21,", "7F 21 31"
    return "services 21 and 22,", "7F 21 31 or 7F 22 31"


def write_report(vehicle_dir, profile, kind, stamp, results, before, link, interrupted, error, chosen_by, dpn):
    out = vehicle_dir / "scans"
    out.mkdir(parents=True, exist_ok=True)
    rec = {
        "schema": 1,
        "kind": f"enhanced_{kind}",
        "file": None,
        "taken_at": stamp.replace("_", "T")[:13] + ":" + stamp[-2:],
        "make": profile.make,
        "chosen_by": chosen_by,
        "protocol": dpn,
        "interrupted": interrupted,
        "error": error,
        "adapter_restored": bool(link.restored),
        "restore_problems": link.restore_problems,
        "attribution": profile.attribution,
        "modules": {},
    }
    how, not_supported = _services(profile)
    rows, decoded = [], []
    parts = mp.decode(profile, results)
    for res in results:
        d = profile.did(res["did"], res["module"])
        m = profile.module(res["module"])
        mod = rec["modules"].setdefault(
            m.name, {"request_id": m.request_id, "response_id": m.response_id, "bus": m.bus, "dids": {}}
        )
        src = _source(res, d, before)
        mod["dids"][d.did] = {
            "name": d.name,
            "status": res["status"],
            "status_text": status_text(res),
            "value": res["value"],
            "unit": d.unit,
            "raw": res["raw"],
            "nrc": res["nrc"],
            "source": src,
        }
        if (m.name, d.did) in parts:
            mod["dids"][d.did]["parts"] = parts[m.name, d.did]
            decoded += [f"| {m.name} | {d.did} | {x['name']} | {mp.show(x)} |" for x in parts[m.name, d.did]]
        shown = "—" if res["value"] is None else show(vin_check.masked_read(res)["value"], d.unit)
        rows.append(f"| {m.name} | {d.did} | {d.name} | {shown} | {status_text(res)} | {src} |")
    f, md = open_new(out / f"enhanced_{stamp}.md")
    rec["file"] = md.stem
    lines = [
        f"# Enhanced {kind} {stamp}",
        f"Make profile: {profile.make}" + (f" ({chosen_by})" if chosen_by else "") + f". Protocol: ATDPN {dpn}.",
        f"Read-only: {how} one identifier per request, default session, through the module guard.",
        "",
        "| Module | DID | Name | Value | Status | Source |",
        "|---|---|---|---|---|---|",
        *rows,
        "",
    ]
    if decoded:
        lines += [
            "## Decoded from the raw bytes",
            "By the layout in the Source column above, which can differ by model.",
            "",
            "| Module | DID | Name | Value |",
            "|---|---|---|---|",
            *decoded,
            "",
        ]
    if not results:
        lines.append("Nothing was read.")
    if interrupted:
        lines.append("**Stopped early (Ctrl-C):** identifiers after the last row were not asked.")
    if error:
        lines.append(f"**Stopped:** {error}")
    lines.append(
        "Adapter restored: "
        + (
            "yes"
            if link.restored
            else f"NO ({'; '.join(link.restore_problems) or 'unknown'}). "
            "**Unplug and replug the adapter before the next tool.**"
        )
    )
    lines += [
        "",
        f"Decode tables: {profile.attribution.rstrip('.')}. Values marked “checked on this car” answered here; "
        f"others are only known from that source. “not supported on this car” = {not_supported}; "
        "“no answer” = silence. Neither is a zero.",
    ]
    with f:
        f.write("\n".join(lines) + "\n")
    js = md.with_suffix(".json")
    with js.open("x", encoding="utf-8") as jf:  # the .md's twin; never replaces a stray file of that name
        jf.write(json.dumps(rec, indent=1, ensure_ascii=False) + "\n")
    return md, js


def info(profile, how, vehicle_dir):
    print(f"Make profile: {profile.make} ({how})")
    print(f"Services: {', '.join(profile.services)} (read-only; core blocks writes, clears, actuation, sessions)")
    inv = module_discover.load_inventory(vehicle_dir)
    found = inv.get("modules", {}) if inv.get("make") == profile.make else {}
    print(f"Last discovery: {inv.get('checked') if found else 'never'}")
    for m in profile.modules:
        e = found.get(m.name)
        seen = ""
        if e:
            seen = f"; {module_discover.entry_state(e)}"
            seen += f", {e['status']} on {e['checked']}" if e.get("status") and e.get("checked") else ""
            seen += f", last answered {e['last_answered']}" if e.get("last_answered") else ""
            seen += f", answered 0100 on {e['answered_obd']}" if e.get("answered_obd") else ""
            seen += f", {e['part_number']}" if e.get("part_number") else ""
        print(
            f"Module {m.name}: request {m.request_id} / response {m.response_id} on {m.bus} "
            f"[{(e or {}).get('confidence') or m.confidence}{seen}]"
        )
    sup = ml.load_support(vehicle_dir)
    mods = sup.get("modules", {}) if sup.get("make") == profile.make else {}
    print(f"Last probe: {sup.get('checked') if mods else 'never'}")
    for d in profile.dids:
        st = mods.get(d.module, {}).get("dids", {}).get(d.did)
        lab = f"{st['status']} ({st['checked']})" if st else d.source
        print(f"  {d.module} {d.did} {d.name:40s} {d.unit:6s} {lab}")
    print(f"Tables: {profile.attribution}")
