"""The purchase commands' wiring (slice 6): where a car lives, init under listings/, and the scorecard's unknowns
through the CLI. Each command's --json, errors and help are covered by test_command_contract.py."""

import json
import shutil
from pathlib import Path

import test_module_codes  # module import: pytest must not collect its TestCase here again
from autodiag.cli import main

KESTREL = Path(__file__).resolve().parent / "fixtures" / "kestrel"


def run(capsys, *argv):
    code = main([*argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_init_creates_the_car_under_listings(data_home, capsys):
    code, out = run(capsys, "scorecard", "init", "civic", "--year", "2014", "--make", "Honda", "--model", "Civic")
    assert code == 0
    assert out["car"] == str(data_home / "listings" / "civic")
    assert (data_home / "listings" / "civic" / "scorecard.json").is_file()
    assert {c["status"] for c in out["checks"]} == {"pending"}
    code, out = run(capsys, "scorecard", "init", "civic", "--year", "2014", "--make", "Honda", "--model", "Civic")
    assert (code, out["error"]) == (2, "scorecard_exists")


def test_a_name_looks_in_listings_before_vehicles(data_home, capsys):
    shutil.copytree(KESTREL, data_home / "vehicles" / "car")
    assert run(capsys, "scorecard", "status", "car")[1]["car"] == str(data_home / "vehicles" / "car")
    shutil.copytree(KESTREL, data_home / "listings" / "car")
    assert run(capsys, "scorecard", "status", "car")[1]["car"] == str(data_home / "listings" / "car")


def test_unknown_car_names_the_fix(data_home, capsys):
    code, out = run(capsys, "scorecard", "status", "nope")
    assert (code, out["error"]) == (4, "no_scorecard")
    assert "autodiag scorecard init" in out["fix"]


def test_bad_action_arguments_are_usage_errors(data_home, capsys):
    shutil.copytree(KESTREL, data_home / "listings" / "car")
    code, out = run(capsys, "scorecard", "set", "car", "stored_codes", "maybe")
    assert (code, out["error"]) == (2, "bad_usage")
    code, out = run(capsys, "scorecard", "status", "car", "extra")
    assert (code, out["error"]) == (2, "bad_usage")


def test_fill_obd_on_a_stopped_scan_says_not_read(data_home, capsys):
    """A scan that stopped before its code read: through the CLI, the code checks say not read and the handoff
    never says "none found"."""
    assert run(capsys, "scorecard", "init", "car", "--year", "2014", "--make", "Ford", "--model", "Kestrel")[0] == 0
    d = data_home / "listings" / "car"
    md, rec, _ = test_module_codes.ScanWithModules().run_scan(modules=False, stop_at="03")
    (d / "scans" / "scan_2026-12-02_0900.md").write_text(md, encoding="utf-8")
    rec["file"] = "scan_2026-12-02_0900"
    (d / "scans" / "scan_2026-12-02_0900.json").write_text(json.dumps(rec), encoding="utf-8")
    code, out = run(capsys, "scorecard", "fill-obd", "car")
    assert code == 0
    checks = {c["id"]: c for c in out["checks"]}
    assert checks["stored_codes"]["status"] == "pending"
    assert "not read" in checks["stored_codes"]["detail"].lower()
    code, out = run(capsys, "scorecard", "handoff", "car")
    assert code == 0
    txt = next(f for f in out["files"] if f.endswith(".txt"))
    text = Path(txt).read_text(encoding="utf-8")
    assert "none found" not in text
    assert "couldn't read" in text


def test_compare_offer_takes_the_car_name(data_home, capsys):
    shutil.copytree(KESTREL, data_home / "listings" / "a")
    shutil.copytree(KESTREL, data_home / "listings" / "b")
    code, out = run(capsys, "compare", "a", "b", "--offer", "a=1000")
    assert code == 0
    assert out["comparison"]


def test_fill_obd_missing_files_name_the_file(data_home, capsys):
    """QA on slice 6: a missing --scan or --log is a clean data error naming the file passed, never a traceback."""
    shutil.copytree(KESTREL, data_home / "listings" / "car")
    for flag, name in (("--scan", "scan_1999-01-01_0000.json"), ("--log", "nope.csv")):
        code, out = run(capsys, "scorecard", "fill-obd", "car", flag, name)
        assert (code, out["error"]) == (4, "file_not_found"), out
        assert name in out["cause"] and ".md" not in out["cause"]
        assert flag in out["fix"]


def test_compare_usage_errors(data_home, capsys):
    shutil.copytree(KESTREL, data_home / "listings" / "a")
    shutil.copytree(KESTREL, data_home / "listings" / "b")
    for argv in (("a",), ("a", "b", "--offer", "bad"), ("a", "b", "--offer", "a=abc"), ("a", "b", "--offer", "c=1")):
        code, out = run(capsys, "compare", *argv)
        assert (code, out["error"]) == (2, "bad_usage"), (argv, out)
        assert "CAR=PRICE" in out["fix"] or "two or more" in out["fix"], out
        assert "DIR=" not in out["cause"] + out["fix"]


def test_unknown_check_or_step_is_usage(data_home, capsys):
    shutil.copytree(KESTREL, data_home / "listings" / "car")
    code, out = run(capsys, "scorecard", "set", "car", "no_such_check", "pass")
    assert (code, out["error"]) == (2, "unknown_check"), out
    assert "stored_codes" in out["cause"]
    assert run(capsys, "inspection", "plan", "car")[0] == 0
    code, out = run(capsys, "inspection", "record", "car", "no_such_step", "--result", "fail", "--reason", "x")
    assert (code, out["error"]) == (2, "unknown_step"), out


def test_init_refuses_a_path_inside_a_code_checkout(data_home, tmp_path, capsys):
    """Audit C-21: a listing's scorecard can hold a full VIN, so it never lands in a repo."""
    for marker in ("pyproject.toml", ".git"):
        repo = tmp_path / f"repo-{marker.strip('.')}"
        (repo / "sub").mkdir(parents=True)
        (repo / marker).mkdir() if marker == ".git" else (repo / marker).write_text("", encoding="utf-8")
        target = repo / "sub" / "civic"
        code, out = run(
            capsys, "scorecard", "init", str(target), "--year", "2014", "--make", "Honda", "--model", "Civic"
        )
        assert (code, out["error"]) == (4, "code_checkout")
        assert "scorecard init civic" in out["fix"]
        assert not target.exists()


def test_init_by_path_outside_any_repo_or_inside_the_data_home_still_works(data_home, tmp_path, capsys):
    (data_home / ".git").mkdir()  # a data home kept in git (sync) is fine
    for target in (tmp_path / "plain" / "civic", data_home / "listings" / "by-path"):
        code, out = run(
            capsys, "scorecard", "init", str(target), "--year", "2014", "--make", "Honda", "--model", "Civic"
        )
        assert code == 0 and (target / "scorecard.json").is_file()
