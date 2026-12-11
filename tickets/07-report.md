id: 7
title: autodiag report (car file)
release: 0.1
status: done (2026-12-11; qa passed after fixes)
depends_on: 5, 6

## Scope
- `report.py`: `autodiag report <vehicle>` rewrites `reports/car-file.md`: status line, open codes, last scan, open
  repair-log items, Mode 06 and trend summaries, last purchase grade. Assembled from existing results; no new
  verdicts. Idempotent.

## Done when
Demo car report matches a checked-in expected file.
