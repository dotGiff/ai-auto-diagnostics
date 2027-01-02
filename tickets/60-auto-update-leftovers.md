---
id: 60
title: "Updates on the Pi: small leftovers from the trials"
release: later
status: open
depends_on: 59
---
## Scope
Found in the last trial of ticket 59 (2026-12-31, commit be6b8fe). None stops the Pi or its updates for good.
1. After a failed switch and then an older, fixed version installed by hand, status keeps the old failure until the
   next boot.
2. A service that heals, is looked at, and crashes again: status shows the service's trouble, but `pi update` only says
   "up to date".
3. `pi update` run during a boot switch gave an unexpected ImportError once.
4. `pi update --check` in the first 50 ms or so of a switch, while uv replaces the files, ends in the same ImportError
   ("This is a bug") or "command not found". The update finishes, and asking again works (trial of bfa7762, 2027-01-01).
5. `pi uninstall` while the agent service still waits for the internet at boot: systemd lists
   `autodiag-agent.service` as failed until the next boot (trial of ticket 61, 2027-01-01).
6. For the 1 to 2 seconds between a late connection and its look, `pi status` says it couldn't look yet: `status()`
   shows that whenever the service waits and a route is up, also when no look failed since. And after 5 cut downloads
   it doesn't say that the next boot tries again (retest of ticket 61, 2027-01-01).

## Done when
- A test shows 1 and 2 failing first, then passing; 3 to 6 are explained or fixed.
