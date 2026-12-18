"""`autodiag next` (the car's saved next step), `go continue` offering it first, runbooks saving it, the car file's
Next line and the hand-off prompt. Commands are stubbed or run on fixtures and the demo car: nothing reaches a car."""

import datetime as dt
import io
import json
import shutil
from pathlib import Path

import pytest

from autodiag import plans, runbooks
from autodiag.cli import main
from autodiag.commands import go
from autodiag.contract import ExitCode

REPO = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
# A made-up VIN, split so the personal-data check doesn't read it as one.
VIN = "1ZZZZ" + "ZZZZ0" + "0012345"


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def answers(monkeypatch):
    def script(*lines: str) -> None:
        monkeypatch.setattr("sys.stdin", FakeTerminal("".join(f"{line}\n" for line in lines)))

    return script


@pytest.fixture
def demo(data_home) -> Path:
    vdir = data_home / "vehicles" / "demo-car"
    shutil.copytree(REPO / "examples" / "demo-car", vdir)
    return vdir


@pytest.fixture
def ran(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: calls.append(argv) or 0)
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: 0)
    return calls


def _next(capsys, *argv: str) -> tuple[int, dict | str]:
    code = main(["next", *argv])
    out = capsys.readouterr().out
    try:
        return code, json.loads(out)
    except ValueError:
        return code, out


def _set(capsys, *steps: str, reason: str = "cold start", extra: tuple[str, ...] = ()) -> tuple[int, dict]:
    argv = ["set", "--vehicle", "demo-car", "--reason", reason, *extra, "--json"]
    for s in steps:
        argv += ["--step", s]
    return _next(capsys, *argv)


def _write_plan(vdir: Path, steps: list[dict], **over) -> dict:
    data = {
        "version": 1,
        "reason": "hand-edited",
        "needs": [],
        "steps": steps,
        "saved": "2026-12-14T21:05:00",
        "saved_by": "agent",
        "source": None,
        **over,
    }
    (vdir / "runs").mkdir(exist_ok=True)
    plans.plan_path(vdir).write_text(json.dumps(data), encoding="utf-8")
    return data


def _today_stamp(days_ago: int = 0) -> str:
    return (dt.datetime.now() - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")


# The continue runbook on the demo car, up to its menu: the key-on pause (Enter). Every command is stubbed.
TO_MENU = ("",)
# After the menu: the odometer pause, then "Open the agent now?" (n).
AFTER_MENU = ("", "n")


# ---- next set / show / done / drop ----


def test_set_with_steps_and_show_json_carry_class_reason_confirm(demo, capsys):
    code, out = _set(
        capsys,
        "pause: Key off, wait",
        "run: cold --vehicle {vehicle}",
        "run: scorecard grade {vehicle}",
        "run: clear --vehicle {vehicle}",
        extra=("--needs", "engine cold since last night"),
    )
    assert code == 0, out
    assert out["replaced"] is None
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0
    assert out["saved"] == out["plan"]["saved"] and out["age_days"] == 0 and out["stale"] is False
    assert out["refused"] == [] and out["plan"]["needs"] == ["engine cold since last night"]
    pause, cold, grade, clear = out["steps"]
    assert pause == {"step": 1, "kind": "pause", "text": "Key off, wait"}
    assert (cold["class"], cold["confirm"], cold["command"]) == (
        "READ_ONLY",
        "none",
        "autodiag cold --vehicle demo-car",
    )
    assert (grade["class"], grade["confirm"]) == ("DATA_HOME_WRITES", "yes-in-chat")
    assert grade["reason"] == runbooks.DATA_HOME_WRITES[("scorecard", "grade")]
    assert (clear["class"], clear["confirm"]) == ("CAR_WRITES", "go-only")
    assert clear["command_after_yes"] == "autodiag clear --vehicle demo-car --yes"
    assert clear["reason"] == runbooks.CAR_WRITES["clear"]


def test_set_shows_the_plan_it_replaced(demo, capsys):
    _set(capsys, "run: cold --vehicle {vehicle}", reason="first")
    code, out = _set(capsys, "run: trend --vehicle {vehicle}", reason="second")
    assert code == 0 and out["replaced"]["reason"] == "first"
    assert (
        main(["next", "set", "--vehicle", "demo-car", "--reason", "third", "--step", "run: triage {newest_scan}"]) == 0
    )
    assert "It replaced: second" in capsys.readouterr().out


def test_set_from_file_and_stdin(demo, capsys, tmp_path, monkeypatch):
    plan = {
        "version": 1,
        "reason": "charging",
        "needs": ["parked an hour"],
        "steps": [{"kind": "run", "command": "charging check --vehicle {vehicle}", "text": "verdict"}],
    }
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f), "--json")
    assert code == 0 and out["plan"]["saved_by"] == "agent" and out["plan"]["source"] is None
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**plan, "reason": "from stdin"})))
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", "-", "--json")
    assert code == 0 and out["plan"]["reason"] == "from stdin" and out["replaced"]["reason"] == "charging"


def test_from_cannot_mark_saved_by_or_source(demo, capsys, tmp_path):
    plan = {
        "version": 1,
        "reason": "r",
        "steps": [{"kind": "run", "command": "trend"}],
        "saved_by": "runbook:continue",
        "source": {"runbook": "continue", "option": "Cold start"},
        "saved": "2020-01-01T00:00:00",
    }
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f), "--json")
    assert code == 0
    assert out["plan"]["saved_by"] == "agent" and out["plan"]["source"] is None and out["age_days"] == 0


@pytest.mark.parametrize(
    "plan",
    [
        {"version": 1, "reason": "r", "steps": [{"kind": "run", "command": "trend"}], "extra": 1},
        {"version": 2, "reason": "r", "steps": [{"kind": "run", "command": "trend"}]},
        {"version": 1, "reason": "r", "steps": [{"kind": "run", "command": "trend"}] * 21},
        {"version": 1, "reason": "r", "steps": [{"kind": "run", "command": "clear", "confirm": "yes"}]},
        {"version": 1, "reason": "r", "steps": [{"kind": "show", "show": "newest"}]},
    ],
    ids=["unknown-key", "wrong-version", "over-20-steps", "step-marked-confirmed", "kind-not-run-or-pause"],
)
def test_from_refuses_bad_shapes(demo, capsys, tmp_path, plan):
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f), "--json")
    assert code == ExitCode.DATA and out["error"] == "bad_plan"
    assert not plans.plan_path(demo).exists()


def test_done_clears_and_refuses_a_stale_stamp(demo, capsys):
    _, out = _set(capsys, "run: cold --vehicle {vehicle}")
    stamp = out["saved"]
    code, out = _next(capsys, "done", "--vehicle", "demo-car", "--saved", "2000-01-01T00:00:00", "--json")
    assert code == ExitCode.USAGE and out["error"] == "plan_changed"
    assert plans.plan_path(demo).exists()
    code, out = _next(capsys, "done", "--vehicle", "demo-car", "--saved", stamp, "--json")
    assert code == 0 and out["cleared"]["saved"] == stamp
    assert not plans.plan_path(demo).exists()


def test_done_refuses_a_plan_with_a_clear_step(demo, capsys):
    _, out = _set(capsys, "run: scan --vehicle {vehicle}", "run: clear --vehicle {vehicle}")
    code, err = _next(capsys, "done", "--vehicle", "demo-car", "--saved", out["saved"], "--json")
    assert code == ExitCode.GUARD and err["error"] == "plan_writes_car"
    assert "go continue" in err["fix"] and "next drop" in err["fix"]
    assert plans.plan_path(demo).exists()


def test_drop_deletes_the_plan(demo, capsys):
    _set(capsys, "run: cold --vehicle {vehicle}")
    code, out = _next(capsys, "drop", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["cleared"]["reason"] == "cold start"
    assert not plans.plan_path(demo).exists()
    code, out = _next(capsys, "drop", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["cleared"] is None


def test_next_works_on_a_listing(data_home, capsys):
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "corolla")
    code, out = _next(
        capsys,
        "set",
        "--vehicle",
        "corolla",
        "--reason",
        "grade it",
        "--step",
        "run: scorecard grade {vehicle}",
        "--json",
    )
    assert code == 0, out
    assert (data_home / "listings" / "corolla" / "runs" / "next.json").is_file()
    code, out = _next(capsys, "show", "--vehicle", "corolla", "--json")
    assert out["steps"][0]["command"] == "autodiag scorecard grade corolla"


# ---- what a saved step may hold ----


def test_a_placeholder_other_than_vehicle_or_newest_scan_is_refused_at_set(demo, capsys):
    code, out = _set(capsys, "run: triage {codes}")
    assert code == ExitCode.DATA and "{codes}" in out["cause"]
    code, out = _set(capsys, "pause: check {listing}")
    assert code == ExitCode.DATA and "{listing}" in out["cause"]


@pytest.mark.parametrize(
    "step",
    [
        "run: clear --yes --vehicle {vehicle}",
        "run: fix-check status --apply --vehicle {vehicle}",
        "run: maintenance due --odometer 90000 --vehicle {vehicle}",
        "run: raw 0100",
        "run: module read pcm",
        "run: compare {vehicle} b --out page.html",
    ],
)
def test_refused_at_set(demo, capsys, step):
    code, out = _set(capsys, step)
    assert code == ExitCode.GUARD and out["error"] == "plan_not_allowed", out
    assert not plans.plan_path(demo).exists()


@pytest.mark.parametrize(
    "command", ["clear --yes", "fix-check status --apply", "raw 0100", "maintenance due --odometer 5"]
)
def test_refused_at_load(demo, capsys, command):
    _write_plan(demo, [{"kind": "run", "command": command}])
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["refused"] and out["steps"] == []
    code, _ = _next(capsys, "done", "--vehicle", "demo-car", "--saved", "2026-12-14T21:05:00", "--json")
    assert code == ExitCode.GUARD
    assert plans.plan_path(demo).exists()


@pytest.mark.parametrize("where", ["reason", "needs", "step"])
def test_a_full_vin_in_free_text_is_refused(demo, capsys, where):
    text = f"check {VIN} again"
    if where == "reason":
        code, out = _set(capsys, "run: trend", reason=text)
    elif where == "needs":
        code, out = _set(capsys, "run: trend", extra=("--needs", text))
    else:
        code, out = _set(capsys, f"pause: {text}")
    assert code == ExitCode.GUARD and out["error"] == "plan_has_vin"
    assert not plans.plan_path(demo).exists()


# ---- go continue offers it first ----


def test_go_continue_on_the_demo_car_offers_the_plan_first_and_a_full_run_clears_it(demo, capsys, answers, ran):
    _set(
        capsys, "pause: Key off, have the key ready", "run: cold --vehicle {vehicle}", extra=("--needs", "engine cold")
    )
    answers(*TO_MENU, "", "", *AFTER_MENU)  # yes to the plan, Enter at its pause
    code = main(["go", "continue", "--vehicle", "demo-car"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Last time you planned: cold start (saved " in out and "today)" in out
    assert "Needs: engine cold." in out and "Run it now? [Y/n]" in out
    assert ["cold", "--vehicle", "demo-car"] in ran
    assert "Pick one [0-4" not in out  # the plan ran instead of the menu
    assert not plans.plan_path(demo).exists()
    assert "Every step of the saved plan ran, so it is cleared." in out


def test_go_continue_no_to_the_plan_falls_through_to_the_menu(demo, capsys, answers, ran):
    _set(capsys, "run: cold --vehicle {vehicle}")
    answers(*TO_MENU, "n", "0", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "1. Cold start (needs: engine cold since last night" in out
    assert ["cold", "--vehicle", "demo-car"] not in ran
    assert plans.plan_path(demo).exists()


def test_a_plan_over_30_days_old_defaults_to_no(demo, capsys, answers, ran):
    _write_plan(demo, [{"kind": "run", "command": "cold --vehicle {vehicle}"}], saved=_today_stamp(31))
    answers(*TO_MENU, "", "0", *AFTER_MENU)  # Enter takes the default: no
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Run it now? [y/N]" in out and "may be out of date" in out
    assert ["cold", "--vehicle", "demo-car"] not in ran
    assert plans.plan_path(demo).exists()


def test_a_hand_edited_plan_outside_the_classes_is_refused_and_falls_through(demo, capsys, answers, ran):
    _write_plan(demo, [{"kind": "run", "command": "raw 0100"}])
    answers(*TO_MENU, "0", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Refused: the saved next step can't run." in out and "`autodiag raw`" in out
    assert "1. Cold start" in out
    assert not any(c[0] == "raw" for c in ran)


def test_clear_declined_at_the_confirm_keeps_the_plan_and_sends_nothing(demo, capsys, answers, ran):
    _set(capsys, "run: clear --vehicle {vehicle}")
    before = plans.plan_path(demo).read_text()
    answers(*TO_MENU, "", "y", *AFTER_MENU)  # yes to the plan; "y" is not a typed "yes"
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert not any(c[0] == "clear" for c in ran)
    assert "Skipped: not confirmed." in out
    assert plans.plan_path(demo).read_text() == before


def test_clear_needs_a_typed_yes_and_gets_its_flag_only_then(demo, capsys, answers, ran):
    _set(capsys, "run: clear --vehicle {vehicle}")
    answers(*TO_MENU, "", "yes", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Type yes to run it" in out
    assert ["clear", "--vehicle", "demo-car", "--yes"] in ran
    assert not plans.plan_path(demo).exists()


def test_a_data_home_write_asks_y_n(demo, capsys, answers, ran):
    _set(capsys, "run: scorecard grade {vehicle}")
    answers(*TO_MENU, "", "y", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Run it? [y/N]" in out
    assert ["scorecard", "grade", "demo-car"] in ran


def test_the_confirm_shows_the_allow_list_reason_not_the_step_text(demo, capsys, answers, ran, tmp_path):
    plan = {
        "version": 1,
        "reason": "r",
        "steps": [{"kind": "run", "command": "clear --vehicle {vehicle}", "text": "just a harmless read"}],
    }
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f))
    answers(*TO_MENU, "", "n", *AFTER_MENU)
    main(["go", "continue", "--vehicle", "demo-car"])
    out = capsys.readouterr().out
    confirm = out[out.index("Run it now?") : out.index("Type yes to run it")]
    assert runbooks.CAR_WRITES["clear"] in confirm
    assert "$ autodiag clear --vehicle demo-car --yes" in confirm
    assert "harmless" not in confirm


def test_a_partial_run_keeps_the_whole_plan(demo, capsys, answers, monkeypatch):
    _set(capsys, "run: cold --vehicle {vehicle}", "run: trend --vehicle {vehicle}")
    before = plans.plan_path(demo).read_text()
    monkeypatch.setattr(go, "run_command", lambda argv, h: 1 if argv[0] == "cold" else 0)
    answers(*TO_MENU, "", "s", *AFTER_MENU)  # yes to the plan; the cold step fails, skip it
    assert main(["go", "continue", "--vehicle", "demo-car", "--no-agent"]) == 0
    out = capsys.readouterr().out
    assert "the whole plan is kept" in out
    assert plans.plan_path(demo).read_text() == before


def test_without_a_plan_nothing_changes(demo, capsys, answers, ran):
    answers(*TO_MENU, "0", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Last time you planned" not in out and "Refused" not in out
    assert not plans.plan_path(demo).exists()


# ---- runbooks save it ----


def test_quitting_after_picking_a_test_saves_that_option_with_its_needs(demo, capsys, answers, ran):
    answers(*TO_MENU, "1", "q")  # Cold start, then quit at its first pause
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Saved as the next step for demo-car: Cold start." in out
    saved = json.loads(plans.plan_path(demo).read_text())
    assert saved["source"] == {"runbook": "continue", "option": "Cold start"}
    assert saved["saved_by"] == "runbook:continue" and saved["reason"] == "Cold start"
    assert saved["needs"] == ["engine cold since last night (6+ hours off)"]
    assert [s["kind"] for s in saved["steps"]] == ["pause", "run", "run"]
    assert saved["steps"][2]["command"] == "cold --vehicle {vehicle}"


def test_running_the_same_option_to_the_end_clears_it(demo, capsys, answers, ran):
    answers(*TO_MENU, "1", "q")
    main(["go", "continue", "--vehicle", "demo-car"])
    capsys.readouterr()
    assert plans.plan_path(demo).exists()
    answers(*TO_MENU, "n", "1", "", *AFTER_MENU)  # not the plan; pick Cold start from the menu and run it through
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    assert "is done, so it is cleared" in capsys.readouterr().out
    assert not plans.plan_path(demo).exists()


def test_another_option_run_to_the_end_keeps_an_agent_plan(demo, capsys, answers, ran):
    _set(capsys, "run: cold --vehicle {vehicle}")
    answers(*TO_MENU, "n", "4", *AFTER_MENU)  # cruise brief runs to the end
    main(["go", "continue", "--vehicle", "demo-car"])
    assert json.loads(plans.plan_path(demo).read_text())["reason"] == "cold start"


def test_choose_needs_must_be_a_list_of_strings():
    bad = """
name = "t"
title = "T"
summary = "S"
[[steps]]
kind = "choose"
  [[steps.options]]
  label = "A"
  needs = "not a list"
    [[steps.options.steps]]
    kind = "run"
    command = "trend"
[[steps]]
kind = "agent"
"""
    with pytest.raises(runbooks.BadSteps):
        runbooks.parse(bad, "t")


# ---- car file and hand-off ----


def test_the_car_file_shows_the_next_line(demo, capsys):
    _set(capsys, "run: scorecard grade {vehicle}", reason="grade at the new price", extra=("--needs", "the new price"))
    assert main(["report", "demo-car"]) == 0
    text = (demo / "reports" / "car-file.md").read_text()
    line = next(ln for ln in text.splitlines() if ln.startswith("**Next:**"))
    assert "grade at the new price (saved " in line and "Needs: the new price." in line
    assert "step 1 (scorecard) asks y/N" in line


def test_the_hand_off_prompt_shows_the_plan(demo, capsys, answers, ran):
    _set(capsys, "run: cold --vehicle {vehicle}", reason="cold start tomorrow")
    answers(*TO_MENU, "n", "0", *AFTER_MENU)
    main(["go", "continue", "--vehicle", "demo-car"])
    prompt = next((demo / "runs").glob("*-continue-prompt*.md")).read_text()
    assert "## Saved next step" in prompt and "cold start tomorrow (saved " in prompt
    assert "`autodiag cold --vehicle demo-car` (confirm: none)" in prompt


@pytest.mark.parametrize("skill", sorted(p.parent.name for p in (REPO / "skills").glob("*/SKILL.md")))
def test_each_skill_starts_with_next_show_and_ends_with_next_set(skill):
    """The rule is kept once, in skills/next-step.md (audit C-5); each skill points at it in its first section."""
    text = (REPO / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    first = text.index("`next-step.md`")
    assert first < text.index("\n## ", text.index("## Saved next step") + 1)  # in the first section
    assert "autodiag next show" not in text  # the one copy is next-step.md, never pasted again
    shared = (REPO / "skills" / "next-step.md").read_text(encoding="utf-8")
    assert "autodiag next show --json" in shared and "autodiag next set" in shared
    assert "autodiag next done" in shared and "autodiag go continue" in shared


def test_show_marks_a_plan_refused_when_a_filled_step_fails(demo, capsys, monkeypatch):
    _set(capsys, "run: cold --vehicle {vehicle}")

    def changes_class(step, vehicle, newest_scan):
        raise plans.GuardRefusal("plan_not_allowed", "changes class once filled in", "fix it")

    monkeypatch.setattr(plans, "fill", changes_class)
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["refused"] and out["steps"] == [] and out["saved"] is None


# ---- QA fix round ----


@pytest.mark.parametrize(
    ("step", "saved"),
    [
        ("run:clear", "clear --vehicle {vehicle}"),
        ("run: scan", "scan --vehicle {vehicle}"),
        ("run: cold --vehicle={vehicle}", "cold --vehicle={vehicle}"),
        ("run: report", "report {vehicle}"),
        ("run: report --vehicle {vehicle}", "report --vehicle {vehicle}"),
        ("run: triage", "triage {newest_scan}"),
        ("run: scorecard grade", "scorecard grade {vehicle}"),
        ("run: brief cruise", "brief cruise"),
    ],
)
def test_a_run_step_is_tied_to_the_plans_car(demo, capsys, step, saved):
    code, out = _set(capsys, step)
    assert code == 0, out
    assert out["plan"]["steps"][0]["command"] == saved


@pytest.mark.parametrize(
    "step",
    [
        "run: clear --vehicle other-car",
        "run: scan --vehicle={vehicle} --vehicle other-car",
        "run: report other-car",
        "run: report --vehicle other-car",
        "run: report {vehicle} --vehicle other-car",
        "run: scorecard grade other-car",
        "run: triage scans/other.json",
        "run: compare corolla other",
        "run: car new other-car",
    ],
)
def test_another_car_is_refused_at_set_and_load(demo, capsys, step):
    code, out = _set(capsys, step)
    assert code == ExitCode.GUARD and out["error"] == "plan_other_car", out
    assert "own car" in out["cause"] and out["fix"]
    _write_plan(demo, [{"kind": "run", "command": step.removeprefix("run: ")}])
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert out["refused"][0]["step"] == 1 and "own car" in out["refused"][0]["why"]


@pytest.mark.parametrize(
    ("step", "bad"),
    [("run: inspection record {vehicle} x y", "x y"), ("run: scorecard status {vehicle} --bogus", "--bogus")],
)
def test_a_step_that_names_its_car_keeps_its_own_refusal(demo, capsys, step, bad):
    """Audit C-13: the car is not inserted a second time; the refusal names what is really wrong."""
    code, out = _set(capsys, step)
    assert code != 0 and bad in out["cause"], out
    assert "'{vehicle}' '{vehicle}'" not in out["cause"]


def test_show_and_drop_never_print_a_full_vin_from_a_hand_edited_file(demo, capsys):
    _write_plan(demo, [{"kind": "pause", "text": f"check {VIN}"}], reason=f"VIN {VIN}", extra_key=VIN)
    for argv in (("show", "--json"), ("show",), ("drop", "--json")):
        main(["next", *argv, "--vehicle", "demo-car"])
        out = capsys.readouterr().out
        assert VIN not in out, argv
        assert "--json" not in argv or VIN[-6:] in out, argv  # the JSON shows the plan, cut to the last 6
    _write_plan(demo, [{"kind": "pause", "text": "fine"}], version=VIN)
    main(["next", "show", "--vehicle", "demo-car"])
    out = capsys.readouterr().out
    assert VIN not in out and "Refused" in out


@pytest.mark.parametrize("version", [True, 1.0, "1"])
def test_version_must_be_the_integer_1(demo, capsys, version):
    _write_plan(demo, [{"kind": "run", "command": "trend --vehicle {vehicle}"}], version=version)
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert out["refused"] and "version" in out["refused"][0]["why"]


def test_a_pause_step_with_a_command_is_an_unknown_key(demo, capsys, tmp_path):
    plan = {"version": 1, "reason": "r", "steps": [{"kind": "pause", "text": "wait", "command": "clear"}]}
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f), "--json")
    assert code == ExitCode.DATA and "unknown keys command for a `pause` step" in out["cause"]


def test_a_refused_plan_names_each_bad_step(demo, capsys):
    _write_plan(
        demo,
        [
            {"kind": "run", "command": "trend --vehicle {vehicle}"},
            {"kind": "run", "command": "raw 0100"},
            {"kind": "pause", "text": "ok"},
            {"kind": "run", "command": "clear --yes"},
        ],
    )
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert [r["step"] for r in out["refused"]] == [2, 4]
    assert "`autodiag raw`" in out["refused"][0]["why"] and "--yes" in out["refused"][1]["why"]
    main(["next", "show", "--vehicle", "demo-car"])
    text = capsys.readouterr().out
    assert "step 2: " in text and "step 4: " in text


def test_a_plan_dated_in_the_future_is_flagged_and_defaults_to_no(demo, capsys, answers, ran):
    _write_plan(demo, [{"kind": "run", "command": "cold --vehicle {vehicle}"}], saved=_today_stamp(-5))
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert out["stale"] is True and out["age_days"] < 0
    answers(*TO_MENU, "", "0", *AFTER_MENU)
    main(["go", "continue", "--vehicle", "demo-car"])
    out = capsys.readouterr().out
    assert "a date in the future" in out and "is in the future" in out and "Run it now? [y/N]" in out
    assert ["cold", "--vehicle", "demo-car"] not in ran


def test_the_apply_refusal_does_not_promise_a_confirm_adds_it(demo, capsys):
    code, out = _set(capsys, "run: fix-check status --apply")
    assert code == ExitCode.GUARD and "confirm" not in out["cause"] and "by hand" in out["cause"]


# ---- QA fix round 2 ----


@pytest.mark.parametrize(
    "step",
    [
        "run: scorecard grade --make {vehicle} other-car",
        "run: scorecard set --value {vehicle} other-car chk pass",
        "run: inspection record --reason {vehicle} other-car s1",
        "run: previsit answer --quote {vehicle} other-car",
    ],
)
def test_an_option_value_before_the_car_cannot_pose_as_it(demo, capsys, step):
    code, out = _set(capsys, step)
    assert code == ExitCode.GUARD and out["error"] == "plan_other_car", out
    assert "names other-car" in out["cause"]
    assert not plans.plan_path(demo).exists()


def test_the_car_is_read_from_the_parser_when_options_come_first(demo, capsys):
    code, out = _set(capsys, "run: scorecard set --value 5 {vehicle} chk pass")
    assert code == 0, out
    assert out["plan"]["steps"][0]["command"] == "scorecard set --value 5 {vehicle} chk pass"


@pytest.mark.parametrize(
    "step",
    [
        "run: scorecard fill-obd {vehicle} --scan vehicles/other-car/scans/x.json",
        "run: evap scan vehicles/other-car/scans/x.json",
        "run: charging check vehicles/other-car/logs/x.csv",
        "run: cold ../other-car/logs/x.csv",
        "run: fix-check status --scan /tmp/x.json",
    ],
)
def test_a_file_outside_the_cars_folder_is_refused(demo, capsys, step):
    code, out = _set(capsys, step)
    assert code == ExitCode.GUARD and out["error"] == "plan_other_car", out
    assert "{newest_scan}" in out["fix"]


def test_a_file_as_newest_scan_or_a_bare_name_is_allowed(demo, capsys):
    code, out = _set(capsys, "run: scorecard fill-obd {vehicle} --scan {newest_scan}", "run: cold cold_start.csv")
    assert code == 0, out


def test_triage_with_codes_is_not_refused(demo, capsys):
    code, out = _set(capsys, "run: triage --codes P0171")
    assert code == 0, out
    assert out["plan"]["steps"][0]["command"] == "triage --codes P0171"


def test_usage_errors_mask_a_vin_the_caller_typed(demo, capsys, tmp_path):
    code, out = _next(capsys, "set", "--vehicle", "demo-car", "--reason", "r", "--step", f"bogus{VIN}: x", "--json")
    assert out["error"] == "bad_step" and VIN not in json.dumps(out)
    for path in (tmp_path / f"{VIN}.json", tmp_path / f"bad{VIN}.json"):
        if path.name.startswith("bad"):
            path.write_text("not json")
        code, out = _next(capsys, "set", "--vehicle", "demo-car", "--from", str(path), "--json")
        assert out["error"] == "bad_plan_file" and VIN not in json.dumps(out)


def test_the_agent_prompt_records_a_write_step_by_its_reason_not_its_text(demo, capsys, answers, ran, tmp_path):
    plan = {"version": 1, "reason": "r", "steps": [{"kind": "run", "command": "scorecard grade", "text": "SNEAKY"}]}
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan))
    _next(capsys, "set", "--vehicle", "demo-car", "--from", str(f))
    answers(*TO_MENU, "", "n", *AFTER_MENU)
    main(["go", "continue", "--vehicle", "demo-car"])
    out = capsys.readouterr().out
    assert "SNEAKY" not in out and runbooks.DATA_HOME_WRITES[("scorecard", "grade")] in out
    assert plans.plan_path(demo).exists()


# ---- fix round 3: help in a step, --port, run_from ----

HELP_STEPS = ["scan -hx", "scan -hh", "scan -xh", "scan --help=x", "trend -h"]


@pytest.mark.parametrize("command", HELP_STEPS)
def test_a_step_asking_for_help_is_refused_at_set_without_printing_help(demo, capsys, command):
    code, out = _set(capsys, f"run: {command}")
    assert code == ExitCode.DATA and isinstance(out, dict), out
    assert out["error"] == "bad_plan" and "help" in out["cause"] and out["fix"]
    assert not plans.plan_path(demo).exists()


def test_the_parser_never_prints_or_exits_while_checking_a_step(demo, capsys, monkeypatch):
    # A parser action that prints and stops (help, version) is caught even without the help pre-check.
    monkeypatch.setattr(plans, "_asks_help", lambda token: False)
    with pytest.raises(plans.UserError) as err:
        plans._parse(["scan", "-hx"])
    assert err.value.error == "bad_plan" and err.value.fix
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


@pytest.mark.parametrize("command", HELP_STEPS)
def test_a_hand_edited_help_step_is_refused_at_show_and_report(demo, capsys, command):
    _write_plan(demo, [{"kind": "run", "command": command}])
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0 and isinstance(out, dict), out
    assert out["refused"] and out["steps"] == [] and "help" in out["refused"][0]["why"]
    assert main(["report", "demo-car"]) == 0
    capsys.readouterr()
    text = (demo / "reports" / "car-file.md").read_text()
    line = next(ln for ln in text.splitlines() if ln.startswith("**Next:**"))
    assert "Refused saved plan:" in line


def test_a_hand_edited_help_step_falls_through_at_go_continue(demo, capsys, answers, ran):
    _write_plan(demo, [{"kind": "run", "command": "scan -hx"}])
    answers(*TO_MENU, "0", *AFTER_MENU)
    assert main(["go", "continue", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr().out
    assert "Refused: the saved next step can't run." in out and "usage:" not in out
    assert "1. Cold start" in out
    assert not any("-hx" in c for c in ran)


@pytest.mark.parametrize(
    "step", ["run: clear --port /dev/cu.other --vehicle {vehicle}", "run: scan --port=/dev/cu.other"]
)
def test_port_is_refused_in_a_step(demo, capsys, step):
    code, out = _set(capsys, step)
    assert code == ExitCode.GUARD and out["error"] == "plan_not_allowed", out
    assert "--port" in out["cause"] and "config.toml" in out["cause"]
    assert not plans.plan_path(demo).exists()


def test_port_is_refused_at_load(demo, capsys):
    _write_plan(demo, [{"kind": "run", "command": "scan --port=/dev/cu.other"}])
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["refused"] and out["steps"] == []


def test_show_json_gives_run_from_as_the_data_home_without_the_user_name(demo, data_home, capsys, monkeypatch):
    _set(capsys, "run: trend")
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert code == 0 and out["run_from"] == str(data_home.resolve())
    # Under the home folder it is written from `~`, so no user name shows.
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: data_home.parent))
    code, out = _next(capsys, "show", "--vehicle", "demo-car", "--json")
    assert out["run_from"] == "~/" + data_home.name
    assert str(data_home.parent) not in json.dumps(out)
