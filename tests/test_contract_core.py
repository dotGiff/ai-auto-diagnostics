"""The contract plumbing itself: errors, rendering, exit codes, registry, generated docs."""

import argparse
import json
import subprocess
import sys
import textwrap

import pytest

from autodiag import cli, docs_gen
from autodiag import commands as commands_pkg
from autodiag.catalog import describe
from autodiag.contract import (
    AdapterError,
    Command,
    DataError,
    ExitCode,
    GuardRefusal,
    Result,
    UsageError,
    UserError,
    render_error_text,
    render_json,
    render_text,
)
from autodiag.docs_gen import render_commands_md, stale
from autodiag.registry import all_commands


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


def test_render_text_with_files_and_empty_text_has_no_blank_line():
    assert render_text(Result(data={}, text="", files=["f.md"])) == "wrote f.md"


def test_result_data_cannot_set_base_keys():
    for key in ("command", "format", "files"):
        with pytest.raises(ValueError):
            Result(data={key: "x"})


def test_command_result_keys_cannot_repeat_base_keys():
    with pytest.raises(ValueError):
        Command(name="x", summary="X.", run=lambda ns: Result(data={}), result_keys=("files",))


def test_error_text_is_two_lines_even_for_a_multiline_cause():
    text = render_error_text(UserError("e", "first line\n  second line", "do\nthis"))
    assert text == "autodiag: first line second line\nfix: do this"


def _ok(ns: argparse.Namespace) -> Result:
    return Result(data={}, text="ok")


def _fake(monkeypatch, run=_ok, **fields):
    fields.setdefault("needs_home", False)
    command = Command(name="fake", summary="Fake.", run=run, result_keys=(), **fields)
    monkeypatch.setattr(cli, "all_commands", lambda: {"fake": command})
    return command


@pytest.mark.parametrize("argv", [["--js", "fake"], ["fake", "--js"], ["--jso", "fake"], ["fake", "--jso"]])
def test_abbreviated_json_flag_is_refused(argv, monkeypatch, capsys):
    _fake(monkeypatch)
    assert cli.main(argv) == ExitCode.USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "unrecognized arguments: --js" in captured.err


def test_json_after_double_dash_is_not_the_flag(capsys):
    assert cli.main(["commands", "--", "--json"]) == ExitCode.USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "'--json'" in captured.err


def test_json_with_no_command_is_a_json_error(capsys):
    assert cli.main(["--json"]) == ExitCode.USAGE
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "no_command"
    assert "autodiag commands --json" in payload["fix"]


def test_unknown_option_with_no_command_names_top_level_help(capsys):
    assert cli.main(["--bogus", "--json"]) == ExitCode.USAGE
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "bad_usage"
    assert "--bogus" in payload["cause"]
    assert "`autodiag --help`" in payload["fix"]


def test_text_usage_error_has_one_prefix(capsys):
    assert cli.main(["no-such-command"]) == ExitCode.USAGE
    cause = capsys.readouterr().err.splitlines()[0]
    assert cause.startswith("autodiag: ")
    assert cause.count("autodiag") == 1


def test_percent_in_summary_shows_verbatim_in_top_level_help(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "500")
    monkeypatch.setattr(
        cli,
        "all_commands",
        lambda: {"fake": Command(name="fake", summary="Reads 100% of codes (%s).", run=_ok, result_keys=())},
    )
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert "Reads 100% of codes (%s)." in capsys.readouterr().out


def test_system_exit_in_a_command_is_internal_error(monkeypatch, capsys):
    def run(ns: argparse.Namespace) -> Result:
        sys.exit(7)

    _fake(monkeypatch, run)
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    assert cli.main(["fake", "--json"]) == ExitCode.INTERNAL
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "internal"
    assert "sys.exit(7)" in payload["cause"]


def test_command_returning_none_is_internal_error(monkeypatch, capsys):
    _fake(monkeypatch, lambda ns: None)
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    assert cli.main(["fake", "--json"]) == ExitCode.INTERNAL
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "internal" and "returned NoneType" in payload["cause"]


def test_unrenderable_result_is_internal_error(monkeypatch, capsys):
    loop: list = []
    loop.append(loop)
    _fake(monkeypatch, lambda ns: Result(data={"loop": loop}))
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    assert cli.main(["fake", "--json"]) == ExitCode.INTERNAL
    assert json.loads(capsys.readouterr().out)["error"] == "internal"


def test_debug_env_reraises_unexpected_exception(monkeypatch):
    def run(ns: argparse.Namespace) -> Result:
        raise KeyError("boom")

    _fake(monkeypatch, run)
    monkeypatch.setenv("AUTODIAG_DEBUG", "1")
    with pytest.raises(KeyError):
        cli.main(["fake", "--json"])


@pytest.fixture
def extra_command_module(tmp_path, monkeypatch):
    """Write a throwaway module into a temp dir on the commands package path; nothing lands in the package."""
    monkeypatch.setattr(commands_pkg, "__path__", [*commands_pkg.__path__, str(tmp_path)])
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    written: list[str] = []

    def write(name: str, source: str) -> None:
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(source), encoding="utf-8")
        written.append(name)

    all_commands.cache_clear()
    yield write
    for name in written:
        sys.modules.pop(f"{commands_pkg.__name__}.{name}", None)
    all_commands.cache_clear()


def test_broken_command_module_is_internal_error_not_traceback(extra_command_module, capsys):
    extra_command_module("broken", "def oops(:\n")
    assert cli.main(["commands", "--json"]) == ExitCode.INTERNAL
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"error", "cause", "fix"}
    assert payload["error"] == "internal" and "SyntaxError" in payload["cause"]


def test_module_name_must_match_command_name(extra_command_module):
    extra_command_module(
        "wrong_name",
        """
        from autodiag.contract import Command, Result
        COMMAND = Command(name="other", summary="O.", run=lambda ns: Result(data={}), result_keys=())
        """,
    )
    with pytest.raises(RuntimeError, match="autodiag.commands.other"):
        all_commands()


def test_command_name_with_underscore_is_refused(extra_command_module):
    extra_command_module(
        "read_vin",
        """
        from autodiag.contract import Command, Result
        COMMAND = Command(name="read_vin", summary="R.", run=lambda ns: Result(data={}), result_keys=())
        """,
    )
    with pytest.raises(RuntimeError, match="use hyphens"):
        all_commands()


def test_catalog_shows_value_options_and_variadic_positionals():
    def add(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("files", nargs="+", help="files to read")
        parser.add_argument("extra", nargs="*", help="")
        parser.add_argument("--port", help="serial port (default %(default)s)", default="auto")
        parser.add_argument("--retries", type=int, default=0, help="retry count")
        parser.add_argument("--fast", action="store_true", help="go fast")

    command = Command(name="demo", summary="Demo.", run=_ok, result_keys=(), add_arguments=add)
    described = describe(command)
    assert described["usage"] == (
        "autodiag demo <files>... [<extra>...] [--port <port>] [--retries <retries>] [--fast]"
    )
    args = {a["name"]: a for a in described["arguments"]}
    assert args["files"]["nargs"] == "+" and args["files"]["required"]
    assert args["extra"]["nargs"] == "*" and not args["extra"]["required"]
    assert args["--port"]["takes_value"] and not args["--fast"]["takes_value"]
    assert args["--port"]["help"] == "serial port (default auto)"

    md = render_commands_md([described])
    assert "- `extra` (positional, optional)." in md
    assert "- `--retries` (option, optional): retry count. Default: `0`." in md
    assert "- `--fast` (option, optional): go fast." in md


def test_docs_gen_refuses_outside_a_checkout(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(docs_gen, "REPO_ROOT", tmp_path)
    assert docs_gen.main(["--check"]) == 2
    assert "not a source checkout" in capsys.readouterr().err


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
