---
id: 52
title: "The Pi runs `autodiag serve` by itself"
release: next
status: built 2026-12-30 with systemctl faked; needs the real Pi
depends_on: 48, 49
---
## Why
The phone app needs the gauge server running whenever the Pi is on, without anyone starting it.

## Scope
1. A user service `autodiag-serve.service`, next to the agent and the key-on watcher. It restarts when it stops, except on
   exit 2 or 4, and runs at lower priority than the logger.
2. Off unless asked for: `[pi] serve = true` in `config.toml` makes `autodiag pi install` add it; false or missing
   takes away one an earlier install wrote. Running install again keeps the choice, with or without a vehicle.
3. `pi status`, `pi uninstall`, the list of installed files and the restart line `pi update` prints all know about it.
4. docs/raspberry-pi.md and docs/phone-server.md: turning it on, checking it with `autodiag serve --once`, turning it
   off, and an owner's section on Tailscale: install, sign in, HTTPS, `tailscale serve`, and how to undo each. It says
   that HTTPS puts the Pi's name and the network's name on a public list for good. autodiag never runs Tailscale itself.

## Done when
- Install with the setting on, off, turned from on to off, and run twice does what the scope says, on a temporary home
  with `systemctl` faked.
- Uninstall leaves nothing of it behind.
- A server that can't start (port taken) shows in `pi install` and `pi status`, and the logger and watcher run on.
- On the real Pi: it is up after a reboot, and a drive's gauges show in `autodiag serve --once`. Needs the Pi.
