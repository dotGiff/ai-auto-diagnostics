# 18. `autodiag car new`: create your own car's folder and profile

status: done (2026-12-11)

Today a car you own needs two manual steps (README "Your own car", steps 1 and 2): `mkdir ~/autodiag/vehicles/<name>`,
then copy `examples/demo-car/profile.md` and edit it. No command or skill does it. (`autodiag scorecard init` and the
`car-intake` skill make a car under `listings/`, for a car being considered, not an owned one.)

Add `autodiag car new <name> --year Y --make M --model N [--trim T] [--vin-ending XXXXXX] [--json]`:
- Creates `vehicles/<name>/` in the data home and writes `profile.md` in the same format as the demo car
  (Year, Make, Model, VIN ending).
- Refuses to overwrite an existing car or profile, and says so (exit 4, the error names the fix).
- Accepts only the last 6 VIN characters. A full 17-character VIN is rejected with an error that says to pass the last
  6. Never writes a full VIN (personal-data rule).
- Offers to set `[defaults] vehicle` in `config.toml` only when asked (`--set-default`); never changes it silently.
- `<name>` defaults to `<year>-<make>-<model>` lowercase with hyphens when omitted.
- Unknown values stay unknown: an omitted field is written as "not set", never blank or "none".
Optional, after the command works: `autodiag scan` on a car with no folder offers the same creation from the VIN it
reads (last 6 only).

Done when: tests cover create, repeat (refuses), full VIN (rejects), name default and `--set-default`; the README
"Your own car" steps 1 and 2 become one command; `docs/commands.md` is regenerated (`docs_gen`); a skill or
`AGENTS.md` template line says to use it; the personal-data check still passes.
Needs no adapter. Small slice.

Not done: the optional `autodiag scan` offer to create a car with no folder (left for a later ticket).
