"""Clear diagnostic codes (mode 04), then read back what is left. Ported from the old repo's `obd_tool clear`.

Mode 04 goes out here and nowhere else. `Elm.clear_codes` refuses without the owner's yes (before it sends
anything), reads key on, RPM 0 and battery voltage itself, has this module save a new scan of the car (codes and
freeze frame, `capture.scan` with taken_by "clear", never replacing a file), reads the engine-off checks again and
sends 04 only when `guard.clear_permit` passes and the scan was saved with its stored, pending and permanent codes
read (`guard.clear_codes_known`; an older car silent to 03 whose own 01 01 counts 0 codes with the lamp off counts as
read, see `scan_data.silent_03_is_none`; readiness, freeze frame and Mode 06 may be missing when the scan
says so itself).
A scan that stops at any request (Ctrl-C, the adapter going away), before or after its codes, is saved with what it
read and refuses the clear (`guard.clear_scan_stopped`; Ctrl-C stops the command). After the clear this module
reads stored, pending and permanent codes and the MIL, all plain mode 01/03/07/0A reads.
"""

import time

from autodiag import scan_data as sd
from autodiag.adapter import guard
from autodiag.adapter.session import known_state
from autodiag.capture import scan as scan_mod
from autodiag.capture.scan import dtc_text
from autodiag.contract import AdapterError, GuardRefusal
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


def _own_header(e, scan):
    """Put the adapter back on its defaults (its own header, no receive filter) before 04, as a fresh session has it:
    the scan addressed the engine computer for its VIN blocks. A step it doesn't confirm refuses the clear."""
    try:
        known_state(e)
    except AdapterError as ex:
        raise GuardRefusal(
            "clear_header_set",
            f"The adapter didn't confirm it is back on its own header after the VIN read ({ex}). Nothing was cleared.",
            f"The scan is saved ({scan}). Unplug the adapter, plug it back in and run clear again.",
        ) from ex


def run(e, confirmed, vehicle_dir, check=None, last_check=None):
    """Save a scan, clear on an open adapter and verify. Returns a dict: permit readings, the saved scan (.md path;
    its .json twin sits next to it), per-ECU result, what is left. Raises GuardRefusal (from Elm.clear_codes) when
    any check fails or the scan wasn't saved; nothing that clears is sent then. check(vin): judges the VIN the scan
    reads (scan's argument). last_check(e, saved): called once the scan is saved with its codes, before the readings
    that come right before 04. What either raises stops the clear and is raised as it is."""
    stops = []

    def judge(fn, *args):
        try:
            return fn(*args)
        except Exception as ex:
            stops.append(ex)  # clear_codes makes any error of the save step "not saved"
            raise

    def save(s):
        try:
            by = (lambda vin: judge(check, vin)) if check else None
            saved = scan_mod.scan(s, vehicle_dir, taken_by="clear", check=by)
        except scan_mod.ScanStopped as st:  # saved with what it read; Ctrl-C is not caught (no clear, exit 130)
            raise guard.clear_scan_stopped(st.cause, str(st.paths[0]), st.not_read) from st
        if saved:  # saved either way (a capture); cleared only when its codes were read
            rec = sd.load_scan(saved[1])
            raw = rec.get("raw_dtc") or {}
            unanswered = [m for m in guard.CODE_MODES if not decode_dtcs(raw.get(m) or [])]
            if "03" in unanswered and sd.silent_03_is_none(rec):  # an older car's silence, and its own count of 0
                unanswered.remove("03")
            guard.clear_codes_known(rec.get("dtc_undecoded"), unanswered, str(saved[0]))
            if last_check:
                judge(last_check, s, saved)
            if s.header is not None:  # the VIN blocks were read: the adapter still holds the car's header by name
                _own_header(s, str(saved[0]))
        return saved

    try:
        permit, (md, _js), lines = e.clear_codes(confirmed, save)
    except GuardRefusal:
        if stops:
            raise stops[0] from None
        raise
    print(f"\nKey-on check: RPM {permit.rpm:g}, battery {permit.volts:g} V; scan saved before clearing: {md}")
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
        # after a clear, an older car's ECU may not answer 03 at all: its own count says whether that means none
        counted = sd.none_by_count(reply, e.cmd("0101", wait=5)) if mode == "03" and not per_ecu else ()
        print(f"  {name.capitalize():20s} {dtc_text(reply, per_ecu, mode, counted=counted)}")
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
        "saved_scan": str(md),
        "result": {ecu_name(h): v for h, v in sorted(res.items())},
        "left": left,
        "mil_on": None if ms is None else ms[0],
    }
