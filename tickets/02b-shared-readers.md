id: 2b
title: Shared readers (breaks the 5/6 cycle)
release: 0.1
status: done (qa passed 2026-12-08)
depends_on: 2, 4

## Scope (architect 2026-12-08: move only, no logic change)
- `resolve_dir` into `home.py` (vehicle lookup).
- `load_log`, `is_warm_idle`, `is_cruise`, `parse_scan`, `PARTIAL` into top-level `autodiag/readers.py`
  (next to `scan_data.py` and `cue.py`; not `autodiag/data/`, which holds package data files).
- Port each with its old tests from read-only `~/personal/car-diag`.

## Done when
Their old tests pass from the new homes; nothing outside them redefines the helpers.
