"""`autodiag triage`: the DTC tables moved from the old check-engine skill, and the scan reader.

OLD_FAMILIES and OLD_TRIAGE are copied from the old skill's tables in their own notation (en dashes made hyphens) and
expanded here the way a person reads them, so they check the package data instead of restating it.
"""

import json
import re

import pytest

from autodiag.cli import main
from autodiag.commands import triage
from autodiag.contract import ExitCode

# The old reference file's "Families" table: codes column, meaning column.
OLD_FAMILIES = [
    ("P0171 / P0174", "System lean, bank 1 / 2"),
    ("P0172 / P0175", "System rich, bank 1 / 2"),
    ("P2195-P2198", "Upstream O2 stuck lean / rich"),
    ("P0100-P0104", "MAF circuit / range"),
    ("P0105-P0109", "MAP circuit / range"),
    ("P0110-P0119, P0125, P0128", "IAT / coolant sensor, slow warm-up"),
    ("P0120-P0124, P2135", "Throttle position"),
    ("P0130-P0167", "O2 sensor circuit, heater, slow response"),
    ("P0300", "Random or multiple misfire"),
    ("P0301-P0312", "Misfire on cylinder N"),
    ("P0316", "Misfire on startup"),
    ("P0201-P0212, P0351-P0362", "Injector / coil circuit"),
    ("P0335 / P0340 / P0016-P0019", "Crank/cam sensor, correlation"),
    ("P0010-P0025", "VVT actuator / solenoid"),
    ("P0400-P0409", "EGR flow / circuit"),
    ("P0420 / P0430", "Catalyst efficiency, bank 1 / 2"),
    ("P0440-P0457", "Evap"),
    ("P0500-P0503", "Vehicle speed sensor"),
    ("P0505-P0507", "Idle control"),
    ("P0560-P0563, P0620-P0625", "System voltage, generator"),
    ("P0600-P0606", "PCM internal"),
    ("P0700-P0799", "Transmission"),
    ("U0100-U0199", "Lost comms with a module"),
]

# The old skill's "which family to work first" rows: number, family name, typical codes. Row 12 has no codes.
OLD_TRIAGE = [
    (1, "Safety and damage", "P030x, P0217, P0562/P0563, P0620-P0625"),
    (2, "Network", "U0xxx"),
    (3, "Sensor circuit", "P0135/P0141, P0335/P0340"),
    (4, "Fuel trim, lean/rich", "P0171/P0174, P0172/P0175, P2195-P2198, P0101"),
    (5, "Misfire", "P0300-P0312, P0316"),
    (6, "VVT/timing, EGR", "P0010-P0025, P0016-P0019, P0400-P0409"),
    (7, "Cooling", "P0128, P0125, P0116"),
    (8, "O2 sensor performance", "P0130-P0167"),
    (9, "Catalyst", "P0420/P0430"),
    (10, "Evap", "P0440-P0457"),
    (11, "Transmission", "P07xx"),
]

# Row 1's codes, each with the safety stop it points at.
OLD_SAFETY_STOPS = {"P030x": "flashing_mil", "P0217": "overheating", "P0562/P0563, P0620-P0625": "charging"}

# Changes to the old tables on purpose (PM, 2026-12-08), erring toward safety.
# Every misfire code is the safety row, not only the literal P030x: cylinders 10 to 12 and startup misfire carry the
# same risk.
WIDENED_SAFETY = "P0300-P0312, P0316"
# Codes that appear only in the old skill's routing text (its hand-off lines to the charging and cooling skills),
# not in its tables. Each takes its family's existing triage row. P0117/P0118 already have a family (P0110-P0119).
ROUTING_FAMILIES = [("P0626, P2503, P2504", "System voltage, generator"), ("P0480", "Cooling fan control circuit")]
ROUTING_TRIAGE = [(1, "Safety and damage", "P0626, P2503, P2504"), (7, "Cooling", "P0117, P0118, P0480")]
ROUTING_SAFETY_STOPS = {"P0626, P2503, P2504": "charging"}

# Families the old triage table never ranked (slice 9 qa): each takes the rank its old "first test" points to.
UNRANKED_TRIAGE = [
    (3, "Sensor circuit", "P0105-P0109"),
    (3, "Sensor circuit", "P0120-P0124, P2135"),
    (3, "Sensor circuit", "P0201-P0212, P0351-P0362"),
    (3, "Sensor circuit", "P0500-P0503"),
    (4, "Fuel trim, lean/rich", "P0505-P0507"),
    (2, "Network", "P0600-P0606"),
]

FAMILIES = OLD_FAMILIES + ROUTING_FAMILIES
TRIAGE = [(1, "Safety and damage", WIDENED_SAFETY), *OLD_TRIAGE, *ROUTING_TRIAGE, *UNRANKED_TRIAGE]
SAFETY_STOPS = {WIDENED_SAFETY: "flashing_mil", **OLD_SAFETY_STOPS, **ROUTING_SAFETY_STOPS}


def expand(text: str) -> list[str]:
    """Every code a list like `P0171 / P0174, P0300-P0312, P030x` names, in decimal as written."""
    codes = []
    for part in re.split(r"\s*[/,]\s*", text):
        if "-" in part:
            lo, hi = part.split("-")
            codes += [f"{lo[0]}{n:04d}" for n in range(int(lo[1:]), int(hi[1:]) + 1)]
        elif "x" in part:
            stem = part.rstrip("x")
            width = len(part) - len(stem)
            codes += [f"{stem}{n:0{width}d}" for n in range(10**width)]
        else:
            codes.append(part)
    return codes


def first_match(table, code):
    return next(row for row in table if code in expand(row[-1] if len(row) == 3 else row[0]))


FAMILY_CODES = sorted({c for codes, _ in FAMILIES for c in expand(codes)})
TRIAGE_CODES = sorted({c for *_, codes in TRIAGE for c in expand(codes)})
SAFETY_CODES = {c for codes in SAFETY_STOPS for c in expand(codes)}


def test_table_sizes():
    assert len(OLD_FAMILIES) == 23
    assert len(triage.tables().families) == 24  # plus cooling_fan for P0480
    assert len({r.fields["rank"] for r in triage.tables().triage}) == len(OLD_TRIAGE) == 11
    assert len(triage.tables().safety_stops) == 6
    assert len(FAMILY_CODES) == 388
    assert len(TRIAGE_CODES) == 1227 + 49  # 1,000 of them are U0xxx; 49 from the once-unranked families


@pytest.mark.parametrize("code", FAMILY_CODES)
def test_every_family_code_maps_to_the_same_family_and_safety(code):
    entry = triage.lookup(code)
    _, meaning = first_match(FAMILIES, code)
    assert entry["family"]["meaning"] == meaning
    assert entry["safety"] is (code in SAFETY_CODES)
    assert entry["note"] is None


@pytest.mark.parametrize("code", TRIAGE_CODES)
def test_every_triage_code_maps_to_the_same_row_and_safety(code):
    entry = triage.lookup(code)
    rank, name, _ = first_match(TRIAGE, code)
    assert entry["triage"]["rank"] == rank
    assert entry["triage"]["name"].startswith(name)
    assert entry["safety"] is (rank == 1)
    stop = next((s for codes, s in SAFETY_STOPS.items() if code in expand(codes)), None)
    assert entry["safety_stop"] == stop


@pytest.mark.parametrize(
    ("code", "family", "rank"),
    [
        ("P0016", "crank_cam", 6),  # also in the VVT range: the first family row wins
        ("P0135", "o2_sensor", 3),  # heater circuit: sensor circuit before O2 performance
        ("P0301", "misfire_cylinder", 1),  # every misfire code is the safety row before the misfire row
        ("P0310", "misfire_cylinder", 1),
        ("P0316", "misfire_startup", 1),
        ("P0117", "temp_sensor", 7),  # routing text: cooling
        ("P0480", "cooling_fan", 7),
        ("P2503", "charging", 1),
        ("P0560", "charging", None),  # charging family, but row 1 lists only P0562/P0563
        ("P0217", None, 1),  # safety row, no family row
    ],
)
def test_overlaps_take_the_first_row(code, family, rank):
    entry = triage.lookup(code)
    assert (entry["family"] or {}).get("id") == family
    assert (entry["triage"] or {}).get("rank") == rank


@pytest.mark.parametrize("code", ["P030A", "P07A0", "U0ABC"])
def test_patterns_cover_hex_digits(code):
    assert triage.lookup(code)["triage"] is not None


@pytest.mark.parametrize("code", ["P1234", "P3000", "B1A89", "C0035", "U0200"])
def test_unlisted_code_gets_the_look_it_up_note(code):
    entry = triage.lookup(code)
    assert entry["family"] is None
    assert "service-info source" in entry["note"]


def test_codes_sorted_safety_first():
    entries = triage.triage({"P0420": ["stored"], "P1234": ["stored"], "P0171": ["stored"], "P0302": ["pending"]})
    assert [e["code"] for e in entries] == ["P0302", "P0171", "P0420", "P1234"]


# ----------------------------------------------------------------------------- scan reader


def write_scan(tmp_path, **overrides):
    rec = {
        "schema": 1,
        "source": "obd_tool",
        "file": "scan_2026-01-01_0900",
        "mil": True,
        "codes": {"stored": ["P0430", "P0171"], "pending": ["P0430"], "permanent": ["P0455"]},
    }
    rec.update(overrides)
    path = tmp_path / "scan_2026-01-01_0900.json"
    path.write_text(json.dumps(rec), encoding="utf-8")
    return path


def run_json(argv, capsys):
    code = main(["triage", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_scan_codes_merge_their_lists(data_home, tmp_path, capsys):
    code, out = run_json([str(write_scan(tmp_path))], capsys)
    assert code == 0
    assert [(e["code"], e["found_in"]) for e in out["codes"]] == [
        ("P0171", ["stored"]),
        ("P0430", ["stored", "pending"]),
        ("P0455", ["permanent"]),
    ]
    assert out["mil"] is True
    assert out["safety"] is False
    assert out["unread"] == []
    assert out["no_codes"] is None
    assert out["files"] == []


def test_md_path_reads_the_json_beside_it(data_home, tmp_path, capsys):
    path = write_scan(tmp_path)
    code, out = run_json([str(path.with_suffix(".md"))], capsys)
    assert code == 0
    assert out["scan"] == str(path)


def test_no_codes_says_so(data_home, tmp_path, capsys):
    path = write_scan(tmp_path, mil=False, codes={"stored": [], "pending": [], "permanent": []})
    _, out = run_json([str(path)], capsys)
    assert out["codes"] == []
    assert "Mode 07" in out["no_codes"]


def test_undecoded_lists_are_unknown_not_empty(data_home, tmp_path, capsys):
    path = write_scan(tmp_path, codes={"stored": [], "pending": [], "permanent": []}, dtc_undecoded=["07", "0A"])
    _, out = run_json([str(path)], capsys)
    assert out["unread"] == ["pending", "permanent"]
    assert out["no_codes"] is None
    assert main(["triage", str(path)]) == 0
    assert "unknown, not empty" in capsys.readouterr().out


def test_safety_code_leads_the_text(data_home, tmp_path, capsys):
    path = write_scan(tmp_path, codes={"stored": ["P0171", "P0304"]})
    assert main(["triage", str(path)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[2].startswith("SAFETY P0304. Check: Flashing MIL.")
    assert out.index("P0304 (stored)") < out.index("P0171 (stored)")


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("not json", "bad_scan"),
        ("[]", "bad_scan"),
        (json.dumps({"schema": 1}), "bad_scan"),
        (json.dumps({"schema": 1, "codes": {"stored": "P0171"}}), "bad_scan"),
        (json.dumps({"schema": 1, "codes": {"stored": ["P01"]}}), "bad_scan"),
        (json.dumps({"schema": 2, "codes": {}}), "scan_too_new"),
        (json.dumps({"schema": 2}), "scan_too_new"),
        (json.dumps({"schema": 1, "codes": {}, "dtc_undecoded": "07"}), "bad_scan"),
    ],
)
def test_bad_scan_file(data_home, tmp_path, capsys, content, error):
    path = tmp_path / "scan.json"
    path.write_text(content, encoding="utf-8")
    code, out = run_json([str(path)], capsys)
    assert code == ExitCode.DATA
    assert out["error"] == error
    assert out["fix"]


def test_missing_scan(data_home, tmp_path, capsys):
    code, out = run_json([str(tmp_path / "scan_nope.json")], capsys)
    assert code == ExitCode.DATA
    assert out["error"] == "scan_not_found"


# ----------------------------------------------------------------------------- --codes


def test_codes_flag(data_home, capsys):
    code, out = run_json(["--codes", "p0420, P0171,P0171"], capsys)
    assert code == 0
    assert out["scan"] is None
    assert out["mil"] is None
    assert [(e["code"], e["found_in"]) for e in out["codes"]] == [("P0171", ["given"]), ("P0420", ["given"])]


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        ([], "scan_or_codes"),
        (["x.json", "--codes", "P0171"], "scan_or_codes"),
        (["--codes", "P01714"], "bad_code"),
        (["--codes", "X0171"], "bad_code"),
        (["--codes", " , "], "no_codes_given"),
    ],
)
def test_usage_errors(data_home, capsys, argv, error):
    code, out = run_json(argv, capsys)
    assert code == ExitCode.USAGE
    assert out["error"] == error


@pytest.mark.parametrize("codes", [codes for *_, codes in UNRANKED_TRIAGE])
def test_once_unranked_families_have_a_rank(codes):
    """MAP, throttle, injector/coil circuit, speed sensor, idle control and PCM each get a triage row."""
    for code in expand(codes):
        entry = triage.lookup(code)
        assert entry["family"] is not None
        assert entry["triage"] is not None, code
