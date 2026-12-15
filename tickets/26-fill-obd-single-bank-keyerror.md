---
id: 26
title: fill-obd crashes with KeyError 'catalyst_b2' on a scorecard without that check
release: 0.1
status: done (2026-12-14, merged locally after qa)
depends_on: none
---
## Scope
Found by QA on ticket 25 (2026-12-12), and it happens on main too. `scorecard fill-obd` on
`examples/demo-car` or `tests/fixtures/report/demo-car` exits 1 with "Unexpected KeyError: 'catalyst_b2'".
Those scorecards hold only 5 checks, and the single-bank branch of `apply_scan` in `purchase/scorecard.py`
(the catalyst loop, `C[f"catalyst_b{b}"]`) assumes every standard check exists.

## Done when
- fill-obd on a scorecard missing any standard check adds the check (`new_check`) or skips it; it never crashes.
- A test runs fill-obd on both demo-car fixtures.
- Full pytest via heavy, ruff, personal-data `--history`, harness words, docs_gen `--check` pass.
