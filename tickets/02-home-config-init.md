id: 2
title: home.py, config.py, autodiag init, data format v1
release: 0.1
status: done (qa passed 2026-12-08; CI waits on first push)
depends_on: 1b

## Scope
- `home.py`: the only code that knows the data home (`~/autodiag/` or `AUTODIAG_HOME`) and resolves a vehicle;
  timestamped file names, never overwrite.
- `config.py`: `config.toml` in the data home; precedence flag, `AUTODIAG_*` env, `config.toml`, default.
- `autodiag init`: creates the data home, writes `AGENTS.md` (under 60 lines), a one-line `CLAUDE.md` pointer and
  `.autodiag-format`; prints the plugin install lines; idempotent.
- `docs/data-format.md` v1.

## Done when
Every path in the package goes through `home.py` (a test greps for `vehicles/` elsewhere); init refuses a code
checkout.
