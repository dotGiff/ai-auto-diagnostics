---
id: 48
title: "`autodiag serve`: live gauges from the drive log for a phone app"
release: next
status: built 2026-12-30 on made-up cars; not tried on a real car or the Pi
depends_on: 47
---
## Why
A phone app should show live gauges while the car runs. A small read-only web server follows the drive log autodiag
already writes and answers the app. It never opens the adapter and sends nothing to the car.

## Scope
1. `autodiag serve [--port 8787]` answers `GET /v1/live` and `GET /v1/gauges` as JSON, on 127.0.0.1 only. Standard
   library only. `[serve] port` in config.toml sets the default port.
2. `autodiag serve --once [gauges]` prints the answer the app would get now, then exits.
3. `autodiag serve --demo [--scene NAME]` runs the same server on a made-up car whose log grows as it runs. Scenes cover
   every state and value case.
4. Each value carries its age and whether the car has given it in this drive, from the log's `read` column (ticket 47).
   Values are the numbers from the log, never rounded. No times of day, VIN, folder paths or user names in any answer.
5. The server finds the running drive by itself, for owned cars and listings, and writes nothing in the data home.
6. One table beside `PIDS` holds each column's label, unit, decimals and dial ends.
7. Docs: the command, and a page describing the two addresses.

Not here: the Pi service, Tailscale, a login, streaming, alerts, chat, or anything that acts on the car.

## Done when
- Tests cover every state and value case, on made-up cars, against real answers from the server.
- A test fails if `serve` opens a port to the car or takes the adapter lock.
- A test plants a full VIN, a home folder path and a user name, and none appears in any answer or error.
- A log without the `read` column still works, with ages unknown.
- A test fails when a `PIDS` column has no entry in the label table.
