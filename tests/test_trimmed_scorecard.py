"""Ticket 28: `previsit answer` and the scorecard commands run on a scorecard that lacks a check or a field.

The demo car holds 5 checks. A command that records a result adds the missing standard check as `init` makes it
(ticket 26's FillChecks); read-only lookups add nothing. No adapter; fixtures only.
"""

import contextlib
import io
import json
import shutil
from pathlib import Path

import pytest

from autodiag.cli import main
from autodiag.purchase import scorecard

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "demo-car"
ROWS = {r[0]: r for r in scorecard.STANDARD_CHECKS}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue() + err.getvalue()


def demo(tmp_path, name="demo-car", drop=()):
    d = tmp_path / name
    shutil.copytree(DEMO, d)
    if drop:
        sc = json.loads((d / "scorecard.json").read_text())
        sc["checks"] = [c for c in sc["checks"] if c["id"] not in drop]
        (d / "scorecard.json").write_text(json.dumps(sc))
    return d


def by_id(d):
    return {c["id"]: c for c in json.loads((d / "scorecard.json").read_text())["checks"]}


REPROS = [
    (("--accidents", "major"), "body_accident", "fail"),
    (("--cleared", "never"), "codes_not_cleared", "pending"),
    (("--cleared-days", "3"), "codes_not_cleared", "fail"),
    (("--odometer-ok", "no"), "mileage_consistent", "fail"),
    (("--title", "salvage"), "title_clean", "fail"),
    (("--title", "clean"), "title_clean", "pass"),
    (("--title", "lien"), "title_clean", "warn"),
    (("--loss-record", "flood"), "title_clean", "fail"),
]


@pytest.mark.parametrize("origin", ["seller", "report"])
@pytest.mark.parametrize("flags,cid,status", REPROS, ids=[" ".join(r[0]) for r in REPROS])
def test_previsit_answer_on_trimmed_scorecard(data_home, tmp_path, flags, cid, status, origin):
    d = demo(tmp_path, drop=("title_clean",))
    assert cid not in by_id(d)
    rc, text = run("previsit", "answer", str(d), "--from", origin, "--quote", "q", *flags)
    assert rc == 0, text
    assert "KeyError" not in text
    ch = by_id(d)[cid]
    assert ch["status"] == status
    _, group, label, source, sev, db = ROWS[cid]  # added as init makes it
    want = (group, label, source, sev, db)
    assert (ch["group"], ch["label"], ch["source"], ch["severity"], ch["dealbreaker"]) == want


def test_previsit_report_odometer_ok_on_trimmed_scorecard(data_home, tmp_path):
    d = demo(tmp_path)
    rc, text = run("previsit", "answer", str(d), "--from", "report", "--quote", "q", "--odometer-ok", "yes")
    assert rc == 0, text
    assert by_id(d)["mileage_consistent"]["status"] == "pass"


def test_fill_obd_on_scorecard_without_checks_key(data_home, tmp_path):
    d = demo(tmp_path)
    sc = json.loads((d / "scorecard.json").read_text())
    del sc["checks"]
    sc.setdefault("vehicle", {})["banks"] = 2  # nothing for fill-obd to add on its own: the key stays absent
    (d / "scorecard.json").write_text(json.dumps(sc))
    rc, text = run("scorecard", "fill-obd", str(d))
    assert rc == 0, text
    assert "KeyError" not in text


@pytest.mark.parametrize("action", ["grade", "status", "render", "sheet", "handoff"])
def test_custom_check_without_severity(data_home, tmp_path, action):
    d = demo(tmp_path)
    sc = json.loads((d / "scorecard.json").read_text())
    sc["checks"].append({"id": "my_check", "group": "Custom", "label": "My check", "status": "fail", "value": "x"})
    sc["checks"].append({"id": "my_open", "group": "Custom", "label": "My open check", "status": "pending"})
    (d / "scorecard.json").write_text(json.dumps(sc))
    rc, text = run("scorecard", action, str(d))
    assert rc == 0, text
    assert "KeyError" not in text


def test_previsit_inspection_compare_on_demo_car(data_home, tmp_path):
    a, b = demo(tmp_path, "car-a"), demo(tmp_path, "car-b", drop=("battery",))
    for argv in (
        ("previsit", "draft", str(a)),
        ("previsit", "suggest", str(a), "No accidents, clean title, never cleared the codes."),
        ("inspection", "plan", str(a)),
        ("compare", str(a), str(b)),
        ("compare", str(a), str(b), "--json"),
    ):
        rc, text = run(*argv)
        assert rc == 0, (argv, text)
        assert "KeyError" not in text, argv
    # the plan added the photo checks the trimmed card lacked (ticket 29): `next` and `status` walk it, no KeyError
    for action in ("next", "status"):
        rc, text = run("inspection", action, str(a))
        assert rc == 0 and "KeyError" not in text, text
    assert run("inspection", "next", str(a))[1].startswith("Step 1/15 · engine bay · ")


def test_previsit_answer_that_records_nothing_adds_no_check(data_home, tmp_path):
    d = demo(tmp_path)
    rc, text = run("previsit", "answer", str(d), "--from", "seller", "--quote", "q", "--cleared", "unknown")
    assert rc == 0, text
    assert "codes_not_cleared" not in by_id(d)
