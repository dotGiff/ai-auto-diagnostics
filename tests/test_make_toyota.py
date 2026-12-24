"""Ticket 13: the Toyota and Lexus profile on a fake car. Every value is made up."""

import json

import pytest

from autodiag import makes
from autodiag.adapter import guard
from autodiag.capture import module_codes as mc
from autodiag.capture import module_read as modcmd
from autodiag.makes import toyota
from test_module_svc21 import elm_for

P = toyota.PROFILE
CREDIT = "Decoded knowledge from etnga-obd (https://github.com/kezarjg/etnga-obd), licensed under CC-BY-4.0."


def car(modules):
    return {"protocol": "6", "replies": {"0100": {"7E8": "41 00 BE 3E B8 11"}}, "modules": modules}


def read(tmp_path, modules, dids):
    elm, _ = elm_for(car(modules), P)
    md, js = modcmd.run(elm, P, tmp_path, "read", dids=dids, today="2026-01-01", stamp="2026-01-01_0000")
    rec = json.loads(js.read_text(encoding="utf-8"))
    reads = [d for m in rec["modules"].values() for d in m["dids"].values()]
    return md.read_text(encoding="utf-8"), {x["name"]: x for d in reads for x in d.get("parts", ())}, rec


def u16(*values):
    return " ".join(f"{v >> 8:02X} {v & 255:02X}" for v in values)


# ------------------------------------------------------------------------------------------------ picking it
@pytest.mark.parametrize("make", ["Toyota", "toyota", "LEXUS"])
def test_picked_by_make(make):
    assert makes.select(make=make) is P


@pytest.mark.parametrize("wmi", ["JTD", "JTH", "4T1", "5TD", "2T2", "JT2", "VNK"])
def test_picked_by_wmi(wmi):
    assert makes.select(vin=wmi + "00000000123456") is P


def test_no_wmi_belongs_to_two_makes():
    seen = [w for p in makes.profiles() for w in p.wmis]
    assert len(seen) == len(set(seen))


# ------------------------------------------------------------------------------------------------ what it may send
def test_addresses():
    ids = {m.name: (m.request_id, m.response_id) for m in P.modules}
    assert ids["HYBRID"] == ("7E2", "7EA")
    assert ids["ABS"] == ("7B0", "7B8")
    assert ids["AIRBAG"] == ("780", "788")
    assert not {"750", "758"} & {x for pair in ids.values() for x in pair}


def test_only_the_two_older_modules_get_13():
    assert {m.name: m.code_request for m in P.modules if m.code_request} == {"HYBRID": "13B0", "HV-BATTERY": "1380"}


@pytest.mark.parametrize("m", P.modules, ids=lambda m: m.name)
def test_no_clear_write_or_control(m):
    for req in (
        "14FFFFFF",
        "14B0",
        "04",
        "1003",
        "1101",
        "2701",
        "2E1F5B00",
        "2F1F5B03",
        "30010000",
        "31010000",
        "3B01",
    ):
        assert guard.module_blocked(P, m.bus, m.request_id, req)


# ------------------------------------------------------------------------------------------------ labels and credit
def test_every_module_and_read_says_how_sure_and_where_from():
    for x in (*P.modules, *P.dids):
        assert x.confidence in ("seen", "reported")
        assert "https://" in x.source
    for m in P.modules:
        assert m.code_note.startswith(("seen: ", "reported: "))


def test_uds_codes_seen_only_where_the_source_confirms():
    seen = {m.name for m in P.modules if m.code_note.startswith("seen") and not m.code_request}
    assert seen == {"BATTERY", "ABS", "AIRBAG", "CLUSTER", "CHARGER"}


def test_credit_line():
    assert toyota.ETNGA["credit"] == CREDIT
    assert CREDIT in P.attribution


# ------------------------------------------------------------------------------------------------ codes
def test_older_hybrid(tmp_path):
    elm, _ = elm_for(car({"7E2": {"13B0": "53 01 0A 80"}, "7E3": {"1380": "53 00"}}), P)
    res = mc.read_all(elm, P, tmp_path)
    assert res["modules"]["HYBRID"]["stored"] == ["P0A80"]
    assert res["modules"]["HV-BATTERY"]["result"] == "no_codes"
    lines = mc.markdown(res)
    for name in ("ABS", "AIRBAG"):  # silent here: not read, never "no codes"
        assert res["modules"][name]["result"] == "no_answer"
        row = next(x for x in lines if f"| {name} |" in x)
        assert "no codes" not in row
        assert next(x for x in lines if x.startswith(f"- {name} (")).split("): ")[1].startswith("not read. ")


def test_airbag_answer_never_speaks_for_past_deployment(tmp_path):
    elm, _ = elm_for(car({"780": {"19020D": "59 02 0D"}}), P)
    res = mc.read_all(elm, P, tmp_path)
    assert res["modules"]["AIRBAG"]["result"] == "no_codes"
    assert any("can't show whether an airbag ever went off" in x for x in mc.markdown(res))


def test_scan_prints_the_airbag_note(tmp_path, capsys):
    (tmp_path / "profile.md").write_text("# car\n- Make: Toyota\n", encoding="utf-8")
    elm, _ = elm_for(car({"780": {"19020D": "59 02 0D"}}), P)
    res = mc.for_scan(elm, tmp_path)
    assert res["modules"]["AIRBAG"]["result"] == "no_codes"
    assert "can't show whether an airbag ever went off" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ hybrid battery
@pytest.mark.parametrize("before,after", [("1", ""), ("", "A"), ("A", "B"), ("", "")])
def test_whole_vin_hidden_from_a_block_of_numbers(tmp_path, before, after):
    """No VIN on file. Built from two pieces: the personal-data check rightly stops a whole one."""
    vin = "JTDFAKE0X" + "3A004352"
    text = " ".join(f"{b:02X}" for b in (before + vin + after).encode())
    md, _, rec = read(tmp_path, {"7E2": {"2181": f"61 81 {text}"}}, ["81"])
    assert rec["modules"]["HYBRID"]["dids"]["81"]["raw"] is None
    assert text not in md + json.dumps(rec)


@pytest.mark.parametrize("blocks", [6, 20])
def test_2009_charge_only_at_the_measured_length(tmp_path, blocks):
    ce = f"61 CE 78 {u16(32768, *[32768 + 1600] * blocks)}"
    md, parts, rec = read(tmp_path, {"7E3": {"21CE": ce}}, ["CE"])
    assert all(p["values"] is None for p in parts.values())
    assert "this layout is for a 31-byte reply" in md
    assert rec["modules"]["HV-BATTERY"]["dids"]["CE"]["raw"].startswith("78 80 00")


def test_2009_layout_blocks_never_volts(tmp_path):
    ce = f"61 CE 78 {u16(32768 + 1250)} {u16(*[32768 + 1600] * 14)}"
    md, parts, _ = read(tmp_path, {"7E3": {"21CE": ce}}, ["CE"])
    assert parts["Charge"]["values"] == [60.0]
    assert parts["Current"]["values"] == pytest.approx([12.5])
    assert parts["Block voltages, 1 to 14"]["values"] is None
    assert "the scale isn't known" in md
    assert "reported on other hybrids" in md


def test_older_hybrid_blocks_stay_raw(tmp_path):
    md, parts, rec = read(tmp_path, {"7E2": {"2181": f"61 81 {u16(*[13000] * 14)}"}}, ["81"])
    assert parts == {}
    assert rec["modules"]["HYBRID"]["dids"]["81"]["raw"].startswith("32 C8")
    assert "scale and meaning differ by model" in md


@pytest.mark.parametrize("extra", [0, 3, 8])
def test_2009_temperatures_never_come_from_a_bigger_battery(tmp_path, extra, capsys):
    """Past 17 blocks the reply starts with block voltages, which would read as believable temperatures."""
    cf = [32768 + 1610] * extra + [0x8080, 0x8080, 0x0000, 0x1400, 0] + [32768 + 3150] * 3
    md, parts, rec = read(tmp_path, {"7E3": {"21CF": f"61 CF {u16(*cf)}"}}, ["CF"])
    if extra:
        assert parts["Temperatures, 1 to 3"]["values"] is None
        assert parts["Charge swing"]["values"] is None
        assert "this layout is for a 16-byte reply" in md
    else:
        assert parts["Temperatures, 1 to 3"]["values"] == pytest.approx([31.5] * 3)
        assert parts["Charge swing"]["values"] == [10.0]
    assert rec["modules"]["HV-BATTERY"]["dids"]["CF"]["raw"]
    assert "2009 Prius" in capsys.readouterr().out


def test_block_with_no_known_layout_hides_any_vin_piece(tmp_path):
    _, _, rec = read(tmp_path, {"7E2": {"2101": "61 01 31 5A 5A 31 32 33 34"}}, ["01"])
    assert rec["modules"]["HYBRID"]["dids"]["01"]["raw"] is None


def test_equal_readings_kept_when_the_vin_ends_in_the_same_digit(tmp_path):
    (tmp_path / "profile.md").write_text("# car\n- VIN: ***********432222\n", encoding="utf-8")
    d0 = "61 D0 0E" + " 00" * 14 + " 32" * 14
    _, parts, _ = read(tmp_path, {"7E3": {"21D0": d0}}, ["D0"])
    assert parts["Block resistance, 1 to 14"]["values"] == [50] * 14


@pytest.mark.parametrize("raw", [0x3335, 0x3131, 0x3941])
def test_block_voltages_that_look_like_letters_are_kept(tmp_path, raw):
    """16.0 V on one published scale is 0x3335, the text "35": a row of them isn't a VIN."""
    _, _, rec = read(tmp_path, {"7E2": {"2181": f"61 81 {u16(*[raw] * 14)}"}}, ["81"])
    assert rec["modules"]["HYBRID"]["dids"]["81"]["raw"] == u16(*[raw] * 14)


@pytest.mark.parametrize("blocks,shown", [(14, True), (20, False)])
def test_2009_resistance_only_for_a_14_block_battery(tmp_path, blocks, shown):
    d0 = "61 D0 " + " ".join(f"{b:02X}" for b in [blocks] + [0] * 14 + [21] * blocks)
    md, parts, _ = read(tmp_path, {"7E3": {"21D0": d0}}, ["D0"])
    assert (parts["Block resistance, 1 to 14"]["values"] is not None) is shown
    assert ("this layout is for a 29-byte reply" in md) is not shown


@pytest.mark.parametrize("pack_volts,shown", [(355, True), (300, False)])
def test_etnga_cells_need_the_pack_to_agree(tmp_path, pack_volts, shown):
    cell = round(3.7 * 65535 / 5)
    c = {
        "747": {
            "221F9A": f"62 1F 9A 00 00 {u16(pack_volts * 64, 65536 - 100)}",
            "22182E": f"62 18 2E {u16(*[cell] * 96)}",
        }
    }
    md, parts, _ = read(tmp_path, c, ["1F9A", "182E"])
    assert parts["Pack voltage"]["values"] == [pack_volts]
    assert parts["Pack current (+ = discharging)"]["values"] == [-10.0]
    assert (parts["Cell voltages, 1 to 96"]["values"] is not None) is shown
    assert ("the scale isn't known" in md) is not shown
