"""`autodiag car new`: creates a car you own, refuses to overwrite one, never saves a full VIN."""

import json
import tomllib
from pathlib import Path

import pytest

from autodiag import config, home, makes
from autodiag.cli import main
from autodiag.contract import ExitCode

DEMO = ("--year", "2016", "--make", "Example", "--model", "Demo Wagon")
# Made up, built at run time so no VIN-shaped string sits in the tree.
FULL_VIN = "0" * 11 + "100023"


def run_json(capsys, *argv):
    code = main(["car", "new", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_creates_the_car_and_profile(data_home, capsys):
    code, out = run_json(capsys, "my-car", *DEMO, "--trim", "Base", "--vin-ending", "100023")
    assert code == 0
    car = home.vehicles_dir(data_home) / "my-car"
    assert out["car"] == str(car)
    assert out["files"] == [str(car / "profile.md")]
    assert out["vin_ending"] == "100023"
    assert out["default_set"] is False
    assert (car / "profile.md").read_text(encoding="utf-8") == (
        "# 2016 Example Demo Wagon Base\n\n"
        "- Year: 2016\n- Make: Example\n- Model: Demo Wagon\n- Trim: Base\n- VIN ending: 100023\n\n"
        "Made by `autodiag car new`. Add what you know below (engine, transmission, bank layout, history). Each "
        "session, check that the VIN ending a scan shows matches this file.\n"
    )


def test_profile_reads_back_like_the_demo_car(data_home, capsys):
    assert main(["car", "new", "my-car", *DEMO, "--vin-ending", "100023"]) == 0
    car = home.vehicles_dir(data_home) / "my-car"
    assert makes.vehicle_make(car) == "Example"
    assert home.resolve_vehicle(data_home, "my-car") == car
    demo = Path(__file__).resolve().parents[1] / "examples" / "demo-car" / "profile.md"
    keys = [ln.split(":", 1)[0] for ln in demo.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
    ours = (car / "profile.md").read_text(encoding="utf-8").splitlines()
    for key in keys:
        assert any(ln.startswith(f"{key}: ") for ln in ours), key


def test_omitted_fields_are_not_set(data_home, capsys):
    code, out = run_json(capsys, "my-car", *DEMO)
    assert code == 0
    assert out["trim"] is None and out["vin_ending"] is None
    text = (home.vehicles_dir(data_home) / "my-car" / "profile.md").read_text(encoding="utf-8")
    assert "- Trim: not set\n" in text
    assert "- VIN ending: not set\n" in text
    assert "None" not in text and ": \n" not in text


def test_refuses_an_existing_car(data_home, capsys):
    assert main(["car", "new", "my-car", *DEMO]) == 0
    profile = home.vehicles_dir(data_home) / "my-car" / "profile.md"
    profile.write_text("owner notes\n", encoding="utf-8")
    capsys.readouterr()
    code, out = run_json(capsys, "my-car", *DEMO, "--trim", "Other")
    assert code == ExitCode.DATA
    assert out["error"] == "car_exists"
    assert "another name" in out["fix"]
    assert profile.read_text(encoding="utf-8") == "owner notes\n"


def test_refuses_an_existing_empty_folder(data_home, capsys):
    (home.vehicles_dir(data_home) / "my-car").mkdir()
    code, out = run_json(capsys, "my-car", *DEMO)
    assert code == ExitCode.DATA
    assert out["error"] == "car_exists"
    assert not (home.vehicles_dir(data_home) / "my-car" / "profile.md").exists()


@pytest.mark.parametrize("vin", [FULL_VIN, FULL_VIN.lower(), FULL_VIN[:8] + "-" + FULL_VIN[8:]])
def test_rejects_a_full_vin_and_never_echoes_it(data_home, capsys, vin):
    code, out = run_json(capsys, "my-car", *DEMO, "--vin-ending", vin)
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"
    assert "last 6" in out["fix"]
    assert FULL_VIN not in json.dumps(out).upper()
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


def test_rejects_a_full_vin_in_a_text_field(data_home, capsys):
    code, out = run_json(capsys, "my-car", *DEMO, "--trim", FULL_VIN)
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


@pytest.mark.parametrize("ending", ["10002", "1000234", "10O023"])
def test_rejects_a_bad_vin_ending(data_home, capsys, ending):
    code, out = run_json(capsys, "my-car", *DEMO, "--vin-ending", ending)
    assert code == ExitCode.USAGE
    assert out["error"] == "bad_vin_ending"


def test_vin_ending_is_uppercased(data_home, capsys):
    code, out = run_json(capsys, "my-car", *DEMO, "--vin-ending", "ab0023")
    assert code == 0
    assert out["vin_ending"] == "AB0023"


def test_name_defaults_to_year_make_model(data_home, capsys):
    code, out = run_json(capsys, *DEMO)
    assert code == 0
    assert out["name"] == "2016-example-demo-wagon"
    assert (home.vehicles_dir(data_home) / "2016-example-demo-wagon" / "profile.md").is_file()


def test_bad_name_is_a_usage_error(data_home, capsys):
    code, out = run_json(capsys, "My Car", *DEMO)
    assert code == ExitCode.USAGE
    assert out["error"] == "bad_vehicle_name"


@pytest.mark.parametrize(
    "flags,error",
    [
        (("--year", "16", "--make", "Example", "--model", "X"), "bad_year"),
        (("--year", "2016", "--make", "3xample", "--model", "X"), "bad_make"),
        (("--year", "2016", "--make", "Example", "--model", "a\nb"), "bad_value"),
        (("--year", "2016", "--make", "Example", "--model", " "), "bad_value"),
    ],
)
def test_bad_fields_are_usage_errors(data_home, capsys, flags, error):
    code, out = run_json(capsys, "my-car", *flags)
    assert code == ExitCode.USAGE
    assert out["error"] == error


def test_missing_required_field_is_a_usage_error(data_home, capsys):
    code, out = run_json(capsys, "my-car", "--year", "2016", "--make", "Example")
    assert code == ExitCode.USAGE
    assert out["error"] == "bad_usage"


def test_no_data_home_says_run_init(capsys):
    code, out = run_json(capsys, "my-car", *DEMO)
    assert code == ExitCode.DATA
    assert "autodiag init" in out["fix"]


def test_config_untouched_without_set_default(data_home, capsys):
    before = home.config_path(data_home).read_text(encoding="utf-8")
    assert main(["car", "new", "my-car", *DEMO]) == 0
    assert home.config_path(data_home).read_text(encoding="utf-8") == before


def test_set_default_sets_the_vehicle(data_home, capsys):
    code, out = run_json(capsys, "my-car", *DEMO, "--set-default")
    assert code == 0
    assert out["default_set"] is True
    assert str(home.config_path(data_home)) in out["files"]
    assert config.get("defaults.vehicle", home=data_home) == "my-car"
    # the rest of the template is kept
    text = home.config_path(data_home).read_text(encoding="utf-8")
    assert "# port = " in text and "# enabled = " in text


def test_set_default_replaces_an_existing_default(data_home, capsys):
    path = home.config_path(data_home)
    path.write_text('[defaults]\nvehicle = "old-car"\n\n[voice]\nenabled = false\n', encoding="utf-8")
    assert main(["car", "new", "my-car", *DEMO, "--set-default"]) == 0
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["defaults"]["vehicle"] == "my-car"
    assert data["voice"]["enabled"] is False


def test_set_default_adds_the_section(data_home, capsys):
    path = home.config_path(data_home)
    path.write_text("[voice]\nenabled = false\n", encoding="utf-8")
    assert main(["car", "new", "my-car", *DEMO, "--set-default"]) == 0
    assert config.get("defaults.vehicle", home=data_home) == "my-car"


def test_set_default_on_a_broken_config_writes_nothing(data_home, capsys):
    path = home.config_path(data_home)
    path.write_text("[defaults\n", encoding="utf-8")
    code, out = run_json(capsys, "my-car", *DEMO, "--set-default")
    assert code == ExitCode.DATA
    assert out["error"] == "bad_config"
    assert not (home.vehicles_dir(data_home) / "my-car").exists()
    assert path.read_text(encoding="utf-8") == "[defaults\n"
