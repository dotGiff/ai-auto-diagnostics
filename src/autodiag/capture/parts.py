"""Decode the named parts of a long module read (Did.parts), such as a hybrid battery's block voltages.

The reply itself stays as hex. A part is shown only when the reply is long enough to hold all of it. Block and cell
voltages need more: their scale differs by model, and a wrong scale gives believable volts. They are shown only when
their sum agrees with the pack voltage the same module reported in the same run. Otherwise the raw bytes stand and the
reason says the scale isn't known.
"""

import re

from autodiag import makes

# How far the sum of the blocks may be from the pack voltage. The two published block scales (79.99 / 65535 V and
# 1 / 913.5 V per count) are 11% apart, so the wrong one is caught; 5% leaves room for the load changing between reads.
SUM_TOLERANCE = 0.05

KNOWN_RUN = 6  # a masked VIN on file still has its last 6
VIN_CHARS = "[A-HJ-NPR-Z0-9]"


def whole_vin(text):
    """True when the text holds 17 VIN characters ending in 4 digits that stand alone or start with a maker code we
    know. A longer run without one is a row of numbers: 14 blocks near 16 V read as 28 digits."""
    vin = f"{VIN_CHARS}{{13}}[0-9]{{4}}"
    if re.search(f"(?<!{VIN_CHARS}){vin}(?!{VIN_CHARS})", text):
        return True
    wmis = {w for p in makes.profiles() for w in p.wmis}
    return any(m[1] in wmis for m in re.finditer(f"(?=({VIN_CHARS}{{3}}){VIN_CHARS}{{10}}[0-9]{{4}})", text))


def hide_vin(result, did, vehicle_dir):
    """Drop a raw CAN block (service 21, or one with parts) that reads as VIN text from a read result, in place,
    before anything prints or saves it. GM Class 2 reads are left alone: that profile names its VIN blocks, which
    the saved .json keeps and every printed line cuts to the last 6 (vin_check.masked_read). A block of numbers
    (parts, or Did.numbers) can look like text, so there only this car's own VIN or a whole VIN counts, not any few
    letters. In numbers it takes KNOWN_RUN characters of this car's VIN: a VIN ending 2222 must not hide a row of
    equal readings."""
    if did.nbytes or result["value"] is None or not (did.parts or did.service == "21"):
        return
    from autodiag.capture.class2_probe import _vin_bits, scrub  # here: that module imports module_read

    data = bytes.fromhex(result["raw"])
    vin, text = _vin_bits(vehicle_dir), data.decode("latin-1").upper()
    if did.parts or did.numbers:
        hide = any(vin[i : i + KNOWN_RUN] in text for i in range(len(vin) - KNOWN_RUN + 1))
    else:
        hide = scrub(data, vin)[0] is None
    if hide or whole_vin(text):
        result.update(value=None, raw=None, note="redacted: the reply reads as VIN text")


def decode(profile, results):
    """{(module, identifier): [{name, unit, values [number] | None, why}]} for the reads in this run that have parts.
    values is None, with the reason in why, whenever the numbers can't be trusted."""
    data = {(r["module"], r["did"]): bytes.fromhex(r["raw"]) for r in results if r["raw"] is not None}
    out = {}
    for module, ident in data:
        did = profile.did(ident, module)
        if did.parts:
            out[module, ident] = [_part(profile, module, did, x, data[module, ident], data) for x in did.parts]
    return out


def _part(profile, module, did, part, raw, data):
    values, why = part.decode(raw), ""
    if did.length and len(raw) != did.length:
        values, why = (
            None,
            f"this layout is for a {did.length}-byte reply and this one has {len(raw)}, see the raw bytes",
        )
    elif values is None:
        why = "the reply is too short for this layout"
    elif part.sum_to is not None:
        why = _sum_problem(profile, module, part, values, data)
        values = None if why else values
    return {"name": part.name, "unit": part.unit, "values": values, "why": why}


def _sum_problem(profile, module, part, values, data):
    """Why these block voltages can't be shown, or "" when their sum agrees with the pack voltage."""
    if not part.sum_to:
        return "the scale isn't known: no pack voltage to check it against, see the raw bytes"
    ident, name = part.sum_to
    pack_part = next(x for x in profile.did(ident, module).parts if x.name == name)
    pack = pack_part.decode(data.get((module, ident), b""))
    if pack is None:
        return f"the scale isn't known: the pack voltage ({ident}) wasn't read in this run, see the raw bytes"
    if pack[0] <= 0 or abs(sum(values) - pack[0]) > SUM_TOLERANCE * pack[0]:
        return (
            f"the scale isn't known: the sum would be {sum(values):.1f} {part.unit} but the pack reads "
            f"{pack[0]:.1f} {pack_part.unit}, see the raw bytes"
        )
    return ""


def show(part):
    """One decoded part as text: its value, a row of values, or why there is none."""
    if part["values"] is None:
        return f"not decoded ({part['why']})"
    digits = 3 if part["unit"] == "V" and len(part["values"]) > 1 else 2
    text = ", ".join(f"{round(v, digits):g}" for v in part["values"])
    return f"{text} {part['unit']}".rstrip()
