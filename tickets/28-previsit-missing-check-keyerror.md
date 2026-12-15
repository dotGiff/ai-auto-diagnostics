---
id: 28
title: previsit answer and scorecard commands crash on a scorecard missing a check or a field
release: 0.1
status: done (2026-12-14, on branch slice-28-21-22-24)
depends_on: 26
---
## Scope
Found by QA on ticket 26 (2026-12-14), also on main 63e35a0.
- **Medium:** `previsit answer` indexes the check map directly (`purchase/previsit.py` lines 161, 366, 446, 471,
  556). On a copy of `examples/demo-car` (5 checks), `autodiag previsit answer <copy> --from seller --quote q` plus
  any of these exits 1 with "Unexpected KeyError": `--accidents major` (`body_accident`), `--cleared never` and
  `--cleared-days 3` (`codes_not_cleared`), `--odometer-ok no` (`mileage_consistent`), `--title salvage` once
  `title_clean` is removed.
- **Low:** a scorecard with no `checks` key crashes `scorecard fill-obd` (`cmd_fill_obd` reads `sc["checks"]`).
- **Low:** a custom check without `severity` crashes `grade`, `status`, `render`, `sheet` and `handoff`.

Use ticket 26's approach (`FillChecks` in `purchase/scorecard.py`: add a missing standard check the way `init` makes
it) where a command records a result; read-only lookups use `.get`. Verdict logic unchanged.

## Done when
- Each repro above exits 0 (or refuses with an error that names the fix, for a hand-broken file), with a test each.
- `previsit`, `inspection` and `compare` run on a trimmed scorecard (the demo car) without a KeyError, with a test.
- Full pytest via heavy, ruff, personal-data `--history`, harness words, docs_gen `--check` pass.

## Parked (not in scope)
- fill-obd auto-picks only `scans/scan_*.md`; a folder holding a `.json` scan alone (the shipped
  `examples/demo-car`) gets `scan: none` with no hint. `go` and `makes` pick `.json`, `report.py` and `evap_check`
  pick `.md`.
