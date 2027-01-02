# Data format

Data format version: **1**.

This is the contract for every file autodiag reads and writes in the data home. A file not listed here is the
owner's: autodiag leaves it alone. Later slices add each file's columns and keys here as the code that writes it
lands.

## The data home

`~/autodiag/`, or the folder in `AUTODIAG_HOME`. `autodiag init` creates it. Every other command needs it and
says to run `autodiag init` when it is missing. The data home is a plain folder: sync or back it up however you
like. It never goes inside a code checkout, and `autodiag init` refuses a folder that holds a `pyproject.toml`.

```
<data home>/
  .autodiag-format     the data format version, one number: 1
  .adapter.lock        held while a command uses the OBD adapter, so only one process owns the port
  .drive.json          the drive running now, or the last one
  .auto_drive.json     the key-on watcher's memory, and auto_drive.log, its log
  .protocol.json       which protocol the adapter should try first
  .leak_hunt.json      the logs of the last leak hunts, in the order they started, for `autodiag lean mark`
  config.toml          settings (below)
  AGENTS.md            notes for any agent working here; written once by init, then the owner's
  CLAUDE.md            one line pointing to AGENTS.md
  runs/                `autodiag go` prompts and answers for runbooks with no car (like compare)
  unfiled/
    <drive>/           the drive running now, and each drive, log or scan that waits to be filed under its car (below)
      logs/  scans/
  vehicles/
    <year-make-model>/ one folder per car, like 2014-honda-accord, created by `autodiag car new`
      profile.md
      scans/  logs/  reports/  docs/  photos/
      repair-log.csv  maintenance.json  parts.json  fixes.json  scorecard.json  history.csv
      reports/car-file.md
      runs/            agent prompts saved by `autodiag go` (<date>-<runbook>-prompt.md), answers.toml, next.json
  listings/            cars being considered for purchase
    <name>/            one folder per car, created by `autodiag scorecard init <name>`
      scorecard.json
      listing/  scans/  logs/  reports/  inspection/  runs/
```

### runs/answers.toml

`autodiag go` keeps a runbook's answers per car so the next run can offer them (Enter takes the last one). One table,
`[answers]`, each key an ask's key and each value a string:

```toml
[answers]
make = "Example"
vin_ending = "A1B2C3"
```

Never kept: any ask whose key is or starts with `odometer`, `mileage` or `price` (`odometer_now` too), any money
answer (always asked fresh), an ask with `remember = false`, and any answer holding 17 or more VIN characters in a
row, even inside a URL (only the last 6 characters are ever asked for). A car not
made yet has no answers file; a runbook with no car keeps its answers in the data home's `runs/`. Edit or delete it
freely.

### runs/next.json

The car's saved next step, one plan per car (a car you own or a listing), written by `autodiag next set` or by
`autodiag go` when a test picked from a menu didn't finish. JSON:

```json
{"version": 1,
 "reason": "one line",
 "needs": ["engine cold since last night"],
 "steps": [{"kind": "pause", "text": "Key off, have the key ready."},
           {"kind": "run", "text": "Judge the cold start.", "command": "cold --vehicle {vehicle}"}],
 "saved": "2026-12-14T21:05:00",
 "saved_by": "agent",
 "source": null}
```

- `saved_by` is `agent` or `runbook:<name>`; `source` is `{"runbook": ..., "option": ...}` for a plan a runbook saved,
  else null. `saved` is the stamp `autodiag next done --saved` must match.
- Steps are `run` (an autodiag command without the leading `autodiag`) and `pause`, at most 20, with no other keys.
  Only `{vehicle}` and `{newest_scan}` may appear; they are filled when the step runs. Every `run` step works on the
  plan's own car: `--vehicle {vehicle}` (added when missing), or `{vehicle}` / `{newest_scan}` where the command
  takes the car or the scan as an argument, read from the command's own parser. Any other car is refused, and `car`
  is never in a plan. A file argument is `{newest_scan}` or a bare file name, never a path into another folder.
- Every `run` command is in one of the allow-list's three classes (`READ_ONLY`, `DATA_HOME_WRITES`, `CAR_WRITES`: only
  `clear` in 0.1). A step never holds `--yes`, `--apply`, `--odometer` or `--port` (the port comes from `config.toml`
  when the step runs); `raw` and `module` are refused. A step that asks for help (`--help`, or a short-option cluster
  holding `h`) is refused too. A file that fails a check is shown refused, each bad step named, and never runs. A
  `saved` date in the future is flagged like a plan over 30 days old: `autodiag go continue` offers it with the
  default no.
- No full VIN in any text. Cleared when every step ran (through `autodiag go`, or `autodiag next done` from an agent),
  or deleted with `autodiag next drop`. A quit partway keeps the whole plan.
- Run plan steps from the data home: `autodiag next show --json` gives it as `run_from` (`~/...` when it is under
  your home folder). A bare file name is looked up from the working folder first.

`autodiag init` writes `.autodiag-format`, `config.toml`, `AGENTS.md` and `CLAUDE.md` and creates `vehicles/` and
`listings/`. It never overwrites a file, so running it again changes nothing and fills in only what is missing.

## Versioning

- `.autodiag-format` holds one whole number. For now it is separate from the `format` key in `--json` output,
  which versions the JSON envelope; whether to tie the two is an open design question.
- autodiag reads a data home of its own version or older. It refuses to write to a newer one and says to upgrade.
- What bumps the version: a change to where a file about a car is, or to its shape. Such a change ships with an
  `autodiag migrate` step and a test. What autodiag needs only while it runs isn't about a car and doesn't bump it: the
  adapter lock, the running drive's state, the key-on watcher's memory and log, the protocol hint, the list of last leak hunts, and `unfiled/`, where
  a drive is until its car is known. An older autodiag still reads every car, but doesn't see `unfiled/`: file what
  waits there (`autodiag car file`) before you go back to 0.6.

autodiag 0.6 and older kept three of those in a car's folder: `logs/.drive.json`, `logs/.auto_drive.json` with
`logs/auto_drive.log`, and `protocol.json`. They stay where they are, unchanged, and you can delete them once no drive
is running. A drive that was running during the upgrade is still found there and works until it ends, and a watcher that
was running keeps its files there until it restarts. The first time the new watcher runs it copies the record of
missed drives from there, and how many requests it sent the car in the last hour. The old `protocol.json` is never read.

## Vehicle names

A vehicle folder name is lowercase letters, digits and hyphens, starting and ending with a letter or digit:
`2014-honda-accord`. Commands take the name, not a path.

## Which car is it

autodiag knows a saved car by the VINs its folder has on file: the ending in `profile.md`, `vehicle.vin` in
`scorecard.json`, and `vin` in the newest scan that has one. Whole VINs are compared when both are whole, else the last
6 characters. A garbled VIN on file is passed over. `autodiag car which` never matches a folder whose own files give
different VINs: it names each file and its ending. `scan`, `module`, `clear` and `active-test` go by `profile.md` when it
has an ending, else by the VIN the newest scan read (or the scorecard's copy of one, `vehicle.vin_source` `scan`).

An advertised VIN (`vehicle.vin_source` `listing`, `seller` or `title`, or none given) stops no command: the output says
when the car's own VIN is another one, and the scorecard's `vin_match` then fails. Once a scan has given the car's own
VIN, `autodiag car which` goes by that one and leaves the advertised one out.

Every command that reads a car goes by the VIN the car gives, a `--vehicle` typed on it, or your answer. The default
vehicle is only for commands that read saved files. Those say so when they used it: a "Car: ..." line, or
`default_vehicle`, the car's folder name, in `--json`.

## Drives and unfiled/

Every drive started by `autodiag drive start` or the key-on watcher runs in `unfiled/<drive>/`, laid out like a car's
folder. When it ends it is filed: its files move to the same place in its car's folder, the CSV last, and the empty
folder goes. A file is never replaced. When a name is taken, nothing more moves and autodiag says which file is in the
way. Filing that was cut short, by a power cut or anything else, carries on the next time the watcher, `autodiag car file`
or `autodiag drive stop` files drives. A drive whose car isn't sure waits here until you answer with
`autodiag car file <name> <drive>`. A start that logged nothing is removed by the next start, unless a voice recording was made and the power was cut.

`autodiag scan`, `log`, `leak-hunt`, `charging log` and `cat-temp` save straight to the car's folder once they know the
car. While they don't, what they save goes to `unfiled/<date>_<HHMM>_<what>/` the same way, with the same `_car.json`,
and is answered with the same `autodiag car file`. A scan that `clear` saved waits there too when it got no VIN and the next read, just before
clearing, says it may be another car. `charging log` reads the VIN again at its end, as the key may be off
at its start. In `--json` they all give `car`, the car's folder name or null, and `car_question` (below).

`logs/<drive>_car.json` stays with the drive:

- `car`: the car's folder name, or null while it isn't sure. `known_by`: `vin` (its VIN is that car's), `typed`
  (`--vehicle` on `drive start`) or `answered` (`autodiag car file`), or null.
- `vin`: null before the logger tried to read it, else `match`, `unknown`, `no_vin`, `several` or `disagree`, as
  `autodiag car which` answers. `vin_ending`: its last 6 characters, or null. `cars`: the saved cars it fits, as paths in
  the data home. `typed`: the car named with `--vehicle`, as such a path, or null.
- `ruled_out`, only with such cars: paths of saved cars whose VIN has the same last 6 characters but is another one.
- `unsure`, only when the car stopped answering for a while: `lost` (its VIN couldn't be read again after that) or
  `after_gap` (its VIN was read only after that). `ended`: `other_car` when the log ended because the adapter was moved to
  another car.
- `files`, only with files in `scans/`: their paths in the car's folder, so `autodiag car file --from` moves them too.

`filing.json` in the drive's folder is there only while files are being moved, and says where to; `answer.json` only
while your answer waits for the drive to end. If the logger then reads something that speaks against it, such as another
saved car's VIN, the drive waits and you are asked again. When you name a car against the VIN, `<drive>_start.json` gets
`car_disagreement`, one sentence that says so, and the car's VIN on file stays as it is.

A car named for a drive with an unknown VIN, and with no VIN on file, gets that VIN's ending in `profile.md`.

### car_question

While autodiag isn't sure of a drive's car, `drive status` and `drive stop` (in `details`), `brief`, `next show`, `scan`,
`log`, `leak-hunt`, `charging log` and `cat-temp` have `car_question` in their `--json` result, for an agent to ask the user with. It is null when nothing is waiting for an
answer, and `--json` never waits for one. With several drives waiting it is about the one the command is about, else the
running one, else the newest. The drive's `logs/<drive>_watch.txt` gets one `WATCH ... car not known` line.

| Key | Meaning |
| --- | --- |
| `drive` | The drive's name |
| `running` | true while this drive, or the log or scan another command makes, hasn't ended: ask once the car is parked. Null when the state file is damaged, so that can't be told. False says nothing of another drive: `drive status` shows whether one runs |
| `why` | `no_vin`, `which_or_new` (no saved car has the VIN), `on_file_now` (a car saved since has it), `several` (more than one car fits), `other_car`, `other_vin` or `not_among` (the VIN speaks against the car the user named), `lost` or `after_gap` (`unsure`, above), or `gone` (its car's folder isn't there any more) |
| `question` | The question in plain words |
| `vin_ending` | The last 6 characters of the VIN read from the car, or null |
| `cars` | The saved cars that VIN fits, by the name `<name>` in `command` takes: the folder name, or `listings/<name>` when a car you own has the same one |
| `saved_cars` | Every saved car, by the same names |
| `command` | What to run with the answer in place of `<name>` |
| `new_car_command` | What to run first when it is a car that isn't saved yet, or null |
| `also_waiting` | The names of other drives that wait; each gets its own question once this one is answered |

## File names

Files autodiag writes for a capture or report are timestamped: `<kind>_<YYYY-MM-DD_HHMM><ext>` in local time, for
example `scan_2026-12-08_0930.md`. autodiag never replaces a file. If the name is taken it adds `_2`, `_3` and so on:
`scan_2026-12-08_0930_2.md`. A scan's `.md` and `.json` twins always share a name: if either is taken, both move on,
and a save that fails leaves neither behind.

In a log, an empty cell means the car gave no reading for that row. On cars that answer one value per request (J1850,
ISO 9141-2, KWP) a drive log reads RPM, speed and throttle every row and the rest in turn: most columns repeat the last
reading until the next one, but `coolant_C`, `module_V`, the fuel trims, wideband λ and the O2 voltages (`o2_...`) are
filled only on the rows that read them. When such a car doesn't report PID 42, `module_V` is the voltage the adapter
measures at the OBD port, read only while the car answers.

Marks made while a log runs are beside it in `<log>_marks.txt`, one per line, a time and a label: `autodiag lean mark`
during a leak hunt, `autodiag charging guide` during a charging log. They move with the log. `lean mark` for a car with no
leak hunt on record writes `<date>_marks.txt`; older autodiags wrote `<date>_spray_marks.txt`. `autodiag car file
... --from` takes the marks made during that log out of these day files with it, unless another log may have them; then
it says where they stay.

Logs keep car-diag's names, date first, so logs moved by `autodiag migrate` sort with new ones and the analysis
commands find both.

| File | Written by |
| --- | --- |
| `scans/scan_<stamp>.md` and its `.json` twin | `autodiag scan`, and `autodiag clear` before it clears (JSON keys below) |
| `scans/enhanced_<stamp>.md` | `autodiag module read` (the make profile's Mode 22 and service 21 values) |
| `scans/class2_probe_<stamp>.md` and its `.json` twin | `autodiag module discover` on a GM Class 2 truck: who answered 3F, each module's ID blocks, and with `--sweep` the parameter sweep (raw hex). No VIN; check it before sharing ([class2-probe.md](class2-probe.md)) |
| `scans/<date>_cat_temp_capture.txt` | `autodiag cat-temp`: one `<request>: ['<reply line>', ...]` per line |
| `logs/<date>_<test>.csv`, then `logs/<date>_<HHMM>_<test>.csv` if taken | `autodiag log` (`--out` writes exactly the path given) |
| `logs/<log stem>_capture_<HHMMSS>_<trigger>.json` | `autodiag log`, when a trigger fires during the log |
| `logs/<date>_<HHMM>_leak_hunt.csv` | `autodiag leak-hunt` |
| `logs/<date>_test_drive_<HHMM>.csv`, then `_2`, `_3` when any car or waiting drive has the name | `autodiag drive start` (the logger, `autodiag log --out`); this and the drive's files below are in `unfiled/<drive>/` first |
| `logs/<drive>_car.json` | `autodiag drive start` (the logger), and any command whose result waited in `unfiled/`: which car the drive is of, and how that is known (above) |
| `logs/<drive>_watch.txt` | `autodiag drive start`: the watcher's agent stream (ALERT, WATCH, CUE, RESUMED, ENDED) |
| `logs/<drive>_watch.err` | `autodiag drive start`: the watcher's own notes and errors, kept off the agent stream |
| `logs/<drive>.summary.txt` | `autodiag drive start`: the watcher's WATCHING, MOVING and 5-minute SUMMARY lines, only here |
| `logs/<drive>_start.json` | `autodiag drive start` (why and when it started); `drive status` and `stop` add the drive clock |
| `logs/<drive>_memo.mka` | `autodiag drive start --mic` (Matroska audio, readable if power is cut) |
| `logs/<drive>_obd.out`, `logs/<drive>_mic.out` | `autodiag drive start`: the logger's and ffmpeg's own output |
| `logs/<drive>_memo_notes.csv` | `autodiag drive stop` or `drive notes run`: the recording's remarks, one a row |
| `logs/<drive>_annotated.csv` | `autodiag drive notes`: the drive log with a `note` column |
| `reports/<date>_drive-notes.md` | `autodiag drive notes`: each remark against the data, and the readings |
| `photos/<name>.jpg` | `autodiag photo` (no EXIF, GPS, XMP or comments) |
| `scorecard.json` | `autodiag scorecard`, `previsit` and `inspection` (the one file they update; each save replaces it whole, never half) |
| `reports/<date>_purchase-report.html` | `autodiag scorecard render` |
| `reports/<date>_offer-sheet.html` | `autodiag scorecard sheet` |
| `reports/<date>_mechanic-handoff.html` and its `.txt` twin | `autodiag scorecard handoff` |
| `reports/car-file.md` | `autodiag report`: the one report it replaces, rewritten from the car's files on each run (same files, same text) |
| `inspection/<step>.jpg` | `autodiag inspection record --photo` (no EXIF, GPS, XMP or comments) |

The purchase reports above are date-named, not timestamped, and follow the same rule: a second report on one day is
`_2`, `_3`. Their `--out` writes exactly the path given. `autodiag report --out` also writes exactly the path given,
but only a new file or an earlier car file; it leaves any other file alone.

A log CSV has one row per sample: `t_s`, `wall`, then one column per PID the car reports (names in
`capture/log.py`, `PIDS`), forward-filled between reads, then the make profile's enhanced columns with `--enhanced`.

The last column of an `autodiag log` CSV, `read`, says which of the row's values were really read from the car for
that row. It is `x` and a hex number with one bit per column after `wall`: bit 0 (the lowest) is the first of them. In
`x5` the first and third columns after `wall` were read. A column without its bit is blank, or holds the last value
read in an earlier row: slower values are read every few rows and copied into the rows between. A value the car didn't
answer has no bit, and a row where nothing was read is `x0`. `read` is not a reading: no command graphs, lists or
averages it. Logs from before it was added don't have it and read the same everywhere. A `_capture_` file's rows are
copied from the log, `read` included; in an `_annotated.csv`, `note` comes after it.

## Scan files

`scans/scan_<stamp>.json`, written by `autodiag scan`, and by `autodiag clear` right before it clears codes. Scan
schema 1. Top-level keys (the full description, nested keys included, is the docstring of
`src/autodiag/scan_data.py`):

| Key | Value |
| --- | --- |
| `schema` | 1; bumped on any change a reader must know about |
| `source` | `"obd_tool"` (read live) or `"markdown"` (converted from an older `.md`) |
| `file`, `taken_at` | the file stem and `YYYY-MM-DDTHH:MM` local time |
| `battery_v`, `protocol` | ATRV at the port, the OBD protocol |
| `vin`, `vin_last6` | the VIN as read, and its last 6 characters (show users only `vin_last6`) |
| `calibration` | `{"calid": {ECU: [...]}, "cvn": {ECU: [...]}}` from Mode 09 |
| `ecus` | per ECU: its header and its stored, pending and permanent codes |
| `codes` | `{"stored", "pending", "permanent"}` across all ECUs |
| `mil`, `dtc_count`, `ignition` | check engine light, confirmed-code count, `"spark"` or `"compression"` |
| `readiness` | `{MONITOR: "complete" \| "incomplete" \| "not_supported"}` |
| `since_clear`, `mil_on` | distance, warm-ups and minutes since codes were cleared, and with the light on |
| `pids`, `freeze_frame` | key-on PID snapshot and the freeze frame, `{name: {"value", "units"}}` |
| `mode06` | on-board test results, one row per test |
| `raw_dtc` | the Mode 03, 07 and 0A reply lines as received |
| `dtc_undecoded` | optional: modes whose codes couldn't be read, that no ECU answered (03/07; 03 counts as answered when a silent J1850 or ISO 9141-2 ECU's own 01 01 says 0 codes), or that a stopped scan didn't read (03/07/0A); unknown, not empty |
| `not_read` | optional: sections that couldn't be read this scan, from the one the read stopped in (Ctrl-C or the adapter going away; the adapter not confirmed restored after `--modules`; python-OBD not connecting, in older scans), in this order: `mode09` (VIN, calibration ID, CVN), `codes`, `readiness`, `pids`, `freeze_frame`, `mode06`, `all_values` (the full read of every supported value). What was read before the stop is kept; empty values in these sections are unknown, never none |
| `raw_replies` | every OBD request the scan sent (modes 01, 02, 06, 09, headers on) and its reply lines as received; absent on scans from before 0.1 slice 4c |
| `raw_unparsed` | optional, converted records only: lines under the .md's raw replies heading that don't parse, kept as text |
| `supported` | with `raw_replies`: the Mode 01 PIDs, Mode 06 MIDs and Mode 09 info types each ECU lists as supported |
| `values` | with `raw_replies`: one row per ECU per Mode 01 / 06 / 09 request it answered, raw bytes plus the decoded value (`decoded: false` and the raw kept when there is no decoder yet), plus an "Other reply (not decoded)" row for a refusal (7F) or any unexpected message |
| `flags` | with `raw_replies`: plain hints for a buyer, such as `iupr_low` (monitor run counts low for the car's age); never a verdict |
| `module_codes` | optional, `scan --modules` only: other modules' codes by UDS 19 02 (CAN), or by Class 2 `19` on GM J1850 VPW trucks, where it also holds the profile's named module reads (`reads`: `value` in `unit`, or hex bytes when `unit` is `raw`; older scans hold them all raw; VIN blocks are whole here and cut to the last 6 characters in the .md). A module with result `incomplete` (listed in `incomplete`) gave codes but no end to its list: there may be more |
| `mode06_class2` | optional, GM J1850 VPW trucks only: Mode 06 records per GM test ID, raw hex test value and limit, plus the scaled value, limit and `status` (PASS, FAIL, NOT RUN) for the tests GM's own document settles; `status` null means no verdict, with the reason in `note`; the reply lines are also in `raw_replies`, but a .json rebuilt from the .md does not have this key yet |
| `taken_by` | optional: `"clear"` on the scan `autodiag clear` saves before it clears; absent for `autodiag scan` |

The `.md` keeps the same raw replies under "Raw replies", so the `.json` can be rebuilt from it, and a saved scan
can be decoded again, without the car, when a later version adds a decoder. Adding these keys did not change scan
schema 1 or the data format version: they are new, optional keys, and readers ignore keys they don't know.

`autodiag triage` reads only these keys and ignores the rest:

- `schema`: whole number; triage refuses a newer one.
- `codes`: `{"stored": [...], "pending": [...], "permanent": [...]}`, trouble codes like `P0171`.
- `dtc_undecoded`: optional list of OBD modes (`"03"` stored, `"07"` pending, `"0A"` permanent) whose codes could
  not be read, or (stored and pending only) that not every ECU answered: the ECUs that answered 0100 are the roster,
  and each must answer with a code list (on J1850 and ISO 9141-2 cars an ECU with no stored codes may stay silent to
  03, so there its own 01 01, lamp off and 0 codes, counts as "none" and the .md says so), or that a scan which stopped part-way (Ctrl-C, the adapter going away)
  didn't read (0A included). Those code lists are unknown or partial, not empty. The .md says "couldn't decode",
  "no ECU answered (codes unknown)", "no answer from TCM (codes unknown)" or "not read (the scan stopped before it was
  read)" on that line, never "none". A permanent (0A) read nobody answered is not listed: the .md says permanent
  codes are not supported (cars before about 2010).
- `mil`: `true`, `false` or `null`, whether the check engine light was on.

## Purchase scorecard

A car you are looking at lives in `listings/<name>/`; the purchase commands take its name (they look in
`listings/`, then `vehicles/`) or its folder. `scorecard.json` holds the car (`vehicle`: year, make, model, VIN,
mileage), the `listing` (price, title status, the seller's claims), `checks` (one per standard check: `id`, `label`,
`status` pending, pass, warn, fail or na, `value`, `detail`), the seller answers and history checklist from
`previsit`, the photo walkthrough from `inspection`, `repairs` and the saved `grade`.

A standard check missing from `checks` (a hand-trimmed file) is added, as `init` makes it, the first time `fill-obd`
or `previsit answer` writes a result for it; it goes at the end of the list.

`vehicle.vin_source` says where `vehicle.vin` came from: `listing` (`init --vin`), `seller`, `title` or `scan` (copied
by `fill-obd` when the scorecard had no VIN). `autodiag scorecard vin <car> <VIN> --source listing|seller|title`
records a VIN with its source (17 letters and digits, no I, O or Q; a North American VIN's check digit must match).
A new VIN or source sets `vin_match` back to pending until `fill-obd` compares again; a hand-set result stays only
when nothing changed. A typed VIN equal to a scanned one (a `scan` copy, or the newest scan's VIN) is recorded with a
warning, also in `--json` as `warning`: check you read it from the listing, title or door sticker, not the scan.
`vin_match` passes only when the scan's VIN equals a `listing`, `seller` or `title` VIN; against a scan copy it stays
pending (compare the title and dash plate). A file without the field counts as a scan copy when its VIN equals the
scan's (pending, and the detail names the `scorecard vin` command), and as the listing's otherwise.

When the VIN's model year (position 10) disagrees with `vehicle.year`, `fill-obd` and `scorecard vin` warn and store
the line as `vin_match.year_warning`. Position 10 repeats every 30 years: no warning when any of its years fits the
listing, or when the VIN names only a year later than the one after the scan.

`permanent_codes` comes from the scan's raw Mode 0A reply, never "none" without one:
- an error or cut-short reply (CAN ERROR, STOPPED, ?, a negative reply such as 7F 0A 22 or 7F 0A 78): pending, unknown;
- ECUs that refuse it (7F 0A 11, 12 or 31): `na`, not supported;
- no reply (NO DATA, a timeout): pending when the car is 2010 or later (it must answer: rescan), `na` when it is
  earlier. The VIN's year decides, else `vehicle.year`; with neither, `na` with "if this car is 2010 or later,
  rescan".

`fill-obd` adds these fields to a check it read (older files without them still render):
- `range`: the good range in one short line ("Good: within ±10%. Worth a look: 10 to 15%. Bad: over 15%."), written
  from the same limits that set the status (`autodiag.purchase.check_info`). Only on a check with a reading.
- `gauge` (checks with a scale: fuel trims, air-fuel ratio, misfires, cam timing, cooling, charging, under load):
  `{min, max, unit, zones: [{from, to, band}], ticks: [{at, label}], readings: [{label, value, text}]}`, the zones
  built from those same limits. `band` is good, warn, bad or none (not judged yet).
- `readings`: labelled readings, `[{label, value, flag}]`, such as "Cyl 3" or "Bank 1 (the side with cylinder 1)".
  `flag` is there only when that reading is outside the good range ("misfiring").
- `monitors` (readiness): `[{id, name, status}]`, one per monitor the car reports.

The purchase report draws each gauge as a small range bar with a marker per reading, and opens each check row on
click to show what the check is, its readings and where the reading came from. That text lives in `check_info.py`, not in the page.

A check the newest scan couldn't read is never "none found":
- never decided: it stays `pending`, and its detail says what wasn't read (for the code checks, "Not read: ...
  stopped before it read the ... codes").
- decided by an earlier scan: it keeps that result and gets a `scan_note`: "<scan> couldn't read ...; kept previous
  result". The mechanic handoff lists it to re-check, never as cleared.
- the clear check's `not_judged` verdict (old counters, but the codes or monitors unread) is unknown the same way.

## config.toml

```toml
[defaults]
vehicle = "2014-honda-accord"  # for commands that read saved files, when they get none; env AUTODIAG_VEHICLE

[voice]
enabled = true                 # speak cues out loud; env AUTODIAG_VOICE (1/0, on/off, true/false, yes/no)

[adapter]
port = "auto"                  # serial port, or auto to search; env AUTODIAG_PORT

[pi]
update = false                 # the Pi looks for a new version once after each boot (raspberry-pi.md); env AUTODIAG_PI_UPDATE
serve = false                  # keep `autodiag serve` running on the Pi (raspberry-pi.md); env AUTODIAG_PI_SERVE

[agent]
pi_command = "claude --remote-control autodiag"  # the Pi's agent session at boot; env AUTODIAG_PI_AGENT
command = "claude"             # the agent `autodiag go` offers to open at the end; env AUTODIAG_AGENT
args = "--plugin-dir {plugin_dir} {prompt}"  # its arguments; env AUTODIAG_AGENT_ARGS

[drive]
mic = "0"                      # the device `drive start --mic` records when given none; env AUTODIAG_DRIVE_MIC
hours = 4                      # the longest a drive log runs; env AUTODIAG_DRIVE_HOURS
cue_minutes = 15               # say once "15 minutes driven. Park when safe."; unset: never; env AUTODIAG_DRIVE_CUE

[serve]
port = 8787                    # the port `autodiag serve` answers on; env AUTODIAG_SERVE_PORT
```

`[drive] mic` is a macOS AVFoundation audio index (default `0`) or a Linux ALSA device (default `default`; a USB mic
on a Pi is usually `plughw:<card>,0`). `autodiag drive mics` lists them. `hours` and `cue_minutes` are numbers above
0; the flags `--hours` and `--drive-cue` win over them.

`[drive.auto]` holds the key-on watcher's thresholds (`autodiag drive auto`). Every key is optional; `autodiag drive
auto settings KEY=VALUE` checks and writes them, and `autodiag drive auto settings` shows them all with their
defaults. They have no env vars. A bad value stops `drive auto run` with exit 4 before it touches the adapter.

```toml
[drive.auto]
poll_s = 5                # read the battery voltage (ATRV) this often while parked
start_v = 13.2            # at or above, with the engine answering 0100: engine running, start (9-16 V)
stop_v = 12.8             # RPM 0 and under this for stop_after_s: stop (under start_v)
stop_after_s = 60         # start-stop cars: 600
no_answer_s = 60          # no new RPM in the log this long: stop (key off, or the logger stalled)
wake_drop_v = 0.15        # this far under the resting voltage ...
wake_polls = 2            # ... for this many polls in a row: the car is waking, ask 0100
probe_tries = 1           # 0100 requests per wake
probe_gap_s = 2
probe_backoff_s = 30      # after a wake with no answer, no new probe for this long
probe_cap_per_h = 4       # most 0100s on voltage drops an hour
probe_every_s = 0         # also ask 0100 this often while parked (0: never; 300 for a smart alternator)
settle_s = 60             # after a stop, ignore voltage drops this long
start_retry_s = 60        # after a failed `drive start`
confirm_cap_per_h = 6     # most unanswered 0100s an hour asking whether the car is on
offcheck_every_s = 300    # after a stop with the engine still answering, ask again after this long
charger_check_s = 1200    # a charger's level held: ask 0100 this often anyway
max_restarts = 3          # restarts in a row after the log stalled with the engine running
charger_clear_polls = 1   # polls under start_v that end a charger back-off
drive_args = []           # extra `drive start` arguments, for example ["--mic", "plughw:2,0"]
```

In car-diag these were the `auto_drive` object in `.car-diag.json`, with the same keys.

`autodiag go` fills `{plugin_dir}` (the folder that holds `skills/`) and `{prompt}` (the saved prompt's text) into
`args` and starts the agent in the data home. For another agent, set both, for example `command = "my-agent"` and
`args = "{prompt}"`.

Precedence, first found wins: the command's flag, the `AUTODIAG_*` env var, `config.toml`, the built-in default.
Every key is optional. Keys autodiag does not know are ignored, so a config written for a newer build still loads.
A key of the wrong type (`enabled = "yes"`) is an error that names the file and the key.

## Moving from car-diag

`autodiag migrate <old-checkout>` moves a car-diag checkout into the data home, setting the data home up first if
it is missing. It only reads the old checkout.

- Every file under `<old-checkout>/vehicles/<car>/` is copied to the same place under `vehicles/<car>/`, empty
  folders included. A file already in the data home is never replaced: if its content differs, the data home's copy
  stays and migrate names it. Nothing is deleted. Links, special files and stray files at the top of `vehicles/`
  are skipped, counted and named in a note. migrate refuses a data home that reaches into the old checkout, by its
  location or through a link.
- `voice` in `.car-diag.json` becomes `enabled` under `[voice]` in `config.toml`. migrate writes `config.toml` only
  when it is missing or still exactly what `autodiag init` wrote; otherwise it says what line to add. `sync` and any
  other key are dropped with a note.
- It prints the file count per car in the old checkout and in the data home, and fails if any old file is missing
  from the data home or a folder could not be read. Run it again after fixing the cause; it copies only what is missing.
- For each `CAR_DIAG_*` env var that is set it prints the `AUTODIAG_*` name to use instead, or that there is none.
  It never prints their values.

The old env vars, one for one:

| Old env var | New setting | Its env var |
| --- | --- | --- |
| `CAR_DIAG_VOICE` | `[voice] enabled` | `AUTODIAG_VOICE` |
| `CAR_DIAG_VEHICLES` | the data home | `AUTODIAG_HOME` |
| `CAR_DIAG_MIC` | `[drive] mic` | `AUTODIAG_DRIVE_MIC` |
| `OBD_PORT` | `[adapter] port` | `AUTODIAG_PORT` |
| `CAR_DIAG_UPDATE` (`main` or `off`) | `[pi] update` (`true` or `false`; new releases, not `git pull`) | `AUTODIAG_PI_UPDATE` |
| `CAR_DIAG_NO_PULL` | `[pi] update = false` | `AUTODIAG_PI_UPDATE` |
| `CAR_DIAG_RC_NAME` | the session name inside `[agent] pi_command` | `AUTODIAG_PI_AGENT` |
| `CAR_DIAG_CONFIG` | none: settings live in `config.toml` in the data home | |

The old drive flags `--hours` and `--drive-cue` also have settings now: `[drive] hours` and `[drive] cue_minutes`.
The Pi's services and scripts moved to `autodiag pi`: see [raspberry-pi.md](raspberry-pi.md).

## Personal data

The data home is the owner's and never enters the code repository. Anything autodiag prints shows only the last 6
characters of a VIN.
