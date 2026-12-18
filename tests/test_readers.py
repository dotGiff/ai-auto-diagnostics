"""autodiag.readers: the shared scan parser and log helpers, moved unchanged from the old repo's tools/scorecard.py.

The old repo tested these through the scorecard and analysis tools (test_obd_tool, test_compare, test_clear_check,
test_evap_check, test_previsit). The parts of those tests that check the helpers themselves are ported here; the rest
moves with analysis (ticket 5) and purchase (ticket 6). Data is synthetic, apart from the bundled example scans (VIN
masked).
"""

import ast
import json
from pathlib import Path

import pytest

from autodiag import readers
from autodiag.readers import PARTIAL, is_cruise, is_warm_idle, load_log, parse_scan
from autodiag.scan_data import load_scan

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "autodiag"
EXAMPLE_SCANS = ROOT / "tests" / "fixtures" / "scan_data" / "example"
UNDECODED = "couldn't decode (reply under Raw DTC replies; codes unknown, NOT none)"


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


# ----------------------------------------------------------------------------- parse_scan
def test_read_scan_falls_back_to_the_json(tmp_path):
    """A scan whose .md is gone reads from its .json: the same codes, monitors and counters; unread codes stay
    unknown."""
    kestrel = ROOT / "tests" / "fixtures" / "kestrel" / "scans" / "scan_2026-12-01_1714"
    want = parse_scan(kestrel.with_suffix(".md"))
    assert readers.read_scan(kestrel.with_suffix(".json")) == want  # the .md twin wins when it is there
    js = tmp_path / "scan_2026-12-01_1714.json"
    rec = load_scan(kestrel.with_suffix(".json"))
    js.write_text(json.dumps(rec), encoding="utf-8")
    got = readers.read_scan(js)
    for key in ("dtcs", "dtcs_undecoded", "mil", "monitors", "distance_km", "warmups", "date"):
        assert got[key] == want[key], key
    assert [(r["val"], r["min"], r["max"], r["fail"]) for r in got["mode06"]] == [
        (r["val"], r["min"], r["max"], r["fail"]) for r in want["mode06"]
    ]
    rec.update(dtc_undecoded=["07", "03"], codes={"stored": [], "pending": [], "permanent": []})
    js.write_text(json.dumps(rec), encoding="utf-8")
    assert readers.read_scan(js)["dtcs_undecoded"] == ["stored", "pending"]


def test_undecoded_code_lists_are_marked(tmp_path):
    """Old test_obd_tool ScorecardUndecoded (#39): a reply it couldn't decode is listed, never read as no codes."""
    md = (
        f"# Scan 2026-12-02_1200\nStored (confirmed)   {UNDECODED}\nPending              {UNDECODED}\n"
        f"Permanent            {UNDECODED}\n"
    )
    scan = parse_scan(write(tmp_path, "scan_2026-12-02_1200.md", md))
    assert scan["dtcs_undecoded"] == ["stored", "pending", "permanent"]
    assert scan["dtcs"] == {"stored": [], "pending": [], "permanent": []}


@pytest.mark.parametrize("stem", ["scan_2026-11-28_1127", "scan_2026-12-01_1714"])
def test_example_code_lists_match_the_scan_record(stem):
    """Old test_compare: the parsed code lists are the scan's (here checked against scan_data's record)."""
    path = EXAMPLE_SCANS / f"{stem}.md"
    assert parse_scan(path)["dtcs"] == load_scan(path)["codes"]


@pytest.mark.parametrize(
    ("stem", "km", "miles", "warmups"),
    [("scan_2026-11-28_1127", 1649.0, 1025, 61.0), ("scan_2026-12-01_1714", 1951.0, 1212, 68.0)],
)
def test_example_since_clear_counters(stem, km, miles, warmups):
    """Old test_clear_check: parse_scan reads the same since-clear counters the old fill-obd showed: 1,025 mi / 61 and
    1,212 mi / 68 warm-ups."""
    scan = parse_scan(EXAMPLE_SCANS / f"{stem}.md")
    assert scan["distance_km"] == km
    assert round(scan["distance_km"] * readers.KM_TO_MI) == miles
    assert scan["warmups"] == warmups
    assert scan["minutes_since_clear"] is None


def test_example_scan_header_and_mode06():
    """Old test_evap_check: the EVAP monitor's failing Mode 06 reading is -519.0."""
    scan = parse_scan(EXAMPLE_SCANS / "scan_2026-12-01_1714.md")
    assert scan["date"] == "2026-12-01"
    assert scan["vin"] == "3FA**************"  # masked: not a 17-character VIN, so kept as written
    assert scan["mil"] is True
    assert len(scan["monitors"]) == 8
    assert len(scan["mode06"]) == 60
    fails = [(m["name"], m["val"]) for m in scan["mode06"] if m["fail"]]
    assert ("Catalyst Monitor Bank 2", 0.546875) in fails
    assert ('EVAP Monitor (0.090")', -519.0) in fails


def test_synthetic_scan_fields(tmp_path):
    md = "\n".join(
        [
            "# Scan 2026-12-02_0900",
            "VIN: 1FTFW1EF2EF123456",
            "Calibration ID: CAL-TEST-1",
            "CVN: 0000ABCD",
            "Stored (confirmed)   PCM: P0171, P0174",
            "Pending              none",
            "MIL (check engine light): OFF   DTC count: 2",
            "  CATALYST_MONITORING      complete",
            "  EVAPORATIVE_SYSTEM_MONITORING  incomplete",
            "  Distance traveled since codes cleared 100.0 mile",
            "  Number of warm-ups since codes cleared 5.0 count",
            "  Time since trouble codes cleared 2.0 hour",
            "  Misfire Cylinder 1  Misfire count  val=12.0 count  min=0.0 max=10.0 <-- FAIL",
        ]
    )
    scan = parse_scan(write(tmp_path, "scan_2026-12-02_0900.md", md))
    assert scan["vin"] == "1FTFW1EF2EF123456"
    assert (scan["calid"], scan["cvn"]) == ("CAL-TEST-1", "0000ABCD")
    assert scan["dtcs"] == {"stored": ["P0171", "P0174"], "pending": [], "permanent": []}
    assert scan["dtcs_undecoded"] == []
    assert scan["mil"] is False
    assert scan["monitors"] == {"CATALYST_MONITORING": "complete", "EVAPORATIVE_SYSTEM_MONITORING": "incomplete"}
    assert scan["distance_km"] == pytest.approx(100.0 / readers.KM_TO_MI)
    assert scan["warmups"] == 5.0
    assert scan["minutes_since_clear"] == 120.0
    assert scan["mode06"] == [
        {
            "name": "Misfire Cylinder 1",
            "desc": "Misfire count",
            "fail": True,
            "val": 12.0,
            "min": 0.0,
            "max": 10.0,
            "unit": "count",
            "status": "FAIL",
        }
    ]


def test_missing_sections_come_back_empty(tmp_path):
    scan = parse_scan(write(tmp_path, "notes.md", "# nothing here\n"))
    assert scan["date"] is None
    assert scan["vin"] is None
    assert scan["mil"] is None
    assert scan["mode06"] == [] and scan["monitors"] == {}


def test_partial_text():
    # Pins user-facing text on purpose: the old handoff parses it with re.escape(PARTIAL). Its usage tests come with
    # ticket 6.
    assert PARTIAL == "(couldn't decode the rest: more may be missing)"


# ----------------------------------------------------------------------------- load_log, is_warm_idle, is_cruise
def test_load_log_forward_fills_slow_pids(tmp_path):
    csv_text = "t_s,rpm,speed_kph,coolant_C\n0,700,0,85\n1,710,,\n2,,0,\n3,720,,86\n"
    cols, rows = load_log(write(tmp_path, "log.csv", csv_text))
    assert cols == ["t_s", "rpm", "speed_kph", "coolant_C"]
    assert [r["rpm"] for r in rows] == [700.0, 710.0, 710.0, 720.0]
    assert [r["coolant_C"] for r in rows] == [85.0, 85.0, 85.0, 86.0]
    assert [r["speed_kph"] for r in rows] == [0.0, 0.0, 0.0, 0.0]


def test_load_log_blank_before_first_value_stays_none(tmp_path):
    cols, rows = load_log(write(tmp_path, "log.csv", "t_s,speed_kph,event\n0,,start\n1,50,\n"))
    assert rows[0]["speed_kph"] is None
    assert rows[1]["speed_kph"] == 50.0
    assert rows[0]["event"] is None and rows[1]["event"] is None  # text columns are not numbers


def test_load_log_empty_file(tmp_path):
    assert load_log(write(tmp_path, "log.csv", "")) == ([], [])


@pytest.mark.parametrize(
    ("row", "want"),
    [
        ({"speed_kph": 0.0, "rpm": 700.0, "coolant_C": 85.0}, True),
        ({"speed_kph": 0.0, "rpm": 700.0, "coolant_C": 80.0}, True),
        ({"speed_kph": 0.0, "rpm": 700.0, "coolant_C": 79.9}, False),  # not warm yet
        ({"speed_kph": 0.0, "rpm": 1000.0, "coolant_C": 85.0}, False),  # held revs
        ({"speed_kph": 2.0, "rpm": 700.0, "coolant_C": 85.0}, False),  # rolling (over 1 mph)
        ({"speed_kph": None, "rpm": 700.0, "coolant_C": 85.0}, False),  # speed unknown
        ({"speed_kph": 0.0, "rpm": None, "coolant_C": 85.0}, False),  # RPM unknown
        ({"speed_kph": 0.0, "rpm": 700.0}, False),  # coolant unknown
    ],
)
def test_is_warm_idle(row, want):
    assert is_warm_idle(row) is want


@pytest.mark.parametrize(
    ("kph", "want"),
    [(72.0, False), (72.5, True), (100.0, True), (120.7, True), (120.8, False), (None, False)],
)
def test_is_cruise(kph, want):
    """45 to 75 mph, inclusive."""
    assert is_cruise({"speed_kph": kph}) is want


# ----------------------------------------------------------------------------- one home each
HOMES = {
    "resolve_dir": "home.py",
    "load_log": "readers.py",
    "is_warm_idle": "readers.py",
    "is_cruise": "readers.py",
    "parse_scan": "readers.py",
    "read_scan": "readers.py",
    "PARTIAL": "readers.py",
}


def top_level_names(tree):
    """Names a module binds at its top level: functions, classes, and assignment targets."""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node.name
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                yield from (n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id


def test_shared_helpers_are_defined_once():
    found = [
        (name, str(path.relative_to(SRC)))
        for path in sorted(SRC.rglob("*.py"))
        for name in top_level_names(ast.parse(path.read_text(encoding="utf-8")))
        if name in HOMES
    ]
    assert sorted(found) == sorted(HOMES.items())


def test_mode06_status_survives_both_readers(tmp_path):
    """Audit B-1: a "(not run)" row stays NOT RUN through the .md reader and the .json reader alike."""
    md = "## Mode 6\n  Catalyst Monitor Bank 1   Unknown   val=0.0 ratio min=0.0 ratio max=0.0 ratio   (not run)\n"
    assert parse_scan(write(tmp_path, "scan_2026-12-02_0900.md", md))["mode06"][0]["status"] == "NOT RUN"
