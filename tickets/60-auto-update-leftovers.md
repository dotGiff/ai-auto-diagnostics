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

## Done when
- A test shows 1 and 2 failing first, then passing; 3 is explained or fixed.
