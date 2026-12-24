---
id: 44
title: Connect reliably to GM Class 2 (J1850 VPW) trucks
release: next
status: built 2026-12-24 on the fake truck; 10 connections in a row on a real truck still to do
depends_on: none
---
## Why
On a real GMT800 truck (2026-12-24, 0.4.0, OBDLink EX, ELM327 v1.4b / STN2232 v5.10.3) most commands could not
connect. Every session opens with `ATSP0` (automatic search), and the search missed the truck 7 times in 9. This
blocks every other read on these trucks, so fix it first.

## Evidence
| Session | Setup | Result |
| --- | --- | --- |
| `module discover` | automatic | connected, `ATDPN` `A2` |
| `scan --modules` (3 runs) | automatic | failed each time, exit 3 after about 7 s |
| `raw 0100 ATDPN`, engine off | automatic | failed, `ATDPN` `A0` |
| `module discover --sweep` | automatic | failed, exit 3 after 11 s |
| `raw 0100 ATDPN` (3 runs), engine idling | automatic | failed, connected (`A2`), failed |
| 11 sessions: `raw`, `scan`, `discover`, `module read`, `log` | `ATSP2` | all connected, including a long log |

- A failure reads `0100` -> `SEARCHING...`, `UNABLE TO CONNECT`. A success is a normal `41 00` reply.
- Key position is ruled out: `ATSP2` + `0100` answered seconds before a failed `scan`. Waking the bus first did not
  help. The search failed with the engine off and with it idling.
- **Not known:** why the search misses it, or whether other adapters or trucks do the same.

## Where
- `src/autodiag/adapter/session.py`: `INIT_CMDS` ends in `ATSP0`; `open_adapter`, `start_session`, the clear permit.
- Other places that send the first `0100` themselves: `capture/scan.py`, `capture/discover.py`,
  `capture/class2_probe.py` (`_start`), `capture/module_read.py`, `capture/log.py` (three), `capture/leak_hunt.py`,
  `capture/charging_log.py`, `capture/cat_temp.py`, `commands/raw.py`, `commands/active_test.py`, `drive/auto.py`.

## Scope
1. One shared "connect" step that all of those use, so the fix can't be missed in one of them.
2. When the automatic search says `UNABLE TO CONNECT`, try protocol 2 once, then `0100` again. If that fails too, put
   automatic search back and report it. `ATSP2` is what worked on the truck. `ATTP2` (not saved as the adapter's
   default) and `ATSPA2` (start at 2, then search) are allowed by the guard's pattern but have not been tried.
3. Remember the protocol that worked in the car's folder and try it first next time. A wrong or old value must fall
   back to the search, never lock a car out.
4. The error must not say only "turn the ignition to ON". Say which protocols were tried, and that key position,
   adapter seating or the search may be the cause.
5. `drive start` runs the logger as a child process, and `log` reconnects by itself: both must get the fix.
6. `drive auto` sends `0100` with the key off under an hourly cap. Count the extra try, and keep a key-off check short.

## Rules
Read only; the guard stays as it is. CAN cars connect as before, with no extra request when the search works.
Fixtures are made up, never a real car's data.

## Done when
- A fake J1850 car whose automatic search always fails connects in `scan`, `scan --modules`, `module discover`,
  `module read`, `log`, `drive start` and `raw`; one whose search works sends no extra request.
- Key off still ends in a clear error, exit 3, without a long extra wait.
- A stale remembered protocol falls back to the search.
- On a real GMT800 truck, `scan --modules` connects 10 times out of 10.
