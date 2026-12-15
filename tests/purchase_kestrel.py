"""The Kestrel fixture as the purchase tests need it: the same car with a masked VIN that keeps a known part.

tests/fixtures/kestrel was sanitized to its maker code only (`3FA` and 14 stars). That is too little for the
mechanic handoff to tell the scan is this car (it needs 6 shared characters) or for a page to find it to mask, so
these tests run on a copy whose scorecard and scans carry `3FAFAKE0XCR******` instead: a made-up known part, no
last 6, the shape the old repo's example had. Not a test module (no `test_` prefix).
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from functools import cache
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "fixtures" / "kestrel"
SANITIZED_VIN = "3FA**************"
MASKED_VIN = "3FAFAKE0XCR******"


@cache
def kestrel() -> Path:
    """A read-only-by-convention copy of the Kestrel fixture with MASKED_VIN; removed when the test run ends."""
    root = Path(tempfile.mkdtemp(prefix="purchase-kestrel-"))
    atexit.register(shutil.rmtree, root, True)
    dst = root / "2012-ford-kestrel"
    shutil.copytree(SOURCE, dst)
    for p in [dst / "scorecard.json", *(dst / "scans").glob("scan_*")]:
        p.write_text(p.read_text(encoding="utf-8").replace(SANITIZED_VIN, MASKED_VIN), encoding="utf-8")
    return dst
