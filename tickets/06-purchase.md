id: 6
title: purchase/
release: 0.1
status: todo
depends_on: 4, 4c, 5

## Scope
- `purchase/`: scorecard, previsit, inspection, compare, handoff, offer sheet, nhtsa, brief.
- Port from the old repo's latest `main` at the time of the slice (most active code).
- Old scorecard imports `clear_check`, `scan_data` and (through inspection) `photo`.

## Done when
Old purchase tests pass.

- From slice 5 (2026-12-11): two old scorecard tests were left out of the analysis port because they test
  `scorecard`: `test_clear_check.py::ScorecardHiddenHistory` (the "< 200" hidden-history line) and
  `test_evap_check.py::ScorecardEvapCheck`. Port them with the scorecard.
