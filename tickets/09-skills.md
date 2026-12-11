id: 9
title: Skills, templates and Claude plugin wrapper
release: 0.1
status: done (2026-12-11; qa passed after fixes; two-harness run is a manual step for Scott)
depends_on: 4, 5, 6, 7, 8, 9b

## Scope
- Port the 13 skills to `skills/` in the Agent Skills format: when and why only, flags come from `--help`,
  harness-neutral wording.
- `templates/AGENTS.md` and `templates/CLAUDE.md`.
- `.claude-plugin/` manifest and marketplace pointing at `skills/`.

## Done when
Harness-word check green; one skill run end to end in Claude Code and one other harness.

- From slice 6 (2026-12-11): data/briefs.json lists every skill as `planned`. Move each to `skills` as it lands;
  test_brief.py's `test_each_skill_shows_its_briefs` then runs (it skips while skills/ is missing).

## Built (2026-12-11)
- 13 skills in `skills/`, each a `SKILL.md` plus `reference.md` (test-drive: `inspection.md`). They name the
  `autodiag` commands and never restate flags.
- The templates `init` writes stay in `src/autodiag/templates/` (one copy, not a second `templates/` folder);
  AGENTS.md gained an unknown-is-never-none rule and a Skills section.
- `.claude-plugin/plugin.json` and `marketplace.json` (names match the lines `autodiag init` prints).
- briefs.json: every skill moved from `planned` to `skills`; `brief check` knows the new command names.
- `tests/test_skills.py`: frontmatter, commands exist, no flags, read-only wording, harness words, templates,
  manifests.

## Manual step left (needs a person)
Run one skill end to end in Claude Code and in one other harness (for example an agent that reads AGENTS.md):
1. `autodiag init` a scratch data home; install the plugin from a local checkout
   (`/plugin marketplace add <path to checkout>`, then `/plugin install autodiag@ai-auto-diagnostics`).
2. Ask "check engine light is on" against the fake or demo car; confirm the check-engine skill loads, runs
   `autodiag triage`, shows `autodiag brief idle-2500` before the first log, and never clears codes.
3. Repeat in the other harness, pointing it at `skills/` (or its own skills folder) from the data home.
