---
id: 55
title: "Every drive starts unfiled and is filed by its VIN, or the user is asked"
release: next
status: done, not tried on a real car or a Pi
depends_on: 53, 54
---
## Why
The part that stops a drive landing under the wrong car.

## Scope (design decisions D1 to D4)
1. The logger reads the VIN before the first row, for at most 5 s, then logs anyway. One more try after 60 s. If the
   car stops answering for 10 s and then answers, the VIN is read again; a different VIN ends the log.
2. Every drive is written to `unfiled/<drive>/` and filed under its car when it ends. A running log never moves.
   Filing survives a power cut at any step and never replaces a file.
3. The car is decided by the table in D3. A typed `--vehicle` is an answer; a setting is not. A drive is never refused.
4. `autodiag car file` lists what is waiting, files it, and moves a drive that is under the wrong car (`--from`).

## Done when
- Each row of D3's table is a fake-car test on CAN and on J1850 VPW.
- Two cars in one evening give two drives, each under its own car, also with the adapter moved during a log.
- An adapter that never answers the VIN request still gives a first row at most 5 s later.
- The time from start to first row is measured on a CAN car and on a GM Class 2 truck. Needs real cars.
