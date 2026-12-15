id: 12
title: Release workflow
release: 0.1
status: done (0.1.0 published to PyPI 2026-12-15; Test PyPI dry run skipped, owner)
depends_on: 2

## Scope
- GitHub Actions release workflow with PyPI trusted publishing (no stored token). Each real release waits for
  the owner's yes.
- Re-check that the PyPI name `ai-auto-diagnostics` is still free (open question 3).

## Done when
Test PyPI upload works.
