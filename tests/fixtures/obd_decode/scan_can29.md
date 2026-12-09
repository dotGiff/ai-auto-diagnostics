# Scan 2026-12-08_1200
Battery: 12.5V
Protocol: AUTO, ISO 15765-4 (CAN 29/500)
VIN: 1FTFW1EF2EF123456
Calibration ID: n/a
CVN: n/a
Stored (confirmed)   PCM: none; TCM: none
Pending              PCM: none; TCM: none
Permanent            PCM: none; TCM: none

## Readiness monitors & live snapshot
MIL (check engine light): off   DTC count: 0
  MISFIRE_MONITORING               complete
  FUEL_SYSTEM_MONITORING           complete
  COMPONENT_MONITORING             complete
  CATALYST_MONITORING              complete
  OXYGEN_SENSOR_MONITORING         complete
  OXYGEN_SENSOR_HEATER_MONITORING  complete
  Distance traveled since codes cleared 4660.0 kilometer
  Distance Traveled with MIL on    0.0 kilometer
  Engine Coolant Temperature       83 degree_Celsius
  Engine RPM                       800.0 revolutions_per_minute
  Air Flow Rate (MAF)              5.0 gps
  Control module voltage           12.192 volt

## Freeze frame (mode 02)
  Freeze-frame DTC: ('U0100', 'Lost Communication With ECM/PCM A')
  RPM                  800.0 revolutions_per_minute

## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros
  O2 Sensor Monitor Bank 1 - Sensor 1    Rich to lean sensor threshold volt val=449.692 millivolt min=0.0 millivolt max=7995.2699999999995 millivolt [MID 01 TID 01]
  Catalyst Monitor Bank 1                Unknown                            val=5.0 count min=0.0 count max=10.0 count [MID 21 TID 80]
  Catalyst Monitor Bank 1                Unknown                            val=0.0 count min=0.0 count max=0.0 count [MID 21 TID 81]   (not run)

## Raw DTC replies
  03: ['18 DA F1 10 02 43 00', '18 DA F1 18 02 43 00']
  07: ['18 DA F1 10 02 47 00', '18 DA F1 18 02 47 00']
  0A: ['18 DA F1 10 02 4A 00', '18 DA F1 18 02 4A 00']
