---
id: 25
title: Scorecard report says what good looks like, names cylinders and monitors, and folds detail away
release: 0.1
status: done (2026-12-12, merged locally as 2f5a468 after qa and a fix round)
depends_on: none
---
## Scope
Family feedback on the purchase report (`scorecard render`, `templates/purchase-report.html`), 2026-12-12:
- "Fuel trims at cruise +8.0% / +8.9%": nobody can tell if that is good or bad.
- Misfires "0 / 0 / 0 / 0 / 0 / 0": which number is which cylinder?
- "Readiness monitors complete 7/7": what are the monitors? The numbers mean nothing.
- More detail is welcome, but folded away: click a row to see it.

## What to build
1. **A good range on every check that shows a number.** Each such check gets a `range` field in
   `scorecard.json` (plain text, like "Good: within ±10%. Worth a look: 10 to 15%. Bad: over 15%") and the report
   shows it next to the value. The range text is built from the same thresholds that set pass, warn and fail
   (`band()` and the inline limits in `apply_scan`/`apply_log`), from one place, so the words and the grade can
   never disagree. Checks covered at least: idle and cruise fuel trims, air-fuel ratio at cruise, cam timing,
   misfires, readiness, cooling, charging, under load, both catalysts (show the car's test value against its
   limit), codes not cleared. Checks with no number (inspection items) get none.
2. **Labelled readings.** Misfires: "Cyl 1: 0, Cyl 2: 0 ..." with misfiring cylinders marked. Fuel trims: which
   number is bank 1 and bank 2, and that bank 1 is the side with cylinder 1. Keep the short value line short;
   the labelled list goes in the detail.
3. **Readiness spelled out.** Keep the per-monitor list in the check (structured, not only the count). The
   detail lists each monitor by a plain name with complete or not yet, one line on what it tests, and one line on
   why it matters to a buyer (monitors reset when codes are cleared; incomplete ones can hide a problem; evap
   often stays incomplete and is normal).
4. **Expandable rows.** Every check row in the report (passes, flags, still to check) keeps its one-line view and
   opens on click (plain `<details>`, no script needed to read it, works on a phone) to show: what this check
   is, in one or two plain sentences; the good range; the labelled readings; where the reading came from (scan
   or drive, and its date). Collapsed by default. Print shows everything opened.
5. The text of these explanations lives in code (one table keyed by check id), not in the template, so the
   phone sheet and the mechanic handoff can use it later. Sheet and handoff layout are out of scope.

## Rules
- Plain words for a family member, no jargon without a gloss (writing rules: no em or en dashes).
- Unknown is never good: a check with no reading shows no range verdict, only "not read yet".
- The rendered page still shows only the last 6 VIN characters (`vin_safe_copy`).
- No charts (0.1 non-goal). No new dependencies.
- Old `scorecard.json` files without the new fields still render (fields fill in on the next `fill-obd`;
  the report falls back to today's row).
- Tickets 21 and 22 (branch tickets-21-24, not yet built) touch `purchase/scorecard.py` too; keep changes to
  that file narrow.

## Done when
- Rendering the kestrel and demo-car fixtures shows a range on every numeric check, labelled cylinders, named
  monitors, and every row expands. Tests check the JSON fields and the HTML (a `<details>` per check row, the
  range text present, cylinder labels present).
- A test proves each range text matches its threshold (change a threshold and the test for its text fails).
- Full pytest via heavy, ruff, personal-data `--history`, harness words, docs_gen `--check` all pass.
