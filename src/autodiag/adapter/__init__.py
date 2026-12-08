"""The OBD adapter: port discovery (`ports`), the port lock (`lock`), the ELM/STN session (`session`) and the
read-only guard (`guard`). Nothing outside this package writes to the serial port, and every write the session
makes passes the guard first.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag import config, home


def add_port_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", help="serial port to use (default: adapter.port in config.toml, else search)")


def port_setting(ns: argparse.Namespace) -> tuple[str, Path]:
    """(port setting, lock file path) for a command that uses the adapter: `--port`, then AUTODIAG_PORT, then
    config.toml, then `auto`."""
    h = home.require_home()
    return config.get("adapter.port", getattr(ns, "port", None), h), home.adapter_lock_path(h)
