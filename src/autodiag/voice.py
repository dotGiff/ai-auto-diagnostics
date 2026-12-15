"""Spoken cues. Ported from the old repo's `platform_util.py` (speech section).

Every spoken line goes through `say_cue`: it prints `CUE HH:MM:SS text` first, always, so an agent can repeat the
words in chat (the owner may be out of earshot), then speaks them only when voice is on (`[voice] enabled` in
config.toml, or AUTODIAG_VOICE). A speech failure is a note on stderr, never an exception.

Speech uses `say` on macOS, then spd-say, espeak-ng or espeak on Linux. With none of them it prints `>> text` with a
terminal bell instead.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time

from autodiag import config, home
from autodiag.contract import UserError

_voice = None  # cached argv builder, or False when there's no speech engine


def _pick_voice():
    if sys.platform == "darwin" and shutil.which("say"):
        return lambda m: ["say", "-r", "190", m]
    for exe, args in (("spd-say", []), ("espeak-ng", ["-s", "190"]), ("espeak", ["-s", "190"])):
        if shutil.which(exe):
            return lambda m, exe=exe, args=args: [exe, *args, m]
    return False


def voice_enabled() -> bool:
    """`[voice] enabled` (AUTODIAG_VOICE first); on by default. Reads config.toml only when the data home exists."""
    h = home.home_dir()
    return bool(config.get("voice.enabled", None, h if h.is_dir() else None))


def speak(msg: str, wait: bool = False) -> bool:
    """Say msg out loud (returns at once unless wait=True). Falls back to printing it with a terminal bell.
    With voice turned off it only prints, silently."""
    global _voice
    if not voice_enabled():
        print(f">> {msg}", flush=True)
        return False
    if _voice is None:
        _voice = _pick_voice()
    if _voice:
        io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc = subprocess.Popen(_voice(msg), **io)
            if wait:
                proc.wait()
            return True
        except OSError:
            _voice = False
    print(f"\a>> {msg}", flush=True)
    return False


def say_cue(msg: str, wait: bool = False, stamp: str | None = None) -> bool:
    """Print `CUE HH:MM:SS msg` first, always, then speak it only when voice is on. stamp: the HH:MM:SS to print
    (default now)."""
    print(f"CUE {stamp or time.strftime('%H:%M:%S')} {msg}", flush=True)
    try:
        if not voice_enabled():
            return False
    except UserError as ex:  # a bad voice setting never stops a cue (the background watcher lives on them)
        print(f"(not spoken: {ex.cause} {ex.fix})", file=sys.stderr, flush=True)
        return False
    try:
        return speak(msg, wait=True) if wait else speak(msg)
    except Exception as ex:  # noqa: BLE001  (speech is extra: the printed line already carries the words)
        print(f"(not spoken: {ex}; write it in chat)", file=sys.stderr, flush=True)
        return False
