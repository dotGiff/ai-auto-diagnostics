"""`autodiag scan`: read a car's OBD-II computer (ignition ON) and save scans/scan_<stamp>.md plus its .json twin
(schema: autodiag.scan_data). Ported from the old obd_tool.scan.

Reads, all through the guard: battery voltage, 0100, protocol, VIN / calibration ID / CVN (mode 09), stored,
pending and permanent codes (03 / 07 / 0A), and with `modules` every make-profile module's codes (UDS 19 02,
capture.module_codes). Then, decoded by autodiag.j1979: readiness monitors, a live snapshot, freeze frame and
Mode 06 (on-board test results, CAN cars). Then every other Mode 01 PID and Mode 09 info type the car lists as
supported (odometer, engine run time, fuel type, OBD standard, ECU names, monitor run counts...). Every OBD reply is
saved raw with the scan and decoded by autodiag.obd_values where a decoder exists; the rest show as raw only, never
dropped. A value the car doesn't support says "not supported". Low monitor run counts for the car's age get a plain
flag (a hint that the counters were reset, not a verdict). Progress prints per section, since a full
read takes longer on a real car. A stop at any request (Ctrl-C, the adapter going away) saves the scan with
everything read up to then; each value or section not read says "not read (the scan stopped ...)" (unknown), never
none or not supported. Then Ctrl-C stops the command (exit 130) and an adapter error exits 3.

The ECUs that answer 0100 (headers on) are the roster: a stored or pending code read counts as read only when
every ECU on it answered with a code list. Values come from the engine ECU's answer.
"""

from __future__ import annotations

import time

from autodiag import class2_mode06, code_titles, home, j1979, makes, obd_values, vin_check
from autodiag import scan_data as sd
from autodiag.adapter.link import PENDING_WAIT  # seconds to keep listening after 7F xx 78
from autodiag.adapter.session import connect, hexbytes, known_state, no_ecu_text
from autodiag.capture import module_codes, vin_read
from autodiag.makes import gm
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


def late_lines(e, lines):
    """The reply with its late lines. An ECU that said 7F <sid> 78 (response pending) is still working on its answer:
    keep reading (Elm.more) for up to PENDING_WAIT, so the real reply is kept, never shown as a refusal (ticket 43)."""
    more = getattr(e, "more", None)
    end = time.monotonic() + PENDING_WAIT
    while more and sd.awaiting_reply(lines) and time.monotonic() < end and not getattr(e, "out_of_time", False):
        extra = more(min(1.0, max(end - time.monotonic(), 0.05)))
        lines += extra
        if not extra:
            time.sleep(0.05)
    if sd.awaiting_reply(lines) and hasattr(e, "_settled"):
        e._settled = False  # its reply may still come: the next request syncs past it first
    return lines


class Recorder:
    """Sends OBD requests through the open session (so through the guard) with headers on, and keeps every request
    and its reply lines, in order, for the scan record's raw_replies. A request already sent this scan is answered
    from what was kept, so reading every supported value never asks the car twice."""

    def __init__(self, e):
        self.e, self.replies = e, {}

    def cmd(self, c, wait=5):
        if c not in self.replies:
            self.replies[c] = late_lines(self.e, list(self.e.cmd(c, wait=wait)))
        return list(self.replies[c])


UNANSWERED_MODES = ("03", "07")  # no answer here = codes unknown (dtc_undecoded); 0A = not supported
NOT_SUPPORTED_0A = "permanent codes not supported (no ECU answered Mode 0A; cars before about 2010 don't have it)"


def missing(per_ecu, roster, mode):
    """ECUs on the roster (who answered 0100) that sent no code list for a stored / pending read, sorted."""
    return sorted(set(roster or ()) - set(per_ecu)) if mode in UNANSWERED_MODES else []


def dtc_text(lines, per_ecu, mode=None, roster=None, counted=()):
    """One scan line's worth for a mode 03/07/0A reply: 'PCM: P0420; TCM: none', 'none', or couldn't decode. A
    03 / 07 that no ECU answered with a code list reads as sd.UNANSWERED (codes unknown), Mode 0A as not supported;
    their code lists stay empty. roster: the ECUs that answered 0100; a 03 / 07 one of them didn't answer adds
    "no answer from <ECU> (codes unknown)". counted: ECUs silent on 03 whose own 01 01 counts 0 codes
    (sd.none_by_count); the line says that is what was seen."""
    seen = {h: ", ".join(c) or "none" for h, c in per_ecu.items()} | dict.fromkeys(counted, sd.NONE_BY_COUNT)
    txt = "; ".join(f"{ecu_name(h)}: {c}" for h, c in sorted(seen.items()))
    gone = missing(seen, roster, mode)
    if seen and gone:
        txt += f"; {sd.NO_ANSWER_FROM} {', '.join(ecu_name(h) for h in gone)} (codes unknown)"
    if dtc_undecoded(lines, per_ecu):  # error / truncated / unknown reply: never "none", never a full list
        if txt:
            return f"{txt}; {sd.UNDECODED} the rest (reply incomplete, more codes may be missing; see Raw DTC replies)"
        return f"{sd.UNDECODED} (reply under Raw DTC replies; codes unknown, NOT none)"
    if not txt and mode == "0A":
        return NOT_SUPPORTED_0A
    if not txt and mode in UNANSWERED_MODES:  # silence is never "none" here (see none_by_count for 03)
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
    """PIDs (mode "01"), MIDs (mode "06") or info types (mode "09") any ECU lists as supported, following the
    00 / 20 / 40 ... chain while the last one in each block is set. first: the reply lines to <mode>00 if already
    read (headers on). A non-CAN Mode 09 bitmap carries a message number before its 4 bytes."""
    out, base = set(), 0
    while base <= 0xE0:
        lines = first if base == 0 and first is not None else e.cmd(f"{mode}{base:02X}", wait=5)
        got = set()
        for hdr, ms in ecu_messages(lines).items():
            skip = 1 if mode == "09" and header_kind(hdr) == "noncan" else 0
            for p in ms:
                if p[:2] == [int(mode, 16) + 0x40, base]:
                    got |= j1979.supported_bits(base, p[2 + skip : 6 + skip])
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


def read_all(rd, sup01):
    """Every supported Mode 01 PID (sup01: the supported set already read) and every supported Mode 09 info type,
    through the recorder: requests already sent this scan are not sent again. Prints progress per mode; a real car
    takes a few seconds per dozen requests."""
    pids = sorted(p for p in sup01 if p % 0x20)
    print(f"Reading every supported value: Mode 01 ({len(pids)} PIDs)...")
    for pid in pids:
        rd.cmd(f"01{pid:02X}", wait=5)
    its = sorted(i for i in supported(rd, "09", None) if i % 0x20)
    print(f"Reading every supported value: Mode 09 ({len(its)} info types)...")
    for it in its:
        rd.cmd(f"09{it:02X}", wait=5)


DTC_READS = [("03", "Stored (confirmed)"), ("07", "Pending"), ("0A", "Permanent")]
SECTION_TEXT = {  # what a stop message calls what was being read: a scan_data.SCAN_SECTIONS section, or a step
    "start": "the battery voltage and protocol",
    "mode09": "the VIN, calibration ID and CVN (Mode 09)",
    "codes": "the trouble codes",
    "readiness": "readiness",
    "pids": "the live values",
    "freeze_frame": "the freeze frame",
    "mode06": "Mode 06",
    "all_values": "every supported value",
    "modules": "the module codes (--modules)",
    None: "its last adapter command, after every section was read",
}
HEADINGS = {
    "readiness": "\n## Readiness monitors & live snapshot",
    "freeze_frame": "\n## Freeze frame (mode 02)",
    "mode06": "\n## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros",
}
NOT_READ_LABELS = {  # the not-read line a stop leaves under each decoded section's heading
    "readiness": ("readiness", "Readiness monitors"),
    "pids": ("readiness", "Live values"),
    "freeze_frame": ("freeze_frame", "Freeze frame"),
    "mode06": ("mode06", "Mode 6 results"),
}
HEAD_LINES = [
    ("battery", "Battery"),
    ("protocol", "Protocol"),
    ("vin", "VIN"),
    ("calid", "Calibration ID"),
    ("cvn", "CVN"),
]


def error_text(ex):
    """An error as a stop message says it: its message, or its type's name when it has none."""
    return str(ex) or type(ex).__name__


class ScanStopped(Exception):
    """A scan an error stopped part-way (the adapter went away, mostly). Raised after what was read is saved.
    cause: the error; paths: (markdown path, json path) of the partial scan; not_read: the record's not_read ([]:
    every section was read before the stop); reading: what was being read when it stopped, as the stop message says
    it (SECTION_TEXT)."""

    def __init__(self, cause, paths, not_read, reading):
        super().__init__(f"the scan stopped ({error_text(cause)}) while reading {reading}")
        self.cause, self.paths, self.not_read, self.reading = cause, paths, list(not_read), reading


def scan(e, vehicle_dir, modules=False, all_=False, stamp=None, taken_by=None, car=None, check=None):
    """Scan through the open session `e` -> (markdown path, json path), or None when the ECU didn't answer 0100.
    modules: also read every make-profile module's trouble codes (#80), after the engine codes. taken_by: the
    command that took this scan when it is not `autodiag scan` (e.g. "clear"), kept as `taken_by` in the record
    and said under the title. car: a drive.for_car.ForCar that says where the scan goes once the VIN is read;
    vehicle_dir is then only the car named with --vehicle, or None. check(vin): judges the VIN instead of
    vin_check.check, and returns its note; what it raises stops the scan with nothing saved.

    A stop at any request (Ctrl-C, the adapter going away, any error) saves the scan with everything read up to
    then: each value or section not read says sd.NOT_READ (never "none" or "not supported"), not_read lists the
    sections from the one it stopped in, and a code read it left unread is in dtc_undecoded. Then Ctrl-C is raised
    again (KeyboardInterrupt) and any other error as ScanStopped. A Ctrl-C during the --modules read stops the scan
    the same way, after the module codes read so far, and so does an adapter error there (ScanStopped)."""
    stamp = stamp or home.stamp(car.now if car else None)
    out = None  # exactly this file: a scan held in unfiled/
    class2_vin = None  # from a GM truck's own blocks: for finding the car and its make only, never saved
    report = []
    rec = sd.new_scan(stamp)  # the .json twin: filled from the same values the markdown prints
    shown = set()  # what the scan has said so far: HEAD_LINES keys, code modes, "modules", "h:<heading>"
    at = ["mode09"]  # the section being read (scan_data.SCAN_SECTIONS); None once every one was read
    step = "start"  # a step outside the sections being read (SECTION_TEXT): what a stop message names over at[0]
    said = set()  # the sections (at[0]) a line was said in: a stop there leaves "the rest" of it unread
    raw, mres, stop = {}, None, None
    judged = True  # False while `check` decides
    rd = Recorder(e)  # every OBD request from Mode 09 on goes through it (headers on): saved as raw_replies

    def say(s=""):
        print(s)
        report.append(s)
        said.add(at[0])

    def heading(h):  # a heading alone doesn't count as a line said in its section
        if "h:" + h not in shown:
            shown.add("h:" + h)
            print(HEADINGS[h])
            report.append(HEADINGS[h])

    say(f"# Scan {stamp}")
    if taken_by:
        rec["taken_by"] = taken_by
        say(f"Taken by `autodiag {taken_by}`" + (", before it cleared codes." if taken_by == "clear" else "."))

    def decoded_sections(lines0100):
        e.cmd("ATH1")
        print("Reading readiness and live values...")
        sup = supported(rd, "01", lines0100) if lines0100 else set()
        eng = j1979.engine_ecu(lines0100)

        def ask(mode, pid):
            lines = rd.cmd(f"{mode}{pid:02X}" + ("00" if mode == "02" else ""), wait=5)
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
        print("Reading the freeze frame...")
        heading("freeze_frame")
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
        heading("mode06")
        evap = []
        mids = supported(rd, "06", None) if j1979.is_can(lines0100) else set()  # Mode 06 as a service: CAN only
        if (
            not j1979.is_can(lines0100)
            and "J1850 VPW" in (rec.get("protocol") or "").upper()
            and class2_mode06.applies(vehicle_dir, rec.get("vin") or class2_vin)
        ):
            print("Reading GM Class 2 Mode 06...")  # ticket 39: GM's own TIDs, autodiag.class2_mode06
            rec["mode06_class2"] = class2_mode06.read(lambda req: rd.cmd(req, wait=5))
            for line in class2_mode06.markdown(rec["mode06_class2"]):
                say(line)
        todo = sorted(m for m in mids if m % 0x20)
        print(f"Reading Mode 06 ({len(todo)} supported monitors)...")
        for mid in todo:
            lines = rd.cmd(f"06{mid:02X}", wait=5)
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
                except (TypeError, ValueError):  # a value that isn't a number: keep it in the .md only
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
        at[0] = "all_values"
        read_all(rd, sup)
        at[0] = None
        e.cmd("ATH0")

    try:
        batt = " ".join(e.cmd("ATRV"))
        sd.set_battery(rec, batt)
        say(f"Battery: {batt}")
        shown.add("battery")
        r = connect(e, vehicle_dir=vehicle_dir)
        if not hexbytes(r):
            say(f"{' '.join(no_ecu_text(e))} Last reply: {r}.")
            return None
        rec["protocol"] = " ".join(e.cmd("ATDP"))
        say(f"Protocol: {rec['protocol']}")
        shown.add("protocol")
        step = None

        # Mode 09 with headers on, so every protocol's frames can be told apart; each value is kept as it comes in
        print("Reading Mode 09 (VIN, calibration ID, CVN)...")
        e.cmd("ATH1")
        vin = vin_text(rd.cmd("0902", wait=5))
        blocks_vin, back = None, None
        if not vin:
            blocks_vin, back = (
                vin_read.from_engine_computer(e, vehicle_dir)
                if vehicle_dir and (car is None or makes.vehicle_make(vehicle_dir))
                else vin_read.read_blocks(e, gm.PROFILE)  # nobody said which make this is
            )
        try:
            if back is False:
                known_state(e)  # AdapterError when even a reset isn't confirmed: the scan stops here
        finally:  # the wrong car stops here, before anything is saved (C-3), whatever the adapter answers
            if check:
                judged = False
                vin_note = check(vin or blocks_vin)
                judged = True
            else:
                vin_note = vin_check.check(vehicle_dir, vin or blocks_vin) if vehicle_dir else None
            if car:
                car.judge(vin or blocks_vin)
                vehicle_dir, out = car.place()
                class2_vin = blocks_vin
        sd.set_vin(rec, vin[-17:] if vin else None)
        # printed with the last 6 only (audit B-4); this line of the saved .md and the .json keep it whole (readers and
        # the scorecard's vin_match read it back from the .md). The decoded 09 02 row shows the last 6 everywhere.
        # A VIN from a GM truck's own blocks is for the check only: the saved scan says n/a, as Mode 09 did.
        print(f"VIN: {vin_check.masked((vin or blocks_vin or '')[-17:]) or 'n/a'}")
        report.append(f"VIN: {vin[-17:] if vin else 'n/a'}")
        said.add(at[0])
        if vin_note:
            print(vin_note)  # printed, not saved: the .md keeps the car's own replies
        shown.add("vin")
        if back is not None:
            e.cmd("ATH1")  # reading the blocks leaves headers off
        cal = {h: [t for t in calid_text(r) if t] for h, r in mode09_records(rd.cmd("0904", wait=5), 0x04, 16).items()}
        sd.set_calibration(rec, cal, {})
        say(f"Calibration ID: {format_per_ecu(cal)}")
        shown.add("calid")
        cvn = {h: cvn_text(r) for h, r in mode09_records(rd.cmd("0906", wait=5), 0x06, 4).items()}
        sd.set_calibration(rec, cal, cvn)
        say(f"CVN: {format_per_ecu(cvn)}")
        shown.add("cvn")

        at[0] = "codes"
        lines0100 = rd.cmd("0100", wait=5)  # headers on: who answers is the roster for the code reads
        roster = roster_of(lines0100)
        for mode, name in DTC_READS:
            lines = e.cmd(mode, wait=5)
            raw[mode] = lines
            per_ecu = decode_dtcs(lines)
            counted = set()
            if mode == "03" and any(h.startswith(sd.MAY_STAY_SILENT) for h in missing(per_ecu, roster, mode)):
                counted = sd.none_by_count(lines, rd.cmd("0101", wait=5)) & roster
            read = {**per_ecu, **{h: [] for h in counted}}
            unknown = (
                dtc_undecoded(lines, per_ecu)
                or (mode in UNANSWERED_MODES and not read)
                or bool(missing(read, roster, mode))
            )
            sd.set_dtcs(rec, mode, read, lines, undecoded=unknown)
            say(f"{name:20s} {dtc_text(lines, per_ecu, mode, roster, counted)}")
            shown.add(mode)
        at[0] = "readiness"
        e.cmd("ATH0")
        if modules:  # #80: UDS 19 02 from every module on the default bus, through the make profile's guard
            step = "modules"
            try:
                mres = module_codes.for_scan(e, vehicle_dir, vin=rec["vin"] or class2_vin, all_=all_)
            except Exception as ex:  # noqa: BLE001  (a profile or adapter problem must not lose the engine scan)
                mres = {"read": False, "reason": f"stopped: {error_text(ex)}", "restored": False}  # unknown: assume not
                if isinstance(ex, OSError):
                    mres["adapter_error"] = ex
            rec["module_codes"] = module_codes.record(mres)
            report.append("")
            report.extend(module_codes.markdown(mres))
            shown.add("modules")
            if mres.get("interrupted"):  # Ctrl-C during the module read: the module read kept it, the scan stops
                raise KeyboardInterrupt
            if mres.get("adapter_error"):  # the adapter went away during the module read: the scan stops too
                raise mres["adapter_error"]
            step = None

        # our own J1979 decoders (autodiag.j1979): readiness, live values, freeze frame, Mode 06
        heading("readiness")
        if mres is not None and mres.get("restored") is False:
            say(
                "couldn't read: the adapter wasn't confirmed restored after the module read (unplug and replug "
                "it). Readiness, freeze frame and Mode 06 were not read in this scan; the codes above still stand."
            )
        else:
            decoded_sections(lines0100)
    except vin_check.VinMismatch:  # not this folder's car: nothing is saved
        raise
    except (KeyboardInterrupt, Exception) as ex:  # noqa: BLE001  (any stop: save what was read, then raise it)
        if not judged:
            raise
        stop = ex

    reading = SECTION_TEXT[step or at[0]]
    partly = at[0] in said  # a line of the section it stopped in was said before the stop
    if stop is not None:
        why = "stopped (Ctrl-C)" if isinstance(stop, KeyboardInterrupt) else f"the read stopped ({error_text(stop)})"
        rec["stopped"] = sd.STOPPED_CTRL_C if isinstance(stop, KeyboardInterrupt) else error_text(stop)
        codes_read = all(m in shown for m, _ in DTC_READS)
        if step is None and at[0] is None:  # every section was read: nothing is missing
            say(f"couldn't read: {why} at {reading}. Everything was read and is saved.")
        else:
            say(
                f"couldn't read: {why} while reading {reading}. What was read is saved"
                + (
                    "; the rest was not read in this scan, and the codes above still stand."
                    if codes_read
                    else "; the rest was not read in this scan."
                )
            )
        for key, label in HEAD_LINES:
            if key not in shown:
                say(f"{label}: {sd.NOT_READ}")
        for mode, name in DTC_READS:
            if mode not in shown:  # unknown, not "none": a clear must not take it as read
                sd.set_dtcs(rec, mode, {}, undecoded=True)
                say(f"{name:20s} {sd.NOT_READ}")
        if modules and "modules" not in shown:
            mres = {"read": False, "reason": "the scan stopped before they were read"}
            rec["module_codes"] = module_codes.record(mres)
            report.append("")
            report.extend(module_codes.markdown(mres))
    if at[0] is not None:  # sections not read are unknown, not absent: readers must not take them as "none"
        rec["not_read"] = sd.SCAN_SECTIONS[sd.SCAN_SECTIONS.index(at[0]) :]
        if stop is not None:
            for sec, (h, label) in NOT_READ_LABELS.items():
                if sec in rec["not_read"]:
                    heading(h)
                    say(f"  {label}{' (the rest)' if sec == at[0] and partly else ''}: {sd.NOT_READ}")
        say(sd.NOT_READ_LINE + ", ".join(rec["not_read"]) + ".")  # so the .md alone keeps it (from_markdown)

    say("\n## Raw DTC replies")
    for m, ln in raw.items():
        say(f"  {m}: {ln}")
    rec["raw_replies"] = rd.replies  # what was read, even when a read stopped: never dropped
    sd.finish(rec)  # derived fields, the decoded values among them (obd_values.derive)
    lines = obd_values.markdown(rec)
    cut = lines.index(obd_values.RAW_HEADING)
    for line in lines[:cut]:
        say(line)
    report.extend(lines[cut:])  # saved, not printed: one line per request
    print("(Raw replies to every request are in the saved scan.)")
    if car and (vehicle_dir is None or not car.facts):  # it stopped before it knew where to save
        if not car.facts:
            car.judge(None)
        vehicle_dir, out = car.place()
    out = out or vehicle_dir / "scans" / f"scan_{stamp}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    # both twins or neither: a lone .md or .json of an earlier scan moves both to the next free name
    path, jpath = home.write_new_twins(out, {".md": "\n".join(report) + "\n", ".json": sd.dumps(rec)})
    print(f"\nSaved {path}\nSaved {jpath}")
    if isinstance(stop, KeyboardInterrupt):
        raise stop
    if stop is not None:
        raise ScanStopped(stop, (path, jpath), rec.get("not_read") or [], reading) from stop
    return path, jpath
