---
id: 58
title: "Which car: small leftovers from the trials"
release: later
status: open
depends_on: 56
---
## Scope
Found on made-up cars in the last trial of tickets 53 to 57 (2026-12-31, commit 0b25d5a). No command acted on a car the
user didn't confirm. In order of weight:
1. `clear`: the adapter moves to another car during the scan it takes first, after that scan's VIN read. The clear stops
   as it should, but the scan stays under the first car with the second car's codes. `_hold` in `commands/clear.py` only
   takes a scan out when it read no VIN. The message should at least say that its codes may be another car's.
2. A kill or disk error partway through `_hold` can split a scan: the .json stays with the car, the .md waits in
   `unfiled/`. Or it leaves an extra copy or an `.autodiag-part` file there.
3. A car whose VIN is on file nowhere, with VIN reads that fail and then work: the same question can come back after it
   was answered. An answer given for a VIN should still count when that VIN comes back.

## Done when
- A test shows each one failing first, then passing, and nothing new stops or asks when the right car is plugged in.
