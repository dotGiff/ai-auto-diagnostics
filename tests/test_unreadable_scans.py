"""Audit B-11 and B-12: a damaged scan record or file gives `unreadable_file` naming the file, never an internal
error or a cause that leaves the user to open every file. Data: the made-up demo car."""

import json
import shutil
from pathlib import Path

import pytest

from autodiag.cli import main

DEMO = Path(__file__).resolve().parent / "fixtures" / "report" / "demo-car"
NEWEST = "scan_2026-11-20_1630.json"
COMMANDS = [
    ["trend"],
    ["catalyst"],
    ["clear-check"],
    ["misfire", "check"],
    ["evap", "scan"],
    ["evap", "monitor"],
]


def damage_m06_nulls(rec):
    for row in rec["mode06"]:
        row["value"] = row["min"] = row["max"] = None


def damage_since_strings(rec):
    rec["since_clear"] = {"distance_km": "12", "warmups": "3"}


def damage_codes_list(rec):
    rec["codes"] = ["P0420"]


def damage_undecoded_int(rec):
    rec["dtc_undecoded"] = 5


def damage_status_number(rec):
    for row in rec["mode06"]:
        row["status"] = 1


@pytest.fixture
def car(data_home):
    d = data_home / "vehicles" / "demo"
    shutil.copytree(DEMO, d)
    return d


def run(capsys, *argv):
    code = main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "damage", [damage_m06_nulls, damage_since_strings, damage_codes_list, damage_undecoded_int, damage_status_number]
)
@pytest.mark.parametrize("cmd", COMMANDS, ids=lambda c: " ".join(c))
def test_a_record_that_breaks_the_schema_is_unreadable_not_a_bug(car, capsys, damage, cmd):
    """B-12."""
    f = car / "scans" / NEWEST
    rec = json.loads(f.read_text(encoding="utf-8"))
    damage(rec)
    f.write_text(json.dumps(rec), encoding="utf-8")
    code, out = run(capsys, *cmd, "--vehicle", "demo")
    assert out.get("error") != "internal", out
    if out.get("error"):
        assert out["error"] == "unreadable_file"
        assert NEWEST in out["cause"]


@pytest.mark.parametrize(
    "raw", ["", '{"schema": 1, "mode06": [', "[]", b"\xff\xfe\x00bin"], ids=["empty", "cut", "list", "binary"]
)
@pytest.mark.parametrize("cmd", COMMANDS, ids=lambda c: " ".join(c))
def test_a_cut_or_binary_scan_names_the_file(car, capsys, raw, cmd):
    """B-11."""
    f = car / "scans" / NEWEST
    f.write_bytes(raw if isinstance(raw, bytes) else raw.encode())
    code, out = run(capsys, *cmd, "--vehicle", "demo")
    assert out.get("error") == "unreadable_file", out
    assert NEWEST in out["cause"]


def test_a_cut_scorecard_names_the_file(car, capsys):
    """B-11: scorecard.json cut short."""
    (car / "scorecard.json").write_text('{"checks": [', encoding="utf-8")
    code, out = run(capsys, "scorecard", "status", "demo")
    assert out.get("error") == "unreadable_file", out
    assert "scorecard.json" in out["cause"]


def test_a_binary_log_names_the_file(car, capsys):
    """B-11: a drive log that isn't text."""
    (car / "logs").mkdir()
    bad = car / "logs" / "2026-11-21_test_drive.csv"
    bad.write_bytes(b"t_s,rpm\n\xff\xfe\x00\x01")
    code, out = run(capsys, "cooling", "--vehicle", "demo")
    assert out.get("error") == "unreadable_file", out
    assert bad.name in out["cause"]
