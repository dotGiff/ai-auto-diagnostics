id: 13
title: Every make: maker-specific data
release: after 0.1
status: in progress
depends_on: 4c

## Scope (owner, 2026-12-08)
- Go make by make and add what each one can give us read-only: Mode 22 values (transmission temp, misfire counts per
  cylinder, and the like), module code reads (ABS, airbag, body), module lists.
- One make profile per make in `src/autodiag/makes/`, the way `ford.py` works; every request passes the guard.
- Start with a survey: which makes, which public sources and their licences (OBDb is CC BY-SA, so not bundled), and
  what can be checked without the car. Then one ticket per make, in order of what people shop for.

## Done when
The survey lists each make with its sources and planned data, and the first make beyond Ford is built.

## Notes
- 2026-12-24: survey done. Core support merged: service 21 reads and 29-bit CAN modules, tested on the fake car only
  (29-bit flow control on a real adapter is unproven). First make: Toyota/Lexus.
- 2026-12-24: Toyota/Lexus profile merged, fake car only. Real cars must still show: `13 B0` / `13 80` with a known
  code, `21 CE/CF/D0` reply lengths on hybrids other than the 2009 Prius, a 2010 to 2020 hybrid, `19 02 0D` and the
  cell sum on an e-TNGA car, ABS and airbag codes on any other car. Known gaps: `module discover` finds no Toyota
  candidates; the 750 gateway group is left out; older hybrid block voltages stay raw (no pack voltage to check
  against); some older hybrids may need flow control the guard refuses, so long replies may not arrive; service 13
  codes can't say pending or failing now; WMI `JTM` also matches the Subaru Solterra.
