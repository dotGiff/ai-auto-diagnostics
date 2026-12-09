# Scan 2026-12-08_1200
Battery: 13.9V
Protocol: AUTO, ISO 9141-2
VIN: 1FTFW1EF2EF123456
Calibration ID: n/a
CVN: n/a
Stored (confirmed)   PCM: P0133
Pending              PCM: none
Permanent            permanent codes not supported (no ECU answered Mode 0A; cars before about 2010 don't have it)

## Readiness monitors & live snapshot
MIL (check engine light): ON   DTC count: 1
  MISFIRE_MONITORING               complete
  FUEL_SYSTEM_MONITORING           complete
  COMPONENT_MONITORING             complete
  CATALYST_MONITORING              INCOMPLETE
  EVAPORATIVE_SYSTEM_MONITORING    complete
  OXYGEN_SENSOR_MONITORING         INCOMPLETE
  OXYGEN_SENSOR_HEATER_MONITORING  complete
  Distance Traveled with MIL on    256.0 kilometer
  Engine Coolant Temperature       0 degree_Celsius
  Engine RPM                       750.0 revolutions_per_minute
  Short Term Fuel Trim - Bank 1    0.78125 percent
  Long Term Fuel Trim - Bank 1     -1.5625 percent
  Intake Manifold Pressure         100 kilopascal
  Fuel System Status               ('Open loop due to system failure', '')

## Freeze frame (mode 02)
  Freeze-frame DTC: ('P0133', 'O2 Sensor Circuit Slow OBDResponse')
  RPM                  750.0 revolutions_per_minute
  COOLANT_TEMP         0 degree_Celsius

## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros

## Raw DTC replies
  03: ['48 6B 10 43 01 33 00 00 00 00 3A']
  07: ['48 6B 10 47 00 00 00 00 00 00 0A']
  0A: ['NO DATA']
