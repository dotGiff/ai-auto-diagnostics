"""Personal-data check. Planted values are built at runtime so this file itself stays clean."""

import subprocess
from pathlib import Path

import pytest

import check_personal_data as cpd
from conftest import REPO_ROOT

# A made-up 17-character VIN, assembled so no full VIN appears in the source.
FAKE_VIN = "".join(["9ZY", "TEST", "0ABC", "123456"])
EMAIL = "someone" + "@" + "mailbox.test"


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    write(tmp_path, "README.md", "# demo\nNothing personal here.\n")
    write(tmp_path, "src/pkg/mod.py", "x = 1\n")
    return tmp_path


def test_fake_vin_shape():
    assert len(FAKE_VIN) == 17


def test_clean_tree_passes(tree, capsys):
    assert cpd.main(["--root", str(tree)]) == 0
    assert "OK" in capsys.readouterr().out


def test_planted_full_vin_fails(tree, capsys):
    write(tree, "examples/profile.md", f"VIN: {FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "examples/profile.md:1: full VIN" in out
    assert FAKE_VIN not in out, "the CI log must not repeat the VIN"
    assert FAKE_VIN[-6:] in out


def test_lowercase_vin_fails(tree):
    write(tree, "notes.txt", f"vin={FAKE_VIN.lower()}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_last_six_only_passes(tree):
    write(tree, "examples/profile.md", f"VIN ends {FAKE_VIN[-6:]}\nMasked: {'X' * 11}{FAKE_VIN[-6:]}\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_allowlisted_fake_vin_passes(tree):
    write(tree, "tests/fixtures/scan.json", f'{{"vin": "{FAKE_VIN}"}}\n')
    write(tree, cpd.ALLOWLIST_PATH, f'vins = ["{FAKE_VIN}"]\n')
    assert cpd.main(["--root", str(tree)]) == 0


def test_tokens_that_are_not_vins_pass(tree):
    write(
        tree,
        "data.txt",
        "12345678901234567\n"  # digits only
        "abcdefghjklmnprst\n"  # letters only
        "0123456789abcdef0123456789abcdef01234567\n"  # a git sha, longer than 17
        "ABCDEFGH1234567890\n",  # 18 characters
    )
    assert cpd.main(["--root", str(tree)]) == 0


def test_personal_email_fails(tree, capsys):
    write(tree, "CONTRIBUTING.md", f"Mail {EMAIL} with questions.\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "email address" in out
    assert EMAIL not in out


def test_noreply_and_example_emails_pass(tree):
    noreply = "123+someone" + "@" + "users.noreply.github.com"
    example = "you" + "@" + "example.com"
    write(tree, "README.md", f"{noreply}\n{example}\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_latlong_pair_fails(tree):
    write(tree, "log.csv", "t,where\n1," + ", ".join(["40.12345", "-111.65432"]) + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_labelled_coordinate_fails(tree):
    write(tree, "drive.json", '{"lat' + 'itude": 40.1234}\n')
    assert cpd.main(["--root", str(tree)]) == 1


def test_sensor_pairs_with_few_decimals_pass(tree):
    write(tree, "log.csv", "rpm,maf_gps\n812,3.41\n815,3.4211\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_binary_files_skipped(tree):
    (tree / "photo.bin").write_bytes(b"\0\1\2" + FAKE_VIN.encode())
    assert cpd.main(["--root", str(tree)]) == 0


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def init_repo(root: Path) -> None:
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test" + "@" + "example.com")
    git(root, "config", "commit.gpgsign", "false")


def test_git_tree_includes_untracked_but_not_ignored(tree):
    init_repo(tree)
    write(tree, ".gitignore", "secret/\n")
    write(tree, "secret/car.md", f"{FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 0
    write(tree, "new.md", f"{FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_history_catches_a_vin_removed_from_the_tree(tree, capsys):
    init_repo(tree)
    write(tree, "car.md", f"{FAKE_VIN}\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    write(tree, "car.md", "gone\n")
    git(tree, "commit", "-qam", "remove")
    assert cpd.main(["--root", str(tree)]) == 0
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "car.md@" in capsys.readouterr().out


def test_this_repo_is_clean(capsys):
    assert cpd.main(["--root", str(REPO_ROOT)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        '{"coordinates": [' + ", ".join(["-111.65432", "40.12345"]) + "]}",  # GeoJSON, longitude first
        "<coordinates>" + ",".join(["-122.41942", "37.77493", "0"]) + "</coordinates>",  # KML
        "\t".join(["40.12345", "-111.65432"]),  # tab-separated
        '{"gps_lat": ' + "40.123456}",  # prefixed key
    ],
)
def test_other_coordinate_shapes_fail(tree, text):
    write(tree, "geo.txt", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_fuel_trim_and_float_noise_pass(tree):
    write(tree, "obd.csv", "stft,ltft\n0.78125,2.34375\n-3.90625,10.15625\n14.700000000000001,0.1\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_clone_url_and_image_names_pass(tree):
    write(tree, "README.md", "git clone " + "git" + "@github.com:owner/repo.git\n![logo](logo" + "@2x.png)\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_email_domain_is_masked(tree, capsys):
    write(tree, "a.md", "x" + "@" + "familyname.net\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "familyname" not in capsys.readouterr().out


def test_vin_in_a_file_name_fails(tree):
    write(tree, f"cars/{FAKE_VIN}.md", "notes\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_utf16_file_is_scanned(tree):
    (tree / "export.csv").write_bytes(f"vin\n{FAKE_VIN}\n".encode("utf-16"))
    assert cpd.main(["--root", str(tree)]) == 1


def test_history_scans_commit_metadata(tree, capsys):
    init_repo(tree)
    git(tree, "commit", "-q", "--allow-empty", "-m", f"add car {FAKE_VIN}")
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "commit metadata" in capsys.readouterr().out


def test_history_scans_author_email(tree):
    init_repo(tree)
    git(tree, "-c", "user.email=" + "real" + "@" + "mailbox.test", "commit", "-q", "--allow-empty", "-m", "x")
    assert cpd.main(["--root", str(tree), "--history"]) == 1


def test_history_scans_deleted_paths(tree):
    init_repo(tree)
    write(tree, f"{FAKE_VIN}.md", "x\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    git(tree, "rm", "-q", f"{FAKE_VIN}.md")
    git(tree, "commit", "-qm", "rm")
    assert cpd.main(["--root", str(tree), "--history"]) == 1


def test_empty_repo_history_passes(tree):
    init_repo(tree)
    assert cpd.main(["--root", str(tree), "--history"]) == 0


@pytest.mark.parametrize(
    "text",
    [
        ", ".join(["40.7128", "-74.0060"]),  # 4 places, written by hand
        "; ".join(["40.7128", "-74.0060"]),
        " ".join(["40.71280", "-74.00600"]),  # whitespace only
        "  ".join(["-74.00600", "40.71280"]),  # whitespace only, longitude first
        " ".join(["1.2345", "40.71280", "-74.00600"]),  # a skipped 4-place pair does not hide the next pair
    ],
)
def test_short_and_space_separated_pairs_fail(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_obd_float_columns_pass(tree):
    write(
        tree,
        "obd.csv",
        "maf,load\n3.4211,12.5432\n"  # 4 places, bare comma
        "3.4211 12.5432\n"  # 4 places, whitespace table
        + ", ".join(["0.015625", "81.6875", "97.296875"])  # OBDb scaled samples: binary fractions
        + "\n"
        + " ".join(["2.34375", "-10.15625"])  # fuel trims, whitespace
        + "\n",
    )
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize("local", ["noreply", "no-reply"])
def test_noreply_on_a_personal_domain_fails(tree, local):
    write(tree, "a.md", local + "@" + "gmail.com\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_github_noreply_passes(tree):
    write(tree, "a.md", "noreply" + "@" + "github.com\n")
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "split",
    [
        " ".join([FAKE_VIN[:5], FAKE_VIN[5:11], FAKE_VIN[11:]]),
        "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]),
        "VIN " + " ".join([FAKE_VIN[:3], FAKE_VIN[3:]]),
    ],
)
def test_split_vin_fails(tree, capsys, split):
    write(tree, "car.md", split + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "full VIN (split)" in out
    assert split not in out
    assert FAKE_VIN[-6:] in out


def test_allowlisted_split_vin_passes(tree):
    write(tree, "car.md", "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]) + "\n")
    write(tree, cpd.ALLOWLIST_PATH, f'vins = ["{FAKE_VIN}"]\n')
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "text",
    [
        "the module answered " + "J1979 0100 at once",  # prose next to codes
        "and permanent " + "P0455 stayed",
        "550e8400-e29b-41d4-a716-446655440000",  # UUID
        "2026-12-08 487722b 55277f5 665bc2a",  # date and short shas
        '<path d="M330 500M330 ' + '500L415 473.4L419.7 262"/>',  # SVG path data
        "x-" + "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]),  # inside a longer hyphenated token
    ],
)
def test_split_vin_lookalikes_pass(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0
