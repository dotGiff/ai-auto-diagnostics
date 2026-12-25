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
from test_scan import can29, iso9141, j1850

CAR_OFF = {
    **REPLIES,
    "ATRV": ["12.4V"],
    "010C": ["41 0C 00 00"],
    "04": ["44"],
    "03": ["43 00"],
    "07": ["47 00"],
    "0A": ["4A 01 04 20"],
    "0101": ["41 01 00 07 65 00"],
    "0102": ["41 02 04 20"],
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


def test_run_saves_a_scan_then_clears_and_reads_back(tmp_path, no_sleep, capsys):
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


def test_run_waits_for_a_late_44(tmp_path, no_sleep):
    s = LateFake({**CAR_OFF, "04": ["7E8 03 7F 04 78"]}, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert out["result"] == {"PCM": "ok"}


def test_run_refused_saves_nothing_and_sends_nothing_that_clears(tmp_path, no_sleep):
    s = FakeSerial({**CAR_OFF, "010C": ["41 0C 0B B8"]}, can_headers=True)  # 750 rpm
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_engine_running"
    assert "04" not in s.written and "03" not in s.written
    assert saved_scans(tmp_path) == []


def test_run_never_overwrites_a_scan(tmp_path, no_sleep, monkeypatch):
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
def test_run_scan_not_saved_means_no_04(tmp_path, no_sleep, monkeypatch, how):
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
def test_run_refuses_when_the_scan_could_not_decode_codes(tmp_path, no_sleep, mode):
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
def test_run_refuses_when_no_ecu_answered_stored_or_pending(tmp_path, no_sleep, mode, reply):
    """On CAN an ECU with no codes still answers 43 00 / 47 00, so NO DATA, nothing or no code frame is no record,
    whatever its 01 01 counts (0 here)."""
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
def test_run_clears_when_ecus_answer_none_on_other_protocols(tmp_path, no_sleep, replies):
    s = FakeSerial({**CAR_OFF, **replies, "0A": ["NO DATA"]})
    clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert "04" in s.written


def older_car(wrap):
    """CAR_OFF on a bus with no CAN frames: silent to 03, no pending codes, its own 01 01 counts 0 with the lamp off."""
    own = {
        "0100": [wrap([0x41, 0x00, 0xBE, 0x3F, 0xA8, 0x13])],
        "0101": [wrap([0x41, 0x01, 0x00, 0x07, 0x65, 0x00])],
        "07": [wrap([0x47, 0, 0, 0, 0, 0, 0])],
        "04": [wrap([0x44])],
    }
    return FakeSerial({**CAR_OFF, **own, "03": ["NO DATA"], "0A": ["NO DATA"]})


def iso14230(data):
    b = [0x80 | len(data), 0xF1, 0x10, *data]
    return " ".join(f"{x:02X}" for x in [*b, sum(b) & 0xFF])


def test_run_clears_a_silent_iso_9141_car_that_counts_0(tmp_path, no_sleep):
    s = older_car(lambda d: iso9141(0x10, d))
    clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert s.written.count("04") == 1


def test_run_refuses_a_silent_iso_14230_car_that_counts_0(tmp_path, no_sleep):
    """ISO 14230-4, like CAN, makes an ECU with no codes answer 03."""
    s = older_car(iso14230)
    with pytest.raises(GuardRefusal) as cm:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_codes_unknown" and "mode 03" in cm.value.cause and "mode 07" not in cm.value.cause
    assert "04" not in s.written


@pytest.mark.parametrize("reply", [["NO DATA"], []])
def test_run_permanent_no_data_still_clears_and_scan_says_not_supported(tmp_path, no_sleep, reply):
    """Cars before about 2010 don't support Mode 0A: no answer there doesn't stop a clear."""
    s = FakeSerial({**CAR_OFF, "0A": reply}, can_headers=True)
    out = clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert "04" in s.written
    md = out["saved_scan"]
    text = open(md, encoding="utf-8").read()
    assert re.search(r"^Permanent\s+permanent codes not supported", text, re.M)
    rec = sd.load_scan(md)
    assert rec["codes"]["permanent"] == [] and "dtc_undecoded" not in rec


class StopsAt(FakeSerial):
    def __init__(self, replies, at, **kw):
        super().__init__(replies, **kw)
        self.at = at

    def write(self, data):
        if data == f"{self.at}\r".encode():
            raise OSError("device gone")
        return super().write(data)


def test_run_refuses_when_its_scan_stopped_after_the_codes(tmp_path, no_sleep):
    """A stop after the codes still refuses: the freeze frame, readiness and Mode 06 a clear erases weren't saved."""
    s = StopsAt(CAR_OFF, "0105", can_headers=True)
    with pytest.raises(GuardRefusal) as ex:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert ex.value.error == "clear_scan_stopped"
    assert "04" not in s.written
    rec = sd.load_scan(next((tmp_path / "scans").glob("scan_*.json")))
    assert rec["not_read"] == sd.OBD_SECTIONS[1:] and "dtc_undecoded" not in rec  # the codes were read


@pytest.mark.parametrize("mode", ["03", "07"])
def test_run_refuses_when_an_ecu_that_answered_0100_did_not_answer_codes(tmp_path, no_sleep, mode):
    """The roster is who answered 0100: the TCM answered it, so a stored / pending read without it is unknown."""
    both = ["7E8 06 41 00 BE 3F A8 13", "7E9 06 41 00 98 18 00 00"]
    tcm = {"03": ["7E8 02 43 00", "7E9 02 43 00"], "07": ["7E8 02 47 00", "7E9 02 47 00"]}
    del tcm[mode]  # the TCM answers every code read but this one
    s = FakeSerial({**CAR_OFF, "0100": both, **tcm}, can_headers=True)
    with pytest.raises(GuardRefusal) as ex:
        clear.run(Elm(s, "fake", 38400), True, tmp_path)
    assert ex.value.error == "clear_codes_unknown"
    assert "04" not in s.written
    rec = sd.load_scan(next((tmp_path / "scans").glob("scan_*.json")))
    assert rec["dtc_undecoded"] == [mode]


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


def test_command_saves_a_scan_and_clears_without_an_earlier_scan(car, opened, no_sleep, capsys):
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"] == {"PCM": "ok"}
    md = car / "scans" / out["saved_scan"].rsplit("/", 1)[-1]
    assert out["files"] == [str(md), str(md.with_suffix(".json"))]
    rec = json.loads(md.with_suffix(".json").read_text(encoding="utf-8"))
    assert rec["taken_by"] == "clear" and rec["freeze_frame"]["dtc"] == "P0420" and "not_read" not in rec
    assert len(opened) == 1 and "04" in opened[0].written  # one port, opened once, for the scan and the 04
    assert all(s.closed for s in opened)


def test_command_refuses_without_yes_before_opening_the_port(car, opened, capsys):
    assert main(["clear", "--vehicle", "demo-car", "--json"]) == 5
    assert json.loads(capsys.readouterr().out)["error"] == "clear_not_confirmed"
    assert opened == []


def test_command_has_no_scan_option(car, opened, capsys):
    assert main(["clear", "--yes", "--scan", "scan_2026-01-01_0900.md", "--vehicle", "demo-car", "--json"]) == 2
    assert opened == []


def test_command_scan_not_saved_is_exit_5_and_releases_the_port(car, opened, no_sleep, monkeypatch, capsys):
    monkeypatch.setattr(scan_mod, "scan", lambda e, vdir, **kw: None)
    assert main(["clear", "--yes", "--vehicle", "demo-car", "--json"]) == 5
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "clear_scan_not_saved" and out["fix"]
    assert "04" not in opened[-1].written and opened[-1].closed


def test_command_codes_unknown_is_exit_5_scan_kept_port_released(car, no_sleep, monkeypatch, capsys):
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
