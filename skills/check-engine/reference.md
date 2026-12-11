# check-engine reference

Supports `SKILL.md`. Code families and safety stops live in `autodiag triage`; this file keeps the judgment.

## Freeze frame
The scan saves the freeze frame (Mode 02 frame 0) with the code that stored it. Read it for RPM, speed, load,
coolant, trims and loop status at the moment the code set:
- Coolant below 70 °C: a cold-only fault (test A).
- Speed above 40 mph at moderate load: it happens under load (test C).
- Idle at 0 mph: test B. Lean only at idle in the frame points to a leak.
- Loop status: open loop cold, closed loop, open on load or decel, or open or closed "with a fault".

## Tests
**Find the log:** `autodiag log` prints the path it writes. Use that path; don't guess the newest file (an older
one may match first). Total trim = short-term + long-term, per bank.

**B. Warm idle, 2,500, idle** (about 5½ min; engine warm, coolant 85 °C or more, accessories off). Show
`autodiag brief idle-2500` first. Run `autodiag log` with the test name `warm_idle_2500` in the background for
about 330 s. If the first rows show coolant below 85 °C, keep idling and start over. Handshake "foot ready on the
pedal?", then a background `autodiag cue` that waits on that log until 120 s and says PRESS ("hold about 2,500
RPM"), and another at 180 s that says LET GO. Check the RPM in the log during the hold. `autodiag lean` reads the
result and names the pattern (idle vs 2,500 trims and λ per bank, MAF at idle, idle-up and fan cycles).

**C. Cruise** (10+ min, 5+ min steady at 45 to 65 mph). Show `autodiag brief cruise` first. Start `autodiag log`
parked with a test name containing `drive` (so speed and throttle are read every row), e.g. `cruise_drive`, long
enough for the whole drive. A passenger notes the start and end of the steady part, or use the speed column. There
is no live drive watcher yet: read the log after parking. Read: cruise trims and λ, downstream O2 crossings vs
upstream per bank (`autodiag catalyst`), coolant holding steady, volts. Optional, driver's choice and only where
safe and legal: one firm full-throttle pull from about 20 to 50 mph for the MAF check.

**A. Cold start** (after a 6+ h soak): the cold-start skill. It fixes the order (probe, key-on scan, then the
logger, crank only after the first row) and reads the log with `autodiag cold`.

**LH. Leak hunt** (warm idle, one spot per spray): `autodiag leak-hunt` says when the trims drop as you spray. Cue
each spray only after a fan cycle ends (a background `autodiag cue` can wait for that row). A real hit: λ or
short-term trim drops while MAF stays steady. Confirm with a second spray, then rule out drift (lean-vacuum
skill). It needs wideband λ and short-term trim on both banks; other cars use a plain spray log and marks (the
lean-vacuum skill has that path).

**M6. Mode 06 after a drive:** `autodiag scan` once the drive is done. `autodiag misfire` reads the per-cylinder
counts; `autodiag catalyst` the catalyst tests (lower is better); `autodiag trend` shows a test moving toward its
limit. Zeros on a test since a clear mean not run yet, not a pass.

**RAW. Extra read-only values:** the scan already reads and decodes every Mode 01 value the car supports. Use
`autodiag raw` for one you need live, e.g. throttle position while the pedal moves slowly 0 to 100, or MAP key on
vs barometric pressure (they should match). It prints the reply undecoded: request `01xx`, reply `41 xx A B ...`.
Decode by hand:
| PID | What | Decode |
|---|---|---|
| 0x03 | Loop status | 1 open loop cold, 2 closed, 4 open on load or decel, 8 open with a fault, 16 closed with a fault |
| 0x0A | Fuel pressure (gauge) | 3·A kPa (rarely supported) |
| 0x0B | Intake manifold pressure (MAP) | A kPa |
| 0x11 | Throttle position | 100·A/255 % |
| 0x13 or 0x1D | Which O2 sensors exist | bitmap: tells you which of 0x14 to 0x1B is bank 2 sensor 1 |
| 0x14 to 0x1B | Narrowband O2 voltage | A/200 V (upstream on cars without wideband) |
| 0x1F | Run time since start | 256A+B s |
| 0x22 / 0x23 | Fuel rail pressure | 0.079·(256A+B) kPa / 10·(256A+B) kPa |
| 0x2C / 0x2D | EGR commanded / error | 100·A/255 % / 100·A/128 - 100 % |
| 0x33 | Barometric pressure | A kPa |
| 0x46 | Ambient air temperature | A - 40 °C |

## MAF sanity check (rule of thumb, say it's approximate)
Expected airflow (g/s) ≈ VE × displacement (L) × RPM / 120 × MAP (kPa) / (0.287 × IAT (K)).
Use it on the full-throttle pull from test C, where a healthy naturally aspirated engine shows VE ≈ 0.75 to 0.95.
Measured MAF well under that (VE below about 0.65) with normal MAP: the MAF under-reads, or air gets in after it.
Not valid for turbo engines. At idle, the same ratio coming out low supports "air entering after the MAF" (a
vacuum leak) more than a bad MAF.

## Symptoms (no codes)
Check pending codes and near-limit Mode 06 rows first (`autodiag trend`); they often show the fault before the
light comes on.
| Symptom | Path |
|---|---|
| Rough idle, idle hunting | B + M6 misfire counts; then lean-vacuum if trims are lean at idle |
| Stalls at low RPM or coming to a stop | B (purge stuck open = rich at idle); idle control; a vacuum leak |
| Hesitation or stumble under load | C with a firm acceleration; lean at load = fuel or MAF; M6 misfire after the drive |
| Hard start, cold only | A; leaking injector or coolant sensor |
| Hard start, hot only | A after a hot soak (same logger); fuel pressure bleed-down = gauge or shop |
| Poor mpg | C trims (rich?); A coolant (thermostat stuck open?) |
| Temperature gauge climbing | Safety stops (`autodiag triage`); the cooling skill |
| No or weak cabin heat, gauge drops on the highway | The cooling skill (thermostat stuck open vs heater core) |
| No start or no crank | Not OBD-first: battery volts from `autodiag probe`, then the charging skill, then a shop or a parts-store starter and battery test |

## Escalation (what standard OBD can't reach)
- **Maker software** (read its exported report): FORScan (Ford, Mazda, Lincoln), Techstream (Toyota, Lexus), VCDS
  or OBDeleven (VW, Audi), or a bidirectional scan tool for others. For ABS, body, airbag and transmission codes,
  maker live data, relearns and actuator tests. Actuator tests are the owner's to run, never this skill's.
- **Loaner tools** from parts stores: fuel pressure gauge, compression tester, vacuum gauge. Say they need a helper
  or a deposit.
- **Shop:** smoke test (about $100 to 150; intake and evap in one visit), leak-down, scope work, internal
  transmission, timing chain, anything with airbags.
