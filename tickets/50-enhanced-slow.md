---
id: 50
title: "`log --enhanced` is about 20 times slower than a plain log"
release: next
status: built 2026-12-30 on a fake adapter; needs the real-car check below
depends_on: none
---
## Why
On a CAN 11-bit car with an OBDLink adapter a plain log writes a row every 0.55 s and an enhanced one every 10 s
(3.6 s on earlier versions). After each batch `ModuleLink.restore(headers_on=True)` sends ATCRA, ATTP, ATSH 7DF and
ATH1. All answer OK, but later replies are mixed with unrelated frames from the bus, the prompt isn't seen within the
2 s wait, and each request takes 2 to 4 s.

## Scope
1. Between batches the logger gets back a receive filter that passes only the engine computers' replies, so generic
   reads run at their usual speed. 11-bit CAN first; check whether 29-bit CAN has the same problem.
2. Every command still goes through the guard's allow-list; the adapter is left as before when the run ends.

## Done when
- A fake adapter that leaks bus frames when its filter is open reproduces the slow rows before the fix and not after.
- Replies from every engine computer that answered before a batch are still received after it.
- On a real car: an enhanced log's rows without a batch take about as long as a plain log's. Needs the car.
