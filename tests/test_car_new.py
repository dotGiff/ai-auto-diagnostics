"""`autodiag car new`: creates a car you own, refuses to overwrite one, never saves a full VIN."""

import json
import os
import tomllib
from pathlib import Path

import pytest

from autodiag import config, home, makes
from autodiag.cli import main
from autodiag.contract import ExitCode

DEMO = ("--year", "2015", "--make", "Example", "--model", "Demo Wagon")


def made_up_vin(first8: str, last8: str) -> str:
    """A made-up VIN with a valid check digit, built at run time so no VIN-shaped string sits in the tree."""
    vin = first8 + "0" + last8
    return first8 + ("X" if (c := _check_sum(vin)) == 10 else str(c)) + last8


def _check_sum(vin: str) -> int:
    from autodiag.commands.car import VIN_VALUES, VIN_WEIGHTS

    return sum(VIN_VALUES[ch] * w for ch, w in zip(vin, VIN_WEIGHTS, strict=True)) % 11


FULL_VIN = made_up_vin("0" * 8, "00100023")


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
        "# 2015 Example Demo Wagon Base\n\n"
        "- Year: 2015\n- Make: Example\n- Model: Demo Wagon\n- Trim: Base\n- VIN ending: 100023\n\n"
        "Made by `autodiag car new`. Add what you know below (engine, transmission, bank layout, history). Each "
        "session, `autodiag scan`, `module` and `clear` check the car's VIN against the VIN ending above.\n"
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


MIXED_VIN = made_up_vin("1EXAMPLE", "DE100023")  # letters and digits
SEPARATED = [
    FULL_VIN,
    "-".join([MIXED_VIN[:4], MIXED_VIN[4:8], MIXED_VIN[8:12], MIXED_VIN[12:]]),
    "-".join([FULL_VIN[:4], FULL_VIN[4:8], FULL_VIN[8:12], FULL_VIN[12:]]),
    " ".join(FULL_VIN),
]


@pytest.mark.parametrize("flag", ["--make", "--model", "--trim"])
@pytest.mark.parametrize("vin", SEPARATED)
def test_rejects_a_full_vin_in_a_text_field(data_home, capsys, flag, vin):
    args = dict(zip(DEMO[::2], DEMO[1::2], strict=True))
    args[flag] = f"Demo {vin}"
    code, out = run_json(capsys, "my-car", *[x for kv in args.items() for x in kv])
    assert code == ExitCode.USAGE
    assert out["error"] in ("full_vin", "bad_make")  # a make can't hold digits at all
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


@pytest.mark.parametrize("name", [FULL_VIN.lower(), "-".join([FULL_VIN[:8], FULL_VIN[8:]]).lower()])
def test_rejects_a_full_vin_as_the_name(data_home, capsys, name):
    code, out = run_json(capsys, name, *DEMO)
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"
    assert not (home.vehicles_dir(data_home) / name).exists()


@pytest.mark.parametrize("model", ["Demo Wagon Super Duty Crew Cab Turbo", "Demo Wagon 2500HD"])
def test_long_model_names_are_not_a_vin(data_home, capsys, model):
    code, out = run_json(capsys, "my-car", "--year", "2015", "--make", "Example", "--model", model)
    assert code == 0, out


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
    assert out["name"] == "2015-example-demo-wagon"
    assert (home.vehicles_dir(data_home) / "2015-example-demo-wagon" / "profile.md").is_file()


def test_bad_name_is_a_usage_error(data_home, capsys):
    code, out = run_json(capsys, "My Car", *DEMO)
    assert code == ExitCode.USAGE
    assert out["error"] == "bad_vehicle_name"


@pytest.mark.parametrize(
    "flags,error",
    [
        (("--year", "16", "--make", "Example", "--model", "X"), "bad_year"),
        (("--year", "2015", "--make", "3xample", "--model", "X"), "bad_make"),
        (("--year", "2015", "--make", "Example", "--model", "a\nb"), "bad_value"),
        (("--year", "2015", "--make", "Example", "--model", " "), "bad_value"),
    ],
)
def test_bad_fields_are_usage_errors(data_home, capsys, flags, error):
    code, out = run_json(capsys, "my-car", *flags)
    assert code == ExitCode.USAGE
    assert out["error"] == error


def test_missing_required_field_is_a_usage_error(data_home, capsys):
    code, out = run_json(capsys, "my-car", "--year", "2015", "--make", "Example")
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


def test_long_name_is_a_usage_error(data_home, capsys):
    code, out = run_json(capsys, "a" * 300, *DEMO)
    assert code == ExitCode.USAGE
    assert out["error"] == "name_too_long"


@pytest.mark.parametrize("model", ["\u65e5\u672c", "Demo \u00c9toile", "!!!"])
def test_default_name_never_drops_text(data_home, capsys, model):
    code, out = run_json(capsys, "--year", "2015", "--make", "Example", "--model", model)
    assert code == ExitCode.USAGE
    assert out["error"] == "no_default_name"
    assert "Pass a name" in out["fix"]
    assert list(home.vehicles_dir(data_home).iterdir()) == []


def test_non_ascii_model_with_explicit_name(data_home, capsys):
    code, out = run_json(capsys, "my-car", "--year", "2015", "--make", "Example", "--model", "\u65e5\u672c")
    assert code == 0
    assert out["model"] == "\u65e5\u672c"


def test_name_taken_by_a_file_says_pick_another_name(data_home, capsys):
    (home.vehicles_dir(data_home) / "my-car").write_text("x", encoding="utf-8")
    code, out = run_json(capsys, "my-car", *DEMO)
    assert code == ExitCode.DATA
    assert out["error"] == "car_exists"
    assert "profile.md" not in out["fix"] and "another name" in out["fix"]


def test_required_field_errors_do_not_say_leave_it_out(data_home, capsys):
    for flag in ("--make", "--model"):
        args = dict(zip(DEMO[::2], DEMO[1::2], strict=True))
        args[flag] = " "
        code, out = run_json(capsys, "my-car", *[x for kv in args.items() for x in kv])
        assert code == ExitCode.USAGE
        assert "leave it out" not in out["fix"]
    code, out = run_json(capsys, "my-car", *DEMO, "--trim", " ")
    assert "leave it out" in out["fix"]


def test_set_default_keeps_crlf(data_home, capsys):
    path = home.config_path(data_home)
    path.write_bytes(b'[defaults]\r\nvehicle = "old-car"\r\n\r\n[voice]\r\nenabled = false\r\n')
    assert main(["car", "new", "my-car", *DEMO, "--set-default"]) == 0
    raw = path.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    assert config.get("defaults.vehicle", home=data_home) == "my-car"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_set_default_with_unwritable_config_creates_nothing(data_home, capsys):
    path = home.config_path(data_home)
    before = path.read_text(encoding="utf-8")
    path.chmod(0o444)
    try:
        code, out = run_json(capsys, "my-car", *DEMO, "--set-default")
    finally:
        path.chmod(0o644)
    assert code == ExitCode.DATA
    assert out["error"] == "cannot_write_config"
    assert "config.toml" in out["cause"]
    assert not (home.vehicles_dir(data_home) / "my-car").exists()
    assert path.read_text(encoding="utf-8") == before
    assert main(["car", "new", "my-car", *DEMO]) == 0  # a retry is not refused as car_exists


def test_config_write_failure_rolls_back_the_car(data_home, capsys, monkeypatch):
    def fail(path, text):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(home, "replace_text", fail)
    code, out = run_json(capsys, "my-car", *DEMO, "--set-default")
    assert code == ExitCode.DATA
    assert out["error"] == "cannot_write_config"
    assert "Permission denied" in out["cause"]
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


def test_broken_config_without_set_default_still_creates_the_car(data_home, capsys):
    home.config_path(data_home).write_text("[defaults\n", encoding="utf-8")
    code, out = run_json(capsys, "my-car", *DEMO)
    assert code == 0
    assert (home.vehicles_dir(data_home) / "my-car" / "profile.md").is_file()


def test_made_up_vins_pass_the_check_digit():
    from autodiag.commands.car import vin_check_digit_ok

    assert vin_check_digit_ok(FULL_VIN) and vin_check_digit_ok(MIXED_VIN)
    bad = MIXED_VIN[:8] + ("1" if MIXED_VIN[8] != "1" else "2") + MIXED_VIN[9:]
    assert not vin_check_digit_ok(bad)


@pytest.mark.parametrize("sep", ["/", ",", ":", "+", "\u2013", "\u200b", "|"])
def test_rejects_a_vin_with_any_separator_in_one_word(data_home, capsys, sep):
    vin = sep.join([MIXED_VIN[:8], MIXED_VIN[8:]])
    code, out = run_json(capsys, "my-car", "--year", "2015", "--make", "Example", "--model", f"Demo {vin}")
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"


@pytest.mark.parametrize("sep", [" / ", ", ", " \u2013 "])
def test_rejects_a_checked_vin_split_into_words(data_home, capsys, sep):
    vin = sep.join([MIXED_VIN[:4], MIXED_VIN[4:9], MIXED_VIN[9:]])
    code, out = run_json(capsys, "my-car", "--year", "2015", "--make", "Example", "--model", f"Demo {vin}")
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"


def test_rejects_a_whole_value_that_is_a_vin_without_a_check_digit(data_home, capsys):
    bad = MIXED_VIN[:8] + ("1" if MIXED_VIN[8] != "1" else "2") + MIXED_VIN[9:]
    code, out = run_json(capsys, "my-car", *DEMO, "--trim", " ".join([bad[:6], bad[6:12], bad[12:]]))
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"


def test_rejects_a_vin_split_across_model_and_trim(data_home, capsys):
    code, out = run_json(
        capsys, "my-car", "--year", "2015", "--make", "Example", "--model", MIXED_VIN[:9], "--trim", MIXED_VIN[9:]
    )
    assert code == ExitCode.USAGE
    assert out["error"] == "full_vin"
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


@pytest.mark.parametrize(
    "model",
    [
        "Sprinter 2500 Crew Van 170",
        "Savana 3500 Cutaway 177",
        "Silverado 2500HD Crew Cab 4WD 153",
        "Grand Caravan SXT 120",
        "Demo Wagon Super Duty Crew Cab Turbo",
        "Demo Wagon 2500HD",
    ],
)
def test_real_model_names_are_not_vins(data_home, capsys, model):
    code, out = run_json(capsys, "--year", "2015", "--make", "Example", "--model", model, "--trim", "Base 4WD 159")
    assert code == 0, out


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_set_default_with_read_only_home_names_the_folder(data_home, capsys):
    data_home.chmod(0o555)
    try:
        code, out = run_json(capsys, "my-car", *DEMO, "--set-default")
    finally:
        data_home.chmod(0o755)
    assert code == ExitCode.DATA
    assert out["error"] == "cannot_write_config"
    assert f"folder {data_home} is not writable" in out["cause"]
    assert str(data_home) in out["fix"] and "config.toml" not in out["fix"]
    assert not (home.vehicles_dir(data_home) / "my-car").exists()


def test_long_default_name_asks_for_a_name(data_home, capsys):
    code, out = run_json(
        capsys,
        "--year",
        "2015",
        "--make",
        "Example",
        "--model",
        "Demo Wagon Grand Touring Long Range Extended Cab Plus",
    )
    assert code == ExitCode.USAGE
    assert out["error"] == "name_too_long"
    assert out["fix"] == "Pass a name, like my-car."
