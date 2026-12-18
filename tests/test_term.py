"""autodiag.term (ticket 30): when output is styled, what styling does to errors and live progress, and that the
plain path never loads Rich. The golden tests (test_golden_output.py) cover every command's output."""

import io
import json
import re
import subprocess
import sys

import pytest

from autodiag import term
from autodiag.cli import main
from autodiag.commands._common import _Tee, live_output, text_of
from autodiag.contract import Result, UsageError

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.fixture
def tty():
    out, err = io.StringIO(), io.StringIO()
    term.use(
        term.make_console(file=out, force_terminal=True, width=100, color_system="standard"),
        term.make_console(stderr=True, file=err, force_terminal=True, width=100, color_system="standard"),
    )
    return out, err


@pytest.mark.parametrize(
    ("tty_", "plain", "env", "want"),
    [
        (True, False, {}, True),
        (False, False, {}, False),  # piped
        (True, True, {}, False),  # --plain
        (True, False, {"NO_COLOR": "1"}, False),
        (True, False, {"NO_COLOR": ""}, True),  # no-color.org: only a non-empty value counts
        (True, False, {"TERM": "dumb"}, False),
    ],
)
def test_wants_style(tty_, plain, env, want, monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert term.wants_style(plain, _Stream(tty_)) is want


def test_plain_run_never_imports_rich(tmp_path):
    code = (
        "import sys; from autodiag.cli import main; main(['commands']); main(['commands', '--json']);"
        "main(['no-such-command']); print(sorted(m for m in sys.modules if m.startswith('rich')), file=sys.stderr)"
    )
    env = {"AUTODIAG_HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    assert done.stderr.strip().endswith("[]"), done.stderr


def test_error_is_cause_in_red_and_fix_in_green(data_home, capsys, tty):
    assert main(["scan", "--vehicle", "no-such-car"]) == 4
    assert capsys.readouterr() == ("", "")
    err = tty[1].getvalue()
    cause, fix = err.rstrip("\n").split("\n")
    assert "\x1b[31m" in cause and ANSI.sub("", cause).startswith("autodiag: ")
    assert "\x1b[32m" in fix and ANSI.sub("", fix).startswith("fix: ")


def test_error_with_json_on_a_terminal_stays_json(data_home, capsys, tty):
    assert main(["scan", "--vehicle", "no-such-car", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["error"]
    assert tty[0].getvalue() == tty[1].getvalue() == ""


def test_usage_error_with_plain_flag_is_plain(capsys, tty):
    assert main(["--plain", "no-such-command"]) == 2
    out, err = capsys.readouterr()
    assert err.startswith("autodiag: ") and "\x1b[" not in err
    assert tty[1].getvalue() == ""


def test_plain_flag_is_not_a_command_argument(capsys):
    """`--plain` is about the terminal: `--help` lists it, the catalog (and so `commands --json`) does not."""
    with pytest.raises(SystemExit):
        main(["scan", "--help"])
    assert "--plain" in capsys.readouterr().out
    assert main(["commands", "--json"]) == 0
    assert "--plain" not in capsys.readouterr().out


def test_help_is_styled_on_a_terminal(capsys, tty, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")  # rich-argparse draws on its own Console, on sys.stdout
    with pytest.raises(SystemExit) as exc:
        main(["scan", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "\x1b[" in out and "--vehicle" in ANSI.sub("", out)


def test_result_view_is_used_only_on_a_terminal(capsys, tty, monkeypatch):
    from autodiag import cli

    def view():
        from rich.text import Text

        return Text("THE VIEW")

    monkeypatch.setattr(cli, "_run", lambda command, ns: Result(data={"k": 1}, text="the text", view=view))
    assert main(["triage", "--codes", "P0171"]) == 0
    assert "THE VIEW" in tty[0].getvalue() and "the text" not in tty[0].getvalue()
    assert main(["triage", "--codes", "P0171", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"command": "triage", "format": 1, "k": 1, "files": []}
    assert main(["--plain", "triage", "--codes", "P0171"]) == 0
    assert capsys.readouterr().out == "the text\n"


def test_live_panel_replaces_raw_lines_and_passes_bells(tty):
    term.start(True, title="autodiag test")
    with live_output() as tee:
        print("first line")
        print("\a>> a cue")
    assert text_of(tee) == "first line\n>> a cue"
    assert "\a" in tty[1].getvalue()  # the cue's bell still rings
    assert tty[0].getvalue() == ""  # nothing on stdout: the result comes after


def test_live_panel_leaves_the_lines_on_screen_when_it_stops_on_an_error(tty):
    term.start(True)
    with pytest.raises(UsageError), live_output():
        print("read the codes")
        raise UsageError("x", "it broke", "fix it")
    assert "read the codes" in ANSI.sub("", tty[1].getvalue()).splitlines()


def test_progress_is_a_no_op_in_plain_mode(capsys):
    tee = _Tee(sys.stderr)
    with term.progress(tee):
        tee.write("hello\n")
    assert capsys.readouterr().err == "hello\n"


def test_styled_text_keeps_every_character():
    text = "# Scan 2026\nMIL: off\nStored (confirmed)   PCM: P0171 pending\n  `autodiag report demo-car` [y/N]"
    assert term.styled(text).plain == text


class _TtyErr(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_live_panel_draws_on_the_real_stderr_even_when_the_command_captures_stderr(monkeypatch):
    """run_old(live=True) redirects stderr to capture it: the panel and the bell stay on the terminal."""
    import contextlib

    screen = _TtyErr()
    monkeypatch.setattr(sys, "stderr", screen)
    monkeypatch.delenv("TERM", raising=False)
    term.start(True)
    captured = io.StringIO()
    with live_output() as tee, contextlib.redirect_stderr(captured):
        print("\a>> cue")
    assert captured.getvalue() == ""
    assert "\a" in screen.getvalue()
    assert text_of(tee) == ">> cue"
    assert isinstance(tee.out, _TtyErr)  # the tee's stream is put back


def test_live_panel_falls_back_to_raw_lines_when_stderr_is_not_a_terminal(monkeypatch):
    piped = io.StringIO()
    monkeypatch.setattr(sys, "stderr", piped)
    term.start(True)
    with live_output():
        print("reading the codes")
    assert piped.getvalue() == "reading the codes\n"


def test_a_styled_run_does_not_style_the_next_one(monkeypatch):
    term.start(True)
    term.console()  # made on the first styled print
    term.stop()
    assert term.wants_style(False, _Stream(False)) is False


def test_styled_help_keeps_every_word_of_the_plain_help(capsys, monkeypatch):
    """rich-argparse must not read help text as markup: `[defaults]` and `[seconds]` stay."""
    from autodiag.registry import all_commands

    monkeypatch.setenv("COLUMNS", "300")
    for name in all_commands():
        plain = " ".join(main_help(name, capsys).split())
        term.use(term.make_console(file=io.StringIO(), force_terminal=True, width=300))
        styled = " ".join(ANSI.sub("", main_help(name, capsys)).split())
        term.reset()
        for word in re.findall(r"\[[a-z.]+\]", plain):
            assert word in styled, (name, word)


def main_help(name, capsys) -> str:
    with pytest.raises(SystemExit):
        main([name, "--help"])
    return capsys.readouterr().out


def test_ctrl_c_in_a_live_command_leaves_its_lines_then_the_note(capsys, tty, monkeypatch):
    from autodiag import cli

    def run(ns):
        with live_output():
            print("read the codes")
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_run", lambda command, ns: run(ns))
    assert main(["triage", "--codes", "P0171"]) == cli.INTERRUPTED
    lines = ANSI.sub("", tty[1].getvalue()).splitlines()
    assert lines.index("read the codes") < lines.index(
        "Stopped (Ctrl-C or a stop signal). Files already written are kept."
    )


def test_a_live_guide_that_ends_in_an_error_keeps_its_lines(tty, data_home):
    import types

    from autodiag.commands import _analysis
    from autodiag.contract import DataError

    guide = types.ModuleType("guide")

    def run(argv):
        print("step 1: key on")
        return 3

    guide.main = run
    term.start(True)
    with pytest.raises(DataError):
        _analysis.run_old(guide, [], error="guide_failed", fix="fix it", live=True)
    assert "step 1: key on" in ANSI.sub("", tty[1].getvalue()).splitlines()


def test_live_panel_lines_match_the_whole_buffer_split_as_text_arrives():
    """The panel splits only the text printed since its last redraw: after each piece its lines are the same as
    splitting the whole buffer, through bells, carriage-return updates and lines cut across writes."""
    tee = _Tee(io.StringIO())
    panel = term._Tail(tee, "demo")
    pieces = [
        "",
        "start\n",
        "read ",
        "the codes\n\n",
        "progress 1%\r",
        "progress 50%\rprogress 100%\n",
        "\a bell line\n",
        "  trailing spaces   \n",
        "cut",
        " across\r",
        "\n",
        "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n",
        "no newline yet",
        "\r",
        "last\r\n",
        "end",
    ]
    for piece in pieces:
        tee.write(piece)
        assert panel.lines() == term._all_lines(tee)[-term._Tail.LINES :], repr(piece)
        assert panel.lines() == term._all_lines(tee)[-term._Tail.LINES :]  # a redraw with no new text: the same


def test_live_panel_does_not_split_old_text_again(monkeypatch):
    tee = _Tee(io.StringIO())
    panel = term._Tail(tee, "demo")
    tee.write("".join(f"line {i}\n" for i in range(1000)))
    assert len(panel.lines()) == term._Tail.LINES
    seen = []
    real = term._line
    monkeypatch.setattr(term, "_line", lambda ln: (seen.append(ln), real(ln))[1])
    tee.write("one more\n")
    assert panel.lines()[-1] == "one more"
    assert seen == ["one more", ""]  # the new line, then the empty tail after it: no old line again
    seen.clear()
    tee.write("progress 1%\rprogress 2%\r" * 500 + "progress 100%")
    panel.lines()
    assert seen == ["progress 100%"]  # a line still being written: only its last update is kept
