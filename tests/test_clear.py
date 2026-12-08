"""`autodiag clear` (capture/clear.py) against fake adapters: no real adapter or car.

Ported from the old repo's tests/test_obd_tool.py: test_mil_status_and_clear_reply_29bit_and_noncan. The rest is
new: the late-44 wait, the verify reads, and the command's refusals before the port is opened. The guard's own
clear checks are in test_guard.py (TestClearPermit, TestClearCodes).
"""

import json

import pytest

from autodiag.adapter.session import Elm
from autodiag.capture import clear
from autodiag.cli import main
from autodiag.contract import GuardRefusal
from fake_adapter import REPLIES, FakeSerial, install
from test_scan import can29, j1850

CAR_OFF = {
    **REPLIES,
    "ATRV": ["12.4V"],
    "010C": ["41 0C 00 00"],
    "04": ["44"],
    "03": ["43 00"],
    "07": ["47 00"],
    "0A": ["4A 01 04 20"],
    "0101": ["41 01 00 07 65 00"],
}


def test_mil_status_and_clear_reply_29bit_and_noncan():
    assert clear.mil_status([can29(0x10, [0x06, 0x41, 0x01, 0x82, 0x07, 0xE5, 0x00])]) == (True, 2)
    assert clear.mil_status([j1850(0x10, [0x41, 0x01, 0x81, 0x07, 0x65, 0x00])]) == (True, 1)
    assert clear.parse_clear_reply([can29(0x10, [0x03, 0x7F, 0x04, 0x78]), can29(0x10, [0x01, 0x44])]) == {
        "18DAF110": "ok"
    }
    assert clear.parse_clear_reply([j1850(0x10, [0x44])]) == {"486B10": "ok"}


def test_refused_nrc_is_named():
    assert clear.parse_clear_reply(["7E8 03 7F 04 22"]) == {"7E8": "refused NRC 22"}


class LateFake(FakeSerial):
    """An ECU that answers 04 with 7F 04 78 (busy, wait) and sends its 44 only after the prompt."""

    def write(self, data):
        n = super().write(data)
        if self.written and self.written[-1] == "04":
            self._late = b"7E8 01 44\r\r>"
        return n

    def read(self, n):
        out = super().read(n)
        if not out and getattr(self, "_late", None):
            out, self._late = self._late, None
        return out


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)
    monkeypatch.setattr(clear, "LATE_REPLY_S", 0.3)


def scanned(tmp_path):
    scans = tmp_path / "scans"
    scans.mkdir()
    scan = scans / "scan_2026-01-01_0900.md"
    scan.write_text("# Scan\n", encoding="utf-8")
    return scan, scans


def test_run_clears_and_reads_back(tmp_path, no_sleep, capsys):
    scan, scans = scanned(tmp_path)
    s = FakeSerial(CAR_OFF, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, scan, scans)
    assert out["result"] == {"PCM": "ok"}
    assert out["left"] == {"stored": [], "pending": [], "permanent": ["P0420"]}
    assert out["mil_on"] is False and (out["rpm"], out["volts"]) == (0.0, 12.4)
    assert s.written[s.written.index("04") + 1 :] == ["03", "07", "0A", "0101", "ATH0"]
    assert "Permanent codes stay" in capsys.readouterr().out


def test_run_waits_for_a_late_44(tmp_path, no_sleep):
    scan, scans = scanned(tmp_path)
    s = LateFake({**CAR_OFF, "04": ["7E8 03 7F 04 78"]}, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, scan, scans)
    assert out["result"] == {"PCM": "ok"}


def test_run_refused_sends_nothing_that_clears(tmp_path, no_sleep):
    scan, scans = scanned(tmp_path)
    s = FakeSerial({**CAR_OFF, "010C": ["41 0C 0B B8"]}, can_headers=True)  # 750 rpm
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, scan, scans)
    assert cm.value.error == "clear_engine_running"
    assert "04" not in s.written and "03" not in s.written


# ----------------------------------------------------------------------------- the command
@pytest.fixture
def car(data_home):
    d = data_home / "vehicles" / "demo-car"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def opened(monkeypatch):
    """Records every adapter open; the fake car is off and accepts the clear."""
    return install(monkeypatch, CAR_OFF, can_headers=True)


def test_command_clears(car, opened, no_sleep, capsys):
    scan, _ = scanned(car)
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"] == {"PCM": "ok"} and out["saved_scan"] == str(scan.resolve())
    assert "04" in opened[-1].written


@pytest.mark.parametrize(
    "argv, error",
    [
        (["--vehicle", "demo-car"], "clear_not_confirmed"),
        (["--yes", "--vehicle", "demo-car"], "clear_no_saved_scan"),
    ],
)
def test_command_refuses_before_opening_the_port(car, opened, argv, error, capsys):
    assert main(["clear", *argv, "--json"]) == 5
    assert json.loads(capsys.readouterr().out)["error"] == error
    assert opened == []


@pytest.mark.parametrize("where", ["outside", "traversal", "missing"])
def test_command_scan_must_be_a_file_in_the_cars_scans(car, opened, tmp_path, where, capsys):
    scanned(car)
    (car / "profile.md").write_text("# Car\n", encoding="utf-8")
    other = tmp_path / "elsewhere.md"
    other.write_text("# Scan\n", encoding="utf-8")
    path = {
        "outside": other,
        "traversal": car / "scans" / ".." / "profile.md",  # a real file, one level up
        "missing": car / "scans" / "scan_nope.md",
    }[where]
    assert main(["clear", "--yes", "--scan", str(path), "--vehicle", "demo-car", "--json"]) == 5
    assert json.loads(capsys.readouterr().out)["error"] == "clear_no_saved_scan"
    assert opened == []
