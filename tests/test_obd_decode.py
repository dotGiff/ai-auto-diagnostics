"""autodiag.j1979 and `autodiag scan` held field by field to python-OBD 0.7.3's recorded output
(tests/fixtures/obd_decode, recorded before python-OBD was removed). python-OBD is not needed or imported here.

Deliberate differences, each named where it is checked:
- Freeze-frame code titles come from OBDex (autodiag.code_titles), not python-OBD's table.
- Mode 02 requests carry the frame number (020C00, as SAE J1979 has it); python-OBD sent 020C.
- Mode 06 asks only the MIDs a supported-MID reply names, not the support MIDs (0600, 0620 ...) a second time.
- Since ticket 4c the scan also reads every other supported Mode 01 PID and Mode 09 info type and saves every reply:
  the .md gains sections after "Raw DTC replies" and the .json gains raw_replies, supported, values and flags. The
  goldens are compared up to those additions (OURS_ONLY); tests/test_scan_all_values.py covers them.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from autodiag import code_titles, j1979
from autodiag import scan_data as sd
from autodiag.adapter import session
from autodiag.capture import scan as scan_mod
from fake_car import FakeCar
from golden_cars import SCENARIOS

GOLD = Path(__file__).resolve().parent / "fixtures" / "obd_decode"
DEC = json.loads((GOLD / "decoders.json").read_text(encoding="utf-8"))
STAMP = "2026-12-08_1200"


def hexes(s):
    return [int(t, 16) for t in s.split()] if isinstance(s, str) else list(s)


def qty(v):
    """A decoded value as the golden file stores it: (printed text, scan .json value, units)."""
    q = sd._qty(v)
    return str(v), q["value"], q["units"]


def as_gold(sample):
    return sample["str"], sample["value"], sample["units"]


# ----------------------------------------------------------------------------- unit and scaling IDs
@pytest.mark.parametrize("uid", sorted(DEC["uas"]))
def test_every_unit_and_scaling_id(uid):
    for s in DEC["uas"][uid]:
        assert qty(j1979.uas(int(uid, 16), s["bytes"])) == as_gold(s), s["bytes"]


def test_unknown_unit_and_scaling_id_is_none():
    assert j1979.uas(0x42, [0, 1]) is None and not j1979.known_uas(0x42)


# ----------------------------------------------------------------------------- PIDs (live and freeze frame)
@pytest.mark.parametrize("name", sorted(DEC["pids"]))
def test_every_scan_pid(name):
    g = DEC["pids"][name]
    base = name.removeprefix("DTC_")
    pid = j1979.SCAN_PIDS[base][0]
    assert g["command"] == ("02" if name.startswith("DTC_") else "01") + f"{pid:02X}"
    if not name.startswith("DTC_"):
        assert g["desc"] == sd.PID_DESC[name]
    for s in g["samples"]:
        assert qty(j1979.pid_value(base, s["bytes"])) == as_gold(s), s["bytes"]


def test_fuel_status():
    for s in DEC["fuel_status"]:
        assert qty(j1979.fuel_status(hexes(s["bytes"]))) == as_gold(s), s["bytes"]


# ----------------------------------------------------------------------------- readiness
def test_readiness():
    for s in DEC["status"]:
        r = j1979.readiness(hexes(s["bytes"]))
        rec = sd.new_scan(STAMP)
        sd.set_status(rec, r)
        assert (rec["mil"], rec["dtc_count"], rec["ignition"]) == (s["mil"], s["dtc_count"], s["ignition"])
        assert rec["readiness"] == s["readiness"], s["bytes"]
        lines = [f"MIL (check engine light): {'ON' if r.mil else 'off'}   DTC count: {r.dtc_count}"]
        lines += [f"  {k:32s} {'complete' if done else 'INCOMPLETE'}" for k, done in r.monitors.items()]
        assert lines == s["lines"], s["bytes"]


def test_readiness_reserved_bit_is_ignored():
    """python-OBD crashed on byte C bit 4 (reserved); it reads as nothing here."""
    hit = [s for s in DEC["status"] if s["reserved_bit"]]
    assert hit
    for s in hit:
        assert None not in j1979.readiness(hexes(s["bytes"])).monitors


# ----------------------------------------------------------------------------- freeze-frame code
def test_freeze_dtc_codes_and_titles():
    """Same codes as python-OBD; the titles are OBDex's (a deliberate difference), and '' for maker codes."""
    for s in DEC["freeze_dtc"]:
        code, title = j1979.freeze_dtc(hexes(s["bytes"]), code_titles.title)
        want_code, _ = ast.literal_eval(s["str"])
        assert code == want_code == s["code"]
        assert title == (code_titles.title(code) or "")
        if not code_titles.is_generic(code) or code == "P0000":
            assert title == ""


def test_code_titles():
    assert code_titles.title("P0420") == "Catalyst System Efficiency Below Threshold Bank 1"
    assert code_titles.title("U0100") == "Lost Communication With ECM/PCM A"
    assert code_titles.title("P1111") is None  # maker code: never looked up
    assert code_titles.title("B1A89") is None


# ----------------------------------------------------------------------------- Mode 06
def test_monitor_tests():
    for m in DEC["monitor"]:
        tests = j1979.monitor_tests(hexes(m["data"]))
        got = [
            {"tid": t.tid, "desc": t.desc, "value": str(t.value), "min": str(t.min), "max": str(t.max)} for t in tests
        ]
        assert got == m["tests"], m["data"]
        # m["uas"] is scan_data.mode06_uas over every record; a test with an unknown ID (0x50) is dropped
        assert {f"{t.tid:02X}": t.uas for t in tests}.items() <= m["uas"].items()


# ----------------------------------------------------------------------------- whole scans
def run_scan(name, tmp_path):
    car = SCENARIOS[name]
    fake = FakeCar(car)  # asserts every command passes guard.blocked
    e = session.Elm(fake, fake.port, 38400)
    md, js = scan_mod.scan(e, tmp_path, stamp=STAMP)
    return fake, md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))


def with_our_titles(text):
    """The golden .md with python-OBD's freeze-frame title swapped for OBDex's (the one deliberate text change)."""

    def sub(m):
        code = m.group(1)
        return f"('{code}', {code_titles.title(code) or ''!r})"

    return re.sub(r"\('([PCBU][0-9A-F]{4})', '[^']*'\)", sub, text)


OURS_ONLY = ("raw_replies", "supported", "values", "flags")  # .json keys added by ticket 4c (see the docstring)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scan_matches_the_golden_markdown(name, tmp_path):
    _, md, _ = run_scan(name, tmp_path)
    gold = with_our_titles((GOLD / f"scan_{name}.md").read_text(encoding="utf-8"))
    assert md[: len(gold)] == gold
    assert md[len(gold) :].startswith("\n## Every supported value\n")  # only 4c's sections follow


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scan_matches_the_golden_json(name, tmp_path):
    _, _, rec = run_scan(name, tmp_path)
    assert set(OURS_ONLY) <= set(rec)
    assert {k: v for k, v in rec.items() if k not in OURS_ONLY} == json.loads(
        (GOLD / f"scan_{name}.json").read_text(encoding="utf-8")
    )


def test_scan_sends_only_guarded_reads_and_mode02_with_frame(tmp_path):
    fake, _, _ = run_scan("can11_spark", tmp_path)
    sent = [c for c in fake.written if c]
    assert "020C00" in sent and "020C" not in sent
    assert not [c for c in sent if c[:2] in ("04", "14")]


def test_mode06_not_asked_on_non_can(tmp_path):
    fake, _, rec = run_scan("iso9141", tmp_path)
    assert not [c for c in fake.written if c.startswith("06")]
    assert rec["mode06"] == [] and "not_read" not in rec


def test_code_titles_file_notice_and_script_name_one_obdex_commit():
    root = Path(__file__).resolve().parents[1]
    pin = re.search(r'^PIN = "([0-9a-f]{40})"', (root / "scripts/build_code_titles.py").read_text("utf-8"), re.M)
    assert pin
    tsv = (root / "src/autodiag/data/code_titles.tsv").read_text("utf-8")
    assert tsv.splitlines()[0].startswith("# ") and pin.group(1) in tsv.splitlines()[0]
    notice = (root / "NOTICE").read_text("utf-8")
    assert pin.group(1) in notice and "CC0-1.0" in notice and "SAE J2012" in notice
    rows = [ln.split("\t") for ln in tsv.splitlines()[1:]]
    assert all(len(r) == 2 and code_titles.is_generic(r[0]) and r[1] for r in rows)
