---
id: 38
title: Module link over J1850 VPW (GM Class 2)
release: 0.3
status: built 2026-12-24 on the fake truck; real truck scan still to do (needs 44)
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

## Reopened: real truck, 2026-12-24
Reads, headers (`6C <addr> F1` out, `6C F1 <addr>` back) and the restore all worked. The `$19` code list did not.

**Fault.** `adapter/link.py:39` has `CLASS2_END = [0x00, 0x00, 0xFF]`, and `classify_class2` accepts no other ending. The
research note behind it was marked confirmed, but on this truck only one module ends that way. Four modules gave
"couldn't read: reply cut short or malformed", so real codes were hidden. Every frame had a valid J1850 checksum, so
none was damaged. The truck's own frames, codes and readings stay out of this public repo.

| Reply shape to `19 D2 FF 00` | Meaning | Shown by 0.4.0 |
| --- | --- | --- |
| `59 00 00 FF` | no codes, end | right |
| `59 <code> <status>`, then `59 00 00 <status other than FF>` | one code, end | unreadable |
| `59 00 00 <status other than FF>` alone | no codes, end | unreadable |
| `59 <code> <status>`, then nothing | one code, no end frame | unreadable |
| `NO DATA` | silent | right |

**Fix**
1. Code `00 00` with any status byte ends the list. It must still be the last frame, and appear once.
2. Codes with no end frame (the airbag module did this): show them and say the list may be incomplete. Ask once more, or listen longer, first.
   Not known: whether that module never sends an end frame or it came too late.
3. Never "no codes" without an end frame. Silence stays "couldn't read".
4. Status bit 0 (`01`) is not in `CLASS2_STATUS_BITS` (`capture/module_codes.py`). Keep the raw byte
   visible; don't guess the meaning.

**Done when**
- Fake modules with ending status `FF` and two other values, and one with no end frame, give the results above. Use made-up codes and
  computed checksums.
- A frame with the wrong length, or a `00 00` frame in the middle, is still unreadable.
- `scan --modules` on a real GMT800 truck reads every module that answers; none says "malformed". Needs ticket 44.
