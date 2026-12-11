"""Where the skills are: inside the installed package (the wheel ships `skills/` as `autodiag/skills/`), or the
`skills/` folder of a source checkout."""

from __future__ import annotations

from pathlib import Path

PACKAGED = Path(__file__).resolve().parent / "skills"
CHECKOUT = Path(__file__).resolve().parents[2] / "skills"


def skills_dir() -> Path | None:
    """The skills folder, or None when neither copy is there."""
    for path in (PACKAGED, CHECKOUT):
        if (path / "check-engine" / "SKILL.md").is_file():
            return path
    return None
