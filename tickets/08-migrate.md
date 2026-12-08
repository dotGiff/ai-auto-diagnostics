id: 8
title: autodiag migrate
release: 0.1
status: todo
depends_on: 2

## Scope
- `migrate.py`: `autodiag migrate <old-checkout>` copies `vehicles/*` into the data home (skips existing, never
  deletes), writes `config.toml` from `.car-diag.json` (`voice` carries over, `sync` dropped with a note), prints file
  counts per vehicle before and after, exits non-zero if they differ, never writes to the old checkout. Prints new
  `AUTODIAG_*` names for any old `CAR_DIAG_*` vars set. Idempotent.

## Done when
Migrating a copy of the owner's old checkout gives equal file counts; old checkout unchanged (checksum).
