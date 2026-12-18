"""Ticket 5: the analysis commands (`autodiag lean`, `catalyst`, `misfire`, ...) run the ported modules and return
what their verdict functions returned. The contract tests cover --help, --json keys and the forced error; these cover
each command's own behaviour on the old repo's example car (tests/fixtures/kestrel, VIN masked)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import fake_adapter
from autodiag.analysis import cat_check, clear_check, misfire
from autodiag.cli import main
from autodiag.scan_data import load_scan

KESTREL = Path(__file__).resolve().parent / "fixtures" / "kestrel"


@pytest.fixture
def car(data_home):
    d = data_home / "vehicles" / "kestrel"
    shutil.copytree(KESTREL, d)
    return d


def run(capsys, *argv, code=0):
    got = main([*argv, "--json"])
    out = capsys.readouterr()
    assert got == code, out.out + out.err
    return json.loads(out.out)


def test_catalyst_details_are_the_modules_verdict(car, capsys):
    r = run(capsys, "catalyst", "--vehicle", "kestrel")
    want = json.loads(json.dumps(cat_check.analyse(car), default=str))
    assert r["details"]["converter"] == want["converter"] and r["details"]["codes"] == want["codes"]
    assert r["files"] == []  # read-only


def test_clear_check_reads_a_named_scan(car, capsys):
    r = run(capsys, "clear-check", "scan_2026-12-01_1714.json", "--vehicle", "kestrel", "--for", "owner")
    assert (
        r["details"]["verdict"]
        == clear_check.verdict(load_scan(car / "scans" / "scan_2026-12-01_1714.json"))["verdict"]
    )


def test_clear_check_on_a_stopped_scan_is_not_judged(car, capsys):
    """A scan that stopped before the codes and monitors: old counters alone never make it clean."""
    rec = load_scan(car / "scans" / "scan_2026-12-01_1714.json")
    rec.update(not_read=["codes", "readiness"], dtc_undecoded=["03", "07", "0A"], readiness={})
    rec["codes"] = {"stored": [], "pending": [], "permanent": []}
    (car / "scans" / "scan_2026-12-02_0900.json").write_text(json.dumps(rec))
    r = run(capsys, "clear-check", "--vehicle", "kestrel")
    assert r["details"]["verdict"] == "not_judged" and r["details"]["status"] != "pass"
    assert "Re-scan with the key on" in r["details"]["text"]["buyer"]


def test_evap_scan_reads_the_json_when_the_md_is_gone(car, capsys):
    want = run(capsys, "evap", "scan", "--vehicle", "kestrel")["details"]
    for md in (car / "scans").glob("scan_*.md"):
        md.unlink()
    got = run(capsys, "evap", "scan", "--vehicle", "kestrel")["details"]
    assert got["scan"].endswith("scan_2026-12-01_1714.json")
    for key in ("all_codes", "codes", "codes_unreadable", "evap_readiness", "mil", "mode06_verdict", "not_read"):
        assert got[key] == want[key], key
    assert [t["status"] for t in got["mode06_evap"]] == [t["status"] for t in want["mode06_evap"]]
    named = run(capsys, "evap", "scan", "scan_2026-12-01_1714.json", "--vehicle", "kestrel")["details"]
    assert named["mode06_verdict"] == want["mode06_verdict"]


@pytest.mark.parametrize("argv", [["cooling"], ["cold"], ["lean", "trims"], ["lean", "spray"], ["charging", "check"]])
def test_a_log_that_is_not_utf8_is_unreadable(car, capsys, argv):
    (car / "logs" / "bad.csv").write_bytes(b"time,\xff\xfecoolant\n1,\x80\x81\n")
    assert main([*argv, "bad.csv", "--vehicle", "kestrel", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "unreadable_file" and "bad.csv: not UTF-8 text" in err["cause"]  # names the file (B-11)


def test_text_output_is_the_old_report(car, capsys):
    assert main(["misfire", "check", "--vehicle", "kestrel"]) == 0
    assert capsys.readouterr().out.startswith("Misfire check, scan_2026-12-01_1714: NONE")


def test_misfire_swap_writes_the_plan_and_lists_it(car, capsys):
    r = run(capsys, "misfire", "swap", "--cyl", "2", "--vehicle", "kestrel")
    plan = car / misfire.PLAN
    assert r["files"] == [str(plan)]
    assert r["details"]["cylinder"] == 2 == json.loads(plan.read_text())["cylinder"]


def test_misfire_verdict_without_a_plan_names_the_fix(car, capsys):
    assert main(["misfire", "verdict", "--vehicle", "kestrel", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert "misfire swap" in err["cause"] and "misfire swap" in err["fix"]


def test_lean_mark_appends_and_lists_the_marks_file(car, capsys):
    r = run(capsys, "lean", "mark", "intake", "front", "--at", "12:00:01", "--vehicle", "kestrel")
    (marks,) = r["files"]
    assert Path(marks).read_text().endswith("12:00:01 intake front\n")
    assert main(["lean", "mark", "x", "--at", "noon", "--vehicle", "kestrel"]) == 4  # old sys.exit -> error + fix


def test_lean_trims_on_a_named_log(car, capsys):
    r = run(capsys, "lean", "trims", "2026-11-28_warm_idle_2500.csv", "--vehicle", "kestrel")
    assert r["details"]["verdict"]["pattern"] == "vacuum_leak"


def test_missing_file_names_the_folder(car, capsys):
    assert main(["cooling", "nope.csv", "--vehicle", "kestrel", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "file_not_found" and str(car / "logs") in err["fix"]


def test_trend_chart_is_written_and_listed(car, capsys):
    r = run(capsys, "trend", "--measure", "catalyst", "--chart", "reports/cat.svg", "--vehicle", "kestrel")
    assert r["files"] == [str(car / "reports" / "cat.svg")]
    assert all("atalyst" in m["name"] or "catalyst" in m["id"] for m in r["details"]["measures"])


def test_fix_check_start_then_status(car, capsys):
    (car / "fixes.json").unlink()
    r = run(
        capsys,
        "fix-check",
        "start",
        "P0420",
        "--odometer",
        "162300",
        "--work",
        "test",
        "--vehicle",
        "kestrel",
        "--anyway",
    )
    assert sorted(Path(f).name for f in r["files"]) == ["fixes.json", "repair-log.csv"]
    r = run(capsys, "fix-check", "status", "--vehicle", "kestrel")
    assert r["details"]["verdict"] == "waiting" and r["files"] == []


def test_fix_check_apply_needs_the_odometer(car, capsys):
    assert main(["fix-check", "status", "--apply", "--vehicle", "kestrel"]) == 2
    assert "never guess" in capsys.readouterr().err


def test_fix_check_recipe_needs_no_vehicle(data_home, capsys):
    assert main(["fix-check", "recipe", "P0420"]) == 0
    assert "catalyst monitor" in capsys.readouterr().out


def test_maintenance_due_needs_the_owners_odometer(car, capsys):
    assert main(["maintenance", "due", "--vehicle", "kestrel"]) == 2
    assert "owner" in capsys.readouterr().err
    r = run(capsys, "maintenance", "due", "--odometer", "162500", "--date", "2026-12-08", "--vehicle", "kestrel")
    assert r["details"]["odometer"] == 162500


def test_maintenance_log_appends_a_row(car, capsys):
    before = (car / "repair-log.csv").read_text().count("\n")
    r = run(
        capsys,
        "maintenance",
        "log",
        "oil",
        "--odometer",
        "162600",
        "--date",
        "2026-12-08",
        "--vehicle",
        "kestrel",
    )
    assert r["files"] == [str(car / "repair-log.csv")]
    assert (car / "repair-log.csv").read_text().count("\n") == before + 1


def test_parts_gate_closed_is_a_result_not_an_error(car, capsys):
    r = run(capsys, "parts", "gate", "--part", "bank 2 manifold catalytic converter", "--vehicle", "kestrel")
    assert r["details"]["open"] is False and r["details"]["category"] == "catalyst"


def test_parts_check_lists_the_problems(car, capsys, tmp_path):
    bad = tmp_path / "lookup.json"
    bad.write_text(json.dumps({"part": "gasket", "oem": [{"number": "X1", "zip": "00000"}]}))
    assert main(["parts", "check", str(bad), "--vehicle", "kestrel", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["cause"].startswith("problems:")


def test_evap_monitor_takes_no_file(car, capsys):
    assert main(["evap", "monitor", "x.md", "--vehicle", "kestrel"]) == 2


def test_charging_log_on_the_fake_adapter(car, capsys, monkeypatch):
    fake_adapter.install(monkeypatch, {**fake_adapter.REPLIES, "ATRV": ["12.6V"], "0100": ["UNABLE TO CONNECT"]})
    r = run(capsys, "charging", "log", "0.3", "--vehicle", "kestrel")
    (log,) = r["files"]
    assert Path(log).parent == car / "logs" and r["details"]["rows"] >= 1
    assert Path(log).read_text().splitlines()[1].endswith(",12.6,,")


def test_charging_check_on_a_named_log(car, capsys):
    r = run(capsys, "charging", "check", "2026-12-01_test_drive.csv", "--vehicle", "kestrel")
    assert r["details"]["verdicts"]["alternator"]["status"]


def test_trend_chart_stays_in_the_vehicle_folder(car, capsys):
    for chart in ("../../out.svg", "/tmp/out.svg", "reports/x.png"):
        assert main(["trend", "--chart", chart, "--vehicle", "kestrel", "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["error"] == "bad_chart_path"
    assert not (car.parent.parent / "out.svg").exists()


def test_recipe_and_schedule_are_data(data_home, car, capsys):
    (r,) = run(capsys, "fix-check", "recipe", "P0420")["details"]
    assert r["code"] == "P0420" and r["monitor"] == "catalyst monitor" and r["recipe"]
    d = run(capsys, "maintenance", "show", "--vehicle", "kestrel")["details"]
    assert any(i["id"] == "oil" for i in d["items"])


def test_fix_check_start_refuses_bad_input(car, capsys):
    for extra in (
        ["BADCODE", "--odometer", "1"],
        ["P0420", "--odometer", "1", "--date", "2026-13-45"],
        ["P0420", "--odometer", "0"],
    ):
        assert main(["fix-check", "start", *extra, "--vehicle", "kestrel"]) == 2
    assert "BADCODE" not in (car / "fixes.json").read_text()


def test_a_corrupt_file_is_a_data_error_not_a_crash(car, capsys):
    (car / "parts.json").write_text("nope")
    assert main(["parts", "show", "--vehicle", "kestrel", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["error"] == "unreadable_file"


@pytest.mark.parametrize(
    "name, argv",
    [
        ("fixes.json", ["fix-check", "status"]),
        ("maintenance.json", ["maintenance", "show"]),
        ("scorecard.json", ["trend"]),
    ],
)
def test_a_json_file_of_the_wrong_shape_is_a_data_error(car, capsys, name, argv):
    (car / name).write_text("[1, 2]")
    assert main([*argv, "--vehicle", "kestrel", "--json"]) == 4
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "unreadable_file" and name in err["cause"]


def test_recipe_refuses_a_non_code(data_home, capsys):
    assert main(["fix-check", "recipe", "hello"]) == 2
