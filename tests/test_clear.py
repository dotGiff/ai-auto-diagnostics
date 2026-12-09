"""`autodiag clear` (capture/clear.py) against fake adapters: no real adapter or car.

Ported from the old repo's tests/test_obd_tool.py: test_mil_status_and_clear_reply_29bit_and_noncan. The rest is
new: the late-44 wait, the verify reads, the command's refusals before the port is opened, and (owner decision
2026-12-08) the scan clear saves itself, in the same session, before it sends 04. The guard's own clear checks are
in test_guard.py (TestClearPermit, TestClearCodes).
"""

import json
import re

import pytest

from autodiag import home
from autodiag import scan_data as sd
from autodiag.adapter.session import Elm
from autodiag.capture import clear
from autodiag.capture import scan as scan_mod
from autodiag.cli import main
from autodiag.contract import GuardRefusal
from fake_adapter import REPLIES, FakeSerial, install
from test_scan import FakeOBD, can29, j1850, needs_obd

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


@pytest.fixture
def no_obd(monkeypatch):
    """No python-OBD: the scan before the clear reads codes on the session's own port, which stays open."""
    monkeypatch.setattr(scan_mod.obd_bridge, "available", lambda: False)


class ScanWatch(FakeSerial):
    """Records which scan files existed when 04 was written."""

    def __init__(self, replies, scans, **kw):
        super().__init__(replies, **kw)
        self.scans, self.at_04 = scans, None

    def write(self, data):
        if data == b"04\r":
            self.at_04 = sorted(p.name for p in self.scans.glob("scan_*"))
        return super().write(data)


def saved_scans(vdir):
    return sorted(p.name for p in (vdir / "scans").glob("scan_*"))


def test_run_saves_a_scan_then_clears_and_reads_back(tmp_path, no_sleep, no_obd, capsys):
    s = ScanWatch(CAR_OFF, tmp_path / "scans", can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)  # no earlier scan of this car
    assert out["result"] == {"PCM": "ok"}
    assert out["left"] == {"stored": [], "pending": [], "permanent": ["P0420"]}
    assert out["mil_on"] is False and (out["rpm"], out["volts"]) == (0.0, 12.4)
    md = tmp_path / "scans" / out["saved_scan"].rsplit("/", 1)[-1]
    assert md.is_file() and md.with_suffix(".json").is_file()
    assert s.at_04 == sorted([md.name, md.with_suffix(".json").name])  # saved before 04 went out
    rec = json.loads(md.with_suffix(".json").read_text(encoding="utf-8"))
    assert rec["taken_by"] == "clear" and rec["source"] == "obd_tool"
    assert rec["codes"]["permanent"] == ["P0420"]  # what the clear is about to erase is on record
    assert "autodiag clear" in md.read_text(encoding="utf-8")
    i04 = s.written.index("04")
    assert {"03", "07", "0A"} <= set(s.written[:i04])  # the scan's code reads come first
    assert s.written[i04 + 1 :] == ["03", "07", "0A", "0101", "ATH0"]
    assert "Permanent codes stay" in capsys.readouterr().out


def test_run_waits_for_a_late_44(tmp_path, no_sleep, no_obd):
    s = LateFake({**CAR_OFF, "04": ["7E8 03 7F 04 78"]}, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert out["result"] == {"PCM": "ok"}


def test_run_refused_saves_nothing_and_sends_nothing_that_clears(tmp_path, no_sleep, no_obd):
    s = FakeSerial({**CAR_OFF, "010C": ["41 0C 0B B8"]}, can_headers=True)  # 750 rpm
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_engine_running"
    assert "04" not in s.written and "03" not in s.written
    assert saved_scans(tmp_path) == []


def test_run_never_overwrites_a_scan(tmp_path, no_sleep, no_obd, monkeypatch):
    scans = tmp_path / "scans"
    scans.mkdir()
    (scans / "scan_2026-12-08_0900.md").write_text("# earlier scan\n", encoding="utf-8")
    (scans / "scan_2026-12-08_0900.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(home, "stamp", lambda when=None: "2026-12-08_0900")  # same minute as the earlier scan
    out = clear.run(Elm(FakeSerial(CAR_OFF, can_headers=True), "fake", 38400), True, tmp_path)
    assert (scans / "scan_2026-12-08_0900.md").read_text(encoding="utf-8") == "# earlier scan\n"
    assert (scans / "scan_2026-12-08_0900.json").read_text(encoding="utf-8") == "{}\n"
    assert out["saved_scan"].endswith("scan_2026-12-08_0900_2.md")
    assert (scans / "scan_2026-12-08_0900_2.json").is_file()


@pytest.mark.parametrize("how", ["unwritable", "ecu_silent"])
def test_run_scan_not_saved_means_no_04(tmp_path, no_sleep, no_obd, monkeypatch, how):
    if how == "unwritable":
        (tmp_path / "scans").mkdir()
        (tmp_path / "scans").chmod(0o500)  # read-only folder: the scan can't be saved
    else:
        monkeypatch.setattr(scan_mod, "scan", lambda e, vdir, **kw: None)
    s = FakeSerial(CAR_OFF, can_headers=True)
    try:
        with pytest.raises(GuardRefusal) as cm:
            clear.run(Elm(s, "fake", 38400), True, tmp_path)
    finally:
        if how == "unwritable":
            (tmp_path / "scans").chmod(0o700)
    assert cm.value.error == "clear_scan_not_saved"
    assert "04" not in s.written
    assert not list((tmp_path / "scans").glob("scan_*"))


@pytest.mark.parametrize("mode", ["03", "07", "0A"])
def test_run_refuses_when_the_scan_could_not_decode_codes(tmp_path, no_sleep, no_obd, mode):
    """The saved scan is the record of what a clear erases: codes it couldn't read are no record. The scan is
    still saved (it's a capture), but nothing is cleared."""
    s = FakeSerial({**CAR_OFF, mode: ["CAN ERROR"]}, can_headers=True)
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_codes_unknown"
    assert mode in cm.value.cause and cm.value.fix
    assert "04" not in s.written
    saved = saved_scans(tmp_path)
    assert len(saved) == 2  # md + json kept
    js = next(p for p in (tmp_path / "scans").glob("scan_*.json"))
    assert json.loads(js.read_text(encoding="utf-8"))["dtc_undecoded"] == [mode]
    assert js.stem in cm.value.fix  # says where the scan is


NO_ANSWER_REPLIES = {
    "no_data": ["NO DATA"],
    "empty": [],
    "searching_only": ["SEARCHING..."],
    "negative_only": ["7E8 03 7F {mode} 12"],  # an ECU frame, but a refusal, not a code list
}


@pytest.mark.parametrize("mode", ["03", "07"])
@pytest.mark.parametrize("reply", list(NO_ANSWER_REPLIES))
def test_run_refuses_when_no_ecu_answered_stored_or_pending(tmp_path, no_sleep, no_obd, mode, reply):
    """Every ECU with no codes still answers 43 00 / 47 00, so NO DATA, nothing or no code frame is no record."""
    lines = [ln.format(mode=mode) for ln in NO_ANSWER_REPLIES[reply]]
    s = FakeSerial({**CAR_OFF, mode: lines}, can_headers=True)
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_codes_unknown" and cm.value.exit_code == 5
    assert f"mode {mode}" in cm.value.cause
    assert "04" not in s.written
    assert len(saved_scans(tmp_path)) == 2  # the scan is kept


@pytest.mark.parametrize(
    "replies",
    [
        {"03": [can29(0x10, [0x02, 0x43, 0x00])], "07": [can29(0x10, [0x02, 0x47, 0x00])]},  # CAN 29-bit, none
        {"03": [j1850(0x10, [0x43, 0, 0, 0, 0, 0, 0])], "07": [j1850(0x10, [0x47, 0, 0, 0, 0, 0, 0])]},  # J1850
    ],
    ids=["can29", "j1850"],
)
def test_run_clears_when_ecus_answer_none_on_other_protocols(tmp_path, no_sleep, no_obd, replies):
    s = FakeSerial({**CAR_OFF, **replies, "0A": ["NO DATA"]})
    clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert "04" in s.written


@pytest.mark.parametrize("reply", [["NO DATA"], []])
def test_run_permanent_no_data_still_clears_and_scan_says_not_supported(tmp_path, no_sleep, no_obd, reply):
    """Cars before about 2010 don't support Mode 0A: no answer there doesn't stop a clear."""
    s = FakeSerial({**CAR_OFF, "0A": reply}, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert "04" in s.written
    md = out["saved_scan"]
    text = open(md, encoding="utf-8").read()
    assert re.search(r"^Permanent\s+permanent codes not supported", text, re.M)
    rec = sd.load_scan(md)
    assert rec["codes"]["permanent"] == [] and "dtc_undecoded" not in rec


def test_run_missing_python_obd_sections_still_clear(tmp_path, no_sleep, no_obd):
    """Readiness, PIDs, freeze frame and Mode 06 not read (no python-OBD) don't stop a clear; the codes do."""
    s = FakeSerial(CAR_OFF, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)
    rec = json.loads(sd.json_path(out["saved_scan"]).read_text(encoding="utf-8"))
    assert rec["not_read"] and "dtc_undecoded" not in rec
    assert "04" in s.written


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


@needs_obd
def test_command_saves_a_scan_and_clears_without_an_earlier_scan(car, opened, no_sleep, monkeypatch, capsys):
    monkeypatch.setattr("obd.OBD", FakeOBD)  # python-OBD reads readiness and freeze frame, then gives the port back
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"] == {"PCM": "ok"}
    md = car / "scans" / out["saved_scan"].rsplit("/", 1)[-1]
    assert out["files"] == [str(md), str(md.with_suffix(".json"))]
    rec = json.loads(md.with_suffix(".json").read_text(encoding="utf-8"))
    assert rec["taken_by"] == "clear" and rec["freeze_frame"]["dtc"] and "not_read" not in rec
    assert len(opened) == 2  # python-OBD closed the session's port; clear reopened it (lock still held) for 04
    assert "04" not in opened[0].written and "04" in opened[-1].written
    assert all(s.closed for s in opened)


def test_command_codes_only_without_python_obd(car, opened, no_sleep, no_obd, capsys):
    """No [obd] extra: clear still saves the codes scan (readiness and freeze frame listed as not read) and clears
    on the session's own port, never reopened."""
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    rec = json.loads((car / "scans" / out["saved_scan"].rsplit("/", 1)[-1]).with_suffix(".json").read_text("utf-8"))
    assert rec["taken_by"] == "clear" and "freeze_frame" in rec["not_read"]
    assert len(opened) == 1 and "04" in opened[0].written and opened[0].closed


def test_command_refuses_without_yes_before_opening_the_port(car, opened, capsys):
    assert main(["clear", "--vehicle", "demo-car", "--json"]) == 5
    assert json.loads(capsys.readouterr().out)["error"] == "clear_not_confirmed"
    assert opened == []


def test_command_has_no_scan_option(car, opened, capsys):
    assert main(["clear", "--yes", "--scan", "scan_2026-01-01_0900.md", "--vehicle", "demo-car", "--json"]) == 2
    assert opened == []


def test_command_scan_not_saved_is_exit_5_and_releases_the_port(car, opened, no_sleep, no_obd, monkeypatch, capsys):
    monkeypatch.setattr(scan_mod, "scan", lambda e, vdir, **kw: None)
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 5
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "clear_scan_not_saved" and out["fix"]
    assert "04" not in opened[-1].written and opened[-1].closed


def test_command_codes_unknown_is_exit_5_scan_kept_port_released(car, no_sleep, no_obd, monkeypatch, capsys):
    opened = install(monkeypatch, {**CAR_OFF, "07": ["CAN ERROR"]}, can_headers=True)
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 5
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "clear_codes_unknown" and out["fix"]
    assert len(list((car / "scans").glob("scan_*"))) == 2
    assert "04" not in opened[-1].written and opened[-1].closed


def test_command_ctrl_c_during_the_scan_is_130_no_04_port_released(car, opened, no_sleep, monkeypatch, capsys):
    def interrupted(e, vdir, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(scan_mod, "scan", interrupted)
    assert main(["clear", "--yes", "--vehicle", "demo-car"]) == 130
    assert "04" not in opened[-1].written and opened[-1].closed
