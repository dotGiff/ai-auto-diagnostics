# Safety

autodiag reads from a car. It does not write to it, with two exceptions, each behind the checks below:
`autodiag clear --yes`, which clears trouble codes, and `autodiag active-test run`, which moves a part for a few
seconds on a GM Class 2 truck. This file says what the tool sends, what it refuses, and the
rules for the people and agents who use it.

Both are the owner's call, never the tool's or an agent's. No active test ships yet: the checks are built, and a test
joins once its bytes have a source; see [Active tests](#active-tests).

## Ground rules

1. **Read-only by default.** OBD-II Modes 01, 02, 03, 05, 06, 07, 09 and 0A and informational `AT`/`ST` adapter
   commands only. The one addition is a make profile's named enhanced reads (`autodiag module`, `autodiag scan
   --modules`, the enhanced columns of `autodiag log`): read-only services, to the modules in the profile's table,
   one identifier per request. Writes, session changes, security access and programming are never sent, and an
   actuator command goes only through [Active tests](#active-tests). Clearing codes is its own command, run only when the owner asks for it in so many words, and never on a
   car they don't own. A clear resets the readiness monitors and erases the car's code history: clear once, after
   a repair, with the owner's approval.
2. **Nobody operates the laptop while driving.** Start a log before driving and stop it after parking, or let a
   passenger run it. Run the engine only outdoors or with ventilation. When spraying carb cleaner on a hot engine
   (`autodiag leak-hunt`), use short bursts, away from exhaust manifolds and belts.
3. **The VIN is checked in code.** `scan`, `module`, `clear` and `active-test` read the car's VIN and stop, saving
   and sending nothing, when it doesn't match the VIN on file for the vehicle: the ending in its `profile.md`, else the
   VIN its newest scan read (or the scorecard's copy of one). An advertised VIN (the scorecard's, from a listing, seller
   or title) stops nothing: the output says when the car's VIN is another one, because it may not be the car they
   listed. A car with no VIN on file is not checked, so add an ending. `autodiag car which` says which saved car is
   plugged in. A GM Class 2 truck that refuses the usual VIN request (Mode 09) is checked by the VIN blocks in its
   engine computer (`3C 01` to `03`). A car that gives no VIN either way is not checked, and the output says so. Take
   the odometer from the owner or the dash when the car doesn't report it, and never guess it.

## How the guard works

`src/autodiag/adapter/session.py` is the only code that writes to the serial port. Every write is checked first
by `src/autodiag/adapter/guard.py`, and a refused command is never sent. A refusal exits with code 5 and an
`{error, cause, fix}` message.

What generic OBD-II may send (`guard.blocked`):

- OBD requests whose first byte is a read-only mode: 01 (current data), 02 (freeze frame), 03 (stored codes),
  05 (O2 sensor tests, non-CAN), 06 (on-board test results), 07 (pending codes), 09 (vehicle info), 0A (permanent
  codes).
- Adapter commands that only report or set how replies are shown: `ATZ`, `ATWS`, `ATD`, `ATI`, `AT@1`, `ATDP`/`ATDPN`,
  `ATRV`, `ATCS`, `ATIGN`, `ATKW`, `ATPPS`, `ATBD`, `ATE0/1`, `ATL0/1`, `ATS0/1`, `ATH0/1`, `ATCAF1`, `ATAT0-2`,
  `ATST`, `ATSP`/`ATSPA`, `ATTP`/`ATTPA`, and the STN commands `STI`, `STDI`, `STSN`, `STMFR`, `STDICPO`.
- Whitespace is stripped and the command upper-cased before the check, so a carriage return can't smuggle in a
  second command.

Everything else is refused, including:

- Mode 04 (clear codes) outside `autodiag clear`, and Mode 08 (on-board actuator test).
- Mode 22 and service 21 (manufacturer data), even though they read: only a make profile's named reads reach them.
- UDS and KWP services that write, clear, actuate or unlock: 10 (session control), 11 (ECU reset), 14 (clear
  diagnostic info), 27 (security access), 28 (communication control), 2C (define data ID), 2E (write data by ID),
  2F and 30 (I/O control), 31 (routine control), 34 to 37 (download, upload, transfer), 3B (write data), 3D (write
  memory), 85 (DTC setting control).
- Adapter commands that could put an arbitrary frame on the bus or change the adapter: `ATSH` (a header turns a
  read into a frame to any CAN ID), `ATCAF0` (formatting off), `STPX`/`STPXR` (send any message), `ATWM`, `ATSD`,
  `ATPP`, `ATFC`, `ATCEA`, the bus monitors `ATMA`/`STM`, and baud changes `ATBRD`/`STSBR`. Any command not on the
  list is refused.

`autodiag raw` checks its whole batch before it opens the adapter: one refused command refuses the batch and
nothing is sent.

### Adapter state

The session trusts only what the adapter confirmed:

- Opening the adapter (`ATZ`, `ATE0`, `ATL0`, `ATS1`, `ATH0`, `ATSP0`) checks every reply: the banner for `ATZ`,
  `OK` for the rest. A step that fails stops with `adapter_setup_failed`, naming the step.
- A header moves only when the adapter answers `OK` to the `ATSH`, and a reset (`ATZ`, `ATWS`, `ATD`) counts only
  when it answers with its banner or `OK`. Once the every-node header (`6C FE F1`) is written, the session treats
  the header as every node until the adapter confirms a later `ATSH` or a reset, even if the `OK` was lost.
- After a reply that never ended with the `>` prompt (a timeout), the next command first waits for the prompt;
  failing that, it sends one space (a busy adapter stops on it, an idle one ignores it), then `ATI`, and reads up
  to its banner. Either way the adapter must then stay quiet for 0.3 s. So a late reply is not read as the next
  command's answer, and no bare carriage return reaches a busy adapter. If the adapter won't settle, the command is
  not sent (its reply is empty) and the next command tries again. While the header may be every node,
  module and probe reads are refused too.
- The key-on watcher's poll (`drive auto`, which never sends `ATZ`) first puts the adapter in a known state and
  keeps its protocol: `ATDPN`, `ATD`, `ATE0`, `ATL0`, `ATS1`, `ATH0`, then `ATTP<n>` (or `ATTPA<n>`) back to the
  protocol `ATDPN` named (none when it names no protocol). If any other step is not confirmed, that poll stops
  with `adapter_setup_failed` and nothing is asked of the car.
- When the adapter's automatic protocol search ends in `UNABLE TO CONNECT`, the session tries protocol 2 (GM Class 2)
  once: `ATSP2`, then `0100`. The adapter saves that choice, so `ATSP0` (automatic search) goes back when the try
  fails and when the session closes, including on an error or Ctrl-C. After an unplug, a
  kill that can't be caught, repeated Ctrl-C while the session closes, or an adapter that stops answering, it may still
  be set to protocol 2; the next autodiag session puts automatic search back.
- SIGTERM (how systemd stops the Pi service) and SIGHUP (a closed terminal; not under `nohup`) take the Ctrl-C
  path, so a module link puts the adapter back before the process ends. Repeats of either signal are ignored while
  that happens. Only a kill that can't be caught (SIGKILL, power loss) skips it; the watcher's next poll then
  resets the adapter as above.

### Make profiles

A make profile (`src/autodiag/makes/`) can name modules, identifiers and read services. It can never widen the
core rules:

- The services a profile may enable are fixed in `guard.ENABLEABLE`: 22 (one 2-byte identifier per request), 21
  (one 1-byte identifier per request), 13 (older trouble codes, one group per request), 19 01 and 19 02 (codes by
  status mask) and 3E 00 (tester present). Each must have its exact length. 21 is KWP2000
  readDataByLocalIdentifier (ISO 14230-3), used by makes that predate 22: the request holds only the identifier, no
  value to write. Writing by local identifier is another service (3B, and 30 for outputs), and both stay blocked.
  13 is KWP2000 readDiagnosticTroubleCodes: a profile names the one exact request a module may get (such as
  `13 B0`), and clearing is service 14, which stays blocked.
- A profile that names a blocked service, a module ID outside the CAN diagnostic range (700 to 7F7 for requests),
  or a bus-switch command other than `STP 33`, `STP 53` and `STPR` is refused when it loads, never half-loaded.
- A module request goes only to a module in the profile's table, and a 22 or 21 read only for an identifier the
  profile names for that module.
- The module link may set `ATSH` and `ATCRA` only to IDs in the profile, and always puts the adapter back
  (`ATCRA`, `ATTP`, `ATSH 7DF`, headers) when it finishes, on error, on Ctrl-C, SIGTERM or SIGHUP. Between batches of
  `log --enhanced` it also sets `ATCF 7E8` and `ATCM 7F8`, the only filter values allowed: the adapter then listens
  only to the engine computers' replies (7E8 to 7EF). Nothing about what is sent to the car changes.
- The enhanced logger addresses only the engine module on the default bus and never switches buses.
- 29-bit CAN (protocol 7 or 9): a profile names a module only as request `18DA<target>F1` and response
  `18DAF1<target>`, target 00 to EF but not 33, the functional OBD address. No broadcast, no other 29-bit ID, no bus
  switch, and no mixing with 11-bit IDs. The module link checks `ATDPN` before it sets a 29-bit header, and puts back
  the functional OBD header (`ATCP 18`, `ATSH DB 33 F1`).
- GM Class 2 (J1850 VPW, older GM trucks): a profile names one-byte module addresses (00 to EF, not 6A/6B) and only
  the reads in `guard.CLASS2_ENABLEABLE`: `19 <mask> FF 00` (codes), `22 <hi> <lo> 01` (one named parameter),
  `3C <block>` (one block the profile names; the GM profile names the VIN blocks `3C 01` to `03`, which show
  only the last 6 characters on screen; the saved .json in your own data folder keeps them whole) and `20` (return to normal). Clearing (04, 14), `28`, `A0` to `A5`, `23`, `2A`,
  `2C`, `10`, `27`, `3B`, `34` to `37`, `11` and `AE` (device control) are refused. The link sets `AT AL`,
  `AT SR F1` and `AT SH 6C <address> F1`, and on every exit puts back `AT AR`, `AT NL`, `AT SH 68 6A F1` and
  headers off. When the protocol check fails it set none of those, so it only turns headers off.
- The Class 2 probe (`autodiag module discover` on a GM Class 2 truck) has its own allow-list,
  `guard.CLASS2_PROBE`, that no make profile can enable: `3F` (tester present) only to every node (header
  `6C FE F1`, the one header outside the module table, and nothing else goes to it); `3C 0A`, `3C 04` and `3C 08`
  (ID blocks, never the VIN blocks 01 to 03) only to modules in the profile; and with `--sweep` only,
  `22 <hi> <lo> 01` only to the profile's sweep module. Everything refused above stays refused there, every `4x`
  service included. The sweep is capped in code: 512 parameters, no read started that could end after 180 seconds, 10 a second, and it stops after 8
  refusals or errors in a row, or 24 silent answers in a row. Only the probe's call (`ModuleLink.probe`, used only by the probe) may set the every-node
  header (`guard.probe_link_blocked`), and the session refuses any generic read while it is (or may be) set. If
  restore can't confirm the header is off it, the adapter is warm-started (`ATWS`); if the warm start isn't
  confirmed either, generic reads stay refused and restore says to unplug and replug the adapter.

Nothing in a make profile, `config.toml` or a command argument can widen these lists.

## Clearing codes

`autodiag clear` sends Mode 04 once, and only when every check passes, in this order:

1. **The owner's yes.** Without `--yes` it refuses (`clear_not_confirmed`) before the port is opened. `--yes`
   stands for the owner's yes in this session, and is never used on a car they don't own. A car's saved next step
   (`autodiag next`) may hold a `clear` step but never `--yes`: only `autodiag go continue` runs it, after the
   person at the terminal types "yes" to a prompt that shows the exact command and what a clear erases. An agent
   may save a clear step but never runs it, and `autodiag next done` refuses a plan that holds one.
2. **No module header set.** A session that still addresses one module is refused (`clear_header_set`).
3. **Key on, engine off,** read by the session itself: the ECU must answer 0100 (`clear_no_ecu`), RPM and battery
   voltage must be readable (`clear_unconfirmed_engine_off`), and the engine must be off: RPM 0 and port voltage
   from 9.0 V to under 13.0 V. A reading outside 9.0 to 20 V means the measurement is wrong, so it refuses
   (`clear_bad_voltage`); RPM above 0 or 13.0 V and up means the engine is running (`clear_engine_running`). A car
   with under 9.0 V at the port can't be cleared until its battery is charged.
4. **A fresh scan is saved first.** It reads stored, pending and permanent codes and freeze frame and saves a new
   `scans/scan_<stamp>.md` and `.json`, marked as taken by clear, never replacing a file. If the scan can't be
   saved, nothing is cleared (`clear_scan_not_saved`).
5. **The codes in that scan were read.** Every ECU that answered 0100 must have answered the stored (03) and
   pending (07) code reads, and every code reply must decode. One exception: on SAE J1850 and ISO 9141-2 cars an ECU
   with no codes may stay silent to 03, so its silence counts as "none" when its own 01 01 says 0 codes and lamp off.
   When no ECU answers 03, the adapter must have said NO DATA, and that count must hold for every ECU heard on 0100,
   01 01, 07 or 0A. Silence never counts as "none" for 07, on CAN or ISO 14230-4, or after an error or a refusal.
   Otherwise it refuses (`clear_codes_unknown`) and keeps the scan as the record. No answer to Mode 0A is allowed:
   cars before about 2010 don't support it.
6. **Key on, engine off again,** read right before 04, since the scan takes time.

Then it sends 04 with headers on, reports each ECU's reply, and reads back stored, pending and permanent codes and
the check-engine light. Permanent codes stay until the monitor that set them passes on a later drive.

A clear erases stored and pending codes, freeze frame and readiness monitors. A buyer or inspector will see
"monitors incomplete" until the car has been driven through its monitors.

## Active tests

An active test makes a module move or switch a part, such as sweeping the gauges. `autodiag active-test run NAME` is
the only command that sends one, and only on GM Class 2 (J1850 VPW) trucks, with service AE (device control). **Any harm
to the car or to people is the user's responsibility.** The command says so before each run.

What may be sent (`guard.active_blocked`): the exact bytes a named test in the make profile lists for that module and
that module's operating system ID (OS ID), and 20 (return to normal) to the same module. Nothing else. Every other path
(generic reads, `raw`, `module`, the Class 2 probe, `scan`) still refuses AE, and so does every other make. Mode 08 and
the UDS services that command a part (2F, 30, 31) stay refused everywhere.

The steps, all in code, in this order:

1. **Confirmed, or asked for.** A test marked not confirmed on a real truck is refused (`active_unconfirmed`) unless
   the person adds `--try-unconfirmed`. That skips no step below. The mark belongs to one OS ID, never to all of them.
2. **A person at a terminal.** The keyboard and the screen must both be a terminal, or it refuses
   (`active_needs_terminal`) before the port is opened.
3. **The VIN** is checked against the VIN on file for the car, as in every car session.
4. **The car's state, read from the car:** speed 0, and the engine as the test needs it. Off means RPM 0 and 9.0 V to
   under 13.0 V; running means RPM above 0. A reading that is missing refuses (`active_state`).
5. **The module's OS ID, read from the car** (3C 0A). An OS ID the test has no bytes for refuses and is named
   (`active_os_not_listed`).
6. **The person types yes,** each time, after the screen shows what will move, the readings and the disclaimer.
   Anything else ends it there. No option, pipe or setting stands for it. Park is not read from the car; the screen
   says so and the person confirms it.
7. **The OS ID and the state again,** right before the first send. An OS ID that changed refuses
   (`active_os_changed`).
8. **While it runs,** the bytes are sent again at least every 2 seconds and the state is read again between sends. The
   test ends at its time limit, or early if the module refuses, a reply is lost, a reading changes or is missing, or
   the person presses Ctrl-C.
9. **Control goes back on every way out.** 20 is sent, up to 3 times, until the module confirms it: after a normal end,
   a refusal, a lost reply, an error, Ctrl-C, SIGTERM or SIGHUP. If the first try isn't confirmed, the screen says
   loudly to **turn the key off** while the other tries go on. If the module never confirms, the command fails
   (`active_not_handed_back`) and says it again. A stop signal can't hide that message.

What code can't cover: if the process is killed outright (SIGKILL), the computer loses power, or the adapter is pulled
or stops answering, 20 can't be sent. An adapter that is slow or loses a reply can delay it by a few seconds. One that
stops answering is noticed only after several seconds, and the key-off message comes then. Modules are reported to drop
the test by themselves about 2 seconds after the last send; no real truck has shown this yet. Turn the key off.

A saved next step (`autodiag next`) and a runbook can't hold an active test. Agents may run `active-test list`, never
`run`. Reflashing, calibration and security access stay out for good.

## The port lock

One process owns the adapter at a time. Every session takes a lock file (`.adapter.lock` in the data home) before
it opens the port and holds it until it closes; a second process gets `port_busy` (exit 3) instead of sharing the
port. The serial port is also opened exclusive, which covers another program or another data home on macOS and
Linux. The OS drops the lock when the process ends, so a crash never leaves it held.

## Ctrl-C

Ctrl-C stops the command and exits with code 130. The port is closed and the lock released on the way out. Files
already written are kept. Ctrl-C while `autodiag scan` reads every supported value saves the scan with what was
read, marks the rest not read, then stops. A module link that is interrupted still runs its restore steps before it
stops. Clear does not catch Ctrl-C: stopped before 04 is sent, nothing is cleared.

## Reporting a safety bug

A safety bug is anything that lets the tool send the car something this file says it refuses, clear codes without
the checks above, or leave the adapter pointed at one module. Report it privately through the repository's
Security tab (Report a vulnerability) rather than a public issue. Include the command, the `--json` output, and the
adapter (`autodiag probe`). Mask the VIN to its last 6 characters and leave out location, names and emails.

Fixes to the guard land with a test first (see `CONTRIBUTING.md`).
