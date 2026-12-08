"""The contract plumbing itself: errors, rendering, exit codes, registry, generated docs."""

import argparse
import json
import subprocess
import sys

import pytest

from autodiag import cli
from autodiag.contract import (
    AdapterError,
    Command,
    DataError,
    ExitCode,
    GuardRefusal,
    Result,
    UsageError,
    UserError,
    render_json,
    render_text,
)
from autodiag.docs_gen import stale


def test_exit_codes_are_fixed():
    assert [int(c) for c in ExitCode] == [0, 1, 2, 3, 4, 5]
    assert UsageError("e", "c", "f").exit_code == 2
    assert AdapterError("e", "c", "f").exit_code == 3
    assert DataError("e", "c", "f").exit_code == 4
    assert GuardRefusal("e", "c", "f").exit_code == 5


@pytest.mark.parametrize("missing", ["error", "cause", "fix"])
def test_user_error_needs_every_field(missing):
    fields = {"error": "e", "cause": "c", "fix": "f", missing: ""}
    with pytest.raises(ValueError):
        UserError(**fields)


def test_render_json_lists_files_and_base_keys():
    payload = json.loads(render_json("demo", Result(data={"n": 1}, files=["reports/x.md"])))
    assert payload == {"command": "demo", "format": 1, "n": 1, "files": ["reports/x.md"]}


def test_render_text_default_and_files():
    assert render_text(Result(data={"a": 1, "b": [1, 2]}, files=["f.md"])) == "a: 1\nb: 1, 2\nwrote f.md"


def _fake(monkeypatch, run):
    command = Command(name="fake", summary="Fake.", run=run, result_keys=())
    monkeypatch.setattr(cli, "all_commands", lambda: {"fake": command})


def test_each_error_class_maps_to_its_exit_code(monkeypatch, capsys):
    for cls in (UsageError, AdapterError, DataError, GuardRefusal):

        def run(ns: argparse.Namespace, cls=cls) -> Result:
            raise cls("x", "cause", "fix")

        _fake(monkeypatch, run)
        assert cli.main(["fake", "--json"]) == cls.exit_code
        assert json.loads(capsys.readouterr().out)["fix"] == "fix"


def test_unexpected_exception_is_internal_error(monkeypatch, capsys):
    def run(ns: argparse.Namespace) -> Result:
        raise KeyError("boom")

    _fake(monkeypatch, run)
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    assert cli.main(["fake", "--json"]) == ExitCode.INTERNAL
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "internal" and payload["fix"]


def test_unknown_command_is_usage_error(capsys):
    assert cli.main(["no-such-command", "--json"]) == ExitCode.USAGE
    assert json.loads(capsys.readouterr().out)["error"] == "bad_usage"


def test_cli_subprocess_json_and_exit_code():
    ok = subprocess.run([sys.executable, "-m", "autodiag", "commands", "--json"], capture_output=True, text=True)
    assert ok.returncode == 0
    assert "commands" in {c["name"] for c in json.loads(ok.stdout)["commands"]}
    bad = subprocess.run([sys.executable, "-m", "autodiag", "commands", "nope"], capture_output=True, text=True)
    assert bad.returncode == ExitCode.USAGE
    assert bad.stdout == "" and "fix: " in bad.stderr


def test_generated_docs_are_current():
    out_of_date = stale()
    assert not out_of_date, f"run `python -m autodiag.docs_gen` and commit: {[p.name for p in out_of_date]}"
