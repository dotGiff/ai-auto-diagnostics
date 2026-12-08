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
