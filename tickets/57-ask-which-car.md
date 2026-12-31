---
id: 57
title: "Ask which car it was: agent, alert stream and phone"
release: next
status: waiting on 55
depends_on: 55
---
## Scope (design decision D6)
`car_question` in `drive status`, `drive stop`, `brief` and `next show`; one WATCH line in the alert stream; the phone
server's `car: null` and `message`. Nothing is spoken while driving; one short sentence when the drive ends.
The two additions to the app agreement need the app PM's OK first.

## Done when
- Each place shows the question for a held drive and stops showing it once answered.
