---
id: 61
title: "The Pi looks for an update when its network connects"
release: next
status: in progress
depends_on: 59
---
## Why
On a real Pi (2027-01-01) the look a minute after boot gave up offline after 6 minutes; the phone's hotspot came up at 8.
In a car the hotspot is often late, so the Pi would miss its look at most boots. The owner asked for the look to run on
the connection event instead of after a fixed wait.

## Scope
1. Each boot, the look runs as soon as the network connects, however late. No timer, and no repeated asking over the
   network while it waits: it listens for the connection event. `nmcli monitor` does that for a normal user, checked on
   the Pi (NetworkManager 1.52, Debian 13). No root, no system files, no password.
2. One answered look per boot, as before. A connection where PyPI didn't answer (hotspot dropped, no internet behind
   it) doesn't count: the next connection event tries again.
3. Already connected when it starts: look right away.
4. The clock: the Pi has none of its own, so wait for it to be set before asking, as now.
5. No NetworkManager or `nmcli`: fall back to something cheap that still waits for the connection, and say which.
6. A drive, the download, the switch, disabled services, `--check` and `autodiag pi update` behave as in ticket 59.
7. A Pi with 0.8.0 and `update = true` gets this by itself with the update; the old timer doesn't stay behind.
8. `pi status` says when it is still waiting for a connection. `uninstall` and `update = false` leave nothing running.

## Done when
- Tests: connected at start; connects late (hours); connects, drops before the answer, connects again; several events
  close together give one look; `nmcli` missing, ending or NetworkManager restarting; clock not set; off and uninstall;
  an upgrade from 0.8.0's timer.
- Tried in a container with real systemd and NetworkManager or a faithful stand-in for its events.
- On the Pi: restarted with the hotspot off, turned on after 10 minutes, and the look runs then.
