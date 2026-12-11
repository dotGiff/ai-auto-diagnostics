id: 16
title: Partial module answers must not read as "codes not read"
release: 0.1
status: todo
depends_on: none

## Scope
When the engine module answers Mode 03/07 and another module does not, `triage` says "Codes not read: stored, pending", `report` writes "stored not read, pending not read" in the car-file status line, and `clear-check` calls them unreadable, while the scan and scorecard show the stored codes. Make the readers agree: codes read from the modules that answered are shown, and the modules that did not answer are named as not read.

## Done when
Same fixture (engine answers, second module silent) gives consistent output in scan, triage, clear-check, report and scorecard; unknown is still never "none".
