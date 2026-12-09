# Scan 2026-12-08_1200
Battery: 12.6V
Protocol: AUTO, ISO 15765-4 (CAN 11/500)
VIN: 1FTFW1EF2EF123456
Calibration ID: PCM: TESTCAL-PCM-0001
CVN: PCM: 1A2B3C4D
Stored (confirmed)   PCM: P0420; TCM: P0700
Pending              PCM: none; TCM: none
Permanent            PCM: P0420; TCM: none

## Readiness monitors & live snapshot
MIL (check engine light): ON   DTC count: 3
  MISFIRE_MONITORING               complete
  FUEL_SYSTEM_MONITORING           INCOMPLETE
  COMPONENT_MONITORING             complete
  CATALYST_MONITORING              complete
  EVAPORATIVE_SYSTEM_MONITORING    INCOMPLETE
  OXYGEN_SENSOR_MONITORING         complete
  OXYGEN_SENSOR_HEATER_MONITORING  complete
  EGR_VVT_SYSTEM_MONITORING        INCOMPLETE
  Distance traveled since codes cleared 312.0 kilometer
  Number of warm-ups since codes cleared 14.0 count
  Time since trouble codes cleared 420.0 minute
  Time run with MIL on             10.0 minute
  Distance Traveled with MIL on    40.0 kilometer
  Engine Coolant Temperature       21 degree_Celsius
  Engine RPM                       674.5 revolutions_per_minute
  Short Term Fuel Trim - Bank 1    -100.0 percent
  Long Term Fuel Trim - Bank 1     99.21875 percent
  Short Term Fuel Trim - Bank 2    0.0 percent
  Long Term Fuel Trim - Bank 2     -0.78125 percent
  Intake Manifold Pressure         29 kilopascal
  Air Flow Rate (MAF)              0.07 gps
  Fuel System Status               ('Closed loop, using oxygen sensor feedback to determine fuel mix', 'Open loop due to engine load OR fuel cut due to deceleration')
  Control module voltage           14.476 volt

## Freeze frame (mode 02)
  Freeze-frame DTC: ('P0420', 'Catalyst System Efficiency Below Threshold')
  RPM                  1800.0 revolutions_per_minute
  SPEED                0.0 kilometer_per_hour
  COOLANT_TEMP         50 degree_Celsius
  SHORT_FUEL_TRIM_1    3.90625 percent
  LONG_FUEL_TRIM_1     -3.90625 percent
  INTAKE_PRESSURE      33 kilopascal
  FUEL_STATUS          ('Open loop due to insufficient engine temperature', '')

## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros
  O2 Sensor Monitor Bank 1 - Sensor 1    Rich to lean sensor threshold volt val=449.692 millivolt min=0.0 millivolt max=7995.2699999999995 millivolt [MID 01 TID 01]
  O2 Sensor Monitor Bank 1 - Sensor 1    Lean to rich sensor threshold volt val=54.9 millivolt min=0.0 millivolt max=7995.2699999999995 millivolt [MID 01 TID 02]
  O2 Sensor Monitor Bank 1 - Sensor 1    Unknown                            val=22.0 millisecond min=0.0 millisecond max=300.0 millisecond [MID 01 TID 85]
  O2 Sensor Monitor Bank 1 - Sensor 2    Rich to lean sensor switch time    val=48.0 millisecond min=0.0 millisecond max=200.0 millisecond [MID 02 TID 05]
  O2 Sensor Monitor Bank 1 - Sensor 2    Unknown                            val=20.0 millisecond min=0.0 millisecond max=300.0 millisecond [MID 02 TID 85]
  Catalyst Monitor Bank 1                Unknown                            val=148.0 count min=0.0 count max=115.0 count [MID 21 TID 83]   <-- FAIL
  EVAP Monitor (0.090")                  Unknown                            val=-130.5 pascal min=-498.5 pascal max=8191.75 pascal [MID 3A TID 80]
  EVAP Monitor (0.090")                  Unknown                            val=0.0 pascal min=0.0 pascal max=0.0 pascal [MID 3A TID 81]   (not run)
  EVAP Monitor (0.090")                  Unknown                            val=-130.5 pascal min=-8192.0 pascal max=-498.5 pascal [MID 3A TID 82]   <-- FAIL
  EVAP Monitor (0.040")                  Unknown                            val=-25.0 pascal min=-498.5 pascal max=8191.75 pascal [MID 3B TID 80]
  EVAP Monitor (0.040")                  Unknown                            val=1.0 kilopascal min=-1.0 kilopascal max=2.0 kilopascal [MID 3B TID 81]
  O2 Sensor Heater Monitor Bank 1 - Sens Unknown                            val=1000.0 ohm min=200.0 ohm max=3000.0 ohm [MID 41 TID 81]
  O2 Sensor Heater Monitor Bank 1 - Sens Unknown                            val=12.345 volt min=0.0 volt max=65.535 volt [MID 41 TID 82]
  Misfire Cylinder 1 Data                Average misfire counts for last te val=0.0 count min=0.0 count max=65535.0 count [MID A2 TID 0B]
  Misfire Cylinder 1 Data                Misfire counts for last/current dr val=3.0 count min=0.0 count max=65535.0 count [MID A2 TID 0C]
  Misfire Cylinder 2 Data                Average misfire counts for last te val=0.0 count min=0.0 count max=65535.0 count [MID A3 TID 0B]
  Misfire Cylinder 2 Data                Misfire counts for last/current dr val=0.0 count min=0.0 count max=65535.0 count [MID A3 TID 0C]

## EVAP tests (Mode 06) — leak tests want vacuum at or past the limit; 249 Pa ≈ 1 inH2O
  MID 3A 0.090" leak      TID 80  -130.5 pascal (-0.52 inH2O)  passes at or below -498.5 (TIDs 80+82: one test, split limits)  FAIL
  MID 3A 0.090" leak      TID 81  0 pascal (+0.00 inH2O)  limits 0 to 0  NOT RUN
  MID 3B 0.040" leak      TID 80  -25 pascal (-0.10 inH2O)  limits -498.5 to 8191.75  PASS
  MID 3B 0.040" leak      TID 81  1 kilopascal  limits -1 to 2  PASS

## Raw DTC replies
  03: ['7E8 04 43 01 04 20', '7E9 04 43 01 07 00']
  07: ['7E8 02 47 00', '7E9 02 47 00']
  0A: ['7E8 04 4A 01 04 20', '7E9 02 4A 00']
