# 17. Old command names in hints

status: open (found by slice 10 qa, 2026-12-11)

`autodiag fix-check status` tells the user to run `obd_tool scan` and mentions "lean_check when it lands". These are
the old repo's names. Same text at `src/autodiag/analysis/fix_check.py` (about lines 423, 497, 833),
`analysis/clear_check.py` (about 315) and `analysis/evap_check.py` (about 865): `./diag <v> obd_tool scan`.

Done when: every hint names the real command (`autodiag scan --vehicle <v>`), a test fails if `obd_tool`,
`./diag` or `lean_check` appears in `src/`, and the README demo walk shows only real commands.
Also covers the ~90 old-name hints parked from slice 5.
