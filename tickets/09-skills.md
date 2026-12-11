id: 9
title: Skills, templates and Claude plugin wrapper
release: 0.1
status: todo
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
