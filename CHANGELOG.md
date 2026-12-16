# Changelog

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
