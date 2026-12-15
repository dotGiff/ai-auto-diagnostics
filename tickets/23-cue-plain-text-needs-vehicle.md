id: 23
title: `autodiag cue "text"` fails without a vehicle
release: 0.1
status: done
depends_on: none

## Scope
Found on a test drive (2026-12-12). `autodiag cue "Scanning now..."` with no `--vehicle` and no default in
config.toml exits 2 with "No vehicle given, and config.toml sets no default vehicle" (`home.py`, about line 159),
so a plain spoken cue is never heard. Only `--when`, `--confirm` and `--stats` read the vehicle folder; plain TEXT
(with `--for`, `--delay`) does not need one.

Resolve the vehicle only when `--when` or `--stats` is given. Check the skills that call `autodiag cue` the same
way.

## Done when
`autodiag cue "hello"` speaks and exits 0 with no vehicle set; `--when` and `--stats` with no vehicle still give
the vehicle error.
