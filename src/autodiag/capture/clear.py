"""Clear diagnostic codes (mode 04), then read back what is left. Ported from the old repo's `obd_tool clear`.

The only write this tool ever sends to a car. `Elm.clear_codes` refuses without the owner's yes and a saved scan of
this car (before it sends anything), then reads key on, RPM 0 and battery voltage itself and sends 04 only when
`guard.clear_permit` passes. After the clear this module reads stored, pending and permanent codes and the MIL, all
plain mode 01/03/07/0A reads.
"""

import time

from autodiag import scan_data as sd
from autodiag.capture.scan import dtc_text
from autodiag.scan_data import decode_dtcs, ecu_messages, ecu_name

LATE_REPLY_S = 10.0  # after 7F 04 78 ("busy, wait"), how long to listen for the ECU's late 44
VERIFY = [("03", "stored"), ("07", "pending"), ("0A", "permanent")]


def parse_clear_reply(lines):
    """Mode 04 reply lines (ATH1, any protocol) -> {ecu_header: 'ok' | 'pending' | 'refused NRC xx'}.
    Later frames override earlier ones, so '7F 04 78' followed by '44' ends as 'ok'."""
    out = {}
    for hdr, msgs in ecu_messages(lines).items():
        for p in msgs:
            if p[:1] == [0x44]:
                out[hdr] = "ok"
            elif len(p) >= 3 and p[0] == 0x7F and p[1] == 0x04:
                out[hdr] = "pending" if p[2] == 0x78 else f"refused NRC {p[2]:02X}"
    return out


def mil_status(lines):
    """0101 reply (ATH1, any protocol) -> (mil_on, dtc_count) from the PCM (or first ECU), or None."""
    p = sd.pcm_payload(lines, 0x41)
    if len(p) >= 3 and p[1] == 0x01:
        return bool(p[2] & 0x80), p[2] & 0x7F
    return None


def run(e, confirmed, saved_scan, scan_dir):
    """Clear on an open adapter and verify. Returns a dict: permit readings, per-ECU result, what is left.
    Raises GuardRefusal (from Elm.clear_codes) when any check fails; nothing that clears is sent then."""
    permit, lines = e.clear_codes(confirmed, saved_scan, scan_dir)
    print(f"Key-on check: RPM {permit.rpm:g}, battery {permit.volts:g} V; saved scan {permit.saved_scan}")
    res = parse_clear_reply(lines)
    if res and all(v == "pending" for v in res.values()):  # ECU said "busy, wait" (7F 04 78)
        # ELM/STN normally keeps listening after a 78; this catches a late 44 if it didn't.
        lines = lines + e.more(LATE_REPLY_S)
        res = parse_clear_reply(lines)
    print(f"Clear reply: {lines}")
    print("Result: " + ("; ".join(f"{ecu_name(h)}: {v}" for h, v in sorted(res.items())) or "no reply"))
    time.sleep(1)
    print("\nVerify:")
    left = {}
    for mode, name in VERIFY:
        reply = e.cmd(mode, wait=5)
        per_ecu = decode_dtcs(reply)
        left[name] = sorted({c for codes in per_ecu.values() for c in codes})
        print(f"  {name.capitalize():20s} {dtc_text(reply, per_ecu)}")
    ms = mil_status(e.cmd("0101", wait=5))
    print(
        f"  MIL (check engine light): {'n/a' if ms is None else ('ON' if ms[0] else 'off')}"
        + ("" if ms is None else f"   DTC count: {ms[1]}")
    )
    print("  Permanent codes stay until the monitor that set them passes on a later drive.")
    e.cmd("ATH0")
    return {
        "rpm": permit.rpm,
        "volts": permit.volts,
        "saved_scan": permit.saved_scan,
        "result": {ecu_name(h): v for h, v in sorted(res.items())},
        "left": left,
        "mil_on": None if ms is None else ms[0],
    }
