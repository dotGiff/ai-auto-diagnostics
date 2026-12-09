"""`autodiag scan`: read a car's OBD-II computer (ignition ON) and save scans/scan_<stamp>.md plus its .json twin
(schema: autodiag.scan_data). Ported from the old obd_tool.scan.

Reads, all through the guard: battery voltage, 0100, protocol, VIN / calibration ID / CVN (mode 09), stored,
pending and permanent codes (03 / 07 / 0A), and with `modules` every make-profile module's codes (UDS 19 02,
capture.module_codes). Then, when the optional `[obd]` extra (python-OBD) is installed: readiness monitors, a
live snapshot, freeze frame and Mode 06 (on-board test results), through adapter.obd_bridge. Sections not read
are listed as not read (unknown), never as none.
"""

from __future__ import annotations

from autodiag import home
from autodiag import scan_data as sd
from autodiag.adapter import obd_bridge
from autodiag.adapter.session import hexbytes
from autodiag.capture import module_codes
from autodiag.scan_data import decode_dtcs, dtc_undecoded, ecu_messages, ecu_name, header_kind

NO_OBD = "python-OBD is not installed (`pip install 'ai-auto-diagnostics[obd]'`)"


def mode09_records(lines, infotype, size):
    """Mode 09 reply (ATH1 lines) -> {ecu_header: [record bytes, ...]} (VIN: 17 bytes, CALID: 16-byte ASCII,
    CVN: 4 bytes).

    CAN: one ISO-TP payload 49 <infotype> NN, then NN records of `size` bytes.
    Non-CAN (J1850, ISO 9141, KWP): one line per 4 data bytes, 49 <infotype> <seq> d d d d; the data is joined in
    seq order, and leading pad bytes (the VIN's first line is 00 00 00 '1') are dropped to a multiple of size."""
    out = {}
    for hdr, msgs in ecu_messages(lines).items():
        mine = [p for p in msgs if len(p) >= 3 and p[0] == 0x49 and p[1] == infotype]
        if not mine:
            continue
        if header_kind(hdr) == "noncan":
            body = [b for p in sorted(mine, key=lambda p: p[2]) for b in p[3:]]
            body = body[len(body) % size :]
        else:
            p = mine[-1]
            body = p[3:] if len(p) - 3 == p[2] * size else p[2:]  # tolerate a missing NN byte
        out[hdr] = [body[i : i + size] for i in range(0, len(body) - size + 1, size)]
    return out


def vin_text(lines):
    """VIN from a 0902 reply (ATH1, any protocol): the engine ECU's record, else the first ECU's; None if none.
    Only the 17 record bytes are read, so the 49 02 NN prefix of each line never leaks in as 'I' + junk."""
    recs = mode09_records(lines, 0x02, 17)
    for hdr in sorted(recs, key=lambda h: (ecu_name(h) != "PCM", h)):
        for r in recs[hdr]:
            t = bytes(b for b in r if 32 < b < 127).decode()
            if t:
                return t
    return None


def calid_text(recs):
    return [bytes(b for b in r if 32 <= b < 127).decode().strip() for r in recs]


def cvn_text(recs):
    return ["".join(f"{b:02X}" for b in r) for r in recs]


def format_per_ecu(per_ecu):
    """{hdr: [str]} -> 'PCM: a, b; TCM: c' (or 'n/a')."""
    parts = [f"{ecu_name(h)}: {', '.join(v)}" for h, v in sorted(per_ecu.items()) if any(v)]
    return "; ".join(parts) or "n/a"


def read_mode09(e):
    """VIN (0902), calibration ID (0904) and CVN (0906), read with headers on so every protocol's frames can be
    told apart: (vin or None, {hdr: [str]}, {hdr: [str]})."""
    e.cmd("ATH1")
    try:
        vin = vin_text(e.cmd("0902", wait=5))
        cal = {h: [t for t in calid_text(r) if t] for h, r in mode09_records(e.cmd("0904", wait=5), 0x04, 16).items()}
        cvn = {h: cvn_text(r) for h, r in mode09_records(e.cmd("0906", wait=5), 0x06, 4).items()}
    finally:
        e.cmd("ATH0")
    return vin, cal, cvn


UNANSWERED_MODES = ("03", "07")  # no answer here = codes unknown (dtc_undecoded); 0A = not supported
NOT_SUPPORTED_0A = "permanent codes not supported (no ECU answered Mode 0A; cars before about 2010 don't have it)"


def dtc_text(lines, per_ecu, mode=None):
    """One scan line's worth for a mode 03/07/0A reply: 'PCM: P0420; TCM: none', 'none', or couldn't decode. A
    03 / 07 that no ECU answered with a code list reads as sd.UNANSWERED (codes unknown), Mode 0A as not supported;
    their code lists stay empty."""
    txt = "; ".join(f"{ecu_name(h)}: {', '.join(c) or 'none'}" for h, c in sorted(per_ecu.items()))
    if dtc_undecoded(lines, per_ecu):  # error / truncated / unknown reply: never "none", never a full list
        if txt:
            return f"{txt}; {sd.UNDECODED} the rest (reply incomplete, more codes may be missing; see Raw DTC replies)"
        return f"{sd.UNDECODED} (reply under Raw DTC replies; codes unknown, NOT none)"
    if not txt and mode == "0A":
        return NOT_SUPPORTED_0A
    if not txt and mode in UNANSWERED_MODES:  # an ECU with no codes still answers 43 00 / 47 00: never "none"
        return sd.UNANSWERED
    return txt or "none"


EVAP_MIDS = {
    0x39: 'cap off / 0.150"',
    0x3A: '0.090" leak',
    0x3B: '0.040" leak',
    0x3C: '0.020" leak',
    0x3D: "purge flow",
}  # SAE J1979 OBDMIDs; 0x31-0x38 are EGR/VVT
PA_PER_INH2O = 249.089


def _mag(x):
    return float(getattr(x, "magnitude", x))


def evap_lines(rec, evap):
    """EVAP summary, one line per real test (scan_data.mode06_tests): a split-limit pair (same value, limits
    that meet at one boundary, e.g. one Ford's 0.090" test) is one test that passes at or below the
    boundary, not one PASS row and one FAIL row. evap: [(mid, row index or None, python-OBD test, status)]."""
    tid_of = {(r["mid"], r["index"]): r.get("tid") for r in rec.get("mode06") or []}
    split = {(t["mid"], t["indexes"][0]): t for t in sd.mode06_tests(rec) if t["split"]}
    second = {(t["mid"], t["indexes"][1]) for t in split.values()}
    out = []
    for mid, idx, t, st in evap:
        if idx is not None and (mid, idx) in second:
            continue
        u = str(getattr(t.value, "units", ""))
        v, lo, hi = (_mag(x) for x in (t.value, t.min, t.max))
        inh2o = f" ({v / PA_PER_INH2O:+.2f} inH2O)" if u == "pascal" else ""
        pair = split.get((mid, idx)) if idx is not None else None
        if pair:
            tids = "+".join(f"{tid_of.get((mid, i)) or 0:02X}" for i in pair["indexes"])
            lim = f"passes at or below {pair['boundary']:g} (TIDs {tids}: one test, split limits)"
            st = pair["status"]
        else:
            lim = f"limits {lo:g} to {hi:g}"
        out.append(f"  MID {mid:02X} {EVAP_MIDS[mid]:16s} TID {t.tid:02X}  {v:g} {u}{inh2o}  {lim}  {st}")
    return out


def m6_status(test):
    """PASS / FAIL / NOT RUN for one python-OBD MonitorTest. All-zero value and limits = not run
    (python-OBD's own `passed` calls that a pass). Compares magnitudes so a unit quirk can't hide a FAIL."""
    try:
        v, lo, hi = _mag(test.value), _mag(test.min), _mag(test.max)
    except (TypeError, ValueError):
        return "PASS" if test.passed else "FAIL"
    return sd.m6_status(v, lo, hi)


def scan(e, vehicle_dir, modules=False, all_=False, stamp=None, taken_by=None):
    """Scan through the open session `e` -> (markdown path, json path), or None when the ECU didn't answer 0100.
    modules: also read every make-profile module's trouble codes (#80), after the engine codes. taken_by: the
    command that took this scan when it is not `autodiag scan` (e.g. "clear"), kept as `taken_by` in the record
    and said under the title."""
    stamp = stamp or home.stamp()
    out_dir = vehicle_dir / "scans"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    rec = sd.new_scan(stamp)  # the .json twin: filled from the same values the markdown prints

    def say(s=""):
        print(s)
        report.append(s)

    say(f"# Scan {stamp}")
    if taken_by:
        rec["taken_by"] = taken_by
        say(f"Taken by `autodiag {taken_by}`" + (", before it cleared codes." if taken_by == "clear" else "."))
    batt = " ".join(e.cmd("ATRV"))
    sd.set_battery(rec, batt)
    say(f"Battery: {batt}")
    r = e.cmd("0100", wait=10)
    if not hexbytes(r):
        say(f"ECU did not answer 0100: {r}. Ignition ON? Key fully turned to RUN?")
        return None
    rec["protocol"] = " ".join(e.cmd("ATDP"))
    say(f"Protocol: {rec['protocol']}")
    vin, cal, cvn = read_mode09(e)
    sd.set_vin(rec, vin[-17:] if vin else None)
    say(f"VIN: {vin[-17:] if vin else 'n/a'}")
    sd.set_calibration(rec, cal, cvn)
    say(f"Calibration ID: {format_per_ecu(cal)}")
    say(f"CVN: {format_per_ecu(cvn)}")

    raw = {}
    e.cmd("ATH1")
    for mode, name in [("03", "Stored (confirmed)"), ("07", "Pending"), ("0A", "Permanent")]:
        lines = e.cmd(mode, wait=5)
        raw[mode] = lines
        per_ecu = decode_dtcs(lines)
        unknown = dtc_undecoded(lines, per_ecu) or (mode in UNANSWERED_MODES and not per_ecu)
        sd.set_dtcs(rec, mode, per_ecu, lines, undecoded=unknown)
        say(f"{name:20s} {dtc_text(lines, per_ecu, mode)}")
    e.cmd("ATH0")
    mres = None
    if modules:  # #80: UDS 19 02 from every module on the default bus, through the make profile's guard
        try:
            mres = module_codes.for_scan(e, vehicle_dir, vin=rec["vin"], all_=all_)
        except Exception as ex:  # noqa: BLE001  (a profile or adapter problem must not lose the engine scan)
            mres = {"read": False, "reason": f"stopped: {ex}", "restored": False}  # unknown: assume not
        rec["module_codes"] = module_codes.record(mres)
        report.append("")
        report.extend(module_codes.markdown(mres))

    # python-obd for decoded PIDs, monitors, freeze frame, Mode 6
    say("\n## Readiness monitors & live snapshot")

    at = ["connect"]  # the python-obd section being read; None once all of them were read

    def obd_sections():  # python-obd: returns early when it can't connect; the scan is saved either way
        c = obd_bridge.connect(e, timeout=5)
        try:
            obd_read(c)
        finally:  # also on an error or Ctrl-C: python-obd's own port must not stay open
            c.close()

    def obd_read(c):
        import obd

        if not c.is_connected():
            say(
                f"python-obd could not connect ({c.status()}); raw results above still valid. Readiness, freeze "
                "frame and Mode 06: couldn't read."
            )
            return
        C = obd.commands
        at[0] = "readiness"
        st = c.query(C.STATUS)
        if not st.is_null():
            v = st.value
            sd.set_status(rec, v)
            say(f"MIL (check engine light): {'ON' if v.MIL else 'off'}   DTC count: {v.DTC_count}")
            for k, t in vars(v).items():
                if getattr(t, "available", False):
                    say(f"  {k:32s} {'complete' if t.complete else 'INCOMPLETE'}")
        at[0] = "pids"
        for cmd in [
            C.DISTANCE_SINCE_DTC_CLEAR,
            C.WARMUPS_SINCE_DTC_CLEAR,
            C.TIME_SINCE_DTC_CLEARED,
            C.RUN_TIME_MIL,
            C.DISTANCE_W_MIL,
            C.COOLANT_TEMP,
            C.RPM,
            C.SHORT_FUEL_TRIM_1,
            C.LONG_FUEL_TRIM_1,
            C.SHORT_FUEL_TRIM_2,
            C.LONG_FUEL_TRIM_2,
            C.INTAKE_PRESSURE,
            C.MAF,
            C.FUEL_STATUS,
            C.CONTROL_MODULE_VOLTAGE,
        ]:
            if c.supports(cmd):
                r = c.query(cmd)
                sd.set_pid(rec, cmd.name, r.value)
                say(f"  {cmd.desc:32s} {r.value}")

        at[0] = "freeze_frame"
        say("\n## Freeze frame (mode 02)")
        ff = c.query(C.FREEZE_DTC, force=True)
        sd.set_freeze(rec, dtc=ff.value)
        say(f"  Freeze-frame DTC: {ff.value}")
        for name in [
            "RPM",
            "SPEED",
            "COOLANT_TEMP",
            "ENGINE_LOAD",
            "SHORT_FUEL_TRIM_1",
            "LONG_FUEL_TRIM_1",
            "SHORT_FUEL_TRIM_2",
            "LONG_FUEL_TRIM_2",
            "INTAKE_PRESSURE",
            "FUEL_STATUS",
        ]:
            fc = getattr(C, "DTC_" + name, None)
            if fc is not None:
                r = c.query(fc, force=True)
                if not r.is_null():
                    sd.set_freeze(rec, name=name, value=r.value)
                    say(f"  {name:20s} {r.value}")

        at[0] = "mode06"
        say("\n## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros")
        evap = []
        for cmd in C[6]:
            if cmd is None or not c.supports(cmd):
                continue
            r = c.query(cmd)
            if r.is_null():
                continue
            mid = int(cmd.command[2:4], 16)
            try:  # unit/scaling ID per TID, so readers know which tests are signed
                uas = sd.mode06_uas(r.messages[0].data) if r.messages else {}
            except (AttributeError, IndexError, TypeError):
                uas = {}
            for test in r.value.tests if hasattr(r.value, "tests") else []:
                if test.value is None:
                    continue
                try:
                    row = sd.add_mode06(
                        rec, mid, cmd.desc, test.tid, test.desc, test.value, test.min, test.max, uas=uas.get(test.tid)
                    )
                    st, idx = row["status"], row["index"]
                except (TypeError, ValueError):  # value not a number: keep it in the .md only
                    st, idx = m6_status(test), None
                flag = {"FAIL": "   <-- FAIL", "NOT RUN": "   (not run)"}.get(st, "")
                say(
                    f"  {cmd.desc[:38]:38s} {test.desc[:34]:34s} val={test.value} "
                    f"min={test.min} max={test.max} [MID {mid:02X} TID {test.tid:02X}]{flag}"
                )
                if mid in EVAP_MIDS:
                    evap.append((mid, idx, test, st))
        if evap:  # no "val=" here, so scorecard.py's Mode 06 parser skips these lines
            say("\n## EVAP tests (Mode 06) — leak tests want vacuum at or past the limit; 249 Pa ≈ 1 inH2O")
            for line in evap_lines(rec, evap):
                say(line)
        at[0] = None

    if not obd_bridge.available():
        say(
            f"couldn't read: {NO_OBD}. Readiness, freeze frame and Mode 06 were not read in this scan; the codes "
            "above still stand."
        )
    elif mres is not None and mres.get("restored") is False:
        say(
            "couldn't read: the adapter wasn't confirmed restored after the module read (unplug and replug it). "
            "Readiness, freeze frame and Mode 06 were not read in this scan; the codes above still stand."
        )
    else:
        try:
            obd_sections()
        except Exception as ex:  # noqa: BLE001  (never lose the engine codes already read)
            say(
                f"couldn't read: python-obd stopped ({ex or type(ex).__name__}). Sections from here on were "
                "not read in this scan; the codes above still stand."
            )
    if at[0] is not None:  # sections not read are unknown, not absent: readers must not take them as "none"
        rec["not_read"] = list(
            sd.OBD_SECTIONS[sd.OBD_SECTIONS.index(at[0]) :] if at[0] in sd.OBD_SECTIONS else sd.OBD_SECTIONS
        )
        say(sd.NOT_READ_LINE + ", ".join(rec["not_read"]) + ".")  # so the .md alone keeps it (from_markdown)

    say("\n## Raw DTC replies")
    for m, ln in raw.items():
        say(f"  {m}: {ln}")
    # both twins or neither: a lone .md or .json of an earlier scan moves both to the next free name
    path, jpath = home.write_new_twins(
        out_dir / f"scan_{stamp}.md", {".md": "\n".join(report) + "\n", ".json": sd.dumps(sd.finish(rec))}
    )
    print(f"\nSaved {path}\nSaved {jpath}")
    return path, jpath
