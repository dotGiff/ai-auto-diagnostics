"""Ticket 45: the right-car check, VIN masking, a silent Mode 03 and the trend on a GM Class 2 truck (J1850 VPW)
whose engine computer refuses Mode 09. The truck is made up; its VIN is the allow-listed fake one."""

from __future__ import annotations

import json
import re

import pytest

from autodiag import scan_data as sd
from autodiag import vin_check
from autodiag.adapter import session
from autodiag.analysis import trend
from autodiag.capture import scan as scan_mod
from autodiag.capture import vin_read
from autodiag.class2_mode06 import judge
from autodiag.cli import main
from autodiag.commands import triage
from autodiag.makes import gm
from class2_adapter import Adapter, install
from golden_cars import ascii_hex
from test_class2_connect import NAME, truck

VIN = "1FTFW1EF2EF123456"
BAD_DIGIT = "1FTFW1EF3EF123456"  # one character off: the check digit no longer matches
ENDING = VIN[-6:]
OTHER = "654321"


def vin_truck(vin=VIN, **replies):
    car = truck()
    car["replies"]["0902"] = {"10": "7F 09 02 11"}
    for block, part in (("01", vin[:5]), ("02", vin[5:11]), ("03", vin[11:])):
        car["modules"]["10"][f"3C{block}"] = f"7C {block} " + ascii_hex(part)
    car["replies"].update(replies)
    return car


@pytest.fixture
def folder(data_home):
    d = data_home / "vehicles" / NAME
    d.mkdir(parents=True)
    ending(d, ENDING)
    return d


def ending(folder, last6, make="Chevrolet"):
    line = f"- VIN ending: {last6}\n" if last6 else ""
    (folder / "profile.md").write_text(f"# Demo truck\n- Make: {make}\n{line}", encoding="utf-8")


@pytest.fixture
def plug(monkeypatch, folder):
    monkeypatch.setattr(session, "LATE_WAIT", 0.01)
    monkeypatch.setattr("autodiag.capture.clear.time.sleep", lambda s: None)
    return lambda car: install(monkeypatch, Adapter(car, gm.PROFILE))


def go(*argv):
    return main([*argv, "--vehicle", NAME])


def files(folder):
    return sorted(p.name for p in folder.rglob("*") if p.is_file())


def record(folder):
    return json.loads(max((folder / "scans").glob("scan_*.json")).read_text(encoding="utf-8"))


def shows_no_more_than_the_ending(text):
    """No piece of the VIN before its last 6, as text or as the hex that spells it."""
    flat = re.sub(r"\s", "", text)
    for piece in (VIN[:5], VIN[5:11]):
        assert piece not in text
        assert ascii_hex(piece).replace(" ", "") not in flat
    assert VIN not in text


# ------------------------------------------------------------------------------- 1. the right-car check

COMMANDS = {
    "scan": ("scan",),
    "scan --modules": ("scan", "--modules"),
    "module read": ("module", "read", "1940"),
    "module discover": ("module", "discover"),
    "clear": ("clear", "--yes"),
}


@pytest.mark.parametrize("name", COMMANDS)
def test_right_folder_passes_on_the_vin_blocks(name, plug, folder, capsys):
    hw = plug(vin_truck())
    assert go(*COMMANDS[name]) == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert "isn't checked" not in out and "did not give its VIN" not in out
    assert [c for c in hw.log if c in ("3C01", "3C02", "3C03")][:3] == ["3C01", "3C02", "3C03"]


@pytest.mark.parametrize("name", COMMANDS)
def test_wrong_folder_is_refused_and_saves_nothing(name, plug, folder, capsys):
    ending(folder, OTHER)
    before = files(folder)
    hw = plug(vin_truck())
    assert go(*COMMANDS[name], "--json") == 5
    out = capsys.readouterr()
    assert "vin_mismatch" in out.out + out.err
    shows_no_more_than_the_ending(out.out + out.err)
    assert [f for f in files(folder) if f != session.PROTOCOL_FILE] == before
    assert "04" not in hw.log and not any(c.startswith(("19", "22")) for c in hw.log)


@pytest.mark.parametrize("resets", [True, False])
@pytest.mark.parametrize("name", ["scan", "module read"])
def test_the_wrong_folder_is_named_and_the_adapter_reset_when_its_header_stays_set(name, resets, plug, folder, capsys):
    ending(folder, OTHER)
    hw = plug(vin_truck())
    stuck = ("ATSH686AF1",) if resets else ("ATSH686AF1", "ATD")
    hw.hook = lambda c: ["?"] if c in stuck and "3C03" in hw.log else None
    assert go(*COMMANDS[name], "--json") == 5
    out = capsys.readouterr()
    assert "vin_mismatch" in out.out + out.err
    assert "ATD" in hw.log[hw.log.index("3C03") :]


def test_clear_goes_to_the_car_after_the_vin_blocks_were_read(plug, folder, capsys):
    hw = plug(vin_truck())
    assert go("clear", "--yes") == 0, capsys.readouterr().err
    end = hw.log.index("04")
    last_header = max(i for i, c in enumerate(hw.log) if c.startswith("ATSH"))
    assert last_header < max(i for i, c in enumerate(hw.log[:end]) if c == "ATD")


def test_clear_is_refused_when_the_adapter_will_not_confirm_its_own_header(plug, folder, capsys):
    hw = plug(vin_truck())
    hw.hook = lambda c: ["?"] if c == "ATD" and hw.log.count("3C01") == 2 else None  # after the scan's own read
    assert go("clear", "--yes", "--json") == 5
    assert "clear_header_set" in capsys.readouterr().out
    assert "04" not in hw.log and record(folder)["taken_by"] == "clear"


def test_clear_stops_when_the_adapter_will_not_confirm_its_own_header_after_the_first_vin_read(plug, folder, capsys):
    hw = plug(vin_truck())
    hw.hook = lambda c: ["?"] if c == "ATD" and "3C01" in hw.log else None
    assert go("clear", "--yes", "--json") == 3
    assert "adapter_setup_failed" in capsys.readouterr().out
    assert "04" not in hw.log and not (folder / "scans").exists()


GARBLED = {
    "a wrong check digit": lambda m: m.update({"3C02": "7C 02 " + ascii_hex(BAD_DIGIT[5:11])}),
    "a refused block": lambda m: m.update({"3C02": "7F 3C 02 31"}),
    "a silent block": lambda m: m.pop("3C03"),
    "a short block": lambda m: m.update({"3C01": "7C 01 " + ascii_hex(VIN[:4])}),
    "letters no VIN has": lambda m: m.update({"3C01": "7C 01 " + ascii_hex("IOQ00")}),
}


@pytest.mark.parametrize("how", GARBLED)
def test_a_garbled_vin_read_is_no_vin_never_a_mismatch(how, plug, folder, capsys):
    ending(folder, OTHER)
    car = vin_truck()
    GARBLED[how](car["modules"]["10"])
    plug(car)
    assert go("scan") == 0, capsys.readouterr().err
    assert "did not give its VIN" in capsys.readouterr().out


def test_the_blocks_are_not_read_when_mode_09_gave_the_vin(plug, folder):
    car = vin_truck()
    b = ascii_hex("\0\0\0" + VIN).split()
    car["replies"]["0902"] = {"10": [f"49 02 {i + 1:02X} " + " ".join(b[4 * i : 4 * i + 4]) for i in range(5)]}
    hw = plug(car)
    assert go("scan") == 0
    assert "3C01" not in hw.log and record(folder)["vin"] == VIN


def test_the_blocks_are_not_read_without_a_gm_profile(plug, folder):
    ending(folder, ENDING, make="Honda")
    hw = plug(vin_truck())
    assert go("scan") == 0
    assert not any(c.startswith("3C") for c in hw.log)


def test_the_saved_scan_does_not_hold_the_vin_the_blocks_gave(plug, folder):
    plug(vin_truck())
    assert go("scan") == 0
    for p in (folder / "scans").iterdir():
        shows_no_more_than_the_ending(p.read_text(encoding="utf-8"))
    assert record(folder)["vin"] is None


def test_the_scan_after_the_vin_blocks_reads_the_same_as_without_them(plug, folder):
    """The adapter is back on the car's own header with headers on: every later reply is what a truck that gives no
    VIN at all gives."""
    plug(vin_truck())
    assert go("scan") == 0
    with_vin = record(folder)
    for p in (folder / "scans").iterdir():
        p.unlink()
    car = vin_truck()
    for b in ("3C01", "3C02", "3C03"):
        del car["modules"]["10"][b]
    plug(car)
    assert go("scan") == 0
    assert with_vin["raw_replies"] == record(folder)["raw_replies"]
    assert with_vin["codes"]["stored"] == ["P1870", "P0455"]


def test_whole_needs_all_three_blocks():
    parts = [VIN[:5].encode(), VIN[5:11].encode(), VIN[11:].encode()]
    assert vin_read.whole(parts) == VIN
    assert vin_read.whole(parts[:2]) is None
    assert vin_read.whole([parts[0], parts[2], parts[1]]) is None


# ------------------------------------------------------------------------------- 2. only the last 6 on screen

SHOWS = {
    "scan --modules": ("scan", "--modules"),
    "module read vin": ("module", "read", "01", "02", "03"),
    "module read every": ("module", "read"),
}


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("name", SHOWS)
def test_no_command_shows_more_than_the_last_6(name, as_json, plug, folder, capsys):
    plug(vin_truck())
    assert go(*SHOWS[name], *(["--json"] if as_json else [])) == 0, capsys.readouterr().err
    out = capsys.readouterr()
    shows_no_more_than_the_ending(out.out + out.err)
    assert "VIN, part 1" in out.out and ENDING in out.out
    for md in folder.rglob("*.md"):  # a report may be printed or pasted later
        shows_no_more_than_the_ending(md.read_text(encoding="utf-8"))


def test_the_saved_json_keeps_the_blocks_as_read(plug, folder):
    plug(vin_truck())
    assert go("scan", "--modules") == 0
    reads = {r["name"]: r["value"] for r in record(folder)["module_codes"]["reads"]}
    assert [reads[f"VIN, part {n}"] for n in (1, 2, 3)] == [VIN[:5], VIN[5:11], VIN[11:]]


@pytest.mark.parametrize("cmd", [("triage",), ("next",), ("report",), ("trend",)])
def test_readers_of_the_saved_scan_do_not_show_the_vin(cmd, plug, folder, capsys):
    plug(vin_truck())
    assert go("scan", "--modules") == 0
    capsys.readouterr()
    argv = (
        [cmd[0], str(max((folder / "scans").glob("scan_*.json")))] if cmd == ("triage",) else [*cmd, "--vehicle", NAME]
    )
    for extra in ([], ["--json"]):
        main([*argv, *extra])
        out = capsys.readouterr()
        shows_no_more_than_the_ending(out.out + out.err)


def test_the_scorecard_hand_off_and_compare_do_not_show_the_vin(plug, folder, capsys):
    plug(vin_truck())
    assert go("scan", "--modules") == 0
    made = ("--year", "2005", "--make", "Chevrolet", "--model", "Test", "--price", "5000")
    listings = folder.parent.parent / "listings"
    car, other = listings / "listed-truck", listings / "other-truck"
    steps = [("scorecard", "init", str(d), *made) for d in (car, other)]
    steps.append(("scorecard", "fill-obd", str(car), "--scan", str(max((folder / "scans").glob("scan_*.json")))))
    steps += [("scorecard", a, str(car)) for a in ("grade", "status", "render", "sheet", "handoff")]
    capsys.readouterr()
    for argv in [*steps, ("compare", car.name, other.name), ("compare", car.name, other.name, "--json")]:
        assert main([*argv]) == 0, argv
        out = capsys.readouterr()
        shows_no_more_than_the_ending(out.out + out.err)
    for f in listings.rglob("*"):
        if f.suffix in (".md", ".html", ".json", ".txt"):
            shows_no_more_than_the_ending(f.read_text(encoding="utf-8"))


def test_masked_read_leaves_other_reads_alone():
    r = {"name": "Oil life", "value": "50", "raw": "32"}
    assert vin_check.masked_read(r) is r


# ------------------------------------------------------------------------------- 3. Mode 03 silent


def silent_truck(count, mil=0):
    car = vin_truck()
    del car["replies"]["03"]
    car["replies"]["0101"] = {"10": f"41 01 {mil | count:02X} 07 65 00"}
    return car


def test_03_silent_with_a_count_of_0_is_none(plug, folder, capsys):
    plug(silent_truck(0))
    assert go("scan") == 0
    assert "PCM: none (no reply to 03, and its own 01 01 counts 0 codes)" in capsys.readouterr().out
    rec = record(folder)
    assert "03" not in (rec.get("dtc_undecoded") or []) and rec["ecus"]["PCM"]["stored"] == []
    md = max((folder / "scans").glob("scan_*.md"))
    back = sd.from_markdown(md.read_text(encoding="utf-8"), md.name)
    assert "03" not in (back.get("dtc_undecoded") or []) and back["ecus"]["PCM"]["stored"] == []
    _found, unread, _mil, _gaps, _mods = triage.load_scan(max((folder / "scans").glob("scan_*.json")))
    assert "stored" not in unread


@pytest.mark.parametrize("car", [silent_truck(2), silent_truck(0, mil=0x80)], ids=["count 2", "count 0, lamp on"])
def test_03_silent_without_a_clean_count_stays_unknown(car, plug, folder, capsys):
    plug(car)
    assert go("scan") == 0
    assert re.search(r"Stored \(confirmed\)\s+no ECU answered \(codes unknown\)", capsys.readouterr().out)
    assert "03" in record(folder)["dtc_undecoded"]


def test_the_count_is_the_silent_ecus_own():
    pcm0, tcm2 = "48 6B 10 41 01 00 07 65 00 AA", "48 6B 18 41 01 02 07 65 00 AA"
    assert sd.none_by_count(["NO DATA"], [pcm0, tcm2]) == {"486B10"}
    assert sd.none_by_count(["NO DATA"], []) == set()
    assert sd.none_by_count(["CAN ERROR"], [pcm0]) == set()
    assert sd.none_by_count(["48 6B 10 7F 03 00 00 22 AA"], [pcm0]) == set()


def test_a_can_or_kwp_ecu_must_answer_03():
    assert sd.none_by_count(["NO DATA"], ["7E8 06 41 01 00 07 65 00"]) == set()
    assert sd.none_by_count(["NO DATA"], ["86 F1 10 41 01 00 07 65 00 AA"]) == set()


def test_clear_goes_on_when_03_is_silent_and_every_count_is_0(plug, folder, capsys):
    """The owner approved this rule: an older car with no codes may stay silent to 03, and its count says so."""
    hw = plug(silent_truck(0))
    assert go("clear", "--yes", "--json") == 0, capsys.readouterr().err
    assert hw.log.count("04") == 1 and hw.log.index("03") < hw.log.index("04")
    assert record(folder)["taken_by"] == "clear"


NO_PENDING = {"10": "47 00 00 00 00 00 00"}
TWO = {"10": "41 00 BE 3E B8 11", "18": "41 00 80 00 00 00"}  # engine and transmission computers answer 0100


def two_silent(tcm_0101, roster=True):
    car = silent_truck(0)
    if roster:
        car["replies"]["0100"] = dict(TWO)
        car["replies"]["07"] = {"10": "47 00 00 00 00 00 00", "18": "47 00 00 00 00 00 00"}
    if tcm_0101:
        car["replies"]["0101"]["18"] = tcm_0101
    return car


def changed(**replies):
    car = silent_truck(0)
    for mode, reply in replies.items():
        car["replies"][mode.lstrip("m")] = reply
    return car


def test_clear_goes_on_when_two_silent_computers_both_count_0(plug, folder, capsys):
    hw = plug(two_silent("41 01 00 07 65 00"))
    assert go("clear", "--yes") == 0, capsys.readouterr().err
    assert hw.log.count("04") == 1


NO_CLEAR = {
    "count above 0": silent_truck(2),
    "count 0 but the lamp is on": silent_truck(0, mil=0x80),
    "no 01 01 reply": changed(m0101="NO DATA"),
    "a 01 01 reply cut short": changed(m0101={"10": "41 01 00"}),
    "two silent, one counts 2": two_silent("41 01 02 07 65 00"),
    "two silent, one gives no count": two_silent(None),
    "two silent, the one that counts 2 did not answer 0100": two_silent("41 01 02 07 65 00", roster=False),
    "a second computer heard only on 07": changed(m07={**NO_PENDING, "18": "47 07 00 00 00 00 00"}),
    "a second computer heard only on 0A": changed(m0A={"18": "4A 07 00 00 00 00 00"}),
    "CAN ERROR on 03": changed(m03="CAN ERROR"),
    "BUS ERROR on 03": changed(m03="BUS ERROR"),
    "03 refused, not supported": changed(m03={"10": "7F 03 00 00 00 11"}),
    "03 refused, busy": changed(m03={"10": "7F 03 00 00 00 21"}),
    "03 refused by a computer that did not answer 0100": changed(m03={"18": "7F 03 00 00 00 11"}),
    "silent 07": changed(m07="NO DATA"),
    "silent 07, 03 answered with none": changed(m07="NO DATA", m03={"10": "43 00 00 00 00 00 00"}),
}


@pytest.mark.parametrize("why", NO_CLEAR)
def test_clear_still_refuses_a_silent_03_that_is_not_known_to_be_none(why, plug, folder, capsys):
    hw = plug(NO_CLEAR[why])
    assert go("clear", "--yes", "--json") == 5
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "clear_codes_unknown" and "04" not in hw.log
    assert ("mode 07" if "silent 07" in why else "mode 03") in out["cause"]
    assert ("counts 0 codes" in out["cause"]) is ("silent 07" not in why)
    assert record(folder)["taken_by"] == "clear"  # the scan is kept


@pytest.mark.parametrize("request_", ["0100", "0101", "07"])
@pytest.mark.parametrize(
    "bad", ["48 6B 18 41 01 82 <DATA ERROR", "BUS ERROR", "BUFFER FULL", "48 6B 18 41", "48 6B 18 41 0"]
)
def test_clear_refuses_a_silent_03_when_another_reply_came_in_damaged(request_, bad, plug, folder, capsys):
    """The damaged line may be a second computer's: its codes would be unknown."""
    hw = plug(silent_truck(0))
    good = {
        "0100": "48 6B 10 41 00 BE 3E B8 11 AA",
        "0101": "48 6B 10 41 01 00 07 65 00 AA",
        "07": "48 6B 10 47 00 00 00 00 00 00 AA",
    }[request_]
    hw.hook = lambda c: [good, bad] if c == request_ and "0902" in hw.log else None
    assert go("clear", "--yes", "--json") == 5
    assert "clear_codes_unknown" in capsys.readouterr().out and "04" not in hw.log


@pytest.mark.parametrize("reply", [[], ["SEARCHING..."], ["BUS INIT: ...OK"]], ids=["empty", "searching", "bus init"])
def test_clear_refuses_a_03_read_that_never_finished(reply, plug, folder, capsys):
    """No NO DATA: the adapter never said the car stayed silent, so an answer may have been lost."""
    hw = plug(silent_truck(0))
    hw.hook = lambda c: reply if c == "03" else None
    assert go("clear", "--yes", "--json") == 5
    assert "clear_codes_unknown" in capsys.readouterr().out and "04" not in hw.log


def test_clear_goes_on_when_the_bus_starts_up_before_the_no_data(plug, folder, capsys):
    hw = plug(silent_truck(0))
    hw.hook = lambda c: ["BUS INIT: ...OK", "NO DATA"] if c == "03" else None
    assert go("clear", "--yes") == 0, capsys.readouterr().err
    assert hw.log.count("04") == 1


def test_the_check_after_a_clear_reads_a_silent_03_by_the_count(plug, folder, capsys):
    car = vin_truck()
    hw = plug(car)

    def cleared(c):
        if c == "04":
            del car["replies"]["03"]
            car["replies"]["0101"] = {"10": "41 01 00 07 65 00"}

    hw.hook = cleared
    assert go("clear", "--yes") == 0, capsys.readouterr().err
    assert re.search(r"Stored\s+PCM: none \(no reply to 03", capsys.readouterr().out)


# ---- items 4 and 5: trend
def row(tid, cid, value, limit, ecu="PCM"):
    raw = {"value_raw": f"{value:04X}", "limit_raw": f"{limit:04X}"}
    return {
        "ecu": ecu,
        "tid": f"{tid:02X}",
        "cid": f"{cid:02X}",
        "monitor": "x",
        **raw,
        **judge(tid, cid, value, limit),
    }


def save(folder, stamp, rows, **over):
    rec = sd.new_scan(stamp)
    rec["mode06_class2"] = {"records": rows, "raw": {}, "skipped": 0}
    rec.update(over)
    (folder / "scans").mkdir(exist_ok=True)
    (folder / "scans" / f"scan_{stamp}.json").write_text(json.dumps(rec), encoding="utf-8")


def text(capsys, *argv):
    capsys.readouterr()
    assert go("trend", *argv) == 0
    return capsys.readouterr().out


def test_trend_uses_a_class2_scan(folder, capsys):
    save(folder, "2026-01-05_0900", [row(0x03, 0x01, 100, 1000), row(0x03, 0x05, 10, 1000)])
    save(folder, "2026-02-05_0900", [row(0x03, 0x01, 900, 1000), row(0x03, 0x05, 10, 1000)])
    res = trend.build(folder)
    assert res["sources"]["scans"] == ["scan_2026-01-05_0900", "scan_2026-02-05_0900"]
    by = {m["id"]: m for m in res["measures"]}
    m = by["mode06:tid03:cid01"]
    assert [p["value"] for p in m["points"]] == [100, 900] and m["better"] == "lower"
    assert (m["change"]["verdict"], m["tid"], m["cid"], m["mid"], m["bank"]) == ("worse", 3, 1, None, 1)
    assert res["flags"] == ["mode06:tid03:cid01"] and by["mode06:tid03:cid05"]["change"]["verdict"] == "steady"
    out = text(capsys, "--all")
    assert "Secondary air injection (AIR), bank 1 (Mode 06 TID 03 CID 01, counts)" in out and "WORSE" in out
    assert "2 scan dates" in out
    assert go("trend", "--chart", "reports/t.svg") == 0 and go("report") == 0


def test_a_minimum_limit_is_worse_when_the_value_falls(folder):
    save(folder, "2026-01-05_0900", [row(0x03, 0x83, 60000, 20000)])
    save(folder, "2026-02-05_0900", [row(0x03, 0x83, 10000, 20000)])
    (m,) = trend.build(folder)["measures"]
    assert m["better"] == "higher" and m["change"]["crossed"] and m["points"][-1]["status"] == "fail"


def test_a_result_without_a_verdict_is_no_reading(folder, capsys):
    save(folder, "2026-01-05_0900", [row(0x03, 0x01, 0, 0), row(0x02, 0x04, 5, 6)])
    res = trend.build(folder)
    assert res["measures"] == [] and list(res["sources"]["no_verdict"]) == ["scan_2026-01-05_0900"]
    line = "No Mode 06 readings from scan_2026-01-05_0900: none of its results has a pass or fail to trend"
    assert text(capsys).count(line + " (0 pass, 0 fail, 1 not run, 1 without a verdict)") == 1


def test_a_second_computers_result_is_its_own_measure(folder):
    save(folder, "2026-01-05_0900", [row(0x03, 0x01, 1, 9), row(0x03, 0x01, 2, 9, ecu="TCM")])
    assert [m["id"] for m in trend.build(folder)["measures"]] == ["mode06:tid03:cid01", "mode06:tid03:cid01:TCM"]


def test_a_real_scan_of_the_fake_truck_reaches_the_trend(plug, folder, capsys):
    plug(vin_truck())
    assert go("scan") == 0
    assert "1 scan dates" in text(capsys)


@pytest.mark.parametrize("scans", [1, 2])
def test_a_skipped_scan_is_named_once(scans, plug, folder, capsys, monkeypatch):
    """Two scans stopped in the same minute are two files; each is named once, by its own name."""
    monkeypatch.setattr(scan_mod.home, "stamp", lambda when=None: "2026-01-05_0900")
    hw = plug(vin_truck())

    def stop(c):
        if c.startswith("06"):
            raise KeyboardInterrupt

    hw.hook = stop
    for _ in range(scans):
        main(["scan", "--vehicle", NAME])
    lines = [ln for ln in text(capsys).splitlines() if ln.startswith("Skipped")]
    names = ["scan_2026-01-05_0900", "scan_2026-01-05_0900_2"][:scans]
    assert [ln.split(":")[0] for ln in lines] == [f"Skipped {n}" for n in names]
