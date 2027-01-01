---
id: 59
title: "The Pi updates itself when a new version is released"
release: next
status: built, waits for the real Pi
depends_on: 33
---
## Why
Every release needs `autodiag pi update`, `autodiag pi install` and a restart by hand. `[pi] update = true` only
upgrades at boot, upgrades even while a drive is being logged, and leaves the watcher and the phone server on the old
version. It should do the whole job, with nobody there.

## Scope
With `[pi] update = true` (still off by default), the Pi follows releases on PyPI:
1. **Look:** once, soon after boot (owner, 2027-01-01: no look every 30 minutes), ask PyPI whether there is a newer version. Offline or an error is
   normal: say so in the log and try at the next boot. Nothing about the car or the user is sent.
2. **Download, any time:** fetch the new version into a folder of its own and run its `--version` there, so a release
   that can't start on this Pi is never switched to. This may happen during a drive, at the lowest priority. It touches
   nothing that is installed.
3. **Switch, never during a drive:** install from what was downloaded, without needing the internet. It takes seconds.
   The chances to switch: right away when no drive runs, at the next boot before the watcher starts, and
   `autodiag pi update`. The Pi often runs on car power, so it can lose power as soon as a drive ends: the switch
   at boot has to work. A drive that starts just then must still be logged.
4. **Then the rest:** `autodiag pi install` from the new version (new units, keeping the choice of `--no-drive`), and a
   restart of the watcher and the phone server. The agent session is left alone: it is a chat somebody may be using,
   and each command it runs is the new version already.
5. **Say what happened:** one log line per change, `autodiag pi status` shows the version, the last look, a version that
   is waiting for a drive to end, and the last failure with its fix.
6. `autodiag pi update` by hand does the same whole job at once, also with the setting off. If a drive is running it
   says so and downloads; the switch comes after.
7. Turning it on or off: change the setting, run `autodiag pi install`. `uninstall` leaves nothing behind.
8. A Pi that has `update = true` on an older version gets all of this by itself after its next boot upgrade.

9. **For an agent, when the owner asks** (owner, 2027-01-01): `autodiag pi update --check` compares the installed version
   with the newest on PyPI and changes nothing, with `--json`. It works with the setting off, during a drive and on a
   Mac. Then `autodiag pi update` does the update. The text an agent reads first says both.

## Not in scope
- Macs, and installs that aren't `uv tool install` (say why nothing is updated).
- Going back to an older version by itself.

## Done when
- Fake `uv`, `systemctl` and PyPI tests cover: newer, same, offline, a release that doesn't start, a pinned install that
  uv won't move, a drive running, a drive that starts during the switch, power lost at each step, two runs at once,
  `--no-drive`, no phone server, setting on then off, uninstall.
- A real `uv tool install` in a temporary folder goes from an older real release to a newer one with extras kept.
- On the Pi (Scott): a release reaches it with nobody touching it.

## State (2027-01-01)
Built, with the boot-only look and `--check`. Tried in a container with real systemd, uv, pipx and pip: one look per boot,
the way from the real 0.7.0, a drive during the look, and every stop and power cut aimed at the switch recovered. The
commands it prints for pip, pipx and fixed-version installs were run as printed. Left: the last "done when", on the
real Pi. Small leftovers are in ticket 60.
