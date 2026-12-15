"""Ticket 25: the purchase report says what good looks like, labels cylinders, banks and monitors, and folds the
detail into a row that opens on click.

The range text and the grade read the same constants (autodiag.purchase.check_info), so the boundary tests below
grade a reading at each limit and check the text names that limit; the patched-limit tests prove both move
together. HTML is checked by running the template's own row functions in node, and the whole page in headless
Chrome (each skipped when the tool isn't installed).
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from html import unescape
from pathlib import Path
from unittest import mock

import pytest

from autodiag.analysis import clear_check
from autodiag.purchase import check_info as info
from autodiag.purchase import scorecard
from purchase_kestrel import kestrel

ROOT = Path(__file__).resolve().parents[1]
NUMERIC = (
    "codes_not_cleared",
    "readiness",
    "misfires",
    "idle_trims",
    "cruise_trims",
    "lambda_cruise",
    "cam_timing",
    "under_load",
    "cooling",
    "charging",
    "catalyst_b1",
    "catalyst_b2",
)


def card():
    return {"vehicle": {"banks": 2}, "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]}


def check(sc, cid):
    return scorecard.check_map(sc)[cid]


def drive(**kw):
    d = {
        "trims": {"idle": None, "cruise": None},
        "lambda_cruise": None,
        "max_rpm": 0,
        "max_mph": 0,
        "coolant_max_C": None,
        "minutes": 30,
        "volts": None,
        "s2_crossings": None,
    }
    d.update(kw)
    return d


def log_grade(cid, banks=2, wide=False, **kw):
    sc = card()
    scorecard.apply_log(sc, drive(**kw), {"has_wideband": wide}, banks)
    return check(sc, cid)


def scan(**kw):
    s = {
        "vin": None,
        "dtcs": {"stored": [], "pending": [], "permanent": []},
        "dtcs_undecoded": [],
        "mil": False,
        "monitors": {},
        "distance_km": None,
        "warmups": None,
        "minutes_since_clear": None,
        "calid": None,
        "cvn": None,
        "mode06": [],
        "date": "2026-01-02",
    }
    s.update(kw)
    return s


def scan_grade(cid, **kw):
    sc = card()
    scorecard.apply_scan(sc, scan(**kw), 2)
    return check(sc, cid)


def misfire_rows(counts):
    return [
        {"name": f"Misfire Cylinder {i} Data", "desc": "Misfire counts for last/current driving cycles", "val": v}
        for i, v in enumerate(counts, 1)
    ]


def vvt_rows(*vals):
    return [{"name": "VVT Monitor Bank 1", "desc": "Unknown", "val": v} for v in vals]


def readiness(n_incomplete):
    names = ["MISFIRE_MONITORING", "CATALYST_MONITORING", "OXYGEN_SENSOR_MONITORING", "EGR_VVT_SYSTEM_MONITORING"]
    mons = {k: ("incomplete" if i < n_incomplete else "complete") for i, k in enumerate(names)}
    mons["EVAPORATIVE_SYSTEM_MONITORING"] = "incomplete"  # never counted
    return mons


def filled_kestrel(tmp_path):
    d = tmp_path / "kestrel"
    shutil.copytree(kestrel(), d)
    with contextlib.redirect_stdout(io.StringIO()):
        scorecard.cmd_fill_obd(mock.Mock(dir=str(d), scan=None, log=None))
    return d


def render(d, out):
    with contextlib.redirect_stdout(io.StringIO()):
        scorecard.cmd_render(mock.Mock(dir=str(d), out=str(out)))
    html = out.read_text(encoding="utf-8")
    blob = re.search(r'<script id="scorecard" type="application/json">(.*?)</script>', html, re.S).group(1)
    return html, json.loads(blob.replace("<\\/", "</"))


# ----------------------------------------------------------------------------- range text matches the grade
def test_trim_range_reads_as_the_ticket_asks():
    assert info.range_text("cruise_trims") == "Good: within ±10%. Worth a look: 10 to 15%. Bad: over 15%."


@pytest.mark.parametrize("cid,where", [("idle_trims", "idle"), ("cruise_trims", "cruise")])
def test_trims_grade_at_the_limits_the_text_names(cid, where):
    text, other = info.range_text(cid), "cruise" if where == "idle" else "idle"
    assert f"±{info.TRIM_OK}%" in text and f"over {info.TRIM_WARN}%" in text
    for v, want in ((info.TRIM_OK, "pass"), (info.TRIM_OK + 0.1, "warn"), (info.TRIM_WARN, "warn")):
        assert log_grade(cid, trims={where: {"b1": v, "b2": 0.0}, other: None})["status"] == want, v
    assert log_grade(cid, trims={where: {"b1": -(info.TRIM_WARN + 0.1), "b2": 0.0}, other: None})["status"] == "fail"


def test_lambda_grades_at_the_limits_the_text_names():
    text = info.range_text("lambda_cruise")
    assert f"λ between {1 - info.LAMBDA_OK:.2f} and {1 + info.LAMBDA_OK:.2f}" in text
    assert f"between {1 - info.LAMBDA_WARN:.2f} and {1 + info.LAMBDA_WARN:.2f}. Bad: outside that" in text
    # readings are 3 decimals; a reading exactly on a limit is outside it ("between"), on both sides
    for x, want in (
        (1 + info.LAMBDA_OK - 0.001, "pass"),
        (1 - info.LAMBDA_OK + 0.001, "pass"),
        (1 + info.LAMBDA_OK, "warn"),
        (1 - info.LAMBDA_OK, "warn"),
        (1 + info.LAMBDA_WARN - 0.001, "warn"),
        (1 + info.LAMBDA_WARN, "fail"),
        (1 - info.LAMBDA_WARN, "fail"),
    ):
        assert log_grade("lambda_cruise", wide=True, lambda_cruise=[round(x, 3), None])["status"] == want, x


def test_cooling_grades_at_the_limits_the_text_names():
    text = info.range_text("cooling")
    for n in (info.COOL_WARM, info.COOL_WARN, info.COOL_FAIL, info.COOL_MIN_MINUTES):
        assert str(n) in text
    for c, want in (
        (info.COOL_WARM, "pass"),
        (info.COOL_WARN, "pass"),
        (info.COOL_WARN + 1, "warn"),
        (info.COOL_FAIL, "warn"),
        (info.COOL_FAIL + 1, "fail"),
    ):
        assert log_grade("cooling", coolant_max_C=c)["status"] == want, c
    assert log_grade("cooling", coolant_max_C=info.COOL_WARM - 1, minutes=info.COOL_MIN_MINUTES)["status"] == "fail"


def test_charging_grades_at_the_limits_the_text_names():
    text = info.range_text("charging")
    for n in (info.VOLT_FAIL_LO, info.VOLT_WARN_LO, info.VOLT_FAIL_HI):
        assert f"{n:.1f} V" in text or f"{n:.1f} to" in text
    for v, want in (
        ([info.VOLT_WARN_LO, info.VOLT_FAIL_HI], "pass"),
        ([info.VOLT_FAIL_LO, 14.0], "warn"),
        ([info.VOLT_FAIL_LO - 0.1, 14.0], "fail"),
        ([14.0, info.VOLT_FAIL_HI + 0.1], "fail"),
    ):
        assert log_grade("charging", volts=v)["status"] == want, v


def test_under_load_needs_the_rpm_the_text_names():
    assert f"{info.UNDER_LOAD_RPM:,} rpm" in info.range_text("under_load")
    assert log_grade("under_load", max_rpm=info.UNDER_LOAD_RPM)["status"] == "pass"
    assert log_grade("under_load", max_rpm=info.UNDER_LOAD_RPM - 1)["status"] == "pending"


def test_misfires_grade_at_the_limits_the_text_names():
    assert f"Worth a look: 1 to {info.MISFIRE_WARN}. Bad: over {info.MISFIRE_WARN}." in info.range_text("misfires")
    for counts, want in (
        ([0, 0, 0, 0], "pass"),
        ([0, info.MISFIRE_WARN, 0, 0], "warn"),
        ([0, info.MISFIRE_WARN + 1], "fail"),
    ):
        assert scan_grade("misfires", mode06=misfire_rows(counts))["status"] == want, counts


def test_cam_timing_grades_at_the_limits_the_text_names():
    text = info.range_text("cam_timing")
    assert f"under {info.CAM_OK}°" in text and f"{info.CAM_WARN}° or more" in text
    for v, want in ((info.CAM_OK - 0.1, "pass"), (info.CAM_OK, "warn"), (info.CAM_WARN, "fail")):
        assert scan_grade("cam_timing", mode06=vvt_rows(v))["status"] == want, v


def test_readiness_grades_at_the_limits_the_text_names():
    text = info.range_text("readiness")
    assert f"Bad: {info.READY_WARN_MAX + 1} or more." in text
    for n, want in ((0, "pass"), (info.READY_WARN_MAX, "warn"), (info.READY_WARN_MAX + 1, "fail")):
        assert scan_grade("readiness", monitors=readiness(n))["status"] == want, n


def test_codes_not_cleared_text_names_the_clear_check_limits():
    text = info.range_text("codes_not_cleared")
    for n in (clear_check.FAIL_MI, clear_check.WARN_MI, clear_check.FAIL_WARMUPS, clear_check.WARN_WARMUPS):
        assert str(n) in text
    km = lambda mi: mi / clear_check.MI_PER_KM  # noqa: E731
    for mi, wu, want in (
        (clear_check.WARN_MI + 1, clear_check.WARN_WARMUPS, "pass"),
        (clear_check.WARN_MI - 1, clear_check.WARN_WARMUPS, "warn"),
        (clear_check.FAIL_MI - 1, clear_check.WARN_WARMUPS, "fail"),
    ):
        ch = scan_grade("codes_not_cleared", distance_km=km(mi), warmups=wu, monitors=readiness(0))
        assert ch["status"] == want, mi
        assert ch["range"] == text


def test_catalyst_range_uses_the_cars_own_limit():
    rows = [
        {"name": "Catalyst Monitor Bank 1", "desc": "x", "val": 0.2, "max": 0.45, "fail": False},
        {"name": "Catalyst Monitor Bank 2", "desc": "x", "val": 0.6, "max": 0.45, "fail": True},
    ]
    sc = card()
    scorecard.apply_scan(sc, scan(mode06=rows), 2)
    b1, b2 = check(sc, "catalyst_b1"), check(sc, "catalyst_b2")
    assert (b1["status"], b2["status"]) == ("pass", "fail")
    assert b1["range"] == b2["range"] == "Good: 0.450 or lower (the car's own limit). Bad: over it."
    assert b2["readings"][0] == {"label": "Test score", "value": "0.600", "flag": "over the limit"}


@pytest.mark.parametrize(
    "consts,cid,run,want",
    [
        (
            {"TRIM_OK": 7, "TRIM_WARN": 12},
            "cruise_trims",
            lambda: log_grade("cruise_trims", trims={"cruise": {"b1": 8.0}, "idle": None}),
            "warn",
        ),
        ({"MISFIRE_WARN": 2}, "misfires", lambda: scan_grade("misfires", mode06=misfire_rows([3])), "fail"),
        ({"CAM_OK": 1, "CAM_WARN": 2}, "cam_timing", lambda: scan_grade("cam_timing", mode06=vvt_rows(1.5)), "warn"),
        ({"COOL_WARN": 100}, "cooling", lambda: log_grade("cooling", coolant_max_C=101), "warn"),
        ({"VOLT_WARN_LO": 14.5}, "charging", lambda: log_grade("charging", volts=[14.0, 14.6]), "warn"),
        ({"READY_WARN_MAX": 0}, "readiness", lambda: scan_grade("readiness", monitors=readiness(1)), "fail"),
        ({"UNDER_LOAD_RPM": 4000}, "under_load", lambda: log_grade("under_load", max_rpm=3500), "pending"),
    ],
)
def test_a_changed_limit_moves_the_text_and_the_grade_together(monkeypatch, consts, cid, run, want):
    before = info.range_text(cid)
    for k, v in consts.items():
        monkeypatch.setattr(info, k, v)
    ch = run()
    assert ch["status"] == want
    assert ch["range"] == info.range_text(cid) != before
    for v in consts.values():
        assert f"{v:,}" in ch["range"] or f"{v:.1f}" in ch["range"]
    scale = info.gauge_scale(cid)
    if scale:  # the gauge's zone edges and ticks move with the limit too
        assert ch["gauge"]["zones"] == [
            {**z, "from": round(z["from"], 4), "to": round(z["to"], 4)} for z in scale["zones"]
        ]
        edges = {z["from"] for z in ch["gauge"]["zones"]} | {z["to"] for z in ch["gauge"]["zones"]}
        for v in consts.values():
            assert v in edges or -v in edges, v


# ----------------------------------------------------------------------------- gauges
GAUGED = ("misfires", "idle_trims", "cruise_trims", "lambda_cruise", "cam_timing", "under_load", "cooling", "charging")


def zone_edges(cid, band):
    return [(z["from"], z["to"]) for z in info.gauge_scale(cid)["zones"] if z["band"] == band]


def test_gauge_zones_are_the_grading_limits():
    assert zone_edges("cruise_trims", "good") == [(-info.TRIM_OK, info.TRIM_OK)]
    assert zone_edges("cruise_trims", "warn") == [(-info.TRIM_WARN, -info.TRIM_OK), (info.TRIM_OK, info.TRIM_WARN)]
    assert [(round(a, 4), round(b, 4)) for a, b in zone_edges("lambda_cruise", "good")] == [
        (round(1 - info.LAMBDA_OK, 4), round(1 + info.LAMBDA_OK, 4))
    ]
    assert zone_edges("cam_timing", "warn") == [(info.CAM_OK, info.CAM_WARN)]
    assert zone_edges("misfires", "bad")[0][0] == info.MISFIRE_WARN
    assert zone_edges("cooling", "good") == [(info.COOL_WARM, info.COOL_WARN)]
    assert zone_edges("cooling", "warn") == [(info.COOL_WARN, info.COOL_FAIL)]
    assert zone_edges("charging", "good") == [(info.VOLT_WARN_LO, info.VOLT_FAIL_HI)]
    assert zone_edges("charging", "warn") == [(info.VOLT_FAIL_LO, info.VOLT_WARN_LO)]
    assert zone_edges("under_load", "good")[0][0] == info.UNDER_LOAD_RPM
    two_sided = {"idle_trims": 0, "cruise_trims": 0, "lambda_cruise": 1}
    for cid in GAUGED:
        sc = info.gauge_scale(cid)
        zs = sc["zones"]
        assert zs[0]["from"] == sc["min"] and zs[-1]["to"] == sc["max"], cid
        assert all(a["to"] == b["from"] for a, b in zip(zs, zs[1:], strict=False)), cid  # no gaps
        if cid in two_sided:
            assert round(sc["min"] + sc["max"], 6) == 2 * two_sided[cid], cid  # centred on 0 or 1.00
        elif cid in ("misfires", "cam_timing", "under_load"):
            assert sc["min"] == 0, cid  # one-sided from 0
    for cid in ("codes_not_cleared", "catalyst_b1", "catalyst_b2", "readiness"):
        assert info.gauge_scale(cid) is None


def test_fill_obd_writes_a_gauge_per_scaled_check(tmp_path):
    C = scorecard.check_map(json.loads((filled_kestrel(tmp_path) / "scorecard.json").read_text(encoding="utf-8")))
    for cid in GAUGED:
        assert C[cid]["gauge"]["readings"], cid
    for cid in ("codes_not_cleared", "catalyst_b1", "readiness"):
        assert "gauge" not in C[cid]
    assert [r["label"] for r in C["misfires"]["gauge"]["readings"]] == [f"Cyl {i}" for i in range(1, 7)]
    assert [(r["label"], r["text"]) for r in C["idle_trims"]["gauge"]["readings"]] == [
        ("B1", "+40.7%"),
        ("B2", "+26.2%"),
    ]
    assert [t["label"] for t in C["idle_trims"]["gauge"]["ticks"]] == ["-15", "-10", "0", "+10", "+15"]
    assert "cylinder 1" in C["idle_trims"]["gauge"]["note"]
    assert [r["label"] for r in C["charging"]["gauge"]["readings"]] == ["Low", "High"]


# ----------------------------------------------------------------------------- the JSON fields
def test_fill_obd_writes_ranges_readings_and_monitors(tmp_path):
    sc = json.loads((filled_kestrel(tmp_path) / "scorecard.json").read_text(encoding="utf-8"))
    C = scorecard.check_map(sc)
    for cid in NUMERIC:
        assert C[cid]["range"] == info.range_text(cid, 0.449 if cid.startswith("catalyst") else None), cid
    for c in sc["checks"]:
        if c["source"] == "inspection":
            assert "range" not in c and "readings" not in c, c["id"]
    assert [r["label"] for r in C["misfires"]["readings"]] == [f"Cyl {i}" for i in range(1, 7)]
    assert C["misfires"]["value"] == "0 / 0 / 0 / 0 / 0 / 0"  # the short line stays short
    assert [r["label"] for r in C["idle_trims"]["readings"]] == [
        "Bank 1 (the side with cylinder 1)",
        "Bank 2 (the other side)",
    ]
    assert all(r["flag"] == "outside the good range" for r in C["idle_trims"]["readings"])
    assert "flag" not in C["cruise_trims"]["readings"][0]
    mons = {m["id"]: m for m in C["readiness"]["monitors"]}
    assert mons["CATALYST_MONITORING"] == {
        "id": "CATALYST_MONITORING",
        "name": "Catalytic converter",
        "status": "complete",
    }
    assert mons["EVAPORATIVE_SYSTEM_MONITORING"]["status"] == "incomplete"
    assert len(mons) == int(C["readiness"]["value"].split("/")[1].split()[0])


def test_misfiring_cylinder_is_marked():
    ch = scan_grade("misfires", mode06=misfire_rows([0, 0, 4, 0]))
    assert ch["readings"][2] == {"label": "Cyl 3", "value": 4, "flag": "misfiring"}
    assert all("flag" not in r for i, r in enumerate(ch["readings"]) if i != 2)


def test_single_bank_trims_say_all_cylinders():
    ch = log_grade("idle_trims", banks=1, trims={"idle": {"b1": 2.0, "b2": None}, "cruise": None})
    assert ch["readings"] == [{"label": "Bank 1 (all cylinders)", "value": "+2.0%"}]


def test_unknown_has_no_range_only_not_read_yet():
    sc = card()
    C = scorecard.check_map(sc)
    scorecard.apply_scan(sc, scan(mode06=misfire_rows([0, 0])), 2)
    assert C["misfires"]["range"]
    scorecard.setc(C["misfires"], "pending", None, "Not read")  # a later result with no reading
    assert not {"range", "readings", "monitors", "gauge"} & set(C["misfires"])
    assert "range" not in log_grade("cruise_trims", trims={"idle": None, "cruise": None})


def test_every_standard_check_has_plain_words():
    assert set(info.ABOUT) == {r[0] for r in scorecard.STANDARD_CHECKS}
    assert all(info.MONITORS.values())
    assert all(t.count(". ") == 0 or c.startswith("catalyst") for c, t in info.ABOUT.items())  # one sentence each


def test_no_dashes_in_the_plain_words():
    texts = [info.range_text(c, 0.5) for c in NUMERIC] + list(info.ABOUT.values())
    texts += list(info.MONITORS.values())
    assert not [t for t in texts if chr(0x2013) in t or chr(0x2014) in t]


def test_report_copy_adds_about_and_source_and_leaves_the_file_alone(tmp_path):
    d = filled_kestrel(tmp_path)
    before = (d / "scorecard.json").read_text(encoding="utf-8")
    _, data = render(d, tmp_path / "r.html")
    C = scorecard.check_map(data)
    assert C["misfires"]["about"] == info.ABOUT["misfires"]
    assert C["misfires"]["reading_from"] == "Key-on scan, 2026-12-01"
    assert C["cruise_trims"]["reading_from"] == "Test drive log, 2026-12-01"
    assert C["catalyst_b2"]["reading_from"] == "Key-on scan, 2026-12-01 and test drive log, 2026-12-01"
    assert C["title_clean"].get("reading_from") is None  # nothing read yet
    saved = json.loads((d / "scorecard.json").read_text(encoding="utf-8"))
    assert all("about" not in c and "reading_from" not in c for c in saved["checks"])
    assert json.loads(before)["checks"] == saved["checks"]


def test_old_scorecard_without_the_new_fields_still_renders(tmp_path):
    d = tmp_path / "old"
    shutil.copytree(kestrel(), d)
    _, data = render(d, tmp_path / "old.html")
    assert not any("range" in c or "readings" in c or "monitors" in c for c in data["checks"])
    assert scorecard.check_map(data)["misfires"]["about"]
    rows = run_rows(data["checks"])  # the row as before, plus what the check is and where it came from
    assert all(r.count('<details class="row">') == 1 and 'class="range"' not in r for r in rows)
    misfires = rows[[c["id"] for c in data["checks"]].index("misfires")]
    assert "0 / 0 / 0 / 0 / 0 / 0" in misfires and "From: Key-on scan, 2026-12-01" in misfires


# ----------------------------------------------------------------------------- the HTML
def template_fns(*names):
    tpl = scorecard.TEMPLATE.read_text(encoding="utf-8")
    return "\n".join(re.search(r"function " + n + r"\(.*?\) \{.*?\n  \}", tpl, re.S).group(0) for n in names)


def run_rows(checks):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = (
        template_fns(
            "esc",
            "inEffect",
            "overrideInEffect",
            "overrideSeg",
            "shownDetail",
            "ovPill",
            "gaugeHtml",
            "moreHtml",
            "item",
            "row",
        )
        + "\nvar cs = "
        + json.dumps(checks)
        + ";\nconsole.log(JSON.stringify(cs.map(function (c) { return item(c, 'ok', 'x', c.label); })));"
    )
    return json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)


def test_each_row_is_a_details_with_range_and_labelled_readings(tmp_path):
    _, data = render(filled_kestrel(tmp_path), tmp_path / "r.html")
    C = scorecard.check_map(data)
    rows = dict(zip(NUMERIC, run_rows([C[c] for c in NUMERIC]), strict=True))
    for cid, html in rows.items():
        assert html.count('<details class="row">') == 1 and "<summary>" in html, cid
        if cid != "readiness":  # the gauge's label, or the line in the detail where there is no gauge
            assert C[cid]["range"].replace("'", "&#39;") in html, cid
        assert html.count('class="gauge"') == (cid in GAUGED), cid
    assert all(f"Cyl {i} <b>0</b>" in rows["misfires"] for i in range(1, 7))
    assert 'B1 <span class="bad">+40.7%</span>' in rows["idle_trims"] and 'class="mk pr"' in rows["idle_trims"]
    for t in ("-15", "-10", "+10", "+15"):
        assert f'%">{t}</i>' in rows["idle_trims"]
    assert "B1 is the side of the engine with cylinder 1" in rows["idle_trims"]
    assert '<span class="ok">✓</span> Catalytic converter' in rows["readiness"]
    assert '<span class="lag">•</span> Evap (fuel vapor)' in rows["readiness"]
    assert "Test score <b" in rows["catalyst_b2"] and "over the limit" in rows["catalyst_b2"]
    assert "From: Key-on scan, 2026-12-01" in rows["misfires"]


def test_a_misfiring_cylinder_is_marked_in_the_row():
    ch = scan_grade("misfires", mode06=misfire_rows([0, 12]))
    html = run_rows([ch])[0]
    assert 'Cyl 2 <span class="bad">12</span>' in html and "Cyl 1 <b>0</b>" in html


def test_a_row_without_a_reading_says_not_read_yet_and_no_range():
    ch = scorecard.new_check(next(r for r in scorecard.STANDARD_CHECKS if r[0] == "misfires"))
    html = run_rows([ch])[0]
    assert "Not read yet." in html and 'class="range"' not in html and "Good:" not in html


def test_a_pending_check_gauge_has_no_colour():
    c = log_grade("cooling", coolant_max_C=info.COOL_WARM - 1, minutes=info.COOL_MIN_MINUTES - 5)
    assert c["status"] == "pending" and c["gauge"]
    c.update(id="cooling", label="Cooling")
    html = run_rows([c])[0]
    for cls in ('class="z good"', 'class="z warn"', 'class="z bad"', 'class="bad"', 'class="warn"'):
        assert cls not in html, cls
    assert 'class="mk"' in html


def test_a_judged_check_gauge_keeps_its_colours():
    c = log_grade("cooling", coolant_max_C=info.COOL_FAIL + 1)
    c.update(id="cooling", label="Cooling")
    html = run_rows([c])[0]
    assert 'class="z good"' in html and '<span class="bad">' in html


@pytest.mark.parametrize("v,want", [(0, "0.0%"), (0.04, "0.0%"), (-0.04, "0.0%"), (2.5, "+2.5%"), (-0.5, "-0.5%")])
def test_a_zero_trim_prints_without_a_sign(v, want):
    assert info.pct_text(v) == want
    assert info.gauge("cruise_trims", [("B1", v)])["readings"][0]["text"] == want
    assert info.trim_readings({"b1": v}, 1)[0]["value"] == want


def test_phone_rows_put_the_value_under_the_title():
    css = (ROOT / "src" / "autodiag" / "templates" / "purchase-report.html").read_text(encoding="utf-8")
    narrow = css[css.index("@media (max-width: 520px)") :]
    narrow = narrow[: narrow.index("\n}\n")]
    assert re.search(r"summary \.val \{ grid-column: 2 / -1;", narrow)


def test_print_opens_every_row():
    tpl = scorecard.TEMPLATE.read_text(encoding="utf-8")
    assert 'addEventListener("beforeprint"' in tpl and "d.open = true" in tpl
    assert "@media print { details.row::details-content" in tpl


def chrome():
    for p in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
    ):
        if p and os.path.exists(p):
            return p
    return None


def rows_in(page):
    """Check rows on the rendered page, not the template's own script text."""
    return re.sub(r"<script.*?</script>", "", page, flags=re.S).count('<details class="row">')


def dom(html_path):
    exe = chrome()
    if not exe:
        pytest.skip("Chrome not installed")
    with tempfile.TemporaryDirectory() as prof:
        r = subprocess.run(
            [exe, "--headless", "--disable-gpu", f"--user-data-dir={prof}", "--dump-dom", html_path.as_uri()],
            capture_output=True,
            text=True,
            timeout=60,
        )
    return r.stdout


def test_whole_kestrel_page_every_row_expands_with_ranges(tmp_path):
    out = tmp_path / "r.html"
    _, data = render(filled_kestrel(tmp_path), out)
    page = dom(out)
    shown = [c for c in data["checks"] if c["status"] in ("pass", "warn", "fail", "pending")]
    shown = [
        c for c in shown if not (c["status"] == "pass" and (c["detail"] or "").lower().startswith("not inspected"))
    ]
    assert rows_in(page) == len(shown)
    for c in shown:
        if c["id"] in NUMERIC and c["id"] != "readiness":
            assert c["range"] in unescape(page), c["id"]
    gauged = [c for c in shown if c.get("gauge")]
    assert len(gauged) == len(GAUGED)
    assert len(
        re.findall(r'<span class="gauge" role="img"', re.sub(r"<script.*?</script>", "", page, flags=re.S))
    ) == len(gauged)
    assert "Cyl 6 <b>0</b>" in page and "B2 <b>-0.5%</b>" in page and "Oxygen sensor heaters" in page


def test_demo_car_page_every_row_expands(tmp_path):
    d = tmp_path / "demo"
    shutil.copytree(ROOT / "examples" / "demo-car", d)
    out = tmp_path / "demo.html"
    _, data = render(d, out)
    page = dom(out)
    assert rows_in(page) == len(data["checks"]) > 0


# measured like QA did: open every row at phone width, compare tick label boxes and look for title squeeze. Headless
# Chrome won't make a window under 500px, so the page runs in a 375px iframe and reports back to the outer page.
PHONE_PROBE = """<script>
document.querySelectorAll("details").forEach(function (d) { d.open = true; });
var hit = [], squeezed = [];
document.querySelectorAll(".gauge .tks").forEach(function (t) {
  var is = [].slice.call(t.querySelectorAll("i")).map(function (i) { return i.getBoundingClientRect(); });
  for (var a = 0; a < is.length; a++) for (var b = a + 1; b < is.length; b++) {
    var A = is[a], B = is[b];
    if (A.left < B.right && B.left < A.right && A.top < B.bottom && B.top < A.bottom) hit.push(t.textContent);
  }
});
document.querySelectorAll(".checks li.ck summary .t").forEach(function (t) {
  if (t.getBoundingClientRect().width < 200) squeezed.push(t.textContent);
});
parent.document.getElementById("probe").textContent = JSON.stringify({
  w: innerWidth, hit: hit, squeezed: squeezed, ticks: document.querySelectorAll(".gauge .tks").length });
</script>"""


def phone_probe(tmp_path):
    exe = chrome()
    if not exe:
        pytest.skip("Chrome not installed")
    html, _ = render(filled_kestrel(tmp_path), tmp_path / "r.html")
    inner = html.replace("</body>", PHONE_PROBE + "</body>")
    outer = tmp_path / "phone.html"
    outer.write_text(
        '<!doctype html><pre id="probe"></pre><iframe width="375" height="900" srcdoc="'
        + inner.replace("&", "&amp;").replace('"', "&quot;")
        + '"></iframe>',
        encoding="utf-8",
    )
    page = dom(outer)
    return json.loads(unescape(re.search(r'<pre id="probe">(.*?)</pre>', page, re.S).group(1)))


def test_phone_width_tick_labels_do_not_overlap_and_titles_get_the_width(tmp_path):
    probe = phone_probe(tmp_path)
    assert probe["w"] == 375 and probe["ticks"] == len(GAUGED)
    assert probe["hit"] == []
    assert probe["squeezed"] == []
