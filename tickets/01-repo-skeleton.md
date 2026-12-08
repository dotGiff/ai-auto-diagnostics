id: 1
title: Repo skeleton, CI, personal-data and harness-word checks
release: 0.1
status: done (qa passed 2026-12-08; CI waits on first push)
depends_on: none

## Scope
- `pyproject.toml`: install name `ai-auto-diagnostics`, import and command `autodiag`, src layout, Python 3.11+.
- MIT `LICENSE`, `src/autodiag/cli.py` stub.
- GitHub Actions CI: macOS and Linux required, Windows non-blocking.
- `scripts/check_personal_data.py`: full VIN not on the fake allow-list, email outside the allow-list, lat/long
  pairs. Working tree on every push; `--history` for the pre-public gate.
- `scripts/check_harness_words.py`: `CLAUDE.md`, `.claude/`, Claude-only tool names or "Claude Doc" in `skills/` or
  `templates/AGENTS.md`. `.claude-plugin/` and `templates/CLAUDE.md` exempt.

## After the first push
- Mark the Linux and macOS test jobs and the checks job as required in branch protection (GitHub settings,
  the owner's call).

## Done when
CI green on an empty package; the checks fail on a planted VIN and a planted `CLAUDE.md` mention.

## Notes
- Known gaps in `check_personal_data.py`, left on purpose: emails written as "name at domain dot com", and
  anything inside files with NUL bytes (treated as binary and skipped).
