"""Ticket 5: the analyses read scans from the new tool's own decoders (raw plus decoded, `not_read`, codes unknown)
as well as the old repo's scans (the fixtures in the other test_*.py files). A scan that stopped early is read as
unknown where it stopped, never as "none". Fake adapter only (tests/fake_car.py); synthetic cars and VINs."""

from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path

import pytest

from autodiag import readers
from autodiag import scan_data as sd
from autodiag.analysis import cat_check, clear_check, converter_gate, evap_check, misfire, trend
from test_scan_all_values import STAMP
from test_scan_stops import CARS, run


def stop_points(car):
    """The command numbers where a stop leaves a new (not_read, dtc_undecoded) state, then None (no stop)."""
    out, seen = [], set()
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(400):
            d = Path(tmp) / str(n)
            d.mkdir()
            _, rec, _, raised = run(car, d, n)
            if raised is None:
                break
            key = (tuple(rec.get("not_read") or []), tuple(rec.get("dtc_undecoded") or []))
            if key not in seen:
                seen.add(key)
                out.append(n)
    return [*out, None]


CASES = [(name, n) for name, car in CARS.items() for n in stop_points(car)]


@pytest.fixture(params=CASES, ids=[f"{name}-{'full' if n is None else f'stop{n}'}" for name, n in CASES])
def car(request, tmp_path):
    name, n = request.param
    run(CARS[name], tmp_path, n)
    path = tmp_path / "scans" / f"scan_{STAMP}.json"
    return tmp_path, path, sd.load_scan(path)


def quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*a, **kw)


def test_the_stop_points_cover_unread_codes():
    stops = [n for name, n in CASES if name == "shopping_can"]
    assert len(stops) >= 5 and stops[-1] is None  # stops in codes, readiness, pids, mode06 ... and the full scan


def test_parse_scan_reads_unread_code_lists_as_unknown(car):
    _, path, rec = car
    md = readers.parse_scan(path.with_suffix(".md"))
    assert set(md["dtcs_undecoded"]) == sd.unreadable(rec)
    for kind in sd.unreadable(rec):
        assert md["dtcs"][kind] == rec["codes"][kind]  # what was read before the stop, nothing more


def test_misfire_never_says_no_codes_when_codes_are_unknown(car):
    _, _, rec = car
    r = misfire.analyse(rec)
    assert set(r["codes_unreadable"]) == sd.unreadable(rec)
    if sd.unreadable(rec):
        assert r["verdict"] != "none" and not r["misfires_ruled_out"]
        assert "No misfire codes" not in r["summary"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            misfire.print_check(r)
        assert "Misfire codes: none" not in out.getvalue()
    if "mode06" in sd.not_read(rec):
        assert r["verdict"] not in ("none", "no_data")


def test_clear_check_unread_counters_are_unknown(car):
    _, _, rec = car
    r = clear_check.verdict(rec)
    if sd.not_read(rec) & {"readiness", "pids"}:
        assert r["verdict"] != "clean"
    assert set(r["codes_unreadable"]) == sd.unreadable(rec)


def test_evap_scan_report_names_unknown_codes(car):
    d, path, rec = car
    r = quiet(evap_check.scan_report, d, path.with_suffix(".md"))
    assert set(r["codes_unreadable"]) == sd.unreadable(rec)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        evap_check.print_scan(r)
    for kind in sd.unreadable(rec):
        if not rec["codes"][kind]:
            label = {"stored": "Stored", "pending": "Pending", "permanent": "Permanent"}[kind]
            assert f"{label:10s} unreadable" in out.getvalue()
    if "mode06" in sd.not_read(rec):
        assert "unknown" in r["interpretation"] or "couldn't read Mode 06" in r["interpretation"]
        if not r["mode06_evap"]:
            assert "unknown (Mode 06 not read)" in out.getvalue()  # the evap test list is unknown, not empty


def test_cat_check_and_gate_read_the_new_scan(car):
    d, _, rec = car
    r = quiet(cat_check.analyse, d)
    assert set(r["codes_unreadable"]) == sd.unreadable(rec)
    assert r["mode06_not_read"] == ("mode06" in sd.not_read(rec))
    g = quiet(converter_gate.gate, d)
    if sd.unreadable(rec) or "mode06" in sd.not_read(rec):
        assert g["clear"] is False  # unknown codes or counts never clear the converter gate
    if any(b["verdict"] == "unknown" for b in r["banks"]) and not r["converter"]["banks"]:
        assert "No converter needed" not in r["converter"]["text"] and "look OK" not in r["next"]


def test_trend_skips_unread_mode06(car):
    d, _, rec = car
    res = quiet(trend.build, d)
    if "mode06" in sd.not_read(rec):
        assert not [m for m in res["measures"] if m["id"].startswith("mode06:") and m["points"]]
