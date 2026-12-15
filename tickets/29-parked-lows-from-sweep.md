---
id: 29
title: Low findings parked from the 2026-12-14 bug sweep (15, 21-24, 16, 17, 28)
release: 0.1
status: done
depends_on: 16 17 22 24
---
## Scope
All low. None turns unknown into none or a pass. Pick up after 0.1 tickets, or fold into slice 11 testing.

**Wording (ticket 16 readers)**
- Scorecard: stored complete and empty, pending silent, says "codes unknown" for stored too. Should say stored none, pending unknown.
- Report car file: "Stored: not read (unknown)" when the stored reply partly decoded; triage and scorecard show the codes read (also on main).
- Clear-check evidence: "permanent codes with no stored code can't be checked" when only pending is unknown (also on main).
- cue --stats: "Stored codes unreadable" when no ECU answered; others say "no ECU answered".
- Garbled PCM reply plus silent TCM names only the garbled reply (`code_gaps` gives one cause per list).
- converter_gate, misfire, cat_check, evap_check, fix_check still say "couldn't decode" for a silent module; pass the scan record to `unreadable_text`.
- Scan record keeps `ecus.<silent>.stored = []` for a module that did not answer (data-format change).

**Command-name guard (ticket 17)**
Not caught: commands without backticks, `"".join([...])`, `+=` across statements, single-quoted spans, an f-string whose command name is `{}`, and backtick spans wrapped across two markdown lines. All current hints are valid.

**Purchase (tickets 22, 24)**
- History checklist writes "Records: <area>" for a symptom issue; reads oddly.
- Year check runs only on a scan VIN or `scorecard vin`, not on `init --vin`.
- Scorecard `--json` and fill-obd text show the full scanned VIN in `vin_match.value` (existing behaviour). Decide before public: last 6 only?
- Scan-copy warning compares only the newest scan.

**Other**
- fill-obd auto-picks only `scan_*.md`; the shipped demo car (.json only) gets "scan: none".
- `inspection plan` on the demo car has 0 photo steps.
- Personal-data block list: terms split across a path separator, Unicode look-alikes, whitespace-only terms, duplicate terms not flagged; a duplicate TOML table named after a term echoes it in the parse error.

## Done when
Each item fixed with a test, or closed with a reason in this file.

## Result (2026-12-15)
Tests are in `tests/test_parked_lows.py` unless named otherwise.

**Wording (ticket 16 readers)**
- Scorecard stored none, pending unknown: fixed (`test_scorecard_says_stored_none_pending_unknown`).
- Car file with a partly decoded stored reply: fixed (`test_report_car_file_shows_the_codes_a_broken_reply_gave`).
- Clear-check evidence with only pending unknown: fixed
  (`test_clear_check_evidence_with_only_pending_unknown_keeps_the_permanent_check`).
- cue --stats with no ECU answering: fixed (`test_cue_stats_says_no_ecu_answered`).
- Garbled PCM reply plus silent TCM: fixed, `code_gaps` names both
  (`test_code_gaps_names_a_broken_reply_and_a_silent_module_together`, `..._cue_stats_..._names_both`,
  `..._scorecard_..._names_both`).
- converter_gate, misfire, cat_check, evap_check, fix_check: fixed, each names the cause from `code_gaps`
  (`test_analysis_readers_name_the_silent_module`, `test_converter_gate_names_the_silent_module`,
  `test_fix_check_names_the_silent_module`).
- `ecus.<silent>.stored = []`: closed. Changing the scan record format is out of scope, and nothing reads that
  list as "none": `dtc_undecoded` plus the raw 0100 and 03/07 replies already mark the list unknown, and every
  reader goes through `code_gaps`. An added marker would only repeat what `silent_ecus` derives.

**Command-name guard (ticket 17)** (`tests/test_command_names.py`)
- Single-quoted spans, bare commands ("autodiag " plus a real command word, to the end of the clause), and
  backtick spans wrapped across two markdown lines: fixed (`test_the_guard_reads_single_quoted_and_bare_commands`,
  `test_the_guard_reads_a_backtick_span_wrapped_across_markdown_lines`, `test_the_bare_check_skips_prose_and_unknown_words`).
- `"".join([...])` and `+=` across statements: closed. Following them means data flow through the code, not reading
  one string expression; no hint is built that way today.
- f-string whose command name is `{}`: fixed (QA round). The guard passes it only if some command takes every option
  in it (`test_the_guard_checks_options_when_the_command_name_is_a_hole`).

**Purchase (tickets 22, 24)**
- History checklist for a symptom issue: fixed, "Any repair for <area>"
  (`test_history_checklist_asks_about_repairs_for_a_symptom`).
- Year check on `init --vin`: fixed (`test_init_vin_runs_the_year_check`).
- Full scanned VIN in `vin_match`: fixed, value and detail show `…` plus the last 6; an older scorecard is cut on
  load and in `scorecard --json`; `vehicle.vin` stays whole (`test_scanned_vin_shows_the_last_6_only`,
  `test_a_mismatched_vin_detail_shows_the_last_6_only`, `test_an_older_scorecard_with_a_whole_vin_prints_the_last_6`).
- Scan-copy warning on the newest scan only: fixed, every scan (`test_scan_copy_warning_checks_every_scan`).

**Other**
- fill-obd on a .json-only scan: fixed (`test_fill_obd_picks_a_json_only_scan`).
- `inspection plan` on the demo car: fixed, the plan adds the standard checks a trimmed scorecard lacks
  (`test_inspection_plan_on_the_demo_car_has_photo_steps`).
- Block list (`tests/test_check_personal_data.py`): Unicode look-alikes fixed with NFKC plus casefold
  (`test_a_full_width_look_alike_of_a_term_fails_and_is_masked`, `test_a_look_alike_written_in_the_list_matches_plain_text`);
  blank term is an error (`test_a_blank_term_is_a_usage_error`); repeated term warns
  (`test_a_repeated_term_warns_by_number_and_still_checks`); TOML errors print only the line
  (`test_a_toml_error_never_echoes_a_table_name`).
- Soft hyphens and zero-width characters are dropped before matching (QA round,
  `test_soft_hyphens_and_zero_width_characters_are_ignored`); masking is one pass, so a term never rewrites another's
  "term N" (`test_masking_never_rewrites_its_own_term_n`); a `--blocklist` path holding a term prints masked
  (`test_a_blocklist_path_holding_a_term_prints_masked`).
- Confusables from other scripts (a Cyrillic "о" for a Latin "o"): closed. NFKC leaves them as they are, and folding
  them needs the Unicode confusables table, a new data file to keep current; the block list is a backstop for the
  owner's own words, which are typed, not crafted to slip past it.
- Terms split across a path separator: closed. Terms match as written; add the separated form ("make/model") as its
  own term if a folder layout could split one. Joining path parts would flag ordinary folder pairs.

**QA round (2026-12-15)**
- `inspection plan` names each check it adds ("added check: <id> (pending)"), lists them as `added_checks` in
  --json, and its help says so (`test_inspection_plan_names_each_check_it_adds`,
  `test_inspection_plan_json_lists_added_checks`, `test_inspection_plan_help_says_it_adds_missing_checks`).
- evap's per-list line names the silent module (`test_evap_per_list_line_names_the_silent_module`,
  `test_evap_per_list_line_with_a_broken_reply_and_a_silent_module`); misfire's next step follows the cause
  (`test_misfire_next_step_follows_the_cause`, `test_misfire_next_step_for_a_broken_reply_keeps_decode_wording`).
- Bare `autodiag <cmd>` is checked only when the next word is an option or a subcommand
  (`test_the_bare_check_skips_prose_and_unknown_words`, prose case added).
- VIN: `scorecard set vin_match --value <VIN>` is masked in output and storage
  (`test_scorecard_set_vin_match_masks_a_full_vin`); a new VIN with the same last 6 says it differs before them
  (`test_scorecard_vin_change_says_it_differs_before_the_last_6`); `init --vin` is validated like `scorecard vin`
  (`test_init_vin_is_validated_like_scorecard_vin`, `test_init_vin_is_stored_upper_case_without_spaces`).
