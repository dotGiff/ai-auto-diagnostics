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
SHOP_PIDS = PCM_PIDS | {0x14, 0x41, 0x51, 0x5F, 0x60, 0x7F, 0x80, 0xA0, 0xA6}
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
        "0114": {"7E8": "41 14 5A 80"},
        "011C": {"7E8": "41 1C 01", "7E9": "7F 01 12"},  # the TCM refuses: kept as a raw-only row
        "0141": {"7E8": "41 41 00 07 E5 04"},
        "0151": {"7E8": "41 51 01"},
        "015F": {"7E8": "41 5F 0E"},  # no decoder yet: raw only
        "017F": {"7E8": "41 7F 01 00 0F 42 40 00 00 00 00 00 00 00 00"},
        "01A6": {"7E8": "41 A6 00 12 D6 87"},
        "0900": {"7E8": sup(9, 0x00, INFO_TYPES), "7E9": sup(9, 0x00, {0x0A, 0x0D})},
        "0908": {"7E8": f"49 08 14 {counters(IUPR)}"},
        "090A": {
            "7E8": "49 0A 01 " + name20("ECM", "EngineControl"),
            "7E9": "49 0A 01 " + name20("TCM", "TransControl"),
        },
        "090D": {"7E9": "49 0D 01 41 42 43"},  # an info type with no decoder: raw only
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
    for it in INFO_TYPES | {0x0D}:
        assert sent[f"09{it:02X}"] == 1, f"09{it:02X}"
    assert sent["0100"] == 2  # the headers-off probe, then once with headers on
    assert [c for c, n in sent.items() if n > 1 and c != "0100"] == []  # nothing else asked twice
    assert set(rec["raw_replies"]) == {c for c in fake.written if c[:2] in ("01", "02", "06", "09")}


def test_support_list_is_saved_per_ecu(shop):
    _, _, _, rec = shop
    assert rec["supported"]["01"]["PCM"] == sorted(f"{p:02X}" for p in SHOP_PIDS)
    assert rec["supported"]["01"]["TCM"] == ["01", "05", "0C", "0D", "1C"]
    assert rec["supported"]["09"] == {"PCM": ["02", "04", "06", "08", "0A"], "TCM": ["0A", "0D"]}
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


def test_undecodable_replies_are_kept_raw_never_dropped(shop):
    _, _, md, rec = shop
    p5f = row(rec, "015F")
    assert p5f["decoded"] is False and p5f["value"] is None and p5f["raw"] == ["41 5F 0E"]
    assert row(rec, "090D", "TCM")["raw"] == ["49 0D 01 41 42 43"] and not row(rec, "090D", "TCM")["decoded"]
    refused = row(rec, "011C", "TCM")
    assert refused["name"] == "Other reply (not decoded)" and refused["raw"] == ["7F 01 12"]
    assert "5F  PID 5F: raw only (not decoded yet" in md and "41 5F 0E" in md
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
    assert "Monitor run counts (09 08 / 09 0B): PCM: obd_conditions: 40 count; ignition_cycles: 50 count" in md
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
        "Reading Mode 06 (8 supported tests)...",
        f"Reading every supported value: Mode 01 ({len([p for p in SHOP_PIDS if p % 0x20])} PIDs)...",
        "Reading every supported value: Mode 09 (6 info types)...",
    ):
        assert p in out and p not in md


@pytest.mark.parametrize("name", ["iso9141", "can11_diesel"])
def test_older_cars_say_not_supported(name, tmp_path):
    _, _, md, rec = scan(SCENARIOS[name], tmp_path)
    for label in ("Odometer (01 A6)", "Engine run time (01 7F)", "Fuel type (01 51)", "ECU name (09 0A)"):
        assert f"  {label}: not supported" in md
    assert "Monitor run counts (09 08 / 09 0B): not supported" in md
    assert rec["flags"] == [] and "not_read" not in rec


def test_a_stop_while_reading_every_value_keeps_what_was_read(tmp_path):
    class Stops(FakeCar):
        def write(self, data):
            if data.decode().strip() == "0908":
                raise OSError("device gone")
            return super().write(data)

    fake = Stops(SHOP_CAR)
    with contextlib.redirect_stdout(io.StringIO()):
        md, js = scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert rec["not_read"] == ["all_values"]
    assert row(rec, "01A6")["value"] == 123456.7 and "0908" not in rec["raw_replies"]
    assert sd.from_markdown(md.read_text(encoding="utf-8"))["values"] == rec["values"]


def test_old_scans_gain_no_new_keys():
    md = "# Scan 2026-11-28_1127\nBattery: 12.4V\nVIN: n/a\n\n## Raw DTC replies\n  03: ['7E8 02 43 00']\n"
    rec = sd.from_markdown(md)
    assert not {"raw_replies", "supported", "values", "flags"} & set(rec)


# ----------------------------------------------------------------------------- decoders, from J1979
def dec01(pid, hexdata):
    return ov._decode01(pid, [int(t, 16) for t in hexdata.split()])[1]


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
    assert ov.flags(iupr_rec(None, 99))[0]["text"].count("a car of unknown age") == 1
    assert not ov.flags(iupr_rec(None, 100))
