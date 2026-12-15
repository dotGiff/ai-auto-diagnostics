id: 15
title: Remove the owner's car year, make and model from tracked files
release: 0.1 (before public)
status: done (2026-12-14, merged locally after qa and a fix round; history rewrite is the owner's call)
depends_on: none

## Scope
- About 63 tracked files mention the owner's own car model (example_argv values, docstrings, an `examples/` path in `maintenance.py`). Replace with synthetic values.
- A path naming the car and a report date is still in git history (slice 6 commit). Only a history rewrite removes it: Scott's call before the repo goes public.
- The personal-data check covers VINs, emails, lat/long and photo GPS only. Decide a rule for car details. A block list cannot live in a public repo without naming the car: options are a gitignored local list or a CI secret.
- Check `tests/fixtures/report/demo-car` for the same.

## Done when
No tracked file names the owner's car; the check has a rule or Scott has chosen not to add one.
