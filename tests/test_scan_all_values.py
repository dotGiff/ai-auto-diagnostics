"""Ticket 4c: `autodiag scan` reads every supported Mode 01 PID, Mode 09 info type and Mode 06 MID, saves every reply
raw, decodes what it can (autodiag.obd_values) and flags low monitor run counts. Fake adapter only; synthetic data."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from collections import Counter

import pytest

from autodiag import obd_values as ov
from autodiag import scan_data as sd
from autodiag.adapter import session
from autodiag.capture import scan as scan_mod
from fake_car import FakeCar
from golden_cars import CAN11_SPARK, PCM_PIDS, SCENARIOS, ascii_hex, sup

STAMP = "2026-12-08_1200"
SHOP_PIDS = PCM_PIDS | {0x14, 0x41, 0x51, 0x5F, 0x60, 0x7F, 0x80, 0xA0, 0xA6, 0xC0, 0xDF}  # DF: not in J1979
INFO_TYPES = {0x02, 0x04, 0x06, 0x08, 0x0A}
IUPR = [40, 50] + [7, 9] * 9  # obd conditions, ignition cycles, then completions / conditions for 9 monitors


def counters(vals):
    return " ".join(f"{v >> 8:02X} {v & 0xFF:02X}" for v in vals)


def name20(acronym, text):
    return ascii_hex(acronym.ljust(4, "\0")) + " 2D " + ascii_hex(text.ljust(15, "\0"))


SHOP_CAR = copy.deepcopy(CAN11_SPARK)  # the golden spark car (model year 2014 by its VIN), plus what a buyer wants
SHOP_CAR["replies"].update(
    {
        "0100": {"7E8": sup(1, 0x00, SHOP_PIDS), "7E9": sup(1, 0x00, {0x01, 0x05, 0x0C, 0x0D, 0x1C})},
        "0120": {"7E8": sup(1, 0x20, SHOP_PIDS)},
        "0140": {"7E8": sup(1, 0x40, SHOP_PIDS)},
        "0160": {"7E8": sup(1, 0x60, SHOP_PIDS)},
        "0180": {"7E8": sup(1, 0x80, SHOP_PIDS)},
        "01A0": {"7E8": sup(1, 0xA0, SHOP_PIDS)},
        "01C0": {"7E8": sup(1, 0xC0, SHOP_PIDS)},
        "0114": {"7E8": "41 14 5A 80"},
        "011C": {"7E8": "41 1C 01", "7E9": "7F 01 12"},  # the TCM refuses: kept as a raw-only row
        "0141": {"7E8": "41 41 00 07 E5 04"},
        "0151": {"7E8": "41 51 01"},
        "015F": {"7E8": "41 5F 0E"},
        "01DF": {"7E8": "41 DF 0E"},  # a PID J1979 doesn't define: raw only
        "017F": {"7E8": "41 7F 01 00 0F 42 40 00 00 00 00 00 00 00 00"},
        "01A6": {"7E8": "41 A6 00 12 D6 87"},
        "0900": {"7E8": sup(9, 0x00, INFO_TYPES), "7E9": sup(9, 0x00, {0x0A, 0x0D, 0x20})},
        "0920": {"7E9": sup(9, 0x20, {0x3F})},
        "0908": {"7E8": f"49 08 14 {counters(IUPR)}"},
        "090A": {
            "7E8": "49 0A 01 " + name20("ECM", "EngineControl"),
            "7E9": "49 0A 01 " + name20("TCM", "TransControl"),
        },
        "090D": {"7E9": "49 0D 01 41 42 43"},  # engine serial number, ASCII
        "093F": {"7E9": "49 3F 01 41 42 43"},  # an info type J1979 doesn't define: raw only
    }
)


def scan(car, tmp_path):
    fake = FakeCar(car)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        md, js = scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
    return fake, out.getvalue(), md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))


def row(rec, request, ecu="PCM"):
    hits = [r for r in rec["values"] if r["request"] == request and r["ecu"] == ecu]
    assert len(hits) == 1, (request, ecu, hits)
    return hits[0]


@pytest.fixture
def shop(tmp_path):
    return scan(SHOP_CAR, tmp_path)


def test_every_supported_pid_and_info_type_is_read_once(shop):
    fake, _, _, rec = shop
    sent = Counter(c for c in fake.written if c[:2] in ("01", "02", "06", "09"))
    for pid in SHOP_PIDS:
        assert sent[f"01{pid:02X}"] >= 1, f"01{pid:02X}"
    for it in INFO_TYPES | {0x0D, 0x3F}:
        assert sent[f"09{it:02X}"] == 1, f"09{it:02X}"
    assert sent["0100"] == 2  # the headers-off probe, then once with headers on
    assert [c for c, n in sent.items() if n > 1 and c != "0100"] == []  # nothing else asked twice
    assert set(rec["raw_replies"]) == {c for c in fake.written if c[:2] in ("01", "02", "06", "09")}


def test_support_list_is_saved_per_ecu(shop):
    _, _, _, rec = shop
    assert rec["supported"]["01"]["PCM"] == sorted(f"{p:02X}" for p in SHOP_PIDS)
    assert rec["supported"]["01"]["TCM"] == ["01", "05", "0C", "0D", "1C"]
    assert rec["supported"]["09"] == {"PCM": ["02", "04", "06", "08", "0A"], "TCM": ["0A", "0D", "20", "3F"]}
    assert "A2" in rec["supported"]["06"]["PCM"]


def test_shopping_values_decoded(shop):
    _, _, _, rec = shop
    assert row(rec, "01A6")["value"] == 123456.7 and row(rec, "01A6")["units"] == "kilometer"
    rt = row(rec, "017F")
    assert rt["value"] == 1_000_000.0 and rt["units"] == "second" and "idle" not in rt.get("parts", {})
    assert row(rec, "014D")["value"] == 10.0 and row(rec, "014D")["units"] == "minute"
    assert row(rec, "0151")["value"] == "Gasoline"
    assert row(rec, "011C")["value"] == "OBD-II as defined by CARB"
    drive = row(rec, "0141")
    assert drive["value"] == "7 of 8 enabled monitors complete this drive"
    assert drive["parts"]["EVAPORATIVE_SYSTEM_MONITORING"]["value"] == "incomplete"
    assert row(rec, "090A")["value"] == "ECM-EngineControl" and row(rec, "090A", "TCM")["value"] == "TCM-TransControl"
    assert row(rec, "0906")["value"] == "1A2B3C4D"
    iu = row(rec, "0908")["parts"]
    assert iu["obd_conditions"]["value"] == 40.0 and iu["ignition_cycles"]["value"] == 50.0
    assert iu["catalyst_bank_1_completions"]["value"] == 7.0 and iu["evap_conditions"]["value"] == 9.0
    assert iu["secondary_oxygen_sensor_bank_2_conditions"]["value"] == 9.0 and len(iu) == 20
    o2 = row(rec, "0114")
    assert o2["value"] == 0.45 and o2["parts"]["short_term_fuel_trim"]["value"] == 0.0
    assert row(rec, "015F")["value"] == "Heavy duty vehicles (EURO IV) B1"
    esn = row(rec, "090D", "TCM")
    assert esn["name"] == "Engine serial number" and esn["value"] == "ABC"


def test_undecodable_replies_are_kept_raw_never_dropped(shop):
    _, _, md, rec = shop
    pdf = row(rec, "01DF")
    assert pdf["decoded"] is False and pdf["value"] is None and pdf["raw"] == ["41 DF 0E"]
    assert row(rec, "093F", "TCM")["raw"] == ["49 3F 01 41 42 43"] and not row(rec, "093F", "TCM")["decoded"]
    refused = row(rec, "011C", "TCM")
    assert refused["name"] == "Other reply (not decoded)" and refused["raw"] == ["7F 01 12"]
    assert "DF  PID DF: raw only (not decoded yet" in md and "41 DF 0E" in md
    assert "TCM    01 1C  Other reply (not decoded): refused (negative reply 7F, code 12): 7F 01 12" in md
    tid86 = row(rec, "0601")["parts"]["TID 86"]["value"]  # a Mode 06 record with an unknown unit/scaling ID
    assert tid86 == "raw only: 01 86 50 00 01 00 00 00 02"


def test_low_monitor_counts_flag(shop):
    _, _, md, rec = shop
    assert [f["flag"] for f in rec["flags"]] == ["iupr_low"]
    assert "50 ignition cycles on a 2014 model year car (about 12 years old)" in rec["flags"][0]["text"]
    assert "Flag: PCM monitor run counts are low for the car's age" in md


def test_markdown_shows_each_new_item_and_round_trips(shop):
    _, out, md, rec = shop
    for line in (
        "  Odometer (01 A6): PCM: 123456.7 kilometer",
        "  Engine run time (01 7F): PCM: 1000000 second",
        "  Time run with MIL on (01 4D): PCM: 10 minute",
        "  Fuel type (01 51): PCM: Gasoline",
        "  ECU name (09 0A): PCM: ECM-EngineControl; TCM: TCM-TransControl",
        "  CVN (09 06): PCM: 1A2B3C4D",
    ):
        assert line in md and line in out
    assert "Monitor run counts (09 08 / 09 0B): PCM: 50 ignition cycles, 40 times OBD conditions met" in md
    assert "\n    Catalyst bank 1: completed 7, conditions met 9\n" in md  # a line per monitor (ticket 43)
    assert ov.RAW_HEADING in md and ov.RAW_HEADING not in out  # raw replies saved, not printed
    conv = sd.from_markdown(md)
    for k in ("raw_replies", "supported", "values", "flags"):
        assert conv[k] == rec[k], k


def test_progress_is_printed_per_section(shop):
    _, out, md, _ = shop
    for p in (
        "Reading Mode 09 (VIN, calibration ID, CVN)...",
        "Reading readiness and live values...",
        "Reading the freeze frame...",
        "Reading Mode 06 (8 supported monitors)...",
        f"Reading every supported value: Mode 01 ({len([p for p in SHOP_PIDS if p % 0x20])} PIDs)...",
        "Reading every supported value: Mode 09 (7 info types)...",
    ):
        assert p in out and p not in md


@pytest.mark.parametrize("name", ["iso9141", "can11_diesel"])
def test_older_cars_say_not_supported(name, tmp_path):
    _, _, md, rec = scan(SCENARIOS[name], tmp_path)
    for label, mode, ids in ov.SHOPPING:
        where = " / ".join(f"{mode} {i}" for i in ids)
        # the diesel car lists 01 1C but never answers it
        want = "supported, but no answer" if (name, label) == ("can11_diesel", "OBD standard") else "not supported"
        assert f"  {label} ({where}): {want}\n" in md
    assert rec["flags"] == [] and "not_read" not in rec


def test_a_stop_while_reading_every_value_keeps_what_was_read(tmp_path):
    class Stops(FakeCar):
        def write(self, data):
            if data.decode().strip() == "0908":
                raise OSError("device gone")
            return super().write(data)

    fake = Stops(SHOP_CAR)
    with pytest.raises(scan_mod.ScanStopped) as stopped, contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
    md, js = stopped.value.paths
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert rec["not_read"] == ["all_values"]
    assert row(rec, "01A6")["value"] == 123456.7 and "0908" not in rec["raw_replies"]
    assert sd.from_markdown(md.read_text(encoding="utf-8"))["values"] == rec["values"]


def test_ctrl_c_while_reading_every_value_saves_what_was_read(tmp_path):
    class CtrlC(FakeCar):
        def write(self, data):
            if data.decode().strip() == "0908":
                raise KeyboardInterrupt
            return super().write(data)

    fake = CtrlC(SHOP_CAR)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    assert rec["not_read"] == ["all_values"] and "0908" not in rec["raw_replies"]
    assert row(rec, "01A6")["value"] == 123456.7 and rec["codes"]["stored"]
    assert "stopped (Ctrl-C) while reading every supported value" in md


def test_ctrl_c_while_reading_every_value_exits_130_and_frees_the_adapter(data_home, monkeypatch, capsys):
    import fake_adapter
    from autodiag.adapter import lock
    from autodiag.cli import INTERRUPTED, main

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    opened = fake_adapter.install(monkeypatch)
    real_cmd = session.Elm.cmd

    def interrupted(self, c, wait=5.0):
        if c == "0900":  # the first request of the read of every value
            raise KeyboardInterrupt
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", interrupted)
    assert main(["scan", "--vehicle", "demo-car"]) == INTERRUPTED
    assert "Ctrl-C" in capsys.readouterr().err
    (js,) = (car / "scans").glob("scan_*.json")
    assert json.loads(js.read_text(encoding="utf-8"))["not_read"] == ["all_values"]
    assert opened and opened[-1].closed
    with lock.PortLock(data_home / ".adapter.lock"):  # free again
        pass


def test_on_off_mode06_test_survives_the_markdown_round_trip(tmp_path):
    car = copy.deepcopy(SHOP_CAR)  # MID 3A: one on/off test (unit/scaling 2E), one numeric
    car["replies"]["063A"] = {"7E8": "46 3A 80 2E 00 01 00 00 00 01 3A 81 FE FD F6 F8 36 7F FF"}
    _, _, md, rec = scan(car, tmp_path)
    assert "val=True min=False max=True [MID 3A TID 80]" in md
    conv = sd.from_markdown(md)
    assert conv["mode06"] == [{k: v for k, v in r.items() if k not in ("uas", "signed")} for r in rec["mode06"]]
    assert [(r["tid"], r["value"]) for r in conv["mode06"] if r["mid"] == 0x3A] == [(0x80, 1.0), (0x81, -130.5)]


def test_a_stop_before_the_shopping_values_says_not_read_never_none(tmp_path):
    class CtrlC(FakeCar):
        def write(self, data):
            if data.decode().strip() == "0114":  # the first PID read only for the every-value pass
                raise KeyboardInterrupt
            return super().write(data)

    fake = CtrlC(SHOP_CAR)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    assert f"  Odometer (01 A6): {ov.NOT_READ}\n" in md
    assert f"  ECU name (09 0A): {ov.NOT_READ}\n" in md
    assert f"Supported Mode 09 info types: {ov.NOT_READ}\n" in md
    assert f"Flags: not checked, {ov.NOT_READ}\n" in md
    assert "Flags: none" not in md and ov.NOT_SUPPORTED not in md.split("## Car shopping")[1].split("##")[0]


def test_a_response_pending_frame_is_not_a_second_answer():
    raw = {"0114": ["7E8 03 7F 01 78", "7E8 04 41 14 5A 80"]}
    assert [r["name"] for r in ov.values(raw)] == ["Oxygen sensor B1S1 voltage"]
    raw = {"0114": ["7E8 03 7F 01 78"]}  # pending and then nothing: still kept
    assert [(r["name"], r["raw"]) for r in ov.values(raw)] == [("Other reply (not decoded)", ["7F 01 78"])]


@pytest.mark.parametrize("bad", ["[1, 2]", "[['a']]", "[b'x']", "[None]", "('7E8 03 41 00',)"])
def test_raw_reply_lines_that_are_not_text_are_kept_unparsed(bad):
    md = f"# Scan 2026-11-28_1127\n\n{ov.RAW_HEADING}\n  0100: ['7E8 06 41 00 BE 3F A8 13']\n  0111: {bad}\n"
    rec = sd.from_markdown(md)
    assert list(rec["raw_replies"]) == ["0100"] and rec["raw_unparsed"] == [f"0111: {bad}"]


def test_unparsed_raw_reply_lines_are_kept():
    md = f"# Scan 2026-11-28_1127\n\n{ov.RAW_HEADING}\n  0100: ['7E8 06 41 00 BE 3F A8 13']\n  0105: ['7E8 03 41\n"
    rec = sd.from_markdown(md)
    assert list(rec["raw_replies"]) == ["0100"] and rec["raw_unparsed"] == ["0105: ['7E8 03 41"]


def test_old_scans_gain_no_new_keys():
    md = "# Scan 2026-11-28_1127\nBattery: 12.4V\nVIN: n/a\n\n## Raw DTC replies\n  03: ['7E8 02 43 00']\n"
    rec = sd.from_markdown(md)
    assert not {"raw_replies", "supported", "values", "flags"} & set(rec)


# ----------------------------------------------------------------------------- decoders, from J1979
def dec01(pid, hexdata):
    return ov._decode01(pid, [int(t, 16) for t in hexdata.split()])


def test_mode01_formulas():
    assert str(dec01(0x0C, "1A F8")) == "1726.0 revolutions_per_minute"
    assert str(dec01(0x05, "7B")) == "83 degree_Celsius"
    assert str(dec01(0x32, "FF 38")) == "-50.0 pascal"  # signed, quarter pascals
    assert str(dec01(0x54, "FF 38")) == "-200 pascal"
    assert str(dec01(0x3C, "0F A0")) == "360.0 degree_Celsius"
    assert str(dec01(0x5E, "00 64")) == "5.0 liter / hour"
    assert str(dec01(0x5D, "69 00")) == "0.0 degree"
    assert str(dec01(0x62, "C8")) == "75 percent"
    assert dec01(0x13, "33") == "B1S1 B1S2 B2S1 B2S2"
    assert dec01(0x1D, "05") == "B1S1 B2S1"
    assert dec01(0x03, "02 00") == {"bank_1": FUEL_CLOSED, "bank_2": "not used"}
    assert dec01(0x1C, "FE") == "unknown (FE)"
    assert dec01(0x51, "04") == "Diesel"
    w = dec01(0x24, "80 00 80 00")
    assert (str(w["equivalence_ratio"]), str(w["voltage"])) == ("1.0 ratio", "4.0 volt")
    c = dec01(0x34, "80 00 81 00")
    assert str(c["current"]) == "1.0 milliampere"
    rt = dec01(0x7F, "07 00 00 0E 10 00 00 01 2C 00 00 00 3C")
    assert [str(v) for v in rt.values()] == ["3600 second", "300 second", "60 second"]
    assert dec01(0x0C, "1A") is None  # short: raw only


def test_mode01_formulas_newer_pids():
    def strs(d):
        return {k: str(v) for k, v in d.items()}

    assert dec01(0x5F, "0F") == "Heavy duty vehicles (EURO V) B2"
    assert dec01(0x65, "05 01") == {"power_take_off": "active", "manual_transmission": "neutral or clutch in"}
    assert strs(dec01(0x66, "02 00 00 01 40")) == {"sensor_b": "10.0 gps"}
    assert strs(dec01(0x67, "03 7B 50")) == {"sensor_1": "83 degree_Celsius", "sensor_2": "40 degree_Celsius"}
    assert strs(dec01(0x68, "09 50 00 00 46 00 00")) == {
        "bank_1_sensor_1": "40 degree_Celsius",
        "bank_2_sensor_1": "30 degree_Celsius",
    }
    assert strs(dec01(0x69, "05 33 00 80 00 00 00")) == {
        "commanded_egr_a": "20.0 percent",
        "egr_a_error": "0.0 percent",
    }
    assert strs(dec01(0x6D, "12 00 00 01 F4 00 00 00 00 00 00")) == {
        "rail_pressure_a": "5000 kilopascal",
        "rail_pressure_b": "0 kilopascal",
    }
    assert strs(dec01(0x6F, "01 65 00")) == {"sensor_a": "101 kilopascal"}
    assert strs(dec01(0x70, "32 00 00 0C 80 00 00 00 00 05")) == {"sensor_a": "100.0 kilopascal"}  # status bits kept
    assert strs(dec01(0x74, "01 2E E0 00 00")) == {"turbo_a": "120000 revolutions_per_minute"}
    assert strs(dec01(0x75, "0C 00 00 1F 40 11 94")) == {
        "turbine_inlet": "760.0 degree_Celsius",
        "turbine_outlet": "410.0 degree_Celsius",
    }
    assert strs(dec01(0x78, "01 13 88 00 00 00 00 00 00")) == {"sensor_1": "460.0 degree_Celsius"}
    assert strs(dec01(0x7A, "07 FF 9C 27 10 26 AC")) == {
        "delta_pressure": "-1.0 kilopascal",
        "inlet_pressure": "100.0 kilopascal",
        "outlet_pressure": "99.0 kilopascal",
    }
    assert dec01(0x7D, "09") == "inside the control area, NTE deficiency for NOx active" and dec01(0x7E, "00") == "none"
    assert str(dec01(0x84, "5A")) == "50 degree_Celsius" and str(dec01(0x8D, "FF")) == "100.0 percent"
    assert strs(dec01(0x87, "01 0C 80 00 00")) == {"sensor_a": "100.0 kilopascal"}
    assert strs(dec01(0x9D, "00 64 00 C8")) == {"engine": "2.0 gps", "vehicle": "4.0 gps"}
    assert str(dec01(0x9E, "01 F4")) == "100.0 kilogram / hour"
    assert str(dec01(0xA2, "01 00")) == "8.0 milligram / stroke"
    assert strs(dec01(0xA4, "02 30 0D AC")) == {"gear": "3", "gear_ratio": "3.5 ratio"}
    assert strs(dec01(0xA5, "01 50 00 00")) == {"dosing": "40.0 percent"}
    assert dec01(0x1C, "11") == "Engine manufacturer diagnostics (EMD)" and dec01(0x1C, "21").endswith("(HD EOBD-IV)")
    assert dec01(0x1C, "16") == "reserved (16)" and dec01(0x1C, "22") == "unknown (22)"
    assert dec01(0x67, "00 00 00") == "no fields reported"
    with pytest.raises(ValueError):  # a support bit this layout doesn't know (6B wide range): raw only
        dec01(0x6B, "11 50 00 00 00")


def test_run_time_reports_only_the_totals_the_ecu_supports():
    rt = dec01(0x7F, "02 00 00 0E 10 00 00 01 2C 00 00 00 3C")  # bit 0 clear: no total
    assert list(rt) == ["idle"] and str(rt["idle"]) == "300 second"
    r = row(
        {"values": ov.values({"017F": ["7E8 10 0F 41 7F 02 00 00 0E", "7E8 21 10 00 00 01 2C 00 00", "7E8 22 00 3C"]})},
        "017F",
    )
    assert r["value"] == 300.0 and r["units"] == "second" and list(r["parts"]) == ["idle"]  # named: not the total
    assert ov._text(r) == "idle: 300 second"


def can(*data):
    return [f"7E8 {len(d.split()):02X} {d}" for d in data]


def test_o2_names_follow_the_layout_the_ecu_supports():
    four_banks = {"0100": can(sup(1, 0x00, {0x1D, 0x16})), "0116": can("41 16 5A FF")}
    assert row({"values": ov.values(four_banks)}, "0116")["name"] == "Oxygen sensor B2S1 voltage"
    two_banks = {"0100": can(sup(1, 0x00, {0x13, 0x16})), "0116": can("41 16 5A FF")}
    assert row({"values": ov.values(two_banks)}, "0116")["name"] == "Oxygen sensor B1S3 voltage"
    assert ov.o2_present(ov.O2_LOCATIONS_1D)([0x05]) == "B1S1 B2S1"


def test_monitors_this_drive_take_the_ignition_type_from_01_01():
    diesel = {"0101": can("41 01 00 0F E5 04"), "0141": can("41 41 00 07 E5 04")}  # 01 01 byte B bit 3: compression
    parts = row({"values": ov.values(diesel)}, "0141")["parts"]
    assert "NMHC_CATALYST_MONITORING" in parts and "CATALYST_MONITORING" not in parts
    alone = row({"values": ov.values({"0141": can("41 41 00 07 E5 04")})}, "0141")["parts"]
    assert "CATALYST_MONITORING" in alone  # no 01 01 saved: byte B bit 3 of 01 41 itself


def test_a_decoder_that_fails_keeps_the_pid_name(monkeypatch):
    def boom(d):
        raise ValueError("bad")

    monkeypatch.setitem(ov.MODE01, 0x0C, ("Engine speed", 2, boom))
    r = row({"values": ov.values({"010C": can("41 0C 1A F8")})}, "010C")
    assert (r["name"], r["decoded"], r["raw"]) == ("Engine speed", False, ["41 0C 1A F8"])


def test_ecu_name_without_a_dash_is_read_as_text():
    assert ov.ecu_name_text(list(b"ENGINE CONTROL UNIT\0")) == "ENGINE CONTROL UNIT"


FUEL_CLOSED = "Closed loop, using oxygen sensor feedback to determine fuel mix"


def test_iupr_compression_and_extra_counters():
    vals = [10, 20] + [1, 2] * 7 + [99]  # one counter past the known names
    d = ov.iupr(ov.IUPR_COMPRESSION)([b for v in vals for b in (v >> 8, v & 0xFF)])
    assert list(d)[:4] == ["obd_conditions", "ignition_cycles", "nmhc_catalyst_completions", "nmhc_catalyst_conditions"]
    assert d["boost_pressure_conditions"].magnitude == 2 and d["counter_17"].magnitude == 99


def test_non_can_mode09_bitmap_and_iupr():
    # ISO 9141-2 (headers on): source address 10 last in the header, a message number before the data
    def line(data):
        b = [0x48, 0x6B, 0x10] + [int(t, 16) for t in data.split()]
        return " ".join(f"{x:02X}" for x in b + [sum(b) & 0xFF])

    raw = {
        "0900": [line("49 00 01 55 40 00 00")],  # 02 04 06 08 0A
        "0908": [line(f"49 08 {n + 1:02X} 00 {2 * n:02X} 00 {2 * n + 1:02X}") for n in range(8)],
    }
    assert ov.supported(raw) == {"09": {"PCM": ["02", "04", "06", "08", "0A"]}}
    iu = row({"values": ov.values(raw)}, "0908")["parts"]
    assert iu["obd_conditions"]["value"] == 0.0 and iu["ignition_cycles"]["value"] == 1.0
    assert iu["evap_conditions"]["value"] == 15.0 and len(iu) == 16
    raw["0908"].insert(2, line("49 08 02 FF FF FF FF"))  # seq 02 sent twice: the later copy counts, once
    iu = row({"values": ov.values(raw)}, "0908")["parts"]
    assert iu["catalyst_bank_1_completions"]["value"] == 65535.0 and iu["evap_conditions"]["value"] == 15.0
    assert len(iu) == 16


@pytest.mark.parametrize(
    "vin, year, want",
    [
        ("1FTFW1EF2EF123456", 2026, 2014),
        ("1D4GP00R5" + "5B123456", 2026, 2005),
        ("1TESTVIN0" + "RX123456", 2026, 2024),
    ],  # split: not VIN-shaped
)
def test_model_year(vin, year, want):
    assert ov.model_year(vin, year) == want


def test_model_year_position_7_picks_the_cycle():
    old = "1ABCDE2" + "X1" + "V" + "X123456"  # position 7 a digit: V is 1997, not 2027
    assert ov.model_year(old, 2026) == 1997
    assert ov.model_year("1ABCDE*" + "X1" + "V" + "X123456", 2026) == 2027  # masked: falls back to the scan year
    text = ov.flags(iupr_rec(old, 3))[0]["text"]
    assert "3 ignition cycles on a 1997 model year car (about 29 years old)" in text
    assert (
        "The counters may have been reset: the engine computer reflashed or replaced, or on some cars a power loss. "
        "Clearing codes does not reset them." in text
    )
    assert text.endswith("A hint, not a verdict: ask why.")


def test_model_year_unknown():
    assert ov.model_year("1FTFW1EF2*F123456", 2026) is None and ov.model_year(None, 2026) is None


def iupr_rec(vin, ign, taken="2026-12-08T12:00"):
    parts = {
        "obd_conditions": {"value": 1.0, "units": "count"},
        "ignition_cycles": {"value": float(ign), "units": "count"},
    }
    return {"taken_at": taken, "vin": vin, "values": [{"mode": "09", "id": "08", "ecu": "PCM", "parts": parts}]}


def test_flag_threshold_scales_with_age():
    assert ov.flags(iupr_rec("1FTFW1EF2EF123456", 1199))  # 2014 car in 2026: 12 years, under 1200
    assert not ov.flags(iupr_rec("1FTFW1EF2EF123456", 1200))
    unknown = ov.flags(iupr_rec(None, 99))[0]["text"]
    assert "a car of unknown age (no model year in the VIN, so checked as if one year old)" in unknown
    assert not ov.flags(iupr_rec(None, 100))


@pytest.mark.parametrize("vin", ["1TESTVIN0" + "TX123456", "1TESTVIN0" + "VX123456"])  # 2026 and 2027 model years
def test_no_flag_for_a_car_this_year_or_newer(vin):
    assert ov.model_year(vin, 2026) >= 2026
    assert ov.flags(iupr_rec(vin, 3)) == []


def test_a_one_year_old_car_says_one_year():
    text = ov.flags(iupr_rec("1TESTVIN0" + "SX123456", 50))[0]["text"]  # 2025 model year in 2026
    assert "a 2025 model year car (about 1 year old)" in text


def test_mode06_names_follow_the_cars_bus():
    class2 = {
        "0602": ["48 6B 10 46 02 10 90 00 A0 00 11"],
        "0640": ["48 6B 10 46 40 10 90 00 A0 00 11"],
        "0655": ["48 6B 10 46 55 10 90 00 A0 00 11"],
    }
    rows = ov.values(class2)
    assert [r["name"] for r in rows] == ["EVAP monitor 1 (.040 in leak)", "TID 40", "TID 55"]
    assert not any(r["decoded"] for r in rows)  # never by the CAN layout
    can = {"0602": ["7E8 10 0A 46 02 01 0A 0B B0", "7E8 21 00 00 FF FF"], "0640": ["7E8 06 46 40 C0 00 00 01"]}
    assert [r["name"] for r in ov.values(can)] == [ov.MID_NAMES[0x02], "MIDs supported 41-60"]
