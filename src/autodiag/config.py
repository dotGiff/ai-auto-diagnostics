"""Settings: `config.toml` in the data home, with `AUTODIAG_*` env overrides.

Precedence, first found wins: the command's flag, the `AUTODIAG_*` env var, `config.toml`, the built-in default.
Old `CAR_DIAG_*` env vars are not read. Keys this build does not know are ignored, so a newer config still loads.
"""

from __future__ import annotations

import math
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autodiag import home as home_mod
from autodiag.contract import DataError, UsageError

_TRUE = ("1", "on", "true", "yes")
_FALSE = ("0", "off", "false", "no")


def _parse_bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ValueError(f"expected one of {', '.join(_TRUE + _FALSE)}")


def _parse_str(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("expected a non-empty value")
    return value


def _parse_positive(raw: str) -> float:
    value = float(raw.strip())
    if not (value > 0 and math.isfinite(value)):
        raise ValueError("expected a number above 0")
    return value


def _parse_port(raw: str) -> int:
    value = int(raw.strip())
    if not 0 <= value <= 65535:
        raise ValueError("expected a port number, 0 to 65535")
    return value


@dataclass(frozen=True)
class Setting:
    key: str  # `section.name`, as in config.toml
    env: str
    kind: type
    default: Any
    parse: Callable[[str], Any]
    help: str


SETTINGS: dict[str, Setting] = {
    s.key: s
    for s in (
        Setting(
            "defaults.vehicle",
            "AUTODIAG_VEHICLE",
            str,
            None,
            _parse_str,
            "vehicle for commands that read saved files, when they get none",
        ),
        Setting("voice.enabled", "AUTODIAG_VOICE", bool, True, _parse_bool, "speak cues out loud"),
        Setting("adapter.port", "AUTODIAG_PORT", str, "auto", _parse_str, "serial port, or `auto` to search"),
        Setting(
            "pi.update",
            "AUTODIAG_PI_UPDATE",
            bool,
            False,
            _parse_bool,
            "the Pi looks for a new version once after each boot, when its network connects (run `autodiag pi install` "
            "after a change)",
        ),
        Setting(
            "pi.serve",
            "AUTODIAG_PI_SERVE",
            bool,
            False,
            _parse_bool,
            "keep `autodiag serve` running on the Pi for a phone app (run `autodiag pi install` after a change)",
        ),
        Setting(
            "agent.pi_command",
            "AUTODIAG_PI_AGENT",
            str,
            "claude --remote-control autodiag",
            _parse_str,
            "agent session the Pi starts at boot in tmux (`autodiag pi install`)",
        ),
        Setting("agent.command", "AUTODIAG_AGENT", str, "claude", _parse_str, "agent `autodiag go` opens at the end"),
        Setting(
            "agent.args",
            "AUTODIAG_AGENT_ARGS",
            str,
            "--plugin-dir {plugin_dir} {prompt}",
            _parse_str,
            "arguments for that agent; {plugin_dir} and {prompt} are filled in",
        ),
        Setting("drive.mic", "AUTODIAG_DRIVE_MIC", str, None, _parse_str, "microphone `drive start --mic` records"),
        Setting("drive.hours", "AUTODIAG_DRIVE_HOURS", float, 4.0, _parse_positive, "longest a drive log runs"),
        Setting(
            "drive.cue_minutes",
            "AUTODIAG_DRIVE_CUE",
            float,
            None,
            _parse_positive,
            'say once "MIN minutes driven. Park when safe." (unset: never)',
        ),
        Setting("serve.port", "AUTODIAG_SERVE_PORT", int, 8787, _parse_port, "port `autodiag serve` answers on"),
    )
}

EXAMPLES = {"defaults.vehicle": '"2014-honda-accord"', "drive.mic": '"0"', "drive.cue_minutes": "15"}


def load_file(home: Path) -> dict[str, Any]:
    """The parsed `config.toml`, or `{}` if there is none."""
    path = home_mod.config_path(home)
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise DataError(
            "bad_config", f"{path} is not valid TOML: {exc}.", f"Fix the line it names in {path}, or delete the file."
        ) from exc
    except OSError as exc:
        raise DataError(
            "bad_config", f"Could not read {path}: {exc.strerror or exc}.", "Check the file's permissions."
        ) from exc
    return data


def _from_file(data: dict[str, Any], setting: Setting, path: Path) -> Any:
    section_name, name = setting.key.split(".", 1)
    section = data.get(section_name)
    if section is None:
        return None
    if not isinstance(section, dict):
        raise DataError(
            "bad_config",
            f"In {path}, `{section_name}` should be a [{section_name}] table.",
            f"Put `{name} = ...` on its own line under a `[{section_name}]` header in {path}.",
        )
    value = section.get(name)
    if value is None:
        return None
    if setting.kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if setting.kind is str and isinstance(value, int) and not isinstance(value, bool):
        value = str(value)  # `mic = 0`: a device index is a natural int
    if not isinstance(value, setting.kind) or (setting.kind is int and isinstance(value, bool)):
        raise DataError(
            "bad_config",
            f"In {path}, [{section_name}] {name} should be a {setting.kind.__name__}, not {value!r}.",
            f"Fix `{name}` under [{section_name}] in {path}.",
        )
    if setting.kind is float and not (value > 0 and math.isfinite(value)):
        raise DataError(
            "bad_config",
            f"In {path}, [{section_name}] {name} should be above 0, not {value!r}.",
            f"Fix `{name}` under [{section_name}] in {path}.",
        )
    if setting.kind is int:
        try:
            setting.parse(str(value))
        except ValueError as exc:
            raise DataError(
                "bad_config",
                f"In {path}, [{section_name}] {name} = {value} is not valid: {exc}.",
                f"Fix `{name}` under [{section_name}] in {path}.",
            ) from exc
    return value


def get(key: str, flag: Any = None, home: Path | None = None) -> Any:
    """The value of setting `key`: `flag` if not None, then its env var, then `config.toml`, then the default.

    `home` is the data home to read `config.toml` from; None skips the file (no data home yet).
    """
    setting = SETTINGS[key]
    if flag is not None:
        return flag
    raw = os.environ.get(setting.env)
    if raw is not None and raw.strip():
        try:
            return setting.parse(raw)
        except ValueError as exc:
            raise UsageError(
                "bad_setting", f"{setting.env}={raw!r} is not valid: {exc}.", f"Fix or unset {setting.env}."
            ) from exc
    if home is not None:
        value = _from_file(load_file(home), setting, home_mod.config_path(home))
        if value is not None:
            return value
    return setting.default


def template(values: dict[str, Any] | None = None) -> str:
    """The commented `config.toml` that `autodiag init` writes: every setting, all at their defaults.

    A setting in `values` is written as a live line with that value instead of a comment (`autodiag migrate`).
    """
    values = values or {}
    lines = [
        "# autodiag settings. Uncomment a line to change it.",
        "# Precedence: command flag, then the AUTODIAG_* env var, then this file, then the default.",
    ]
    section = None
    for setting in SETTINGS.values():
        section_name, name = setting.key.split(".", 1)
        if section_name != section:
            lines += ["", f"[{section_name}]"]
            section = section_name
        example = EXAMPLES.get(setting.key) or _toml_value(setting.default)
        if setting.key in values:
            lines.append(f"{name} = {_toml_value(values[setting.key])}   # {setting.help}; env {setting.env}")
        else:
            lines.append(f"# {name} = {example}   # {setting.help}; env {setting.env}")
    return "\n".join(lines) + "\n"


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return f'"{value}"'
