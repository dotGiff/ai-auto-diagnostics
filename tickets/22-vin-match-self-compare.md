id: 22
title: VIN check passes against a VIN copied from the car's own scan; no year check
release: 0.1
status: done (2026-12-14, on branch slice-28-21-22-24)
depends_on: none

## Scope
Found on a test drive of an SUV (2026-12-12), listing entered as a 2014 with no VIN.
`scorecard fill-obd` (`purchase/scorecard.py`, about lines 433 to 449): on the first fill the listing has no VIN, so
it copies the scan's VIN into `vehicle.vin` and leaves `vin_match` pending. On the next fill it compares the scan
VIN with that copy and sets pass, "The car's computer reports the same VIN as the listing". Nothing on the listing
or the title was ever compared. The year mismatch (VIN decodes as 2009, listing says 2014) went unflagged; I
caught it by hand with `nhtsa decode`.

1. Keep where `vehicle.vin` came from (listing, seller, scan). Pass `vin_match` only against a listing, seller or
   title VIN, never against a VIN taken from a scan.
2. When the VIN is read, compare its model-year character (position 10) with `vehicle.year` and warn on a mismatch
   ("VIN says 2009, listing says 2014: the model research may be for the wrong car"). Offline, no NHTSA call
   needed.

## Done when
Two fills from a scan on a listing with no VIN leave `vin_match` pending; a listing VIN that matches passes; a
year mismatch between the VIN and the listing warns with both years named.
