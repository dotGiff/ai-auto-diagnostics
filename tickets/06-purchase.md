id: 6
title: purchase/
release: 0.1
status: done (2026-12-11; qa passed after fixes)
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

## Built (2026-12-11)
- Commands: `scorecard` (init, fill-obd, set, status, grade, render, sheet, handoff), `compare`, `previsit`,
  `inspection`, `nhtsa`, `brief`. A car is a name under listings/ (then vehicles/) or a folder; `scorecard init
  <name>` creates listings/<name>/.
- Unknown is never none: a scan that stopped before its code read leaves the code checks pending ("Not read: ...")
  or keeps an earlier result with a `scan_note`; the handoff says "none so far; the scan couldn't read N checks"
  instead of "none found". The clear check's `not_judged` is pending, or kept with a note. `fill-obd --scan x.json`
  reads the scan's .json (old code read a .json as an empty .md).
- Reports (render, sheet, handoff) are new files, never replacing one; `--out` writes the exact path.
- Skipped: two `drive_notes` tests in test_inspection.py (drive moves in 0.2). Every brief's skills are `planned`
  until slice 9; test_brief's `test_each_skill_shows_its_briefs` runs once skills/ exists.
- QA round 1 fixes (2026-12-11): a never-scanned car's handoff says "none yet: not scanned yet"; a B grade with no
  scan result reads "Not enough data yet: no scan result" (letter and scoring unchanged); a stopped scan with
  nothing earlier says "Not read" instead of "kept previous result", and never stores "not read (...)" as the VIN;
  a missing --scan/--log, compare with one car or a bad --offer, an unknown check id or step id are clean errors
  (exit 4 or 2); the "< 200" scorecard guard is back in test_clear_check.py.
