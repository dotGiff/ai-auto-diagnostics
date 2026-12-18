"""Audit B-10: hand-fed files (scorecard.json, fixes.json, parts.json) are replaced in one step, so a write cut
short (a kill, a crash, a full disk) leaves the old file whole. Made-up data only."""

import json
from pathlib import Path

import pytest

from autodiag.analysis import fix_check, parts
from autodiag.purchase import scorecard

REAL_WRITE = Path.write_text


def half_then_fail(self, text, *a, **kw):
    """Path.write_text that writes half the text, then fails as a full disk would."""
    REAL_WRITE(self, text[: len(text) // 2], *a, **kw)
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize(
    "name,save",
    [
        ("scorecard.json", lambda d: scorecard.save(d, {"checks": [], "note": "new " * 50})),
        ("fixes.json", lambda d: fix_check.save_fixes(d, {"schema": 1, "fixes": [{"part": "new " * 50}]})),
        ("parts.json", lambda d: parts.save_record(d, {"part": "coil", "date": "2026-12-10", "note": "x" * 200})),
    ],
)
def test_a_cut_write_leaves_the_old_file(tmp_path, monkeypatch, name, save):
    old = {"schema": 1, "checks": [], "fixes": [], "lookups": [], "note": "old"}
    (tmp_path / name).write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(Path, "write_text", half_then_fail)
    with pytest.raises(OSError):
        save(tmp_path)
    monkeypatch.undo()
    assert json.loads((tmp_path / name).read_text(encoding="utf-8")) == old
    assert [p.name for p in tmp_path.iterdir()] == [name]  # no temp file left behind
