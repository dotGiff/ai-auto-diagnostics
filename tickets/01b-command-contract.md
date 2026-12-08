id: 1b
title: Command contract in cli.py
release: 0.1
status: done (qa passed 2026-12-08; CI waits on first push)
depends_on: 1

## Scope
- Result objects; text rendering (default) and `--json` rendering with stable keys.
- User errors as `{error, cause, fix}` with fixed exit codes: 0 ok, 2 bad usage, 3 adapter or port, 4 data home or
  format, 5 refused by the guard.
- `autodiag commands --json` lists commands, arguments and result keys.
- `docs/commands.md` and `llms.txt` generated from it (CI checks they are current).

## Done when
A sample command passes the contract tests (TEST_STRATEGY): `--help` works; `--json` parses and has the listed keys;
a forced user error returns `{error, cause, fix}` with a non-empty fix and the right exit code.
