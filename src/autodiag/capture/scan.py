"""`autodiag scan`: read a car's OBD-II computer (ignition ON) and save scans/scan_<stamp>.md plus its .json twin
(schema: autodiag.scan_data). Ported from the old obd_tool.scan.

Reads, all through the guard: battery voltage, 0100, protocol, VIN / calibration ID / CVN (mode 09), stored,
pending and permanent codes (03 / 07 / 0A), and with `modules` every make-profile module's codes (UDS 19 02,
capture.module_codes). Then, decoded by autodiag.j1979: readiness monitors, a live snapshot, freeze frame and
Mode 06 (on-board test results, CAN cars). Sections not read are listed as not read (unknown), never as none.

The ECUs that answer 0100 (headers on) are the roster: a stored or pending code read counts as read only when
every ECU on it answered with a code list. Values come from the engine ECU's answer.
"""

from __future__ import annotations

from autodiag import code_titles, home, j1979
from autodiag import scan_data as sd
from autodiag.adapter.session import hexbytes
from autodiag.capture import module_codes
from autodiag.scan_data import decode_dtcs, dtc_undecoded, ecu_messages, ecu_name, header_kind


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


def missing(per_ecu, roster, mode):
    """ECUs on the roster (who answered 0100) that sent no code list for a stored / pending read, sorted."""
    return sorted(set(roster or ()) - set(per_ecu)) if mode in UNANSWERED_MODES else []


def dtc_text(lines, per_ecu, mode=None, roster=None):
    """One scan line's worth for a mode 03/07/0A reply: 'PCM: P0420; TCM: none', 'none', or couldn't decode. A
    03 / 07 that no ECU answered with a code list reads as sd.UNANSWERED (codes unknown), Mode 0A as not supported;
    their code lists stay empty. roster: the ECUs that answered 0100; a 03 / 07 one of them didn't answer adds
    "no answer from <ECU> (codes unknown)"."""
    txt = "; ".join(f"{ecu_name(h)}: {', '.join(c) or 'none'}" for h, c in sorted(per_ecu.items()))
    gone = missing(per_ecu, roster, mode)
    if per_ecu and gone:
        txt += f"; {sd.NO_ANSWER_FROM} {', '.join(ecu_name(h) for h in gone)} (codes unknown)"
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


def roster_of(lines0100):
    """ECU headers that answered 0100 (41 00) with headers on."""
    return {h for h, ms in ecu_messages(lines0100).items() if any(p[:2] == [0x41, 0x00] for p in ms)}


def supported(e, mode, first):
    """PIDs (mode "01") or MIDs (mode "06") any ECU lists as supported, following the 00 / 20 / 40 ... chain while
    the last one in each block is set. first: the reply lines to <mode>00 if already read (headers on)."""
    out, base = set(), 0
    while base <= 0xE0:
        lines = first if base == 0 and first is not None else e.cmd(f"{mode}{base:02X}", wait=5)
        got = set()
        for ms in ecu_messages(lines).values():
            for p in ms:
                if p[:2] == [int(mode, 16) + 0x40, base]:
                    got |= j1979.supported_bits(base, p[2:6])
        out |= got
        if base + 0x20 not in got:
            break
        base += 0x20
    return out


def evap_lines(rec, evap):
    """EVAP summary, one line per real test (scan_data.mode06_tests): a split-limit pair (same value, limits
    that meet at one boundary, e.g. one Ford's 0.090" test) is one test that passes at or below the
    boundary, not one PASS row and one FAIL row. evap: [(mid, row index or None, j1979.MonitorTest, status)]."""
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
    """PASS / FAIL / NOT RUN for one j1979.MonitorTest. All-zero value and limits = not run. Compares magnitudes so a
    unit quirk can't hide a FAIL."""
    return sd.m6_status(_mag(test.value), _mag(test.min), _mag(test.max))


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
    lines0100 = e.cmd("0100", wait=5)  # headers on: who answers is the roster for the code reads
    roster = roster_of(lines0100)
    for mode, name in [("03", "Stored (confirmed)"), ("07", "Pending"), ("0A", "Permanent")]:
        lines = e.cmd(mode, wait=5)
        raw[mode] = lines
        per_ecu = decode_dtcs(lines)
        unknown = (
            dtc_undecoded(lines, per_ecu)
            or (mode in UNANSWERED_MODES and not per_ecu)
            or bool(missing(per_ecu, roster, mode))
        )
        sd.set_dtcs(rec, mode, per_ecu, lines, undecoded=unknown)
        say(f"{name:20s} {dtc_text(lines, per_ecu, mode, roster)}")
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

    # our own J1979 decoders (autodiag.j1979): readiness, live values, freeze frame, Mode 06
    say("\n## Readiness monitors & live snapshot")

    at = ["readiness"]  # the section being read; None once all of them were read

    def decoded_sections():
        e.cmd("ATH1")
        sup = supported(e, "01", lines0100) if lines0100 else set()
        eng = j1979.engine_ecu(lines0100)

        def ask(mode, pid):
            lines = e.cmd(f"{mode}{pid:02X}" + ("00" if mode == "02" else ""), wait=5)
            return j1979.answer(lines, eng, int(mode, 16) + 0x40, pid)

        if 0x01 in sup:
            d = ask("01", 0x01)
            if d is not None:
                v = j1979.readiness(d)
                sd.set_status(rec, v)
                say(f"MIL (check engine light): {'ON' if v.mil else 'off'}   DTC count: {v.dtc_count}")
                for k, done in v.monitors.items():
                    say(f"  {k:32s} {'complete' if done else 'INCOMPLETE'}")
        at[0] = "pids"
        for name, desc in sd.PID_DESC.items():
            pid = j1979.SCAN_PIDS[name][0]
            if pid in sup:
                d = ask("01", pid)
                value = None if d is None else j1979.pid_value(name, d)
                sd.set_pid(rec, name, value)
                say(f"  {desc:32s} {value}")

        at[0] = "freeze_frame"
        say("\n## Freeze frame (mode 02)")
        d = ask("01", 0x02)
        ff = None if d is None else j1979.freeze_dtc(d, code_titles.title)
        sd.set_freeze(rec, dtc=ff)
        say(f"  Freeze-frame DTC: {ff}")
        for name in sd.FREEZE_PIDS:
            pid = j1979.SCAN_PIDS[name][0]
            d = ask("02", pid)
            if d is not None and len(d) > j1979.DATA_BYTES[pid]:
                d = d[1:]  # the frame number (00) J1979 puts before the data
            value = None if d is None else j1979.pid_value(name, d)
            if value is not None:
                sd.set_freeze(rec, name=name, value=value)
                say(f"  {name:20s} {value}")

        at[0] = "mode06"
        say("\n## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros")
        evap = []
        mids = supported(e, "06", None) if j1979.is_can(lines0100) else set()  # Mode 06 as a service: CAN only
        for mid in sorted(m for m in mids if m % 0x20):
            lines = e.cmd(f"06{mid:02X}", wait=5)
            d = j1979.answer(lines, eng, 0x46, mid)
            if d is None:
                d = j1979.answer(lines, None, 0x46, mid)
            if d is None:
                continue
            mid_name = sd.MID_NAMES.get(mid, f"MID {mid:02X}")
            for test in j1979.monitor_tests([mid] + d):
                try:
                    row = sd.add_mode06(
                        rec, mid, mid_name, test.tid, test.desc, test.value, test.min, test.max, uas=test.uas
                    )
                    st, idx = row["status"], row["index"]
                except (TypeError, ValueError):  # value not a number (an on/off test): keep it in the .md only
                    st, idx = m6_status(test), None
                flag = {"FAIL": "   <-- FAIL", "NOT RUN": "   (not run)"}.get(st, "")
                say(
                    f"  {mid_name[:38]:38s} {test.desc[:34]:34s} val={test.value} "
                    f"min={test.min} max={test.max} [MID {mid:02X} TID {test.tid:02X}]{flag}"
                )
                if mid in EVAP_MIDS:
                    evap.append((mid, idx, test, st))
        if evap:  # no "val=" here, so scorecard.py's Mode 06 parser skips these lines
            say("\n## EVAP tests (Mode 06) — leak tests want vacuum at or past the limit; 249 Pa ≈ 1 inH2O")
            for line in evap_lines(rec, evap):
                say(line)
        at[0] = None
        e.cmd("ATH0")

    if mres is not None and mres.get("restored") is False:
        say(
            "couldn't read: the adapter wasn't confirmed restored after the module read (unplug and replug it). "
            "Readiness, freeze frame and Mode 06 were not read in this scan; the codes above still stand."
        )
    else:
        try:
            decoded_sections()
        except Exception as ex:  # noqa: BLE001  (never lose the engine codes already read)
            say(
                f"couldn't read: the read stopped ({ex or type(ex).__name__}). Sections from here on were "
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
