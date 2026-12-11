# cooling reference

Supports `SKILL.md`. The sensor, warm-up, plateau, fan and under-load thresholds live in `autodiag cooling`, and
it judges the warm-up curve the same way `autodiag cold` does. OBD can't see the fan, the thermostat position or
the coolant level: they're inferred from the coolant curve and airflow.

## Patterns
| Data | Points to |
|---|---|
| Slow warm-up, levels in the 60s or 70s °C, drops at cruise, P0128, weak heat on the highway | Thermostat stuck open |
| Warms fine, holds the 90s °C at speed, climbs past 105 °C parked with no fall | Fan (fuse, relay, connector, motor) |
| Fine parked, hot climbing a hill or at highway speed | Low coolant, radiator clogged inside, water pump, (rarely) head gasket |
| Hot everywhere, fast, no plateau | Low coolant or an air pocket, thermostat stuck shut, head gasket |
| Coolant reads colder than the air after a soak, or −40 °C, or jumps | Coolant sensor or its wiring (P0116/P0117/P0118), not the cooling system |
| Normal coolant curve, no cabin heat | Heater core flow (air, clog), blend door: not the thermostat |
| OBD normal, dash gauge high or low | Gauge, its own sender, or the cluster. Many dash gauges sit mid-scale across a wide range on purpose; OBD is the truer number |
- Small swings below 100 °C (93 to 91 and back) are the thermostat hunting, not the fan.
- Parked peaks of 105 to 110 °C while the fan cycles are normal on engines whose fan switches at 105 to 108 °C.
- Sun on the car or a hot afternoon can make intake air read high after a soak: that's why the soak hours and the
  outside temperature matter for a sensor verdict.

## Reference case: a healthy V6 on a test drive
The engine was already running at the first row, so there was no soak check. The coolant reading moved smoothly
(sensor plausible); 71 to 85 °C in 2 min, then held 96 to 102 °C (thermostat ok); only about 80 s parked warm, so
the fan wasn't judged (the full test ends with 10 min parked); 95 to 102 °C at speed, peak 103 °C. Normal.
No real faulty car has been logged yet: the test fixtures for stuck-open, dead-fan and bad-sensor cases are
synthetic.
