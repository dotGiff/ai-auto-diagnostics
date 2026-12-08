"""Contract tests (TEST_STRATEGY): run for every command `autodiag commands --json` lists.

A new command gets these for free once its module defines `COMMAND` with `example_argv` and `error_argv`.
"""

import json

import pytest

from autodiag.catalog import describe_all
from autodiag.cli import main
from autodiag.contract import BASE_KEYS, ExitCode
from autodiag.registry import all_commands

COMMANDS = list(all_commands().values())
IDS = [c.name for c in COMMANDS]


def _listed_names(capsys) -> list[str]:
    assert main(["commands", "--json"]) == 0
    return [c["name"] for c in json.loads(capsys.readouterr().out)["commands"]]


def test_every_registered_command_is_listed(capsys):
    assert _listed_names(capsys) == IDS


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
    assert set(listed) <= set(payload)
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
    assert command.error_argv is not None, f"{command.name} must set error_argv for the contract tests"
    code = main([command.name, *command.error_argv, "--json"])
    assert code == command.error_exit
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"error", "cause", "fix"}
    assert all(isinstance(payload[k], str) and payload[k].strip() for k in ("error", "cause", "fix"))


@pytest.mark.parametrize("command", COMMANDS, ids=IDS)
def test_forced_user_error_text(command, capsys):
    code = main([command.name, *command.error_argv])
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
