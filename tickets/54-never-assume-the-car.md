---
id: 54
title: "Never assume the car: file by VIN, or ask"
release: next
status: waiting on the design (architect)
depends_on: 53
---
## Why
Ticket 53's rule, applied everywhere: the car is found by its VIN or the user is asked. A default car in a setting is
not an answer.

## Scope (to be settled with architect)
1. `log`, `drive start`, the key-on watcher and every command that reads the car find out which car it is first.
2. When the VIN doesn't settle it, logging still starts and nothing is lost: the log is kept apart from every car until
   the user says which car it was, then it moves there.
3. The user is asked: in the terminal, by the Pi's agent session, and through the gauge server's `message`.
4. The Pi is set up without naming a car. The gauge server gives `car: null` until the car is known.

## Done when
- A drive on a car the Pi has never seen, and on one that gives no VIN, is never filed under another car.
- A drive on a known car needs no question and no setting.
