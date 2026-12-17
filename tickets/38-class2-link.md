---
id: 38
title: Module link over J1850 VPW (GM Class 2)
release: 0.3
status: done 2026-12-17 (fake truck only; real truck in ticket 40)
depends_on: none
---
## Why
Generic scans already work on J1850 VPW cars. Everything maker-specific (module link, make profiles, module codes,
maker reads) is CAN 11-bit only: the guard takes 3-hex IDs, the link uses ATSH/ATCRA/ATTP. GM full-size trucks
before about 2007 talk GM Class 2 (J1850 VPW), so no GM module beyond the generic engine answer is reachable.

## Scope
1. A make profile can declare a Class 2 bus: module addresses are one byte (`10` PCM, `28` EBCM ...), the request
   header is `6C <addr> F1`, the receive filter is `AT SR <addr>` style. Profile validation checks the forms.
2. The link learns the J1850 steps: `AT SP2` check by `ATDPN`, `AT AL`, `AT SH 6C xx F1`, `AT SR xx`, and restores
   `AT SH 68 6A F1`, no receive filter, headers as before, on every exit (normal, error, Ctrl-C), like the CAN link.
3. Reply parsing for Class 2 physical replies: one frame per line, no ISO-TP, several frames per answer; a `$19`
   list ends on code 0000 status FF.
4. Guard: Class 2 services are allowed only as a profile's named reads (`$19`, `$22 hi lo 01`, `$3C`, `$12`, `$3F`
   to FE, `$20`). `$28`, `$A0`-`$A5`, `$23`, `$2A`/`$2C`, `$10`, `$27`, `$3B`, `$34`-`$37`, `$11`, `$04`, `$14`
   refused with a reason. `$AE` stays refused here (ticket 41 opens it through its own checked path).

## Rules
- Fixtures are made up, never a real car's data. Do not use the "kestrel" fixture. Facts from the research notes are
  cited, no tables copied from forums, PcmHammer (GPL) or OBDb (CC BY-SA).
- CAN behaviour and every existing test unchanged.

## Done when
- A fake Class 2 car answers module reads through the link, with tests for the restore on every exit path.
- Guard tests refuse each listed service on Class 2 and allow only named reads.
- Full suite, ruff, personal-data check green.

## As built (2026-12-17)
- Receive filter is `AT SR F1` (the ELM327 filters on the target byte, and replies go to the tool, F1); the module is
  checked in software. `AT SR <addr>` as first written would drop every reply.
- Protocol checked with `ATDPN` (must be 2); no `ATSP2`. `AT NL` added to the restore to undo `AT AL`.
- `$12` and `$3F` are not enabled: no confirmed request form yet. Ticket 40 can add them.
