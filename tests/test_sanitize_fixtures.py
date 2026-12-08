"""scripts/sanitize_fixtures.py: every VIN in a ported fixture becomes a fake with a valid check digit."""

import check_personal_data as cpd
import sanitize_fixtures as sf

# Made-up VINs, built here so no VIN-shaped literal sits in the repo.
A = "1HG" + "CM82633" + "A" + "123456"  # check digit wrong on purpose (position 9 is "3")
B = "2T1" + "BURHE0J" + "C" + "654321"


def sanitizer(tmp_path, vins=()):
    allow = tmp_path / "allow.toml"
    allow.write_text("vins = [" + ", ".join(f'"{v}"' for v in vins) + "]\nemails = []\n")
    return sf.Sanitizer(cpd.Allowlist.load(allow)), allow


def test_check_digit_known_example():
    assert sf.check_digit("1M8GDM9A" + "X" + "KP042788") == "X"  # the usual worked example
    assert sf.valid("1M8GDM9A" + "X" + "KP042788")


def test_fake_keeps_maker_year_and_last_six_and_is_valid(tmp_path):
    s, _ = sanitizer(tmp_path)
    f = s.fake(A)
    assert sf.valid(f)
    assert f[:3] == A[:3] and f[9] == A[9] and f[-6:] == A[-6:]
    assert f[3:8] == "FAKE0"
    assert s.fake(A) == f and s.fake(A.lower()) == f  # same real VIN, same fake


def test_two_vins_never_share_a_fake(tmp_path):
    s, _ = sanitizer(tmp_path)
    twin = A[:3] + "ZZZZZ" + A[8:]  # same maker, year and last 6
    assert s.fake(A) != s.fake(twin)
    assert sf.valid(s.fake(twin))


def test_text_swaps_full_and_masks_masked(tmp_path):
    s, _ = sanitizer(tmp_path)
    shown = A[:11] + "*" * 6
    tail = "***" + A[3:11] + A[-6:]
    out = s.text(f'vin "{A}", masked {shown} and {tail}, again {A}.')
    fake = s.fake(A)
    assert out == f'vin "{fake}", masked {A[:3]}{"*" * 14} and {"*" * 11}{A[-6:]}, again {fake}.'
    assert cpd.scan_text(out, "x", cpd.Allowlist(frozenset({fake}), ())) == []


def test_second_run_changes_nothing(tmp_path):
    s, allow = sanitizer(tmp_path)
    once = s.text(f"{A} {B}")
    sf.add_to_allowlist(allow, list(s.fakes.values()))
    again, _ = sanitizer(tmp_path, vins=list(s.fakes.values()))
    assert again.text(once) == once


def test_main_rewrites_files_and_fills_the_allowlist(tmp_path, capsys):
    fixture = tmp_path / "fixtures" / "scan.json"
    fixture.parent.mkdir()
    fixture.write_text(f'{{"vin": "{B}"}}\n')
    allow = tmp_path / "allow.toml"
    allow.write_text("# fakes\nvins = []\n\nemails = []\n")
    assert sf.main(["--allowlist", str(allow), "--check", str(tmp_path / "fixtures")]) == 1
    assert B in fixture.read_text()
    assert sf.main(["--allowlist", str(allow), str(tmp_path / "fixtures")]) == 0
    assert B not in fixture.read_text()
    loaded = cpd.Allowlist.load(allow)
    assert len(loaded.vins) == 1 and next(iter(loaded.vins)) in fixture.read_text()
    assert "emails = []" in allow.read_text()
    assert sf.main(["--allowlist", str(allow), "--check", str(tmp_path / "fixtures")]) == 0
