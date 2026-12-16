"""Golden output (ticket 30): every command's `--json` output, plain text and exit code, pinned byte for byte.

The goldens in tests/golden/ were captured before the terminal styling went in, so a styling change that leaks into
`--json` or into the plain text fails here. All data is made up: the demo car (examples/demo-car), a listing copied
from it, a log made by `_write_log`, and the fake adapter. Only the temp folders are replaced (`<HOME>`, `<CWD>`).

`AUTODIAG_GOLDEN_UPDATE=1 pytest tests/test_golden_output.py` rewrites the goldens. Only do that on purpose, and read
the diff: a changed `--json` golden breaks agents.
"""

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from autodiag.capture import photo
from autodiag.cli import main
from autodiag.purchase import nhtsa
from autodiag.registry import all_commands
from fake_adapter import REPLIES as FAKE_REPLIES
from fake_adapter import install as install_fake_adapter

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = Path(__file__).resolve().parent / "golden"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
UPDATE = os.environ.get("AUTODIAG_GOLDEN_UPDATE") == "1"
LOG = "2026-11-02_demo_drive.csv"

# One run per command, on made-up data. Each one shows the command's main output; `scan` and `clear` use the fake
# adapter.
ARGV: dict[str, tuple[str, ...]] = {
    "brief": ("list",),
    "car": ("new", "golden-wagon", "--year", "2016", "--make", "Example", "--model", "Demo Wagon"),
    "cat-temp": ("--vehicle", "demo-car", "--rounds", "3"),
    "catalyst": ("--vehicle", "demo-car"),
    "charging": ("check", LOG, "--vehicle", "demo-car"),
    "clear": ("--yes", "--vehicle", "demo-car"),
    "clear-check": ("--vehicle", "demo-car"),
    "cold": (LOG, "--vehicle", "demo-car"),
    "commands": (),
    "compare": ("blue-wagon", "red-hatch"),
    "cooling": ("--vehicle", "demo-car"),
    "cue": ("Let go", "--vehicle", "demo-car"),
    "drive": ("status", "--vehicle", "demo-car"),
    "evap": ("scan", "--vehicle", "demo-car"),
    "fix-check": ("status", "--vehicle", "demo-car"),
    "go": ("buy", "--plan"),
    "init": (),
    "inspection": ("plan", "blue-wagon"),
    "leak-hunt": ("0.01", "--vehicle", "demo-car"),
    "lean": ("trims", "--vehicle", "demo-car"),
    "live": ("1",),
    "log": ("warm_idle", "1", "--vehicle", "demo-car"),
    "maintenance": ("due", "--odometer", "90000", "--date", "2026-12-08", "--vehicle", "demo-car"),
    "migrate": ("car-diag",),
    "misfire": ("check", "--vehicle", "demo-car"),
    "module": ("info", "--vehicle", "demo-car"),
    "next": ("show", "--vehicle", "demo-car"),
    "nhtsa": ("recalls", "Example", "Wagon", "2016"),
    "parts": ("show", "--vehicle", "demo-car"),
    "photo": ("photo.jpg", "--vehicle", "demo-car"),
    "pi": ("status",),
    "ports": (),
    "previsit": ("draft", "blue-wagon"),
    "probe": (),
    "raw": ("ATRV", "0100"),
    "report": ("demo-car",),
    "scan": ("--vehicle", "demo-car"),
    "scorecard": ("status", "blue-wagon"),
    "trend": ("--vehicle", "demo-car"),
    "triage": ("--codes", "P0171"),
}

# Clock readings and counts that depend on how fast the test runs, per command.
RUN_TIME = {
    "leak-hunt": re.compile(r'(?<="rows": )\d+'),
    "log": re.compile(r"(?m)^ +\d+s(?= rpm)"),
}
CLOCK = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\b")

REPLIES = {
    **FAKE_REPLIES,
    "0100": ["41 00 BF 3F A8 13"],
    "0120": ["41 20 00 00 11 00"],
    "010C1006083438": ["41 0C 0B B8 10 01 F4 06 80 08 80 34 80 00 80 00 38 80 00 80 00"],
    "010C": ["41 0C 00 00"],
    "04": ["44"],
    "03": ["43 00"],
    "07": ["47 00"],
    "0A": ["4A 00"],
    "0101": ["41 01 00 07 65 00"],
}

OLD_FILES = {
    "vehicles/demo-wagon/profile.md": "# Demo wagon (made up)\n\nVIN ending 100023.\n",
    "vehicles/demo-wagon/repair-log.csv": "date,item\n2026-01-02,oil change\n",
    "vehicles/demo-wagon/scans/scan_2026-01-02_0930.md": "# Scan\n\nNo codes.\n",
}


def _write_log(path: Path) -> None:
    """A made-up 10-minute drive: a cold start that warms up, idle, then a run at speed. Every number is invented."""
    cols = "t_s,wall,rpm,maf_gps,stft1_pct,ltft1_pct,coolant_C,map_kPa,load_pct,speed_kph,iat_C,throttle_pct"
    cols += ",o2_b1s2_V,module_V,cat_b1_C"
    rows = [cols]
    for i in range(600):
        t = i * 1.0
        mm, ss = divmod(i, 60)
        rpm = 1100 - i if i < 300 else 2200
        speed = 0 if i < 300 else 80
        coolant = min(20 + i * 0.25, 90)
        volts = 14.3 if i > 2 else 12.4
        rows.append(
            f"{t:.2f},08:{mm:02d}:{ss:02d},{max(rpm, 750)},{3.0 + speed / 20:.2f},{(i % 7) - 3:.1f},2.3,"
            f"{coolant:.0f},{30 + speed // 4},{20 + speed // 4},{speed},18,{12 + speed // 10},"
            f"{0.6 + (i % 5) / 20:.3f},{volts},{300 + min(i, 400)}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


@pytest.fixture
def golden_home(data_home, tmp_path, monkeypatch):
    """The demo car, two listings made from it, a made-up log, a made-up old checkout, a photo, the fake adapter."""
    demo = data_home / "vehicles" / "demo-car"
    shutil.copytree(ROOT / "examples" / "demo-car", demo)
    (demo / "logs").mkdir()
    _write_log(demo / "logs" / LOG)
    for name, price in (("blue-wagon", 9500), ("red-hatch", 8700)):
        dst = data_home / "listings" / name
        shutil.copytree(ROOT / "examples" / "demo-car", dst)
        card = json.loads((dst / "scorecard.json").read_text(encoding="utf-8"))
        card["listing"]["price"] = price
        (dst / "scorecard.json").write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    work = tmp_path / "work"
    for rel, text in OLD_FILES.items():
        (work / "car-diag" / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / "car-diag" / rel).write_text(text, encoding="utf-8")
    (work / "photo.jpg").write_bytes((FIXTURES / "photo" / "towel.jpg").read_bytes())
    monkeypatch.chdir(work)
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    monkeypatch.setattr(photo, "CONVERTERS", (lambda src, dst, mx: dst.write_bytes(src.read_bytes()) or True,))
    monkeypatch.setattr(nhtsa, "get", lambda url: {"results": [], "Results": [{}]})
    return data_home, work


def _normal(text: str, name: str, home: Path, work: Path) -> str:
    """The temp folders, today's date and the clock replaced, so a golden holds only what the command decides."""
    text = text.replace(str(work), "<CWD>").replace(str(home), "<HOME>").replace(str(ROOT), "<REPO>")
    today = dt.date.today()
    for stamp in (today.isoformat(), today.strftime("%Y%m%d")):
        text = re.sub(re.escape(stamp) + r"(?:[_T ]\d{2}:?\d{2}(?::?\d{2})?)?", "<NOW>", text)
    text = CLOCK.sub("<CLOCK>", text)
    if name in RUN_TIME:
        text = RUN_TIME[name].sub("<N>", text)
    return text


def run(argv: list[str], capsys, where: tuple[Path, Path]) -> tuple[int, str, str]:
    """Exit code, stdout and stderr of `autodiag <argv>`, with the temp folders, date and clock replaced."""
    if argv[:1] == ["init"]:
        shutil.rmtree(where[0])  # init makes the data home itself
    code = main(argv)
    out, err = capsys.readouterr()
    name = argv[0] if argv[0] != "--plain" else argv[1]
    return code, _normal(out, name, *where), _normal(err, name, *where)


def pinned(code: int, out: str, err: str) -> str:
    """What a golden holds: the exit code, stdout, and stderr only on an error (live progress goes to stderr)."""
    return f"exit {code}\n{out}" + (f"--- stderr\n{err}" if code else "")


def check(path: Path, got: str) -> None:
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8")
        return
    assert path.is_file(), f"no golden {path.name}: run with AUTODIAG_GOLDEN_UPDATE=1"
    assert got == path.read_text(encoding="utf-8"), f"{path.name} changed"


def test_every_command_has_a_golden_run():
    assert sorted(ARGV) == sorted(all_commands())


@pytest.mark.parametrize("name", sorted(ARGV))
def test_json_is_byte_identical(name, golden_home, capsys):
    code, out, err = run([name, *ARGV[name], "--json"], capsys, golden_home)
    check(GOLDEN / f"{name}.json.txt", pinned(code, out, err))


@pytest.mark.parametrize("name", sorted(ARGV))
def test_plain_text_is_unchanged_when_piped(name, golden_home, capsys):
    """stdout is not a terminal under pytest: the plain text, exactly as before."""
    code, out, err = run([name, *ARGV[name]], capsys, golden_home)
    check(GOLDEN / f"{name}.text.txt", pinned(code, out, err))
