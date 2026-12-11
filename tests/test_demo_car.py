"""The demo car and the README walk. The walk block in README.md runs as written, in a clean HOME, and its report
must equal examples/demo-car-file.md, so neither the demo nor the README can drift from the code."""

import filecmp
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
MARKER = "<!-- tests/test_demo_car.py runs the next block as written. Keep it runnable. -->"


def _walk_block() -> str:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert MARKER in readme, "README lost the demo walk marker"
    m = re.match(r"\s*```\n(.*?)```", readme.split(MARKER, 1)[1], re.S)
    assert m, "no code block right after the demo walk marker"
    return m.group(1)


def _generator():
    spec = importlib.util.spec_from_file_location("make_demo_car", EXAMPLES / "make_demo_car.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_demo_car_matches_its_generator(tmp_path):
    out = tmp_path / "demo-car"
    _generator().write(out)
    checked_in = EXAMPLES / "demo-car"
    assert _tree(out) == _tree(checked_in)
    for rel in _tree(out):
        assert filecmp.cmp(out / rel, checked_in / rel, shallow=False), f"{rel} differs: rerun make_demo_car.py"


def test_demo_car_shows_only_the_last_6_of_its_vin():
    vin = _generator().VIN
    assert (EXAMPLES / "demo-car-file.md").read_text(encoding="utf-8").count(vin) == 0
    assert vin not in (EXAMPLES / "demo-car" / "profile.md").read_text(encoding="utf-8")
    assert vin not in (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_readme_demo_walk_runs_as_written(tmp_path):
    bindir = Path(sys.executable).parent
    if not (bindir / "autodiag").exists():
        if os.environ.get("AUTODIAG_SKIP_README_WALK") == "1":
            pytest.skip("AUTODIAG_SKIP_README_WALK=1")
        pytest.fail(f"no autodiag in {bindir}: run `pip install -e .` (or set AUTODIAG_SKIP_README_WALK=1 to skip)")
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("AUTODIAG_HOME", "AUTODIAG_PORT")}
    env.update(HOME=str(home), PATH=f"{bindir}{os.pathsep}{env.get('PATH', '')}")
    proc = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", _walk_block()],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Same as the expected car file." in proc.stdout
    assert "1 stored (P0171)" in proc.stdout
    car_file = home / "autodiag" / "vehicles" / "demo-car" / "reports" / "car-file.md"
    assert car_file.read_text(encoding="utf-8") == (EXAMPLES / "demo-car-file.md").read_text(encoding="utf-8")
