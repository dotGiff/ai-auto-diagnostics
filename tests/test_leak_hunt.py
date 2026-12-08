"""capture/leak_hunt.py against scripted fakes. ReviewLeakHunt is ported from the old repo's tests/test_obd_tool.py
(#39); the hit and fan-cycle tests are new."""

import contextlib
import csv
import io
import itertools
from unittest import mock

import pytest

from autodiag.capture import leak_hunt
from test_scan import j1850


class Fake:
    def __init__(self, sup_bits, per_pid):
        self.sup, self.per_pid, self.sent = sup_bits, per_pid, []

    def cmd(self, c, wait=5.0):
        self.sent.append(c)
        if c in ("0100", "0120", "0140"):
            return [j1850(0x10, [0x41, int(c[2:], 16)] + self.sup.get(c, [0, 0, 0, 0]))]
        if c.startswith("01") and len(c) == 4 and c[2:] in self.per_pid:
            return [j1850(0x10, [0x41, int(c[2:], 16)] + self.per_pid[c[2:]])]
        return ["NO DATA"] if c.startswith("01") else ["OK"]

    def close(self):
        pass


WANT = [0x0C, 0x10, 0x06, 0x08, 0x34, 0x38]


def sup_for(pids):
    sup = {}
    for base in (0x00, 0x20):
        v = sum(1 << (31 - (p - base - 1)) for p in pids if base < p <= base + 32) | 1  # +next block
        sup[f"01{base:02X}"] = list(v.to_bytes(4, "big"))
    return sup


def run(fake, tmp_path, minutes=0.002, clock=None):
    said = []
    patches = [mock.patch.object(leak_hunt, "say", said.append)]
    if clock is not None:
        patches.append(mock.patch.object(leak_hunt.time, "time", side_effect=lambda: next(clock)))
    with contextlib.ExitStack() as st, contextlib.redirect_stdout(io.StringIO()):
        for p in patches:
            st.enter_context(p)
        path, rows, hits = leak_hunt.run(fake, tmp_path, minutes)
    return path, rows, hits, said


def test_refuses_without_wideband(tmp_path):
    sup = {"0100": [0x1F, 0xB8, 0x80, 0x01]}  # 03-08, 0B-0D, 0F-10, 11, 20: no 34/38
    with pytest.raises(SystemExit, match="34 38"):
        run(Fake(sup, {}), tmp_path)
    assert not (tmp_path / "logs").exists()  # refused before opening a log


def test_noncan_one_pid_per_request(tmp_path):
    per = {
        "0C": [0x0B, 0xB8],
        "10": [0x01, 0xF4],
        "06": [0x80],
        "08": [0x80],
        "34": [0x80, 0x00, 0x80, 0x00],
        "38": [0x80, 0x00, 0x80, 0x00],
    }
    fake = Fake(sup_for(WANT), per)
    run(fake, tmp_path)
    reqs = [c for c in fake.sent if c.startswith("01") and c not in ("0100", "0120", "0140")]
    assert reqs
    assert all(len(c) == 4 for c in reqs), reqs


class Script(Fake):
    """Non-CAN car whose STFT (both banks) and MAF follow scripted sequences, one value per sample."""

    def __init__(self, stft, maf):
        per = {"0C": [0x0B, 0xB8], "34": [0x80, 0x00, 0x80, 0x00], "38": [0x80, 0x00, 0x80, 0x00]}
        super().__init__(sup_for(WANT), per)
        self.stft = itertools.chain(stft, itertools.repeat(stft[-1]))
        self.maf = itertools.chain(maf, itertools.repeat(maf[-1]))
        self.cur_stft = None

    def cmd(self, c, wait=5.0):
        if c == "0110":
            self.sent.append(c)
            g = next(self.maf)
            return [j1850(0x10, [0x41, 0x10, int(g * 100) >> 8, int(g * 100) & 0xFF])]
        if c in ("0106", "0108"):
            self.sent.append(c)
            if c == "0106":
                self.cur_stft = next(self.stft)
            raw = round(self.cur_stft * 128 / 100 + 128)
            return [j1850(0x10, [0x41, int(c[2:], 16), raw])]
        return super().cmd(c, wait)


def rows_of(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_spray_drop_is_a_hit_and_is_logged(tmp_path):
    n = 40
    stft = [0.0] * 20 + [-15.0] * 5 + [0.0] * (n - 25)
    fake = Script(stft, [3.0] * n)
    clock = itertools.count(0, 0.1)  # 0.1 s per time.time() call: a few per sample
    path, rows, hits, said = run(fake, tmp_path, minutes=1, clock=clock)
    assert hits == 1
    assert said[0] == "Leak detector ready" and said[-1] == "Leak detector stopped"
    assert "Hit. bank 1 and bank 2" in said
    logged = rows_of(path)
    assert len(logged) == rows
    assert sum(r["event"].startswith("HIT") for r in logged) == 1
    assert path.parent == tmp_path / "logs" and path.name.endswith("_leak_hunt.csv")


def test_airflow_jump_is_a_fan_cycle_not_a_hit(tmp_path):
    n = 40
    stft = [0.0] * 20 + [-15.0] * 5 + [0.0] * (n - 25)
    maf = [3.0] * 20 + [5.0] * 5 + [3.0] * (n - 25)  # idle-up: airflow jumps with the trim drop
    clock = itertools.count(0, 0.1)
    path, rows, hits, said = run(Script(stft, maf), tmp_path, minutes=1, clock=clock)
    assert hits == 0
    assert any(r["event"] == "fan-cycle" for r in rows_of(path))


def test_restarts_never_overwrite(tmp_path):
    per = {"0C": [0x0B, 0xB8], "10": [0x01, 0xF4], "06": [0x80], "08": [0x80]}
    per |= {"34": [0x80, 0x00, 0x80, 0x00], "38": [0x80, 0x00, 0x80, 0x00]}
    paths = {run(Fake(sup_for(WANT), per), tmp_path)[0] for _ in range(3)}
    assert len(paths) == 3
