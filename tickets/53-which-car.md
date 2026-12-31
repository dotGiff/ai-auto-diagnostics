---
id: 53
title: "Work out which car is plugged in"
release: next
status: done, not tried on a real car
depends_on: none
---
## Why
Owner's rule (2026-12-30): autodiag never assumes which car it is connected to. It finds out from the VIN, or it asks.
On a real Pi the key-on watcher, set up for one car, logged a different one into the first car's folder. `scan` and
`module` check the VIN; `log`, `drive` and the watcher don't. This ticket builds the answer; ticket 54 makes every
command use it.

## Scope
1. One function that, given an open adapter and the data home, reads the VIN and says which saved car it is:
   - a match: the folder (under `vehicles/` or `listings/`) and how it was matched;
   - a VIN no saved car has;
   - no VIN: the car didn't give one, or gave a garbled one (garbled is "no VIN", never another car);
   - more than one car fits: all of them, unless the only two are an owned car and its own listing (the owned one wins).
2. Reads the VIN with Mode 09, else the GM Class 2 blocks. The Class 2 read must not depend on the make in a folder's
   profile.md, because the folder isn't known yet: on protocol 2 it is tried with the GM Class 2 profile. The adapter is
   put back as it was, and the result says whether that was confirmed. Everything goes through the guard; nothing new
   is allowed through it.
3. Saved cars are known by any of: profile.md's VIN ending, scorecard.json's `vehicle.vin`, the newest scan with a VIN.
   Whole VINs are compared when both sides have one, else the last 6. A folder whose own sources disagree is reported
   as such, not matched.
4. `vin_check.check` uses the same sources, so `scan` and `module` also check a car whose VIN is only in its scorecard
   or scans.
5. `autodiag car which`: reads the car and says which saved car it is, with `--json`. Read-only, saves nothing. With no
   match it names the command that adds the car.
6. A full VIN is never printed, logged or put in an error: last 6 only.

## Not in this ticket
Changing which folder `log`, `drive`, the watcher, the Pi setup or the gauge server use (ticket 54).

## Done when
- Fake-car tests cover each answer in 1 on CAN and on J1850 VPW, Mode 09 refused, a garbled reply, an adapter that goes
  away mid-read, an owned car with its own listing, and a folder whose sources disagree.
- `car which` has text and `--json` goldens for a match, no match, no VIN and more than one.
- The guard tests are unchanged and pass.
