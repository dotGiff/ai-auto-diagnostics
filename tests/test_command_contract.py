"""Contract tests (TEST_STRATEGY): run for every command `autodiag commands --json` lists.

A new command gets these for free once its module defines `COMMAND` with `example_argv` and `error_argv`.
"""

import json
import pkgutil
import shutil
from pathlib import Path

import pytest

from autodiag import commands as commands_pkg
from autodiag.capture import photo
from autodiag.catalog import describe_all
from autodiag.cli import main
from autodiag.contract import BASE_KEYS, Command, ExitCode
from autodiag.purchase import nhtsa
from autodiag.registry import all_commands
from fake_adapter import REPLIES as FAKE_REPLIES
from fake_adapter import install as install_fake_adapter

COMMANDS = list(all_commands().values())
IDS = [c.name for c in COMMANDS]
NEEDS_HOME = [c for c in COMMANDS if c.needs_home]
# The only commands that run without a data home (ARCHITECTURE, failure handling). `commands` reads no data.
# cue: only --stats and --when read the home. pi: only install, status and boot (uninstall and power must work
# after the data home is gone). serve: only --demo runs without one (tests/test_serve.py checks the rest).
NO_HOME_OK = {"init", "migrate", "commands", "cue", "pi", "serve"}


@pytest.fixture(autouse=True)
def _initialized_home(data_home, old_checkout, monkeypatch):
    """Run every contract test against an initialized temp data home, from a folder that holds a sample old
    car-diag checkout named `car-diag` (for `migrate`'s example), and one vehicle `demo-car` (a Ford, nothing
    saved yet) for the capture commands' examples, `scanned-car` (one saved scan) for `clear`, and `kestrel` (the old
    repo's example car: scans, logs, repair log, maintenance schedule, purchase scorecard) for the analysis and
    purchase commands, and `corolla` under listings/ (a second scorecard) for `compare`."""
    (old_checkout.parent / "photo.jpg").write_bytes((FIXTURES / "photo" / "towel.jpg").read_bytes())
    demo = data_home / "vehicles" / "demo-car"
    demo.mkdir(parents=True)
    (demo / "profile.md").write_text("# Demo car\n\n- Make: Ford\n", encoding="utf-8")
    scanned = data_home / "vehicles" / "scanned-car" / "scans"  # `clear` needs a saved scan of the car
    scanned.mkdir(parents=True)
    (scanned / "scan_2026-01-01_0900.md").write_text("# Scan\n", encoding="utf-8")
    shutil.copytree(FIXTURES / "kestrel", data_home / "vehicles" / "kestrel")  # the analysis commands' examples
    # a second car you are looking at, for `compare` (purchase cars live under listings/)
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "corolla")
    monkeypatch.chdir(old_checkout.parent)


FIXTURES = Path(__file__).resolve().parent / "fixtures"

# The default fake car, plus what `leak-hunt` needs: PIDs 08 (STFT bank 2), 34 and 38 (wideband lambda) and one
# 6-PID reply for its request.
CONTRACT_REPLIES = {
    **FAKE_REPLIES,
    "0100": ["41 00 BF 3F A8 13"],
    "0120": ["41 20 00 00 11 00"],
    "010C1006083438": ["41 0C 0B B8 10 01 F4 06 80 08 80 34 80 00 80 00 38 80 00 80 00"],
    # `clear`: engine off, the clear accepted, nothing left after it
    "010C": ["41 0C 00 00"],
    "04": ["44"],
    "03": ["43 00"],
    "07": ["47 00"],
    "0A": ["4A 00"],
    "0101": ["41 01 00 07 65 00"],
}


@pytest.fixture(autouse=True)
def _fake_adapter(monkeypatch):
    """Commands that use the adapter talk to a fake ELM327 (tests/fake_adapter.py); no real port is opened."""
    install_fake_adapter(monkeypatch, CONTRACT_REPLIES, can_headers=True)
    monkeypatch.setattr(photo, "CONVERTERS", (_copy_converter,))  # no image tools needed
    monkeypatch.setattr(nhtsa, "get", lambda url: {"results": [], "Results": [{}]})  # never the internet


def _copy_converter(src, dst, mx):
    """Stands in for sips / Pillow / ImageMagick: copies the JPEG as is."""
    dst.write_bytes(src.read_bytes())
    return True


def _listed_names(capsys) -> list[str]:
    assert main(["commands", "--json"]) == 0
    return [c["name"] for c in json.loads(capsys.readouterr().out)["commands"]]


def _error_argv(command: Command) -> tuple[str, ...]:
    assert command.error_argv is not None, f"{command.name} must set error_argv for the contract tests"
    return command.error_argv


def test_every_command_module_is_listed(capsys):
    # Counted from the files on disk, not from the registry, so a module the registry skips shows up here.
    on_disk = sorted(
        m.name.replace("_", "-") for m in pkgutil.iter_modules(commands_pkg.__path__) if not m.name.startswith("_")
    )
    assert _listed_names(capsys) == on_disk


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_top_level_help_shows_summary_verbatim(command, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "500")  # keep argparse from wrapping the summary
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert command.summary in capsys.readouterr().out


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_help_works(command, capsys):
    with pytest.raises(SystemExit) as exc:
        main([command.name, "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert f"autodiag {command.name}" in out
    assert "--json" in out


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_json_parses_and_has_listed_keys(command, capsys):
    assert main([command.name, *command.example_argv, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    listed = next(d for d in describe_all() if d["name"] == command.name)["result_keys"]
    assert set(payload) == set(listed)
    assert payload["command"] == command.name
    assert isinstance(payload["files"], list)


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_json_flag_before_command(command, capsys):
    assert main(["--json", command.name, *command.example_argv]) == 0
    assert json.loads(capsys.readouterr().out)["command"] == command.name


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_text_output_is_not_json(command, capsys):
    assert main([command.name, *command.example_argv]) == 0
    out = capsys.readouterr().out
    assert out.strip()
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_forced_user_error_json(command, capsys):
    code = main([command.name, *_error_argv(command), "--json"])
    assert code == command.error_exit
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"error", "cause", "fix"}
    assert all(isinstance(payload[k], str) and payload[k].strip() for k in ("error", "cause", "fix"))


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_forced_user_error_text(command, capsys):
    code = main([command.name, *_error_argv(command)])
    assert code == command.error_exit
    captured = capsys.readouterr()
    assert captured.out == ""
    cause, fix = captured.err.rstrip("\n").split("\n")
    assert cause.startswith("autodiag: ")
    assert fix.startswith("fix: ") and len(fix) > len("fix: ")


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_bad_option_is_usage_error(command, capsys):
    assert main([command.name, "--no-such-option", "--json"]) == ExitCode.USAGE
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "bad_usage"
    assert f"autodiag {command.name} --help" in payload["fix"]


def test_base_keys_listed_for_every_command():
    for described in describe_all():
        assert described["result_keys"][: len(BASE_KEYS)] == list(BASE_KEYS)
        assert described["error_keys"] == ["error", "cause", "fix"]


def test_only_known_commands_skip_the_data_home():
    assert {c.name for c in COMMANDS if not c.needs_home} <= NO_HOME_OK


@pytest.mark.parametrize("command", NEEDS_HOME, ids=[c.name for c in NEEDS_HOME])
def test_missing_data_home_says_run_init(command, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path / "missing"))
    assert main([command.name, *command.example_argv, "--json"]) == ExitCode.DATA
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "no_data_home"
    assert "autodiag init" in payload["fix"]


def test_pi_status_reaches_no_real_system_tool(tmp_path_factory):
    """`pi status` is a contract example: it must find no real systemctl, tmux, loginctl, uv or sudo, and read
    units and logs only under a temp folder (conftest's no_real_system_tools)."""
    from autodiag import pi
    from conftest import SYSTEM_EXES

    for exe in SYSTEM_EXES:
        assert pi.which(exe) is None, exe
    temp_root = tmp_path_factory.getbasetemp()
    assert temp_root in pi.unit_dir().parents and temp_root in pi.cache_dir().parents
