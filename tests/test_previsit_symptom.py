"""Ticket 24: the seller message's records question names parts only; a symptom issue is asked on its own."""

import json
from pathlib import Path

from autodiag.purchase import previsit as pv

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "previsit" / "scorecard.json"


def card(*issues, vin=None):
    sc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    sc["vehicle"]["vin"] = vin
    sc["listing"]["claims"] = []
    sc["model_issues"] = list(issues)
    return sc


PART = {"id": "cvt", "area": "CVT transmission", "kind": "part", "problem": "Judder and slipping"}
SYMPTOM = {"id": "vibration", "area": "Vibration when accelerating", "kind": "symptom", "problem": "Felt at 40 mph"}


def message(sc):
    m = pv.draft(sc)["seller_message"]
    return m["text"], m["questions"]


def test_records_line_names_the_part_and_the_symptom_is_its_own_question():
    for issues in ((PART, SYMPTOM), (SYMPTOM, PART)):  # order doesn't matter
        text, qs = message(card(*issues))
        records = next(q for q in qs if q.startswith("Do you have service records?"))
        assert records == "Do you have service records? Especially for the CVT transmission."
        assert "vibration" not in records.lower()
        assert "Have you noticed any vibration when accelerating?" in qs
        assert len(text) <= pv.MAX_MESSAGE_CHARS


def test_symptom_issue_with_its_own_seller_question_uses_it():
    s = {**SYMPTOM, "seller_question": "Does it shake when you pull away from a light?"}
    _, qs = message(card(PART, s))
    assert "Does it shake when you pull away from a light?" in qs
    assert qs.count("Does it shake when you pull away from a light?") == 1
    assert not any(q.startswith("Have you noticed") for q in qs)


def test_no_kind_is_a_part():
    _, qs = message(card({"id": "wp", "area": "Water pump"}))
    assert "Do you have service records? Especially for the water pump." in qs


def test_only_a_symptom_keeps_the_plain_records_question():
    _, qs = message(card(SYMPTOM))
    assert "Do you have service records?" in qs
    assert "Have you noticed any vibration when accelerating?" in qs


def test_long_message_keeps_required_questions_and_limit():
    long_part = {**PART, "seller_question": "x" * 300}
    text, qs = message(card(long_part, SYMPTOM))
    assert len(text) <= pv.MAX_MESSAGE_CHARS
    assert qs[1] == "Do you have service records? Especially for the CVT transmission."
