"""The suite never speaks out loud (conftest's silent_voice)."""

import subprocess

import pytest

from autodiag import voice


def test_speak_with_voice_on_starts_no_speech_engine(monkeypatch, capsys):
    monkeypatch.setattr(voice, "voice_enabled", lambda: True)
    assert voice.speak("Leak detector ready") is False
    assert "Leak detector ready" in capsys.readouterr().out


@pytest.mark.parametrize("exe", ["say", "spd-say", "espeak", "espeak-ng", "/usr/bin/say"])
def test_any_speech_command_fails_the_test(exe):
    with pytest.raises(AssertionError, match="speak out loud"):
        subprocess.Popen([exe, "hello"])
