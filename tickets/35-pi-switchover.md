---
id: 35
title: Switch the owner's Pi from car-diag to autodiag
release: 0.2
status: todo
depends_on: 34
---
## Why
0.2 slice 4. Moves the owner's Pi off the old repo.

## Steps (owner at the Pi, PM guiding)
1. Install autodiag on the Pi, then `autodiag migrate` from the old checkout there.
2. `autodiag pi install`.
3. Disable the old `car-diag-autodrive.service` (and the old autostart unit). Do not remove them.
4. Reboot; check the new service logs a real drive.

## Rollback
Disable the new units, enable the old ones. Undo window: one week, and several real drives on 0.2.

## Done when
The Pi boots into the new service and logs real drives through the undo window. Then (owner's yes) remove the old
units, and the old repo can be made private and archived.
