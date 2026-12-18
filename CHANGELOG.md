# Changelog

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
