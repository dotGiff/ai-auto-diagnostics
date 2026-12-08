import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))


@pytest.fixture(autouse=True)
def temp_home(tmp_path_factory, monkeypatch) -> Path:
    """Every test gets its own data home path (not created), so no test can touch the real ~/autodiag."""
    path = tmp_path_factory.mktemp("home") / "autodiag"
    monkeypatch.setenv("AUTODIAG_HOME", str(path))
    for var in ("AUTODIAG_VEHICLE", "AUTODIAG_VOICE", "AUTODIAG_PORT"):
        monkeypatch.delenv(var, raising=False)
    return path


@pytest.fixture
def data_home(temp_home, capsys) -> Path:
    """An initialized data home. The output of `autodiag init` is discarded."""
    from autodiag.cli import main

    assert main(["init"]) == 0
    capsys.readouterr()
    return temp_home
