# cold-start reference

Supports `SKILL.md`. The soak, crank, flare, closed-loop, warm-up and trim thresholds live in `autodiag cold`.

## Why the order is fixed
| Step | Owns the adapter | Why here |
|---|---|---|
| `autodiag ports` | nobody (never opens it) | Is the adapter there? |
| `autodiag probe` | briefly | Resting battery volts, before the key-on load |
| `autodiag scan` (key on, engine off) | about 30 to 60 s, then exits | VIN, codes, readiness, coolant at key-on. **Must finish before the logger starts**: one process owns the port, and a scan with the engine running loses the "before" picture |
| `autodiag log` (cold start, waits for the car, speaks the cue) | until it ends or is stopped | Key already on, so it connects in seconds and logs a few RPM-0 rows first: the soak check and resting volts. The cue fires on the first saved row |
| `autodiag cue` waiting on the log, `autodiag cold` | nobody (read the file) | Safe while the logger runs |
| Re-scan | after the logger stops | Mode 06 misfire counts, new pending codes |
Rejected order: logger first, scan after the start. It saves a minute but loses the pre-start codes and readiness
(and, on a purchase, the cleared-code check), and the owner is tempted to crank during the scan. If the owner won't
wait for the scan, start the logger anyway and scan after it stops; say what was lost.
Not measurable from a cold-start log: the cranking-voltage dip (volts come about every 2 s; the charging skill
reads volts fast enough) and individual misfires (Mode 06 after).

## Observations (first seconds, by handshake)
| Owner reports | Reading | Action / purchase check |
|---|---|---|
| Brief rattle that stops in 1 to 2 s | Timing-chain tensioner or cam phaser bleeding down overnight. Common; worth noting | Owned: note it, check oil level and change interval. Purchase: warn |
| Rattle or knock that doesn't fade, or grows with RPM | Mechanical (chain, rod, lifter) | Engine off. Shop. Purchase: fail |
| Thin white vapour that clears in a minute or two, cold or damp day | Condensation, normal | None |
| Thick white smoke that smells sweet and doesn't clear | Coolant burning (head gasket) | Engine off. Check the oil for milkiness (cold only, never open a hot cap). Purchase: fail |
| Blue or grey smoke at startup that clears | Oil past valve stem seals | Note; recheck after a drive. Purchase: fail |
| Black smoke | Rich: leaking injector, fuel pressure | `autodiag cold` λ and trims, then check-engine |
| Long crank (over about 3 s) then catches | Fuel pressure bleed-down, weak battery or starter | Check resting volts; repeat on the next soak; pressure gauge or shop |
| Shaking, rough idle, flashing light | Cold misfire | Engine off if flashing. Re-scan, then the misfire skill |
| Squeal for a few seconds | Belt slipping (cold, wet or worn) | Note; look at the belt later, engine off |
| Oil-pressure light on past 2 to 3 s | Low oil or pressure | Engine off now. Check the level |

## Reading (after `autodiag cold` and the re-scan)
| Data | Points to | Next |
|---|---|---|
| Lean cold AND at warm idle, normal at 2,500 | Vacuum leak | lean-vacuum (test B, then the spray test) |
| Lean cold and warm, also at 2,500 or cruise | Fuel delivery or MAF under-reading | lean-vacuum (fuel or MAF), check-engine §MAF; fuel pressure by gauge or shop |
| Lean only cold, normal warm | A leak that seals when warm (intake gasket, PCV grommet, cracked hose), or cold fuelling | Repeat on the next soak; then a leak hunt on a cold engine (short bursts, away from the exhaust) |
| One bank leaner | That bank: runner or gasket, injector, exhaust leak ahead of its upstream sensor | lean-vacuum, test B, then the spray test on that side |
| Rich cold | Leaking injector, coolant sensor reading cold, purge stuck open | Coolant vs intake air at key-on (sensor sane?); purge; evap-leak if purge is wrong |
| Coolant levels in the 70s °C, or drops at cruise | Thermostat stuck open | The cooling skill: confirm on a 10+ min drive, then the part |
| Coolant still rising at the end | Too short to judge | Longer idle, or a short drive |
| Closed loop late or never | O2 heater, coolant sensor | Re-scan codes; Mode 06 O2 heater rows |
| P0316 / P030x after the start | Cold misfire | The misfire skill |
| Engine already running at row 1 | Start missed | Redo after the next soak |

## Thermostat check by driving (optional, owner's choice)
An idle warm-up can take 15 to 20 min on a cold day. After the 3-minute read, the owner may drive instead: stop the
cold-start logger, then start a drive log (check-engine test C). A healthy thermostat holds 85 to 95 °C at cruise; a
stuck-open one falls back into the 70s °C at a steady 45 to 65 mph.

## Worked lesson: a missed start
The logger was started by hand after a broken wait loop, so row 1 already had the engine running: about 870 RPM,
coolant 47 °C vs intake air 20 °C, short-term trim already moving (closed loop). `autodiag cold` said START NOT
CAPTURED, coolant still warming (thermostat not judged), cold idle lean on both banks with λ still near 1.00, and
with a warm-idle log alongside: lean cold and warm, which fit the known intake leaks. Charging 14.5 V, normal.
Built into the commands since: the logger waits for the car, the cue comes from the first saved row, and the scan
comes first.
