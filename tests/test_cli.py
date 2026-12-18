import json
import subprocess
import sys

from autodiag import __version__
from autodiag.cli import main


def test_help_exits_zero(capsys):
    assert main([]) == 0
    assert "autodiag" in capsys.readouterr().out


def test_version(capsys):
    try:
        main(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    assert __version__ in capsys.readouterr().out


def test_module_entry_point():
    out = subprocess.run([sys.executable, "-m", "autodiag", "--version"], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == f"autodiag {__version__}"


def test_ctrl_c_with_json_prints_the_error_object(data_home, monkeypatch, capsys):
    """Audit C-11: with --json an interrupted command still prints {error, cause, fix} on stdout, and exits 130."""
    import fake_adapter
    from autodiag.adapter import session
    from autodiag.cli import INTERRUPTED

    fake_adapter.install(monkeypatch)
    real_cmd = session.Elm.cmd

    def interrupted(self, c, wait=5.0):
        if c == "0100":
            raise KeyboardInterrupt
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", interrupted)
    assert main(["raw", "ATRV", "0100", "--json"]) == INTERRUPTED
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "interrupted" and "Ctrl-C" in out["cause"] and out["fix"]


def test_exit_code_table_names_130_and_the_network():
    from autodiag import docs_gen

    table = dict((int(code), meaning) for code, meaning in docs_gen.EXIT_CODES)
    assert "Ctrl-C" in table[130] and "network" in table[3]


def test_ctrl_c_exits_130_without_traceback_and_frees_the_adapter(data_home, monkeypatch, capsys):
    """Ctrl-C mid-command: a short line on stderr, exit 130, and the port lock is free for the next command."""
    import fake_adapter
    from autodiag.adapter import lock, session
    from autodiag.cli import INTERRUPTED

    opened = fake_adapter.install(monkeypatch)
    real_cmd = session.Elm.cmd

    def interrupted(self, c, wait=5.0):
        if c == "0100":
            raise KeyboardInterrupt
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", interrupted)
    assert main(["raw", "ATRV", "0100"]) == INTERRUPTED
    err = capsys.readouterr().err
    assert "Ctrl-C" in err and "Traceback" not in err
    assert opened and opened[-1].closed
    with lock.PortLock(data_home / ".adapter.lock"):  # free again
        pass
