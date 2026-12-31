"""Ticket 56: a car you looked at and then bought has two folders of one name, listings/twin and vehicles/twin. Every
name autodiag gives reaches the folder it means when it is typed back, and a printed command works in a shell. Every
car and VIN is made up and on the allow-list."""

from __future__ import annotations

import json
import re
import shlex
import sys

import pytest

from autodiag import home
from autodiag.cli import main
from autodiag.contract import DataError, ExitCode
from autodiag.drive import control, unfiled
from autodiag.drive import notes as drive_notes
from test_car_commands import SAVES, Tty, held, plug, run  # noqa: F401 (plug: a fixture)
from test_unfiled import BUS, END, can, made_up_drive, snapshot
from test_which_car import OTHER_ENDING, save

NAME = "2099-01-02_test_drive_0730"
OWNED, LISTED = "vehicles/twin", "listings/twin"


@pytest.fixture
def twins(data_home):
    return save(data_home, "twin"), save(data_home, "twin", listing=True)


def wait(home_dir, **facts):
    folder = made_up_drive(home_dir, name=NAME, **{"vin": "no_vin", **facts})
    control.save(home_dir, {"started": "x", "stopped": "y", "log": str(folder / "logs" / f"{NAME}.csv")})
    return folder


def ending(car):
    path = car / "profile.md"
    return END in path.read_text(encoding="utf-8") if path.exists() else False


def test_the_longer_form_names_one_folder_and_a_plain_name_the_owned_car(twins, data_home):
    owned, listed = twins
    for name, want in {"twin": owned, OWNED: owned, LISTED: listed, "listings/TWIN": listed}.items():
        assert home.resolve_vehicle(data_home, name, listings=True) == want
    assert home.resolve_vehicle(data_home, OWNED) == owned
    with pytest.raises(DataError, match="only works on a car under"):
        home.resolve_vehicle(data_home, LISTED)
    assert [home.car_name(d) for d in twins] == ["twin", LISTED]


@pytest.mark.parametrize("name", ["vehicles/none", "listings/none"])
def test_a_longer_name_with_no_folder_says_so(name, twins, data_home):
    with pytest.raises(DataError, match="There is no vehicle named 'none'"):
        home.resolve_vehicle(data_home, name, listings=True)


def test_only_a_name_that_would_reach_the_other_folder_is_longer(data_home):
    other = save(data_home, "lot-car", listing=True)
    odd = save(data_home, "Twin")
    low = save(data_home, "twin", listing=True)
    assert [home.car_name(d) for d in (other, odd, low)] == ["lot-car", "Twin", "twin"]


# the VIN's verdict, and the cars the question names
QUESTIONS = {
    "several": ({"vin": "several", "vin_ending": END, "cars": [OWNED, LISTED]}, ["twin", LISTED]),
    "other_car": ({"vin": "match", "vin_ending": END, "cars": [LISTED], "typed": OWNED}, [LISTED]),
    "not_among": (
        {"vin": "several", "vin_ending": END, "cars": [LISTED, "vehicles/other"], "typed": OWNED},
        [LISTED, "other"],
    ),
}


@pytest.mark.parametrize("why", QUESTIONS)
@pytest.mark.parametrize("pick", ["twin", LISTED])
def test_an_answer_as_told_files_it_there(why, pick, twins, data_home, capsys):
    save(data_home, "other", profile=END)
    facts, names = QUESTIONS[why]
    wait(data_home, **facts)
    q = run(capsys, "drive", "status")["details"]["car_question"]
    assert (q["why"], q["cars"], q["saved_cars"]) == (why, names, ["other", "twin", LISTED])
    assert all(n in q["question"] for n in names)
    if why == "other_car":
        assert q["question"].startswith("You said twin, but") and f"that is {LISTED}." in q["question"]
    got = run(capsys, *shlex.split(q["command"].replace("<name>", shlex.quote(pick)))[1:])
    want, other = twins if pick == "twin" else twins[::-1]
    assert got["filed"] == [{"drive": NAME, "car": pick, "path": str(want)}]
    assert (want / "logs" / f"{NAME}.csv").is_file() and not (other / "logs").exists()
    assert not ending(other)


def test_a_listing_with_the_vin_on_file_now_is_suggested_by_its_longer_name(twins, data_home, capsys):
    owned, listed = twins
    wait(data_home, vin="unknown", vin_ending=END)
    (listed / "profile.md").write_text(f"- VIN ending: {END}\n", encoding="utf-8")
    q = run(capsys, "drive", "status")["details"]["car_question"]
    assert (q["why"], q["cars"], q["new_car_command"]) == ("on_file_now", [LISTED], None)
    assert "Rename" not in q["question"]
    capsys.readouterr()
    assert main(["brief", "cold-start"]) == 0
    said = capsys.readouterr().out
    command = f"autodiag car file {LISTED} {NAME}"
    assert f"`{command}`" in said
    run(capsys, *shlex.split(command)[1:])
    assert (listed / "logs" / f"{NAME}.csv").is_file() and not ending(owned)


@pytest.mark.parametrize("typed", [LISTED, "2"])
def test_the_question_at_the_terminal(typed, twins, plug, data_home, capsys, monkeypatch):  # noqa: F811
    owned, listed = twins
    plug(can())
    err = Tty()
    monkeypatch.setattr(sys, "stdin", Tty(f"{typed}\n"))
    monkeypatch.setattr(sys, "stderr", err)
    assert main(["scan"]) == 0
    assert "1. twin" in err.getvalue() and f"2. {LISTED}" in err.getvalue()
    assert list((listed / "scans").iterdir()) and not list((owned / "scans").iterdir())
    assert ending(listed) and not ending(owned) and f"under {LISTED}" in capsys.readouterr().out


@pytest.mark.parametrize("name", SAVES)
@pytest.mark.parametrize("typed", [OWNED, LISTED])
def test_a_typed_longer_name_saves_there(typed, name, twins, plug, data_home, capsys):  # noqa: F811
    plug(can())
    got = run(capsys, *SAVES[name][0], "--vehicle", typed)
    want, other = twins if typed == OWNED else twins[::-1]
    assert got["car"] == home.car_name(want) and held(data_home) == []
    assert got["files"] and all(f.startswith(f"{want}/") for f in got["files"]) and not ending(other)


def test_moving_a_drive_between_the_two(twins, data_home, capsys):
    owned, listed = twins
    wait(data_home)
    run(capsys, "car", "file", "twin", NAME)
    wrong = run(capsys, "car", "file", LISTED, NAME, code=ExitCode.USAGE)
    command = re.search(r"`(.*)`", wrong["fix"])[1]
    assert command == f"autodiag car file {LISTED} {NAME} --from twin"
    assert run(capsys, *shlex.split(command)[1:])["filed"][0]["car"] == LISTED
    run(capsys, "car", "file", OWNED, NAME, "--from", LISTED)
    assert (owned / "logs" / f"{NAME}.csv").is_file() and not (listed / "logs" / f"{NAME}.csv").exists()


def test_the_phone_server_gets_the_plain_name(twins, data_home):
    folder = wait(data_home, vin="several", vin_ending=END, cars=[OWNED, LISTED])
    log = folder / "logs" / f"{NAME}.csv"
    unfiled.answer(data_home, NAME, twins[1])
    assert unfiled.read_facts(twins[1] / "logs" / log.name)["car"] == "twin"
    assert unfiled.sure(data_home, twins[1] / "logs" / log.name) == twins[1]


# ------------------------------------------------------------------------------------ clear and module, owned cars only
@pytest.mark.parametrize("argv", [("clear", "--yes"), ("module", "read", "1940")])
def test_clear_and_module_never_use_the_listing(argv, twins, plug, data_home, capsys):  # noqa: F811
    owned, listed = twins
    (listed / "profile.md").write_text(f"- VIN ending: {END}\n", encoding="utf-8")
    (owned / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
    hw = plug(BUS["J1850 VPW"]())
    before = snapshot(data_home / "listings"), snapshot(data_home / "vehicles")
    for more, code in (((), ExitCode.DATA), (("--vehicle", LISTED), ExitCode.DATA), (("--vehicle", "twin"), 2)):
        got = run(capsys, *argv, *more, code=code)
        assert got["error"] in ("no_vehicle", "which_car") and "04" not in hw.log
        assert f"move {listed}" not in got["fix"] or more, "vehicles/twin is taken"
    assert (snapshot(data_home / "listings"), snapshot(data_home / "vehicles")) == before


# ------------------------------------------------------------------------------------------------ names with a space
def test_printed_commands_quote_a_name_with_a_space(data_home, capsys):
    car, other = save(data_home, "My Car"), save(data_home, "car-b")
    folder = wait(data_home)
    capsys.readouterr()
    assert main(["drive", "status", "--vehicle", "My Car"]) == 0
    command = f"autodiag car file 'My Car' {NAME}"
    assert f"`{command}`" in capsys.readouterr().out
    run(capsys, *shlex.split(command)[1:])
    assert not folder.exists() and (car / "logs" / f"{NAME}.csv").is_file()
    fix = run(capsys, "car", "file", "car-b", NAME, code=ExitCode.USAGE)["fix"]
    assert fix == f"To move it: `autodiag car file car-b {NAME} --from 'My Car'`."
    run(capsys, *shlex.split(re.search(r"`(.*)`", fix)[1])[1:])
    assert (other / "logs" / f"{NAME}.csv").is_file()
    assert "'My Car' <drive> --from <car>" in run(capsys, "car", "file", "My Car", code=ExitCode.USAGE)["fix"]


def test_the_commands_for_voice_notes_quote_it_too(data_home):
    car = save(data_home, "My Car")
    card = {"drive": {"notes": [{"wall": "07:31:00", "text": "a hum", "suggested": {"brakes": "warn"}}]}}
    (car / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
    (row,) = drive_notes.pending(car)[1]
    argv = shlex.split(row["command"])
    assert argv[argv.index("--vehicle") + 1] == "My Car"
    assert home.command("car", "file", "<name>", "a b") == "autodiag car file <name> 'a b'"


# ----------------------------------------------------------------------------------- a log another command still writes
def test_a_held_log_still_being_written_is_said_to_run(data_home, capsys):
    folder = made_up_drive(data_home, name=NAME, vin="no_vin")
    with unfiled.using(folder):
        q = run(capsys, "brief", "cold-start")["car_question"]
        assert (q["drive"], q["running"]) == (NAME, True)
    assert run(capsys, "brief", "cold-start")["car_question"]["running"] is False


def test_a_log_whose_vin_is_not_read_yet_asks_nothing(data_home, capsys):
    folder = made_up_drive(data_home, name=NAME)
    with unfiled.using(folder):
        assert run(capsys, "brief", "cold-start")["car_question"] is None
    assert run(capsys, "brief", "cold-start")["car_question"]["why"] == "no_vin"


# -------------------------------------------------------------------------------------------------------- a runbook
def test_go_takes_the_longer_name(twins, data_home, capsys):
    assert run(capsys, "go", "compare", "--plan")["mode"] == "plan"
    save(data_home, "other", profile=OTHER_ENDING)
    got = run(capsys, "next", "show", "--vehicle", LISTED)
    assert got["vehicle"] == LISTED
    clash = run(capsys, "next", "show", "--vehicle", "twin", code=ExitCode.DATA)
    assert OWNED in clash["fix"] and LISTED in clash["fix"]


def test_a_listing_that_is_not_there_is_not_offered_as_a_new_car(twins, data_home, capsys):
    wait(data_home)
    fix = run(capsys, "car", "file", "listings/none", NAME, code=ExitCode.DATA)["fix"]
    assert "car new" not in fix and LISTED in fix


def test_a_vin_mismatch_names_the_listing(twins, plug, data_home, capsys):  # noqa: F811
    (twins[1] / "profile.md").write_text(f"- VIN ending: {OTHER_ENDING}\n", encoding="utf-8")
    plug(can())
    got = run(capsys, "scan", "--vehicle", LISTED, code=ExitCode.GUARD)
    assert f"{LISTED}'s profile.md" in got["cause"] and f"{LISTED}/profile.md is wrong" in got["fix"]


@pytest.mark.parametrize("whole", [False, True])
def test_a_new_listing_by_its_longer_name_goes_in_the_data_home(whole, data_home, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    car = ("--year", "2014", "--make", "Honda", "--model", "Accord")
    run(capsys, "scorecard", "init", f"{data_home}/listings/new-one" if whole else "listings/new-one", *car)
    assert (data_home / "listings" / "new-one" / "scorecard.json").is_file() and not (tmp_path / "listings").exists()
