---
id: 57
title: "Ask which car it was: agent, alert stream and phone"
release: next
status: done, not tried on a real car, a Pi or a phone
depends_on: 55
---
## Scope (design decision D6)
`car_question` in `drive status`, `drive stop`, `brief` and `next show`; one WATCH line in the alert stream; the phone
server's `car: null` and `message`. Nothing is spoken while driving; one short sentence when the drive ends.
The app agreement has the rules (agreed 2026-12-30):
- `gauges_id` changes whenever `car` changes, `null` to a name included.
- Within one `drive.id`, `car` never goes from one name to another. A name is sent only when it is sure.
- In `live`, `message` starts with "Live" and stays short: "Live. I don't know this car yet. Answer after the drive."
- `serve --demo` gets a scene where the car is unknown and then named, so the app can be tested without a car.

## Done when
- Each place shows the question for a held drive and stops showing it once answered.
