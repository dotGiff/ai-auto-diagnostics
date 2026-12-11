id: 4d
title: Save what a scan read when it stops early
release: 0.1
status: done (qa passed 2026-12-11)
depends_on: 4c

## Scope (qa 2026-12-08; owner: "I don't want to miss any information")
- Ctrl-C or a dropped adapter during readiness, PIDs, freeze frame, Mode 06 or the Mode 09 VIN/CAL/CVN read saves
  no scan files today. Save a partial scan (md and json) at any stop, with every unread section in `not_read` and
  "not read" lines, never "none" or "not supported". Exit 130 and port release unchanged.
- Model year: position 7 cycle rule only for cars and light trucks (VIN position 3 / WMI); others fall back.

## Done when
A stop at every request in a scan on the fake adapter leaves a scan file holding everything read up to then.
