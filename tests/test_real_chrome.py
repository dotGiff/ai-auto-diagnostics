"""The page tests never start a real browser unless AUTODIAG_TEST_REAL_CHROME=1. These fake the Chrome call and
check its command line instead."""

import subprocess
from pathlib import Path

import pytest

import real_chrome
import test_handoff
import test_scorecard_ranges


@pytest.fixture
def fake_chrome(monkeypatch):
    calls = []
    monkeypatch.setattr(real_chrome, "find", lambda: "/fake/chrome")

    def fake_run(argv, **kw):
        calls.append(argv)
        for a in argv:
            if a.startswith("--print-to-pdf="):
                Path(a.split("=", 1)[1]).write_bytes(b"%PDF /Count 1")
        return subprocess.CompletedProcess(argv, 0, "<html>dom</html>", "")

    monkeypatch.setattr(real_chrome.subprocess, "run", fake_run)
    return calls


def test_off_by_default_even_when_chrome_is_installed(fake_chrome, monkeypatch, tmp_path):
    monkeypatch.delenv(real_chrome.OPT_IN, raising=False)
    assert real_chrome.path() is None
    assert test_handoff.pdf_pages("<p>x</p>") is None
    with pytest.raises(pytest.skip.Exception):
        test_scorecard_ranges.dom(tmp_path / "r.html")
    assert fake_chrome == []


def test_dump_dom_command_line(fake_chrome, monkeypatch, tmp_path):
    monkeypatch.setenv(real_chrome.OPT_IN, "1")
    page = tmp_path / "r.html"
    assert test_scorecard_ranges.dom(page) == "<html>dom</html>"
    (argv,) = fake_chrome
    assert argv[0] == "/fake/chrome"
    assert argv[1:3] == ["--headless", "--disable-gpu"]
    profile = next(a for a in argv if a.startswith("--user-data-dir="))
    assert not Path(profile.split("=", 1)[1]).exists()  # a throwaway profile, gone after the run
    assert "--use-mock-keychain" in argv and "--password-store=basic" in argv  # never the user's keychain
    assert argv[-2:] == ["--dump-dom", page.as_uri()]


def test_print_to_pdf_command_line(fake_chrome, monkeypatch):
    monkeypatch.setenv(real_chrome.OPT_IN, "1")
    assert test_handoff.pdf_pages("<p>x</p>") == 1
    (argv,) = fake_chrome
    assert "--headless" in argv and "--use-mock-keychain" in argv
    assert any(a.startswith("--user-data-dir=") for a in argv)
    assert "--no-pdf-header-footer" in argv and any(a.startswith("--print-to-pdf=") for a in argv)


def test_opted_in_without_chrome_or_node_fails_instead_of_skipping(monkeypatch, tmp_path):
    """Audit C-20: a CI run that asks for the real-browser tests fails when Chrome or node is missing."""
    monkeypatch.setenv(real_chrome.OPT_IN, "1")
    monkeypatch.setattr(real_chrome, "find", lambda: None)
    with pytest.raises(real_chrome.Missing):
        real_chrome.path()
    with pytest.raises(real_chrome.Missing):
        test_scorecard_ranges.dom(tmp_path / "r.html")
    with pytest.raises(real_chrome.Missing):
        test_handoff.pdf_pages("<p>x</p>")
    monkeypatch.setattr(real_chrome.shutil, "which", lambda name: None)
    with pytest.raises(real_chrome.Missing):
        real_chrome.node()


def test_not_opted_in_a_missing_node_still_skips(monkeypatch):
    monkeypatch.delenv(real_chrome.OPT_IN, raising=False)
    monkeypatch.setattr(real_chrome.shutil, "which", lambda name: None)
    assert real_chrome.node() is None
