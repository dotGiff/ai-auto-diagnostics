"""config.py: precedence (flag, env, config.toml, default) and errors that name the fix."""

import tomllib

import pytest

from autodiag import config, home
from autodiag.contract import DataError, UsageError


def write_config(data_home, text):
    home.config_path(data_home).write_text(text)


def test_defaults_with_no_home():
    assert config.get("voice.enabled") is True
    assert config.get("adapter.port") == "auto"
    assert config.get("defaults.vehicle") is None


def test_init_template_parses_and_sets_nothing(data_home):
    assert tomllib.loads(config.template()) == {"defaults": {}, "voice": {}, "adapter": {}, "agent": {}}
    for key, setting in config.SETTINGS.items():
        assert config.get(key, home=data_home) == setting.default


def test_template_names_every_env_var():
    text = config.template()
    for setting in config.SETTINGS.values():
        assert setting.env in text


def test_file_beats_default(data_home):
    write_config(data_home, '[defaults]\nvehicle = "civic"\n[voice]\nenabled = false\n')
    assert config.get("defaults.vehicle", home=data_home) == "civic"
    assert config.get("voice.enabled", home=data_home) is False


def test_env_beats_file(data_home, monkeypatch):
    write_config(data_home, '[defaults]\nvehicle = "civic"\n[voice]\nenabled = false\n')
    monkeypatch.setenv("AUTODIAG_VEHICLE", "accord")
    monkeypatch.setenv("AUTODIAG_VOICE", "on")
    assert config.get("defaults.vehicle", home=data_home) == "accord"
    assert config.get("voice.enabled", home=data_home) is True


def test_flag_beats_env(data_home, monkeypatch):
    monkeypatch.setenv("AUTODIAG_PORT", "/dev/ttyUSB0")
    assert config.get("adapter.port", flag="/dev/ttyUSB1", home=data_home) == "/dev/ttyUSB1"


def test_false_flag_still_wins(monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "1")
    assert config.get("voice.enabled", flag=False) is False


def test_blank_env_is_unset(data_home, monkeypatch):
    write_config(data_home, '[adapter]\nport = "/dev/x"\n')
    monkeypatch.setenv("AUTODIAG_PORT", "  ")
    assert config.get("adapter.port", home=data_home) == "/dev/x"


@pytest.mark.parametrize(("raw", "want"), [("0", False), ("OFF", False), ("no", False), ("Yes", True), ("1", True)])
def test_bool_env(monkeypatch, raw, want):
    monkeypatch.setenv("AUTODIAG_VOICE", raw)
    assert config.get("voice.enabled") is want


def test_bad_bool_env(monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "maybe")
    with pytest.raises(UsageError) as exc:
        config.get("voice.enabled")
    assert exc.value.error == "bad_setting"
    assert "AUTODIAG_VOICE" in exc.value.fix


def test_old_env_names_are_ignored(monkeypatch):
    monkeypatch.setenv("CAR_DIAG_VOICE", "0")
    assert config.get("voice.enabled") is True


def test_invalid_toml(data_home):
    write_config(data_home, "[voice\n")
    with pytest.raises(DataError) as exc:
        config.get("voice.enabled", home=data_home)
    assert exc.value.error == "bad_config"
    assert str(home.config_path(data_home)) in exc.value.fix


def test_wrong_type(data_home):
    write_config(data_home, '[voice]\nenabled = "yes"\n')
    with pytest.raises(DataError) as exc:
        config.get("voice.enabled", home=data_home)
    assert "enabled" in exc.value.cause


def test_section_not_a_table(data_home):
    write_config(data_home, 'voice = "on"\n')
    with pytest.raises(DataError) as exc:
        config.get("voice.enabled", home=data_home)
    assert exc.value.error == "bad_config"


def test_unknown_keys_are_ignored(data_home):
    write_config(data_home, '[pi]\nagent_command = "x"\n[voice]\nenabled = true\nloud = 11\n')
    assert config.get("voice.enabled", home=data_home) is True


def test_missing_config_file_is_defaults(data_home):
    home.config_path(data_home).unlink()
    assert config.get("adapter.port", home=data_home) == "auto"
