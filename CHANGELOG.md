# Changelog

## Unreleased

## 0.8.1 (2027-01-01)

A Pi whose hotspot comes up late no longer misses its look for an update. Tried on a stand-in for the Pi only so far.

- **The Pi looks for an update when its network connects,** not a minute after boot. Before, when
  the hotspot came on some minutes later, it had given up until the next boot. Now it waits for the connection, however
  late. If PyPI didn't answer or the download was cut short, it tries again at the next connection, or after some
  minutes on one that stays. Still one answered look per boot, and nothing is sent while there is no connection.
  `autodiag pi status` says when it waits.
- **`autodiag-update.timer` is gone,** `autodiag-update.service` does it alone. A Pi on 0.8.0 with updates on gets this
  by itself; one where you disabled the timer keeps its updates off. In `autodiag pi status --json`, `units` names the
  service instead of the timer, and `updates_wait_for_network` is new.

## 0.8.0 (2027-01-01)

The Pi can update itself at boot, and your agent can check for a new version when you ask. Tried on a stand-in for the
Pi only so far.

- **The Pi can update itself.** With `update = true` under `[pi]` and `autodiag pi install`, it looks for a new version
  once after each boot, downloads it, and switches when no drive runs, else at the next boot, without internet. It then
  restarts the key-on watcher and the phone server; a service you disabled stays off. Before, `update = true` upgraded
  at boot even during a drive and left the services on the old version. A Pi on 0.7 or older with it on needs two
  boots: one to upgrade, one to set this up.
- **`autodiag pi update --check` says whether there is a new version** and how to update. It changes nothing, and works
  on a Mac too. For an install that can't update itself (pip, pipx, a fixed version) the command also sets up and
  restarts the Pi's services. Ask your agent whether there is an update: it runs this, and updates only when you say so.
- **`autodiag pi update` does the whole job at once,** the services' restart included, and says from which version to
  which.
- **`autodiag pi status` says more about updates:** the version, the last look, a version that waits, the last failure
  in plain words with its fix, and a full disk.
- **`pi install` from a virtual environment that isn't activated** sets up services that run that autodiag, not another
  one that happens to be on PATH.
- **`pi install`, `pi update` and `pi status` say when the key-on watcher or the phone server keeps stopping,** and how
  to see why.

## 0.7.0 (2026-12-31)

autodiag no longer assumes which car it is plugged into: it reads the VIN, or asks you. Tested on made-up cars only so
far.

- **Every drive is filed by its VIN.** It starts in `unfiled/` and moves to its car's folder when it ends, by the VIN
  read before the first row (at most 5 s). If the car isn't sure, the drive waits and `autodiag car file` asks which car
  it was. The same command moves a drive that is under the wrong car.
- **It asks when it isn't sure which car a drive was:** in `drive status`, `drive stop`, `brief` and `next show`
  (`car_question` with `--json`), in one line of the drive's alerts, in a sentence spoken at `drive stop`, and in the
  phone server's message. `serve --demo` has a scene for it, `unknown-car`.
- **Every command that reads a car goes by its VIN:** `scan`, `log`, `leak-hunt`, `charging log`, `cat-temp`, `clear`,
  `module` and `active-test` use the VIN, the `--vehicle` you type or your answer, never the default car. A result whose
  car isn't sure waits in `unfiled/` for `autodiag car file`; `clear`, `module` and `active-test` ask first and do
  nothing without an answer. Commands on saved files still use the default car, and say so.
- **`clear`, `module` and `active-test` check every VIN they read,** not only the first. If the first read fails and a
  later one shows another car, they ask which car it is, or stop when nobody can answer. `clear` reads the VIN once more
  right before clearing, and `active-test` once more after you type yes, so a clear takes slightly longer. If it is no
  longer clear which car the scan taken by `clear` is of, that scan waits in `unfiled/`.
- **`lean mark` goes with its leak hunt:** the mark is saved beside the log of the hunt that runs, or of the last one,
  and moves with it. `--log` picks another.
- **A car you looked at and then bought** can have the same folder name in both places: `listings/<name>` and
  `vehicles/<name>` say which one you mean, and autodiag uses them when it matters. Commands it prints now work for
  names with spaces.
- **The key-on watcher follows the adapter, not a car.** Move the adapter to another car and it starts fresh there.
  `drive auto run` and `pi install` no longer need a car, and an old service's `--vehicle` is ignored.
- **Fixed in the watcher:** the hourly limits on requests now hold through failed reads, clock changes and restarts, and
  a drive stopped by hand while the service was down stays stopped.
- **Car names:** any saved car's folder can be named, such as `My Car`, in upper or lower case, also in `next` and `go`.
  `next` works when a car you own and a listing have the same name: the plain name is the car you own.
- **Moving a leak hunt to another car** with `car file --from` takes the marks made during it along. If they may be
  another log's, it says where they stay.
- **`autodiag car which`** reads the VIN and says which saved car is plugged in. Not yet tried on a real car.
- **VIN check:** when `profile.md` has no VIN ending, `scan`, `module`, `clear` and `active-test` now check the car
  against the VIN from its last scan. If a listing's advertised VIN is another car's, they still run and say this may
  not be the car they listed.

## 0.6.0 (2026-12-30)

Live gauges for a phone app, and fixes from a real drive on 0.5.1. The Pi parts and the `--enhanced` fix are tested on
made-up cars only so far.

- **Live gauges for a phone app.** `autodiag serve` follows the running drive's log and answers what each gauge reads
  now and how old it is, on this computer only. It never touches the adapter or the car. `--demo` plays a made-up car
  for building an app. See docs/phone-server.md. Not yet tried on a real drive.
- **Drive log: which values are new.** A new last column, `read`, marks which values were really read from the car in
  each row and which are copies of an earlier reading. Older logs still work everywhere.
- **Fixed: the key-on watcher never started a drive on a Raspberry Pi.** Under systemd the adapter port always looked
  busy. `autodiag drive auto status` and `autodiag pi status` now say when the watcher couldn't reach the adapter,
  since when and why.
- **`log --enhanced`: a likely fix for slow rows.** On 11-bit CAN cars the adapter now listens only to the engine
  computers between enhanced reads, so other modules' traffic should no longer slow every row. Not yet tried on a car.
- **`fix-check`** judges an O2 sensor or heater code by that sensor's own tests, not every O2 sensor's.
- **`cold`** gives a range for crank and closed-loop time when the log's readings are far apart, and no longer calls
  trims normal when the car reports a feedback fault or a bank's front O2 sensor reads nothing.
- **`catalyst`** names a newer drive it couldn't use and why, and counts a later drive of the same day as newer.
- **The Pi can keep `autodiag serve` running for a phone app.** Set `[pi] serve = true` and run `autodiag pi install`.
  Off by default, and it runs at a lower priority than the drive log. docs/raspberry-pi.md has the steps, including
  reaching it from a phone with Tailscale. Not yet tried on a real Pi.

## 0.5.1 (2026-12-29)

Fixes from a test drive of a GM truck.

- **Pi: log a car you are looking at.** `autodiag pi install --vehicle` takes a listing's name, not only a car you own.
- **Scorecard: a V engine is no longer taken for a single-bank one.** `scorecard fill-obd` guessed one bank when a scan
  had no Mode 06 results, saved the guess, and then dropped bank 2's fuel trims and converter. It now also counts banks
  from the scan's oxygen sensor list and the drive log, saves only what it knows, and corrects a wrong saved count.
- **GM trucks: clearer rows.** An ABS module code (C0265) is no longer explained as a wheel speed sensor, and the
  transmission row no longer names one transmission.

## 0.5.0 (2026-12-24)

Transmission temperature and oil life on GM Class 2 trucks, and fixes from the first real run on one. Tested on a
fake truck only so far.

- **Transmission temperature and oil life on GM Class 2 trucks.** `scan --modules`, `module read` and the scorecard show
  them in C and percent instead of raw bytes, using published formulas (ScanGauge's GM list, OBD2 Australia, a Torque
  forum post). They are marked "not yet checked against a scan tool". The temperature formula is not for the Allison
  transmission. Converter clutch and data block 6D stay raw.
- **Module read values.** Long decimals are shortened on screen and in the .md. The .json keeps the whole value.
- **Connecting to GM Class 2 trucks.** When the adapter's automatic search finds no car, autodiag tries protocol 2 (GM
  Class 2) once, then remembers it for that car if it worked. Every command that reads the car does this, and
  automatic search is put back at the end. An error now says which protocols were tried and what else to check.
- **GM module code lists.** Lists that end with any status byte are now read instead of showing "couldn't read: reply
  cut short or malformed". If a module never marks the end of its list, autodiag asks again, shows the codes it got and
  says the list may be incomplete: in the scan, triage, scorecard, compare and hand-off.
- **GM names and labels.** "Every supported value" uses GM's own Mode 06 names instead of the CAN ones. Modules and ID
  blocks that answered on a real truck are marked confirmed, and the probe shows "no ID" for filler blocks.
- **GM Class 2 VIN check, codes, trend and drive logs.** The VIN check now works when the truck refuses the usual VIN
  request. A computer that stays silent about stored codes but counts 0 shows as none. `trend` uses these scans. Drive
  logs on cars that answer one value per request read RPM and speed more than twice as often, and include voltage.
  Coolant and voltage are read less often there, so their alerts can take 6 to 12 seconds.
- **Clearing codes on older cars.** `autodiag clear` now works on J1850 and ISO 9141-2 cars whose computers don't answer
  the stored-code read when they have no codes, if each one's own count is 0 with the check-engine light off.
- **Charging log and automatic drive logs.** With the key off, the charging log leaves shorter gaps between battery
  voltage readings. `drive auto` no longer counts its timed checks under a charger against the checks a charger's new
  voltage levels may use.
- **VIN blocks.** Module reads show only the last 6 characters of the VIN on screen and in `--json`.
- **Repeated readings.** Drive alerts and trim checks on every car count only new readings, never a repeated one.
- **GM Mode 06 test 02, component 31.** Raw again, with no pass or fail: GM's document leaves its scale in doubt.

## 0.4.0 (2026-12-24)

More makes, arrow-key menus, and the groundwork for active tests. The new car reads have run on the simulated car
only.

- **GM Class 2 Mode 06.** On GM Class 2 trucks, Mode 06 results show real units and a pass or fail for the tests GM's
  own document settles. The rest stay raw, marked not decoded. Not yet checked against a real truck.
- **More makes possible.** Make profiles can read service 21 (the older one-byte form of Mode 22) and address modules
  on 29-bit CAN (protocols 7 and 9). Read-only, and only the modules and identifiers the profile names. Tested on the
  simulated car only.
- **Arrow-key menus in `autodiag go`.** Questions with fixed options are menus: arrow keys and Enter, or type the
  number or letter as before. Anything that writes to the car still needs a typed yes. `--plain`, `NO_COLOR` and
  `TERM=dumb` keep the typed prompts.
- **Toyota and Lexus.** A read-only make profile: module codes, hybrid battery blocks and e-TNGA battery reads, each
  labelled by how well its source supports it. Not yet tried on a real car.
- **Protocol mismatch.** When a car's protocol doesn't match its make profile, the module code read no longer changes
  the adapter's header.
- **Active tests, no test yet.** `autodiag active-test list|run` can move a part for a few seconds on a GM Class 2 truck:
  a person types yes at a terminal, the car's state is checked before and during, and control is handed back on every
  exit the program can handle. No test ships yet: none has both sourced bytes and an operating system ID. Tested on
  the simulated car only.

## 0.3.2 (2026-12-20)

Pi fixes.

- **`pi update` right after a release.** It skips uv's cache (`uv tool upgrade --no-cache`), which could predate a
  release made minutes before and say "Nothing to upgrade". The restart it prints now includes the key-on watcher
  when it is installed, since the watcher keeps running the old version until it restarts.
- **Pi boot waits for the clock.** Once online, boot waits up to 90 s for the clock to sync before it starts the
  agent, so its login isn't rejected for a stale clock. `pi boot --json` reports `clock_synced`.

## 0.3.1 (2026-12-19)

Fixes from a real car test.

- **Catalyst row.** A catalyst code (P0420-P0424 bank 1, P0430-P0434 bank 2) fails its bank's row, whether stored,
  pending or permanent, even when Mode 06 reads well.
- **Evap row.** An evap leak code (P0440-P0457) fails the row. With no leak test run and no code, the row is pending,
  not a pass. A pass on the evap monitor alone says Mode 06 lists no leak test.
- **Damaged scan files.** `evap scan` and `scorecard fill-obd` report a scan file that is damaged or cut short as
  `unreadable_file` (exit 4), naming the file, instead of reading it as having no codes.
- **Response pending.** When an ECU answers `7F xx 78` (still working), the scan waits up to 5 s for the real reply
  and never shows it as refused.
- **Wording.** `trend` calls a Ctrl-C'd scan stopped; monitor run counts read one monitor per line; `--help` keeps
  its paragraphs, lists and tables.

## 0.3.0 (2026-12-18)

GM Class 2 modules, sturdier scorecard verdicts, and the car's VIN checked before anything talks to it.

- **GM Class 2 (J1850 VPW).** `module` reads on older GM trucks: a GM make profile, and `module discover` on Class 2
  with an opt-in PCM sweep. See [docs/class2-probe.md](docs/class2-probe.md). Not yet run on a real truck.
- **VIN check.** `scan`, `module` and `clear` check the car's VIN against the car's `profile.md` first and refuse a
  different car. Output shows only the VIN's last 6 characters.
- **Scorecard verdicts.** A Mode 06 catalyst or evap test that never ran is not a pass. Charging ignores the cranking
  read and lone spikes; cooling counts engine-running minutes and needs a held overheat; cam timing reads only degree
  rows; under load needs real load on the move.
- **Damaged files.** A damaged scan, log or scorecard is reported as `unreadable_file` naming the file, not a crash.
  Scorecard, fixes, parts and plan files are saved whole, never half.
- **Adapter state.** autodiag trusts only adapter settings the adapter confirmed, and puts the adapter back after a
  module read, Ctrl-C or SIGTERM. `pi off` and `pi reboot` stop a running drive first.
- **Pi guide.** A note on ELM327 clones that refuse the key-on poll's setup commands.

## 0.2.0 (2026-12-16)

Drive mode and the Raspberry Pi. See [docs/raspberry-pi.md](docs/raspberry-pi.md).

- **Drive mode.** `autodiag drive start`, `stop`, `status` and `mics` log a drive while a watcher follows the log
  and speaks alerts and cues. Drive time runs from the first real movement, not from when logging started.
  `drive stop` writes an ENDED line, and a second `drive stop` says no drive is running.
- **Starts at key-on.** `autodiag drive auto` starts and stops drives by itself when the car comes on and goes off.
- **Voice notes.** `drive start --mic` records the cabin; `drive stop` transcribes it and `autodiag drive notes`
  matches what was said to the log. This needs the `voice` extra (`pip install 'ai-auto-diagnostics[voice]'`) and ffmpeg.
- **Pi installer.** `autodiag pi install`, `uninstall`, `status`, `boot`, `update`, `off`, `reboot`,
  `power-setup` and `power-remove` set up and run systemd user services for the agent and the key-on watcher.
  `--no-drive` installs the agent service only. Uninstall removes every file it made and stops only services that
  are running.
- **Sync guide.** The Pi guide shows how to sync the data folder between the Pi and a Mac with a private git repo.
  It's a short script and a timer; autodiag itself has no sync code.
- **Nicer output.** Colour, tables and panels on a terminal (Rich), with coloured `--help`. Output is plain text
  when piped, with `NO_COLOR`, `TERM=dumb` or `--plain`. `--json` output is unchanged.

## 0.1.0 (2026-12-15)

First release: data home, config, the read-only guard, scan, log, analysis, purchase checks, car files, triage,
agent skills and `migrate` from car-diag.
