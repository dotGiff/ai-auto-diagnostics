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

## Done when
- A test shows 1 and 2 failing first, then passing; 3 to 5 are explained or fixed.
