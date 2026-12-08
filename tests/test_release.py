"""Release plumbing: one version source, and the check the release workflow runs before publishing."""

import tomllib
from pathlib import Path

import pytest

import check_release_version as crv
from autodiag import __version__
from conftest import REPO_ROOT


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src/autodiag").mkdir(parents=True)
    (tmp_path / crv.VERSION_FILE).write_text('"""Doc."""\n\n__version__ = "1.2.3"\n')
    return tmp_path


def dist(root: Path, *names: str) -> Path:
    folder = root / "dist"
    folder.mkdir()
    for name in names:
        (folder / name).write_text("")
    return folder


GOOD = ("ai_auto_diagnostics-1.2.3.tar.gz", "ai_auto_diagnostics-1.2.3-py3-none-any.whl")


def test_version_has_one_source():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert "version" not in project["project"]
    assert project["project"]["dynamic"] == ["version"]
    assert project["tool"]["hatch"]["version"]["path"] == crv.VERSION_FILE
    assert crv.read_version(REPO_ROOT) == __version__


def test_matching_tag_and_dist_pass(repo, capsys):
    dist(repo, *GOOD)
    assert crv.main(["--root", str(repo), "--tag", "v1.2.3", "--dist", str(repo / "dist")]) == 0
    assert "OK, version 1.2.3" in capsys.readouterr().out


def test_tag_without_v_prefix_passes(repo):
    assert crv.check(repo, "1.2.3", None) == []


def test_tag_mismatch_fails(repo, capsys):
    assert crv.main(["--root", str(repo), "--tag", "v1.2.4"]) == 1
    out = capsys.readouterr().out
    assert "tag v1.2.4 does not match __version__ 1.2.3" in out
    assert "Fix:" in out


def test_stale_dist_file_fails(repo):
    folder = dist(repo, *GOOD, "ai_auto_diagnostics-1.2.2-py3-none-any.whl")
    problems = crv.check(repo, None, folder)
    assert problems == [
        "ai_auto_diagnostics-1.2.2-py3-none-any.whl is version 1.2.2, not 1.2.3. Fix: build into an empty folder."
    ]


def test_foreign_file_fails(repo):
    folder = dist(repo, *GOOD, "notes.txt")
    assert any("unexpected file notes.txt" in p for p in crv.check(repo, None, folder))


@pytest.mark.parametrize("names", [GOOD[:1], GOOD[1:], ()])
def test_missing_wheel_or_sdist_fails(repo, names):
    folder = dist(repo, *names)
    assert any("needs one wheel and one sdist" in p for p in crv.check(repo, None, folder))


def test_missing_dist_folder_fails(repo):
    assert any("needs one wheel and one sdist" in p for p in crv.check(repo, None, repo / "nope"))


def test_missing_version_line_fails(repo):
    (repo / crv.VERSION_FILE).write_text("VERSION = 1\n")
    assert crv.main(["--root", str(repo)]) == 1


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("ai_auto_diagnostics-0.1.0.tar.gz", "0.1.0"),
        ("ai_auto_diagnostics-0.1.0rc1-py3-none-any.whl", "0.1.0rc1"),
        ("ai_auto_diagnostics-0.1.0.dev2.tar.gz", "0.1.0.dev2"),
        ("other_pkg-0.1.0.tar.gz", None),
        ("ai_auto_diagnostics-0.1.0.zip", None),
    ],
)
def test_dist_version(name, version):
    assert crv.dist_version(name) == version
