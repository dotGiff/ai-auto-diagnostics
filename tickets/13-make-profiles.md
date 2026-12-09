id: 13
title: Every make: maker-specific data
release: after 0.1
status: todo
depends_on: 4c

## Scope (owner, 2026-12-08)
- Go make by make and add what each one can give us read-only: Mode 22 values (transmission temp, misfire counts per
  cylinder, and the like), module code reads (ABS, airbag, body), module lists.
- One make profile per make in `src/autodiag/makes/`, the way `ford.py` works; every request passes the guard.
- Start with a survey: which makes, which public sources and their licences (OBDb is CC BY-SA, so not bundled), and
  what can be checked without the car. Then one ticket per make, in order of what people shop for.

## Done when
The survey lists each make with its sources and planned data, and the first make beyond Ford is built.
