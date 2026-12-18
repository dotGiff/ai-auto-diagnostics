"""`autodiag report`: the car file. Assembled from saved results; unknown never reads as none."""

import json
import os
import shutil
from pathlib import Path

import pytest

from autodiag.cli import main

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "report"
EXPECTED = FIXTURES / "car-file.md"
ALL_SECTIONS = ["mode09", "codes", "readiness", "pids", "freeze_frame", "mode06", "all_values"]
# Words that would claim a known-good state. None may appear where something was not read.
CLAIMS = ("no codes", "none", "clean", "cleared", "no recent clear", "passed")


@pytest.fixture
def demo(data_home) -> Path:
    car = data_home / "vehicles" / "demo-car"
    shutil.copytree(FIXTURES / "demo-car", car)
    return car


def _car(data_home: Path, name: str = "test-car") -> Path:
    car = data_home / "vehicles" / name
    car.mkdir(parents=True)
    (car / "profile.md").write_text("# Test car\n", encoding="utf-8")
    return car


def _scan(car: Path, *, not_read=(), undecoded=(), codes=None, mil=False, since=(1609.344, 60), mode06=None):
    """A scan record (scan_data schema). Sections in `not_read` are left empty, the way a stopped scan saves them."""
    codes = codes or {"stored": [], "pending": [], "permanent": []}
    rec = {
        "schema": 1,
        "source": "obd_tool",
        "file": "scan_2026-11-20_1630",
        "taken_at": "2026-11-20T16:30",
        "battery_v": 12.5,
        "vin": None,
        "vin_last6": None,
        "codes": codes,
        "mil": mil,
        "readiness": {"MISFIRE_MONITORING": "complete", "CATALYST_MONITORING": "complete"},
        "since_clear": {"distance_km": since[0], "warmups": since[1], "minutes": None},
        "mode06": mode06 if mode06 is not None else [],
        "dtc_undecoded": list(undecoded),
        "not_read": list(not_read),
    }
    if "codes" in not_read:
        rec["codes"] = {"stored": [], "pending": [], "permanent": []}
    if "readiness" in not_read:
        rec["readiness"], rec["mil"] = {}, None
    if "pids" in not_read:
        rec["since_clear"] = {"distance_km": None, "warmups": None, "minutes": None}
    if "mode09" in not_read:
        rec["battery_v"] = None
    (car / "scans").mkdir(exist_ok=True)
    (car / "scans" / "scan_2026-11-20_1630.json").write_text(json.dumps(rec), encoding="utf-8")
    return rec


def _run(capsys, *argv):
    code = main(["report", *argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def _file(car: Path) -> str:
    return (car / "reports" / "car-file.md").read_text(encoding="utf-8")


def _section(text: str, title: str) -> str:
    part = text.split(f"## {title}\n", 1)[1]
    return part.split("\n## ", 1)[0]


def _status(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("**Status:**"))


# ----------------------------------------------------------------------------- the demo car (done-when check)
def test_demo_car_matches_expected_file(demo, capsys):
    code, out = _run(capsys, "demo-car")
    assert code == 0
    assert _file(demo) == EXPECTED.read_text(encoding="utf-8")
    assert out["path"] == str(demo / "reports" / "car-file.md")
    assert out["files"] == [out["path"]]


def test_vehicle_flag_like_every_other_car_command(demo, capsys):
    """Audit C-25: `--vehicle` works, as on every other car command; the bare word still works."""
    code, out = _run(capsys, "--vehicle", "demo-car")
    assert code == 0 and out["vehicle"] == "demo-car"
    assert _file(demo) == EXPECTED.read_text(encoding="utf-8")
    assert _run(capsys, "demo-car", "--vehicle", "demo-car")[0] == 0
    code, out = _run(capsys, "demo-car", "--vehicle", "other-car")
    assert (code, out["error"]) == (2, "two_vehicles") and "--vehicle" in out["fix"]


def test_idempotent(demo, capsys):
    _run(capsys, "demo-car")
    first = _file(demo)
    code, out = _run(capsys, "demo-car")
    assert code == 0
    assert _file(demo) == first
    assert out["changed"] is False
    assert out["files"] == []  # nothing written when nothing changed


def test_reads_only(demo, capsys):
    """Every file but the car file is left exactly as it was."""

    def snap():
        return {p: p.read_bytes() for p in demo.rglob("*") if p.is_file() and p.name != "car-file.md"}

    before = snap()
    _run(capsys, "demo-car")
    assert snap() == before
    assert sorted(p.name for p in (demo / "reports").iterdir()) == ["car-file.md"]


def test_rewrites_old_car_file(demo, capsys):
    (demo / "reports").mkdir()
    (demo / "reports" / "car-file.md").write_text("stale\n", encoding="utf-8")
    _run(capsys, "demo-car")
    assert _file(demo) == EXPECTED.read_text(encoding="utf-8")


def test_json_result(demo, capsys):
    _, out = _run(capsys, "demo-car")
    assert out["vehicle"] == "demo-car"
    assert out["codes"] == {"stored": ["P0420"], "pending": ["P0171"], "permanent": ["P0420"]}
    assert out["last_scan"] == "scan_2026-11-20_1630"
    assert [f["id"] for f in out["open_repairs"]] == ["2026-11-21_1"]
    assert out["purchase_grade"]["letter"] == "D"
    assert out["purchase_grade"]["pending"] == 2
    assert out["status"].startswith("**Status:**")


def test_text_output(demo, capsys):
    assert main(["report", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("**Status:**")
    assert out.rstrip().endswith(f"wrote {demo / 'reports' / 'car-file.md'}")


def test_default_vehicle_from_config(demo, capsys, monkeypatch):
    monkeypatch.setenv("AUTODIAG_VEHICLE", "demo-car")
    code, out = _run(capsys)
    assert code == 0
    assert out["vehicle"] == "demo-car"


# ----------------------------------------------------------------------------- unknown is never none
def test_never_scanned(data_home, capsys):
    car = _car(data_home)
    code, out = _run(capsys, "test-car")
    assert code == 0
    text = _file(car)
    assert "never scanned" in _status(text)
    assert out["codes"] == {"stored": None, "pending": None, "permanent": None}
    assert out["last_scan"] is None
    for title in ("Open codes", "Last scan", "Mode 06"):
        body = _section(text, title).lower()
        assert "unknown" in body or "not read" in body
        assert not any(c in body for c in CLAIMS), (title, body)
    assert not any(c in _status(text).lower() for c in CLAIMS)


def test_stopped_before_codes(data_home, capsys):
    car = _car(data_home)
    _scan(car, not_read=ALL_SECTIONS[1:], undecoded=("03", "07", "0A"))
    code, out = _run(capsys, "test-car")
    assert code == 0
    text = _file(car)
    assert out["codes"] == {"stored": None, "pending": None, "permanent": None}
    codes = _section(text, "Open codes")
    assert codes.count("not read") >= 3
    assert not any(c in codes.lower() for c in CLAIMS)
    status = _status(text).lower()
    assert "codes not read" in status
    assert "check engine light not read" in status
    assert not any(c in status for c in CLAIMS)
    assert "not read" in _section(text, "Mode 06").lower()
    last = _section(text, "Last scan")
    assert "stopped before it read" in last
    assert "no recent clear" not in last.lower()


def test_stopped_after_codes(data_home, capsys):
    """Codes read (none stored), then the scan stopped: codes are none, the rest stays unknown."""
    car = _car(data_home)
    _scan(car, not_read=ALL_SECTIONS[2:])
    _, out = _run(capsys, "test-car")
    text = _file(car)
    assert out["codes"] == {"stored": [], "pending": [], "permanent": []}
    assert "no stored, pending or permanent codes" in _status(text)
    assert "check engine light not read" in _status(text)
    assert "clear check unknown" in _status(text)
    assert "Readiness: not read" in _section(text, "Last scan")
    m06 = _section(text, "Mode 06").lower()
    assert "not read" in m06
    assert "pass" not in m06.lower()


def test_fully_read_clean_scan(data_home, capsys):
    car = _car(data_home)
    _scan(
        car,
        mode06=[
            {
                "mid": 1,
                "mid_name": "O2 B1S1",
                "tid": 1,
                "index": 0,
                "value": 0.4,
                "min": 0.2,
                "max": 0.9,
                "units": "V",
                "status": "PASS",
            }
        ],
    )
    _, out = _run(capsys, "test-car")
    text = _file(car)
    assert out["codes"] == {"stored": [], "pending": [], "permanent": []}
    status = _status(text)
    assert "no stored, pending or permanent codes" in status
    assert "check engine light off" in status
    assert "clear check no recent clear" in status
    assert "1 test: 1 pass, 0 fail, 0 not run" in _section(text, "Mode 06")


def test_partly_unreadable_codes(data_home, capsys):
    """A stored-code reply that wouldn't decode: stored unknown, pending and permanent read as none."""
    car = _car(data_home)
    _scan(car, undecoded=("03",))
    _, out = _run(capsys, "test-car")
    text = _file(car)
    assert out["codes"] == {"stored": None, "pending": [], "permanent": []}
    status = _status(text)
    assert "stored not read" in status
    assert "no stored" not in status


def test_clear_check_not_judged(data_home, capsys):
    """Old counters but codes the scan couldn't read: clear check is not judged, never "no recent clear"."""
    car = _car(data_home)
    _scan(car, undecoded=("03", "07"))
    text = _file(car) if _run(capsys, "test-car")[0] == 0 else ""
    assert "clear check not judged" in _status(text)
    assert "no recent clear" not in text


def test_older_codes_shown_as_older(data_home, capsys):
    """The last scan stopped before codes: an earlier scan's codes are shown, labelled with that scan."""
    car = _car(data_home)
    rec = _scan(car, codes={"stored": ["P0300"], "pending": [], "permanent": []})
    older = dict(rec, file="scan_2026-11-01_0800", taken_at="2026-11-01T08:00")
    (car / "scans" / "scan_2026-11-20_1630.json").rename(car / "scans" / "scan_2026-11-01_0800.json")
    (car / "scans" / "scan_2026-11-01_0800.json").write_text(json.dumps(older), encoding="utf-8")
    _scan(car, not_read=ALL_SECTIONS[1:], undecoded=("03", "07", "0A"))
    _run(capsys, "test-car")
    codes = _section(_file(car), "Open codes")
    assert "Stored: not read" in codes
    assert "scan_2026-11-01_0800" in codes and "P0300" in codes


def test_no_scorecard(data_home, capsys):
    car = _car(data_home)
    _scan(car)
    _, out = _run(capsys, "test-car")
    assert out["purchase_grade"] is None
    assert "No purchase scorecard for this car." in _section(_file(car), "Purchase grade")


def test_scorecard_with_pending_checks(demo, capsys):
    _run(capsys, "demo-car")
    grade = _section(_file(demo), "Purchase grade")
    assert "2 checks still pending" in grade
    assert "provisional" in grade
    assert "provisional" in _status(_file(demo))


def test_scorecard_not_graded(demo, capsys):
    sc = json.loads((demo / "scorecard.json").read_text())
    sc["grade"] = {}
    (demo / "scorecard.json").write_text(json.dumps(sc))
    _, out = _run(capsys, "demo-car")
    assert out["purchase_grade"]["letter"] is None
    assert "Not graded yet" in _section(_file(demo), "Purchase grade")
    assert "purchase grade not graded yet" in _status(_file(demo))


def test_no_repairs_tracked(data_home, capsys):
    car = _car(data_home)
    _run(capsys, "test-car")
    body = _section(_file(car), "Open repair items")
    assert "No repair tracked" in body
    assert "No repair log" in body


# ----------------------------------------------------------------------------- errors
def test_unknown_vehicle(data_home, capsys):
    assert main(["report", "no-such-car", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "no_vehicle" and err["fix"]


def test_no_vehicle_given(data_home, capsys):
    assert main(["report", "--json"]) == 2


@pytest.mark.parametrize(
    ("rel", "content"),
    [
        ("scans/scan_2026-11-20_1630.json", b"{not json"),
        ("scans/scan_2026-11-20_1630.json", b"[1, 2]"),
        ("scans/scan_2026-11-20_1630.json", b'{"codes": "\xff\xfe"}'),
        ("scans/scan_2026-11-21_0900.md", b"# Scan\n\xff\xfe broken\n"),
        ("repair-log.csv", b"date,odometer,work_done\n2026-01-01,1,\xff\xfe\n"),
        ("fixes.json", b'{"fixes": "nope"}'),
        ("fixes.json", b"\xff\xfe"),
        ("scorecard.json", b"{"),
        ("scorecard.json", b'{"checks": 3}'),
        ("history.csv", b"date,measure,value\n\xff,1,2\n"),
        ("logs/log_2026-11-20_1640.csv", b"t,rpm\n\xff\xfe,1\n"),
        # valid JSON, wrong inner types (QA F1)
        ("fixes.json", b'{"fixes": [{"id": 1, "odometer": "x", "codes": 5, "checks": [3]}]}'),
        ("fixes.json", b'{"fixes": [{"id": "a", "codes": ["P0420"], "checks": [3]}]}'),
        ("fixes.json", b'{"fixes": [{"id": "a", "codes": [5]}]}'),
        ("fixes.json", b'{"fixes": [{"id": "a", "status": ["open"]}]}'),
        ("scorecard.json", b'{"grade": {"letter": "A", "red_flags": 5}}'),
        ("scorecard.json", b'{"grade": {"letter": "A", "dealbreakers": "x"}}'),
        ("scorecard.json", b'{"grade": {"letter": "A", "pending_high": {"a": 1}}}'),
        ("scorecard.json", b'{"grade": {"letter": "A", "cant_judge": [3]}}'),
        ("scorecard.json", b'{"grade": {"letter": ["A"]}}'),
        ("scorecard.json", b'{"checks": [{"id": "x", "status": ["fail"]}]}'),
        ("scans/scan_2026-11-21_0900.json", b'{"file": "scan_2026-11-21_0900", "mode06": [1, 2]}'),
        ("scans/scan_2026-11-21_0900.json", b'{"file": "scan_2026-11-21_0900", "codes": {"stored": 5}}'),
    ],
)
def test_corrupt_or_non_utf8_input_exits_4_and_names_the_file(demo, capsys, rel, content):
    path = demo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    assert main(["report", "demo-car", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "unreadable_file"
    assert str(path) in err["cause"]
    assert err["fix"]
    assert not (demo / "reports" / "car-file.md").exists()


# ----------------------------------------------------------------------------- --out
def test_out_writes_exact_path(demo, capsys, tmp_path):
    out_path = tmp_path / "elsewhere" / "my-car.md"
    code, out = _run(capsys, "demo-car", "--out", str(out_path))
    assert code == 0
    assert out_path.read_text(encoding="utf-8") == EXPECTED.read_text(encoding="utf-8")
    assert out["files"] == [str(out_path)]
    assert not (demo / "reports" / "car-file.md").exists()


def test_out_relative_to_current_folder(demo, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _, out = _run(capsys, "demo-car", "--out", "cf.md")
    assert out["files"] == [str(tmp_path / "cf.md")]


def test_out_refuses_another_file(demo, capsys, tmp_path):
    other = tmp_path / "report.md"
    other.write_text("someone's report\n", encoding="utf-8")
    assert main(["report", "demo-car", "--out", str(other), "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "out_exists" and str(other) in err["cause"]
    assert other.read_text(encoding="utf-8") == "someone's report\n"


def test_out_rewrites_its_own_car_file(demo, capsys, tmp_path):
    out_path = tmp_path / "cf.md"
    _run(capsys, "demo-car", "--out", str(out_path))
    code, out = _run(capsys, "demo-car", "--out", str(out_path))
    assert code == 0 and out["changed"] is False
    (demo / "scans" / "scan_2026-11-20_1630.json").unlink()
    code, out = _run(capsys, "demo-car", "--out", str(out_path))
    assert code == 0 and out["changed"] is True
    assert out_path.read_text(encoding="utf-8") != EXPECTED.read_text(encoding="utf-8")


def test_out_refuses_a_folder(demo, capsys, tmp_path):
    assert main(["report", "demo-car", "--out", str(tmp_path), "--json"]) == 2


def test_no_full_vin_in_car_file(demo, capsys):
    _run(capsys, "demo-car")
    text = _file(demo)
    assert "1FAFAKE0XCW123456" not in text
    assert "123456" in text


def test_car_file_mode_is_plain(demo, capsys):
    _run(capsys, "demo-car")
    assert not (demo / "reports" / ".car-file.md.autodiag-tmp").exists()
    assert os.access(demo / "reports" / "car-file.md", os.R_OK)


def test_out_empty_is_a_usage_error(demo, capsys):
    assert main(["report", "demo-car", "--out", "", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "bad_out" and err["fix"]
    assert not (demo / "reports" / "car-file.md").exists()


def test_out_refuses_a_symlink(demo, capsys, tmp_path):
    target = tmp_path / "target.md"
    _run(capsys, "demo-car", "--out", str(target))  # a real car file, so only the link is refused
    link = tmp_path / "link.md"
    link.symlink_to(target)
    assert main(["report", "demo-car", "--out", str(link), "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "out_is_symlink" and str(link) in err["cause"]
    assert link.is_symlink()


# ----------------------------------------------------------------------------- trend wording (QA F3)
def _m06(value, status, lo=0.0, hi=0.75):
    return {
        "mid": 0x21,
        "mid_name": "Catalyst Monitor Bank 1",
        "tid": 0x80,
        "index": 0,
        "value": value,
        "min": lo,
        "max": hi,
        "units": "ratio",
        "status": status,
    }


def test_single_failing_reading_is_failing_not_worse(data_home, capsys):
    car = _car(data_home)
    _scan(car, mode06=[_m06(0.81, "FAIL")])
    _run(capsys, "test-car")
    trends = _section(_file(car), "Trends")
    assert "worse" not in trends
    assert "0.81 to 0.81" not in trends
    assert "failing on the latest scan" in trends


def test_worse_overall_keeps_first_and_latest(demo, capsys):
    _run(capsys, "demo-car")
    assert "worse, 0.6 to 0.81" in _section(_file(demo), "Trends")


# ----------------------------------------------------------------------------- stale saved grade (QA F4)
def test_saved_grade_out_of_date(demo, capsys):
    sc = json.loads((demo / "scorecard.json").read_text())
    sc["grade"].update(letter="A", label="Good deal", provisional=False, red_flags=[], pending_high=[])
    (demo / "scorecard.json").write_text(json.dumps(sc))
    _, out = _run(capsys, "demo-car")
    text = _file(demo)
    assert "saved grade, checks have changed since" in _status(text)
    assert "saved grade, checks have changed since" in _section(text, "Purchase grade").lower()
    assert out["purchase_grade"]["out_of_date"] is True


def test_saved_grade_matches_checks(demo, capsys):
    _, out = _run(capsys, "demo-car")
    assert out["purchase_grade"]["out_of_date"] is False
    assert "changed since" not in _file(demo)
