---
id: 49
title: "The key-on watcher never starts a drive on the Pi: the port always looks busy"
release: next
status: built 2026-12-30; not tried on the Pi yet
depends_on: none
---
## Why
Under systemd the watcher logs "The adapter port is in use by another program" on every poll, never reads a voltage and
never starts a drive. `port_busy()` in `drive/auto.py` counts a process of this user whose `/proc/<pid>/fd` can't be
read as holding the port, and systemd's `(sd-pam)` is always such a process.

## Scope
1. A process that can't be looked into doesn't count as holding the port. The adapter lock and the exclusive open
   already keep two programs apart, and a failed open is already handled.
2. `autodiag drive auto` status and `autodiag pi status` (whichever shows the watcher) say when the watcher is running
   but can't reach the adapter, and why, so a day without logs is visible.

## Done when
- A made-up `/proc` with an unreadable process owned by the user reads as free; one that really holds the port reads as
  busy, also when an unreadable one is listed first.
- A watcher test goes from that `/proc` to a started drive.
- The status shows the reason when the port really is held.
