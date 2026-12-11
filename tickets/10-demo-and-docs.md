id: 10
title: Demo car and docs
release: 0.1
status: done (2026-12-11; qa passed after fixes; fresh macOS account run is a manual step for Scott)
depends_on: 7, 9

## Scope
- `examples/demo-car/`: sanitized, VIN masked to the last 6.
- README (install, `init`, plugin lines, safety), `SAFETY.md` (old ground rules 1 to 3), `CONTRIBUTING.md`,
  `docs/adapters.md`.

## Done when
A fresh macOS user account goes from install to a demo-car report with the README only.

## Notes (slice 10 build)
- `examples/demo-car` is a made-up car (invented make and model, fake VIN on the allow-list), written by
  `examples/make_demo_car.py`. `examples/demo-car-file.md` is the car file `autodiag report` must make from it.
- `tests/test_demo_car.py` runs the README's walk block as written in a clean HOME and checks the demo folder
  matches its script, so the demo and the README can't drift from the code.
- Checked by the builder: the README walk, followed literally from a local clone in a scratch HOME with a clean
  venv (`pip install .`, Python 3.14), and the walk block again with a wheel built in scratch in another clean venv
  (Python 3.13). Both ended with the expected car file.
- Manual step for Scott: the "fresh macOS user account" check. Make a new macOS user, follow the README only, and
  confirm it ends with "Same as the expected car file." A new Mac's own `python3` is older than 3.11, so the README's
  Python step is the part to watch. The clone URL works only once the repo is reachable from that account.
