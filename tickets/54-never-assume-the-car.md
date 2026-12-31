---
id: 54
title: "The watcher, the running drive and the protocol hint belong to the adapter, not a car"
release: next
status: done, not tried on a real car or a Pi
depends_on: none
---
## Why
Owner's rule (2026-12-30): autodiag never assumes which car it is connected to. It finds out from the VIN, or it asks.
Tickets 53 to 57 build that. This one takes the car out of everything autodiag needs before the car can be known.
**Not released without ticket 55**: alone, the watcher would have no car and nowhere to put a drive.

## Scope (design decision D5 and "How existing data homes carry over")
1. The running drive's state, the watcher's memory and its log move from a car's `logs/` to the data home. So does the
   protocol hint (`.protocol.json`), one for the adapter: the last protocol that worked when the search didn't.
2. `autodiag drive auto run` and `pi install` take no car. A `--vehicle` still passed by an installed service is
   accepted, ignored and mentioned once in the watcher's log. `pi status` names no car.
3. The watcher forgets the last car (CAN note, voltages, charger levels, "wait for engine off") when the adapter stops
   answering or loses the car's power. It keeps the hourly limits on requests.
4. Carry-over: a drive running during the update is found in its car's folder and works until it ends. Only the
   watcher's record of missed drives is copied. Old `protocol.json` files are left alone and never read. Nothing is deleted.
5. The data format stays 1. docs/data-format.md says what counts as a change that bumps it: where a file about a car is
   or its shape, not what autodiag needs while it runs.
6. Until ticket 55, a drive the watcher starts still needs somewhere to go: one clearly named function decides the
   folder, and ticket 55 replaces it.

## Done when
- A data home from 0.6.0 with a drive running, and one without, both work after the update with no command.
- Car A, adapter moved, car B already running: the watcher starts a drive on B (fake cars).
- An old service file with `--vehicle` naming car A does not make the watcher treat the car as A.
