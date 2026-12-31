"""Ticket 58: what a trial of tickets 53 to 57 together found. Every car and VIN is made up and on the allow-list."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from autodiag import home
from autodiag.analysis import lean_check
from autodiag.cli import main
from autodiag.contract import ExitCode
from autodiag.drive import unfiled
from test_car_commands import plug, run  # noqa: F401 (plug: a fixture)
from test_unfiled import END, OTHER_VIN, PowerCut, can, facts_of, made_up_drive, quick, snapshot  # noqa: F401 (quick: a fixture)
from test_which_car import SAME_ENDING, VIN, save


# ----------------------------------------------------------- the whole VIN on file and the 6 characters a drive keeps
def test_a_scan_of_the_typed_car_since_then_settles_a_drive(plug, data_home, capsys):  # noqa: F811
    """The logger was killed; a scan of the same car saves its VIN, whole in the scan and the ending in profile.md."""
    c = save(data_home, "car-c")
    d = made_up_drive(data_home, vin="unknown", vin_ending=END, typed="vehicles/car-c")
    plug(can())
    run(capsys, "scan", "--vehicle", "car-c")
    assert [s.vin for s in unfiled.vin_check.saved_vins(c)] == [END, VIN]
    assert unfiled.file_drive(data_home, d.name).state == "filed"
    assert facts_of(c / "logs" / f"{d.name}.csv")["known_by"] == "typed"


def test_no_false_disagreement_with_the_same_vin_whole(data_home, capsys):
    c = save(data_home, "car-c", scans=[VIN])
    d = made_up_drive(data_home, vin="unknown", vin_ending=END)
    run(capsys, "car", "file", "car-c", d.name)
    start = json.loads((c / "logs" / f"{d.name}_start.json").read_text())
    assert "car_disagreement" not in start


@pytest.mark.parametrize("typed", ["vehicles/car-c", None])
def test_another_car_with_the_same_ending_is_still_another_car(typed, data_home, capsys):
    """Read whole, the VIN was not car-c's, though the last 6 are: kept with the drive, as those can't tell."""
    c = save(data_home, "car-c", scans=[SAME_ENDING])
    facts = unfiled.facts_of(data_home, VIN)
    assert (facts["vin"], facts["ruled_out"]) == ("unknown", ["vehicles/car-c"])
    d = made_up_drive(data_home, typed=typed, **facts)
    (w,) = run(capsys, "car", "file")["waiting"]
    held = unfiled.get(data_home, d.name)
    assert unfiled.car_question(data_home, held)["why"] == ("other_vin" if typed else "which_or_new")
    assert "on file now" not in w["question"]
    run(capsys, "car", "file", "car-c", d.name)
    start = json.loads((c / "logs" / f"{d.name}_start.json").read_text())
    assert "car-c has another VIN on file" in start["car_disagreement"]


def test_nothing_is_ruled_out_for_other_cars(data_home):
    save(data_home, "car-a", scans=[VIN])
    save(data_home, "car-b", profile="654321")
    assert "ruled_out" not in unfiled.facts_of(data_home, VIN)
    assert "ruled_out" not in unfiled.facts_of(data_home, SAME_ENDING.replace("123456", "100023"))


# -------------------------------------------------------------------------------- `car file` on what is already filed
@pytest.mark.parametrize("what", ["scan", "log"])
def test_car_file_on_a_filed_scan_says_which_car_has_it(what, plug, data_home, capsys):  # noqa: F811
    a, b = save(data_home, "car-a"), save(data_home, "car-b")
    plug(can())
    argv = ("scan",) if what == "scan" else ("log", "warm_idle", "0.2")
    drive = run(capsys, *argv)["car_question"]["drive"]
    run(capsys, "car", "file", "car-a", drive)
    where = "scans" if what == "scan" else "logs"
    (file,) = {p.stem for p in (a / where).iterdir() if p.suffix in (".md", ".csv")}
    for name in {drive, file}:  # its own name, or the file's
        got = run(capsys, "car", "file", "car-b", name, code=ExitCode.USAGE)
        assert got["error"] == "already_filed" and "car-a" in got["cause"]
        assert f"autodiag car file car-b {drive} --from car-a" in got["fix"]
    assert "already under car-a" in run(capsys, "car", "file", "car-a", drive, code=ExitCode.USAGE)["cause"]
    run(capsys, "car", "file", "car-b", drive, "--from", "car-a")
    assert list((b / where).glob(f"{file}.*")) and not list(a.rglob(f"{file}*")) and not list(a.rglob(f"{drive}*"))


def test_car_file_on_a_scan_saved_straight_to_its_car(plug, data_home, capsys):  # noqa: F811
    save(data_home, "car-a", profile=END)
    save(data_home, "car-b")
    plug(can())
    scan = Path(run(capsys, "scan")["files"][0]).stem
    got = run(capsys, "car", "file", "car-b", scan, code=ExitCode.USAGE)
    assert "is a scan under car-a" in got["cause"] and f"{scan}.json" in got["fix"]


def held_scans(plug, capsys, *vins):  # noqa: F811
    out = []
    for vin in vins:
        plug(can(vin))
        out.append(run(capsys, "scan")["car_question"]["drive"])
    return out


def test_an_answer_leaves_a_scan_of_another_car_with_the_same_ending(plug, data_home, capsys):  # noqa: F811
    a = save(data_home, "car-a")
    one, two, same = held_scans(plug, capsys, VIN, SAME_ENDING, VIN)
    got = run(capsys, "car", "file", "car-a", code=ExitCode.USAGE)
    assert got["error"] == "which_drive" and one in got["cause"] and two in got["cause"]
    got = run(capsys, "car", "file", "car-a", one)
    assert {f["drive"] for f in got["filed"]} == {one, same} and [w["drive"] for w in got["waiting"]] == [two]
    assert {json.loads(p.read_text())["vin"] for p in (a / "scans").glob("*.json")} == {VIN}
    q = unfiled.car_question(data_home, unfiled.get(data_home, two))
    assert q["why"] == "which_or_new"  # car-a's own scan has another whole VIN


def test_a_drives_answer_is_not_about_two_scans_of_different_cars(plug, data_home, capsys):  # noqa: F811
    a = save(data_home, "car-a")
    d = made_up_drive(data_home, name="2020-01-02_test_drive_0730", vin="unknown", vin_ending=END)
    scans = held_scans(plug, capsys, VIN, SAME_ENDING)
    assert run(capsys, "car", "file", "car-a", code=ExitCode.USAGE)["error"] == "which_drive"
    got = run(capsys, "car", "file", "car-a", d.name)
    assert [f["drive"] for f in got["filed"]] == [d.name]
    assert sorted(w["drive"] for w in got["waiting"]) == sorted(scans) and not list((a / "scans").glob("*"))


def test_from_takes_a_scans_file_name(plug, data_home, capsys):  # noqa: F811
    a, b = save(data_home, "car-a"), save(data_home, "car-b")
    (drive,) = held_scans(plug, capsys, VIN)
    run(capsys, "car", "file", "car-a", drive)
    (file,) = (a / "scans").glob("*.md")
    run(capsys, "car", "file", "car-b", file.name, "--from", "car-a")
    assert (b / "scans" / file.name).is_file() and not list(a.rglob(f"{file.stem}*")) + list(a.rglob(f"{drive}*"))


def test_from_with_a_scan_saved_straight_to_its_car(plug, data_home, capsys):  # noqa: F811
    save(data_home, "car-a", profile=END)
    save(data_home, "car-b")
    plug(can())
    scan = Path(run(capsys, "scan")["files"][0]).stem
    want = run(capsys, "car", "file", "car-b", scan, code=ExitCode.USAGE)
    assert run(capsys, "car", "file", "car-b", scan, "--from", "car-a", code=ExitCode.USAGE) == want


def test_an_advert_never_makes_an_answer_a_disagreement(data_home, capsys):
    c = save(data_home, "car-c", profile=END, card=OTHER_VIN, scans=[VIN])
    d = made_up_drive(data_home, vin="unknown", vin_ending=END)
    q = unfiled.car_question(data_home, unfiled.get(data_home, d.name))
    assert q["cars"] == ["car-c"]
    run(capsys, "car", "file", "car-c", d.name)
    assert "car_disagreement" not in json.loads((c / "logs" / f"{d.name}_start.json").read_text())


# ------------------------------------------------------------------------------- the marks 0.6 kept in one file a day
DAY, HUNT = "2099-01-02", "2099-01-02_0730_leak_hunt"
MARKS = "07:29:00 before\n07:30:10 intake front\nNOTE 07:30:20 windy\n07:30:59 late\n08:10:00 next hunt\n"


def hunt(car, name, first, last):
    (car / "logs").mkdir(exist_ok=True)
    log = car / "logs" / f"{name}.csv"
    log.write_text(f"t_s,wall,rpm\n0,{first},900\n1,{last},900\n", encoding="utf-8")
    return log


@pytest.fixture
def old_hunt(data_home):
    a, b = save(data_home, "car-a"), save(data_home, "car-b")
    hunt(a, HUNT, "07:30:00", "07:30:55")
    day = a / "logs" / f"{DAY}_spray_marks.txt"
    day.write_text(MARKS, encoding="utf-8")
    return a, b, day


def test_a_moved_hunt_takes_its_marks_from_the_days_file(old_hunt, capsys):
    a, b, day = old_hunt
    hunt(a, f"{DAY}_0809_leak_hunt", "08:09:00", "08:11:00")
    got = run(capsys, "car", "file", "car-b", HUNT, "--from", "car-a")
    own = b / "logs" / f"{HUNT}_marks.txt"
    assert own.read_text(encoding="utf-8") == "07:30:10 intake front\n07:30:59 late\n" and str(own) in got["files"]
    assert day.read_text(encoding="utf-8") == "07:29:00 before\nNOTE 07:30:20 windy\n08:10:00 next hunt\n"


def test_the_days_file_goes_when_nothing_is_left_in_it(old_hunt, capsys):
    a, b, day = old_hunt
    day.write_text("07:30:10 intake front", encoding="utf-8")
    assert main(["car", "file", "car-b", HUNT, "--from", "car-a"]) == 0
    assert "1 mark made during it went with it" in capsys.readouterr().out and not day.exists()


@pytest.mark.parametrize("why", ["two hunts at once", "past midnight", "no times", "a file of the user's own"])
def test_marks_that_may_be_another_logs_stay_and_are_named(why, old_hunt, capsys):
    a, b, day = old_hunt
    if why == "two hunts at once":
        hunt(a, f"{DAY}_0730_other", "07:30:05", "07:31:30")
    elif why == "past midnight":
        hunt(a, HUNT, "23:59:00", "00:01:00")
    elif why == "no times":
        (a / "logs" / f"{HUNT}.csv").write_text("t_s,rpm\n0,900\n", encoding="utf-8")
    else:
        day = day.rename(day.with_name(f"{DAY}_my_marks.txt"))
    assert main(["car", "file", "car-b", HUNT, "--from", "car-a"]) == 0
    out = capsys.readouterr().out
    assert day.read_text(encoding="utf-8") == MARKS and not (b / "logs" / f"{HUNT}_marks.txt").exists()
    use = home.command("lean", "spray", str(b / "logs" / f"{HUNT}.csv"), "--marks", str(day))
    assert f"{day} has marks that may be this log's" in out and use in out


def test_no_word_about_marks_of_another_time_or_for_a_scan(old_hunt, capsys):
    a, b, day = old_hunt
    day.write_text("09:00:00 later\n", encoding="utf-8")
    assert main(["car", "file", "car-b", HUNT, "--from", "car-a"]) == 0
    assert "mark" not in capsys.readouterr().out
    assert lean_check.claim_marks(a / "logs" / f"{DAY}_0900_scan.csv") == (0, [])


def test_a_refused_move_leaves_the_marks_alone(old_hunt, capsys):
    a, b, day = old_hunt
    (b / "logs").mkdir()
    (b / "logs" / f"{HUNT}_car.json").write_text("{}")
    (a / "logs" / f"{HUNT}_car.json").write_text('{"vin": null}')
    before = snapshot(a)
    assert run(capsys, "car", "file", "car-b", HUNT, "--from", "car-a", code=ExitCode.DATA)["error"] == "not_filed"
    assert snapshot(a) == before


def test_another_marks_file_of_that_name_is_never_added_to(old_hunt, capsys):
    a, b, day = old_hunt
    (b / "logs").mkdir()
    (b / "logs" / f"{HUNT}_marks.txt").write_text("07:30:00 mine\n")
    got = run(capsys, "car", "file", "car-b", HUNT, "--from", "car-a")
    assert got["marks_left"] == [str(day)] and day.read_text(encoding="utf-8") == MARKS
    assert (b / "logs" / f"{HUNT}_marks.txt").read_text() == "07:30:00 mine\n"


def test_marks_cut_short_between_the_two_files(old_hunt, monkeypatch):
    """Written to the log's own file, then the power goes: the next try has each mark once."""
    a, _, day = old_hunt
    log, real = a / "logs" / f"{HUNT}.csv", os.replace

    def cut(old, new):
        if Path(new) == day:
            raise KeyboardInterrupt
        real(old, new)

    monkeypatch.setattr(os, "replace", cut)
    with pytest.raises(KeyboardInterrupt):
        lean_check.claim_marks(log)
    monkeypatch.setattr(os, "replace", real)
    assert day.read_text(encoding="utf-8") == MARKS
    lean_check.claim_marks(log)
    assert [m["label"] for m in lean_check.parse_marks(lean_check.default_marks(log))].count("intake front") == 1


@pytest.mark.parametrize("own", ["", "07:30:40 mine\n"])
@pytest.mark.parametrize("where", ["no room", "not replaced"])
def test_marks_are_in_one_car_when_the_days_file_cant_be_written(where, own, old_hunt, monkeypatch, capsys):
    """On a full disk nothing can be written from then on either, so nothing could be put back."""
    a, b, day = old_hunt
    mine = a / "logs" / f"{HUNT}_marks.txt"
    if own:
        mine.write_text(own)
    write, replace, stop = Path.write_text, os.replace, []

    def full(path, *args, **kw):
        if day.name in path.name or stop:
            stop.append(path)
            raise OSError(28, "No space left on device")
        return write(path, *args, **kw)

    def kept(old, new):
        if Path(new) == day:
            raise PermissionError(13, "Permission denied")
        return replace(old, new)

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", full) if where == "no room" else m.setattr(os, "replace", kept)
        got = run(capsys, "car", "file", "car-b", HUNT, "--from", "car-a")
    assert got["marks_left"] == [str(day)] and day.read_text(encoding="utf-8") == MARKS
    moved = b / "logs" / mine.name
    assert not list(a.rglob(f"*{HUNT}*")) and (moved.read_text() if moved.exists() else "") == own
    assert not list(a.rglob("*autodiag-tmp"))


def test_a_log_without_times_in_another_car_leaves_the_marks_alone(old_hunt, data_home, capsys):
    _, b, _ = old_hunt
    (save(data_home, "car-c") / "logs").mkdir(exist_ok=True)
    (data_home / f"vehicles/car-c/logs/{DAY}_1200_charging.csv").write_text("t,volts\n0,14.1\n")
    run(capsys, "car", "file", "car-b", HUNT, "--from", "car-a")
    assert "07:30:10" in (b / "logs" / f"{HUNT}_marks.txt").read_text(encoding="utf-8")


def test_a_mark_of_two_hunts_stays_unsure_after_one_was_moved(old_hunt, capsys):
    a, b, day = old_hunt
    other = f"{DAY}_0730_leak_hunt_2"
    hunt(a, other, "07:30:03", "07:30:55")
    for name in (HUNT, other):
        got = run(capsys, "car", "file", "car-b", name, "--from", "car-a")
        assert got["marks_left"] == [str(day)] and day.read_text(encoding="utf-8") == MARKS
        assert not list((b / "logs").glob("*_marks.txt"))
    assert main(["lean", "spray", str(b / "logs" / f"{HUNT}.csv"), "--marks", str(day)]) in (0, ExitCode.DATA)
    assert "07:30:10" in day.read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- the car of `go` and `next`, by its name
@pytest.mark.parametrize("typed", ["My Car", "my car", "vehicles/My Car"])
def test_next_and_go_take_any_saved_cars_folder(typed, data_home, capsys):
    save(data_home, "My Car")
    args = ("--reason", "cold start", "--step", "run: cold", "--step", "pause: Key off", "--vehicle", typed)
    got = run(capsys, "next", "set", *args)
    assert got["vehicle"] == "My Car" and got["steps"][0]["command"] == "autodiag cold --vehicle 'My Car'"
    assert (data_home / "vehicles" / "My Car" / "runs" / "next.json").is_file()
    plan = run(capsys, "next", "show", "--vehicle", typed)
    assert plan["steps"] == got["steps"]
    steps = run(capsys, "go", "continue", "--plan", "--vehicle", typed)
    name = "'vehicles/My Car'" if typed.startswith("vehicles/") else "'My Car'"
    assert any(f"--vehicle {name}" in (s["command"] or "") for s in all_steps(steps["steps"]))
    run(capsys, "next", "done", "--saved", plan["saved"], "--vehicle", typed)
    assert not (data_home / "vehicles" / "My Car" / "runs" / "next.json").exists()


def all_steps(steps):
    for s in steps:
        yield s
        for sub in (s.get("steps") or [], *(o["steps"] for o in s.get("options") or [])):
            yield from all_steps(sub)


def test_go_offers_every_saved_car(data_home, monkeypatch, capsys):
    from autodiag.commands import go

    save(data_home, "My Car")
    save(data_home, "car-a")
    save(data_home, "my car", listing=True)
    assert go._cars(data_home) == ["My Car", "car-a"]
    assert go._cars(data_home, listings=True) == ["vehicles/My Car", "car-a", "listings/my car"]
    monkeypatch.setattr(go, "_until", lambda *a, **k: "1")
    assert go._pick_vehicle(data_home, None) == "My Car"


def test_a_name_no_folder_has_is_still_an_error(data_home, capsys):
    save(data_home, "car-a")
    got = run(capsys, "next", "show", "--vehicle", "car-x", code=ExitCode.DATA)
    assert got["error"] == "no_vehicle" and "car-a" in got["cause"]
    save(data_home, "seen", listing=True)
    assert run(capsys, "go", "light", "--plan", "--vehicle", "seen", code=ExitCode.DATA)["error"] == (
        "listing_not_used"
    )


def test_next_for_a_default_car_whose_name_a_listing_has_too(data_home, monkeypatch, capsys):
    """It is the owned car, and a waiting question shows. Its steps name the folder, as `compare` looks among listings
    first."""
    own = save(data_home, "car-a")
    save(data_home, "car-a", listing=True)
    monkeypatch.setenv("AUTODIAG_VEHICLE", "car-a")
    made_up_drive(data_home, vin="no_vin")
    got = run(capsys, "next", "show")
    assert got["vehicle"] == "car-a" and got["car_question"]["why"] == "no_vin"
    got = run(
        capsys, "next", "set", "--reason", "cold start", "--step", "run: cold", "--step", "run: compare {vehicle}"
    )
    assert [s["command"] for s in got["steps"]] == [
        "autodiag cold --vehicle vehicles/car-a", "autodiag compare vehicles/car-a"
    ]  # fmt: skip
    assert (own / "runs" / "next.json").is_file()
    assert run(capsys, "next", "show", "--vehicle", "listings/car-a")["vehicle"] == "listings/car-a"


# ------------------------------------------------------------- a kill while the files of a scan or a leak hunt move
def held_result(home_dir, what, name):
    """What `scan` or `leak-hunt` leaves in unfiled/ when it couldn't tell the car, with a mark for the hunt."""
    folder = home_dir / "unfiled" / name
    (folder / "logs").mkdir(parents=True)
    facts = {"vin": "unknown", "vin_ending": END, "cars": [], "typed": None, "car": None, "known_by": None}
    if what == "scan":
        (folder / "scans").mkdir()
        facts["files"] = [f"scans/scan_{name}.md", f"scans/scan_{name}.json"]
        for f in facts["files"]:
            (folder / f).write_text(f"made up {f}")
    else:
        (folder / "logs" / f"{name}.csv").write_text("t_s,wall,rpm\n0,07:30:00,900\n")
        (folder / "logs" / f"{name}_marks.txt").write_text("07:30:00 intake\n")
    (folder / "logs" / f"{name}_car.json").write_text(json.dumps(facts))
    return folder


@pytest.mark.parametrize("source", ["unfiled", "another car"])
@pytest.mark.parametrize("what", ["scan", "leak_hunt"])
def test_a_kill_at_every_step_of_moving_a_scan_or_a_leak_hunt(what, source, data_home, monkeypatch, capsys):
    """Stopped before every change to the disk in turn, then `car file`: each file is there once and whole."""
    steps = {n: getattr(os, n) for n in ("link", "unlink", "replace", "rename", "rmdir")}
    count, cut_at = [0], [0]

    def step(name):
        def do(*a, **k):
            if count[0] == cut_at[0]:
                raise PowerCut
            count[0] += 1
            return steps[name](*a, **k)

        return do

    finished = False
    while not finished:
        n = cut_at[0]
        name, to, old = f"2099-01-02_{n:04d}_{what}", save(data_home, f"to-{n}"), save(data_home, f"old-{n}")
        folder = held_result(data_home, what, name)
        if source != "unfiled":
            assert unfiled.answer(data_home, name, old)[0].state == "filed"
            (old / "profile.md").unlink()  # (it got the VIN ending)
        at = folder if source == "unfiled" else old
        files = {k: v for k, v in snapshot(at).items() if name in k and not k.endswith("_car.json")}
        count[0] = 0
        with monkeypatch.context() as m:
            for s in steps:
                m.setattr(os, s, step(s))
            try:
                if source == "unfiled":
                    unfiled.answer(data_home, name, to)
                else:
                    unfiled.move(data_home, name, old, to)
                finished = True
            except PowerCut:
                pass
        got = run(capsys, "car", "file")
        everywhere = {k: v for k, v in snapshot(data_home).items() if name in k}
        everywhere = {k: v for k, v in everywhere.items() if not k.endswith(("_car.json", ".tmp"))}
        if any(k.startswith(f"vehicles/to-{n}/") for k in everywhere):
            assert everywhere == {f"vehicles/to-{n}/{k}": v for k, v in files.items()}
            assert facts_of(to / "logs" / f"{name}.csv")["car"] == to.name and not folder.exists()
        else:  # stopped before it was written down where they go: nothing moved, and it can be asked again
            assert everywhere == {f"{at.relative_to(data_home)}/{k}": v for k, v in files.items()}
            if source == "unfiled":
                assert name in [w["drive"] for w in got["waiting"]]
                shutil.rmtree(folder)
        cut_at[0] += 1
    assert cut_at[0] > 10


def test_go_runs_the_plan_with_the_command_next_shows(data_home, monkeypatch, capsys):
    """`compare` looks among listings first, so the plain name would be the listing's."""
    from autodiag import plans, runbooks
    from autodiag.commands import go

    own = save(data_home, "car-a")
    save(data_home, "car-a", listing=True)
    run(capsys, "next", "set", "--reason", "x", "--step", "run: compare {vehicle}", "--vehicle", "car-a")
    ran = []
    monkeypatch.setattr(go._Run, "execute", lambda self, step, argv, *a, **k: ran.append(argv))
    r = go._Run(runbooks.load("continue"), data_home, "car-a")
    monkeypatch.setattr(go, "_until", lambda *a, **k: "y")
    r._plan_step(plans.read(own).steps[0])
    assert ran == [["compare", "vehicles/car-a"]]
