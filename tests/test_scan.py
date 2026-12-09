"""`autodiag scan` (capture/scan.py) against fake adapters: no real adapter or car.

Ported from the old repo: tests/test_scan_data.py's live-scan section (fakes and LiveScanPath) and
tests/test_obd_tool.py's ParseFrames, DecodeDtcsAllProtocols, VinAndMode09 (minus the clear-reply check, which
moves with `clear`), ScanEndToEnd and ReviewErrorReplies. Not ported here: RawGuardAllowList and RawKeyOff (slice
3, test_guard.py / test_raw.py), ScorecardUndecoded, ReviewConsumers, ReviewPartialDecodes, ReviewRound3Undecoded and
ReviewFixCheckPermanent (they test analysis modules; they move with their slices), LoggerAllProtocols and
ReviewLeakHunt (test_log.py, test_leak_hunt.py).
"""

import contextlib
import importlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from autodiag import scan_data as sd
from autodiag.capture import scan as scan_mod

FIX = Path(__file__).resolve().parent / "fixtures" / "scan_data"
SYNTH = "scan_2026-12-02_0900"  # synthetic: two ECUs, multi-frame, newest format
# python-OBD is the optional [obd] extra ([dev] installs it). Without it a scan still reads and saves the codes, so
# only the tests of what python-OBD adds (readiness, PIDs, freeze frame, Mode 06) are skipped.
HAS_OBD = importlib.util.find_spec("obd") is not None
needs_obd = pytest.mark.skipif(not HAS_OBD, reason="needs python-OBD (the [obd] extra)")


VIN = "1D4GP00R5" + "5B123456"  # the ELM327 datasheet example, split so the VIN check skips it


def crc_j1850(data):
    crc = 0xFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def hx(bs):
    return " ".join(f"{b:02X}" for b in bs)


def j1850(ecu, data):
    b = [0x48, 0x6B, ecu] + data
    return hx(b + [crc_j1850(b)])


def iso9141(ecu, data):
    b = [0x48, 0x6B, ecu] + data
    return hx(b + [sum(b) & 0xFF])


def kwp(ecu, data):
    b = [0x80 | len(data), 0xF1, ecu] + data
    return hx(b + [sum(b) & 0xFF])


def can29(ecu, frame):
    return hx([0x18, 0xDA, 0xF1, ecu] + frame)


def can11(hdr, frame):
    return f"{hdr} " + hx(frame)


def nc_vin(wrap, ecu=0x10):
    """Non-CAN 0902 reply: 5 lines, 3 pad bytes then the VIN, 4 bytes per line."""
    body = [0, 0, 0] + [ord(c) for c in VIN]
    return [wrap(ecu, [0x49, 0x02, n + 1] + body[4 * n : 4 * n + 4]) for n in range(5)]


def can_vin(frame_of):
    p = [0x49, 0x02, 0x01] + [ord(c) for c in VIN]  # 20 bytes: first frame + 2 consecutive
    return [frame_of([0x10, len(p)] + p[:6]), frame_of([0x21] + p[6:13]), frame_of([0x22] + p[13:20])]


SYNTH_VIN = "1TESTVIN00X123456"  # synthetic
ELM = {  # ELM/STN command -> reply lines, as the adapter returns them
    "ATRV": ["14.4V"],
    "0100": ["41 00 BE 3F A8 13"],
    "ATDP": ["AUTO, ISO 15765-4 (CAN 11/500)"],
    "0902": [
        "7E8 10 14 49 02 01 " + " ".join(f"{ord(c):02X}" for c in SYNTH_VIN[:3]),  # ATH1, ISO-TP
        "7E8 21 " + " ".join(f"{ord(c):02X}" for c in SYNTH_VIN[3:10]),
        "7E8 22 " + " ".join(f"{ord(c):02X}" for c in SYNTH_VIN[10:]),
    ],
    "0904": ["7E8 10 13 49 04 01 54 45 53", "7E8 21 54 43 41 4C 2D 50 43", "7E8 22 4D 2D 30 30 30 31 00"],
    "0906": ["7E8 07 49 06 01 1A 2B 3C 4D"],
    "03": ["7E8 06 43 02 04 30 04 57", "7E9 10 08 43 03 07 00 07 31", "7E9 21 07 41 00 00 00 00 00"],
    "07": ["7E8 06 47 02 04 30 04 57", "7E9 04 47 01 07 31"],
    "0A": ["7E8 10 08 4A 03 04 55 04 30", "7E8 21 04 57 00 00 00 00 00", "7E9 02 4A 00"],
}
# Mode 06 raw test records [MID, TID, UAS, value(2), min(2), max(2)], decoded by python-OBD's own decoder
M06 = {
    0x01: [[0x01, 0x01, 0x0A, 0x0E, 0x66, 0x00, 0x00, 0xFF, 0xFF], [0x01, 0x85, 0x10, 0, 22, 0, 0, 0x01, 0x2C]],
    0x22: [[0x22, 0x83, 0x24, 0, 148, 0, 0, 0, 115]],
    0x3A: [
        [0x3A, 0x80, 0xFE, 0xFD, 0xF6, 0xF8, 0x36, 0x7F, 0xFF],
        [0x3A, 0x81, 0xFE, 0, 0, 0, 0, 0, 0],
        [0x3A, 0x82, 0xFE, 0xFD, 0xF6, 0x80, 0x00, 0xF8, 0x36],
    ],
    0xA2: [[0xA2, 0x0B, 0x24, 0, 0, 0, 0, 0xFF, 0xFF], [0xA2, 0x0C, 0x24, 0, 3, 0, 0, 0xFF, 0xFF]],
    0xA3: [[0xA3, 0x0B, 0x24, 0, 0, 0, 0, 0xFF, 0xFF], [0xA3, 0x0C, 0x24, 0, 0, 0, 0, 0xFF, 0xFF]],
}


class FakeElm:
    port, baud = "/dev/fake", 115200

    def cmd(self, c, wait=5.0):
        return list(ELM.get(c, []))

    def close(self):
        pass


def fake_obd_responses():
    import obd

    R = importlib.import_module("obd.OBDResponse")
    from obd.decoders import parse_monitor_test

    Q, C = obd.Unit.Quantity, obd.commands
    st = R.Status()
    st.MIL, st.DTC_count, st.ignition_type = True, 5, "spark"
    for name, done in [
        ("MISFIRE_MONITORING", True),
        ("FUEL_SYSTEM_MONITORING", True),
        ("COMPONENT_MONITORING", True),
        ("CATALYST_MONITORING", True),
        ("EVAPORATIVE_SYSTEM_MONITORING", False),
        ("OXYGEN_SENSOR_MONITORING", True),
        ("OXYGEN_SENSOR_HEATER_MONITORING", True),
        ("EGR_VVT_SYSTEM_MONITORING", True),
    ]:
        setattr(st, name, R.StatusTest(name, True, done))
    resp = {
        C.STATUS: st,
        C.DISTANCE_SINCE_DTC_CLEAR: Q(312, "kilometer"),
        C.WARMUPS_SINCE_DTC_CLEAR: Q(14, "count"),
        C.TIME_SINCE_DTC_CLEARED: Q(420, "minute"),
        C.DISTANCE_W_MIL: Q(40, "kilometer"),
        C.COOLANT_TEMP: Q(21, "degree_Celsius"),
        C.RPM: Q(0.0, "revolutions_per_minute"),
        C.CONTROL_MODULE_VOLTAGE: Q(12.6, "volt"),
        C.FUEL_STATUS: ("", ""),
        C.FREEZE_DTC: ("P0700", "Transmission Control System Malfunction"),
        C.DTC_RPM: Q(1800.0, "revolutions_per_minute"),
        C.DTC_COOLANT_TEMP: Q(88, "degree_Celsius"),
    }
    for mid, recs in M06.items():
        mon = R.Monitor()
        for b in recs:
            mon.add_test(parse_monitor_test(bytearray(b), mon))
        resp[next(c for c in C[6] if c is not None and int(c.command[2:4], 16) == mid)] = mon
    return resp


class FakeMsg:
    def __init__(self, data):
        self.data = bytearray(data)


class FakeResp:
    def __init__(self, value, messages=()):
        self.value = value
        self.messages = list(messages)

    def is_null(self):
        return self.value is None


class FakeOBD:
    def __init__(self, *a, **k):
        self.resp = fake_obd_responses()

    def is_connected(self):
        return True

    def supports(self, cmd):
        return cmd in self.resp

    def query(self, cmd, force=False):
        raw = M06.get(int(cmd.command[2:4], 16)) if cmd.command[:2] == b"06" else None
        return FakeResp(self.resp.get(cmd), [FakeMsg([0x46] + [x for rec in raw for x in rec])] if raw else ())

    def close(self):
        pass


def run_fake_scan(out_dir, elm=None, obd_cls=None, **kw):
    """The old obd_tool.scan() run: now capture.scan.scan(e, vehicle_dir) with the vehicle folder `out_dir`."""
    fake = mock.patch("obd.OBD", obd_cls or FakeOBD) if HAS_OBD else contextlib.nullcontext()
    with fake, contextlib.redirect_stdout(io.StringIO()):
        md, js = scan_mod.scan(elm or FakeElm(), Path(out_dir), **kw)
    return md, js


class LiveScanPath(unittest.TestCase):
    """scan() against a fake adapter: the .json holds exactly what the .md shows."""

    @needs_obd
    def test_json_matches_its_markdown(self):
        with tempfile.TemporaryDirectory() as t:
            md, js = run_fake_scan(t)
            live = json.loads(js.read_text(encoding="utf-8"))
            conv = sd.from_markdown(md.read_text(encoding="utf-8"), md.name)
            self.assertEqual(live.pop("source"), "obd_tool")
            conv.pop("source")
            # unit/scaling IDs come only from the live raw reply (the .md never had them)
            uas = [(r.pop("uas"), r.pop("signed")) for r in live["mode06"]]
            self.assertIn((0xFE, True), uas)  # 0x3A evap: signed pascal
            self.assertIn((0x0A, False), uas)  # 0x01: unsigned millivolt
            self.assertTrue(all("uas" not in r for r in conv["mode06"]))
            self.assertEqual(live, conv)
            self.assertEqual(live["vin_last6"], "123456")
            self.assertEqual(live["since_clear"], {"distance_km": 312.0, "warmups": 14, "minutes": 420.0})
            self.assertEqual(live["freeze_frame"]["pids"]["RPM"], {"value": 1800.0, "units": "revolutions_per_minute"})

    @needs_obd
    def test_markdown_unchanged_for_readers(self):
        """The .md the fake scan writes is byte-for-byte the frozen fixture (minus the stamp)."""
        with tempfile.TemporaryDirectory() as t:
            md, _ = run_fake_scan(t)
            stamp = md.stem[5:]
            got = md.read_text(encoding="utf-8").replace(stamp, "2026-12-02_0900")
            self.assertEqual(got, (FIX / f"{SYNTH}.md").read_text(encoding="utf-8"))


class ParseFrames(unittest.TestCase):
    def test_each_shape(self):
        self.assertEqual(sd.parse_frame("7E8 06 43 02 04 30 04 57"), ("7E8", [6, 0x43, 2, 4, 0x30, 4, 0x57]))
        self.assertEqual(
            sd.parse_frame("18 DA F1 10 06 43 02 01 33 04 20"), ("18DAF110", [6, 0x43, 2, 1, 0x33, 4, 0x20])
        )
        self.assertEqual(
            sd.parse_frame(j1850(0x10, [0x43, 1, 0x33, 4, 0x20, 0, 0])), ("486B10", [0x43, 1, 0x33, 4, 0x20, 0, 0])
        )
        for status in ("NO DATA", "SEARCHING...", "BUS INIT: ...OK", "CAN ERROR", "?"):
            self.assertIsNone(sd.parse_frame(status))

    def test_kwp_header_ignores_length_bits(self):
        """A KWP ECU's format byte changes with message length; its frames still key as one ECU."""
        lines = [kwp(0x10, [0x7F, 0x03, 0x78]), kwp(0x10, [0x43, 0x01, 0x33, 0, 0, 0, 0])]
        self.assertEqual(sd.decode_dtcs(lines), {"80F110": ["P0133"]})

    def test_ecu_names_by_address(self):
        self.assertEqual(sd.ecu_name("7E8"), "PCM")
        self.assertEqual(sd.ecu_name("18DAF110"), "PCM")
        self.assertEqual(sd.ecu_name("18DAF118"), "TCM")
        self.assertEqual(sd.ecu_name("486B10"), "PCM")
        self.assertEqual(sd.ecu_name("486B11"), "486B11")  # unknown address keeps its header


class DecodeDtcsAllProtocols(unittest.TestCase):
    """#39: before the fix these all decoded to {} and the scan printed 'none'."""

    def test_issue_examples(self):
        self.assertEqual(sd.decode_dtcs(["18 DA F1 10 06 43 02 01 33 04 20"]), {"18DAF110": ["P0133", "P0420"]})
        self.assertEqual(sd.decode_dtcs(["48 6B 10 43 01 33 04 20 00 00 7A"]), {"486B10": ["P0133", "P0420"]})

    def test_can11_unchanged(self):
        lines = ["7E8 06 43 02 04 30 04 57", "7E9 10 08 43 03 07 00 07 31", "7E9 21 07 41 00 00 00 00 00"]
        self.assertEqual(sd.decode_dtcs(lines), {"7E8": ["P0430", "P0457"], "7E9": ["P0700", "P0731", "P0741"]})

    def test_can29_multi_frame_two_ecus(self):
        lines = [
            can29(0x10, [0x10, 0x0A, 0x43, 0x04, 0x01, 0x71, 0x01, 0x74]),
            can29(0x10, [0x21, 0x03, 0x00, 0x04, 0x20, 0, 0, 0]),
            can29(0x18, [0x02, 0x43, 0x00]),
        ]
        self.assertEqual(sd.decode_dtcs(lines), {"18DAF110": ["P0171", "P0174", "P0300", "P0420"], "18DAF118": []})

    def test_noncan_three_codes_per_line_many_lines(self):
        for wrap in (j1850, iso9141, kwp):
            with self.subTest(wrap=wrap.__name__):
                lines = [
                    wrap(0x10, [0x43, 0x01, 0x71, 0x01, 0x74, 0x03, 0x00]),
                    wrap(0x10, [0x43, 0x04, 0x42, 0x00, 0x00, 0x00, 0x00]),
                ]
                self.assertEqual(
                    sd.decode_dtcs(lines),
                    {"486B10" if wrap is not kwp else "80F110": ["P0171", "P0174", "P0300", "P0442"]},
                )

    def test_noncan_no_codes_is_none_not_undecoded(self):
        lines = [j1850(0x10, [0x47, 0, 0, 0, 0, 0, 0])]
        self.assertEqual(sd.decode_dtcs(lines), {"486B10": []})
        self.assertFalse(sd.dtc_undecoded(lines))

    def test_unreadable_reply_is_undecoded_not_none(self):
        """Data arrived but nothing decoded (e.g. a reply shape this parser doesn't know): never 'none'."""
        for lines in (["43 01 33 04 20"], ["7E8 05 99 01 02 03 04"]):
            with self.subTest(lines=lines):
                self.assertEqual(sd.decode_dtcs(lines), {})
                self.assertTrue(sd.dtc_undecoded(lines))

    def test_no_data_and_refusal_are_not_undecoded(self):
        self.assertFalse(sd.dtc_undecoded(["NO DATA"]))
        self.assertFalse(sd.dtc_undecoded(["SEARCHING...", "NO DATA"]))
        self.assertFalse(sd.dtc_undecoded(["BUS INIT: ...OK", j1850(0x10, [0x43, 0, 0, 0, 0, 0, 0])]))
        self.assertFalse(sd.dtc_undecoded(["7E8 03 7F 0A 11"]))  # mode 0A not supported (older CAN car)

    def test_set_dtcs_keeps_real_header_and_flag(self):
        rec = sd.new_scan("2026-12-02_1200")
        lines = ["18 DA F1 10 06 43 02 01 33 04 20"]
        sd.set_dtcs(rec, "03", sd.decode_dtcs(lines), lines)
        self.assertEqual(rec["ecus"]["PCM"]["header"], "18DAF110")
        self.assertEqual(rec["codes"]["stored"], ["P0133", "P0420"])
        sd.set_dtcs(rec, "07", {}, ["43 01 33"], undecoded=True)
        self.assertEqual(rec["dtc_undecoded"], ["07"])

    def test_markdown_round_trip_keeps_undecoded(self):
        md = (
            "# Scan 2026-12-02_1200\nStored (confirmed)   couldn't decode (reply under Raw DTC replies; codes "
            "unknown, NOT none)\nPending              PCM: P0420\n"
        )
        rec = sd.from_markdown(md)
        self.assertEqual(rec["dtc_undecoded"], ["03"])
        self.assertEqual(rec["codes"]["pending"], ["P0420"])


class VinAndMode09(unittest.TestCase):
    """#39: the VIN joined every line and kept each line's 49 02 0N (0x49 = 'I')."""

    def test_vin_every_protocol(self):
        cases = {
            "can11": can_vin(lambda f: can11("7E8", f)),
            "can29": can_vin(lambda f: can29(0x10, f)),
            "j1850": nc_vin(j1850),
            "iso9141": nc_vin(iso9141),
            "kwp": nc_vin(kwp),
        }
        for name, lines in cases.items():
            with self.subTest(name):
                self.assertEqual(scan_mod.vin_text(lines), VIN)

    def test_vin_lines_out_of_order(self):
        lines = nc_vin(j1850)
        self.assertEqual(scan_mod.vin_text(lines[::-1]), VIN)

    def test_no_vin(self):
        self.assertIsNone(scan_mod.vin_text(["NO DATA"]))

    def test_cvn_noncan(self):
        lines = [j1850(0x10, [0x49, 0x06, 0x01, 0x1A, 0x2B, 0x3C, 0x4D])]
        self.assertEqual(scan_mod.cvn_text(scan_mod.mode09_records(lines, 0x06, 4)["486B10"]), ["1A2B3C4D"])

    def test_dtc_text(self):
        self.assertEqual(scan_mod.dtc_text(["NO DATA"], {}), "none")
        self.assertTrue(scan_mod.dtc_text(["43 01 33 04 20"], {}).startswith("couldn't decode"))
        lines = ["18 DA F1 10 06 43 02 01 33 04 20"]
        self.assertEqual(scan_mod.dtc_text(lines, sd.decode_dtcs(lines)), "PCM: P0133, P0420")


class ScanEndToEnd(unittest.TestCase):
    """scan() on a J1850 car and a 29-bit CAN car (fake adapter): codes and VIN in .md and .json."""

    def run_scan(self, replies):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(ELM, replies, clear=True):
            md, js = run_fake_scan(t)
            return md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))

    def test_j1850_and_can29(self):
        cars = {
            "j1850": {
                "ATRV": ["12.4V"],
                "0100": ["41 00 BE 3F A8 13"],
                "ATDP": ["SAE J1850 VPW"],
                "0902": nc_vin(j1850),
                "03": [
                    j1850(0x10, [0x43, 0x01, 0x71, 0x01, 0x74, 0x03, 0x00]),
                    j1850(0x10, [0x43, 0x04, 0x20, 0x00, 0x00, 0x00, 0x00]),
                ],
                "07": [j1850(0x10, [0x47, 0x04, 0x42, 0x00, 0x00, 0x00, 0x00])],
                "0A": ["NO DATA"],
            },
            "can29": {
                "ATRV": ["12.4V"],
                "0100": ["41 00 BE 3F A8 13"],
                "ATDP": ["ISO 15765-4 (CAN 29/500)"],
                "0902": can_vin(lambda f: can29(0x10, f)),
                "03": [
                    can29(0x10, [0x10, 0x0A, 0x43, 0x04, 0x01, 0x71, 0x01, 0x74]),
                    can29(0x10, [0x21, 0x03, 0x00, 0x04, 0x20, 0, 0, 0]),
                ],
                "07": [can29(0x10, [0x04, 0x47, 0x01, 0x04, 0x42])],
                "0A": [can29(0x10, [0x02, 0x4A, 0x00])],
            },
        }
        for name, replies in cars.items():
            with self.subTest(name):
                md, rec = self.run_scan(replies)
                self.assertIn(f"VIN: {VIN}", md)
                self.assertIn("PCM: P0171, P0174, P0300, P0420", md)
                self.assertEqual(rec["vin"], VIN)
                self.assertEqual(rec["codes"]["stored"], ["P0171", "P0174", "P0300", "P0420"])
                self.assertEqual(rec["codes"]["pending"], ["P0442"])
                self.assertNotIn("dtc_undecoded", rec)


class ReviewErrorReplies(unittest.TestCase):
    """Review of #39: error replies and truncated multi-frame replies are undecoded, never "none" or complete."""

    def test_error_status_lines_are_undecoded(self):
        for lines in (
            ["CAN ERROR"],
            ["BUS ERROR"],
            ["UNABLE TO CONNECT"],
            ["STOPPED"],
            ["BUFFER FULL"],
            ["?"],
            ["BUS INIT: ...ERROR"],
            ["7E8 06 43 02 04 30 04 57 <DATA ERROR"],
            ["7E8 06 43 02 04 30 04 57", "7E9 06 43 01 07 31 00 <RX ERROR"],
            ["SEARCHING...", "CAN ERROR"],
        ):
            with self.subTest(lines=lines):
                self.assertTrue(sd.dtc_undecoded(lines))

    def test_truncated_isotp_is_undecoded_and_shown_partial(self):
        lines = ["7E8 10 0A 43 04 01 71 01 74"]  # count 4, first frame only: 2 of 4 codes arrived
        self.assertEqual(sd.decode_dtcs(lines), {"7E8": ["P0171", "P0174"]})
        self.assertTrue(sd.dtc_undecoded(lines))
        self.assertTrue(sd.dtc_undecoded(["7E8 10 0A 43 04 01 71 01 74", "BUFFER FULL"]))
        if True:
            t = scan_mod.dtc_text(lines, sd.decode_dtcs(lines))
            self.assertTrue(t.startswith("PCM: P0171, P0174; couldn't decode the rest"), t)
            rec = sd.from_markdown(f"# Scan 2026-12-02_1200\nStored (confirmed)   {t}\n")
            self.assertEqual((rec["dtc_undecoded"], rec["codes"]["stored"]), (["03"], ["P0171", "P0174"]))

    def test_complete_replies_are_not_undecoded(self):
        self.assertFalse(
            sd.dtc_undecoded(["7E8 06 43 02 04 30 04 57", "7E9 10 08 43 03 07 00 07 31", "7E9 21 07 41 00 00 00 00 00"])
        )


# ----------------------------------------------------------------------------- new in slice 4
def test_without_python_obd_the_sections_are_not_read_not_none(tmp_path):
    with mock.patch.object(scan_mod.obd_bridge, "available", return_value=False):
        md, js = run_fake_scan(tmp_path)
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert rec["not_read"] == list(sd.OBD_SECTIONS)
    assert rec["codes"]["stored"]  # the engine codes still stand
    assert "python-OBD is not installed" in md.read_text(encoding="utf-8")


def test_scan_never_overwrites(tmp_path):
    first, _ = run_fake_scan(tmp_path, stamp="2026-12-02_0900")
    second, _ = run_fake_scan(tmp_path, stamp="2026-12-02_0900")
    assert first != second and first.is_file() and second.is_file()


@pytest.mark.parametrize("stray", [".md", ".json"])
def test_scan_skips_a_name_held_by_a_lone_twin(tmp_path, stray):
    """A leftover scan_<stamp>.json without its .md (or the other way round) neither blocks the save halfway nor
    gets replaced: the new scan takes the next free pair of names."""
    scans = tmp_path / "scans"
    scans.mkdir()
    lone = scans / f"scan_2026-12-02_0900{stray}"
    lone.write_text("leftover\n", encoding="utf-8")
    md, js = run_fake_scan(tmp_path, stamp="2026-12-02_0900")
    assert (md.name, js.name) == ("scan_2026-12-02_0900_2.md", "scan_2026-12-02_0900_2.json")
    assert lone.read_text(encoding="utf-8") == "leftover\n"
    assert sorted(p.name for p in scans.iterdir()) == sorted([lone.name, md.name, js.name])


def test_python_obd_port_is_guarded():
    """python-OBD gets `autodiag://<port>`: pyserial builds the guarded class, and a write it refuses sends nothing."""
    import serial

    from autodiag.adapter import guard, obd_bridge, protocol_autodiag

    if obd_bridge.HANDLERS not in serial.protocol_handler_packages:
        serial.protocol_handler_packages.append(obd_bridge.HANDLERS)
    s = serial.serial_for_url("autodiag:///dev/autodiag-fake-obd", baudrate=38400, do_not_open=True)
    assert isinstance(s, protocol_autodiag.Serial)
    assert s.port == "/dev/autodiag-fake-obd"
    sent = []
    with mock.patch.object(serial.Serial, "write", lambda self, data: sent.append(bytes(data))):
        s.write(b"ATZ\r")
        s.write(b"01")  # a command split across writes is checked whole
        s.write(b"0C\r")
        for bad in (b"04\r", b"ATSH 7E0\r", b"\x7f\x7f\r", b" \r", b"0100\r14\r"):
            with pytest.raises(guard.Refused):
                s.write(bad)
    assert sent == [b"ATZ\r", b"010C\r"]


@needs_obd
def test_python_obd_connect_keeps_the_lock_and_closes_the_session_port():
    from autodiag.adapter import obd_bridge

    class E:
        port, baud, closed = "/dev/autodiag-fake-obd", 38400, False

        def _close_port(self):
            self.closed = True

    e = E()
    with mock.patch("obd.OBD") as OBD:
        obd_bridge.connect(e)
    assert e.closed
    assert OBD.call_args.args == ("autodiag:///dev/autodiag-fake-obd",)
    assert OBD.call_args.kwargs["baudrate"] == 38400


@needs_obd
def test_autodiag_scan_saves_and_reports(data_home, capsys, monkeypatch):
    from autodiag.cli import main
    from fake_adapter import install

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    install(monkeypatch, replies={**ELM, "ATI": ["ELM327 v1.4b"]})
    monkeypatch.setattr("obd.OBD", FakeOBD)
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["scan"]["vin_last6"] == "123456"
    assert [Path(f).parent for f in payload["files"]] == [car / "scans"] * 2


def test_autodiag_scan_codes_only_without_python_obd(data_home, capsys, monkeypatch):
    """No [obd] extra: the scan still reads and saves the codes; what python-OBD reads is listed as not read."""
    from autodiag.cli import main
    from fake_adapter import install

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    install(monkeypatch, replies={**ELM, "ATI": ["ELM327 v1.4b"]})
    monkeypatch.setattr(scan_mod.obd_bridge, "available", lambda: False)
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == 0
    rec = json.loads(capsys.readouterr().out)["scan"]
    assert rec["codes"]["stored"] and rec["not_read"] == list(sd.OBD_SECTIONS)


def test_autodiag_scan_key_off_saves_nothing(data_home, capsys, monkeypatch):
    from autodiag.cli import main
    from fake_adapter import install

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    install(monkeypatch, replies={"ATI": ["ELM327 v1.4b"], "0100": ["SEARCHING...", "UNABLE TO CONNECT"]})
    assert main(["scan", "--vehicle", "demo-car"]) == 3
    assert "did not answer 0100" in capsys.readouterr().err
    assert not list((car / "scans").glob("scan_*"))


# ----------------------------------------------------------------------------- no ECU answered 03 / 07
class Unanswered(FakeElm):
    """The ELM fake with some code reads that no ECU answers."""

    def __init__(self, **replies):
        self.replies = {**ELM, **replies}

    def cmd(self, c, wait=5.0):
        return list(self.replies.get(c, []))


@pytest.mark.parametrize("mode, label", [("03", "Stored (confirmed)"), ("07", "Pending")])
@pytest.mark.parametrize("reply", [["NO DATA"], [], ["SEARCHING..."], ["7E8 03 7F {mode} 12"]])
def test_no_ecu_answered_stored_or_pending_is_unknown_never_none(tmp_path, mode, label, reply):
    """A buyer reads "none" as a clean car: a code read nobody answered is unknown, in the .md and the .json."""
    with mock.patch.object(scan_mod.obd_bridge, "available", return_value=False):
        md, js = run_fake_scan(tmp_path, elm=Unanswered(**{mode: [r.format(mode=mode) for r in reply]}))
    text = md.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith(label))
    assert sd.UNANSWERED in line and "none" not in line
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert mode in rec["dtc_undecoded"] and rec["codes"][sd.DTC_MODES[mode]] == []
    assert sd.DTC_MODES[mode] in sd.unreadable(rec)
    back = sd.from_markdown(text, md.name)  # the .md alone keeps it
    assert back["dtc_undecoded"] == rec["dtc_undecoded"]


def test_permanent_nobody_answered_is_not_supported_not_unknown(tmp_path):
    with mock.patch.object(scan_mod.obd_bridge, "available", return_value=False):
        md, js = run_fake_scan(tmp_path, elm=Unanswered(**{"0A": ["NO DATA"]}))
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert "0A" not in (rec.get("dtc_undecoded") or [])
    assert scan_mod.NOT_SUPPORTED_0A in md.read_text(encoding="utf-8")
    assert sd.UNANSWERED not in scan_mod.NOT_SUPPORTED_0A  # the parser must not read it as unknown
    assert "0A" not in (sd.from_markdown(md.read_text(encoding="utf-8"), md.name).get("dtc_undecoded") or [])


def test_triage_and_cue_read_an_unanswered_mode_as_unknown(tmp_path, data_home, capsys):
    from autodiag import cue
    from autodiag.cli import main

    with mock.patch.object(scan_mod.obd_bridge, "available", return_value=False):
        _, js = run_fake_scan(tmp_path, elm=Unanswered(**{"03": ["NO DATA"]}))
    assert main(["triage", str(js), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "stored" in out["unread"] and out["no_codes"] is None
    assert "Stored codes unreadable." in cue.stats_text(tmp_path)
