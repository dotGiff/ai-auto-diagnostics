---
id: 56
title: "Every command that reads a car finds out which one"
release: next
status: done, not tried on a real car
depends_on: 53, 55
---
## Scope
The design's table "Every command that reads a car". `[defaults] vehicle` and AUTODIAG_VEHICLE are used only by
commands that read saved files, and those say which car they used. `module` picks the make profile after the VIN.

## Done when
- With the setting naming car A and car B plugged in, no file under car A changes, for every command in the table.
