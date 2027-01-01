---
id: 60
title: "Updates on the Pi: small leftovers from the trials"
release: later
status: open
depends_on: 59
---
## Scope
Found in the last trial of ticket 59 (2026-12-31, commit be6b8fe). None stops the Pi or its updates for good.
1. uv stopped alone (power stays on) while it removes the old version: `pi status` says the new version couldn't be
   installed until the next look, though it runs. `_upgrade` in `pi_update.py` tries uv twice, but `_drop_leftovers`
   runs only before the first try. The same can leave a dependency's old folder there until the next update.
2. After a failed switch and then an older, fixed version installed by hand, status keeps the old failure until the
   next boot.
3. When the 3 tries of one boot are used up, status says the next look switches; only a boot or `pi update` does.
4. A service that heals, is looked at, and crashes again: status shows the service's trouble, but `pi update` only says
   "up to date".
5. `pi update` run during a boot switch gave an unexpected ImportError once.

## Done when
- A test shows 1 to 4 failing first, then passing; 5 is explained or fixed.
