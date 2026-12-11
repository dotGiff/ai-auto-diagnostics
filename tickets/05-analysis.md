id: 5
title: analysis/
release: 0.1
status: done (2026-12-11; qa passed after fixes)
depends_on: 2b, 4

## Scope
- `analysis/`: lean, cat, converter gate, misfire, cooling, evap, charging, cold, trend, clear check, fix check,
  maintenance, parts, plus the forward-fill helper used by every window.
- Port with tests; don't rewrite verdict logic.

## Done when
Old analysis tests pass unchanged except imports and paths.

## Notes (from reading the old code, 2026-12-08; dependency header left as planned)
- Old analysis modules import from modules planned for other slices:
  - `scan_data` (planned for `capture/`, slice 4): `cat_check`, `clear_check`, `converter_gate`, `evap_check`,
    `fix_check`, `misfire`, `parts`, `trend`.
  - `scorecard` (purchase, slice 6): `resolve_dir`, `load_log`, `is_cruise`, `is_warm_idle`, `parse_scan`, `PARTIAL`
    from `cat_check`, `cold_check`, `lean_check`, `evap_check`, `trend`, `charging`.
  - `cue` and `obd_tool` (capture, slice 4), lazily: `charging`, `misfire`.
- So as planned, slice 5 either waits on 4 and 6 (and 6 already waits on 5: a cycle), or the shared helpers move to a
  neutral home first (`scan_data` loading to a shared module, `resolve_dir` to `home.py`, log helpers to an analysis
  helper). Decide before starting.

- Exit also: nothing in `analysis/` imports `purchase/` (architect 2026-12-08).
