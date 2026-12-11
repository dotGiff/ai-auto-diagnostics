"""home.py: the data home, vehicle resolution, file naming, and the rule that only home.py knows the layout."""

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from autodiag import cli, home
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError

SRC = Path(home.__file__).resolve().parent
# A folder name of the data home written as a literal: `vehicles/...`, or a quoted "vehicles" or "listings".
LAYOUT_LITERAL = re.compile(r"""vehicles/|["'](?:vehicles|listings)["']""")


def test_only_home_py_names_the_data_home_layout():
    offenders = [
        f"{path.relative_to(SRC)}:{n}: {line.strip()}"
        for path in sorted(SRC.rglob("*.py"))
        if path.name != "home.py"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if LAYOUT_LITERAL.search(re.sub(r"https?://\S+", "", line))  # a web API's path is not the data home
    ]
    assert offenders == [], "build these paths with autodiag.home instead"


def test_layout_grep_catches_a_planted_path():
    assert LAYOUT_LITERAL.search('d = root / "vehicles/x"')
    assert LAYOUT_LITERAL.search("d = root / 'vehicles'")
    assert LAYOUT_LITERAL.search('d = root / "listings"')


def test_home_dir_follows_env(temp_home):
    assert home.home_dir() == temp_home


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_env_means_default(monkeypatch, value):
    monkeypatch.setenv(home.ENV_HOME, value)
    assert home.home_dir() == Path("~/autodiag").expanduser()


def test_relative_env_is_made_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(home.ENV_HOME, "data")
    assert home.home_dir() == tmp_path / "data"


def test_require_home_missing(temp_home):
    with pytest.raises(DataError) as exc:
        home.require_home()
    assert exc.value.error == "no_data_home"
    assert "autodiag init" in exc.value.fix


def test_require_home_folder_without_format_file(temp_home):
    temp_home.mkdir()
    with pytest.raises(DataError) as exc:
        home.require_home()
    assert exc.value.error == "no_data_home"


def test_require_home_ok(data_home):
    assert home.require_home() == data_home
    assert home.require_home(write=True) == data_home


def test_newer_format_reads_but_refuses_write(data_home):
    home.format_path(data_home).write_text(f"{home.FORMAT_VERSION + 1}\n")
    assert home.require_home() == data_home
    with pytest.raises(DataError) as exc:
        home.require_home(write=True)
    assert exc.value.error == "format_too_new"
    assert "Upgrade" in exc.value.fix


@pytest.mark.parametrize("raw", ["", "one", "1.0", "-1"])
def test_garbled_format_file(data_home, raw):
    home.format_path(data_home).write_text(raw)
    with pytest.raises(DataError) as exc:
        home.require_home()
    assert exc.value.error == "bad_format"


@pytest.mark.parametrize("name", ["2014-honda-accord", "civic", "a1"])
def test_good_vehicle_names(name, data_home):
    assert home.vehicle_dir(data_home, name) == home.vehicles_dir(data_home) / name


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", "Honda", "-x", "x-", "a--b", "a b", "/abs"])
def test_bad_vehicle_names(name, data_home):
    with pytest.raises(UsageError) as exc:
        home.vehicle_dir(data_home, name)
    assert exc.value.error == "bad_vehicle_name"


def test_resolve_vehicle(data_home):
    (home.vehicles_dir(data_home) / "2014-honda-accord").mkdir()
    assert home.resolve_vehicle(data_home, "2014-honda-accord").is_dir()
    assert home.list_vehicles(data_home) == ["2014-honda-accord"]


def test_resolve_vehicle_missing_lists_known(data_home):
    (home.vehicles_dir(data_home) / "civic").mkdir()
    with pytest.raises(DataError) as exc:
        home.resolve_vehicle(data_home, "accord")
    assert exc.value.error == "no_vehicle"
    assert "civic" in exc.value.cause


def test_resolve_vehicle_none_names_config(data_home):
    with pytest.raises(UsageError) as exc:
        home.resolve_vehicle(data_home, None)
    assert "[defaults]" in exc.value.fix


def test_stamp():
    assert home.stamp(dt.datetime(2026, 1, 2, 3, 4)) == "2026-01-02_0304"


def test_open_new_never_overwrites(tmp_path):
    target = tmp_path / "scan.md"
    target.write_text("old")
    paths = []
    for _ in range(2):
        f, path = home.open_new(target)
        with f:
            f.write("new")
        paths.append(path.name)
    assert paths == ["scan_2.md", "scan_3.md"]
    assert target.read_text() == "old"


@pytest.mark.parametrize("stray", ["scan.md", "scan.json"])
def test_write_new_twins_skips_a_name_either_twin_has(tmp_path, stray):
    """A leftover .md or .json alone still takes the name: both twins move on together, nothing is replaced."""
    (tmp_path / stray).write_text("old")
    paths = home.write_new_twins(tmp_path / "scan.md", {".md": "# md\n", ".json": "{}\n"})
    assert [p.name for p in paths] == ["scan_2.md", "scan_2.json"]
    assert (tmp_path / stray).read_text() == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([stray, "scan_2.md", "scan_2.json"])


def test_write_new_twins_failure_leaves_nothing_half_written(tmp_path, monkeypatch):
    real_open = open
    opened = []

    def failing_open(path, mode="r", **kw):  # the second twin's write fails (disk full)
        f = real_open(path, mode, **kw)
        opened.append(path)
        if len(opened) == 2:
            f.write = lambda s: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        return f

    monkeypatch.setattr("builtins.open", failing_open)
    with pytest.raises(OSError):
        home.write_new_twins(tmp_path / "scan.md", {".md": "# md\n", ".json": "{}\n"})
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_new_file_is_timestamped(tmp_path):
    when = dt.datetime(2026, 1, 2, 3, 4)
    f, path = home.new_file(tmp_path / "scans", "scan", ".md", when)
    f.close()
    assert path == tmp_path / "scans" / "scan_2026-01-02_0304.md"


def test_code_checkout_marker(tmp_path):
    assert home.code_checkout_marker(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text("")
    assert home.code_checkout_marker(tmp_path) == tmp_path / "pyproject.toml"


def test_subfolder_of_a_checkout_is_a_checkout(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    assert home.code_checkout_marker(tmp_path / "a" / "b") == tmp_path / "pyproject.toml"


def test_own_checkout_and_subfolders_are_checkouts():
    repo = Path(__file__).resolve().parents[1]
    assert home.code_checkout_marker(repo / "src" / "autodiag") is not None
    assert home.code_checkout_marker(repo / "not-yet-made") is not None


def _needs_home_command(monkeypatch):
    command = Command(name="fake", summary="Fake.", run=lambda ns: Result(data={}), result_keys=())
    monkeypatch.setattr(cli, "all_commands", lambda: {"fake": command})


def test_cli_refuses_a_command_without_a_data_home(monkeypatch, capsys):
    _needs_home_command(monkeypatch)
    assert cli.main(["fake", "--json"]) == ExitCode.DATA
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "no_data_home"
    assert "autodiag init" in payload["fix"]


def test_cli_text_error_names_init(monkeypatch, capsys):
    _needs_home_command(monkeypatch)
    assert cli.main(["fake"]) == ExitCode.DATA
    assert "autodiag init" in capsys.readouterr().err


def test_cli_runs_a_command_once_home_exists(monkeypatch, capsys, data_home):
    _needs_home_command(monkeypatch)
    assert cli.main(["fake", "--json"]) == 0


def test_commands_works_without_a_data_home(capsys):
    assert cli.main(["commands", "--json"]) == 0


# resolve_dir: the old scorecard's vehicle lookup (path or name), now under the data home.
def test_resolve_dir_name_is_under_the_cars_folder(temp_home):
    assert home.resolve_dir("2014-honda-accord") == home.vehicles_dir(temp_home) / "2014-honda-accord"


def test_resolve_dir_cars_folder_prefix_means_the_same_folder(temp_home):
    prefixed = f"{home.VEHICLES_DIR}/2014-honda-accord"
    assert home.resolve_dir(prefixed) == home.resolve_dir("2014-honda-accord")


def test_resolve_dir_keeps_subfolders(temp_home):
    got = home.resolve_dir("prospects/2026-12-05-2014-honda-civic")
    assert got == home.vehicles_dir(temp_home) / "prospects" / "2026-12-05-2014-honda-civic"


def test_resolve_dir_uses_the_given_home(tmp_path):
    assert home.resolve_dir("demo-car", home=tmp_path) == tmp_path / home.VEHICLES_DIR / "demo-car"


def test_resolve_dir_absolute_path_as_is(tmp_path):
    missing = tmp_path / "not-there"
    assert home.resolve_dir(missing) == missing
    assert home.resolve_dir(str(missing)) == missing


def test_resolve_dir_existing_relative_path_is_resolved(tmp_path, monkeypatch):
    (tmp_path / "car").mkdir()
    monkeypatch.chdir(tmp_path)
    assert home.resolve_dir("car") == (tmp_path / "car").resolve()


def test_resolve_dir_expands_tilde(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "car").mkdir()
    assert home.resolve_dir("~/car") == (tmp_path / "car").resolve()
