import json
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
    from autodiag import config

    for setting in config.SETTINGS.values():  # every setting's env var, so none leaks in from the shell
        monkeypatch.delenv(setting.env, raising=False)
    return path


@pytest.fixture(autouse=True)
def plain_terminal(monkeypatch):
    """Every test starts plain, whatever the shell sets; a test that styles (term.use) is undone after it."""
    from autodiag import term

    monkeypatch.delenv("NO_COLOR", raising=False)
    term.reset()
    yield
    term.reset()


SPEECH_EXES = {"say", "spd-say", "espeak", "espeak-ng"}
# Programs that act on the real machine. autodiag.pi finds none of them in any test; tests/test_pi.py puts its own
# fakes back on a PATH that holds nothing else.
SYSTEM_EXES = {"systemctl", "loginctl", "tmux", "uv", "sudo", "timedatectl", "journalctl", "shutdown", "reboot"}


@pytest.fixture(autouse=True)
def no_real_system_tools(tmp_path_factory, monkeypatch):
    """`autodiag pi` (the contract tests run `pi status`) never reaches real systemd, tmux, uv or sudo, nor the real
    ~/.config/systemd/user or ~/.cache/autodiag: the XDG folders point into a temp folder."""
    from autodiag import pi

    real = pi.which
    monkeypatch.setattr(pi, "which", lambda exe: None if exe in SYSTEM_EXES else real(exe))
    xdg = tmp_path_factory.mktemp("xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg / "cache"))


@pytest.fixture(autouse=True)
def silent_voice(monkeypatch):
    """No test speaks out loud. Voice stays logically on (tests of the setting still work) but there is no speech
    engine, and any attempt to start one from any module fails the test."""
    import subprocess

    from autodiag import voice

    monkeypatch.setattr(voice, "_pick_voice", lambda: False)
    monkeypatch.setattr(voice, "_voice", None)
    real_popen = subprocess.Popen

    def guarded_popen(args, *a, **kw):
        exe = Path(str(args[0] if isinstance(args, (list, tuple)) else str(args).split()[0])).name
        if exe in SPEECH_EXES:
            raise AssertionError(f"test tried to speak out loud with {exe}")
        return real_popen(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", guarded_popen)


@pytest.fixture
def data_home(temp_home, capsys) -> Path:
    """An initialized data home. The output of `autodiag init` is discarded."""
    from autodiag.cli import main

    assert main(["init"]) == 0
    capsys.readouterr()
    return temp_home


# A made-up car: no real VIN (only a 6-character tail), no places, no names.
OLD_CHECKOUT_FILES = {
    "vehicles/2014-honda-accord/profile.md": "# 2014 Honda Accord\n\nVIN ending 4F2A91. Bought used.\n",
    "vehicles/2014-honda-accord/repair-log.csv": "date,item\n2026-01-02,oil change\n",
    "vehicles/2014-honda-accord/scans/scan_2026-01-02_0930.md": "# Scan\n\nNo codes.\n",
    "vehicles/2014-honda-accord/logs/log_2026-01-02_0935.csv": "t,rpm\n0,750\n1,760\n",
    "vehicles/2014-honda-accord/reports/car-file.md": "# Car file\n\nStatus: OK\n",
    "vehicles/2009-toyota-corolla/profile.md": "# 2009 Toyota Corolla\n",
}


def make_old_checkout(path: Path, settings: object = None) -> Path:
    """A small car-diag checkout at `path`: two cars, a binary photo, an empty folder and `.car-diag.json`."""
    for rel, text in OLD_CHECKOUT_FILES.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    (path / "vehicles/.gitkeep").write_text("")
    (path / "vehicles/2014-honda-accord/photos").mkdir()
    (path / "vehicles/2014-honda-accord/photos/dash.jpg").write_bytes(bytes(range(256)) * 4)
    (path / "vehicles/2014-honda-accord/docs").mkdir()
    if settings is None:
        settings = {"voice": False, "sync": {"remote": "git@example.com:someone/devlog.git", "owner": "someone"}}
    if settings is not False:
        (path / ".car-diag.json").write_text(json.dumps(settings))
    return path


@pytest.fixture
def old_checkout(tmp_path) -> Path:
    """A made-up car-diag checkout named `car-diag`, the name `autodiag migrate`'s example uses."""
    return make_old_checkout(tmp_path / "work" / "car-diag")
