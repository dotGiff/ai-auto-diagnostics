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
