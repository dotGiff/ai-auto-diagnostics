"""Headless Chrome for the page tests, only when asked: set AUTODIAG_TEST_REAL_CHROME=1.

By default no test starts a real browser (on macOS it can open Keychain dialogs on the owner's screen), and the
tests that need one skip. Opted in, Chrome runs headless with a throwaway profile and a mock keychain, so it never
reads the user's own profile or keychain, and a missing Chrome or node fails the run instead of skipping.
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


class Missing(RuntimeError):
    """The run asked for the real-browser tests and a tool they need isn't there: a failure, never a skip (audit
    C-20), so a CI image that drops Chrome or node can't go green with the page untested."""


def opted_in() -> bool:
    return os.environ.get(OPT_IN) == "1"


def path() -> str | None:
    """Chrome's path when the run opted in, else None. Opted in with no Chrome installed raises Missing."""
    if not opted_in():
        return None
    exe = find()
    if exe is None:
        raise Missing(f"{OPT_IN}=1 asks for the real-browser tests, but no Chrome or Chromium was found.")
    return exe


def node() -> str | None:
    """node's path, or None when it isn't installed (the node tests skip then), unless the run opted in to the
    real-browser tests: then a missing node raises Missing."""
    exe = shutil.which("node")
    if exe is None and opted_in():
        raise Missing(f"{OPT_IN}=1 asks for the page tests, but node was not found.")
    return exe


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
