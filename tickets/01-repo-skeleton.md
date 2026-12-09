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
- Known gaps in `check_personal_data.py`, left on purpose (slice 1h closed spelled-out emails, binary files,
  EXIF GPS and hyphen-joined split VINs):
  - A plain " at " with a literal dot is caught only for big mail providers (gmail, icloud and the like), not
    for any domain: prose such as "the docs at docs.python.org" reads the same.
  - Values split across lines, and spelled-out emails with a TLD outside the mail list in the script.
  - Compressed content is not opened: zip, docx, xlsx, gz, PDF streams. Neither are GPS tags outside a TIFF
    block (video location atoms, maker notes).
  - In binary files an email must end in a mail TLD, to keep random bytes quiet.
