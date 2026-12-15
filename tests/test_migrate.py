"""`autodiag migrate`: copies an old car-diag checkout's cars and settings, never writes to it, safe to rerun."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from autodiag import config, home
from autodiag.cli import main
from autodiag.commands import migrate
from autodiag.contract import ExitCode
from conftest import OLD_CHECKOUT_FILES, make_old_checkout

OLD_FILE_COUNT = len(OLD_CHECKOUT_FILES) + 1  # plus the photo


def tree_digest(root: Path) -> str:
    """One checksum over every path, file content and mode under `root`."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        h.update(f"{p.relative_to(root)}|{st.st_mode}|{st.st_mtime_ns if p.is_file() else ''}\n".encode())
        if p.is_file() and not p.is_symlink():
            h.update(p.read_bytes())
    return h.hexdigest()


def files_under(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def run(capsys, old, *extra, as_json=True):
    code = main(["migrate", str(old), *extra, *(["--json"] if as_json else [])])
    out = capsys.readouterr()
    return code, (json.loads(out.out) if as_json else out)


def test_copies_every_car_with_equal_counts(temp_home, old_checkout, capsys):
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert out["changed"] is True
    by_name = {v["name"]: v for v in out["counts"]}
    assert set(by_name) == {"2014-honda-accord", "2009-toyota-corolla"}
    assert sum(v["old_files"] for v in by_name.values()) == OLD_FILE_COUNT
    for v in by_name.values():
        assert v["old_files"] == v["in_home"] == v["copied"]
    old_files = files_under(old_checkout / "vehicles")
    del old_files[".gitkeep"]
    assert files_under(home.vehicles_dir(temp_home)) == old_files
    assert (home.vehicles_dir(temp_home) / "2014-honda-accord/docs").is_dir()  # empty folders carry over
    assert home.list_vehicles(temp_home) == ["2009-toyota-corolla", "2014-honda-accord"]


def test_sets_up_a_missing_data_home(temp_home, old_checkout, capsys):
    assert not temp_home.exists()
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert home.require_home(write=True) == temp_home
    assert str(home.format_path(temp_home)) in out["files"]


def test_old_checkout_is_unchanged(old_checkout, capsys):
    before = tree_digest(old_checkout)
    assert run(capsys, old_checkout)[0] == 0
    assert run(capsys, old_checkout)[0] == 0
    assert tree_digest(old_checkout) == before


def test_second_run_changes_nothing(temp_home, old_checkout, capsys):
    run(capsys, old_checkout)
    before = tree_digest(temp_home)
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert out["files"] == []
    assert out["changed"] is False
    assert all(v["copied"] == 0 and v["already_there"] == v["old_files"] for v in out["counts"])
    assert tree_digest(temp_home) == before
    code, text = run(capsys, old_checkout, as_json=False)
    assert "Already migrated; nothing changed." in text.out


def test_never_replaces_or_deletes_a_file_in_the_data_home(data_home, old_checkout, capsys):
    car = home.vehicles_dir(data_home) / "2014-honda-accord"
    (car / "scans").mkdir(parents=True)
    (car / "profile.md").write_text("the owner's newer notes\n")
    (car / "scans/scan_2026-12-08_0930.md").write_text("a scan taken with autodiag\n")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert (car / "profile.md").read_text() == "the owner's newer notes\n"
    assert (car / "scans/scan_2026-12-08_0930.md").exists()
    accord = next(v for v in out["counts"] if v["name"] == "2014-honda-accord")
    assert accord["differ"] == ["profile.md"]
    assert accord["in_home"] == accord["old_files"]
    assert str(car / "profile.md") not in out["files"]
    assert any("different content" in n and "profile.md" in n for n in out["notes"])


def test_voice_carries_over_and_sync_is_dropped(temp_home, old_checkout, capsys):
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert config.get("voice.enabled", home=temp_home) is False
    assert "carried over" in out["voice"]
    assert any("sync" in n for n in out["notes"])
    printed = json.dumps(out)
    assert "example.com" not in printed and "someone" not in printed  # sync values are never echoed
    assert "sync" not in config.load_file(temp_home)


def test_voice_replaces_the_untouched_init_config(data_home, old_checkout, capsys):
    assert home.config_path(data_home).read_text() == config.template()
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert config.get("voice.enabled", home=data_home) is False
    assert str(home.config_path(data_home)) in out["files"]


def test_an_edited_config_is_left_alone(data_home, old_checkout, capsys):
    edited = '[adapter]\nport = "/dev/ttyUSB0"\n'
    home.config_path(data_home).write_text(edited)
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert home.config_path(data_home).read_text() == edited
    assert "not carried over" in out["voice"]
    assert any("enabled = false" in n for n in out["notes"])


def test_an_edited_config_that_already_matches_needs_no_note(data_home, old_checkout, capsys):
    home.config_path(data_home).write_text("[voice]\nenabled = false\n")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert "already" in out["voice"]
    assert not any("[voice]" in n for n in out["notes"])


@pytest.mark.parametrize("settings", [False, {}, {"voice": "loud"}, ["voice"]], ids=["none", "empty", "bad", "list"])
def test_missing_or_odd_settings_still_migrate(temp_home, tmp_path, settings, capsys):
    old = make_old_checkout(tmp_path / "car-diag", settings=settings)
    code, out = run(capsys, old)
    assert code == 0
    assert config.get("voice.enabled", home=temp_home) is True
    assert home.config_path(temp_home).read_text() == config.template()


def test_unreadable_settings_file_is_a_note(temp_home, tmp_path, capsys):
    old = make_old_checkout(tmp_path / "car-diag", settings=False)
    (old / ".car-diag.json").write_text("{not json")
    code, out = run(capsys, old)
    assert code == 0
    assert any(".car-diag.json" in n for n in out["notes"])


def test_prints_new_names_for_old_env_vars(old_checkout, monkeypatch, capsys):
    monkeypatch.setenv("CAR_DIAG_VOICE", "0")
    monkeypatch.setenv("CAR_DIAG_SYNC_KEY", "a-secret-value")
    monkeypatch.setenv("CAR_DIAG_MIC", "plughw:2,0")
    monkeypatch.setenv("CAR_DIAG_NO_PULL", "1")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert {e["old"]: e["new"] for e in out["env_vars"]} == {
        "CAR_DIAG_MIC": "AUTODIAG_DRIVE_MIC",
        "CAR_DIAG_NO_PULL": "AUTODIAG_PI_UPDATE",
        "CAR_DIAG_VOICE": "AUTODIAG_VOICE",
        "CAR_DIAG_SYNC_KEY": None,
    }
    code, text = run(capsys, old_checkout, as_json=False)
    assert "CAR_DIAG_VOICE: use AUTODIAG_VOICE" in text.out
    assert "a-secret-value" not in text.out


def test_text_shows_counts_per_vehicle(old_checkout, capsys):
    code, text = run(capsys, old_checkout, as_json=False)
    assert code == 0
    row = next(line for line in text.out.splitlines() if line.startswith("2014-honda-accord"))
    assert row.split() == ["2014-honda-accord", "6", "6", "6", "0"]
    assert f"{OLD_FILE_COUNT} files from the old checkout are in the data home: {OLD_FILE_COUNT} copied now" in text.out


def test_links_and_stray_files_are_skipped_with_a_note(old_checkout, tmp_path, capsys):
    outside = tmp_path / "outside.txt"
    outside.write_text("not part of the car\n")
    os.symlink(outside, old_checkout / "vehicles/2014-honda-accord/link.txt")
    os.symlink(tmp_path, old_checkout / "vehicles/2014-honda-accord/linked-dir")
    os.symlink(tmp_path, old_checkout / "vehicles/linked-car")
    (old_checkout / "vehicles/notes.txt").write_text("stray\n")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert out["changed"] is True
    assert {v["name"] for v in out["counts"]} == {"2014-honda-accord", "2009-toyota-corolla"}
    notes = " ".join(out["notes"])
    for name in ("link.txt", "linked-dir", "linked-car", "notes.txt"):
        assert name in notes
    assert sum(v["skipped"] for v in out["counts"]) == 2
    code, text = run(capsys, old_checkout, as_json=False)
    assert "4 link(s) or special file(s) were not copied" in text.out


@pytest.mark.parametrize("link", ["car", "vehicles", "subfolder"])
def test_never_writes_through_a_link_into_the_old_checkout(data_home, old_checkout, link, capsys):
    before = tree_digest(old_checkout)
    vehicles = home.vehicles_dir(data_home)
    if link == "car":
        os.symlink(old_checkout / "vehicles/2009-toyota-corolla", vehicles / "2014-honda-accord")
    elif link == "vehicles":
        vehicles.rmdir()
        os.symlink(old_checkout / "vehicles", vehicles)
    else:
        (vehicles / "2014-honda-accord").mkdir()
        os.symlink(old_checkout / "vehicles/2009-toyota-corolla", vehicles / "2014-honda-accord/scans")
    code, out = run(capsys, old_checkout)
    assert code == ExitCode.DATA
    assert out["error"] == "home_overlaps_old_checkout"
    assert tree_digest(old_checkout) == before


def test_an_unreadable_old_folder_fails_the_count_check(old_checkout, capsys):
    scans = old_checkout / "vehicles/2014-honda-accord/scans"
    scans.chmod(0)
    try:
        code, out = run(capsys, old_checkout)
    finally:
        scans.chmod(0o755)
    assert code == ExitCode.DATA
    assert out["error"] == "count_mismatch"
    assert "scans/ (could not list" in out["cause"]


def test_a_failed_date_copy_is_only_a_note(temp_home, old_checkout, monkeypatch, capsys):
    def no_stat(src, dest):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(migrate.shutil, "copystat", no_stat)
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert len(out["files"]) > OLD_FILE_COUNT
    assert any("could not keep its date" in n for n in out["notes"])


def test_linked_old_vehicles_folder_is_refused(tmp_path, capsys):
    real = make_old_checkout(tmp_path / "real")
    old = tmp_path / "car-diag"
    old.mkdir()
    os.symlink(real / "vehicles", old / "vehicles")
    code, out = run(capsys, old)
    assert code == ExitCode.DATA
    assert out["error"] == "old_vehicles_is_a_link"


def test_car_diag_vehicles_elsewhere_is_a_note(old_checkout, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CAR_DIAG_VEHICLES", str(tmp_path / "elsewhere"))
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert any("CAR_DIAG_VEHICLES points somewhere other" in n for n in out["notes"])
    assert str(tmp_path / "elsewhere") not in json.dumps(out)


def test_extra_setting_values_are_never_printed(old_checkout, capsys):
    (old_checkout / ".car-diag.json").write_text(json.dumps({"voice": True, "token": "a-secret-value"}))
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert any("token" in n for n in out["notes"])
    assert "a-secret-value" not in json.dumps(out)


def test_a_broken_config_still_copies_the_cars(data_home, old_checkout, capsys):
    home.config_path(data_home).write_text("[voice\n")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert "not carried over" in out["voice"]
    assert (home.vehicles_dir(data_home) / "2014-honda-accord/profile.md").exists()


def test_odd_vehicle_name_is_copied_with_a_note(temp_home, old_checkout, capsys):
    (old_checkout / "vehicles/My Car").mkdir()
    (old_checkout / "vehicles/My Car/profile.md").write_text("x\n")
    code, out = run(capsys, old_checkout)
    assert code == 0
    assert (home.vehicles_dir(temp_home) / "My Car/profile.md").exists()
    assert any("My Car" in n and "not a valid vehicle name" in n for n in out["notes"])


def test_a_failed_copy_fails_the_count_check(temp_home, old_checkout, monkeypatch, capsys):
    real = migrate._copy_new

    def flaky(src, dest):
        if src.name == "dash.jpg":
            raise OSError(28, "No space left on device")
        real(src, dest)

    monkeypatch.setattr(migrate, "_copy_new", flaky)
    code, out = run(capsys, old_checkout)
    assert code == ExitCode.DATA
    assert out["error"] == "count_mismatch"
    assert "2014-honda-accord: 6 in the old checkout, 5 in the data home" in out["cause"]
    assert "dash.jpg" in out["cause"]
    monkeypatch.setattr(migrate, "_copy_new", real)
    code, out = run(capsys, old_checkout)
    assert code == 0
    accord = next(v for v in out["counts"] if v["name"] == "2014-honda-accord")
    assert accord["copied"] == 1


def test_a_half_written_copy_is_removed(tmp_path, monkeypatch):
    src = tmp_path / "src.bin"
    src.write_bytes(b"x" * 10)
    dest = tmp_path / "dest.bin"

    def boom(fin, fout):
        fout.write(b"x")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(migrate.shutil, "copyfileobj", boom)
    with pytest.raises(OSError):
        migrate._copy_new(src, dest)
    assert not dest.exists()


def test_not_a_folder(capsys):
    code, out = run(capsys, "/dev/null")
    assert code == ExitCode.DATA
    assert out["error"] == "not_old_checkout"


def test_folder_without_vehicles(tmp_path, capsys):
    code, out = run(capsys, tmp_path)
    assert code == ExitCode.DATA
    assert out["error"] == "not_old_checkout"
    assert "vehicles/" in out["cause"]


def test_refuses_a_data_home_inside_the_old_checkout(old_checkout, monkeypatch, capsys):
    before = tree_digest(old_checkout)
    monkeypatch.setenv("AUTODIAG_HOME", str(old_checkout / "data"))
    code, out = run(capsys, old_checkout)
    assert code == ExitCode.DATA
    assert out["error"] == "home_overlaps_old_checkout"
    assert tree_digest(old_checkout) == before


def test_refuses_a_data_home_holding_the_old_checkout(old_checkout, monkeypatch, capsys):
    monkeypatch.setenv("AUTODIAG_HOME", str(old_checkout.parent))
    code, out = run(capsys, old_checkout)
    assert code == ExitCode.DATA
    assert out["error"] == "home_overlaps_old_checkout"


def test_refuses_a_newer_data_home(data_home, old_checkout, capsys):
    home.format_path(data_home).write_text(f"{home.FORMAT_VERSION + 1}\n")
    code, out = run(capsys, old_checkout)
    assert code == ExitCode.DATA
    assert out["error"] == "format_too_new"
    assert not (home.vehicles_dir(data_home) / "2014-honda-accord").exists()
