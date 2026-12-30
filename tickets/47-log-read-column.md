---
id: 47
title: The drive log marks which values were really read in each row
release: next
status: built 2026-12-30 on made-up cars; not tried on a real car or the Pi
depends_on: 45
---
## Why
A phone app will show live gauges by following the drive log (`autodiag serve`, a later ticket). Slower values are
read every few rows and copied into the rows between, and the log doesn't say which are copies. If the car stops
answering, old numbers keep looking new.

## Scope
1. The logger writes one more column, `read`, last in the CSV: `x` and a hex number, one bit per column after `wall`
   (bit 0 is the first). A bit is set when that column's value was really read from the car for that row. Example:
   `x1f3c`. The `x` keeps it from parsing as a reading. A row where nothing was read is `x0`.
2. It covers every way a value is carried: values read every 4th row, values read in turns, and `--enhanced`.
   The adapter's own voltage reading counts only on rows that took it. A value the car didn't answer is not marked.
3. No reader changes its results. Logs without the column still read everywhere.
4. `docs/data-format.md` describes the column. The data format stays at version 1: this only adds.

## Done when
- Tests cover each kind of carried value, a car that stops answering, and an `--enhanced` log, on made-up cars.
- Every command that reads a log gives the same result with and without the column, proved by a test.
- `read` is never treated as a sensor: not graphed, listed, averaged or offered as a column to look at.
- Rows per second and the requests sent to the car are unchanged.
