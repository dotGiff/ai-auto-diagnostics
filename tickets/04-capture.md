id: 4
title: capture/
release: 0.1
status: done (qa passed 2026-12-08; no-obd test guard fixed after)
depends_on: 3

## Scope
- `capture/`: scan, log, live, module, discover, clear, leak hunt, cue, photo (`[photo]` extra).
- `makes/`: Ford profile and DID tables as data.
- `scripts/sanitize_fixtures.py`: swap every VIN for a fake with a valid check digit, same fake for the same real VIN;
  add the fakes to `scripts/personal-data-allowlist.toml`.
- Fix old issue #101 (enhanced and drive logs lose rows) with a test.

## Done when
Old capture tests pass on sanitized fixtures; ticket #101 (enhanced and drive logs lose rows) fixed with a test.

## Notes
- Ported CSV logs may trip the lat/long rule if two adjacent columns both carry 5+ decimal places. Tune the rule or
  the allow-list here if that happens; don't skip fixture folders.
