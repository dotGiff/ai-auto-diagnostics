id: 3
title: adapter/ and guard.py
release: 0.1
status: done (qa passed 2026-12-08; no way past the guard in 60k fuzz inputs)
depends_on: 2

## Scope
- `adapter/`: port discovery, ELM/STN session (`0100` with a long wait at session start), port lock file.
- `adapter/guard.py`: the only path to the serial port. Allows Modes 01, 02, 03, 05, 06, 07, 09, 0A and
  informational `AT`/`ST` commands, plus a make profile's named read-only enhanced reads.
- Port guard tests from the old repo first.

## Done when
Guard tests from the old repo pass, plus: a make profile can't add a mode; port lock stops a second process.
