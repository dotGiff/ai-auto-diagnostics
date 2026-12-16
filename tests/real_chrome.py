"""Headless Chrome for the page tests, only when asked: set AUTODIAG_TEST_REAL_CHROME=1.

By default no test starts a real browser (on macOS it can open Keychain dialogs on the owner's screen), and the
tests that need one skip. Opted in, Chrome runs headless with a throwaway profile and a mock keychain, so it never
reads the user's own profile or keychain.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

OPT_IN = "AUTODIAG_TEST_REAL_CHROME"
SKIP = f"real Chrome is opt-in: set {OPT_IN}=1"
CANDIDATES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",)


def find() -> str | None:
    for p in (*CANDIDATES, shutil.which("google-chrome") or "", shutil.which("chromium") or ""):
        if p and os.path.exists(p):
            return p
    return None


def path() -> str | None:
    """Chrome's path when the run opted in and Chrome is installed, else None."""
    return find() if os.environ.get(OPT_IN) == "1" else None


def argv(exe: str, profile: str | Path, *args: str) -> list[str]:
    return [
        exe,
        "--headless",
        "--disable-gpu",
        f"--user-data-dir={profile}",
        "--use-mock-keychain",
        "--password-store=basic",
        "--no-first-run",
        *args,
    ]


def run(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str] | None:
    """Run headless Chrome with `args` in a throwaway profile; None when not opted in or not installed."""
    exe = path()
    if exe is None:
        return None
    with tempfile.TemporaryDirectory() as profile:
        return subprocess.run(argv(exe, profile, *args), capture_output=True, text=True, timeout=timeout)
